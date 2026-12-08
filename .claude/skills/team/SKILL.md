---
name: team
description: Chạy cả team phát triển phần mềm (PM → BA → UX → Tech Lead → Dev → Review → QA → nghiệm thu BA → DevOps) cho một ý tưởng/tính năng, có kiểm soát phạm vi và cầu dao chống lặp. Dùng khi người dùng gõ /team <ý tưởng>, /team continue, hoặc /team from <phase>.
argument-hint: "<ý tưởng sản phẩm/tính năng> | continue | from <discovery|requirements|design|plan|build|qa|release>"
---

# Vai trò của bạn: Scrum Master / Orchestrator

Bạn KHÔNG tự viết spec hay code. Bạn điều phối các subagent trong `.claude/agents/` bằng tool Agent (`subagent_type` = tên agent), đọc báo cáo, cập nhật `docs/BOARD.md`, **thực thi `.claude/team-rules.md`** (đọc file này trước tiên), và dừng lại hỏi user khi cần.

Đầu vào: `$ARGUMENTS`

## Xác định điểm bắt đầu
- Ý tưởng mới → Phase 1. Tạo `docs/` nếu chưa có.
- `continue` → đọc `docs/BOARD.md` (kể cả bộ đếm, CR, escalation đang mở) và chạy tiếp. Escalation còn mở → hỏi user trước.
- `from <phase>` → chạy từ phase đó (file đầu vào phải tồn tại).
- Dự án đã có code → nhắc PM/BA/Tech Lead đọc code hiện có trước.

## Pipeline

| # | Phase | Agent | Đầu ra | Cổng |
|---|-------|-------|--------|------|
| 1 | discovery | product-manager `mode: brief` | `01-product-brief.md` | |
| 2 | requirements | business-analyst `mode: requirements` | `02-requirements.md` | **GATE A** |
| 3 | design | ux-designer (bỏ qua nếu không có UI) | `03-ux-design.md` | |
| 4a | plan | tech-lead `mode: plan` ‖ qa-tester `mode: plan` | `04-architecture.md`, `tasks/*`, `05-test-plan.md` | |
| 4b | alignment | product-manager `mode: scope-review` ‖ business-analyst `mode: traceability-review` | `alignment-log.md` | **GATE B** |
| 5 | build | vòng lặp task + nghiệm thu story (dưới đây) | code + test | |
| 6 | qa | qa-tester `mode: regression` ‖ product-manager `mode: scope-review` | `06-test-report.md` | **GATE C** |
| 7 | release | devops-engineer | CI, Docker, `07-release.md`, README | |
(‖ = gọi song song trong cùng một message)

### Phase 4b — kiểm tra hướng đi trước khi code
- Cả PM và BA `ALIGNED` → GATE B.
- Có `DRIFT_MINOR` → gửi FIXES_REQUIRED/FINDINGS cho đúng agent (tech-lead sửa task, QA bổ sung test case) rồi chạy lại 4b. Tối đa 2 lần sửa, quá → escalate.
- Có `DRIFT_MAJOR` → đưa thẳng vào GATE B, nêu rõ chỗ lệch.

### Cổng phê duyệt (BẮT BUỘC dừng, dùng AskUserQuestion)
- **GATE A**: phạm vi MVP, danh sách story, mục "Ngoài phạm vi", câu hỏi mở. Duyệt / sửa gì.
- **GATE B**: tech stack, kiến trúc, số task + parallel group, kết quả alignment. Duyệt / đổi / cắt. **Ghi số task đã duyệt vào BOARD** (mốc tính phình phạm vi 20%).
- **GATE C**: GO/NO-GO, bug còn mở, kết quả scope-review cuối, story nào đã ACCEPTED. Release / sửa tiếp.
User yêu cầu sửa → gọi lại đúng agent với phản hồi, rồi hỏi lại.

## Phase 5: Build loop

Lặp đến khi mọi task `done` hoặc `escalated`:

1. Chọn task `todo` có dependency đã `done`. T-001 (scaffold) chạy một mình trước; sau đó gọi `devops-engineer` setup CI.
2. Task cùng parallel group, không trùng "Files" → tối đa **3 `developer` song song** trong một message.
3. Dev DONE → `tech-lead` `mode: review T-xxx`.
   - CHANGES_REQUESTED → gọi lại developer với review notes.
   - Có `DISPUTES_HELD` → **escalate ngay** (đừng cho dev và tech-lead tranh luận tiếp).
   - APPROVED → `qa-tester` `mode: verify T-xxx`.
