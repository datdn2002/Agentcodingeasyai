"""Chạy MỘT lượt làm việc bằng GPT (OpenAI Chat Completions + function calling).

Dùng làm dự phòng khi Claude lỗi (key sai / hết credit / rate limit). Agent GPT có cùng vai, cùng prompt,
cùng tool văn phòng (report, send_message, ...) và cùng rào chắn (chỉ trong workspace, chặn lệnh nguy hiểm)
như agent Claude. Tool file được cài đặt lại ở đây: Read, Write, Edit, Glob, Grep, Bash.
Chỉ dùng thư viện chuẩn — không cần cài thêm package.
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

OUT_LIMIT = 30_000
SKIP_DIRS = {".git", ".team", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next"}

GPT_RUNTIME = """

---
# LƯU Ý: phiên này chạy bằng model GPT (dự phòng cho Claude)
- Tool văn phòng không có tiền tố `mcp__team__`: gọi thẳng `report`, `send_message`, `reply_message`, `remember`,
  `board`, ... Vẫn BẮT BUỘC kết thúc bằng đúng một lần gọi `report`.
- Tool làm việc với file: `Read`, `Write`, `Edit` (old_string phải khớp chính xác và duy nhất), `Glob`, `Grep`, `Bash`
  (chỉ những tool vai của bạn được phép). Không có WebSearch/WebFetch.
