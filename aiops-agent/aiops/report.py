"""扫描报告的版本和逐行读取逻辑。"""
import json

SCHEMA = "predict/1"


def load_event(path, event_id):
    event = marks = last = None
    count = 0
    with path.open(encoding="utf-8-sig") as report:
        for line in report:
            last = json.loads(line)
            if not isinstance(last, dict) or last.get("schema") != SCHEMA:
                raise ValueError("无法识别报告版本")
            if last["type"] == "event":
                count += 1
                if last["id"] != count:
                    raise ValueError("事件编号不连续")
                if count == event_id:
                    event = last
            elif last["type"] == "file" and event and last["file"] == event["file"]:
                marks = last["milestones"]
    if not last or last["type"] != "summary" or last["groups"] != count:
        raise ValueError("报告不完整，请重新扫描")
    if not event or not isinstance(marks, dict):
        raise ValueError("无对应事件或缺少文件统计")
    return event, marks
