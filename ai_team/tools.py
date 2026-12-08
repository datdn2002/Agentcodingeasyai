"""Tool "văn phòng" (MCP in-process) cho agent: báo cáo, nhắn tin cho đồng nghiệp, trí nhớ, board, task, bug."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from .config import TeamConfig, memory_dir
from .roles import ROLE_NAMES, Role
from .board import board_text
from .store import Store, now


def _text(s: str, error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": s}]}
    if error:
        out["is_error"] = True
    return out


@dataclass
class RunContext:
    """Trạng thái của MỘT lượt làm việc."""
    work_item_id: int
    role: str
    ref: str | None
    report: dict[str, Any] | None = None
    asked: list[int] = field(default_factory=list)   # message id đang chờ trả lời


REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["DONE", "NEEDS_INPUT", "BLOCKED", "WAITING"]},
        "summary": {"type": "string", "description": "Tóm tắt ngắn đã làm gì / vì sao dừng"},
        "verdict": {"type": "string", "description": "ALIGNED|DRIFT_MINOR|DRIFT_MAJOR|APPROVED|CHANGES_REQUESTED|"
                                                     "PASS|FAIL|GO|NO-GO|ACCEPTED|REJECTED|approved|rejected|escalated"},
        "artifacts": {"type": "array", "items": {"type": "string"}},
        "tests": {"type": "string", "description": "Lệnh test đã chạy và kết quả thật"},
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "change_request": {"type": "string", "description": "Đề xuất làm khác/làm thêm ngoài phạm vi, hoặc bỏ trống"},
        "fixes_required": {"type": "string"},
        "escalate_reason": {"type": "string"},
        "disputes_held": {"type": "string", "description": "Tech lead: note giữ quan điểm sau DISPUTE"},
        "repeated_issues": {"type": "string", "description": "Tech lead: vấn đề lặp lại từ vòng trước"},
        "disputes": {"type": "string", "description": "Developer: review note bạn phản đối"},
    },
    "required": ["status", "summary"],
}


def build_team_server(store: Store, cfg: TeamConfig, workspace: Path, role: Role, ctx: RunContext):
    return create_sdk_mcp_server(name="team", version="1.0.0",
                                 tools=build_team_tools(store, cfg, workspace, role, ctx))


def build_team_tools(store: Store, cfg: TeamConfig, workspace: Path, role: Role, ctx: RunContext) -> list:
    """Danh sách tool văn phòng (SdkMcpTool: name, description, input_schema, handler) — Claude và GPT dùng chung."""
    mem_file = memory_dir(workspace) / f"{role.name}.md"

    @tool("report", "Báo cáo kết quả lượt làm việc. BẮT BUỘC gọi đúng 1 lần ở cuối.", REPORT_SCHEMA)
    async def report(args):
        if ctx.report is not None:
            return _text("Bạn đã report rồi. Hãy dừng lại.", error=True)
        ctx.report = dict(args)
        return _text("Đã ghi nhận báo cáo. Kết thúc lượt làm việc, không làm gì thêm.")

    @tool("send_message", "Gửi tin nhắn cho một đồng nghiệp (role). expects_reply=true nếu cần họ trả lời.", {
        "type": "object",
        "properties": {
            "to": {"type": "string", "enum": [r for r in ROLE_NAMES]},
            "body": {"type": "string"},
            "expects_reply": {"type": "boolean"},
        },
        "required": ["to", "body", "expects_reply"],
    })
    async def send_message(args):
        to = args["to"]
        if to == role.name and role.name != "developer":
            return _text("Không thể tự nhắn cho chính mình.", error=True)
        mid = store.send(role.name, to, args["body"], ctx.ref, bool(args["expects_reply"]))
        if args["expects_reply"]:
            ctx.asked.append(mid)
            store.enqueue(to, "reply", f"M{mid}", f"Tin nhắn #{mid} từ {role.name} cần bạn trả lời.", priority=1)
        return _text(f"Đã gửi tin #{mid} tới {to}."
                     + (" Gọi report(status='WAITING') để chờ trả lời." if args["expects_reply"] else ""))

    @tool("reply_message", "Trả lời một tin nhắn theo id.", {
        "type": "object",
        "properties": {
            "message_id": {"type": "integer"},
            "body": {"type": "string"},
            "expects_reply": {"type": "boolean", "description": "true nếu bạn hỏi ngược lại"},
        },
        "required": ["message_id", "body"],
    })
    async def reply_message(args):
        orig = store.one("SELECT * FROM messages WHERE id=?", (args["message_id"],))
        if not orig:
            return _text("Không tìm thấy tin nhắn.", error=True)
        if store.thread_len(orig["id"]) >= cfg.max_thread_messages:
            store.x("UPDATE messages SET replied=1 WHERE id=?", (orig["id"],))
            return _text(f"Cuộc trao đổi này đã dài {cfg.max_thread_messages} tin mà chưa xong — theo team rules phải "
                         "dừng lại. Hãy report(status='NEEDS_INPUT') tóm tắt bất đồng để user quyết.", error=True)
        expects = bool(args.get("expects_reply")) and orig["from_role"] != "user"
        mid = store.send(role.name, orig["from_role"], args["body"], orig["ref"], expects, reply_to=orig["id"])
        if expects:
            ctx.asked.append(mid)
            store.enqueue(orig["from_role"], "reply", f"M{mid}", f"Tin nhắn #{mid} từ {role.name} cần bạn trả lời.",
                          priority=1)
        return _text(f"Đã trả lời (tin #{mid}).")

    @tool("remember", "Ghi một điều đáng nhớ lâu dài vào trí nhớ riêng của bạn.", {"note": str})
    async def remember(args):
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        with mem_file.open("a", encoding="utf-8") as f:
            f.write(f"- [{now()[:10]}] {args['note'].strip()}\n")
        return _text("Đã ghi nhớ.")

    @tool("board", "Xem trạng thái team: phase, task, bug, CR, việc đang làm.",
          {"type": "object", "properties": {}})
    async def board(args):
        return _text(board_text(store))

    @tool("create_task", "Tech lead: đăng ký/cập nhật một task trên board.", {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "T-001, T-002, ..."},
            "title": {"type": "string"},
            "stories": {"type": "array", "items": {"type": "string"}},
            "depends": {"type": "array", "items": {"type": "string"}},
            "group": {"type": "string"},
            "files": {"type": "array", "items": {"type": "string"}},
            "cancelled": {"type": "boolean", "description": "true để hủy task (chỉ khi CR/user yêu cầu)"},
        },
        "required": ["id", "title", "stories", "depends", "group", "files"],
    })
    async def create_task(args):
        tid = args["id"].strip().upper()
        vals = (args["title"], json.dumps(args["stories"]), json.dumps(args["depends"]), args["group"],
                json.dumps(args["files"]))
        if store.task(tid):
            store.x("UPDATE tasks SET title=?, stories=?, depends=?, grp=?, files=? WHERE id=?", (*vals, tid))
        else:
            store.x("INSERT INTO tasks(id,title,stories,depends,grp,files) VALUES(?,?,?,?,?,?)", (tid, *vals))
        if args.get("cancelled"):
            store.set_task(tid, status="cancelled")
        for s in args["stories"]:
            store.x("INSERT OR IGNORE INTO stories(id) VALUES(?)", (s.strip().upper(),))
        store.log(role.name, "task", tid, args["title"])
        return _text(f"Đã đăng ký {tid}.")

    @tool("create_bug", "Tạo bug mới, trả về ID B-xxx. Sau đó ghi file docs/bugs/B-xxx-<slug>.md.", {
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "story": {"type": "string"},
            "severity": {"type": "string", "enum": ["critical", "major", "minor", "trivial"]},
            "title": {"type": "string"},
        },
        "required": ["task_id", "severity", "title"],
    })
    async def create_bug(args):
        tid = args["task_id"].strip().upper()
        if not store.task(tid):
            return _text(f"Task {tid} không tồn tại. Xem board().", error=True)
        bid = store.next_id("bugs", "B")
        store.x("INSERT INTO bugs(id,task_id,story,severity,title) VALUES(?,?,?,?,?)",
                (bid, tid, (args.get("story") or "").upper(), args["severity"], args["title"]))
        store.log(role.name, "bug", bid, f"{args['severity']} {tid}: {args['title']}")
        return _text(f"Đã tạo {bid}.")

    @tool("reopen_bug", "Mở lại bug đã đóng (lỗi tái xuất hiện).", {"bug_id": str})
    async def reopen_bug(args):
        bid = args["bug_id"].strip().upper()
        store.x("UPDATE bugs SET status='open', reopened=reopened+1 WHERE id=?", (bid,))
        store.log(role.name, "bug-reopen", bid)
        return _text(f"Đã mở lại {bid}.")

    @tool("close_bug", "Đóng bug sau khi xác minh đã sửa.", {"bug_id": str})
    async def close_bug(args):
        bid = args["bug_id"].strip().upper()
        store.x("UPDATE bugs SET status='closed' WHERE id=?", (bid,))
        store.log(role.name, "bug-close", bid)
        return _text(f"Đã đóng {bid}.")

    registry = {
        "report": report, "send_message": send_message, "reply_message": reply_message,
        "remember": remember, "board": board, "create_task": create_task, "create_bug": create_bug,
        "reopen_bug": reopen_bug, "close_bug": close_bug,
    }
    return [registry[t] for t in role.team_tools]

