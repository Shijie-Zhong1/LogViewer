"""本机扫描预测与规划日志，自动保存 JSONL 报告，不调用模型。"""
import argparse
import json
from collections import Counter
from dataclasses import fields
from pathlib import Path

from aiops.parser import Stats
from aiops.scanner import WINDOW_SECONDS, events

from aiops.report import SCHEMA
from aiops.reporting import detection_path, new_report
MARKS = {"batch_start": "批次开始", "sequence_end": "序列构造完成",
         "planning_end": "规划阶段结束", "upload_start": "开始上传", "upload_end": "上传阶段结束"}


def files_for(path):
    if path.is_dir():
        return sorted(p for p in path.rglob("*.log") if p.is_file() and not p.is_symlink())
    return [path] if path.is_file() else []


def run(path, encoding="utf-8-sig", output=None, limit=20, window=WINDOW_SECONDS):
    files = files_for(path)
    if not files:
        raise ValueError("未找到日志，请指定文件或含 .log 的目录。")
    totals, levels, grades, rules = Counter(), Counter(), Counter(), Counter()
    unreadable = groups = matches = occurrences = 0

    def write(kind, **fields):
        if output is not None:
            print(json.dumps({"type": kind, "schema": SCHEMA, **fields}, ensure_ascii=False), file=output)

    for file in files:
        name = file.relative_to(path).as_posix() if path.is_dir() else file.name
        stats = Stats()
        with file.open(encoding=encoding, errors="strict") as lines:
            for event in events(lines, name, stats, window):
                groups += 1
                matches += event["matched_records"]
                occurrences += event["occurrences"]
                grades[event["severity"]] += 1
                rules[event["rule"]] += 1
                write("event", id=groups, **event)
                if groups <= limit:
                    positions = "、".join(f"{x['line']}→{x['source_line'] or '?'}" for x in event["evidence"])
                    print(f"#{groups} [{event['severity']}] {event['stage']} · {event['category']}  "
                          f"{name} / {event['module']}  日志行→源码行 {positions}")
                    print(f"  命中 {event['matched_records']} 条，候选事件 {event['occurrences']} 次。"
                          f"任务结果待确认。{event['next_check']}")
        counts = {field.name: getattr(stats, field.name) for field in fields(stats)}
        counts["levels"] = dict(stats.levels)
        write("file", file=name, **counts)
        levels.update(stats.levels)
        totals.update({key: n for key, n in counts.items() if isinstance(n, int)})
        if not stats.headers:
            unreadable += 1
            print(f"需复核格式：{name} 未解析到标准日志头。")
        if len(files) == 1 and stats.milestones:
            marks = sorted(stats.milestones.items(), key=lambda pair: pair[1])
            print("文件内阶段标记（各取最后一处） " + "，".join(f"{MARKS[k]} L{n}" for k, n in marks))
            if stats.milestones.get("upload_start", 0) > stats.milestones.get("upload_end", 0):
                print("最后一次上传开始之后未识别到上传结束标记，需核查目标端或调度记录。")

    summary = dict(files=len(files), **totals, levels=dict(levels), files_without_headers=unreadable,
                   matches=matches, occurrences=occurrences, groups=groups, window_seconds=window,
                   by_severity=dict(grades), by_rule=dict(rules))
    write("summary", **summary)
    print(f"{len(files)} 个文件 / {totals['lines']} 行 / {totals['headers']} 条标准记录 / "
          f"{totals['continuations']} 行续文 / {totals['unparsed']} 行无法归入标准格式")
    print(f"命中 {matches} 条 → {occurrences} 次候选事件 → {groups} 组  "
          + "  ".join(f"{key} {grades[key]}" for key in ("严重", "一般", "提示", "待确认")))
    if groups > limit:
        print(f"终端只列前 {limit} 组，可用 --limit 调整。")
    if not groups:
        print("未发现当前规则覆盖的信号，任务是否成功仍需产出证据。")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="日志文件或递归扫描的目录")
    parser.add_argument("--encoding", default="utf-8-sig", help="默认 UTF-8，兼容 BOM")
    parser.add_argument("--limit", type=int, default=20, help="终端显示组数上限")
    parser.add_argument("--window", type=int, default=WINDOW_SECONDS, help="重复归并秒数，0 关闭重复归并")
    parser.add_argument("--out", type=Path, help="自定义 .jsonl 路径，默认在 reports/detection 下新建文件")
    args = parser.parse_args()
    if args.limit < 0 or args.window < 0 or (args.out and args.out.suffix.lower() != ".jsonl"):
        parser.error("上限与窗口必须非负，报告文件名须以 .jsonl 结尾。")
    try:
        if not args.path.exists():
            parser.error("输入路径不存在。")
        path = args.out or detection_path()
        with new_report(path) as output:
            summary = run(args.path, args.encoding, output, args.limit, args.window)
    except (OSError, ValueError, LookupError) as exc:
        parser.error(f"{exc}。报告末行须为 summary，中断后请另选文件名重跑。")
    print(f"规则识别报告 {path.resolve()}")
    if summary["files_without_headers"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
