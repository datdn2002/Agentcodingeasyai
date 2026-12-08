# AI Team: chế độ độc lập (Claude Agent SDK)

Mỗi role là một **worker độc lập**:
- Chạy song song với các role khác, mỗi worker có phiên Claude riêng.
- Tự nhận việc của mình từ board chung (SQLite).
- Nhắn tin trực tiếp cho đồng nghiệp, ví dụ dev hỏi BA, BA hỏi PM.
- Có trí nhớ dài hạn riêng, lưu ở `.team/memory/<role>.md`.
- Nhớ ngữ cảnh khi quay lại cùng một việc: dev sửa task T-003 vòng 2 sẽ chạy tiếp đúng phiên đã dùng ở vòng 1.

**Scrum Master là code** ([engine.py](engine.py)), không phải AI. Vì vậy quy trình, cổng duyệt, cầu dao chống lặp, thẩm quyền và ngân sách được thực thi chắc chắn, không phụ thuộc việc model có "nhớ" luật hay không.

## Kiến trúc
```
 USER ──(cli: start / inbox / answer / say)──┐
                                             ▼
 ┌──────────── Board chung (SQLite: .team/team.db) ─────────────┐
 │ work items · tasks · bugs · stories · messages · CR · costs  │
 └──▲──────────▲──────────▲──────────▲──────────▲─────────▲─────┘
    │          │          │          │          │         │
   PM         BA      UX  Tech Lead   Dev#1..#3   QA     DevOps    ← worker độc lập, phiên Claude riêng
    │          └─ nhắn trực tiếp ─────┘ ...                         ← send_message / reply_message
    ▼
 report ──► Scrum Master (engine.py): chuyển phase, giao việc tiếp, đếm vòng, escalate, chặn ngân sách
```

Role được nạp từ `.claude/agents/*.md` và `.claude/team-rules.md`, tức là **cùng một nguồn** với chế độ `/team` trong Claude Code. Sửa prompt một chỗ thì cả hai chế độ đều nhận.

## Cài đặt (Windows)
1. Cài Python 3.10 trở lên từ https://www.python.org/downloads/ (nhớ tick "Add python.exe to PATH").
2. Trong thư mục `Agents`:
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. Đặt API key, lấy tại https://platform.claude.com:
   ```powershell
   $env:ANTHROPIC_API_KEY = "sk-ant-..."
   ```

