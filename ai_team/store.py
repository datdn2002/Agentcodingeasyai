"""Bảng công việc dùng chung (SQLite): work items, tasks, bugs, messages, CR, yêu cầu gửi user, chi phí.

Đây là "văn phòng" của team: mọi agent đọc/ghi trạng thái qua đây, không ai giữ trạng thái trong đầu.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS work_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    mode TEXT NOT NULL,
    ref TEXT,
    instructions TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',   -- queued|running|waiting|done|failed|cancelled
    priority INTEGER DEFAULT 5,              -- nhỏ hơn = làm trước
    claimed_by TEXT,
    attempts INTEGER DEFAULT 0,
    waiting_on TEXT,                         -- json: message ids hoặc human request id
    report TEXT,                             -- json report cuối
    created_at TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT, stories TEXT, depends TEXT, grp TEXT, files TEXT,
    status TEXT DEFAULT 'todo',              -- todo|in-progress|review|qa|done|escalated|cancelled
    calls INTEGER DEFAULT 0, review_rounds INTEGER DEFAULT 0, qa_fails INTEGER DEFAULT 0,
    repeated_flags INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bugs (
    id TEXT PRIMARY KEY, task_id TEXT, story TEXT, severity TEXT, title TEXT,
    status TEXT DEFAULT 'open', reopened INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS stories (
    id TEXT PRIMARY KEY, status TEXT DEFAULT 'pending', rejects INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER, from_role TEXT, to_role TEXT, ref TEXT, body TEXT,
    expects_reply INTEGER DEFAULT 0, reply_to INTEGER, replied INTEGER DEFAULT 0,
    read INTEGER DEFAULT 0, created_at TEXT
);

CREATE TABLE IF NOT EXISTS change_requests (
    id TEXT PRIMARY KEY, raised_by TEXT, ref TEXT, description TEXT,
    status TEXT DEFAULT 'open', decision TEXT
);

CREATE TABLE IF NOT EXISTS human_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT, ref TEXT, title TEXT, body TEXT,
    status TEXT DEFAULT 'open',              -- open|answered|applied
    answer TEXT, created_at TEXT, answered_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, session_id TEXT);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, kind TEXT, ref TEXT, detail TEXT
);

-- Lịch sử: mỗi lượt làm việc (run) của một agent, chạy bằng provider nào, sửa những file nào
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, role TEXT, worker TEXT, provider TEXT, model TEXT,
    work_item_id INTEGER, mode TEXT, ref TEXT, usd REAL DEFAULT 0, outcome TEXT, files INTEGER DEFAULT 0,
    rolled_back INTEGER DEFAULT 0
);

-- Lịch sử chuyển đổi Claude <-> GPT
CREATE TABLE IF NOT EXISTS provider_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, role TEXT, from_p TEXT, to_p TEXT, reason TEXT,
    work_item_id INTEGER
);

-- Hội thoại của phiên GPT (để làm tiếp đúng ngữ cảnh như resume của Claude)
CREATE TABLE IF NOT EXISTS gpt_sessions (key TEXT PRIMARY KEY, messages TEXT);

CREATE TABLE IF NOT EXISTS costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, role TEXT, work_item_id INTEGER,
    usd REAL, turns INTEGER
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.lock = threading.RLock()

    # ---------- helpers ----------
    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            return cur.lastrowid

    # ---------- meta ----------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.x("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, ensure_ascii=False)))

    def log(self, actor: str, kind: str, ref: str | None, detail: str = "") -> None:
        self.x("INSERT INTO events(ts,actor,kind,ref,detail) VALUES(?,?,?,?,?)", (now(), actor, kind, ref, detail))

    # ---------- work items ----------
    def enqueue(self, role: str, mode: str, ref: str | None = None, instructions: str = "",
                priority: int = 5) -> int:
        wid = self.x("INSERT INTO work_items(role,mode,ref,instructions,priority,created_at,updated_at)"
                     " VALUES(?,?,?,?,?,?,?)", (role, mode, ref, instructions, priority, now(), now()))
        self.log("scrum-master", "enqueue", ref, f"#{wid} {role}:{mode}")
        return wid

    def claim(self, role: str, worker: str) -> sqlite3.Row | None:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.conn.execute(
                    "SELECT * FROM work_items WHERE role=? AND status='queued' ORDER BY priority, id LIMIT 1",
                    (role,)).fetchone()
                if row:
                    self.conn.execute("UPDATE work_items SET status='running', claimed_by=?, attempts=attempts+1,"
                                      " updated_at=? WHERE id=?", (worker, now(), row["id"]))
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
        return self.item(row["id"]) if row else None

    def item(self, wid: int) -> sqlite3.Row:
        return self.one("SELECT * FROM work_items WHERE id=?", (wid,))

    def set_item(self, wid: int, **kw: Any) -> None:
        kw["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in kw)
        self.x(f"UPDATE work_items SET {cols} WHERE id=?", (*kw.values(), wid))

    def active_items(self, role: str | None = None, mode: str | None = None, ref: str | None = None):
        sql = "SELECT * FROM work_items WHERE status IN ('queued','running','waiting')"
        args: list = []
        for col, val in (("role", role), ("mode", mode), ("ref", ref)):
            if val is not None:
                sql += f" AND {col}=?"
                args.append(val)
        return self.q(sql, tuple(args))

    def reset_running(self) -> None:
        """Khi khởi động lại: việc đang chạy dở coi như chưa làm."""
        self.x("UPDATE work_items SET status='queued', claimed_by=NULL WHERE status='running'")

    # ---------- sessions (mỗi (role, mode, ref) nhớ session để làm tiếp) ----------
    def session(self, key: str) -> str | None:
        row = self.one("SELECT session_id FROM sessions WHERE key=?", (key,))
        return row["session_id"] if row else None

    def save_session(self, key: str, sid: str) -> None:
        self.x("INSERT INTO sessions(key,session_id) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET session_id=excluded.session_id",
               (key, sid))

    # ---------- tasks / bugs / stories ----------
    def task(self, tid: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM tasks WHERE id=?", (tid,))

    def tasks(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM tasks ORDER BY id")

    def set_task(self, tid: str, **kw: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in kw)
        self.x(f"UPDATE tasks SET {cols} WHERE id=?", (*kw.values(), tid))

    def next_id(self, table: str, prefix: str) -> str:
        n = self.one(f"SELECT COUNT(*) AS c FROM {table}")["c"] + 1
        while self.one(f"SELECT 1 FROM {table} WHERE id=?", (f"{prefix}-{n:03d}",)):
            n += 1
        return f"{prefix}-{n:03d}"

    # ---------- messages ----------
    def send(self, from_role: str, to_role: str, body: str, ref: str | None, expects_reply: bool,
             reply_to: int | None = None) -> int:
        thread = None
        if reply_to:
            parent = self.one("SELECT thread_id FROM messages WHERE id=?", (reply_to,))
            thread = parent["thread_id"] if parent else None
        mid = self.x("INSERT INTO messages(thread_id,from_role,to_role,ref,body,expects_reply,reply_to,created_at)"
                     " VALUES(?,?,?,?,?,?,?,?)",
                     (thread, from_role, to_role, ref, body, int(expects_reply), reply_to, now()))
        if thread is None:
            self.x("UPDATE messages SET thread_id=? WHERE id=?", (mid, mid))
        if reply_to:
            self.x("UPDATE messages SET replied=1 WHERE id=?", (reply_to,))
        self.log(from_role, "message", ref, f"→ {to_role}: {body[:120]}")
        return mid

    def thread_len(self, mid: int) -> int:
        row = self.one("SELECT thread_id FROM messages WHERE id=?", (mid,))
        if not row:
            return 0
        return self.one("SELECT COUNT(*) AS c FROM messages WHERE thread_id=?", (row["thread_id"],))["c"]

    def unread(self, role: str, ref: str | None) -> list[sqlite3.Row]:
        """Tin chưa đọc gửi cho role, thuộc cùng công việc (ref) — để developer #1 không đọc nhầm thư của developer #2."""
        rows = self.q("SELECT * FROM messages WHERE to_role=? AND read=0 AND ref IS ? ORDER BY id", (role, ref))
        if rows:
            self.x(f"UPDATE messages SET read=1 WHERE id IN ({','.join('?' * len(rows))})",
                   tuple(r["id"] for r in rows))
        return rows

    # ---------- human requests ----------
    def ask_human(self, kind: str, ref: str | None, title: str, body: str) -> int:
        existing = self.one("SELECT id FROM human_requests WHERE kind=? AND ref IS ? AND status='open'", (kind, ref))
        if existing:
            return existing["id"]
        hid = self.x("INSERT INTO human_requests(kind,ref,title,body,created_at) VALUES(?,?,?,?,?)",
                     (kind, ref, title, body, now()))
        self.log("scrum-master", "ask-human", ref, f"H{hid} [{kind}] {title}")
        return hid

    def open_human(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM human_requests WHERE status='open' ORDER BY id")

    # ---------- lịch sử run / provider ----------
    def start_run(self, role: str, worker: str, provider: str, model: str, item) -> int:
        return self.x("INSERT INTO runs(ts,role,worker,provider,model,work_item_id,mode,ref) VALUES(?,?,?,?,?,?,?,?)",
                      (now(), role, worker, provider, model, item["id"], item["mode"], item["ref"]))

    def end_run(self, rid: int, usd: float, outcome: str, files: int) -> None:
        self.x("UPDATE runs SET usd=?, outcome=?, files=? WHERE id=?", (usd, outcome, files, rid))

    def log_switch(self, role: str, from_p: str, to_p: str, reason: str, wid: int | None = None) -> None:
        self.x("INSERT INTO provider_log(ts,role,from_p,to_p,reason,work_item_id) VALUES(?,?,?,?,?,?)",
               (now(), role, from_p, to_p, reason, wid))
        self.log("scrum-master", "provider", role, f"{from_p} → {to_p}: {reason}")

    def gpt_session(self, key: str) -> list | None:
        row = self.one("SELECT messages FROM gpt_sessions WHERE key=?", (key,))
        return json.loads(row["messages"]) if row else None

    def save_gpt_session(self, key: str, messages: list) -> None:
        self.x("INSERT INTO gpt_sessions(key,messages) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET messages=excluded.messages",
               (key, json.dumps(messages, ensure_ascii=False)))

    # ---------- costs ----------
    def add_cost(self, role: str, wid: int, usd: float, turns: int) -> None:
        self.x("INSERT INTO costs(ts,role,work_item_id,usd,turns) VALUES(?,?,?,?,?)", (now(), role, wid, usd, turns))

    def total_cost(self) -> float:
        return self.one("SELECT COALESCE(SUM(usd),0) AS s FROM costs")["s"]

    def total_calls(self) -> int:
        return self.one("SELECT COUNT(*) AS c FROM costs")["c"]


def jl(value: str | None) -> list:
    """json list loader an toàn."""
    if not value:
        return []
    try:
        v = json.loads(value)
        return v if isinstance(v, list) else [v]
    except json.JSONDecodeError:
        return [value]
