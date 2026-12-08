"""Giao diện web cục bộ cho AI team — chỉ dùng thư viện chuẩn Python.

    python -m ai_team web [--root C:\\ai-projects] [--port 8765]

Mỗi thư mục con của --root là một dự án. Server chỉ lắng nghe 127.0.0.1 (không mở ra mạng ngoài).
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .config import db_path, role_api_key, role_openai_key
from .logbus import emit, since
from .roles import ROLE_NAMES
from .store import Store, jl, now

STATIC = Path(__file__).parent / "web" / "index.html"
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
PHASES = ["discovery", "requirements", "gate_a", "design", "plan", "alignment", "gate_b",
          "build", "qa", "gate_c", "release", "done"]


class Runner:
    """Chạy team của một dự án trong thread nền (event loop riêng), dừng được từ web."""

    def __init__(self, ws: Path):
        self.ws = ws
        self.thread: threading.Thread | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop_event: asyncio.Event | None = None

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> None:
        if self.running():
            return
        from .cli import open_team, run_team

        def target() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop
            self.stop_event = asyncio.Event()
            try:
                store, cfg, engine = open_team(self.ws)
                loop.run_until_complete(run_team(store, cfg, engine, self.ws, self.stop_event))
            except Exception as e:  # noqa: BLE001
                emit(self.ws, f"[web] Team dừng vì lỗi: {e}")
                traceback.print_exc()
            finally:
                loop.close()

        self.thread = threading.Thread(target=target, name=f"team-{self.ws.name}", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.running() and self.loop and self.stop_event:
            self.loop.call_soon_threadsafe(self.stop_event.set)


class App:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.stores: dict[str, Store] = {}
        self.runners: dict[str, Runner] = {}
        self.lock = threading.Lock()

    # ---------- helpers ----------
    def ws(self, name: str) -> Path:
        if not NAME_RE.match(name):
            raise ValueError("Tên dự án chỉ gồm chữ, số, - và _")
        return self.root / name

    def store(self, name: str) -> Store:
        with self.lock:
            if name not in self.stores:
                ws = self.ws(name)
                if not db_path(ws).exists():
                    raise FileNotFoundError(name)
                self.stores[name] = Store(db_path(ws))
            return self.stores[name]

    def runner(self, name: str) -> Runner:
        with self.lock:
            return self.runners.setdefault(name, Runner(self.ws(name)))

    def is_running(self, name: str) -> bool:
        """Đang chạy ở web này HOẶC ở một terminal CLI (nhịp tim trong DB)."""
        from .cli import is_running
        return self.runner(name).running() or is_running(self.store(name))

    def run(self, name: str) -> dict:
        if self.is_running(name):
            raise ValueError("Team của dự án này đang chạy rồi (có thể ở một terminal CLI).")
        self.runner(name).start()
        return {"ok": True}

    def stop(self, name: str) -> dict:
        r = self.runner(name)
        if not r.running() and self.is_running(name):
            raise ValueError("Team đang chạy ở terminal CLI — dừng bằng Ctrl+C ở terminal đó.")
        r.stop()
        return {"ok": True}

    # ---------- API ----------
    def projects(self) -> list[dict]:
        out = []
        for d in sorted(p for p in self.root.iterdir() if p.is_dir() and db_path(p).exists()):
            s = self.store(d.name)
            out.append({"name": d.name, "phase": s.get("phase", "idle"), "cost": round(s.total_cost(), 2),
                        "running": self.is_running(d.name), "waiting": len(s.open_human()),
                        "idea": (s.get("idea", "") or "")[:120]})
        return out

    def create(self, body: dict) -> dict:
        from .cli import open_team
        name = body.get("name", "").strip()
        idea = body.get("idea", "").strip()
        if not idea:
            raise ValueError("Hãy nhập ý tưởng")
        ws = self.ws(name)
        if db_path(ws).exists():
            raise ValueError(f"Dự án '{name}' đã tồn tại")
        store, cfg, engine = open_team(ws)
        overrides = {k: body[k] for k in ("n_devs", "max_total_usd", "max_usd_per_run") if body.get(k) not in (None, "")}
        if overrides:
            (ws / ".team" / "config.json").write_text(json.dumps(overrides, indent=2), encoding="utf-8")
            cfg = type(cfg).load(ws)
            engine.cfg = cfg
        engine.start(idea, has_ui=not body.get("no_ui"))
        engine.write_board()
        with self.lock:
            self.stores[name] = store
        if body.get("autostart"):
            self.runner(name).start()
        return {"ok": True, "name": name}

    def state(self, name: str) -> dict:
        from .cli import provider_rows
        s = self.store(name)
        rows = lambda sql, a=(): [dict(r) for r in s.q(sql, a)]  # noqa: E731
        tasks = rows("SELECT * FROM tasks ORDER BY id")
        for t in tasks:
            for k in ("stories", "depends", "files"):
                t[k] = jl(t[k])
        return {
            "name": name,
            "idea": s.get("idea", ""),
            "phase": s.get("phase", "idle"),
            "phases": PHASES,
            "has_ui": s.get("has_ui", True),
            "running": self.is_running(name),
            "running_here": self.runner(name).running(),
            "paused": bool(s.get("paused", False)),
            "cost": round(s.total_cost(), 3),
            "cap": s.get("budget_cap", None),
            "calls": s.total_calls(),
            "human": rows("SELECT * FROM human_requests WHERE status='open' ORDER BY id"),
            "answered": rows("SELECT * FROM human_requests WHERE status!='open' ORDER BY id DESC LIMIT 15"),
            "tasks": tasks,
            "stories": rows("SELECT * FROM stories ORDER BY id"),
            "bugs": rows("SELECT * FROM bugs ORDER BY id"),
            "crs": rows("SELECT * FROM change_requests ORDER BY id"),
            "active": rows("SELECT id, role, mode, ref, status, claimed_by, attempts FROM work_items "
                           "WHERE status IN ('queued','running','waiting') ORDER BY id"),
            "cost_by_role": rows("SELECT role, ROUND(SUM(usd),3) AS usd, COUNT(*) AS calls FROM costs GROUP BY role "
                                 "ORDER BY usd DESC"),
            "messages": rows("SELECT * FROM messages ORDER BY id DESC LIMIT 60"),
            "provider_mode": s.get("provider_mode", "auto"),
            "providers": provider_rows(s),
            "switches": rows("SELECT * FROM provider_log ORDER BY id DESC LIMIT 40"),
            "runs": rows("SELECT * FROM runs ORDER BY id DESC LIMIT 80"),
        }

    def set_provider(self, name: str, body: dict) -> dict:
        mode = body.get("mode")
        if mode not in ("auto", "claude", "gpt"):
            raise ValueError("mode phải là auto | claude | gpt")
        from .cli import set_provider_mode
        set_provider_mode(self.store(name), mode)
        emit(self.ws(name), f"[user] chọn chế độ model: {mode}")
        return {"ok": True}

    def rollback(self, name: str, body: dict) -> dict:
        from .checkpoint import rollback
        s = self.store(name)
        if self.is_running(name):
            raise ValueError("Team đang chạy — bấm Dừng team trước khi quay lại.")
        rid = int(str(body.get("run", "")).upper().lstrip("R"))
        if not s.one("SELECT id FROM runs WHERE id=?", (rid,)):
            raise ValueError(f"Không có lượt R{rid}")
        runs, files = rollback(s, self.ws(name), rid)
        emit(self.ws(name), f"[user] quay về trước R{rid}: hoàn tác {len(runs)} lượt, {len(files)} file")
        return {"ok": True, "runs": runs, "files": files}

    def answer(self, name: str, body: dict) -> dict:
        s = self.store(name)
        hid, text = int(body["id"]), str(body.get("text", "")).strip()
        if not text:
            raise ValueError("Câu trả lời trống")
        h = s.one("SELECT status FROM human_requests WHERE id=?", (hid,))
        if not h or h["status"] != "open":
            raise ValueError(f"H{hid} không còn mở")
        s.x("UPDATE human_requests SET status='answered', answer=?, answered_at=? WHERE id=?", (text, now(), hid))
        emit(self.ws(name), f"[user] trả lời H{hid}: {text[:100]}")
        if not self.runner(name).running():
            return {"ok": True, "note": "Đã ghi. Team đang dừng — bấm Chạy để team xử lý."}
        return {"ok": True}

    def say(self, name: str, body: dict) -> dict:
        s = self.store(name)
        role, text = body.get("role"), str(body.get("text", "")).strip()
        if role not in ROLE_NAMES or not text:
            raise ValueError("Chọn role và nhập nội dung")
        mid = s.send("user", role, text, None, True)
        s.enqueue(role, "reply", f"M{mid}", f"Tin nhắn #{mid} từ USER cần bạn trả lời.", priority=0)
        return {"ok": True, "id": mid}

    def docs(self, name: str) -> list[str]:
        d = self.ws(name) / "docs"
        if not d.exists():
            return []
        return sorted(str(p.relative_to(d)).replace("\\", "/") for p in d.rglob("*.md"))

    def doc(self, name: str, rel: str) -> dict:
        d = (self.ws(name) / "docs").resolve()
        p = (d / rel).resolve()
        if d not in p.parents or not p.is_file():
            raise FileNotFoundError(rel)
        return {"path": rel, "content": p.read_text(encoding="utf-8", errors="replace")}

    def keys(self) -> list[dict]:
        out = []
        for r in ROLE_NAMES:
            k, src = role_api_key(r)
            ok, osrc = role_openai_key(r)
            out.append({"role": r, "key": f"…{k[-6:]}" if k else None, "source": src,
                        "openai_key": f"…{ok[-6:]}" if ok else None, "openai_source": osrc})
        return out


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # im lặng, log của team đã đủ ồn
            pass

        def _send(self, code: int, payload, ctype="application/json; charset=utf-8") -> None:
            data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def _route(self, method: str) -> None:
            url = urlparse(self.path)
            parts = [unquote(p) for p in url.path.strip("/").split("/") if p]
            qs = parse_qs(url.query)
            try:
                if method == "GET" and not parts:
                    return self._send(200, STATIC.read_bytes(), "text/html; charset=utf-8")
                if parts[:1] != ["api"]:
                    return self._send(404, {"error": "not found"})
                if method == "POST":
                    # chặn trang web lạ gửi lệnh vào localhost (CSRF): chỉ nhận JSON từ chính trang này
                    if "application/json" not in (self.headers.get("Content-Type") or ""):
                        return self._send(415, {"error": "JSON only"})
                    origin = self.headers.get("Origin")
                    if origin and not re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin):
                        return self._send(403, {"error": "forbidden origin"})
                p = parts[1:]
                if method == "GET" and p == ["projects"]:
                    return self._send(200, app.projects())
                if method == "POST" and p == ["projects"]:
                    return self._send(200, app.create(self._body()))
                if method == "GET" and p == ["keys"]:
                    return self._send(200, app.keys())
                if len(p) >= 3 and p[0] == "p":
                    name, action = p[1], p[2]
                    if method == "GET" and action == "state":
                        return self._send(200, app.state(name))
                    if method == "GET" and action == "activity":
                        after = int(qs.get("after", ["0"])[0])
                        return self._send(200, since(app.ws(name), after))
                    if method == "GET" and action == "docs":
                        return self._send(200, app.docs(name))
                    if method == "GET" and action == "doc":
                        return self._send(200, app.doc(name, qs.get("path", [""])[0]))
                    if method == "POST" and action == "answer":
                        return self._send(200, app.answer(name, self._body()))
                    if method == "POST" and action == "say":
                        return self._send(200, app.say(name, self._body()))
                    if method == "POST" and action == "run":
                        return self._send(200, app.run(name))
                    if method == "POST" and action == "provider":
                        return self._send(200, app.set_provider(name, self._body()))
                    if method == "POST" and action == "rollback":
                        return self._send(200, app.rollback(name, self._body()))
                    if method == "POST" and action == "stop":
                        return self._send(200, app.stop(name))
                return self._send(404, {"error": "not found"})
            except (ValueError, KeyError) as e:
                return self._send(400, {"error": str(e)})
            except FileNotFoundError as e:
                return self._send(404, {"error": f"Không tìm thấy: {e}"})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

        def do_GET(self):  # noqa: N802
            self._route("GET")

        def do_POST(self):  # noqa: N802
            self._route("POST")

    return Handler


def serve(root: Path, port: int, open_browser: bool = True) -> None:
    app = App(root)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    url = f"http://127.0.0.1:{port}"
    print(f"AI Team web: {url}\nDự án lưu tại: {root}\nCtrl+C để tắt (các team đang chạy sẽ dừng, trạng thái được lưu).")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for r in app.runners.values():
            r.stop()
        for r in app.runners.values():
            if r.thread:
                r.thread.join(timeout=15)
        server.server_close()
