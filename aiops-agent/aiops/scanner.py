"""物理记录 → 同一报错的分层记录 → 限时归并。原始消息不写入报告。"""
from collections import OrderedDict
from datetime import datetime
from hashlib import sha256

from .parser import Record, Stats, milestone, records
from .rules import GENERIC, OBJECT, SEQUENCE, STAGES, classify, same_sequence_failure

MAX_GROUPS = 256
WINDOW_SECONDS = 300


def candidates(lines, stats, observe=None):
    """最多暂存一条通用失败。未配对时必须交还，包括文件末尾。"""
    batch = 0
    waiting = None
    for row in records(lines, stats):
        if observe:
            observe(row)
        rule = classify(row)
        if waiting:
            if rule == SEQUENCE and same_sequence_failure(waiting, row):
                yield batch, rule, (waiting, row)
                waiting = None
                continue
            yield batch, SEQUENCE, (waiting,)
            waiting = None
        mark = milestone(row)
        if mark:
            stats.milestones[mark] = row.line
            if mark == "batch_start":
                batch += 1
        if rule == SEQUENCE and GENERIC.fullmatch(row.message.strip()):
            waiting = row
        elif rule:
            yield batch, rule, (row,)
    if waiting:
        yield batch, SEQUENCE, (waiting,)


def location(row: Record, rule):
    role = "record"
    if rule == SEQUENCE:
        if OBJECT.fullmatch(row.message.strip()):
            role = "object"
        elif GENERIC.fullmatch(row.message.strip()):
            role = "validation"
    return {
        "line": row.line, "end_line": row.last, "source_line": row.source,
        "level": row.level, "role": role, "traceback": row.trace,
    }


def fingerprint(batch, rule, rows):
    # 对象 ID 和运行编号仍参与本地比较，避免不同对象只因错误模板相同而被合并。
    return (batch, rule.code, tuple(
        (r.module, r.source, r.level, sha256(r.body().encode()).digest()) for r in rows
    ))


def events(lines, filename: str, stats: Stats, window=WINDOW_SECONDS, observe=None):
    """输出同文件内的相似事件组。组数和重复条数均不能代表故障对象数。"""
    pending = OrderedDict()
    for batch, rule, rows in candidates(lines, stats, observe):
        row = rows[0]
        try:
            start = datetime.fromisoformat(row.time) if row.time else None
        except ValueError:
            start = None
        truncated = any(r.truncated for r in rows)
        key = fingerprint(batch, rule, rows)
        if start is None or truncated or not window:
            key += (row.line,)
        if key in pending:
            first, old = pending[key]
            if 0 <= (start - first).total_seconds() <= window:
                old["occurrences"] += 1
                old["matched_records"] += len(rows)
                old["last_time"] = row.time
                old["last_log_line"] = rows[-1].last
                if len(old["sample_lines"]) < 10:
                    old["sample_lines"].append(row.line)
                continue
            yield pending.pop(key)[1]
        if len(pending) >= MAX_GROUPS:
            yield pending.popitem(last=False)[1][1]
        item = {
            "file": filename, "log_line": row.line, "end_line": rows[-1].last,
            "time": row.time, "module": row.module, "stage": STAGES.get(row.module, "待确认"),
            "rule": rule.code, "category": rule.name, "severity": rule.severity,
            "next_check": rule.check, "task_result": "待确认",
            "matched_records": len(rows), "occurrences": 1, "last_time": row.time,
            "last_log_line": rows[-1].last, "sample_lines": [row.line], "truncated": truncated,
            "evidence": [location(r, rule) for r in rows],
        }
        pending[key] = (start, item)
    for _, item in pending.values():
        yield item