## Cài đặt (macOS)
1. Cài Python 3.10 trở lên. Cách nhanh nhất là dùng [Homebrew](https://brew.sh):
   ```bash
   brew install python
   python3 --version
   ```
2. Trong thư mục `Agents`:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
   Python cài từ Homebrew bắt buộc dùng venv. Nếu cài thẳng bằng `pip install` mà không kích hoạt venv sẽ bị lỗi `externally-managed-environment`.
3. Đặt API key:
   ```bash
   export ANTHROPIC_API_KEY="sk-ant-..."
   ```
   Hoặc dùng file `.env`, giống hệt Windows (xem mục dưới).

Mỗi lần mở terminal mới, chạy `source .venv/bin/activate` trước. Sau khi kích hoạt venv, `python` sẽ trỏ tới đúng Python 3 trong venv, nên mọi lệnh `python -m ai_team ...` ở phần Sử dụng bên dưới dùng được y nguyên.

> ⚠ Mặc định các dự án nằm ở `~/ai-projects/`, ngoài iCloud Drive và OneDrive. Đừng chuyển chúng vào thư mục đồng bộ, vì việc đồng bộ file SQLite đang ghi dễ gây lỗi.

### API key riêng cho từng role (tùy chọn)
Copy `.env.example` thành `.env` rồi điền key. Role nào để trống sẽ dùng `ANTHROPIC_API_KEY` chung. Kiểm tra bằng lệnh:
```powershell
python -m ai_team keys    # in ra role nào dùng key nào (đã che) và cảnh báo các role đang dùng chung key
```

## Sử dụng
Có hai cách dùng, **chung dữ liệu**. Dự án nằm trong `~/ai-projects/<tên>` (Windows: `C:\Users\<bạn>\ai-projects\<tên>`), ngoài OneDrive/iCloud. Bạn có thể tạo dự án bằng web rồi theo dõi bằng CLI, hoặc ngược lại.

### Bản web
```powershell
python -m ai_team web          # tự mở http://127.0.0.1:8765
```
- **+ Dự án**: nhập ý tưởng, số developer và trần chi phí.
- **▶ Chạy team** / **■ Dừng team**.
- Tab **Cần bạn quyết**: nút Duyệt, Yêu cầu sửa, Bỏ qua, Tiếp tục.
- Tab **Board**: task, story, bug, CR, chi phí theo role.
- Tab **Hoạt động**: log trực tiếp.
- Tab **Tài liệu**: đọc brief, requirements, architecture...
- Tab **Trao đổi**: xem các thành viên nhắn nhau, hoặc nhắn trực tiếp cho một người.

Web chỉ mở trên máy bạn (127.0.0.1), không cần internet ngoài việc gọi API Claude. Tắt server bằng Ctrl+C: team đang chạy sẽ dừng, trạng thái được lưu.

### Bản CLI
```powershell
python -m ai_team projects                                   # liệt kê dự án

python -m ai_team -p expense-app start "App quản lý chi tiêu cá nhân, web, có đăng nhập"
python -m ai_team -p expense-app run                         # terminal 1: team làm việc

python -m ai_team -p expense-app inbox                       # terminal 2: xem team chờ gì
python -m ai_team -p expense-app answer H1 approve
python -m ai_team -p expense-app answer H4 "Dùng SQLite thay vì Postgres, bỏ export PDF"
python -m ai_team -p expense-app answer H7 skip
python -m ai_team -p expense-app say tech-lead "Tại sao chọn Next.js?"
python -m ai_team -p expense-app status
python -m ai_team -p expense-app log -n 50
```
Nhấn Ctrl+C để dừng. Trạng thái được lưu lại, chạy `run` lần nữa là team làm tiếp. Muốn để dự án ở chỗ khác thì dùng `-w <đường dẫn>` thay cho `-p <tên>`, hoặc đổi thư mục gốc bằng `--root` / biến `AI_TEAM_ROOT`.

### Dùng kết hợp
- **Mỗi dự án chỉ chạy ở một nơi tại một thời điểm.** Nếu team đang chạy bằng CLI mà bạn bấm Chạy trên web (hoặc ngược lại), hệ thống sẽ từ chối để agent không làm trùng việc.
- Duyệt, trả lời, xem board và đọc tài liệu thì dùng được ở cả hai nơi, bất kể team đang chạy ở đâu.
- Tab **Hoạt động** trên web chỉ hiện log của team được chạy từ web. Team chạy bằng CLI thì xem log ở terminal đó, hoặc xem lệnh `log`.

## Những lúc team sẽ hỏi bạn (`inbox`)
| Loại | Khi nào |
|---|---|
| `gate` | GATE A (requirements), GATE B (kiến trúc + plan), GATE C (release) |
| `question` | Agent cần thông tin chỉ bạn mới biết |
| `escalation` | Chạm cầu dao: review > 3 vòng, QA fail > 2 lần, dispute, bug bị mở lại, BLOCKED 2 lần, task tốn > 8 lần gọi agent, chuỗi tin nhắn quá dài, PM/BA vẫn chưa ALIGNED sau 2 lần sửa plan. File chi tiết nằm trong `docs/escalations/` |
| `cr` | PM thấy một Change Request vượt thẩm quyền của team |
| `scope` | Số task tăng > 20% so với lúc bạn duyệt GATE B |
| `budget` / `checkpoint` | Chạm trần chi phí, hoặc số lần gọi agent vượt 3 × số task |

Bạn có thể trả lời bằng `approve`, `continue`, `skip`, hoặc viết hướng dẫn tự do.

## GPT dự phòng và lịch sử (quay lại được)
Thêm `OPENAI_API_KEY=...` vào `.env` (lấy tại https://platform.openai.com/api-keys, cần nạp credit riêng). Từ đó:
- **Chế độ `auto` (mặc định)**: role nào gặp lỗi Claude (key sai, hết credit, rate limit) sẽ tự chuyển sang GPT và làm lại đúng việc đó. Role đó **tự quay về Claude** khi bạn thay key Claude mới trong `.env`, hoặc sau 30 phút nếu lỗi là rate limit.
- **`claude`**: chỉ dùng Claude. Khi lỗi, team dừng và hỏi bạn. **`gpt`**: mọi role dùng GPT.
- Agent GPT có cùng vai, cùng prompt, cùng tool văn phòng và cùng rào chắn như agent Claude. Tool file: Read/Write/Edit/Glob/Grep/Bash. Không có WebSearch.
- Model: `OPENAI_MODEL` (mặc định `gpt-5`), `OPENAI_MODEL_STRONG` dùng cho tech-lead. Chi phí GPT là **ước tính** theo `OPENAI_PRICE_IN/OUT` và vẫn tính vào ngân sách.

**Lịch sử**: mỗi lượt làm việc là một run `R<số>`, ghi lại role, Claude hay GPT, model, file đã sửa, chi phí và kết quả. Trước khi agent ghi đè hoặc sửa file, bản cũ được chép vào `.team/history/R<số>/`.
```powershell
python -m ai_team -p todo-app provider            # mỗi role đang dùng gì + lịch sử chuyển
python -m ai_team -p todo-app provider claude     # ép về Claude   (auto | claude | gpt)
python -m ai_team -p todo-app history -n 50       # các lượt làm việc R1, R2, ...
python -m ai_team -p todo-app rollback R12        # đưa file về trạng thái TRƯỚC lượt R12 (hoàn tác R12 và mọi lượt sau)
```
Trên web, những việc này nằm ở tab **Model & lịch sử**: chọn chế độ, xem lịch sử chuyển, và nút **↶ Quay về trước** ở mỗi lượt.

Giới hạn của rollback:
- Chỉ khôi phục file. Board và trạng thái task không quay lại, nên hãy dùng `say` để báo team làm lại.
- File do lệnh Bash tạo ra (ví dụ `npm install`) không được chụp lại.
- Phải dừng team trước khi rollback.

## Rào chắn an toàn
- **Quyền theo role**: lấy từ `tools:` trong frontmatter. Ví dụ PM/BA/UX không có Bash. Riêng QA có cả Write/Edit/Bash vì phải tự viết và chạy test; việc QA "không sửa code production" chỉ là chỉ dẫn trong prompt.
- **Hook PreToolUse chạy trên mọi tool call**:
  - Chặn đọc hoặc ghi file nằm ngoài thư mục workspace.
  - Chặn các lệnh nguy hiểm hoặc tác động ra bên ngoài: `git push`, `npm publish`, `docker push`, `terraform apply`, `kubectl`, `sudo`, `rm -rf /`, `curl | sh`, ...
- **Cô lập cấu hình**: `setting_sources=[]` nên agent không nạp settings, plugin hay CLAUDE.md trên máy bạn.
- **Không tự sinh agent con**: Task/Agent bị tắt để chi phí dễ kiểm soát.
- **Ngân sách**: tối đa `$3` cho mỗi lượt làm việc, `$30` cho cả dự án (hết thì dừng lại hỏi bạn). Chỉnh trong `.team/config.json`.

⚠ Rào chắn với Bash chỉ ở mức hợp lý, không phải sandbox thật. Ví dụ một lệnh `cd ..` lồng trong script vẫn có thể thoát ra ngoài. Với dự án quan trọng, nên chạy trong máy ảo hoặc container.

## Cấu hình (`<workspace>/.team/config.json`)
```json
{ "n_devs": 2, "max_total_usd": 15, "max_review_rounds": 2, "max_usd_per_run": 2 }
```
Xem đầy đủ các trường trong [config.py](config.py). Model của từng role lấy từ `model:` trong `.claude/agents/*.md`: hiện tech-lead dùng `opus`, các role khác dùng `sonnet`.

## Chi phí
Mỗi lượt làm việc của một agent thường tốn từ vài cent đến khoảng $1, tùy độ lớn của việc và model. Một dự án nhỏ có thể cần vài chục lượt làm việc. Hãy thử với ý tưởng nhỏ trước, rồi dùng `status` để xem chi phí thật.

## Các file
| File | Vai trò |
|---|---|
| [cli.py](cli.py) | Lệnh cho user, chạy team, chặn chạy trùng (nhịp tim trong DB) |
| [web.py](web.py) + [web/index.html](web/index.html) | Giao diện web (thư viện chuẩn, không phụ thuộc CDN) |
| [logbus.py](logbus.py) | Log hoạt động, vừa in ra terminal vừa đẩy lên web |
| [engine.py](engine.py) | Scrum Master: quy trình, cổng duyệt, cầu dao, CR, escalation, ngân sách |
| [worker.py](worker.py) | Vòng lặp của từng thành viên, chọn Claude/GPT, hook bảo vệ |
| [gpt_agent.py](gpt_agent.py) | Chạy một lượt làm việc bằng GPT (dự phòng), dùng thư viện chuẩn |
| [checkpoint.py](checkpoint.py) | Chụp file trước khi agent sửa, rollback |
| [tools.py](tools.py) | Tool "văn phòng": report, send/reply message, remember, board, create_task, create_bug |
| [store.py](store.py) | Board chung (SQLite) |
| [roles.py](roles.py) | Nạp role từ `.claude/agents/` |
