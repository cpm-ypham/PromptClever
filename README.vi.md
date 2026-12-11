# PromptClever (Tiếng Việt)

**Giám sát từng bước của vòng lặp agent Claude Code, và biến mỗi lần sửa sai thành một rule được giữ lại.**

English: [README.md](README.md) · Số liệu: [MEASUREMENTS.md](MEASUREMENTS.md)

Phần lớn thiết lập Claude Code là prompt: rule mà model có thể nhớ hoặc quên. PromptClever chuyển những gì bắt buộc
phải xảy ra thành hook do harness chạy, và đo xem chúng có giúp ích không.

## Làm gì

| Khi nào | Việc gì |
|---|---|
| Trước một lần gọi | chặn lệnh shell gây treo (heredoc hỏng) và lệnh tìm kiếm mà index trả lời tốt hơn |
| Sau một lần gọi | chỉ ra lượt gọi thừa (đọc lại, sửa tách lẻ) kèm chi phí $; gợi ý đúng skill |
| Khi Stop | chạy bước kiểm tra của dự án; hiện token và $ của lượt, của hạn mức 5 h / tuần |
| Giữa các phiên | bàn giao chỉ thị của phiên sau `/clear` hoặc compaction |
| Ngoài phiên | tự đo trên transcript cũ: chi phí, lãng phí, thời gian hook trước / sau khi đổi |

## Triết lý: vòng lặp tự cải thiện

Quy trình `/learn` chuyển những lần người dùng sửa sai thành các quy tắc có thể kiểm tra lại. Kết hợp với phân tích
transcript, mỗi phiên bắt đầu từ bài học của các phiên trước:

```
AI thực hiện công việc
  → Hooks giám sát và ghi nhận (audit log, token, lượt gọi thừa)
  → Phân tích lỗi và lãng phí (pc_waste, pc_costbench, pc_audit, /skill-report)
  → Tạo hoặc điều chỉnh rules (/learn → rules.json, rules, hook, trigger của skill)
  → Phiên làm việc tiếp theo hiệu quả hơn
  ↺ Vòng lặp cải tiến liên tục
```

Một thay đổi chỉ được giữ khi lần đo sau cho thấy nó có lợi ([MEASUREMENTS.md](MEASUREMENTS.md) liệt kê các tính năng
đã gỡ vì không có lợi).

## Bắt đầu nhanh

Dạng plugin Claude Code, trong dự án:

```
/plugin marketplace add cpm-ypham/promptclever
/plugin install promptclever@promptclever
/promptclever:setup          # gắn hook (sao lưu trước; `rollback` để hoàn tác)
```

Không dùng plugin, tại thư mục gốc dự án:

```
git clone https://github.com/cpm-ypham/promptclever.git .claude/promptclever
python .claude/promptclever/tools/pc_setup.py              # chạy thử: liệt kê những gì sẽ thêm
python .claude/promptclever/tools/pc_setup.py --install    # cài thật (sao lưu trước; --rollback để hoàn tác)
```

Rồi mở phiên Claude Code mới (hook chỉ nạp khi bắt đầu phiên). Guard khởi đầu ở chế độ an toàn (ghi chú, log): chỉ
chuyển sang `deny` trong `.claude/promptclever.json` khi log cho thấy nó có ích.

Cần: Python 3 gọi bằng `python` (chỉ thư viện chuẩn), git. Không bắt buộc: `rg` để `/where` nhanh hơn, Node.js cho
các extension VS Code.

## Chi phí và kết quả đo

Trên một dự án tham chiếu ([MEASUREMENTS.md](MEASUREMENTS.md) có cách đo):

| Số liệu | Giá trị |
|---|---|
| Thời gian hook mỗi prompt | trung vị 0,65 s · P95 3,4 s |
| Thời gian hook mỗi lần gọi tool | trung vị 136 ms · P95 878 ms |
| Replay guard heredoc | 16 204 lệnh shell cũ: chặn 1 lần treo thật, 0 chặn nhầm |
| Guard grep tên thuần | chặn 48 lần, đối chiếu `grep -rnF` thật: không thiếu dòng nào |

## Có hợp với bạn?

**Có** nếu dùng Claude Code hằng ngày trên một dự án, trả tiền theo token hoặc chạm hạn mức, cùng một lời sửa cứ lặp
lại, và có bước kiểm tra (lint, test) cần chạy trước khi báo xong.

