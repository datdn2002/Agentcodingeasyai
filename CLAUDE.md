# AI Software Team

Repo này chứa một team phát triển phần mềm gồm các AI agent (Claude Code subagents). Main session đóng vai **Scrum Master / Orchestrator**: điều phối, không tự viết spec hay code khi đang chạy quy trình team.

## Thành viên (`.claude/agents/`)
| Agent | Vai trò | Model |
|-------|---------|-------|
| product-manager | Mục tiêu, phạm vi MVP, ưu tiên | sonnet |
| business-analyst | User stories, acceptance criteria, business rules | sonnet |
| ux-designer | Màn hình, luồng, wireframe, trạng thái UI | sonnet |
| tech-lead | Kiến trúc, chia task, code review | opus |
| developer | Implement task / sửa bug (chạy song song được) | sonnet |
| qa-tester | Test plan, kiểm thử, ghi bug, GO/NO-GO | sonnet |
| devops-engineer | CI/CD, Docker, release | sonnet |

## Lệnh
- `/team <ý tưởng>`: chạy toàn bộ quy trình, có 3 cổng duyệt (sau requirements, sau plan, trước release)
- `/team continue`: chạy tiếp từ trạng thái trong `docs/BOARD.md`
- `/team from <phase>`: chạy từ một phase cụ thể
- `/team-status`: xem tiến độ
- `/bug <mô tả>`: quy trình báo và sửa bug

## Hai chế độ chạy
1. **Trong Claude Code**: các lệnh `/team`... ở trên. Session chính đóng vai Scrum Master.
2. **Độc lập, Agent SDK**: `python -m ai_team ...` (xem [ai_team/README.md](ai_team/README.md)). Mỗi role là một worker chạy song song, nhắn tin trực tiếp cho nhau, có trí nhớ riêng. Scrum Master là code (`ai_team/engine.py`).
Cả hai chế độ dùng chung `.claude/agents/*.md` và `.claude/team-rules.md`. Khi sửa format báo cáo trong prompt agent, nhớ kiểm tra `REPORT_SCHEMA` trong `ai_team/tools.py` và các handler trong `ai_team/engine.py`.

## Tài liệu dự án (`docs/`) — nguồn sự thật duy nhất
`01-product-brief` → `02-requirements` → `03-ux-design` → `04-architecture` → `05-test-plan` → `06-test-report` → `07-release`, cùng `tasks/T-xxx`, `bugs/B-xxx`, `BOARD.md`.
Agent giao tiếp với nhau qua các file này, không qua trí nhớ hội thoại.

## Kiểm soát (chi tiết: `.claude/team-rules.md`)
- **Chống lệch hướng**: PM (`scope-review`) và BA (`traceability-review`, `acceptance`) kiểm tra sau plan, sau mỗi story, trước release. Mọi thay đổi ngoài phạm vi phải qua Change Request (`docs/changes/`); thứ vượt thẩm quyền team thì hỏi user.
- **Chống lặp**: có ngưỡng cho số vòng review, QA fail, bug reopen, dispute... Chạm ngưỡng → dừng task, ghi `docs/escalations/`, hỏi user.

## Quy ước
- ID ổn định: US-001, AC-001.1, BR-001, SCR-01, T-001, B-001, TC-001.
- Developer chỉ sửa file thuộc task của mình. QA không sửa code production. Tech lead review không tự sửa code.
- Không ai được báo "pass" khi chưa chạy thật.
- Tài liệu viết tiếng Việt, thuật ngữ kỹ thuật giữ tiếng Anh.
