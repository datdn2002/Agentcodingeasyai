"""Nạp định nghĩa role từ .claude/agents/*.md — một nguồn sự thật duy nhất cho cả
chế độ Claude Code (/team) và chế độ Agent SDK (python -m ai_team).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .config import AGENTS_DIR, TEAM_RULES

ROLE_NAMES = [
    "product-manager", "business-analyst", "ux-designer", "tech-lead",
    "developer", "qa-tester", "devops-engineer",
]

ALL_BUILTIN_TOOLS = ["Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "Bash",
                     "WebSearch", "WebFetch", "NotebookEdit", "TodoWrite"]
# Không cho agent tự đẻ sub-agent: chi phí khó kiểm soát, và team đã có người làm từng việc.
ALWAYS_DISALLOWED = ["Task", "Agent"]

# Tool của "văn phòng" (MCP in-process) mà từng role được dùng.
TEAM_TOOLS_BY_ROLE = {
    "product-manager": ["report", "send_message", "reply_message", "remember", "board"],
    "business-analyst": ["report", "send_message", "reply_message", "remember", "board", "create_bug"],
    "ux-designer": ["report", "send_message", "reply_message", "remember", "board"],
    "tech-lead": ["report", "send_message", "reply_message", "remember", "board", "create_task"],
    "developer": ["report", "send_message", "reply_message", "remember", "board"],
    "qa-tester": ["report", "send_message", "reply_message", "remember", "board", "create_bug",
                  "reopen_bug", "close_bug"],
    "devops-engineer": ["report", "send_message", "reply_message", "remember", "board"],
}

SDK_RUNTIME = """

---
# MÔI TRƯỜNG CHẠY: Agent SDK (ưu tiên hơn hướng dẫn phía trên nếu mâu thuẫn)

Bạn là một thành viên ĐỘC LẬP của team. Các thành viên khác đang làm việc song song, mỗi người một phiên riêng.
Không có ai đọc chữ bạn viết ra — hệ thống CHỈ đọc tool `mcp__team__report`.

- **Kết thúc mỗi lượt làm việc bằng ĐÚNG MỘT lần gọi `report`.** Các trường trong mục "Báo cáo khi xong" phía trên
  chính là tham số của tool này (STATUS → status, VERDICT → verdict, ...).
- **Hỏi đồng nghiệp**: `send_message(to=<role>, body=..., expects_reply=true)`, rồi `report(status="WAITING")`.
  Bạn sẽ được đánh thức (cùng phiên, nhớ nguyên ngữ cảnh) khi họ trả lời. Hỏi cụ thể, gom câu hỏi vào một tin.
  Role hợp lệ: product-manager, business-analyst, ux-designer, tech-lead, developer, qa-tester, devops-engineer.
- **Trả lời đồng nghiệp**: `reply_message(message_id, body)`.
- **Cần user (người thật) quyết định**: `report(status="NEEDS_INPUT", open_questions=[...])`.
- **Trí nhớ dài hạn**: `remember(note)` ghi lại bài học / quyết định / quy ước đáng nhớ cho các lần làm việc sau.
  Trí nhớ cũ của bạn (nếu có) nằm trong prompt. Đừng ghi những thứ đã có trong docs/.
- `board()` xem trạng thái team: task, bug, CR, ai đang làm gì.
- Tech lead: đăng ký từng task bằng `create_task` (ngoài việc ghi file docs/tasks/T-xxx-*.md).
- QA/BA: gọi `create_bug` để lấy ID trước, rồi mới ghi file docs/bugs/B-xxx-*.md.
- docs/BOARD.md do hệ thống tự sinh từ board — đừng sửa tay (trạng thái task do hệ thống quản lý theo report của bạn).
- File CR (docs/changes/) và escalation (docs/escalations/) do hệ thống tạo — bạn chỉ cần điền change_request trong report.
- Thư mục làm việc hiện tại là repo của dự án. Chỉ được ghi file bên trong thư mục này.
- Quy tắc team (.claude/team-rules.md) đã được chép ở dưới — không cần tìm file đó.
"""


@dataclass
class Role:
    name: str
    description: str
    model: str
    builtin_tools: list[str]            # tool built-in được phép
    team_tools: list[str] = field(default_factory=list)
    system_prompt: str = ""

    @property
    def disallowed(self) -> list[str]:
        return [t for t in ALL_BUILTIN_TOOLS if t not in self.builtin_tools] + ALWAYS_DISALLOWED

    def allowed_team_tools(self) -> list[str]:
        return [f"mcp__team__{t}" for t in self.team_tools]


def _parse(md: str) -> tuple[dict[str, str], str]:
    if not md.startswith("---"):
        return {}, md
    _, fm, body = md.split("---", 2)
    meta: dict[str, str] = {}
    for line in fm.strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, body.strip()


def load_roles() -> dict[str, Role]:
    rules = TEAM_RULES.read_text(encoding="utf-8") if TEAM_RULES.exists() else ""
    roles: dict[str, Role] = {}
    for name in ROLE_NAMES:
        path = AGENTS_DIR / f"{name}.md"
        meta, body = _parse(path.read_text(encoding="utf-8"))
        tools = [t.strip() for t in meta.get("tools", "").split(",") if t.strip()]
        if not tools:  # không khai báo = mọi tool (developer)
            tools = list(ALL_BUILTIN_TOOLS)
        if "Edit" in tools and "MultiEdit" not in tools:
            tools.append("MultiEdit")
        roles[name] = Role(
            name=name,
            description=meta.get("description", ""),
            model=meta.get("model", "sonnet"),
            builtin_tools=tools,
            team_tools=TEAM_TOOLS_BY_ROLE[name],
            system_prompt=body + SDK_RUNTIME + "\n\n---\n# TEAM RULES\n\n" + rules,
        )
    return roles
