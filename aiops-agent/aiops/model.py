"""单次模型复核。只允许将映射后的枚举值、行号、计数交给模型。"""
import json
import os
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from .rules import RULES, STAGES

PROMPT = Path(__file__).with_name("prompt_v1.txt")
ROLES = {"validation": "回收序列非负校验失败",
         "object": "同类失败包含对象信息", "record": "规则命中"}
LANDMARKS = {"sequence_end": "序列构造完成标记", "planning_end": "规划结束标记",
             "upload_start": "上传开始标记", "upload_end": "上传结束标记"}
LEVELS = {"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "EXCEPTION", "FATAL", "CRITICAL"}


def positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("行号和计数须为正整数")
    return value


def project(event, marks):
    """从允许的常量表重建请求，不拼接原文、对象、文件名、时间戳或任意报告字段。"""
    rule = RULES[event["rule"]]
    evidence = []
    for ref in event["evidence"]:
        level = ref["level"] if ref["level"] in LEVELS else "未知"
        evidence.append(dict(line=positive(ref["line"]), signal=ROLES[ref["role"]],
                             level=level, traceback=ref["traceback"] is True))
    if not 1 <= len(evidence) <= 2:
        raise ValueError("证据数无效")
    later = []
    # 同文件后续阶段只供参考。若有更晚的批次开始，不能把其阶段信息带入当前事件。
    last = positive(event["end_line"])
    if marks.get("batch_start", 0) <= last:
        for key, label in LANDMARKS.items():
            if key in marks and positive(marks[key]) > last:
                later.append(dict(line=marks[key], signal=label))
    return dict(stage=STAGES.get(event["module"], "待确认"), category=rule.name,
                severity=rule.severity, matched_records=positive(event["matched_records"]),
                occurrences=positive(event["occurrences"]), evidence=evidence,
                later_in_file=sorted(later, key=lambda x: x["line"]))


def messages(facts):
    return [{"role": "system", "content": PROMPT.read_text(encoding="utf-8-sig").strip()},
            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}]


def configure_deepseek():
    """仅为本次命令设置服务地址和密钥，不复用其他服务的凭证。"""
    from getpass import getpass
    import sys
    if not sys.stdin.isatty():
        raise SystemExit("请在交互式终端内输入密钥。")
    key = getpass("DeepSeek API Key（输入隐藏，仅本次有效）: ").strip()
    if not key:
        raise SystemExit("未输入密钥，已取消。")
    os.environ.update(AIOPS_BASE_URL="https://api.deepseek.com",
                      AIOPS_MODEL="deepseek-flash", AIOPS_API_KEY=key)


def chat(request, *, metrics=None):
    """兼容 Chat Completions，直接连接配置的服务，禁止重定向。"""
    model = os.getenv("AIOPS_MODEL", "").strip()
    base = urlsplit(os.getenv("AIOPS_BASE_URL", "").strip())
    key = os.getenv("AIOPS_API_KEY", "").strip()
    if not model or not base.hostname or base.username is not None or base.query or base.fragment:
        raise ValueError("检查 AIOPS_BASE_URL 与 AIOPS_MODEL")
    if base.scheme == "https":
        connection = HTTPSConnection
    elif base.scheme == "http" and base.hostname in {"127.0.0.1", "::1", "localhost"}:
        connection = HTTPConnection
    else:
        raise ValueError("非回环地址必须使用 HTTPS")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    body = json.dumps(dict(model=model, messages=request, temperature=0, stream=False)).encode()
    conn = connection(base.hostname, base.port, timeout=45)
    try:
        conn.request("POST", base.path.rstrip("/") + "/chat/completions", body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"模型接口返回 HTTP {response.status}")
        raw = response.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("响应过长")
        data = json.loads(raw)
        if metrics is not None and isinstance(data, dict):
            usage = data.get("usage")
            if isinstance(usage, dict):
                for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    value = usage.get(name)
                    if type(value) is int and value >= 0:
                        metrics[name] = value
        return data["choices"][0]["message"]["content"]
    finally:
        conn.close()


def validate(answer, facts):
    """验证字段和证据归属。不能验证模型给出的所有因果推断。"""
    keys = {"summary", "scope", "evidence_lines", "hypotheses", "missing", "next_check"}
    if not isinstance(answer, dict) or set(answer) != keys:
        raise ValueError("输出字段不符合约定")
    if answer["scope"] not in ("单个对象", "局部环节", "全流程", "待确认"):
        raise ValueError("影响范围无效")
    if answer["scope"] == "全流程" and facts["category"] not in (RULES["FLOW_ABORT"].name, RULES["TABLE_EMPTY"].name):
        raise ValueError("全流程判断缺少依据")

    def short(text):
        return isinstance(text, str) and 0 < len(text.strip()) <= 300

    if not short(answer["summary"]) or not short(answer["next_check"]):
        raise ValueError("缺少摘要或核查建议")
    for name, limit in (("hypotheses", 2), ("missing", 5)):
        values = answer[name]
        if not isinstance(values, list) or len(values) > limit or not all(map(short, values)):
            raise ValueError("原因或缺失项格式无效")
    if answer["scope"] == "待确认" and not answer["missing"]:
        raise ValueError("待确认时需要列出信息缺口")
    allowed = {ref["line"] for ref in facts["evidence"]}
    ids = answer["evidence_lines"]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= len(allowed)
            or any(type(n) is not int or n not in allowed for n in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("引用的行号超出直接证据范围或重复")
    return answer