**Không** (hoặc chỉ dùng tool, không cài hook) nếu ít dùng Claude Code, độ trễ quan trọng hơn chi phí, chính sách cấm
đọc transcript trong `~/.claude`, hoặc cần sản phẩm có hỗ trợ: đây là phần tách từ một dự án.

## Quyền riêng tư và rủi ro

| Tính năng | Mặc định | Gửi ra khỏi máy |
|---|---|---|
| Hook và tool | bật | không gì: đọc file trên máy, chỉ ghi trong `.claude/` và `.tmp/` |
| Usage API (`tokens.usage_api`) | tắt | một lần gọi endpoint usage của Claude bằng token đăng nhập |
| Ô dịch `tools/pc_prompt/` | không cài | prompt của bạn, tới endpoint bạn nhập; vá file extension Claude Code |
| `"offline": true` | tắt | ép không gọi mạng, không đọc credentials |

Mọi lần chặn / cảnh báo / block được ghi kèm lý do trong `.tmp/promptclever-audit.jsonl` (`tools/pc_audit.py`).
Chi tiết đầy đủ (tiếng Anh), đọc trước khi cài: [PRIVACY.md](PRIVACY.md).

## Sử dụng hằng ngày

- **Hook** tự chạy; gợi ý của hook tự giải thích.
- **Skill**: `/verify` trước khi báo xong · `/where <từ>` tên / bảng / route được dùng ở đâu · `/learn` biến lời sửa
  thành rule được kiểm tra · `/token` báo cáo chi phí · `/tool` thống kê tool · `/rule-prune` A/B hàng tháng từng nhóm rule · `/skill-report` chất lượng skill router ·
  `/clean-tmp` dọn `.tmp/`.
- **Tool** (`tools/`, `--help` cho từng tool): `pc_waste.py`, `pc_costbench.py`, `pc_grepbench.py` tự đo ·
  `pc_report.py --html` dashboard trước / sau · `pc_blocks.py <file> [tên]` lấy đúng khối code.
- **Extension VS Code** (không bắt buộc): `node .claude/promptclever/tools/pc_prompt/install.js --accept-risks`
  (prompt tiếng Việt → tiếng Anh, xem rủi ro ở trên), rồi "Developer: Reload Window".

## Cấu hình, cập nhật, gỡ cài đặt

- **Cấu hình**: `.claude/promptclever.json`; khoá `_doc` giải thích từng mục. Khoá bỏ trống dùng mặc định.
- **Kiểm tra / cập nhật**: `pc_setup.py --check` (exit 1 khi lỗi thời) · `git -C .claude/promptclever pull` rồi
  `pc_setup.py --install` · ghim bản cố định bằng `git checkout v<version>`. Dạng plugin:
  `/plugin marketplace update promptclever`, rồi `/promptclever:setup`.
- **Gỡ**: xoá các hook chứa `promptclever` trong `.claude/settings.json`, rồi xoá `.claude/promptclever/`,
  `.claude/hooks/promptclever-*.py`, `.claude/promptclever.json`, `.claude/pc_prompt.json` và bản sao skill trong
  `.claude/skills/`.

## Xử lý sự cố

| Vấn đề | Làm gì |
|---|---|
| Chậm | `tools/pc_hooktime.py --days 7` theo từng hook; nguyên nhân thường gặp: bật `where.hint`, cây thư mục lớn (`shell.deny_name.max_files`), antivirus quét `python.exe` |
| Hook không chạy | mở phiên mới; `pc_setup.py --check`; `pc_hooktest.py`; `/hooks` liệt kê hook đã gắn; guard ở chế độ `log` chỉ ghi log |
| Bị chặn / Stop bị block không rõ lý do | `tools/pc_audit.py`; đổi guard sang `mode: "warn"` / `"log"`, hoặc thêm `pc:grep-ok` vào một lệnh; `/verify` chặn Stop tối đa 2 lần |
| Xung đột plugin khác | hook cùng sự kiện chạy song song, một `deny` là chặn: xem plugin kia bằng `/hooks`; `--install` không ghi đè khoá của công cụ khác, `--rollback` trả bản sao lưu |

## Tài liệu

Như bảng "Docs" của [README.md](README.md): `hooks/README.md`, `tools/README.md`, `MEASUREMENTS.md`, `PRIVACY.md`,
`CONTRIBUTING.md`, `tests/README.md`, `CHANGELOG.md`.