- Đường dẫn tương đối tính từ thư mục dự án. Hãy đọc file trước khi sửa.
"""

BUILTIN_SPECS: dict[str, dict] = {
    "Read": {"description": "Đọc file văn bản (có số dòng) hoặc liệt kê thư mục.",
             "parameters": {"type": "object", "properties": {
                 "file_path": {"type": "string"},
                 "offset": {"type": "integer", "description": "dòng bắt đầu (từ 1)"},
                 "limit": {"type": "integer", "description": "số dòng tối đa, mặc định 2000"}},
                 "required": ["file_path"]}},
    "Write": {"description": "Tạo mới hoặc ghi đè toàn bộ một file.",
              "parameters": {"type": "object", "properties": {
                  "file_path": {"type": "string"}, "content": {"type": "string"}},
                  "required": ["file_path", "content"]}},
    "Edit": {"description": "Thay một đoạn văn bản chính xác trong file. old_string phải xuất hiện đúng 1 lần "
                            "(hoặc dùng replace_all).",
             "parameters": {"type": "object", "properties": {
                 "file_path": {"type": "string"}, "old_string": {"type": "string"},
                 "new_string": {"type": "string"}, "replace_all": {"type": "boolean"}},
                 "required": ["file_path", "old_string", "new_string"]}},
    "Glob": {"description": "Tìm file theo glob, vd `src/**/*.ts`.",
             "parameters": {"type": "object", "properties": {
                 "pattern": {"type": "string"}, "path": {"type": "string"}}, "required": ["pattern"]}},
    "Grep": {"description": "Tìm nội dung theo regex trong các file. Trả về file:dòng: nội dung.",
             "parameters": {"type": "object", "properties": {
                 "pattern": {"type": "string"}, "path": {"type": "string"},
                 "glob": {"type": "string", "description": "lọc tên file, vd *.py"}}, "required": ["pattern"]}},
    "Bash": {"description": "Chạy lệnh shell (bash) trong thư mục dự án. Dùng để chạy test, build, cài package.",
             "parameters": {"type": "object", "properties": {
                 "command": {"type": "string"},
                 "timeout": {"type": "integer", "description": "giây, mặc định 120, tối đa 600"}},
                 "required": ["command"]}},
}

_PY_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


class GPTAccountError(Exception):
    """Lỗi tài khoản OpenAI (key sai, hết quota, không có quyền model) — thử lại vô ích."""


class GPTError(Exception):
    """Lỗi tạm thời đã thử lại nhiều lần vẫn hỏng (mạng, 5xx, rate limit kéo dài)."""


@dataclass
class GPTResult:
    usd: float = 0.0
    turns: int = 0
    stopped: str = "success"
    messages: list = field(default_factory=list)


def _schema(input_schema: Any) -> dict:
    if isinstance(input_schema, dict) and "type" in input_schema:
        return input_schema
    props = {k: {"type": _PY_TYPES.get(v, "string")} for k, v in (input_schema or {}).items()}
    return {"type": "object", "properties": props, "required": list(props)}


def _find_bash() -> list[str] | None:
    if sys.platform != "win32":
        return [shutil.which("bash") or "/bin/sh", "-c"]
    for c in (os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"), r"C:\Program Files\Git\bin\bash.exe",
              r"C:\Program Files (x86)\Git\bin\bash.exe"):
        if c and Path(c).exists():
            return [c, "-c"]
    return None  # không có Git Bash → dùng shell mặc định (cmd)


def _safe_env() -> dict[str, str]:
    """Môi trường cho lệnh Bash của agent: bỏ hết API key để agent không đọc/in ra được."""
    return {k: v for k, v in os.environ.items()
            if not (k.endswith("_API_KEY") or k.startswith("AI_TEAM_KEY") or k.startswith("AI_TEAM_OPENAI_KEY"))}


class GPTAgent:
    def __init__(self, *, ws: Path, builtin_tools: list[str], team_tools: list, check: Callable[[str, dict], str | None],
                 backup: Callable[[str], None], model: str, key: str,
                 on_text: Callable[[str], None], on_tool: Callable[[str], None]):
        self.ws = ws.resolve()
        self.builtin = [t for t in ("Read", "Write", "Edit", "Glob", "Grep", "Bash") if t in builtin_tools]
        self.team = {t.name: t for t in team_tools}
        self.check, self.backup = check, backup
        self.model, self.key = model, key
        self.on_text, self.on_tool = on_text, on_tool
        self.price_in = float(os.environ.get("OPENAI_PRICE_IN", "1.25"))     # USD / 1M token (ước tính)
        self.price_out = float(os.environ.get("OPENAI_PRICE_OUT", "10"))
        self.base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

    # ------------------------------------------------------------------ OpenAI
    def specs(self) -> list[dict]:
        out = [{"type": "function", "function": {"name": n, **BUILTIN_SPECS[n]}} for n in self.builtin]
        for t in self.team.values():
            out.append({"type": "function", "function": {"name": t.name, "description": t.description,
                                                         "parameters": _schema(t.input_schema)}})
        return out

    def _post(self, body: dict) -> dict:
        req = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self.key}",
                                              "Content-Type": "application/json"})
        delays = [3, 10, 30, 60]
        for i in range(len(delays) + 1):
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")
                if e.code == 401:
                    raise GPTAccountError("OpenAI API key không hợp lệ")
                if e.code == 429 and "insufficient_quota" in text:
                    raise GPTAccountError("OpenAI hết quota/credit")
                if e.code in (403, 404) and ("model" in text.lower()):
                    raise GPTAccountError(f"key OpenAI không dùng được model `{self.model}`")
                if e.code == 400:
                    raise GPTError(f"OpenAI 400: {text[:300]}")
                err = f"OpenAI {e.code}: {text[:200]}"
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                err = f"lỗi mạng: {e}"
            if i < len(delays):
                time.sleep(delays[i])
        raise GPTError(err)

    # ------------------------------------------------------------------ tool
    def _path(self, p: str | None) -> Path:
        path = Path(p or ".")
        return (path if path.is_absolute() else self.ws / path).resolve()

    def _rel(self, p: Path) -> str:
        try:
            return p.relative_to(self.ws).as_posix()
        except ValueError:
            return str(p)

    def _walk(self, root: Path):
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for f in filenames:
                yield Path(dirpath) / f

    def _builtin(self, name: str, a: dict) -> str:
        if name == "Read":
            p = self._path(a["file_path"])
            if p.is_dir():
                return "\n".join(sorted(x.name + ("/" if x.is_dir() else "") for x in p.iterdir())) or "(trống)"
            if not p.exists():
                return f"ERROR: không có file {self._rel(p)}"
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            start = max(int(a.get("offset") or 1), 1)
            chunk = lines[start - 1:start - 1 + int(a.get("limit") or 2000)]
            return "\n".join(f"{start + i:6}\t{ln}" for i, ln in enumerate(chunk)) or "(file rỗng)"
        if name == "Write":
            p = self._path(a["file_path"])
            self.backup(str(p))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(a["content"], encoding="utf-8")
            return f"Đã ghi {self._rel(p)} ({len(a['content'])} ký tự)."
        if name == "Edit":
            p = self._path(a["file_path"])
            if not p.exists():
                return f"ERROR: không có file {self._rel(p)}"
            text = p.read_text(encoding="utf-8")
            n = text.count(a["old_string"])
            if n == 0:
                return "ERROR: không tìm thấy old_string (phải khớp chính xác, kể cả thụt lề). Đọc lại file."
            if n > 1 and not a.get("replace_all"):
                return f"ERROR: old_string xuất hiện {n} lần — thêm ngữ cảnh cho duy nhất, hoặc replace_all=true."
            self.backup(str(p))
            p.write_text(text.replace(a["old_string"], a["new_string"]), encoding="utf-8")
            return f"Đã sửa {self._rel(p)}."
        if name == "Glob":
            root = self._path(a.get("path"))
            pat = a["pattern"]
            hits = [self._rel(f) for f in self._walk(root)
                    if fnmatch.fnmatch(f.relative_to(root).as_posix(), pat)
                    or fnmatch.fnmatch(f.name, pat)]
            return "\n".join(sorted(hits)[:300]) or "(không có file nào)"
        if name == "Grep":
            root = self._path(a.get("path"))
            rx = re.compile(a["pattern"])
            out: list[str] = []
            files = [root] if root.is_file() else self._walk(root)
            for f in files:
                if a.get("glob") and not fnmatch.fnmatch(f.name, a["glob"]):
                    continue
                try:
                    if f.stat().st_size > 2_000_000:
                        continue
                    for i, ln in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                        if rx.search(ln):
                            out.append(f"{self._rel(f)}:{i}: {ln[:300]}")
                except (UnicodeDecodeError, OSError):
                    continue
                if len(out) >= 300:
                    break
            return "\n".join(out) or "(không có kết quả)"
        if name == "Bash":
            timeout = min(int(a.get("timeout") or 120), 600)
            shell = _find_bash()
            try:
                r = subprocess.run(shell + [a["command"]] if shell else a["command"], shell=shell is None,
                                   cwd=self.ws, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=timeout, env=_safe_env())
                return (f"exit code {r.returncode}\n" + (r.stdout or "") + (r.stderr or ""))
            except subprocess.TimeoutExpired:
                return f"ERROR: lệnh chạy quá {timeout}s, đã dừng."
        return f"ERROR: tool {name} không tồn tại"

    async def call_tool(self, name: str, args: dict) -> str:
        if name in self.team:
            res = await self.team[name].handler(args)
            text = "\n".join(c.get("text", "") for c in res.get("content", []))
            return ("ERROR: " if res.get("is_error") else "") + text
        if name not in self.builtin:
            return f"ERROR: bạn không được dùng tool {name}."
        denied = self.check(name, args)
        if denied:
            return "ERROR (bị chặn): " + denied
        try:
            return await asyncio.to_thread(self._builtin, name, args)
        except Exception as e:  # lỗi tool trả về cho model tự xử lý, không làm sập lượt làm việc
            return f"ERROR: {type(e).__name__}: {e}"

    # ------------------------------------------------------------------ vòng lặp
    async def run(self, system: str, prompt: str, history: list | None, max_turns: int, max_usd: float,
                  reported: Callable[[], bool]) -> GPTResult:
        res = GPTResult()
        msgs = list(history) if history else []
        sys_msg = {"role": "system", "content": system + GPT_RUNTIME}
        if msgs and msgs[0].get("role") == "system":
            msgs[0] = sys_msg
        else:
            msgs.insert(0, sys_msg)
        msgs.append({"role": "user", "content": prompt})
        specs, nudges = self.specs(), 0
        res.messages = msgs
        while True:
            if res.turns >= max_turns:
                res.stopped = "error_max_turns"
                break
            if res.usd >= max_usd:
                res.stopped = "error_max_budget_usd"
                break
            data = await asyncio.to_thread(self._post, {"model": self.model, "messages": msgs, "tools": specs})
            res.turns += 1
            u = data.get("usage") or {}
            res.usd += (u.get("prompt_tokens", 0) * self.price_in + u.get("completion_tokens", 0) * self.price_out) / 1e6
            m = data["choices"][0]["message"]
            entry = {"role": "assistant", "content": m.get("content")}
            if m.get("tool_calls"):
                entry["tool_calls"] = m["tool_calls"]
            msgs.append(entry)
            if m.get("content"):
                self.on_text(m["content"])
            calls = m.get("tool_calls") or []
            if not calls:
                if reported() or nudges >= 2:
                    break
                nudges += 1
                msgs.append({"role": "user", "content": "Bạn chưa gọi `report`. Làm tiếp nếu còn việc, "
                                                        "rồi kết thúc bằng một lần gọi `report`."})
                continue
            for c in calls:
                name = c["function"]["name"]
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                    self.on_tool(name)
                    out = await self.call_tool(name, args)
                except json.JSONDecodeError:
                    out = "ERROR: arguments không phải JSON hợp lệ."
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": out[:OUT_LIMIT]})
            if reported():
                break
        return res
