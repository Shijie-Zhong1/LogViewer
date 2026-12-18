"""巡检回归。测试文件只由授权日志的临时副本构成。"""
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from patrol import next_due, projects, tick
from aiops.agents import analyze
from aiops.patrol import archive, connect, inspect_file, verify
from tests.test_pipeline import LOG


class ConfigurationTests(unittest.TestCase):
    def test_config(self):
        cfg = {"projects": [{"id":"a", "name":"a", "owner":"x", "logs":"a.log", "daily_at":"08:00"}]}
        with patch.object(Path, "read_text", return_value=json.dumps(cfg)):
            self.assertIn("a", projects(Path("projects.json")))
        cfg["projects"] *= 2
        with patch.object(Path, "read_text", return_value=json.dumps(cfg)), self.assertRaises(ValueError):
            projects(Path("projects.json"))

    def test_daily(self):
        now = datetime(2026, 12, 18, 9, 0).timestamp()
        due = next_due({"daily_at":"08:00"}, now)
        self.assertEqual(datetime.fromtimestamp(due), datetime(2026, 12, 19, 8, 0))


@unittest.skipUnless(LOG.is_file(), "未提供本地回归日志")
class PatrolTests(unittest.TestCase):
    def setUp(self):
        runtime = Path(__file__).resolve().parents[1] / "runtime"
        runtime.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=runtime)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / LOG.name
        self.lines = LOG.read_bytes().splitlines(keepends=True)
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        self.p = dict(id="a", enabled=True, logs=str(self.path), interval_seconds=60, encoding="utf-8-sig")

    def scan(self):
        return inspect_file(self.db, self.root, self.p, self.path)

    def one(self):
        row, = self.db.execute("SELECT * FROM incidents")
        return row

    def test_partial_and_restart(self):
        data = b"".join(self.lines[:165])
        self.path.write_bytes(data[:-5])
        self.assertEqual(self.scan()["lines"], 164)
        row = self.one()
        self.db.close()
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        with self.path.open("ab") as f:
            f.write(data[-5:])
        self.assertEqual(self.scan()["lines"], 1)
        self.assertEqual(self.one()["id"], row["id"])
        self.assertEqual(json.loads(self.one()["event"])["matched_records"], 2)
        with self.path.open("ab") as f:
            f.writelines(self.lines[165:])
        self.assertEqual(self.scan()["changed"], 0)
        self.assertEqual(json.loads(self.one()["marks"])["sequence_end"], 408)
        self.assertEqual(self.scan()["lines"], 0)

    def test_backup_exact_and_damage(self):
        self.path.write_bytes(LOG.read_bytes())
        self.scan()
        key = self.one()["digest"]
        path = archive(self.root, key)
        verify(path, key)
        with ZipFile(path) as z:
            self.assertTrue(z.read("evidence.log") == b"".join(self.lines[163:165]))
        with self.assertRaises(ValueError):
            verify(path, "wrong")

    def test_transaction(self):
        self.path.write_bytes(LOG.read_bytes())
        with patch("aiops.patrol.backup", side_effect=OSError()), self.assertRaises(OSError):
            self.scan()
        self.assertEqual(self.db.execute("SELECT count(*) FROM cursors").fetchone()[0], 0)
        self.assertEqual(self.scan()["changed"], 1)

    def test_rotate(self):
        self.path.write_bytes(LOG.read_bytes())
        self.scan()
        self.path.write_bytes(b"".join(self.lines[:165]))
        self.assertTrue(self.scan()["rotated"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM incidents").fetchone()[0], 2)

    def test_scheduler_and_projects(self):
        self.path.write_bytes(LOG.read_bytes())
        cfg = [self.p, dict(self.p,id="b",interval_seconds=20),dict(self.p,id="off",enabled=False),
               dict(self.p,id="bad",logs=str(self.root/"missing"))]
        with redirect_stdout(io.StringIO()):
            tick(self.db,self.root,cfg,100)
            tick(self.db,self.root,cfg,121)
        self.assertEqual(self.db.execute("SELECT count(*) FROM incidents").fetchone()[0], 2)
        self.assertEqual(dict(self.db.execute("SELECT project,due FROM schedules")),
                         {"a":160,"b":141,"bad":160})
        self.assertTrue(json.loads(self.db.execute("SELECT last_result FROM schedules WHERE project='bad'").fetchone()[0])["errors"])

    def test_two_agents(self):
        self.path.write_bytes(LOG.read_bytes())
        self.scan()
        row = self.one()
        local = json.loads(row["analysis"])
        calls = []
        def client(req):
            calls.append(json.loads(req[1]["content"]))
            return json.dumps(local["recognition" if len(calls)==1 else "diagnosis"])
        event, marks = json.loads(row["event"]), json.loads(row["marks"])
        self.assertEqual(analyze(event, marks, client)["mode"], "model")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("recognition", calls[0])
        self.assertIn("recognition", calls[1])
        self.assertNotIn("reason", calls[1]["recognition"])
        self.assertEqual(analyze(event, marks, lambda _: "{}")["mode"], "fallback")
