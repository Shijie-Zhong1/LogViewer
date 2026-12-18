"""使用临时目录和替代 HTTP 响应验证命令行，不向模型服务发送日志。"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import detect
import patrol
import review
from aiops import reporting
from tests.test_pipeline import LOG


def response(answer, tokens=None):
    data = {"choices": [{"message": {"content": json.dumps(answer)}}]}
    if tokens is not None:
        data["usage"] = {"prompt_tokens": tokens, "completion_tokens": 2,
                         "total_tokens": tokens + 2, "unknown": "private-field"}
    reply = Mock(status=200)
    reply.read.return_value = json.dumps(data).encode()
    return reply


FIRST = dict(state="明确异常", reason="有直接证据", evidence_lines=[164, 165])
SECOND = dict(summary="需核查", scope="局部环节", evidence_lines=[164, 165],
              hypotheses=[], missing=[], next_check="检查输入")


class ReportCase(unittest.TestCase):
    def setUp(self):
        runtime = Path(__file__).resolve().parents[1] / "runtime"
        runtime.mkdir(exist_ok=True)
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir=runtime))
        self.base = Path(tmp)
        self.root = self.base / "reports"
        self.enterContext(patch.object(reporting, "ROOT", self.root))
        self.enterContext(patch.object(patrol, "ROOT", self.base / "db"))
        self.enterContext(patch.dict(os.environ, AIOPS_MODEL="test-model",
                                     AIOPS_BASE_URL="https://example.invalid", AIOPS_API_KEY="private-key"))
        conn = self.enterContext(patch("aiops.model.HTTPSConnection"))
        self.server = conn.return_value.getresponse

    def cli(self, module, *args):
        with patch.object(sys, "argv", [module.__name__, *map(str, args)]), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return module.main()

    def read_one(self, kind):
        path, = (self.root / kind).glob("*.json")
        text = path.read_text(encoding="utf-8")
        for private in ("private-key", "private-field", "Authorization", "private-error"):
            self.assertNotIn(private, text)
        return json.loads(text)


class ReportTests(ReportCase):
    def test_exclusive_and_interrupted_writes(self):
        path = reporting.detection_path()
        with self.assertRaises(ValueError), reporting.new_report(path) as stream:
            stream.write("partial")
            raise ValueError()
        self.assertFalse(path.exists())
        path.write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError), reporting.new_report(path):
            self.fail("不应打开已有文件")
        self.assertEqual(path.read_text(encoding="utf-8"), "keep")

    def test_transport_failure(self):
        self.server.side_effect = TimeoutError("private-error")
        run = reporting.AnalysisRun("analysis", 1, {}, send=True)
        result = review.review({"severity": "一般"}, client=run)
        with redirect_stderr(io.StringIO()):
            run.save(result, {})
        report = self.read_one("analysis")
        self.assertEqual(report["mode"], "fallback")
        self.assertEqual(report["calls"][0]["status"], "error")
        self.assertIsNone(report["usage"]["total_tokens"])
        self.assertFalse(self.read_one("evaluation")["passed"])


@unittest.skipUnless(LOG.is_file(), "未提供本地回归日志")
class WorkflowTests(ReportCase):
    def prepare_patrol(self):
        with closing(patrol.connect(patrol.ROOT)) as db:
            patrol.inspect_file(db, patrol.ROOT, dict(id="test", encoding="utf-8-sig"), LOG)
        self.enterContext(patch.object(patrol, "projects", return_value={"test": {"owner": "local"}}))

    def test_scan_and_review(self):
        for _ in range(2):
            self.cli(detect, LOG)
        one, two = (self.root / "detection").glob("*.jsonl")
        self.assertEqual(one.read_bytes(), two.read_bytes())
        self.cli(review, one, "--event", 1)
        self.server.assert_not_called()
        self.assertFalse((self.root / "analysis").exists())
        self.server.return_value = response(SECOND, 10)
        self.cli(review, one, "--event", 1, "--send")
        report = self.read_one("analysis")
        metrics = self.read_one("evaluation")
        self.assertEqual(report["source"]["report"], one.name)
        self.assertEqual(report["result"]["model_review"], SECOND)
        self.assertEqual(report["model"], "test-model")
        self.assertEqual(report["run_id"], metrics["run_id"])
        self.assertTrue((self.root / metrics["report"]).is_file())
        self.assertNotIn("result", metrics)
        self.assertEqual(metrics["usage"]["total_tokens"], 12)
        self.assertTrue(metrics["passed"])

    def test_local_and_preview(self):
        self.prepare_patrol()
        self.cli(patrol, "show", "--id", 1, "--preview")
        self.assertFalse(self.root.exists())
        self.cli(patrol, "show", "--id", 1)
        self.server.assert_not_called()
        report = self.read_one("dual-agent")
        self.assertEqual(report["mode"], "local")
        self.assertEqual(report["call_count"], 0)
        self.assertFalse((self.root / "evaluation").exists())

    def test_dual_success(self):
        self.prepare_patrol()
        self.server.side_effect = [response(FIRST, 15), response(SECOND, 30)]
        self.assertEqual(self.cli(patrol, "show", "--id", 1, "--send"), 0)
        report = self.read_one("dual-agent")
        self.assertEqual(report["result"]["recognition"], FIRST)
        self.assertEqual(report["result"]["diagnosis"], SECOND)
        metrics = self.read_one("evaluation")
        self.assertEqual(metrics["usage"]["total_tokens"], 49)
        self.assertEqual([c["stage"] for c in metrics["calls"]], ["recognition", "diagnosis"])
        self.assertEqual(len({c["prompt_version"] for c in metrics["calls"]}), 2)

    def test_second_invalid(self):
        self.prepare_patrol()
        self.server.side_effect = [response(FIRST, 15), response({"private-error": "invalid"})]
        self.assertEqual(self.cli(patrol, "show", "--id", 1, "--send"), 1)
        report = self.read_one("dual-agent")
        self.assertEqual(report["mode"], "fallback")
        self.assertEqual([c["status"] for c in report["calls"]], ["validated", "invalid"])
        self.assertIsNone(report["usage"]["total_tokens"])
        self.assertFalse(self.read_one("evaluation")["passed"])