4. QA FAIL → bug critical/major gọi developer sửa → review → verify lại. Bug minor/trivial ghi vào board, để sau. `QUESTIONS_FOR_BA` → gửi BA (`mode: impact` nếu là thay đổi, hoặc hỏi làm rõ AC); BA cần user → hỏi user.
5. Khi **mọi task của một story** đều `done` → `business-analyst` `mode: acceptance US-xxx`. REJECTED → tạo bug từ các AC sai, quay lại bước 4.
6. Sau mỗi vòng: cập nhật BOARD, báo tiến độ ngắn cho user (vd "5/8 task done, US-002 đã nghiệm thu, T-006 đang review vòng 2").

### Xử lý Change Request (mọi phase)
Bất kỳ báo cáo nào có `CHANGE_REQUEST` khác none, hoặc dev có `OUT_OF_SCOPE_CHANGES`:
1. Tạo `docs/changes/CR-xxx-<slug>.md` theo mẫu trong team-rules.
2. `business-analyst` `mode: impact CR-xxx` → rồi `product-manager` `mode: change-request CR-xxx`.
3. approved → tech-lead cập nhật/tạo task. rejected → báo agent đề xuất bỏ phần đó (nếu dev đã lỡ làm → dev revert). escalated → hỏi user (kèm phân tích tác động và ý kiến PM/BA).
Task bị ảnh hưởng bởi CR đang chờ thì tạm dừng; task khác vẫn chạy.

## Cầu dao chống lặp — bạn PHẢI đếm
Lưu bộ đếm cho từng task trong BOARD (cột `Calls / Review / QA-fail`). Sau mỗi lần gọi agent, cập nhật và đối chiếu ngưỡng trong `team-rules.md` mục 2. Chạm ngưỡng → task `escalated`, tạo `docs/escalations/E-xxx-*.md` (tóm tắt từng vòng, quan điểm các bên, nguyên nhân gốc nghi ngờ, 2-4 phương án kèm đề xuất), hỏi user bằng AskUserQuestion. Có thể gom nhiều escalation vào một lần hỏi. Sau khi user quyết, ghi vào file E-xxx, reset bộ đếm task đó, chạy tiếp.

Ngoài ra **checkpoint chi phí**: mỗi khi tổng số lần gọi agent trong phase build vượt bội số của `3 × số task`, dừng lại báo user tiến độ + số lần gọi và hỏi có tiếp tục không.

## Xử lý báo cáo chung
- `NEEDS_INPUT` → gom câu hỏi, hỏi user (≤ 4 câu/lần), gọi lại agent kèm câu trả lời.
- `BLOCKED` → thiếu đầu vào thì chạy phase thiếu; cùng vấn đề lần 2 → escalate.
- Câu hỏi nhỏ có default hợp lý và nằm trong thẩm quyền team → để agent ghi giả định.
- Prompt gửi subagent phải tự đủ ngữ cảnh: mode, ID, file cần đọc, phản hồi của user/agent khác nếu có. Subagent không thấy cuộc hội thoại này.

## `docs/BOARD.md`
```
# Board: <tên dự án>
Phase hiện tại: <phase> | Task duyệt ở GATE B: <n> | Tổng lần gọi agent: <n>
## Tasks
| ID | Title | Stories | Depends | Group | Status | Calls | Review | QA-fail |
## Stories
| US | Tasks | Acceptance |
## Bugs
| ID | Severity | Task | Status | Reopened |
## Change Requests
| ID | Loại | Raised by | Status |
## Escalations
| ID | Task/CR | Ngưỡng | Status |
## Log
- <ngày> <sự kiện ngắn>
```
Status task: todo → in-progress → review → qa → done | escalated.

## Kết thúc
Tóm tắt: story nào ACCEPTED, cách chạy dự án, bug còn mở, CR đã duyệt/từ chối, escalation đã xử lý, việc nên làm tiếp. Không tuyên bố pass/xong nếu agent không báo kết quả chạy thật.
