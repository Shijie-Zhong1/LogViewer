"""两阶段分析。默认本地判断，模型调用由上层显式打开。"""
import json
from http.client import HTTPException
from pathlib import Path

from .model import messages, project, validate
from .rules import RULES

PROMPT = Path(__file__).with_name("recognition.txt")
ERRORS = (OSError, HTTPException, ValueError, LookupError, TypeError, RuntimeError, RecursionError)
KINDS = ("明确异常", "警告", "待确认")
HINTS = {
    "NEGATIVE_SEQUENCE": ("局部环节", "回收数量或重量可能存在负值，也可能存在读取或单位转换问题。", "对象输入和补算记录"),
    "INFEASIBLE": ("局部环节", "可能存在互相冲突的约束或超界输入。", "约束冲突报告与备用方案结果"),
    "TABLE_EMPTY": ("局部环节", "上游数据可能尚未到达，或读取了错误分区。", "目标分区行数及上游运行状态"),
    "POOL_BROKEN": ("局部环节", "子进程可能异常退出或被资源管理器终止。", "进程退出码及资源指标"),
    "WORKER_FAILURE": ("局部环节", "局部输入或工作进程可能异常。", "失败子任务的堆栈与重试记录"),
    "RULE_FILTER": ("局部环节", "品种映射可能缺失或已变更。", "被过滤规则的适用范围"),
    "OUTPUT_SHORT": ("局部环节", "可能存在部分处理失败或计数尚未汇总完成。", "统计范围及最终成功清单"),
    "NONZERO_EXIT": ("待确认", "", "进程角色、退出码含义及最终重试状态"),
    "FLOW_ABORT": ("待确认", "", "同一次运行的首个异常及调度结果"),
}


def recognize(facts, code):
    refs = facts["evidence"]
    if code in ("WARNING", "RULE_FILTER"):
        state = "警告"
    elif code == "UNCLASSIFIED":
        state = "待确认"
    else:
        state = "明确异常"
    return dict(state=state, evidence_lines=[r["line"] for r in refs],
                reason=f"{facts['stage']}命中{facts['category']}，共 {facts['matched_records']} 条记录。")


def diagnose(facts, code, recognition):
    scope, cause, missing = HINTS.get(code, ("待确认", "", "异常上下文与业务处理结果"))
    gaps = [missing, "同一次运行的最终业务产出"]
    later = [r["signal"] for r in facts["later_in_file"]]
    if "上传开始标记" in later and later[-1] == "上传开始标记":
        gaps.append("上传目标端回执")
    note = "后续有阶段标记，仍需核实是否同一次运行及是否恢复。" if later else "未确认最终影响。"
    return dict(summary=recognition["reason"] + note, scope=scope,
                evidence_lines=recognition["evidence_lines"], hypotheses=[cause] if cause else [],
                missing=gaps, next_check=RULES[code].check)


def check_recognition(value, facts):
    if not isinstance(value, dict) or set(value) != {"state", "reason", "evidence_lines"}:
        raise ValueError("识别结果字段无效")
    if value["state"] not in KINDS or not isinstance(value["reason"], str) or not 0 < len(value["reason"].strip()) <= 300:
        raise ValueError("识别结论无效")
    ids = value["evidence_lines"]
    if (not isinstance(ids, list) or any(type(n) is not int for n in ids)
            or sorted(ids) != sorted(r["line"] for r in facts["evidence"])):
        raise ValueError("识别必须覆盖全部直接证据")
    return value


def recognition_request(facts):
    return [{"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}]


def diagnosis_request(facts, first):
    payload = {**facts, "recognition": {k: first[k] for k in ("state", "evidence_lines")}}
    return messages(payload)


def analyze(event, marks, client=None):
    """第二阶段读取第一阶段的结论和受控事实。任何模型失败都保留本地结果。"""
    facts = project(event, marks)
    code = event["rule"]
    baseline = recognize(facts, code)
    result = dict(recognition=baseline, diagnosis=diagnose(facts, code, baseline),
                  mode="local", severity=facts["severity"], task_result="待确认")
    if client is None:
        return result
    try:
        first = check_recognition(json.loads(client(recognition_request(facts))), facts)
        # 仅传递枚举和校验过的证据行。模型生成的自由文本不作为下一步指令。
        second = validate(json.loads(client(diagnosis_request(facts, first))), facts)
        result.update(mode="model", recognition=first, diagnosis=second)
        if first["state"] != baseline["state"]:
            result["notice"] = "模型与规则判断不同，请人工复核。"
            result["rule_recognition"] = baseline
    except ERRORS as exc:
        result.update(mode="fallback", notice=f"{type(exc).__name__}，双阶段复核未完成，保留本地结论。")
    return result
