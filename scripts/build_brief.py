#!/usr/bin/env python3
"""Build a reviewable draft from one timeline. Never grant approval, deliver or publish."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import PIL
from editorial_contract import check, validate_package, write_report
from production_contract import ROOT, approved_bold_font, config, load_timeline, read_json, require, sha256

SCRIPTS = ROOT / 'scripts'


def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def fingerprint(timeline, plan, font, technical_only):
    # load_timeline verifies actual source files, voice bindings and overlays against this timeline.
    cfg = config()
    paths = [timeline, font, ROOT/'config.json', ROOT/cfg['layout']['active_lock_file'],
             ROOT/cfg['cover']['frame_overlay'], ROOT/(plan.get('bgm') or cfg['mix']['bgm_source']),
             SCRIPTS/'production_contract.py', SCRIPTS/'check_cover_geometry.py', Path(__file__)]
    for name in ('ffmpeg', 'ffprobe'):
        binary = shutil.which(name)
        require(binary, f'{name} not found')
        paths.append(Path(binary))
    return key([technical_only, PIL.__version__, sys.version, [(str(p), sha256(p)) for p in paths]])


def artifacts(folder):
    return {str(p.relative_to(folder)): sha256(p) for p in sorted(folder.rglob('*')) if p.is_file()}


def run_stage(base, name, script, arguments, resume=True):
    """Only reuse a complete, unmodified stage. Retries never overwrite earlier files."""
    source = SCRIPTS / (script + '.py')
    stamp = key([sha256(source), [str(a) for a in arguments(Path('STAGE'))]])
    receipt = base / (name + '.json')
    if resume and receipt.exists():
        try:
            info = read_json(receipt)
            folder = (base / info['folder']).resolve()
            if (folder.parent == base and folder.is_dir() and info['key'] == stamp
                    and info['files'] and info['files'] == artifacts(folder)):
                return folder, 'reused'
        except (KeyError, TypeError, ValueError, OSError):
            pass
    folder = Path(tempfile.mkdtemp(prefix=name + '-', dir=base))
    command = [sys.executable, str(source), *map(str, arguments(folder))]
    result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                            errors='replace', env=dict(os.environ, PYTHONUTF8='1'))
    if result.returncode:
        message = result.stderr or result.stdout
        (folder/'error.log').write_text(message, encoding='utf-8')
        raise RuntimeError(f'{name} failed ({folder}): {message[-700:]}')
    if name == 'captions':
        (folder/'continuity.json').write_text(result.stdout, encoding='utf-8')
        require(json.loads(result.stdout)['status'] == 'CAPTIONS_CONTINUOUS', 'Caption check failed')
    info = dict(key=stamp, folder=folder.name, files=artifacts(folder))
    require(info['files'], f'{name} produced no files')
    temp = base / (folder.name + '.tmp')
    temp.write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, receipt)
    return folder, 'built'


def build(timeline, package=None, technical_only=False, allow_text=False, fresh=False):
    timeline = timeline.resolve()
    plan = load_timeline(timeline)
    require(plan['format'] == 'brief_video' or allow_text, 'Text format requires an explicit --allow-text request')
    require(not (technical_only and package), 'Choose production or technical-only mode')
    if not technical_only:
        package = (package or timeline.with_name('editorial.json')).resolve()
        # Check copy, claims and footage roles before any encoder starts.
        validate_package(read_json(package), package.parent, 'ready',
                         dict(plan, _editorial_timeline_base=str(timeline.parent)))
        package_hash = sha256(package)
    font, index = approved_bold_font()
    identity = fingerprint(timeline, plan, font, technical_only)
    base = timeline.parent/'build'/identity[:20]
    base.mkdir(parents=True, exist_ok=True)
    stages = {}

    def stage(name, script, args):
        folder, state = run_stage(base, name, script, args, resume=not fresh)
        stages[name] = state
        return folder

    common = ['--timeline', timeline]
    with ThreadPoolExecutor(max_workers=2) as pool:
        rendering = pool.submit(stage, 'render', 'render_news_brief', lambda p: [
            *common, '--out-dir', p, '--font', font, '--font-index', index, '--render'])
        mixing = pool.submit(stage, 'mix', 'mix_timeline_audio', lambda p: [
            *common, '--output', p/'mix.wav', '--report', p/'mix.json'])
        render, mix = rendering.result(), mixing.result()
        rr = render/'render-report.json'
        assembly = stage('assembly', 'assemble_news_video', lambda p: [
            *common, '--render-report', rr, '--mix-report', mix/'mix.json',
            '--output', p/'candidate.mp4', '--report', p/'assembly.json'])
        video = assembly/'candidate.mp4'
        captions = pool.submit(stage, 'captions', 'caption_continuity', lambda p: [
            video, *common, '--render-report', rr])
        qa = stage('qa', 'validate_news_video', lambda p: [
            video, *common, '--assembly-report', assembly/'assembly.json', '--qa-dir', p/'frames',
            '--qa-frames', 'auto', '--report', p/'qa.json', *(['--internal-only'] if technical_only else [])])
        check_result = read_json(qa/'qa.json')
        require(check_result['passed'] and check_result['diagnostic_only'] is technical_only
                and check_result['sha256'] == sha256(video), 'Failed or mismatched machine report')
        proof = stage('proof', 'extract_layout_proof', lambda p: [
            video, *common, '--qa-report', qa/'qa.json', '--render-report', rr, '--out-dir', p])
        captions.result()
    current = fingerprint(timeline, load_timeline(timeline), font, technical_only)
    require(current == identity, 'Inputs changed during build')
    cover = render/'cover-3x4.png'
    result = dict(status='TECHNICAL_ONLY' if technical_only else 'DRAFT_READY', final_ready=False,
                  video=str(video), sha256=check_result['sha256'], cover=str(cover),
                  machine_report=str(qa/'qa.json'), proof=str(proof/'layout-proof.json'),
                  duration=check_result['video']['duration'], stages=stages)
    if package:
        require(sha256(package) == package_hash, 'Editorial record changed during build')
        report = check(package, 'ready', timeline, video, cover)
        destination = base / ('editorial-' + key([package_hash, str(video)])[:16] + '.json')
        try:
            saved = read_json(destination)
        except (FileNotFoundError, ValueError):
            saved = {}
        if not isinstance(saved, dict) or any(saved.get(k) != v for k, v in report.items() if k != 'checked_at'):
            write_report(destination, report)
        result.update(content_id=report['content_id'], editorial_report=str(destination))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('timeline', type=Path)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--technical-only', action='store_true', help='No editorial approval or delivery')
    parser.add_argument('--allow-text', action='store_true')
    parser.add_argument('--fresh', action='store_true')
    try:
        result = build(**vars(parser.parse_args()))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (KeyError, TypeError, OSError, ValueError, RuntimeError) as exc:
        print(json.dumps(dict(status='BUILD_FAILED', error=str(exc)), ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
