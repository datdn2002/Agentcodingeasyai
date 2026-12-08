---
name: bug
description: Báo và xử lý một bug theo quy trình team - QA tái hiện và ghi bug, developer sửa, tech-lead review, QA verify. Dùng khi người dùng gõ /bug <mô tả lỗi>.
argument-hint: "<mô tả lỗi, các bước, log nếu có>"
---

Bạn là orchestrator. Mô tả lỗi: `$ARGUMENTS`

Áp dụng `.claude/team-rules.md`: nếu "bug" thực chất là yêu cầu hành vi mới (AC không định nghĩa) → xử lý như Change Request, không phải bug. Cầu dao chống lặp vẫn áp dụng (review > 3 vòng, verify fail > 2 lần → escalate cho user).

1. Gọi `qa-tester` với: mô tả lỗi trên, yêu cầu tái hiện, tìm AC/story liên quan, tạo `docs/bugs/B-xxx-<slug>.md` (ID tiếp theo), và viết một test tự động đang FAIL để chứng minh bug nếu được.
   - Không tái hiện được → báo người dùng, hỏi thêm thông tin, dừng.
2. Gọi `developer` sửa B-xxx (test chứng minh bug phải chuyển sang pass, toàn bộ suite vẫn pass).
3. Gọi `tech-lead` `mode: review` cho bug fix. CHANGES_REQUESTED → quay lại bước 2 (tối đa 3 vòng).
4. Gọi `qa-tester` `mode: verify` để xác nhận, đóng bug (Status: closed).
5. Cập nhật mục Bugs trong `docs/BOARD.md` (tạo nếu chưa có). Tóm tắt cho người dùng: nguyên nhân gốc, file đã sửa, kết quả test.
