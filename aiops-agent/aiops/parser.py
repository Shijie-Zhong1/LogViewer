"""把物理行还原为日志记录。保留堆栈首尾和行号，避免加载整份文件。"""
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Iterable, Iterator

HEADER = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d[,.]\d{1,6})\s+"
    r"(?P<module>[^\s\[]+\.py)\s*\[line:\s*(?P<source>\d{1,9})\]\s*"
    r"(?P<level>[A-Za-z]+)\s*[:：]\s*(?P<message>.*)$"
)
TRACE = "Traceback (most recent call last)"
LOOSE_ERROR = re.compile(r"\b(?:ERROR|FATAL|CRITICAL)\b|^\w+(?:Error|Exception):", re.ASCII)


@dataclass(slots=True)
class Stats:
    lines: int = 0
    headers: int = 0
    continuations: int = 0
    unparsed: int = 0
    blank: int = 0
    levels: Counter = field(default_factory=Counter)
    milestones: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class Record:
    line: int
    time: str | None
    module: str
    source: int | None
    level: str
    message: str
    head: list = field(default_factory=list)
    tail: deque = field(default_factory=lambda: deque(maxlen=4))
    trace: bool = False
    truncated: bool = False
    last: int = 0

    def append(self, n: int, text: str):
        # 最多存前四行、后四行，每行取首尾。异常类型常在堆栈最后一行。
        if len(text) > 500:
            text = text[:320] + " … " + text[-175:]
            self.truncated = True
        if len(self.head) < 4:
            self.head.append((n, text))
        else:
            if len(self.tail) == self.tail.maxlen:
                self.truncated = True
            self.tail.append((n, text))
        self.last = n
        self.trace |= TRACE in text

    def body(self):
        """仅用于进程内匹配和计算指纹。报告中只保存原文件定位信息。"""
        if self.line == self.last:
            return self.message
        return "\n".join([self.message, *(s for n, s in [*self.head, *self.tail] if n != self.line)])


def records(lines: Iterable[str], stats: Stats) -> Iterator[Record]:
    """遇到下一条带时间戳记录时才结束上一条，文件末尾要单独交出最后一条。"""
    current = None
    for n, raw in enumerate(lines, stats.lines + 1):
        stats.lines = n
        text = raw.rstrip("\r\n")
        if n == 1:
            text = text.removeprefix("\ufeff")
        if not text.strip():
            stats.blank += 1
            continue
        header = HEADER.match(text)
        if header:
            if current:
                yield current
            stats.headers += 1
            module = re.split(r"[\\/]", header["module"])[-1]
            current = Record(n, header["time"], module, int(header["source"]),
                             header["level"].upper(), header["message"])
            stats.levels[current.level] += 1
        elif current and (
            (current.trace and not re.match(r"^\d{4}-\d\d-\d\d[ T]", text))
            or (TRACE in text and current.level in {"ERROR", "CRITICAL", "FATAL", "EXCEPTION"})
            or text.startswith((" ", "\t"))
        ):
            stats.continuations += 1
        else:
            # 无头堆栈不冒用前一条 INFO 的模块。未知格式计数单列，便于定位适配问题。
            stats.unparsed += 1
            if current:
                yield current
                current = None
            if TRACE not in text and not LOOSE_ERROR.search(text):
                continue
            current = Record(n, None, "未知", None, "UNKNOWN", text)
        current.append(n, text)
    if current:
        yield current


def milestone(row: Record) -> str | None:
    """只记同文件里明确出现的阶段标记，不据此认定失败对象恢复。"""
    if row.level != "INFO":
        return None
    if row.module == "job_full_process.py":
        if "待执行的预测任务" in row.message:
            return "batch_start"
        if "物价规划流程运行结束" in row.message:
            return "planning_end"
    if row.module == "retrieve_sequence_constructor.py" and "回收序列构造完成" in row.message:
        return "sequence_end"
    if row.module == "upload.py":
        if "开始上传数据" in row.message:
            return "upload_start"
        if "全部上传完成" in row.message or "上传流程运行结束" in row.message:
            return "upload_end"
    return None
