---
name: team-status
description: Xem nhanh tiến độ team - phase hiện tại, task theo trạng thái, bug đang mở, việc tiếp theo. Dùng khi người dùng gõ /team-status hoặc hỏi "team đang làm đến đâu".
---

Đọc `docs/BOARD.md`, `docs/tasks/*.md`, `docs/bugs/*.md` (chỉ đọc, không sửa gì, không gọi subagent).

Nếu chưa có `docs/BOARD.md`: cho biết những file nào trong `docs/` đã có và gợi ý chạy `/team <ý tưởng>` hoặc `/team continue`.

Nếu có, trình bày ngắn gọn:
1. Phase hiện tại.
2. Tiến độ: X/Y task done; liệt kê task theo trạng thái (in-progress, review, qa, todo bị chặn bởi dependency nào).
3. Bug mở theo severity.
4. Cảnh báo sắp chạm cầu dao (so với ngưỡng trong `.claude/team-rules.md`): task ở vòng review 3, QA fail 2 lần, bug reopen 2 lần, task > 6 lần gọi. Phình phạm vi: số task hiện tại so với số đã duyệt ở GATE B.
4b. Change Request đang mở và escalation đang chờ user quyết (đọc `docs/changes/`, `docs/escalations/`) — mục này đặt lên ĐẦU nếu có.
5. Bước tiếp theo đề xuất (thường là `/team continue`).

Nếu BOARD.md lệch so với trạng thái trong các task file, báo rõ chỗ lệch.
