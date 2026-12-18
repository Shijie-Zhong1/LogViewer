"""按模块与业务信号联合初筛。严重度表示复核优先级，不能代替调度终态。"""
import re
from dataclasses import dataclass
from .parser import Record

STAGES = {
    "job_full_process.py": "全流程调度",
    "data_handler.py": "数据校验",
    "retrieve_sequence_constructor.py": "序列构造",
    "feature_generate_main.py": "特征生成",
    "poultry_performance_algo.py": "性能预测",
    "baseline_algo.py": "性能预测",
    "prop_prediction_moe_algo.py": "性能预测",
    "avg_wgt_prediction_moe_algo.py": "性能预测",
    "algorithm_baseline_feature_ground_true_sample_dataset.py": "预测数据准备",
    "algorithm_baseline_index_sample_dataset.py": "预测数据准备",
    "prop_index_sample_dataset.py": "预测数据准备",
    "avg_wgt_index_sample_dataset.py": "预测数据准备",
    "retrieve_sequence_utils.py": "序列构造",
    "performance_output_table.py": "结果表生成",
    "upload.py": "结果上传",
    "logger.py": "日志初始化",
    "optimized_subsides_main.py": "补贴测算",
    "base_subsidies.py": "补贴测算",
    "subsidy_util.py": "补贴测算",
    "planning_main.py": "物价规划",
    "planning_main_multiprocess.py": "物价规划",
    "docplex_solver.py": "模型求解",
    "conflict_detector.py": "冲突检测",
}


@dataclass(frozen=True)
class Rule:
    code: str
    name: str
    severity: str
    check: str


TABLE = Rule("TABLE_EMPTY", "关键标准表为空", "严重", "查对应分区的行数、上游同步结果和任务结束标志。")
SOLVER = Rule("INFEASIBLE", "整数规划不可行", "严重", "核对这一轮的约束冲突报告、输入边界及备用方案是否产出。")
POOL = Rule("POOL_BROKEN", "进程池异常终止", "严重", "查子进程退出码、首个异常堆栈及剩余任务完成情况。")
ABORT = Rule("FLOW_ABORT", "主流程异常中断", "严重", "核对同次运行最早的异常及最终产出。")
SEQUENCE = Rule("NEGATIVE_SEQUENCE", "回收序列构造失败（非负校验）", "一般", "核对该对象的回收数量和重量原始值，再查是否跳过、补算或使用默认序列。")
WORKER = Rule("WORKER_FAILURE", "局部工作进程失败", "一般", "确认失败子任务、重试结果和其他任务的产出。")
FILTER = Rule("RULE_FILTER", "品种规则被过滤", "提示", "核对品种映射和被删规则是否影响有效对象。")
UNKNOWN = Rule("UNCLASSIFIED", "未归类异常信号", "待确认", "结合运行编号、堆栈和任务结束标志确认范围。")
WARNING = Rule("WARNING", "未归类警告", "提示", "复查警告及对应业务产出。")
EXIT = Rule("NONZERO_EXIT", "进程非零退出", "待确认", "核对失败进程、调度终态和重试结果。")
SHORT = Rule("OUTPUT_SHORT", "成功数量低于预期", "一般", "核对统计口径、未完成对象和后续补传情况。")
RULES = {r.code: r for r in (TABLE, SOLVER, POOL, ABORT, SEQUENCE, WORKER, FILTER, UNKNOWN, WARNING, EXIT, SHORT)}
EXIT_CODE = re.compile(r"\bexit_code\s*[=:]\s*(-?\d{1,10})\b", re.I)
EXPECTED = re.compile(r"(?:\bexpected|预期数量|应处理数量)\s*[:=：]\s*(\d{1,15})(?!\d|[.,]\d)", re.I)
SUCCESS = re.compile(r"(?:\bsucceeded|成功数量|成功处理数量)\s*[:=：]\s*(\d{1,15})(?!\d|[.,]\d)", re.I)

