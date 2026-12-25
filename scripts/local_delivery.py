#!/usr/bin/env python3
"""Validate one acceptance packet and register a numbered local MP4. No platform actions."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import date
from pathlib import Path
from uuid import uuid4

from editorial_contract import verify
from editorial_ledger import Ledger, LedgerError, ROOT, now, read_json, sha256


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def review_status(record, local_only):
    status = 'LOCAL_READY' if local_only else 'FINAL_READY'
    ensure(record.get('status') == status and record.get('diagnostic') is False,
           f'Only a reviewed {status} record is eligible')
    review, waivers = record['review'], record.get('waivers', {})
    ensure(isinstance(waivers, dict) and set(waivers) <= {'audio', 'rights'}
           and bool(waivers) == local_only, 'Explicit local waivers required only for LOCAL_READY')
    for name, evidence in waivers.items():
        ensure(isinstance(evidence, str) and evidence.strip(), f'Missing waiver evidence: {name}')
    for gate in ('visual', 'facts', 'muted_reading', 'audio', 'voiced_playback', 'rights'):
        if gate == 'rights' and not local_only and gate not in review:
            continue  # Backward compatibility with the five-field FINAL_READY schema.
        key = 'audio' if gate == 'voiced_playback' else gate
        expected = 'not_checked' if key in waivers else 'passed'
        ensure(review.get(gate) == expected, f'Missing completed review: {gate} (expected {expected})')


def validate(args):
    video, cover = args.video, args.cover
    ensure(video.suffix.lower() == '.mp4' and cover.suffix.lower() == '.png', 'Expected MP4 and PNG')
    title = args.title + '，' + args.subtitle
    ensure(re.search(r'[\u4e00-\u9fff]', args.title) and args.subtitle.strip()
           and not re.search(r'["<>|:*?\\/\x00-\x1f]', title), 'Invalid cover title')
    digest = sha256(args.acceptance)
    record = read_json(args.acceptance)
    review_status(record, args.local_only)
    ensure(record.get('video_sha256') == sha256(video) and record.get('cover_sha256') == sha256(cover)
           and record.get('cover_title') == args.title and record.get('cover_title_full') == title,
           'Acceptance hashes/titles do not match these deliverables')
    ensure(record.get('editorial_report_sha256') == sha256(args.editorial), 'Editorial record changed')
    editorial = read_json(args.editorial)
    ensure(record.get('content_id') and record['content_id'] == editorial['content_id'], 'Wrong content_id')
    try:
        verify(args.editorial, video, cover, args.title, args.subtitle)
    except ValueError as exc:
        raise ValueError(f'Editorial binding verification failed: {exc}') from exc
    machine_path = args.acceptance.parent / record['machine_report']
    ensure(sha256(machine_path) == record['machine_report_sha256'], 'Machine QA report changed')
    machine = read_json(machine_path)
    ensure(machine['passed'] is True and machine['diagnostic_only'] is False
           and machine['validation_scope'] == 'production_machine_checks'
           and machine['sha256'] == record['video_sha256']
           and machine.get('timeline_sha256') == editorial['files']['timeline']['sha256'],
           'Production machine QA failed or does not bind this video and timeline')
    ensure(sha256(args.acceptance) == digest, 'Acceptance changed during validation')
    return record, digest, editorial['event_id']


def plan_destination(folder, record, prior, sequence, replace, previous_sha256):
    videos = {}
    for path in folder.glob('*'):
        if path.suffix.lower() != '.mp4':
            continue
        match = re.match(r'^([1-9]\d*)\.', path.name)
        ensure(match and path.is_file() and not path.is_symlink(), f'Unexpected video path: {path}')
        number = int(match[1])
        ensure(number not in videos, f'Duplicate sequence {number}')
        videos[number] = path
    ensure(sorted(videos) == list(range(1, len(videos)+1)), 'Daily sequence gap; inspect inventory first')
    if prior:
        ensure(replace and prior['date'] == folder.name and sequence in (0, prior['sequence']),
               'Existing delivery requires -Replace with the original date and sequence')
        sequence = prior['sequence']
    if replace:
        old = videos.get(sequence)
        ensure(old is not None, 'Replacement requires an existing sequence')
        if prior:
            ensure(str(old) == prior['path'], 'Registered path differs from current file')
        expected = prior['sha256'] if prior else previous_sha256
        ensure(expected and sha256(old) == expected, 'Old file changed or missing previous SHA-256')
    else:
        old = None
        sequence = sequence or max(videos, default=0) + 1
        ensure(sequence == max(videos, default=0) + 1, 'Use the next unused daily sequence')
    ensure(1 <= sequence <= 999, 'Invalid daily sequence')
    return sequence, old, folder / f"{sequence}.{record['cover_title_full']}.mp4"


def deliver(args):
    record, acceptance_hash, event = validate(args)
    work, root = args.workspace.resolve(), args.output_root.resolve()
    ensure(not work.is_relative_to(root) and not root.is_relative_to(work), 'Separate work and output roots required')
    ensure(date.fromisoformat(args.date).isoformat() == args.date, 'Expected YYYY-MM-DD')
    folder = root / args.date
    ensure(not folder.is_symlink(), 'Date directory must not be a symlink')
    db = args.db or work / read_json(ROOT / 'config.json')['editorial_feedback']['ledger_filename']
    ensure(db.is_file(), 'Existing ledger required; use claim and draft first')
    ledger = Ledger(db, work)
    cid, digest = record['content_id'], record['video_sha256']
    temp = old = dest = backup = None
    installed = removed = False
    try:
        with ledger.transaction():
            item = ledger._get(cid)
            if item.get('batch'):
                ensure(item['batch']['date'] == args.date and item['batch']['output_root'] == str(root),
                       'Date or destination differs from the reserved batch')
            ledger._state(item, {'DRAFT', 'QA'} if args.local_only else {'WAITING_ACCEPTANCE'})
            ensure(event == item['event_id'] and ledger._current_final(item) == digest, 'Ledger event or final differs')
            if not args.local_only:
                ledger._verified_qa(item, digest)
            prior = item.get('delivery')
            seq, old, dest = plan_destination(folder, record, prior, args.sequence, args.replace, args.previous_sha256)
            ensure(not args.video.resolve().is_relative_to(root), 'Keep the registered draft outside the output tree')
            for other in ledger.show():
                d = other.get('delivery') or {}
                if other['content_id'] != cid and d.get('date') == args.date:
                    ensure(d['sequence'] != seq and d['sha256'] != digest,
                           'Sequence or file already belongs to another delivery')
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=folder, prefix='.incoming-', delete=False) as handle:
                temp = Path(handle.name)
                with args.video.open('rb') as source:
                    shutil.copyfileobj(source, handle)
                handle.flush()
                os.fsync(handle.fileno())
            ensure(sha256(temp) == digest and sha256(args.acceptance) == acceptance_hash, 'Input changed during copy')
            if old:
                archive = work / args.date / f'{seq}.{args.title}' / '历史版本' / uuid4().hex
                ensure(archive.resolve().is_relative_to(work), 'Archive escapes workspace')
                archive.mkdir(parents=True)
                backup = archive / old.name
                shutil.copy2(old, backup)
                expected = prior['sha256'] if prior else args.previous_sha256
                ensure(sha256(backup) == sha256(old) == expected, 'Previous version changed during backup')
            if old == dest:
                os.replace(temp, dest)
            else:
                os.link(temp, dest)  # atomic create, never clobber an unexpected destination
            installed = True
            if old and old != dest:
                old.unlink()
                removed = True
            ensure(sha256(dest) == digest and ledger._current_final(item) == digest, 'File changed during delivery')
            delivery = dict(status=record['status'], date=args.date, sequence=seq, path=str(dest), sha256=digest,
                            acceptance=str(args.acceptance.resolve()), acceptance_sha256=acceptance_hash,
                            cover=str(args.cover.resolve()), cover_sha256=record['cover_sha256'],
                            waivers=record.get('waivers', {}), at=now(), backup=str(backup) if backup else None)
            item['delivery'] = delivery
            if args.local_only:
                item.update(status='LOCAL_DELIVERED', reason='local only, review exemptions recorded')
            ledger._save(item, 'local-delivery', delivery)
        return dict(ContentId=cid, Date=args.date, Sequence=seq, Topic=args.title, FullTitle=record['cover_title_full'],
                    OutputDirectory=str(folder), Video=str(dest), Cover=str(args.cover), Status=item['status'], SHA256=digest)
    except Exception:
        if installed and dest.is_file() and sha256(dest) == digest:
            if old == dest or removed:
                temp.unlink(missing_ok=True)
                shutil.copy2(backup, temp)
                os.replace(temp, old)
            if old != dest:
                dest.unlink()
        raise
    finally:
        if temp:
            temp.unlink(missing_ok=True)
        ledger.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('workspace', 'video', 'cover', 'acceptance', 'editorial'):
        parser.add_argument('--'+flag, required=True, type=Path)
    for flag in ('title', 'subtitle', 'date'):
        parser.add_argument('--'+flag, required=True)
    parser.add_argument('--output-root', type=Path)
    parser.add_argument('--db', type=Path)
    parser.add_argument('--sequence', type=int, default=0)
    parser.add_argument('--previous-sha256')
    for switch in ('local-only', 'replace', 'dry-run'):
        parser.add_argument('--'+switch, action='store_true')
    args = parser.parse_args()
    try:
        if not args.output_root:
            cfg = read_json(ROOT / 'config.json')['output']
            path = cfg.get('platform_roots', {}).get(sys.platform) or cfg['root']
            args.output_root = Path(os.path.expandvars(path)).expanduser()
        if args.dry_run:
            validate(args)
            result = dict(Status='PACKET_VALIDATED', Written=False)
        else:
            result = deliver(args)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, TypeError, OSError, LedgerError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
