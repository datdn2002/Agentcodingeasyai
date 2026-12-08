"""Một thành viên team: vòng lặp tự nhận việc của role mình từ board và làm việc trong phiên riêng.

Mặc định chạy bằng Claude (Agent SDK). Nếu Claude lỗi tài khoản (key sai, hết credit, rate limit) và có
OPENAI_API_KEY, role đó tự chuyển sang GPT (gpt_agent.py). Mọi lần chuyển được ghi vào provider_log;
mỗi lượt làm việc là một run R<id> có chụp file để quay lại được (checkpoint.py).
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    ResultMessage,
    TextBlock,
)

from .checkpoint import Checkpoint
from .config import (TeamConfig, key_fingerprint, memory_dir, openai_model, role_api_key, role_key_var,
                     role_openai_key)
from .gpt_agent import GPTAccountError, GPTAgent, GPTError
from .logbus import emit
from .roles import Role
from .store import Store
from .tools import RunContext, build_team_server, build_team_tools

if TYPE_CHECKING:
    from .engine import Engine

RATE_LIMIT_RETRY = 30 * 60      # bị rate limit → dùng GPT 30 phút rồi thử lại Claude
GPT_HISTORY_MAX = 400_000       # ký tự; phiên GPT dài hơn thì bắt đầu phiên mới

# Lỗi phía tài khoản Anthropic: agent chưa làm được gì, thử lại ngay cũng vô ích.
ACCOUNT_ERRORS = [
    (r"invalid api key|invalid x-api-key|authentication_error|fix external api key", "API key không hợp lệ", "auth"),
    (r"credit balance is too low|insufficient.{0,20}credit", "hết credit API", "credit"),
    (r"permission_error|not have access to model", "key không có quyền dùng model này", "auth"),
    (r"rate_limit_error|rate limit|usage limit", "chạm giới hạn rate limit", "rate"),
]


def account_error(text: str) -> tuple[str, str] | None:
    """(mô tả, loại: auth|credit|rate) hoặc None."""
    low = text.lower()
    for pat, label, kind in ACCOUNT_ERRORS:
        if re.search(pat, low):
            return label, kind
    return None


# Lệnh shell không ai trong team được tự chạy (tác động ra bên ngoài / phá hoại).
DANGEROUS_BASH = [
    r"\bgit\s+push\b", r"\bnpm\s+publish\b", r"\bdocker\s+push\b", r"\btwine\s+upload\b",
    r"\bgh\s+(release|pr\s+merge|repo\s+delete)\b", r"\bterraform\s+(apply|destroy)\b", r"\bkubectl\b",
    r"\bsudo\b", r"\bshutdown\b", r"\breboot\b", r"\bformat\s+[a-z]:", r"\bmkfs\b",
    r"curl[^|\n]*\|\s*(ba|z)?sh", r"iwr[^|\n]*\|\s*iex",
    r"\brm\s+-[a-z]*r[a-z]*\s+(/|~|\$HOME|\.\.|[A-Za-z]:[\\/])",
    r"Remove-Item[^\n]*-Recurse[^\n]*([A-Za-z]:\\|~|\.\.)",
]

PATH_KEYS = ("file_path", "path", "notebook_path")
MEMORY_TAIL = 4000


WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


def make_check(role: Role, workspace: Path):
    """Luật cho mọi tool call (Claude và GPT dùng chung). Trả về lý do chặn, hoặc None nếu được phép."""
    ws = workspace.resolve()
    allowed = set(role.builtin_tools)

    def inside(p: str) -> bool:
        path = Path(p)
        path = (path if path.is_absolute() else ws / path).resolve()
        return path == ws or ws in path.parents

    def check(name: str, tin: dict) -> str | None:
        if name not in allowed:
            return f"Role {role.name} không được dùng {name}."
        for key in PATH_KEYS:
            p = tin.get(key)
            if isinstance(p, str) and p and not inside(p):
                return f"Chỉ được làm việc trong thư mục dự án ({ws})."
        if name == "Bash":
            cmd = tin.get("command", "")
            for pat in DANGEROUS_BASH:
                if re.search(pat, cmd, re.IGNORECASE):
                    return ("Lệnh này tác động ra bên ngoài hoặc nguy hiểm — team rules cấm tự chạy. "
                            "Nếu thật sự cần, đưa vào change_request.")
        return None

    return check


def make_guard(role: Role, workspace: Path, ckpt: Checkpoint):
    """PreToolUse hook của Claude: chạy cho MỌI tool call. Áp luật + chụp file trước khi bị ghi đè."""
    check = make_check(role, workspace)

    def decision(kind: str, reason: str) -> dict[str, Any]:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": kind,
                                       "permissionDecisionReason": reason}}

    async def guard(input_data, tool_use_id, context):
        name = input_data.get("tool_name", "")
        tin = input_data.get("tool_input") or {}
        if name.startswith("mcp__team__"):
            return decision("allow", "team tool")
        denied = check(name, tin)
        if denied:
            return decision("deny", denied)
        if name in WRITE_TOOLS:
            for key in PATH_KEYS:
                if isinstance(tin.get(key), str):
                    ckpt.backup(tin[key])
        return decision("allow", "team policy")

    return guard


class Worker:
    def __init__(self, name: str, role: Role, store: Store, cfg: TeamConfig, workspace: Path, engine: "Engine"):
        self.name, self.role, self.store, self.cfg, self.ws, self.engine = name, role, store, cfg, workspace, engine

    def say(self, msg: str) -> None:
        emit(self.ws, f"[{self.name}] {msg}")

    async def loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            if self.engine.paused():
                await asyncio.sleep(3)
                continue
            item = self.store.claim(self.role.name, self.name)
            if not item:
                await asyncio.sleep(2)
                continue
            try:
                await self.run_item(item)
            except Exception as e:  # noqa: BLE001 — một agent hỏng không được làm sập cả team
                self.say(f"LỖI #{item['id']}: {e}")
                traceback.print_exc()
                self.engine.on_crash(item, str(e))

    # ------------------------------------------------------------------
    def build_prompt(self, item, resumed: bool) -> str:
        parts = []
        if resumed:
            parts.append("# Tiếp tục công việc đang dở (bạn đã làm việc này trong phiên này trước đó)")
        parts.append(f"# Việc được giao: mode `{item['mode']}`" + (f" — {item['ref']}" if item["ref"] else ""))
        parts.append(f"(work item #{item['id']}, lần thử {item['attempts']})")
        if item["instructions"]:
            parts.append(item["instructions"])

        parts.append("\n## Bối cảnh dự án")
        parts.append(f"- Phase: {self.store.get('phase')}")
        parts.append(f"- Ý tưởng gốc của user: {self.store.get('idea', '')}")

        if item["mode"] == "reply":
            mid = int(item["ref"].lstrip("M"))
            target = self.store.one("SELECT * FROM messages WHERE id=?", (mid,))
            thread = self.store.q("SELECT * FROM messages WHERE thread_id=? AND id<=? ORDER BY id",
                                  (target["thread_id"], mid)) if target else []
            self.store.x("UPDATE messages SET read=1 WHERE id=?", (mid,))
            msgs = thread
            if target:
                parts.append(f"Công việc liên quan: {target['ref'] or '(chung)'}")
        else:
            msgs = self.store.unread(self.role.name, item["ref"])
        if msgs:
            parts.append("\n## Tin nhắn mới gửi cho bạn")
            for m in msgs:
                tag = f"#{m['id']}" + (f" (trả lời #{m['reply_to']})" if m["reply_to"] else "")
                need = " — CẦN TRẢ LỜI bằng reply_message" if m["expects_reply"] and not m["replied"] else ""
                parts.append(f"- {tag} từ **{m['from_role']}** [{m['ref'] or ''}]{need}:\n  {m['body']}")

        mem = memory_dir(self.ws) / f"{self.role.name}.md"
        if mem.exists():
            text = mem.read_text(encoding="utf-8")[-MEMORY_TAIL:]
            parts.append(f"\n## Trí nhớ của bạn từ các lần làm việc trước\n{text}")

        if item["mode"] == "reply":
            parts.append("\nViệc của bạn: trả lời (các) tin nhắn cần trả lời ở trên bằng reply_message — đọc tài liệu/code "
                         "nếu cần để trả lời chính xác. Câu hỏi vượt thẩm quyền của bạn thì nói rõ là cần hỏi ai. "
                         "Sau đó report(status='DONE').")
        parts.append("\nNhớ: kết thúc bằng đúng một lần gọi `report`.")
        return "\n".join(parts)

    # ------------------------------------------------------------------ provider
    def pick_provider(self) -> tuple[str, str | None]:
        """('claude'|'gpt', ghi chú chuyển đổi nếu vừa đổi). Chế độ: auto (mặc định) | claude | gpt."""
        role = self.role.name
        mode = self.store.get("provider_mode", "auto")
        st = self.store.get(f"provider:{role}") or {"provider": "claude"}
        if mode in ("claude", "gpt"):
            want = mode
            why = f"user chọn chế độ {mode}"
        elif st["provider"] == "gpt":
            key, _ = role_api_key(role)
            if key_fingerprint(key) != st.get("claude_fp"):
                want, why = "claude", "phát hiện key Claude mới → thử lại Claude"
            elif st.get("retry_at") and time.time() >= st["retry_at"]:
                want, why = "claude", "hết thời gian chờ rate limit → thử lại Claude"
            else:
                want, why = "gpt", None
        else:
            want, why = "claude", None
        if want != st["provider"]:
            self.set_provider(want, why or "")
            return want, why
        return want, None

    def set_provider(self, provider: str, reason: str, wid: int | None = None, retry_after: float | None = None):
        role = self.role.name
        old = (self.store.get(f"provider:{role}") or {"provider": "claude"})["provider"]
        key, _ = role_api_key(role)
        self.store.set(f"provider:{role}", {
            "provider": provider, "reason": reason, "since": time.time(),
            "claude_fp": key_fingerprint(key),
            "retry_at": time.time() + retry_after if retry_after else None,
        })
        if old != provider:
            self.store.log_switch(role, old, provider, reason, wid)
            self.engine.note(f"🔀 {role}: {old} → {provider} ({reason})")

    def fallback_to_gpt(self, item, problem: str, kind: str) -> bool:
        """Claude lỗi tài khoản: chuyển role sang GPT nếu được phép. True = đã chuyển (việc sẽ được làm lại bằng GPT)."""
        if self.store.get("provider_mode", "auto") != "auto":
            return False
        okey, _ = role_openai_key(self.role.name)
        if not okey:
            return False
        self.set_provider("gpt", f"Claude: {problem}", item["id"],
                          retry_after=RATE_LIMIT_RETRY if kind == "rate" else None)
        self.store.x("UPDATE work_items SET status='queued', claimed_by=NULL, attempts=MAX(attempts-1,0) WHERE id=?",
                     (item["id"],))
        return True

    # ------------------------------------------------------------------ run
    async def run_item(self, item) -> None:
        role = self.role
        ctx = RunContext(work_item_id=item["id"], role=role.name, ref=item["ref"])
        sess_key = f"{role.name}:{item['mode']}:{item['ref']}"
        provider, switch_note = self.pick_provider()
        if switch_note:
            self.say(f"🔀 {switch_note}")
        if provider == "gpt":
            return await self.run_gpt(item, ctx, sess_key)

        resume = None if item["mode"] == "reply" else self.store.session(sess_key)
        prompt = self.build_prompt(item, resumed=resume is not None)
        if resume and self.store.get(f"lastprov:{sess_key}") == "gpt":
            prompt = ("(Lượt trước của việc này do model GPT làm thay. Đọc lại các file liên quan để nắm "
                      "tiến độ thực tế trước khi làm tiếp.)\n\n" + prompt)

        key, _ = role_api_key(role.name)
        run_id = self.store.start_run(role.name, self.name, "claude", role.model, item)
        ckpt = Checkpoint(self.ws, run_id)
        options = ClaudeAgentOptions(
            # Mỗi phiên là một process riêng, nên key riêng từng role không ảnh hưởng nhau khi chạy song song.
            env={"ANTHROPIC_API_KEY": key} if key else {},
            system_prompt=role.system_prompt,
            model=role.model,
            cwd=str(self.ws),
            mcp_servers={"team": build_team_server(self.store, self.cfg, self.ws, role, ctx)},
            allowed_tools=role.allowed_team_tools(),
            disallowed_tools=role.disallowed,
            hooks={"PreToolUse": [HookMatcher(hooks=[make_guard(role, self.ws, ckpt)])]},
            permission_mode="default",
            setting_sources=[],          # không nạp settings/plugin/CLAUDE.md của máy — mỗi agent chỉ biết vai của mình
            max_turns=self.cfg.max_turns,
            max_budget_usd=self.cfg.max_usd_per_run,
            resume=resume,
        )

        self.say(f"▶ R{run_id} #{item['id']} {item['mode']} {item['ref'] or ''}" + (" (tiếp phiên cũ)" if resume else ""))
        result: ResultMessage | None = None
        texts: list[str] = []
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock) and block.text.strip():
                            texts.append(block.text.strip())
                            self.say("  " + block.text.strip().replace("\n", " ")[:160])
                        elif getattr(block, "name", None):
                            self.say(f"  ⚙ {block.name}")
                elif isinstance(msg, ResultMessage):
                    result = msg

        usd = (result.total_cost_usd or 0.0) if result else 0.0
        turns = result.num_turns if result else 0
        self.store.add_cost(role.name, item["id"], usd, turns)
        if result and result.session_id and item["mode"] != "reply":
            self.store.save_session(sess_key, result.session_id)
            self.store.set(f"lastprov:{sess_key}", "claude")

        if ctx.report is None:
            acct = account_error(" ".join(texts)) if usd == 0 else None
            if acct:
                label, kind = acct
                self.store.end_run(run_id, usd, f"lỗi: {label}", len(ckpt.manifest))
                if self.fallback_to_gpt(item, label, kind):
                    self.say(f"✗ R{run_id} Claude lỗi ({label}) → chuyển sang GPT, làm lại việc #{item['id']}")
                    return
                # Không có GPT dự phòng: dừng cả team và báo user, không tính là agent làm hỏng việc.
                self.say(f"✗ R{run_id} lỗi tài khoản API: {label}")
                self.engine.on_account_error(item, label, role_key_var(role.name))
                return
            sub = result.subtype if result else "no-result"
            self.store.end_run(run_id, usd, f"không report ({sub})", len(ckpt.manifest))
            self.say(f"✗ R{run_id} #{item['id']} kết thúc mà không report ({sub}) ${usd:.2f}")
            self.engine.on_missing_report(item, sub)
            return
        self.finish(item, ctx, run_id, usd, len(ckpt.manifest))

    async def run_gpt(self, item, ctx: RunContext, sess_key: str) -> None:
        role = self.role
        okey, _ = role_openai_key(role.name)
        if not okey:
            self.store.x("UPDATE work_items SET status='queued', claimed_by=NULL, attempts=MAX(attempts-1,0) "
                         "WHERE id=?", (item["id"],))
            self.engine.on_account_error(item, "đang ở chế độ GPT nhưng chưa có OPENAI_API_KEY",
                                         role_key_var(role.name))
            return
        model = openai_model(role.name, role.model)
        history = None if item["mode"] == "reply" else self.store.gpt_session(sess_key)
        if history and len(json.dumps(history, ensure_ascii=False)) > GPT_HISTORY_MAX:
            history = None  # phiên quá dài → bắt đầu phiên mới (tài liệu trong docs/ vẫn còn nguyên)
        prompt = self.build_prompt(item, resumed=history is not None)
        if self.store.get(f"lastprov:{sess_key}") == "claude":
            prompt = ("(Lượt trước của việc này do model Claude làm. Đọc lại các file liên quan để nắm tiến độ "
                      "thực tế trước khi làm tiếp.)\n\n" + prompt)

        run_id = self.store.start_run(role.name, self.name, "gpt", model, item)
        ckpt = Checkpoint(self.ws, run_id)
        agent = GPTAgent(
            ws=self.ws, builtin_tools=role.builtin_tools,
            team_tools=build_team_tools(self.store, self.cfg, self.ws, role, ctx),
            check=make_check(role, self.ws), backup=ckpt.backup, model=model, key=okey,
            on_text=lambda t: self.say("  " + t.strip().replace("\n", " ")[:160]),
            on_tool=lambda n: self.say(f"  ⚙ {n}"),
        )
        self.say(f"▶ R{run_id} #{item['id']} {item['mode']} {item['ref'] or ''} [GPT {model}]"
                 + (" (tiếp phiên cũ)" if history else ""))
        try:
            res = await agent.run(role.system_prompt, prompt, history, self.cfg.max_turns,
                                  self.cfg.max_usd_per_run, lambda: ctx.report is not None)
        except GPTAccountError as e:
            self.store.end_run(run_id, 0, f"lỗi: {e}", len(ckpt.manifest))
            self.say(f"✗ R{run_id} GPT cũng lỗi: {e}")
            self.store.x("UPDATE work_items SET status='queued', claimed_by=NULL, attempts=MAX(attempts-1,0) "
                         "WHERE id=?", (item["id"],))
            self.engine.on_account_error(item, f"Claude và GPT đều lỗi ({e})", role_key_var(role.name))
            return
        except GPTError as e:
            self.store.end_run(run_id, 0, f"lỗi: {e}", len(ckpt.manifest))
            raise

        self.store.add_cost(role.name, item["id"], res.usd, res.turns)
        if item["mode"] != "reply":
            self.store.save_gpt_session(sess_key, res.messages)
            self.store.set(f"lastprov:{sess_key}", "gpt")
        if ctx.report is None:
            self.store.end_run(run_id, res.usd, f"không report ({res.stopped})", len(ckpt.manifest))
            self.say(f"✗ R{run_id} #{item['id']} kết thúc mà không report ({res.stopped}) ${res.usd:.2f}")
            self.engine.on_missing_report(item, res.stopped)
            return
        self.finish(item, ctx, run_id, res.usd, len(ckpt.manifest))

    def finish(self, item, ctx: RunContext, run_id: int, usd: float, files: int) -> None:
        rep = dict(ctx.report)
        rep["_asked"] = ctx.asked
        self.store.end_run(run_id, usd, rep["status"], files)
        self.say(f"✓ R{run_id} #{item['id']} {rep['status']} {rep.get('verdict') or ''} ${usd:.2f} — "
                 f"{rep['summary'][:120]}")
        self.engine.handle_report(item, rep)