FAIL = re.compile(r"失败|异常退出|意外退出|failed\b", re.I)
NEGATIVE = re.compile(r"负值|负数|为负|小于\s*0|<\s*0|=\s*-\d")
INFEASIBLE = re.compile(r"\binteger\s+infeasible\b", re.I)
ABORTED = re.compile(r"未处理异常|未捕获异常|异常中断|全流程失败|主流程失败|unhandled exception", re.I)
DENIAL = re.compile(r"未发生异常|未发现异常|无未处理异常|无异常|无失败|未失败|失败(?:数|次数)?\s*[:=：]\s*0(?!\d)|\bnot\s+integer\s+infeasible", re.I)


def classify(record: Record) -> Rule | None:
    # 只有模块和对应现象同时满足才分到具体业务类。无法识别的 ERROR 仍然保留。
    module = record.module
    text = record.body()
    warning = record.level in {"WARNING", "WARN"}
    if module == "data_handler.py" and re.search(r"标准表.{0,40}(?:为空|无数据|空表)", text):
        if re.search(r"中断|终止|退出|无法继续|流程失败", text):
            return TABLE
        return UNKNOWN  # 空表未必阻断了后续环节
    if module == "docplex_solver.py" and INFEASIBLE.search(text) and not DENIAL.search(text):
        return SOLVER
    if module == "optimized_subsides_main.py" and re.search(
        r"BrokenProcessPool|process (?:in the process pool )?was terminated abruptly|"
        r"(?:子进程|进程池).{0,50}(?:意外退出|异常退出|异常终止|意外终止|崩溃)", text, re.I
    ):
        return POOL
    if module in {"job_full_process.py", "planning_main.py"} and ABORTED.search(text) and not DENIAL.search(text):
        return ABORT
    if (module == "retrieve_sequence_constructor.py" and NEGATIVE.search(text)
            and "回收" in text and "失败" in text and not DENIAL.search(text)):
        return SEQUENCE
    if module == "planning_main_multiprocess.py" and FAIL.search(text) and not DENIAL.search(text):
        if re.search(r"工作进程|子任务|子进程|worker", text, re.I):
            return WORKER
    if module == "subsidy_util.py" and warning and "品种" in text and "规则" in text:
        if re.search(r"无法匹配|未匹配|匹配失败|找不到", text) and re.search(r"删除|过滤|移除", text):
            return FILTER
    if any(int(code) for code in EXIT_CODE.findall(record.message)):
        return EXIT
    if "expected" in record.message.lower() or "数量" in record.message:
        expected, success = EXPECTED.findall(record.message), SUCCESS.findall(record.message)
        if len(expected) == len(success) == 1 and int(expected[0]) > int(success[0]):
            return SHORT
    if record.level in {"ERROR", "FATAL", "CRITICAL", "EXCEPTION", "UNKNOWN"} or record.trace:
        return UNKNOWN
    if FAIL.search(text) and not DENIAL.search(text):
        return UNKNOWN
    if warning:
        return WARNING
    return None


# 两层日志可能分别记录校验失败和带对象的调用方失败。只配对方向明确的两种消息。
GENERIC = re.compile(r"^构造回收序列失败\s*[:：]\s*(.+)$")
OBJECT = re.compile(r"^构造鸡群.+?的回收序列失败\s*[:：]\s*(.+)$")


def same_sequence_failure(first: Record, second: Record) -> bool:
    if not (first.module == second.module == "retrieve_sequence_constructor.py"
            and first.level == second.level == "ERROR"
            and first.time and first.time == second.time
            and first.source != second.source and first.line + 1 == second.line
            and first.line == first.last and second.line == second.last
            and not (first.truncated or second.truncated)):
        return False
    inner = GENERIC.fullmatch(first.message.strip())
    outer = OBJECT.fullmatch(second.message.strip())
    return bool(inner and outer and inner[1] == outer[1] and NEGATIVE.search(inner[1]))
