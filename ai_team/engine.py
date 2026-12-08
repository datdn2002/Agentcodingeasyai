"""Scrum Master bằng code: quy trình, cổng duyệt, cầu dao chống lặp, thẩm quyền, ngân sách.

Agent tự do làm việc và trao đổi với nhau; nhưng LUẬT CHƠI nằm ở đây — xác định, không phụ thuộc vào việc
model có "nhớ" luật hay không.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .config import TeamConfig
from .logbus import emit
from .store import Store, jl, now

NONE_WORDS = {"", "none", "không", "khong", "n/a", "na", "null", "-"}
APPROVE_WORDS = ("approve", "ok", "duyệt", "duyet", "đồng ý", "dong y", "yes", "continue", "tiếp", "tiep")
SKIP_WORDS = ("skip", "bỏ", "bo qua", "bỏ qua", "cancel", "hủy", "huy")


def clean(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        v = "\n".join(str(x) for x in v)
    s = str(v).strip()
    return "" if s.lower() in NONE_WORDS else s


def verdict(rep: dict) -> str:
    return clean(rep.get("verdict")).upper().replace(" ", "_")


def is_approve(answer: str) -> bool:
    return answer.strip().lower().startswith(APPROVE_WORDS)


def is_skip(answer: str) -> bool:
    return answer.strip().lower().startswith(SKIP_WORDS)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "item"


class Engine:
    def __init__(self, store: Store, cfg: TeamConfig, workspace: Path):
        self.s, self.cfg, self.ws = store, cfg, workspace
        self.docs = workspace / "docs"

    # ================================================================== basics
    def phase(self) -> str:
        return self.s.get("phase", "idle")

    def set_phase(self, p: str) -> None:
        self.s.set("phase", p)
        self.s.log("scrum-master", "phase", None, p)
        emit(self.ws, f"[scrum-master] ══ phase → {p}")

    def paused(self) -> bool:
        return bool(self.s.get("paused", False))

    def note(self, msg: str) -> None:
        emit(self.ws, f"[scrum-master] {msg}")

    def start(self, idea: str, has_ui: bool) -> None:
        self.s.set("idea", idea)
        self.s.set("has_ui", has_ui)
        self.s.set("budget_cap", self.cfg.max_total_usd)
        self.set_phase("discovery")
        self.s.enqueue("product-manager", "brief", None,
                       f"Ý tưởng từ user:\n\n{idea}\n\nViết docs/01-product-brief.md (mode: brief).")

    # ================================================================== reports
    def handle_report(self, item, rep: dict) -> None:
        wid, role, mode, ref = item["id"], item["role"], item["mode"], item["ref"]
        self.s.set_item(wid, report=json.dumps(rep, ensure_ascii=False))
        self.s.log(role, "report", ref, f"#{wid} {mode} {rep['status']} {clean(rep.get('verdict'))}: {rep['summary'][:200]}")

        task = self.s.task(ref) if ref else None
        if task and mode != "reply":
            self.s.set_task(ref, calls=task["calls"] + 1)   # ngưỡng được kiểm tra trong _dev_again

        cr = clean(rep.get("change_request"))
        if cr:
            self.new_cr(role, ref, cr)

        status = rep["status"]
        if status == "WAITING":
            asked = rep.get("_asked") or []
            if asked:
                self.s.set_item(wid, status="waiting", waiting_on=json.dumps({"messages": asked}))
            else:
                self.s.set_item(wid, status="queued",
                                instructions=item["instructions"] + "\n\n(Lần trước bạn báo WAITING nhưng chưa gửi "
                                "câu hỏi nào có expects_reply=true. Hãy gửi câu hỏi hoặc làm tiếp.)")
        elif status == "NEEDS_INPUT":
            qs = clean(rep.get("open_questions")) or clean(rep.get("escalate_reason"))
            hid = self.s.ask_human("question", f"W{wid}", f"{role} cần bạn trả lời ({mode} {ref or ''})",
                                   f"{rep['summary']}\n\nCâu hỏi:\n{qs}")
            self.s.set_item(wid, status="waiting", waiting_on=json.dumps({"human": hid}))
        elif status == "BLOCKED":
            key = f"blocked:{role}:{mode}:{ref}"
            n = self.s.get(key, 0) + 1
            self.s.set(key, n)
            self.s.set_item(wid, status="done")
            if n >= self.cfg.max_blocked:
                self.escalate(ref or f"{role}:{mode}", f"{role} bị BLOCKED {n} lần ở {mode}: {rep['summary']}",
                              resume={"role": role, "mode": mode, "ref": ref, "instructions": item["instructions"]})
            else:
                self.s.enqueue(role, mode, ref, item["instructions"] +
                               f"\n\n(Lần trước bạn bị BLOCKED: {rep['summary']}. Kiểm tra lại đầu vào; nếu thiếu thông tin "
                               "từ đồng nghiệp thì hỏi họ bằng send_message.)")
        else:  # DONE
            self.s.set_item(wid, status="done")
            handler = getattr(self, f"on_{role.replace('-', '_')}_{mode.replace('-', '_')}", None)
            if handler:
                handler(item, rep)
        self.write_board()

    def on_missing_report(self, item, subtype: str) -> None:
        if subtype == "error_max_budget_usd" or item["attempts"] >= 2:
            self.s.set_item(item["id"], status="failed")
            self.escalate(item["ref"] or f"{item['role']}:{item['mode']}",
                          f"{item['role']} không hoàn thành {item['mode']} ({subtype}) sau {item['attempts']} lần",
                          resume={"role": item["role"], "mode": item["mode"], "ref": item["ref"],
                                  "instructions": item["instructions"]})
        else:
            self.s.set_item(item["id"], status="queued",
                            instructions=item["instructions"] + "\n\n(Lần trước bạn dừng mà chưa gọi report. "
                            "Làm tiếp phần còn dang dở rồi gọi report.)")

    def on_account_error(self, item, problem: str, key_var: str) -> None:
        """Key sai / hết credit: trả việc về hàng đợi (không tính lần thử), dừng cả team, hỏi user một lần."""
        self.s.x("UPDATE work_items SET status='queued', claimed_by=NULL, attempts=MAX(attempts-1,0) WHERE id=?",
                 (item["id"],))
        if not self.paused():
            self.note(f"⛔ Tạm dừng cả team: {problem}")
        self.s.set("paused", True)
        self.s.ask_human("account", "API", f"Lỗi tài khoản API: {problem}",
                         f"Role `{item['role']}` không gọi được Claude ({problem}). Team đã tạm dừng, chưa tốn tiền.\n\n"
                         f"Cách sửa:\n"
                         f"1. Lấy API key tại https://platform.claude.com → Settings → API Keys "
                         f"(key đúng bắt đầu bằng `sk-ant-api03-`).\n"
                         f"2. Nạp credit ở Settings → Billing (gói Claude Pro không dùng cho API).\n"
                         f"3. Sửa `ANTHROPIC_API_KEY` (hoặc `{key_var}`) trong file `.env`.\n"
                         f"4. Lưu file rồi trả lời `continue` ở đây (không cần khởi động lại; key được đọc lại mỗi lần).\n"
                         f"Muốn team tự chuyển sang GPT khi Claude lỗi: thêm `OPENAI_API_KEY=...` vào `.env` "
                         f"(chế độ provider phải là `auto`).\n"
                         f"Kiểm tra key đang dùng: `python -m ai_team keys`.")

    def on_crash(self, item, err: str) -> None:
        self.on_missing_report(item, f"crash: {err[:200]}")

    # ================================================================== phase 1-2
    def on_product_manager_brief(self, item, rep):
        self.set_phase("requirements")
        self.s.enqueue("business-analyst", "requirements", None,
                       "Viết docs/02-requirements.md từ docs/01-product-brief.md (mode: requirements). "
                       "Chỗ nào brief chưa rõ, hỏi product-manager bằng send_message.")

    def on_business_analyst_requirements(self, item, rep):
        self.set_phase("gate_a")
        self.s.ask_human("gate", "GATE_A", "GATE A — duyệt phạm vi & requirements",
                         f"{rep['summary']}\n\nCâu hỏi mở:\n{clean(rep.get('open_questions')) or '(không)'}\n\n"
                         "Đọc docs/01-product-brief.md và docs/02-requirements.md.\n"
                         "Trả lời `approve`, hoặc ghi những gì cần sửa.")

    # ================================================================== phase 3-4
    def on_ux_designer_design(self, item, rep):
        self.start_plan()

    def start_plan(self, fix: str = "") -> None:
        self.set_phase("plan")
        self.s.set("plan_done", [])
        extra = f"\n\nCẦN SỬA THEO GÓP Ý:\n{fix}" if fix else ""
        self.s.enqueue("tech-lead", "plan", None,
                       "mode: plan. Viết docs/04-architecture.md, các file docs/tasks/T-xxx-*.md và đăng ký từng task "
                       "bằng create_task. Task T-001 là scaffold." + extra)
        self.s.enqueue("qa-tester", "plan", None,
                       "mode: plan. Viết docs/05-test-plan.md từ requirements (đọc 04-architecture.md nếu đã có; "
                       "hỏi tech-lead về lệnh test nếu cần)." + extra)

    def _plan_part_done(self, part: str) -> None:
        done = set(self.s.get("plan_done", [])) | {part}
        self.s.set("plan_done", sorted(done))
        if {"tech-lead", "qa-tester"} <= done:
            self.set_phase("alignment")
            self.s.set("align", {})
            self.s.enqueue("product-manager", "scope-review", None,
                           "mode: scope-review (sau khi lập plan, trước khi code).")
            self.s.enqueue("business-analyst", "traceability-review", None, "mode: traceability-review.")

    def on_tech_lead_plan(self, item, rep):
        if not self.s.tasks():
            self.s.enqueue("tech-lead", "plan", None, item["instructions"] +
                           "\n\n(Bạn chưa đăng ký task nào bằng create_task — bắt buộc phải đăng ký.)")
            return
        self._plan_part_done("tech-lead")

    def on_qa_tester_plan(self, item, rep):
        self._plan_part_done("qa-tester")

    def on_business_analyst_traceability_review(self, item, rep):
        self._record_review("align", "ba", rep)

    def on_product_manager_scope_review(self, item, rep):
        self._record_review("final" if self.phase() == "qa" else "align", "pm", rep)

    def on_qa_tester_regression(self, item, rep):
        self._record_review("final", "qa", rep)

    def _record_review(self, bucket: str, who: str, rep: dict) -> None:
        data = self.s.get(bucket, {})
        data[who] = {"verdict": verdict(rep), "summary": rep["summary"],
                     "fixes": clean(rep.get("fixes_required")) or clean(rep.get("escalate_reason"))}
        self.s.set(bucket, data)
        if bucket == "align" and {"pm", "ba"} <= data.keys():
            self._check_alignment(data)
        if bucket == "final" and {"pm", "qa"} <= data.keys():
            self._gate_c(data)

    def _check_alignment(self, data: dict) -> None:
        verdicts = {d["verdict"] for d in data.values()}
        findings = "\n".join(f"- {k.upper()} [{d['verdict']}]: {d['summary']}\n  {d['fixes']}" for k, d in data.items())
        if "DRIFT_MAJOR" in verdicts:
            self._gate_b(f"⚠ PM/BA phát hiện LỆCH LỚN:\n{findings}")
        elif "DRIFT_MINOR" in verdicts:
            rounds = self.s.get("alignment_rounds", 0) + 1
            self.s.set("alignment_rounds", rounds)
            if rounds > self.cfg.max_alignment_rounds:
                self.escalate("alignment", f"Đã sửa plan {rounds - 1} lần mà PM/BA vẫn chưa ALIGNED.\n{findings}",
                              resume={"special": "alignment"})
            else:
                self.note(f"PM/BA yêu cầu sửa plan (lần {rounds})")
                self.start_plan(fix=findings)
        else:
            self._gate_b(f"PM/BA: ALIGNED\n{findings}")

    def _gate_b(self, alignment: str) -> None:
        self.set_phase("gate_b")
        tasks = [t for t in self.s.tasks() if t["status"] != "cancelled"]
        groups = sorted({t["grp"] for t in tasks})
        self.s.ask_human("gate", "GATE_B", "GATE B — duyệt kiến trúc & kế hoạch",
                         f"{len(tasks)} task, parallel groups: {', '.join(groups)}\n\n{alignment}\n\n"
                         "Đọc docs/04-architecture.md, docs/tasks/, docs/05-test-plan.md, docs/alignment-log.md.\n"
                         "Trả lời `approve`, hoặc ghi yêu cầu đổi (stack, cắt phạm vi, ...).")

    # ================================================================== phase 5: build
    def schedule_build(self) -> None:
        if self.phase() != "build" or self.paused() or self.s.get("scope_hold"):
            return
        tasks = self.s.tasks()
        if not tasks:
            return
        finished = {t["id"] for t in tasks if t["status"] in ("done", "cancelled")}
        first = tasks[0]
        busy: set[str] = set()
        for t in tasks:
            if t["status"] in ("in-progress", "review", "qa"):
                busy |= set(jl(t["files"]))
        for t in tasks:
            if t["status"] != "todo":
                continue
            if first["id"] not in finished and t["id"] != first["id"]:
                continue  # scaffold chạy một mình trước
            if not set(jl(t["depends"])) <= finished:
                continue
            files = set(jl(t["files"]))
            if files & busy:
                continue  # trùng file với task đang làm -> chờ, tránh dẫm chân nhau
            busy |= files
            self.s.set_task(t["id"], status="in-progress")
            self.s.enqueue("developer", "implement", t["id"], f"Implement {t['id']}: {t['title']}.")
        if first["id"] in finished and not self.s.get("devops_setup"):
            self.s.set("devops_setup", True)
            self.s.enqueue("devops-engineer", "setup", None,
                           "Scaffold đã xong. Setup CI (lint+test+build), .gitignore, .env.example, Docker nếu cần.")
        self._maybe_finish_build(tasks)

    def _maybe_finish_build(self, tasks) -> None:
        if any(t["status"] not in ("done", "cancelled") for t in tasks):
            return
        if self.s.q("SELECT 1 FROM change_requests WHERE status IN ('open','escalated')"):
            return
        busy_roles = self.s.q("SELECT 1 FROM work_items WHERE status IN ('queued','running','waiting') "
                              "AND role IN ('developer','tech-lead','qa-tester','business-analyst','product-manager')")
        if busy_roles:
            return
        self.set_phase("qa")
        self.s.set("final", {})
        self.s.enqueue("qa-tester", "regression", None, "mode: regression. Viết docs/06-test-report.md, kết luận GO/NO-GO.")
        self.s.enqueue("product-manager", "scope-review", None, "mode: scope-review — lần soát cuối trước release.")

    def _dev_again(self, tid: str, why: str) -> None:
        """Giao lại task cho developer — trừ khi task đã ngốn quá nhiều lượt (cầu dao)."""
        calls = self.s.task(tid)["calls"]
        if calls >= self.cfg.max_task_calls:
            self.escalate(tid, f"Task đã tốn {calls} lần gọi agent (ngưỡng {self.cfg.max_task_calls}). Lý do vòng "
                               f"tiếp theo: {why}", {"role": "developer", "mode": "implement", "ref": tid,
                                                     "instructions": why})
            return
        self.s.set_task(tid, status="in-progress")
        self.s.enqueue("developer", "implement", tid, why)

    def on_developer_implement(self, item, rep):
        tid = item["ref"]
        t = self.s.task(tid)
        if not t or t["status"] in ("escalated", "cancelled"):
            return
        self.s.set_task(tid, status="review")
        self.s.enqueue("tech-lead", "review", tid,
                       f"mode: review {tid}. Vòng {t['review_rounds'] + 1}. Dev báo: {rep['summary']}\n"
                       f"Test: {clean(rep.get('tests')) or '(không nêu)'}\nDispute: {clean(rep.get('disputes')) or 'none'}")

    def on_tech_lead_review(self, item, rep):
        tid = item["ref"]
        t = self.s.task(tid)
        if not t or t["status"] in ("escalated", "cancelled"):
            return
        if verdict(rep) == "APPROVED":
            self.s.set_task(tid, status="qa")
            self.s.enqueue("qa-tester", "verify", tid, f"mode: verify {tid}.")
            return
        rounds = t["review_rounds"] + 1
        self.s.set_task(tid, review_rounds=rounds)
        resume = {"role": "developer", "mode": "implement", "ref": tid}
        if clean(rep.get("disputes_held")):
            self.escalate(tid, f"Developer và tech-lead bất đồng sau DISPUTE: {clean(rep.get('disputes_held'))}", resume)
        elif rounds >= self.cfg.max_review_rounds:
            self.escalate(tid, f"{rounds} vòng review vẫn CHANGES_REQUESTED: {rep['summary']}", resume)
        elif clean(rep.get("repeated_issues")) and t["repeated_flags"] >= 1:
            self.s.set_task(tid, repeated_flags=t["repeated_flags"] + 1)
            self.escalate(tid, f"Không tiến triển — lỗi lặp lại 2 vòng liên tiếp: {clean(rep.get('repeated_issues'))}",
                          resume)
        else:
            if clean(rep.get("repeated_issues")):
                self.s.set_task(tid, repeated_flags=t["repeated_flags"] + 1)
            self._dev_again(tid, f"Tech lead yêu cầu sửa (vòng review {rounds}). Xử lý Review notes Round {rounds} "
                                 f"trong file task. Tóm tắt: {rep['summary']}")

    def on_qa_tester_verify(self, item, rep):
        tid = item["ref"]
        t = self.s.task(tid)
        if not t or t["status"] in ("escalated", "cancelled"):
            return
        reopened = self.s.q("SELECT id, reopened FROM bugs WHERE task_id=? AND reopened>?", (tid, self.cfg.max_bug_reopen))
        if reopened:
            ids = ", ".join(b["id"] for b in reopened)
            self.escalate(tid, f"Bug {ids} bị mở lại quá {self.cfg.max_bug_reopen} lần",
                          {"role": "developer", "mode": "implement", "ref": tid})
            return
        if verdict(rep) in ("PASS", "GO"):
            self.s.set_task(tid, status="done")
            self.note(f"✔ {tid} done")
            self._check_stories(tid)
            return
        fails = t["qa_fails"] + 1
        self.s.set_task(tid, qa_fails=fails)
        bugs = self.s.q("SELECT * FROM bugs WHERE task_id=? AND status='open' AND severity IN ('critical','major')", (tid,))
        bug_list = "\n".join(f"- {b['id']} ({b['severity']}): {b['title']}" for b in bugs) or rep["summary"]
        if fails > self.cfg.max_qa_fails:
            self.escalate(tid, f"QA FAIL lần {fails}:\n{bug_list}", {"role": "developer", "mode": "implement", "ref": tid})
        else:
            self._dev_again(tid, f"QA FAIL (lần {fails}). Sửa các bug (đọc docs/bugs/):\n{bug_list}")

    def _check_stories(self, tid: str) -> None:
        tasks = self.s.tasks()
        for story in jl(self.s.task(tid)["stories"]):
            story = story.upper()
            related = [t for t in tasks if story in [x.upper() for x in jl(t["stories"])]]
            if all(t["status"] in ("done", "cancelled") for t in related):
                st = self.s.one("SELECT status FROM stories WHERE id=?", (story,))
                if st and st["status"] != "accepted" and not self.s.active_items(mode="acceptance", ref=story):
                    self.s.enqueue("business-analyst", "acceptance", story,
                                   f"mode: acceptance {story}. Các task: {', '.join(t['id'] for t in related)}.")

    def on_business_analyst_acceptance(self, item, rep):
        story = item["ref"]
        if verdict(rep) == "ACCEPTED":
            self.s.x("UPDATE stories SET status='accepted' WHERE id=?", (story,))
            self.note(f"✔ {story} nghiệm thu")
            return
        row = self.s.one("SELECT rejects FROM stories WHERE id=?", (story,))
        rejects = (row["rejects"] if row else 0) + 1
        self.s.x("UPDATE stories SET status='rejected', rejects=? WHERE id=?", (rejects, story))
        bugs = self.s.q("SELECT * FROM bugs WHERE story=? AND status='open'", (story,))
        if rejects > self.cfg.max_acceptance_rejects or not bugs:
            why = "BA từ chối nghiệm thu nhưng không tạo bug nào để sửa" if not bugs else \
                f"BA từ chối nghiệm thu {story} lần {rejects}"
            self.escalate(story, f"{why}: {rep['summary']}",
                          {"role": "business-analyst", "mode": "acceptance", "ref": story})
            return
        for tid in sorted({b["task_id"] for b in bugs}):
            ids = ", ".join(b["id"] for b in bugs if b["task_id"] == tid)
            self._dev_again(tid, f"BA không nghiệm thu {story}. Sửa bug {ids} (đọc docs/bugs/ và mục Acceptance "
                                 f"trong 02-requirements.md).")

    def on_devops_engineer_setup(self, item, rep):
        self.note("CI/infra đã setup")

    # ================================================================== phase 6-7
    def _gate_c(self, data: dict) -> None:
        self.set_phase("gate_c")
        open_bugs = self.s.q("SELECT * FROM bugs WHERE status='open'")
        accepted = [r["id"] for r in self.s.q("SELECT id FROM stories WHERE status='accepted'")]
        body = "\n".join(f"- {k.upper()} [{d['verdict']}]: {d['summary']}" for k, d in data.items())
        body += f"\n\nStory đã nghiệm thu: {', '.join(accepted) or '(chưa có)'}"
        body += f"\nBug còn mở: {len(open_bugs)} " + ", ".join(f"{b['id']}({b['severity']})" for b in open_bugs)
        body += f"\nChi phí đến giờ: ${self.s.total_cost():.2f}\n\nĐọc docs/06-test-report.md. " \
                "Trả lời `approve` để release, hoặc ghi những gì cần sửa tiếp."
        self.s.ask_human("gate", "GATE_C", "GATE C — release?", body)

    def on_devops_engineer_release(self, item, rep):
        self.set_phase("done")
        self.note(f"🎉 Release xong. Tổng chi phí ${self.s.total_cost():.2f}. Xem docs/07-release.md")

    # ================================================================== change requests
    def new_cr(self, raised_by: str, ref: str | None, desc: str) -> None:
        cid = self.s.next_id("change_requests", "CR")
        self.s.x("INSERT INTO change_requests(id,raised_by,ref,description) VALUES(?,?,?,?)", (cid, raised_by, ref, desc))
        path = self.docs / "changes" / f"{cid}-{slug(desc)}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {cid}: {desc.splitlines()[0][:80]}\n- Raised by: {raised_by} ({ref or '-'})\n"
                        f"- Status: open\n- Created: {now()}\n\n## Mô tả & lý do\n{desc}\n\n"
                        "## Phân tích tác động (BA)\n\n## Quyết định PM\n\n## Quyết định user\n", encoding="utf-8")
        self.note(f"CR mới {cid} từ {raised_by}")
        self.s.enqueue("business-analyst", "impact", cid, f"mode: impact {cid}. File: {path.relative_to(self.ws)}",
                       priority=3)

    def on_business_analyst_impact(self, item, rep):
        self.s.enqueue("product-manager", "change-request", item["ref"],
                       f"mode: change-request {item['ref']}. BA đánh giá: {rep['summary']}", priority=3)

    def on_product_manager_change_request(self, item, rep):
        cid = item["ref"]
        cr = self.s.one("SELECT * FROM change_requests WHERE id=?", (cid,))
        v = verdict(rep)
        if v == "APPROVED":
            self.s.x("UPDATE change_requests SET status='approved', decision=? WHERE id=?", (rep["summary"], cid))
            self.s.enqueue("tech-lead", "plan-update", cid,
                           f"CR {cid} đã được PM duyệt. Cập nhật kiến trúc/task tương ứng (create_task). {rep['summary']}",
                           priority=3)
        elif v == "REJECTED":
            self.s.x("UPDATE change_requests SET status='rejected', decision=? WHERE id=?", (rep["summary"], cid))
            self.s.send("product-manager", cr["raised_by"], f"{cid} bị từ chối: {rep['summary']}. Nếu đã lỡ làm phần "
                        "này thì gỡ ra.", cr["ref"], False)
        else:
            self.s.x("UPDATE change_requests SET status='escalated', decision=? WHERE id=?", (rep["summary"], cid))
            self.s.ask_human("cr", cid, f"{cid} cần bạn quyết",
                             f"Đề xuất ({cr['raised_by']}): {cr['description']}\n\nPM: {rep['summary']}\n"
                             f"Lý do cần bạn: {clean(rep.get('escalate_reason'))}\n\nTrả lời `approve` hoặc `reject` (+ ghi chú).")

    def on_tech_lead_plan_update(self, item, rep):
        approved = self.s.get("approved_task_count")
        current = len([t for t in self.s.tasks() if t["status"] != "cancelled"])
        if approved and current > approved * (1 + self.cfg.scope_growth_limit):
            self.s.set("scope_hold", True)
            self.s.ask_human("scope", "SCOPE", "Phạm vi phình to",
                             f"Số task tăng từ {approved} (lúc duyệt GATE B) lên {current} "
                             f"(> {int(self.cfg.scope_growth_limit * 100)}%).\nTrả lời `approve` để chấp nhận, hoặc ghi "
                             "hướng cắt giảm.")
        if self.phase() in ("qa", "gate_c"):
            self.set_phase("build")

    # ================================================================== escalation
    def escalate(self, ref: str, reason: str, resume: dict | None = None) -> None:
        n = self.s.get("esc_n", 0) + 1
        self.s.set("esc_n", n)
        eid = f"E-{n:03d}"
        task = self.s.task(ref) if ref else None
        if task:
            self.s.set_task(ref, status="escalated")
        history = self.s.q("SELECT * FROM events WHERE ref=? ORDER BY id DESC LIMIT 25", (ref,))
        lines = [f"# {eid}: {reason.splitlines()[0][:100]}", f"- Đối tượng: {ref}", f"- Thời điểm: {now()}", "",
                 "## Ngưỡng bị chạm / lý do", reason, ""]
        if task:
            lines += ["## Bộ đếm", f"- Lần gọi agent: {task['calls']}, vòng review: {task['review_rounds']}, "
                                 f"QA fail: {task['qa_fails']}", ""]
        lines += ["## Diễn biến gần nhất (mới nhất trước)"] + \
                 [f"- {h['ts']} {h['actor']} {h['kind']}: {h['detail']}" for h in history]
        lines += ["", "## Phương án", "- Ghi hướng dẫn/quyết định → team làm tiếp theo đó, bộ đếm reset.",
                  "- `skip` → bỏ việc này (task bị hủy).", "", "## Quyết định của user", ""]
        path = self.docs / "escalations" / f"{eid}-{slug(reason)}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
        hid = self.s.ask_human("escalation", ref, f"{eid}: {reason.splitlines()[0][:120]}",
                               f"{reason}\n\nChi tiết: {path.relative_to(self.ws)}\n"
                               "Trả lời: hướng dẫn/quyết định để team làm tiếp, hoặc `skip` để bỏ.")
        self.s.set(f"esc:{hid}", {"resume": resume or {}, "file": str(path)})
        self.note(f"⚠ ESCALATE {eid} ({ref}): {reason.splitlines()[0][:100]}")

    # ================================================================== human answers
    def apply_answers(self) -> None:
        for h in self.s.q("SELECT * FROM human_requests WHERE status='answered' ORDER BY id"):
            self.s.x("UPDATE human_requests SET status='applied' WHERE id=?", (h["id"],))
            self.s.log("user", "answer", h["ref"], f"H{h['id']}: {h['answer'][:200]}")
            getattr(self, f"_answer_{h['kind']}")(h, h["answer"])
            self.write_board()

    def _answer_question(self, h, ans: str) -> None:
        wid = int(h["ref"].lstrip("W"))
        item = self.s.item(wid)
        self.s.set_item(wid, status="queued", waiting_on=None,
                        instructions=item["instructions"] + f"\n\nUSER TRẢ LỜI câu hỏi của bạn:\n{ans}")

    def _answer_gate(self, h, ans: str) -> None:
        gate, ok = h["ref"], is_approve(ans)
        if gate == "GATE_A":
            if ok:
                if self.s.get("has_ui", True):
                    self.set_phase("design")
                    self.s.enqueue("ux-designer", "design", None, "Thiết kế docs/03-ux-design.md.")
                else:
                    self.start_plan()
            else:
                self.set_phase("requirements")
                self.s.enqueue("business-analyst", "requirements", None,
                               f"User phản hồi ở GATE A:\n{ans}\n\nSửa requirements (nhắn product-manager nếu cần sửa brief).")
        elif gate == "GATE_B":
            if ok:
                self.s.set("approved_task_count", len([t for t in self.s.tasks() if t["status"] != "cancelled"]))
                self.s.set("calls_at_build", self.s.total_calls())
                self.set_phase("build")
            else:
                self.s.set("alignment_rounds", 0)
                self.start_plan(fix=f"User phản hồi ở GATE B:\n{ans}")
        elif gate == "GATE_C":
            if ok:
                self.set_phase("release")
                self.s.enqueue("devops-engineer", "release", None,
                               "Release: docs/07-release.md + README. KHÔNG deploy/push thật.")
            else:
                self.set_phase("build")
                self.s.enqueue("tech-lead", "plan-update", "GATE_C",
                               f"User chưa duyệt release:\n{ans}\n\nTạo task sửa tương ứng bằng create_task.")

    def _answer_escalation(self, h, ans: str) -> None:
        info = self.s.get(f"esc:{h['id']}", {})
        resume, ref = info.get("resume", {}), h["ref"]
        f = info.get("file")
        if f and Path(f).exists():
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(f"{now()}: {ans}\n")
        if resume.get("special") == "alignment":
            self.s.set("alignment_rounds", 0)
            if is_approve(ans):
                self._gate_b("User cho qua dù PM/BA chưa ALIGNED.")
            else:
                self.start_plan(fix=f"Quyết định của user:\n{ans}")
            return
        task = self.s.task(ref) if ref else None
        if is_skip(ans):
            if task:
                self.s.set_task(ref, status="cancelled")
            self.note(f"User bỏ {ref}")
            return
        if task:
            self.s.set_task(ref, calls=0, review_rounds=0, qa_fails=0, repeated_flags=0, status="in-progress")
            self.s.x("UPDATE bugs SET reopened=0 WHERE task_id=?", (ref,))
            self.s.send("user", "tech-lead", f"Quyết định của user về {ref}: {ans}", ref, False)
        if ref and ref.startswith("US-"):
            self.s.x("UPDATE stories SET rejects=0 WHERE id=?", (ref,))
        self.s.set(f"blocked:{resume.get('role')}:{resume.get('mode')}:{resume.get('ref')}", 0)
        if resume.get("role"):
            self.s.enqueue(resume["role"], resume["mode"], resume.get("ref"),
                           (resume.get("instructions") or "") + f"\n\nQUYẾT ĐỊNH CỦA USER (sau escalation):\n{ans}")

    def _answer_cr(self, h, ans: str) -> None:
        cid = h["ref"]
        if is_approve(ans):
            self.s.x("UPDATE change_requests SET status='user-approved' WHERE id=?", (cid,))
            self.s.enqueue("tech-lead", "plan-update", cid, f"User duyệt {cid}: {ans}\nCập nhật task bằng create_task.",
                           priority=3)
        else:
            self.s.x("UPDATE change_requests SET status='user-rejected' WHERE id=?", (cid,))
            cr = self.s.one("SELECT * FROM change_requests WHERE id=?", (cid,))
            self.s.send("user", cr["raised_by"], f"User không duyệt {cid}: {ans}", cr["ref"], False)

    def _answer_scope(self, h, ans: str) -> None:
        self.s.set("scope_hold", False)
        if is_approve(ans):
            self.s.set("approved_task_count", len([t for t in self.s.tasks() if t["status"] != "cancelled"]))
        else:
            self.s.enqueue("tech-lead", "plan-update", "SCOPE",
                           f"User không chấp nhận phình phạm vi:\n{ans}\nHủy/gộp task (create_task với cancelled=true).")

    def _answer_budget(self, h, ans: str) -> None:
        if is_approve(ans):
            self.s.set("budget_cap", self.s.get("budget_cap", self.cfg.max_total_usd) + self.cfg.max_total_usd)
            self.s.set("paused", False)

    def _answer_account(self, h, ans: str) -> None:
        self.s.set("paused", False)  # nếu key vẫn sai, lần gọi tiếp theo sẽ dừng lại và hỏi lần nữa

    def _answer_checkpoint(self, h, ans: str) -> None:
        if is_approve(ans):
            self.s.set("calls_ckpt", self.s.get("calls_ckpt", 1) + 1)
            self.s.set("paused", False)

    # ================================================================== tick
    def tick(self) -> None:
        self.apply_answers()
        self._wake_waiting()
        self._check_budget()
        self.schedule_build()

    def _wake_waiting(self) -> None:
        for it in self.s.q("SELECT * FROM work_items WHERE status='waiting'"):
            w = json.loads(it["waiting_on"] or "{}")
            ids = w.get("messages")
            if ids:
                pending = self.s.one(f"SELECT COUNT(*) AS c FROM messages WHERE id IN ({','.join('?' * len(ids))}) "
                                     "AND replied=0", tuple(ids))["c"]
                if pending == 0:
                    self.s.set_item(it["id"], status="queued", waiting_on=None)

    def _check_budget(self) -> None:
        if self.paused():
            return
        cap = self.s.get("budget_cap", self.cfg.max_total_usd)
        spent = self.s.total_cost()
        if spent >= cap:
            self.s.set("paused", True)
            self.s.ask_human("budget", "BUDGET", f"Đã tiêu ${spent:.2f} / trần ${cap:.2f}",
                             f"Team tạm dừng nhận việc mới. Trả lời `continue` để nâng trần thêm "
                             f"${self.cfg.max_total_usd:.0f}, hoặc để nguyên để dừng.")
            return
        if self.phase() == "build":
            n_tasks = max(1, len(self.s.tasks()))
            k = self.s.get("calls_ckpt", 1)
            calls = self.s.total_calls() - self.s.get("calls_at_build", 0)
            if calls > self.cfg.calls_checkpoint_factor * n_tasks * k:
                self.s.set("paused", True)
                done = len([t for t in self.s.tasks() if t["status"] == "done"])
                self.s.ask_human("checkpoint", f"CKPT{k}", "Checkpoint chi phí",
                                 f"Build đã gọi agent {calls} lần cho {n_tasks} task ({done} xong), chi phí ${spent:.2f}.\n"
                                 "Trả lời `continue` để làm tiếp.")

    # ================================================================== board
    def write_board(self) -> None:
        from .board import board_text
        self.docs.mkdir(parents=True, exist_ok=True)
        human = self.s.open_human()
        txt = [f"# Board (tự sinh — {now()})", "", "```", board_text(self.s), "```"]
        if human:
            txt += ["", "## ⏳ Đang chờ USER quyết định"]
            txt += [f"- H{h['id']} [{h['kind']}] {h['title']}" for h in human]
        stories = self.s.q("SELECT * FROM stories ORDER BY id")
        if stories:
            txt += ["", "## Stories", "| US | Status | Rejects |", "|---|---|---|"]
            txt += [f"| {s['id']} | {s['status']} | {s['rejects']} |" for s in stories]
        (self.docs / "BOARD.md").write_text("\n".join(txt) + "\n", encoding="utf-8")
