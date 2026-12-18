"""多项目巡检。使用 projects / once / watch / list / show / verify 管理本地作业。"""
import argparse
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zipfile import BadZipFile

from detect import files_for
from aiops.agents import analyze, recognition_request, diagnosis_request
from aiops.model import project, configure_deepseek
from aiops.reporting import AnalysisRun
from aiops.patrol import archive, connect, inspect_file, verify

HERE = Path(__file__).resolve().parent
ROOT = HERE / "runtime"
FAILURES = (OSError, ValueError, LookupError, sqlite3.Error, BadZipFile)


def projects(config):
    doc = json.loads(config.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict) or not isinstance(doc.get("projects"), list) or not doc["projects"]:
        raise ValueError("需要非空 projects 数组")
    result = {}
    for raw in doc["projects"]:
        if not isinstance(raw, dict):
            raise ValueError("每个项目应为对象")
        item = dict(enabled=True, encoding="utf-8-sig", data=None)
        item.update(raw)
        if set(item) - {"id","name","owner","logs","data","enabled","encoding","interval_seconds","daily_at"}:
            raise ValueError("项目配置含不支持的字段")
        for field in ("id","name","logs","owner"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError("缺少项目字段 " + field)
        key = item["id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key) or key in result:
            raise ValueError("项目 id 重复或格式无效")
        if type(item["enabled"]) is not bool or item["encoding"] not in ("utf-8", "utf-8-sig", "gb18030"):
            raise ValueError("enabled 或 encoding 无效")
        if ("interval_seconds" in item) == ("daily_at" in item):
            raise ValueError("interval_seconds 和 daily_at 必须选择一个")
        if "interval_seconds" in item:
            sec = item["interval_seconds"]
            if type(sec) is not int or not 1 <= sec <= 31536000:
                raise ValueError("巡检间隔无效")
        elif not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(item["daily_at"])):
            raise ValueError("daily_at 应为 HH:MM")
        for field in ("logs", "data"):
            if item[field] is not None:
                if not isinstance(item[field], str) or not item[field].strip():
                    raise ValueError("路径无效")
                item[field] = str((config.parent / item[field]).resolve())
        result[key] = item
    return result


def next_due(p, now, initial=False):
    if "interval_seconds" in p:
        return now if initial else now + p["interval_seconds"]
    h, m = map(int, p["daily_at"].split(":"))
    target = datetime.fromtimestamp(now).replace(hour=h, minute=m, second=0, microsecond=0)
    if target.timestamp() <= now and not (initial and now < target.timestamp() + 60):
        target += timedelta(days=1)
    return target.timestamp()


def inspect_project(db, root, p):
    paths = files_for(Path(p["logs"]))
    result = dict(project=p["id"], files=len(paths), lines=0, changed=0, pending=0,
                  rotated=0, unparsed=0, errors=[])
    if not paths:
        result["errors"].append("没有可读日志文件")
    for path in paths:
        try:
            counts = inspect_file(db, root, p, path)
            for key, n in counts.items():
                result[key] += n
        except FAILURES as exc:
            result["errors"].append(f"{path.name} {type(exc).__name__}：请检查文件、格式、编码或备份权限")
    return result


def tick(db, root, selected, now):
    for p in selected:
        if not p["enabled"]:
            continue
        key = p["id"]
        schedule = json.dumps(p, sort_keys=True)
        with db:
            row = db.execute("SELECT * FROM schedules WHERE project=?", (key,)).fetchone()
            if not row or row["schedule"] != schedule:
                due = next_due(p, now, initial=True)
                db.execute("INSERT OR REPLACE INTO schedules VALUES(?,?,?,NULL)", (key, schedule, due))
            else:
                due = row["due"]
        if due > now:
            continue
        try:
            result = inspect_project(db, root, p)
        except FAILURES as exc:
            result = {"project": key, "errors": [type(exc).__name__]}
        print(json.dumps(result, ensure_ascii=False), flush=True)
        with db:
            db.execute("UPDATE schedules SET due=?,last_result=? WHERE project=?",
                       (next_due(p, now), json.dumps(result), key))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["projects","once","watch","list","show","verify"])
    parser.add_argument("--config", type=Path, default=HERE / "projects.json")
    parser.add_argument("--project", help="只选择一个项目 ID")
    parser.add_argument("--id", type=int, help="巡检库事件编号")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send", action="store_true", help="仅 show 时显式执行两次模型调用")
    mode.add_argument("--preview", action="store_true", help="仅 show 时离线预览两阶段请求")
    parser.add_argument("--deepseek", action="store_true", help="配合 show --send 使用 DeepSeek Flash")
    args = parser.parse_args()
    if args.deepseek and not args.send:
        parser.error("--deepseek 需配合 show --send 使用")
    if (args.send or args.preview) and args.action != "show":
        parser.error("--send 和 --preview 仅用于 show")
    if (args.id is not None) != (args.action == "show"):
        parser.error("仅 show 必须指定 --id")
    try:
        cfg = projects(args.config.resolve())
        if args.project and args.project not in cfg:
            parser.error("未知项目 ID")
        selected = [cfg[args.project]] if args.project else list(cfg.values())
        if args.action == "projects":
            print(json.dumps(selected, ensure_ascii=False, indent=2))
            return
        with closing(connect(ROOT)) as db:
            if args.action in ("once","watch"):
                active = [p for p in selected if p["enabled"]]
                if not active:
                    parser.error("无启用项目")
                if args.action == "watch":
                    print("前台定时巡检，Ctrl+C 退出。", flush=True)
                    while True:
                        tick(db, ROOT, active, time.time())
                        time.sleep(1)
                failed = False
                for p in active:
                    result = inspect_project(db, ROOT, p)
                    print(json.dumps(result, ensure_ascii=False))
                    failed |= bool(result["errors"])
                return int(failed)
            verified = 0
            for row in db.execute("SELECT * FROM incidents ORDER BY id DESC"):
                if row["project"] not in cfg or (args.project and row["project"] != args.project):
                    continue
                event = json.loads(row["event"])
                if args.action == "list":
                    print(row["id"], row["project"], event["file"], event["log_line"],
                          event["severity"], event["category"], row["updated"], "UTC")
                    continue
                if args.id is not None and row["id"] != args.id:
                    continue
                path = archive(ROOT, row["digest"])
                verify(path, row["digest"])
                verified += 1
                if args.action == "show":
                    analysis = json.loads(row["analysis"])
                    marks = json.loads(row["marks"])
                    facts = project(event, marks)
                    if args.preview:
                        for req in [recognition_request(facts), diagnosis_request(facts, analysis["recognition"])]:
                            print(req[0]["content"])
                            print(json.dumps(json.loads(req[1]["content"]), ensure_ascii=False, indent=2))
                        return
                    if args.deepseek:
                        configure_deepseek()
                    source = dict(project=row["project"], updated=row["updated"])
                    run = AnalysisRun("dual-agent", row["id"], source, send=args.send)
                    if args.send:
                        analysis = analyze(event, marks, client=run)
                    try:
                        run.save(analysis, facts)
                    finally:
                        detail = dict(id=row["id"], project=row["project"],
                                      owner=cfg[row["project"]]["owner"], backup=str(path),
                                      event=event, analysis=analysis)
                        print(json.dumps(detail, ensure_ascii=False, indent=2))
                    return int(analysis["mode"] == "fallback")
            if args.action == "show":
                parser.error("查不到该事件")
            if args.action == "verify":
                print(f"已校验 {verified} 条事件的异常日志备份")
    except KeyboardInterrupt:
        print("巡检已停止")
    except FAILURES as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
