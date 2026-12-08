"""Giao diện dòng lệnh cho USER — người thật duy nhất trong team.

    python -m ai_team start "ý tưởng" [--no-ui]   # giao ý tưởng cho team
    python -m ai_team run                          # team bắt đầu làm việc (để chạy, mở terminal khác để trả lời)
    python -m ai_team inbox                        # những gì team đang chờ bạn quyết
    python -m ai_team answer H3 approve            # trả lời / duyệt
    python -m ai_team say business-analyst "..."   # nhắn trực tiếp cho một thành viên
    python -m ai_team status                       # board
    python -m ai_team log [-n 40]                  # nhật ký hoạt động
    python -m ai_team provider [auto|claude|gpt]   # xem / chọn Claude hay GPT
    python -m ai_team history [-n 30]              # lịch sử lượt làm việc + lần chuyển Claude/GPT
    python -m ai_team rollback R12                 # đưa file về trạng thái trước lượt R12
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

from .config import (TeamConfig, db_path, load_dotenv, memory_dir, openai_model, role_api_key,
                     role_openai_key)
from .engine import Engine
from .logbus import emit
from .roles import ROLE_NAMES, load_roles
from .store import Store, now
from .board import board_text


DEFAULT_ROOT = Path.home() / "ai-projects"


def open_team(workspace: Path) -> tuple[Store, TeamConfig, Engine]:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "docs").mkdir(exist_ok=True)
    memory_dir(workspace).mkdir(parents=True, exist_ok=True)
    store = Store(db_path(workspace))
    cfg = TeamConfig.load(workspace)
    return store, cfg, Engine(store, cfg, workspace)


async def run_team(store: Store, cfg: TeamConfig, engine: Engine, workspace: Path,
                   stop: asyncio.Event | None = None) -> None:
    """Chạy cả team đến khi xong dự án hoặc khi `stop` được set (web dùng để dừng)."""
    from .worker import Worker  # import muộn: các lệnh khác không cần cài SDK vẫn chạy được

    stop = stop or asyncio.Event()
    owner = claim_runner(store)  # chặn chạy trùng: CLI và web cùng chạy 1 dự án
    roles = load_roles()
    store.reset_running()
    workers = []
    for name in ROLE_NAMES:
        count = cfg.n_devs if name == "developer" else 1
        for i in range(count):
            wname = f"{name}#{i + 1}" if count > 1 else name
            workers.append(Worker(wname, roles[name], store, cfg, workspace, engine))

    tasks = [asyncio.create_task(w.loop(stop)) for w in workers]
    emit(workspace, f"Team {len(workers)} thành viên bắt đầu làm việc trong {workspace}.")
    announced: set[int] = set()
    try:
        while not stop.is_set():
            store.set("heartbeat", {"ts": time.time(), "owner": owner})
            engine.tick()
            for h in store.open_human():
                if h["id"] not in announced:
                    announced.add(h["id"])
                    emit(workspace, f"🔔 H{h['id']} [{h['kind']}] {h['title']} — cần bạn trả lời")
            if engine.phase() == "done" and not store.active_items():
                break
            await asyncio.sleep(2)
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        engine.write_board()
        if (store.get("heartbeat") or {}).get("owner") == owner:
            store.set("heartbeat", None)
        emit(workspace, "Team đã dừng (trạng thái đã lưu).")


HEARTBEAT_STALE = 15  # giây


def is_running(store: Store) -> bool:
    """Team của dự án đang chạy ở đâu đó (CLI hoặc web) — dựa vào nhịp tim trong DB, chạy được mọi hệ điều hành."""
    hb = store.get("heartbeat") or {}
    return bool(hb) and time.time() - hb.get("ts", 0) < HEARTBEAT_STALE


def claim_runner(store: Store) -> str:
    if is_running(store):
        raise RuntimeError("Team của dự án này đang chạy ở nơi khác (terminal khác hoặc web). "
                           "Dừng nó trước, hoặc đợi ~15 giây nếu nó vừa bị tắt đột ngột.")
    owner = uuid.uuid4().hex
    store.set("heartbeat", {"ts": time.time(), "owner": owner})
    return owner


def show_keys() -> None:
    seen: dict[str, list[str]] = {}
    for role in ROLE_NAMES:
        key, src = role_api_key(role)
        masked = f"…{key[-6:]}" if key else "-"
        warn = "  ⚠ không phải dạng sk-ant-api…" if key and not key.startswith("sk-ant-api") else ""
        print(f"{role:<17} {masked:<10} từ {src}{warn}")
        if key:
            seen.setdefault(key, []).append(role)
    print(f"\n→ {len(seen)} key Claude khác nhau cho {len(ROLE_NAMES)} role.")
    for roles in seen.values():
        if len(roles) > 1:
            print(f"  Dùng chung 1 key: {', '.join(roles)}")
    print("\nGPT dự phòng (dùng khi Claude lỗi):")
    from .roles import load_roles
    roles = load_roles()
    for role in ROLE_NAMES:
        key, src = role_openai_key(role)
        masked = f"…{key[-6:]}" if key else "-"
        print(f"{role:<17} {masked:<10} từ {src:<28} model {openai_model(role, roles[role].model)}")


def provider_rows(store: Store) -> list[dict]:
    out = []
    for role in ROLE_NAMES:
        st = store.get(f"provider:{role}") or {"provider": "claude"}
        out.append({"role": role, "provider": st["provider"], "reason": st.get("reason") or "",
                    "retry_at": st.get("retry_at")})
    return out


def set_provider_mode(store: Store, mode: str) -> None:
    store.set("provider_mode", mode)
    store.log("user", "provider-mode", None, mode)


def print_history(store: Store, n: int) -> None:
    print(f"Chế độ provider: {store.get('provider_mode', 'auto')}")
    for r in provider_rows(store):
        print(f"  {r['role']:<17} {r['provider']:<7} {r['reason']}")
    sw = store.q("SELECT * FROM provider_log ORDER BY id DESC LIMIT ?", (n,))
    if sw:
        print("\nCác lần chuyển Claude/GPT:")
        for r in reversed(sw):
            print(f"  {r['ts']} {r['role']:<17} {r['from_p']} → {r['to_p']}  {r['reason']}")
    runs = store.q("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,))
    if runs:
        print("\nLượt làm việc gần đây (rollback R<id> = quay về trước lượt đó):")
        for r in reversed(runs):
            rb = "  [đã hoàn tác]" if r["rolled_back"] else ""
            print(f"  R{r['id']:<4} {r['ts']} {r['role']:<17} {r['provider']:<6} {r['mode']:<10} "
                  f"{r['ref'] or '':<7} {r['files']} file  ${r['usd'] or 0:.2f}  {r['outcome'] or 'đang chạy'}{rb}")


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="ai_team", description="AI software team (Claude Agent SDK)")
    p.add_argument("--project", "-p", help="tên dự án trong thư mục gốc (dùng chung với bản web)")
    p.add_argument("--workspace", "-w", default=os.environ.get("AI_TEAM_WORKSPACE"),
                   help="hoặc đường dẫn thư mục dự án bất kỳ")
    p.add_argument("--root", default=os.environ.get("AI_TEAM_ROOT", str(DEFAULT_ROOT)),
                   help=f"thư mục chứa các dự án (mặc định {DEFAULT_ROOT})")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("start")
    sp.add_argument("idea")
    sp.add_argument("--no-ui", action="store_true", help="sản phẩm không có giao diện (bỏ qua UX)")
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("inbox")
    ap = sub.add_parser("answer")
    ap.add_argument("id", help="H<số>, ví dụ H3")
    ap.add_argument("text", nargs="+")
    yp = sub.add_parser("say")
    yp.add_argument("role", choices=ROLE_NAMES)
    yp.add_argument("text", nargs="+")
    lp = sub.add_parser("log")
    lp.add_argument("-n", type=int, default=40)
    sub.add_parser("keys", help="xem role nào dùng API key nào (đã che)")
    wp = sub.add_parser("web", help="mở giao diện web")
    wp.add_argument("--port", type=int, default=8765)
    wp.add_argument("--no-browser", action="store_true")
    sub.add_parser("projects", help="liệt kê các dự án trong thư mục gốc")
    pv = sub.add_parser("provider", help="xem / chọn model: auto (Claude, lỗi thì GPT) | claude | gpt")
    pv.add_argument("mode", nargs="?", choices=["auto", "claude", "gpt"])
    hp = sub.add_parser("history", help="lịch sử lượt làm việc và các lần chuyển Claude/GPT")
    hp.add_argument("-n", type=int, default=30)
    rp = sub.add_parser("rollback", help="đưa file về trạng thái trước một lượt làm việc")
    rp.add_argument("run", help="R<số>, xem bằng lệnh history")
    args = p.parse_args(argv)
    load_dotenv()
    root = Path(args.root).expanduser().resolve()

    if args.cmd == "keys":
        show_keys()
        return
    if args.cmd == "web":
        from .web import serve
        serve(root, args.port, open_browser=not args.no_browser)
        return
    if args.cmd == "projects":
        found = sorted(d for d in root.iterdir() if db_path(d).exists()) if root.exists() else []
        for d in found:
            s = Store(db_path(d))
            print(f"{d.name:<24} {s.get('phase', 'idle'):<13} ${s.total_cost():<7.2f} "
                  f"{'● đang chạy' if is_running(s) else ''}")
        if not found:
            print(f"Chưa có dự án trong {root}")
        return

    if args.project:
        ws = (root / args.project).resolve()
    elif args.workspace:
        ws = Path(args.workspace).expanduser().resolve()
    else:
        sys.exit("Chọn dự án: -p <tên>  (vd: python -m ai_team -p todo-app status)  hoặc -w <đường dẫn>")
    store, cfg, engine = open_team(ws)

    if args.cmd == "start":
        if engine.phase() not in ("idle", "done"):
            sys.exit(f"Dự án trong {ws} đang ở phase '{engine.phase()}'. Dùng workspace khác (-w) cho dự án mới.")
        engine.start(args.idea, has_ui=not args.no_ui)
        engine.write_board()
        sel = f"-p {args.project}" if args.project else f'-w "{ws}"'
        print(f"Đã giao ý tưởng cho team. Chạy: python -m ai_team {sel} run   (hoặc mở bản web)")

    elif args.cmd == "run":
        if engine.phase() == "idle":
            sys.exit("Chưa có dự án. Chạy `start \"ý tưởng\"` trước.")
        try:
            asyncio.run(run_team(store, cfg, engine, ws))
        except KeyboardInterrupt:
            print("\nĐã dừng. Chạy lại `run` để làm tiếp.")
        except RuntimeError as e:
            sys.exit(str(e))

    elif args.cmd == "status":
        print(board_text(store))
        print(f"\nTrần chi phí: ${store.get('budget_cap', cfg.max_total_usd):.2f}"
              + (" — ĐANG TẠM DỪNG" if engine.paused() else ""))

    elif args.cmd == "inbox":
        reqs = store.open_human()
        msgs = store.q("SELECT * FROM messages WHERE to_role='user' AND read=0 ORDER BY id")
        if not reqs and not msgs:
            print("Không có gì chờ bạn. 👍")
        for h in reqs:
            print(f"\n━━ H{h['id']} [{h['kind']}] {h['title']}  ({h['created_at']})\n{h['body']}")
        for m in msgs:
            print(f"\n✉ #{m['id']} từ {m['from_role']} [{m['ref'] or ''}]:\n{m['body']}")
        if msgs:
            store.x("UPDATE messages SET read=1 WHERE to_role='user'")
        if reqs:
            print("\nTrả lời: python -m ai_team answer H<số> <nội dung>   (approve / skip / continue / hướng dẫn tự do)")

    elif args.cmd == "answer":
        hid = int(args.id.upper().lstrip("H"))
        h = store.one("SELECT * FROM human_requests WHERE id=?", (hid,))
        if not h or h["status"] != "open":
            sys.exit(f"H{hid} không tồn tại hoặc đã được trả lời.")
        store.x("UPDATE human_requests SET status='answered', answer=?, answered_at=? WHERE id=?",
                (" ".join(args.text), now(), hid))
        print(f"Đã ghi câu trả lời cho H{hid}. Team sẽ xử lý trong vài giây (nếu `run` đang chạy).")

    elif args.cmd == "say":
        mid = store.send("user", args.role, " ".join(args.text), None, True)
        store.enqueue(args.role, "reply", f"M{mid}", f"Tin nhắn #{mid} từ USER cần bạn trả lời.", priority=0)
        print(f"Đã gửi tin #{mid} cho {args.role}. Câu trả lời sẽ hiện trong `inbox`.")

    elif args.cmd == "provider":
        if args.mode:
            set_provider_mode(store, args.mode)
            print(f"Đã chọn chế độ {args.mode}. Áp dụng từ lượt làm việc tiếp theo của mỗi role.")
        print_history(store, 10)

    elif args.cmd == "history":
        print_history(store, args.n)

    elif args.cmd == "rollback":
        from .checkpoint import rollback
        if is_running(store):
            sys.exit("Team đang chạy — dừng team trước khi rollback để agent không ghi đè giữa chừng.")
        rid = int(args.run.upper().lstrip("R"))
        if not store.one("SELECT id FROM runs WHERE id=?", (rid,)):
            sys.exit(f"Không có lượt R{rid}. Xem: history")
        runs, files = rollback(store, ws, rid)
        print(f"Đã hoàn tác {len(runs)} lượt (R{', R'.join(map(str, runs))}), khôi phục {len(files)} file:")
        for f in files:
            print("  " + f)
        print("Lưu ý: chỉ file (docs, code) được khôi phục; board/trạng thái task không quay lại. "
              "Dùng `say` để báo team nếu cần làm lại.")

    elif args.cmd == "log":
        rows = store.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (args.n,))
        for r in reversed(rows):
            print(f"{r['ts']} {r['actor']:>16} {r['kind']:<10} {r['ref'] or '':<8} {r['detail']}")


if __name__ == "__main__":
    main()
