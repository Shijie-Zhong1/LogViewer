"""文件级事务。游标、分析和备份索引在同一 SQLite 事务中提交。"""
from array import array
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED
from .agents import analyze
from .parser import Stats
from .scanner import events


def connect(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "patrol.sqlite", timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cursors(
          project TEXT, path TEXT, state TEXT NOT NULL, PRIMARY KEY(project,path));
        CREATE TABLE IF NOT EXISTS incidents(
          id INTEGER PRIMARY KEY, project TEXT, path TEXT, generation INTEGER,
          line INTEGER, digest TEXT, event TEXT, marks TEXT, analysis TEXT,
          updated TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(project,path,generation,line));
        CREATE TABLE IF NOT EXISTS schedules(
          project TEXT PRIMARY KEY, schedule TEXT, due REAL, last_result TEXT);
    """)
    return db


def digest(data):
    return sha256(data).hexdigest()


def anchor(stream, end):
    # 只回读前后各 4 KiB，识别常见的原地截断后重写。
    stream.seek(0)
    head = stream.read(min(end, 4096))
    stream.seek(max(0, end - 4096))
    return digest(head + stream.read(min(end, 4096)))


def archive(root, key):
    return root / "evidence" / (key + ".zip")


def verify(path, key):
    with ZipFile(path) as z:
        if z.namelist() != ["evidence.log"] or digest(z.read("evidence.log")) != key:
            raise ValueError("备份校验失败")


def backup(root, data):
    key = digest(data)
    dest = archive(root, key)
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            temp = Path(tmp.name)
        try:
            with ZipFile(temp, "w", ZIP_DEFLATED) as z:
                z.writestr("evidence.log", data)
            verify(temp, key)
            os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
    verify(dest, key)
    return key


def complete_lines(stream, end, encoding, offsets):
    """固定本次读取上限。以 LF/CRLF 截断后解码，避免切开多字节字符。"""
    while offsets[-1] < end:
        raw = stream.readline(end - offsets[-1])
        if not raw.endswith(b"\n"):
            break
        offsets.append(offsets[-1] + len(raw))
        yield raw.decode(encoding, errors="strict")


def inspect_file(db, root, project, path):
    name, encoding = project["id"], project["encoding"]
    identity = (name, str(path.resolve()))
    with db, path.open("rb") as src:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT state FROM cursors WHERE project=? AND path=?", identity).fetchone()
        old = json.loads(saved[0]) if saved else {}
        st = os.fstat(src.fileno())
        size = st.st_size
        inode = f"{st.st_dev}:{st.st_ino}:{encoding}"
        continuous = bool(old and old["inode"] == inode and size >= old["end"]
                          and anchor(src, old["end"]) == old["anchor"])
        generation = old.get("generation", 0) + int(not continuous)
        if not continuous:
            old = {}
        end = old.get("end", 0)
        if size == end and continuous:
            return dict(lines=0, changed=0, pending=0, rotated=False, unparsed=0)
        # 最后一条逻辑记录可能在新一轮获得堆栈续行或上层报错。
        base = old.get("base", 0)
        offsets = array("Q", [old.get("replay", 0)])
        src.seek(offsets[0])
        stats = Stats(lines=base, milestones=old.get("marks", {}).copy())
        rewind = base
        def observe(row):
            nonlocal rewind
            rewind = row.line - 1

        changed = 0
        stream = complete_lines(src, size, encoding, offsets)
        for event in events(stream, path.name, stats, window=0, observe=observe):
            first, last = event["log_line"], event["end_line"]
            if first <= rewind + 1 <= last:
                rewind = first - 1
            pos = offsets[first - base - 1]
            length = offsets[last - base] - pos
            src.seek(pos)
            data = src.read(length)
            if len(data) != length:
                raise OSError("扫描期间文件缩短")
            src.seek(offsets[-1])
            key = backup(root, data)
            # 仅更新真正发生变化的证据。相同的尾记录不会重复入库。
            cur = db.execute("""
                INSERT INTO incidents(project,path,generation,line,digest,event)
                VALUES(?,?,?,?,?,?) ON CONFLICT(project,path,generation,line)
                DO UPDATE SET digest=excluded.digest,event=excluded.event,analysis=NULL,
                              updated=CURRENT_TIMESTAMP WHERE digest<>excluded.digest
            """, (*identity, generation, first, key, json.dumps(event, ensure_ascii=False)))
            changed += cur.rowcount

        if not offsets[-1] and size:
            return dict(lines=0, changed=0, pending=size, rotated=bool(saved), unparsed=0)
        if offsets[-1] and not stats.headers and not old:
            raise ValueError("未识别到标准日志头，未推进游标")
        current = path.stat()
        if ((current.st_dev,current.st_ino) != (st.st_dev,st.st_ino) or current.st_size < size
                or (current.st_size == size and current.st_mtime_ns != st.st_mtime_ns)
                or (continuous and anchor(src, end) != old["anchor"])):
            raise OSError("扫描期间文件被替换，稍后重试")

        # 证据和新位置一起提交。分析只选用本文件阶段标记。
        prefix = (*identity, generation)
        # 分轮追加的阶段标记也要反映在同批次已有事件中。跨批次不传播。
        new_marks = stats.milestones != old.get("marks", {})
        for entry in db.execute("""SELECT id,event FROM incidents WHERE project=? AND path=?
                                  AND generation=? AND (analysis IS NULL OR (? AND line>=?))""",
                                (*prefix, new_marks, stats.milestones.get("batch_start", 0))):
            event = json.loads(entry["event"])
            analysis = analyze(event, stats.milestones)
            db.execute("UPDATE incidents SET marks=?,analysis=? WHERE id=?",
                       (json.dumps(stats.milestones), json.dumps(analysis, ensure_ascii=False), entry["id"]))
        state = dict(inode=inode, generation=generation, end=offsets[-1], lines=stats.lines,
                     anchor=anchor(src, offsets[-1]), base=rewind, replay=offsets[rewind-base],
                     marks=stats.milestones)
        db.execute("INSERT OR REPLACE INTO cursors VALUES(?,?,?)", (*identity, json.dumps(state)))
        return dict(lines=stats.lines-old.get("lines", 0), changed=changed, pending=size-offsets[-1],
                    rotated=bool(saved and not continuous), unparsed=stats.unparsed)
