"""Batch quotas and interrupted-delivery recovery. All files are temporary."""
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from editorial_ledger import Ledger, LedgerError, main


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.db = self.work / "ledger.sqlite"
        self.ledger = Ledger(self.db, self.work)
        self.addCleanup(self.ledger.close)
        self.root = self.work / "daily"
        self.day = "2026-12-25"
        (self.root / self.day).mkdir(parents=True)
        self.batch = self.ledger.batch_spec("morning", self.day, 2, self.root)

    def claim(self, cid, batch):
        return self.ledger.claim(dict(content_id=cid, event_id="event-" + cid, run_id="run-" + cid,
                                      latest_material_at=self.day, claims=[dict(text="fact " + cid)]), batch)

    def install(self, cid, seq):
        # Simulate the metadata written by local_delivery after its own QA checks.
        item = self.ledger.show(cid)
        path = self.root / self.day / f"{seq}.{cid}.mp4"
        path.write_bytes(cid.encode())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        item.pop("audit")
        item.update(status="LOCAL_DELIVERED", final=dict(sha256=digest, path=str(path)),
                    delivery=dict(status="LOCAL_READY", date=self.day, sequence=seq, path=str(path), sha256=digest))
        with self.ledger.transaction():
            self.ledger._save(item, "fixture")
        return digest

    def state(self):
        return self.ledger.batch_check(self.batch)

    def finish(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--workspace", str(self.work), "--db", str(self.db), "batch-check",
                         "--batch", "morning", "--date", self.day, "--target", "2",
                         "--output-root", str(self.root), "--finish"])
        self.assertEqual(json.loads(out.getvalue())["ok"], code == 0)
        return code

    def test_two_jobs_and_retry(self):
        self.assertEqual(self.finish(), 3)
        self.claim("other", None)
        self.assertEqual(self.state()["action"], "BUSY")
        self.install("other", 1)
        self.assertEqual(self.state()["delivered"], 0)
        self.claim("one", self.batch)
        self.assertEqual(self.state()["resume"], ["one"])
        digest = self.install("one", 2)
        self.assertEqual(self.state()["action"], "NOTIFY")
        self.assertEqual(self.finish(), 3)
        with self.assertRaises(LedgerError):
            self.claim("two", self.batch)
        with self.assertRaises(LedgerError):
            self.ledger.notified("one", "wrong", "sent")
        first = self.ledger.notified("one", digest, "message one")
        self.assertEqual(first, self.ledger.notified("one", digest, "retry"))
        self.assertEqual(self.state()["remaining"], 1)
        self.claim("two", self.batch)
        digest = self.install("two", 3)
        self.ledger.notified("two", digest, "message two")
        self.assertEqual(self.finish(), 0)
        with self.assertRaises(LedgerError):
            self.claim("three", self.batch)
        (self.root / self.day / "3.two.mp4").write_bytes(b"changed")
        self.assertEqual(self.state()["action"], "REPAIR")
        self.assertEqual(self.finish(), 3)

    def test_independent_same_day_batches(self):
        other = dict(self.batch, name="evening", target=1)
        self.claim("later", other)
        digest = self.install("later", 1)
        self.ledger.notified("later", digest, "sent")
        self.assertEqual(self.ledger.batch_check(other)["action"], "COMPLETE")
        self.assertEqual(self.state()["delivered"], 0)
        self.assertEqual(self.state()["action"], "CONTINUE")

    def test_batch_cli_reservation(self):
        path = self.work / "claim.json"
        path.write_text(json.dumps(dict(content_id="cli", event_id="story", run_id="run",
                                        latest_material_at=self.day, claims=[dict(text="news")])) )
        args = ["--workspace", str(self.work), "--db", str(self.db)]
        with contextlib.redirect_stdout(io.StringIO()):
            code = main(args + ["claim", "--item", str(path), "--batch", "morning", "--target", "2",
                                "--output-root", str(self.root), "--date", self.day])
        self.assertEqual(code, 0)
        self.assertEqual(self.state()["resume"], ["cli"])
        digest = self.install("cli", 1)
        with contextlib.redirect_stdout(io.StringIO()):
            code = main(args + ["notified", "--content-id", "cli", "--sha256", digest, "--evidence", "message"])
        self.assertEqual(code, 0)
        self.assertEqual(self.state()["sent"], ["cli"])

    def test_block_and_switch(self):
        self.claim("one", self.batch)
        self.ledger.block("one", "source unavailable")
        self.assertEqual(self.state()["action"], "CONTINUE")
        self.claim("two", self.batch)
        with self.assertRaises(LedgerError):
            self.ledger.resume("one", "next-run", "recovered")
        self.ledger.block("two", "unusable")
        self.ledger.resume("one", "next-run", "recovered")
        self.assertEqual(self.state()["resume"], ["one"])
        self.assertEqual(self.state()["delivered"], 0)

    def test_qa_without_install_and_target_change(self):
        self.claim("one", self.batch)
        item = self.ledger._get("one")
        item["status"] = "WAITING_ACCEPTANCE"
        with self.ledger.transaction():
            self.ledger._save(item, "fixture")
        self.assertEqual(self.state()["action"], "RESUME")
        with self.assertRaises(LedgerError):
            self.claim("two", self.batch)
        with self.assertRaises(LedgerError):
            self.ledger.batch_check(dict(self.batch, target=1))
        tomorrow = dict(self.batch, date="2026-12-26")
        self.assertEqual(self.ledger.batch_check(tomorrow)["remaining"], 2)

    def test_missing_file_and_invalid_date(self):
        with self.assertRaises(LedgerError):
            self.ledger.batch_spec("morning", "2026-02-30", 2, self.root)
        self.claim("one", self.batch)
        digest = self.install("one", 1)
        self.ledger.notified("one", digest, "message one")
        (self.root / self.day / "1.one.mp4").unlink()
        self.assertEqual(self.state()["repair"], ["one"])
        self.assertEqual(self.finish(), 3)


if __name__ == "__main__":
    unittest.main()
