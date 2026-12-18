"""按运行保存本地报告，模型调用仅记录受控指标和校验后的结论。"""
import hashlib
import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .model import chat

ROOT = Path(__file__).resolve().parents[1] / "reports"
TOKENS = ("prompt_tokens", "completion_tokens", "total_tokens")


def run_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid4().hex[:8]


def detection_path():
    return ROOT / "detection" / f"scan-{run_id()}.jsonl"


@contextmanager
def new_report(path):
    """只清理本次独占创建且未写完的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("x", encoding="utf-8")
    try:
        with stream:
            yield stream
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def write_json(path, data, label):
    with new_report(path) as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(f"{label} {path}", file=sys.stderr)


class AnalysisRun:
    def __init__(self, kind, event_id, source, *, send):
        self.kind = kind
        self.id = run_id()
        self.event_id = event_id
        self.source = source
        self.calls = []
        self.send = send
        self.model = (os.getenv("AIOPS_MODEL", "").strip() or None) if send else None
        # 在发起付费调用之前检查输出目录。
        (ROOT / kind).mkdir(parents=True, exist_ok=True)
        if send:
            (ROOT / "evaluation").mkdir(parents=True, exist_ok=True)
        self.started_at = datetime.now().astimezone().isoformat(timespec="milliseconds")

    def __call__(self, request):
        stage = "recognition" if self.kind == "dual-agent" and not self.calls else "diagnosis"
        digest = hashlib.sha256(request[0]["content"].encode("utf-8")).hexdigest()
        call = dict(stage=stage, prompt_version=f"{stage}-v1-{digest[:12]}",
                    started_at=datetime.now().astimezone().isoformat(timespec="milliseconds"),
                    status="error", **dict.fromkeys(TOKENS))
        self.calls.append(call)
        start = time.perf_counter()
        try:
            content = chat(request, metrics=call)
            call["status"] = "received"
            return content
        finally:
            call["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 2)

    def save(self, result, facts):
        mode = result.get("mode") or ("model" if result.get("model_review") else "fallback")
        for call in self.calls:
            if call["status"] == "received":
                failed = mode == "fallback" and call is self.calls[-1]
                call["status"] = "invalid" if failed else "validated"
        # 服务未报告用量时保留未知值，避免将不完整的总量当作实际消耗。
        totals = {}
        for key in TOKENS:
            values = [call[key] for call in self.calls]
            totals[key] = None if None in values else sum(values)
        info = dict(run_id=self.id, started_at=self.started_at, event_id=self.event_id,
                    source=self.source, mode=mode, model=self.model, calls=self.calls,
                    call_count=len(self.calls), usage=totals,
                    elapsed_ms=round(sum(c["elapsed_ms"] for c in self.calls), 2))
        label = "单 Agent 分析报告" if self.kind == "analysis" else "双 Agent 分析报告"
        name = f"{self.kind}-{mode}-{self.id}-event-{self.event_id}.json"
        path = ROOT / self.kind / name
        write_json(path, dict(type=self.kind, **info, facts=facts, result=result), label)
        if self.send:
            evaluation = dict(type="evaluation", **info, workflow=self.kind,
                              report=path.relative_to(ROOT).as_posix(), passed=mode == "model")
            write_json(ROOT / "evaluation" / name, evaluation, "调用评估报告")
