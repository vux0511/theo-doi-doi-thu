# Quét đối thủ TikTok mỗi sáng

Repo riêng tư của app "Theo dõi đối thủ TikTok". Máy chủ GitHub tự quét tất cả đối thủ mỗi sáng
(cả khi máy tính tắt), gửi báo cáo Telegram, và lưu kết quả vào `results/latest.json`
để app trên máy tính tải về khi mở.

- `competitors.json`, `config.json`: app trên máy tính tự cập nhật, không cần sửa tay.
- Khoá (APIFY_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID) nằm trong Settings → Secrets của repo.
- Chạy thử: tab Actions → "Quet doi thu moi sang" → Run workflow.
