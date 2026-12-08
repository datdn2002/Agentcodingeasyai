"""Lịch sử file theo từng lượt làm việc (run) — để user "back lại" được.

Trước khi một agent (Claude hay GPT) GHI/SỬA một file qua tool Write/Edit, bản gốc được chép vào
`.team/history/R<run>/files/<đường dẫn>`. `rollback(R5)` đưa mọi file về trạng thái TRƯỚC lượt R5
(hoàn tác R5 và mọi lượt sau nó, theo thứ tự ngược).

Giới hạn: file bị thay đổi bằng lệnh Bash (vd `npm install`, script tự sinh file) không được chụp lại.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .config import team_dir


def history_dir(ws: Path) -> Path:
    return team_dir(ws) / "history"


class Checkpoint:
    def __init__(self, ws: Path, run_id: int):
        self.ws = ws.resolve()
        self.dir = history_dir(ws) / f"R{run_id}"
        self.manifest: dict[str, str] = {}   # đường dẫn tương đối -> "existed" | "new"

    def backup(self, path: str | Path) -> None:
        p = Path(path)
        p = (p if p.is_absolute() else self.ws / p).resolve()
        try:
            rel = p.relative_to(self.ws).as_posix()
        except ValueError:
            return
        if rel in self.manifest or rel.startswith(".team/"):
            return
        if p.is_file():
            dst = self.dir / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            self.manifest[rel] = "existed"
        else:
            self.manifest[rel] = "new"
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "manifest.json").write_text(json.dumps(self.manifest, ensure_ascii=False, indent=1),
                                                encoding="utf-8")


def _restore_one(ws: Path, run_id: int) -> list[str]:
    d = history_dir(ws) / f"R{run_id}"
    mf = d / "manifest.json"
    if not mf.exists():
        return []
    changed = []
    for rel, state in json.loads(mf.read_text(encoding="utf-8")).items():
        target = ws / rel
        if state == "existed":
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(d / "files" / rel, target)
        elif target.exists():
            target.unlink()
        changed.append(rel)
    return changed


def rollback(store, ws: Path, run_id: int) -> tuple[list[int], list[str]]:
    """Đưa file về trạng thái trước lượt `run_id`. Trả về (các run đã hoàn tác, các file đã khôi phục)."""
    runs = [r["id"] for r in store.q("SELECT id FROM runs WHERE id>=? AND rolled_back=0 ORDER BY id DESC",
                                     (run_id,))]
    files: set[str] = set()
    for rid in runs:
        files.update(_restore_one(ws, rid))
        store.x("UPDATE runs SET rolled_back=1 WHERE id=?", (rid,))
    store.log("user", "rollback", f"R{run_id}", f"hoàn tác {len(runs)} lượt, {len(files)} file")
    return runs, sorted(files)
