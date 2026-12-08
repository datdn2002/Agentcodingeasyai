"""Cấu hình team: đường dẫn, giới hạn chống lặp, ngân sách.

Có thể ghi đè bằng file <workspace>/.team/config.json, ví dụ:
    {"n_devs": 2, "max_total_usd": 10, "max_review_rounds": 2}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"
TEAM_RULES = REPO_ROOT / ".claude" / "team-rules.md"


@dataclass
class TeamConfig:
    # --- Nhân sự ---
    n_devs: int = 3                      # số developer chạy song song

    # --- Cầu dao chống lặp (khớp .claude/team-rules.md mục 2) ---
    max_review_rounds: int = 3           # > n vòng review cho 1 task -> escalate
    max_qa_fails: int = 2                # > n lần QA FAIL cho 1 task
    max_bug_reopen: int = 2              # > n lần mở lại 1 bug
    max_blocked: int = 2                 # BLOCKED cùng 1 việc n lần
    max_task_calls: int = 8              # > n lần gọi agent cho 1 task
    max_alignment_rounds: int = 2        # > n lần sửa plan mà PM/BA chưa ALIGNED
    max_acceptance_rejects: int = 2      # > n lần BA từ chối nghiệm thu 1 story
    max_thread_messages: int = 6         # 1 luồng hội thoại giữa agent dài quá n tin
    scope_growth_limit: float = 0.20     # số task tăng > 20% so với lúc duyệt GATE B

    # --- Chi phí ---
    max_usd_per_run: float = 3.0         # trần cho 1 lần agent làm việc
    max_total_usd: float = 30.0          # trần cho cả dự án (chạm -> dừng hỏi user)
    calls_checkpoint_factor: int = 3     # mỗi khi tổng lần gọi > k * số task -> hỏi user
    max_turns: int = 80                  # số lượt tool tối đa cho 1 lần làm việc

    @classmethod
    def load(cls, workspace: Path) -> "TeamConfig":
        cfg = cls()
        path = workspace / ".team" / "config.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            known = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in known:
                    setattr(cfg, k, v)
        return cfg


def role_key_var(role: str) -> str:
    """Tên biến môi trường chứa API key riêng của role, vd tech-lead -> AI_TEAM_KEY_TECH_LEAD."""
    return "AI_TEAM_KEY_" + role.upper().replace("-", "_")


def role_api_key(role: str) -> tuple[str | None, str]:
    """(key, nguồn). Ưu tiên key riêng của role; không có thì dùng ANTHROPIC_API_KEY chung."""
    import os
    load_dotenv()  # đọc lại .env mỗi lần → sửa key xong không cần khởi động lại team/web
    var = role_key_var(role)
    if os.environ.get(var):
        return os.environ[var], var
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"], "ANTHROPIC_API_KEY"
    return None, "(không có — SDK sẽ tự tìm credential khác)"


def role_openai_key(role: str) -> tuple[str | None, str]:
    """Key OpenAI (dự phòng khi Claude lỗi): AI_TEAM_OPENAI_KEY_<ROLE>, không có thì OPENAI_API_KEY."""
    import os
    load_dotenv()
    var = "AI_TEAM_OPENAI_KEY_" + role.upper().replace("-", "_")
    if os.environ.get(var):
        return os.environ[var], var
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"], "OPENAI_API_KEY"
    return None, "(không có)"


DEFAULT_OPENAI_MODEL = "gpt-5"


def openai_model(role: str, claude_model: str) -> str:
    """Model GPT thay cho model Claude của role. Role dùng opus → OPENAI_MODEL_STRONG nếu có."""
    import os
    per_role = os.environ.get("OPENAI_MODEL_" + role.upper().replace("-", "_"))
    if per_role:
        return per_role
    if claude_model == "opus" and os.environ.get("OPENAI_MODEL_STRONG"):
        return os.environ["OPENAI_MODEL_STRONG"]
    return os.environ.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL


def key_fingerprint(key: str | None) -> str:
    """Dấu vân tay ngắn của key (không lộ key) — để biết user đã thay key Claude mới chưa."""
    import hashlib
    return hashlib.sha256(key.encode()).hexdigest()[:12] if key else ""


_FROM_DOTENV: set[str] = set()  # biến do .env đặt (được phép cập nhật khi .env thay đổi)


def load_dotenv(path: Path = REPO_ROOT / ".env") -> None:
    """Nạp file .env đơn giản (KEY=VALUE). Gọi lại được: cập nhật giá trị mới từ .env,
    nhưng không bao giờ ghi đè biến bạn đặt sẵn trong terminal ($env:... / export)."""
    import os
    if not path.exists():
        return
    seen = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        seen.add(k)
        if k in _FROM_DOTENV or k not in os.environ:
            os.environ[k] = v.strip().strip('"').strip("'")
            _FROM_DOTENV.add(k)
    for k in _FROM_DOTENV - seen:  # dòng đã bị xóa khỏi .env
        os.environ.pop(k, None)
        _FROM_DOTENV.discard(k)


def team_dir(workspace: Path) -> Path:
    return workspace / ".team"


def db_path(workspace: Path) -> Path:
    return team_dir(workspace) / "team.db"


def memory_dir(workspace: Path) -> Path:
    return team_dir(workspace) / "memory"
