"""读取扫描报告，默认只显示模型将收到的内容。显式 --send 才发起一次请求。"""
import argparse
import json
from http.client import HTTPException
from pathlib import Path

from aiops.report import load_event
from aiops.reporting import AnalysisRun
from aiops.model import chat, messages, project, validate, configure_deepseek


def review(facts, client=chat):
    result = {"severity": facts["severity"], "task_result": "待确认", "model_review": None}
    try:
        content = client(messages(facts))
        result["model_review"] = validate(json.loads(content), facts)
    except (OSError, HTTPException, ValueError, LookupError, TypeError, RuntimeError, RecursionError) as exc:
        # 不输出供应商响应、密钥或请求体。
        result["notice"] = f"{type(exc).__name__}，请核对接口配置和返回格式，保留规则结果并人工复核。"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="detect.py 生成的完整 JSONL")
    parser.add_argument("--event", type=int, required=True, help="报告内的事件组 ID")
    parser.add_argument("--send", action="store_true", help="向已配置的模型服务发送当前组的筛选字段")
    parser.add_argument("--deepseek", action="store_true", help="使用 DeepSeek Flash，发送前交互输入密钥")
    args = parser.parse_args()
    try:
        facts = project(*load_event(args.report, args.event))
    except (OSError, ValueError, LookupError, TypeError):
        parser.error("报告路径、格式或编号有误，请检查文件末行的 summary 和事件编号。")
    if not args.send:
        system, user = messages(facts)
        print("离线预览 · 未请求模型", system["content"], sep="\n")
        print(json.dumps(json.loads(user["content"]), ensure_ascii=False, indent=2))
        return
    if args.deepseek:
        configure_deepseek()
    try:
        run = AnalysisRun("analysis", args.event, {"report": args.report.name}, send=True)
        result = review(facts, client=run)
        try:
            run.save(result, facts)
        finally:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except OSError as exc:
        parser.error(f"报告目录或文件写入失败，请检查权限和磁盘空间。{exc}")
    if result["model_review"] is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
