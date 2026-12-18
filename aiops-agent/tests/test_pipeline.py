"""只使用本机提供的实际文件，不包含日志副本，不访问模型服务。"""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from detect import run
from aiops.model import chat, messages, positive, project, validate
from aiops.parser import Stats, records
from aiops.report import load_event
from aiops.rules import RULES, classify, same_sequence_failure
from aiops.scanner import events
from review import review


class ContractTests(unittest.TestCase):
    def test_rule_codes(self):
        self.assertTrue({"NEGATIVE_SEQUENCE", "NONZERO_EXIT", "OUTPUT_SHORT"} <= RULES.keys())
        for code, rule in RULES.items():
            self.assertEqual(code, rule.code)
            self.assertIn(rule.severity, {"严重", "一般", "提示", "待确认"})
            self.assertTrue(rule.check)

    def test_empty_input(self):
        stats = Stats()
        self.assertEqual(list(events(iter(()), "", stats)), [])
        self.assertEqual(stats.headers, 0)

    def test_invalid_integer(self):
        for n in [True, 0, -1, "1", None, 1.2]:
            with self.assertRaises(ValueError):
                positive(n)

    def test_incomplete_output(self):
        for value in [None, {}, [], {"scope": "全流程"}]:
            with self.assertRaises(ValueError):
                validate(value, {})

    @patch.dict(os.environ, {"AIOPS_MODEL": "", "AIOPS_BASE_URL": ""})
    def test_prevent_unconfigured_send(self):
        with self.assertRaises(ValueError):
            chat([])

    @patch.dict(os.environ, {"AIOPS_MODEL": "test", "AIOPS_BASE_URL": "http://example.invalid/v1"})
    def test_reject_remote_http(self):
        with self.assertRaises(ValueError):
            chat([])


# 选择指定日期的已知文件做回归，团队成员不需要把数据提交到仓库。
LOG = Path(__file__).resolve().parents[2] / "datasets" / "predict" / "2026-11-10.log"


@unittest.skipUnless(LOG.is_file(), "未提供 2026-11-10 本地回归文件")
class LocalRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            cls.summary = run(LOG, output=stream)
        cls.report = stream.getvalue()
        cls.event, cls.file, _ = [json.loads(s) for s in cls.report.splitlines()]
        cls.facts = project(cls.event, cls.file["milestones"])
        with LOG.open(encoding="utf-8-sig") as f:
            cls.errors = [r for r in records(f, Stats()) if r.level == "ERROR"]

    def test_coverage(self):
        self.assertEqual(self.summary["lines"], 1136)
        self.assertEqual(self.summary["headers"], 1136)
        self.assertEqual(self.summary["levels"], {"INFO": 1134, "ERROR": 2})
        self.assertEqual(self.summary["unparsed"], 0)

    def test_separate_counts(self):
        self.assertEqual([self.summary[k] for k in ("matches", "occurrences", "groups")], [2, 1, 1])
        self.assertEqual(self.event["rule"], "NEGATIVE_SEQUENCE")
        self.assertEqual(self.event["severity"], "一般")
        self.assertEqual(self.event["task_result"], "待确认")
        self.assertEqual(self.event["last_log_line"], 165)
        self.assertEqual([(r["line"], r["source_line"]) for r in self.event["evidence"]],
                         [(164, 642), (165, 477)])

    def test_pair_constraints(self):
        first, second = self.errors
        self.assertEqual(classify(first), classify(second))
        self.assertTrue(same_sequence_failure(first, second))
        self.assertFalse(same_sequence_failure(second, first))
        for change in ({"time": None}, {"line": second.line + 1}, {"source": first.source},
                       {"truncated": True}, {"level": "INFO"}, {"message": second.message[:-1]}):
            self.assertFalse(same_sequence_failure(first, replace(second, **change)))

    def test_pair_survives_disabled_window(self):
        with LOG.open(encoding="utf-8-sig") as f:
            one, = events(f, LOG.name, Stats(), window=0)
        self.assertEqual(one["matched_records"], 2)

    def test_stage_markers_are_not_recovery(self):
        self.assertEqual([m["line"] for m in self.facts["later_in_file"]], [408, 1126, 1132])
        self.assertNotIn("upload_end", self.file["milestones"])

    def test_no_free_text_leak(self):
        prompt = messages(self.facts)[1]["content"]
        for record in self.errors:
            self.assertTrue(record.message not in self.report and record.message not in prompt)
        for key in ("file", "module", "source_line", "time", "next_check", "message"):
            self.assertNotIn(key, json.loads(prompt))
        self.assertNotIn(LOG.name, prompt)
        self.assertNotIn(self.event["module"], prompt)

    def test_report_reader(self):
        with patch.object(Path, "open", return_value=io.StringIO(self.report)):
            self.assertEqual(load_event(LOG, 1), (self.event, self.file["milestones"]))
        with patch.object(Path, "open", return_value=io.StringIO(self.report.splitlines()[0])):
            with self.assertRaises(ValueError):
                load_event(LOG, 1)

    def test_evidence_validation(self):
        answer = dict(summary=self.event["category"], scope="局部环节", evidence_lines=[164, 165],
                      hypotheses=[], missing=["最终状态"], next_check=self.event["next_check"])
        self.assertEqual(validate(answer, self.facts), answer)
        for change in ({"scope": "全流程"}, {"evidence_lines": [642]}, {"evidence_lines": [408]},
                       {"evidence_lines": [164, 164]}, {"severity": "严重"}):
            with self.assertRaises(ValueError):
                validate({**answer, **change}, self.facts)

    def test_keep_rule_on_timeout(self):
        def timeout(_):
            raise TimeoutError()
        out = review(self.facts, timeout)
        self.assertIsNone(out["model_review"])
        self.assertEqual(out["severity"], "一般")
        self.assertEqual(out["task_result"], "待确认")
