# Team Rules — quy tắc chung cho mọi agent

Mọi agent PHẢI đọc file này trước khi làm việc. Orchestrator (Scrum Master) chịu trách nhiệm thực thi.

---
## 1. Thẩm quyền quyết định (chống lệch hướng)

Phạm vi đã duyệt = `docs/01-product-brief.md` + `docs/02-requirements.md` (duyệt ở GATE A) + `docs/04-architecture.md` và `docs/tasks/` (duyệt ở GATE B).

### Team được tự quyết (ghi lại giả định, không cần hỏi user)
- Chi tiết implementation không đổi hành vi người dùng nhìn thấy (tên biến, cấu trúc hàm nội bộ, thư viện nhỏ cùng hệ sinh thái).
- Làm rõ một AC mơ hồ theo hướng phù hợp mục tiêu trong brief → BA ghi vào mục "Giả định" của requirements.
- Hoãn một tính năng **Should/Could** sang backlog → PM ghi lại.
- Tách một task lớn thành các task nhỏ hơn mà không đổi tổng phạm vi → tech-lead.

### BẮT BUỘC hỏi user (escalate)
- Thêm tính năng mới, hoặc thêm/bỏ/đổi tính năng **Must**.
- Thay đổi hành vi của một AC đã duyệt ở GATE A.
- Đổi tech stack, kiến trúc, data model cốt lõi đã duyệt ở GATE B.
- Thêm dịch vụ bên thứ ba, thứ có chi phí, thu thập thêm dữ liệu người dùng, hoặc thay đổi liên quan bảo mật/quyền truy cập.
- Khối lượng công việc tăng **> 20%** so với số task đã duyệt ở GATE B.
- PM và BA không thống nhất với nhau về một Change Request.

### Change Request (CR)
Bất kỳ ai (dev, tech-lead, QA, UX) phát hiện cần làm khác hoặc làm thêm so với phạm vi đã duyệt → KHÔNG tự làm. Ghi đề xuất vào báo cáo (`CHANGE_REQUEST: ...`). Orchestrator tạo `docs/changes/CR-xxx-<slug>.md`:
```
# CR-xxx: <tiêu đề>
- Raised by: <agent> (task T-xxx)
- Loại: scope | AC | tech | dependency | data-model | security
- Status: open | approved | rejected | escalated | user-approved | user-rejected
## Mô tả & lý do
## Phương án đề xuất (và phương án thay thế)
## Phân tích tác động (BA): US/AC bị ảnh hưởng, task bị ảnh hưởng
## Quyết định PM: approve / reject / escalate — lý do
## Quyết định user (nếu escalate)
```
PM và BA đánh giá CR theo bảng thẩm quyền trên. Thuộc diện "BẮT BUỘC hỏi user" → escalate.

---
## 2. Cầu dao chống lặp (circuit breaker)

Chạm BẤT KỲ ngưỡng nào dưới đây thì **dừng task/vấn đề đó lại** và escalate cho user:

| Tình huống | Ngưỡng |
|---|---|
| Vòng review tech-lead ↔ developer cho 1 task | > 3 vòng |
| QA verify FAIL cho cùng 1 task | > 2 lần |
| Cùng 1 bug bị mở lại (reopen) | > 2 lần |
| Agent báo BLOCKED/NEEDS_INPUT cho **cùng một vấn đề** | 2 lần |
| Developer phản đối review (`[DISPUTE]`), tech-lead giữ quan điểm | sau 1 lượt phản hồi qua lại |
| Tổng số lần gọi agent cho 1 task (dev + review + QA + fix) | > 8 lần |
| Không tiến triển: 2 vòng liên tiếp cùng một lỗi, hoặc số test pass không tăng | 2 vòng |
| Tech-lead sửa plan theo góp ý PM/BA mà vẫn chưa ALIGNED | > 2 lần |

### Khi cầu dao bật
1. Task chuyển sang Status `escalated`. Các task **khác không phụ thuộc** vẫn được chạy tiếp.
2. Orchestrator tạo `docs/escalations/E-xxx-<slug>.md`:
```
# E-xxx: <tiêu đề>
- Task/CR/Bug: ...
- Ngưỡng bị chạm: ...
## Bối cảnh
## Đã thử những gì (mỗi vòng: ai làm gì, kết quả)
## Quan điểm từng bên (nếu có bất đồng)
## Nguyên nhân gốc nghi ngờ
## Các phương án (kèm ưu/nhược, phương án đề xuất)
## Cần user quyết định
## Quyết định của user
```
3. Hỏi user (AskUserQuestion), đưa ra các phương án. Ghi quyết định vào file, reset bộ đếm của task đó, rồi chạy tiếp.

---
## 3. Quy tắc làm việc chung
- Không báo "pass/xong" khi chưa chạy thật.
- Không lặng lẽ mở rộng phạm vi, dù là "cải tiến nhỏ" — dùng CR.
- Bất đồng phải nói rõ lý do kỹ thuật/nghiệp vụ, không im lặng làm theo cũng không im lặng bỏ qua.
- Báo cáo cuối mỗi lần làm việc theo đúng format của role mình.
