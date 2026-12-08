"""Bản tóm tắt board — không phụ thuộc SDK để lệnh status/inbox chạy được ở mọi nơi."""
from __future__ import annotations

from .store import Store, jl


def board_text(store: Store) -> str:
    lines = [f"Phase: {store.get('phase', 'idle')} | Chi phí: ${store.total_cost():.2f} | "
             f"Lần gọi agent: {store.total_calls()}"]
    tasks = store.tasks()
    if tasks:
        lines.append("\nTASKS (id | status | stories | depends | files | review/qa-fail/calls)")
        for t in tasks:
            lines.append(f"- {t['id']} | {t['status']} | {','.join(jl(t['stories']))} | {','.join(jl(t['depends']))}"
                         f" | {','.join(jl(t['files']))} | {t['review_rounds']}/{t['qa_fails']}/{t['calls']} | {t['title']}")
    bugs = store.q("SELECT * FROM bugs WHERE status!='closed'")
    if bugs:
        lines.append("\nBUGS MỞ")
        lines += [f"- {b['id']} {b['severity']} ({b['task_id']}) reopened={b['reopened']}: {b['title']}" for b in bugs]
    crs = store.q("SELECT * FROM change_requests WHERE status IN ('open','escalated')")
    if crs:
        lines.append("\nCHANGE REQUESTS ĐANG XỬ LÝ")
        lines += [f"- {c['id']} [{c['status']}] từ {c['raised_by']}: {c['description'][:100]}" for c in crs]
    active = store.q("SELECT * FROM work_items WHERE status IN ('queued','running','waiting') ORDER BY id")
    if active:
        lines.append("\nĐANG LÀM / CHỜ")
        lines += [f"- #{w['id']} {w['role']}:{w['mode']} {w['ref'] or ''} [{w['status']}]" for w in active]
    return "\n".join(lines)
