# -*- coding: utf-8 -*-
"""Quét đối thủ mỗi sáng trên máy chủ GitHub (chạy cả khi máy tính tắt).

- Đọc danh sách đối thủ (competitors.json) và cài đặt (config.json) do app trên máy tính đồng bộ lên.
- Đọc khung nhúng kênh chính thức của TikTok (miễn phí) lấy video đăng trong N ngày của từng kênh.
- Gửi báo cáo Telegram: video đạt mức view, theo từng kênh.
- Lưu kết quả vào results/latest.json để app trên máy tính tải về khi mở (không quét lại, không tốn thêm).

Khoá lấy từ GitHub Secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (không cần Apify).
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import re

ROOT = Path(__file__).resolve().parent
VN = timezone(timedelta(hours=7))
KEEP = ("id", "text", "createTime", "playCount", "diggCount", "commentCount", "shareCount", "collectCount",
        "webVideoUrl", "hasTikTokShopProduct", "isAd", "isPinned")


def load(name, default):
    p = ROOT / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def fmt_num(n):
    n = int(n or 0)
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if n >= 1000:
        return f"{n/1000:.1f}".rstrip("0").rstrip(".") + "K"
    return str(n)


def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def tg_send(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("Thiếu khoá Telegram, bỏ qua gửi tin.")
        return
    r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", timeout=30, data={
        "chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"})
    if not r.ok:
        print("Telegram lỗi", r.status_code, r.text[:200])


def send_chunks(lines):
    chunk = ""
    for ln in lines:
        if len(chunk) + len(ln) > 3800:
            tg_send(chunk)
            chunk = ""
        chunk += ln + "\n"
    if chunk:
        tg_send(chunk)


def fetch_embed(h):
    r = requests.get(f"https://www.tiktok.com/embed/@{h}", timeout=30, headers={"Accept-Language": "vi-VN,vi;q=0.9"})
    m = re.search(r'<script id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise RuntimeError(f"HTTP {r.status_code}, không có dữ liệu")
    data = (json.loads(m.group(1)).get("source") or {}).get("data") or {}
    d = next((v for k, v in data.items() if k.lower().startswith("/embed/@")), None) or {}
    if d.get("isError") or not d.get("userInfo"):
        raise RuntimeError("kênh riêng tư/khoá/sai tên")
    return d["userInfo"], d.get("videoList") or []


def trim(it):
    out = {k: it.get(k) for k in KEEP}
    a, vm = it.get("authorMeta") or {}, it.get("videoMeta") or {}
    out["authorMeta"] = {k: a.get(k) for k in ("name", "nickName", "avatar", "fans")}
    out["videoMeta"] = {"coverUrl": vm.get("coverUrl") or vm.get("originalCoverUrl"), "duration": vm.get("duration")}
    return out


def due(cfg, now):
    """Đã tới giờ quét hôm nay (giờ Việt Nam) mà chưa quét? Lỡ giờ thì quét bù trong 12 tiếng."""
    try:
        hh, mm = [int(x) for x in str(cfg.get("time") or "07:00").split(":")[:2]]
    except Exception:
        hh, mm = 7, 0
    # GitHub hay chạy trễ: cho phép chạy sớm 20 phút để tin tới đúng khoảng giờ đã đặt
    at = datetime.now(VN).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp() - 20 * 60
    last = int(load("results/latest.json", {}).get("run_at") or 0)
    return at <= now < at + 12 * 3600 and last < at


def main():
    handles = [h for h in load("competitors.json", []) if h]
    only = [h.strip().lstrip("@").lower() for h in (os.environ.get("ONLY") or "").split(",") if h.strip()]
    if only:   # chạy thử vài kênh (đỡ tốn)
        handles = only
    cfg = load("config.json", {})
    if os.environ.get("FORCE") != "1" and not due(cfg, time.time()):
        print("Chưa tới giờ quét hoặc hôm nay đã quét rồi.")
        return
    days = max(1, int(float(cfg.get("days") or 5)))
    min_views = int(float(cfg.get("min_views") or 0))
    cap = max(10, min(200, int(float(cfg.get("max_per_profile") or 60))))
    now = int(time.time())
    if not handles:
        print("Chưa có đối thủ nào (competitors.json trống).")
        return
    since = now - days * 86400
    prev = {}
    for it in (load("known.json", []) or []) + (load("results/latest.json", {}).get("items") or []):
        vid = str(it.get("id"))
        if int(it.get("createTime") or 0) >= since and it.get("_handle") in handles:
            if int(it.get("playCount") or 0) >= int((prev.get(vid) or {}).get("playCount") or 0):
                prev[vid] = {**(prev.get(vid) or {}), **it, "id": vid}
    items, seen = [], set()
    for h in handles:   # khung nhúng kênh chính thức của TikTok: ~10 video mới nhất, có lượt xem (miễn phí)
        try:
            u, vl = fetch_embed(h)
        except Exception as e:
            print("Lỗi", h, e)
            vl = []
        for v in vl:
            vid = str(v.get("id") or "")
            if not vid.isdigit() or v.get("privateItem") or (int(vid) >> 32) < since:
                continue
            old = prev.get(vid) or {}
            items.append({**old, "id": vid, "text": v.get("desc") or old.get("text") or "", "createTime": int(vid) >> 32,
                          "playCount": max(int(v.get("playCount") or 0), int(old.get("playCount") or 0)),
                          "webVideoUrl": f"https://www.tiktok.com/@{h}/video/{vid}", "_handle": h,
                          "authorMeta": {"name": h, "nickName": u.get("nickname") if vl else None},
                          "videoMeta": {"coverUrl": v.get("coverUrl") or v.get("originCoverUrl")}})
            seen.add(vid)
        time.sleep(1)
    for vid, old in prev.items():   # video cũ hơn 10 video mới nhất: lấy lượt xem mới qua tikwm (miễn phí)
        if vid in seen:
            continue
        it = dict(old)
        if int(it.get("playCount") or 0) < min_views / 3:   # còn quá xa mức báo: giữ số cũ, đỡ chờ
            items.append(it)
            continue
        try:
            r = requests.post("https://www.tikwm.com/api/", timeout=30,
                              data={"url": f"https://www.tiktok.com/@{old['_handle']}/video/{vid}"}).json()
            d = r.get("data") or {}
            if r.get("code") == 0:
                it["playCount"] = max(int(d.get("play_count") or 0), int(it.get("playCount") or 0))
                it["diggCount"] = int(d.get("digg_count") or it.get("diggCount") or 0)
        except Exception:
            pass
        items.append(it)
        time.sleep(1.2)
    hits = sorted([it for it in items if int(it.get("playCount") or 0) >= min_views and int(it.get("createTime") or 0) >= since],
                  key=lambda x: (x["_handle"], -int(x.get("playCount") or 0)))
    chans = sorted({it["_handle"] for it in hits})
    lines = [f"☀️ <b>Báo cáo {datetime.now(VN).strftime('%H:%M %d/%m')}</b> (máy chủ GitHub): {len(hits)} video ≥ "
             f"{fmt_num(min_views)} view đăng trong {days} ngày ({len(chans)}/{len(handles)} kênh)\n"]
    if not hits:
        lines.append("Không có video nào đạt mức này.")
    for h in chans:
        vs = [it for it in hits if it["_handle"] == h]
        lines.append(f"\n<b>@{esc(h)}</b> — {len(vs)} video")
        for v in vs[:8]:
            age_h = max(1, (now - int(v.get("createTime") or now)) // 3600)
            age = f"{int(age_h)} giờ" if age_h < 48 else f"{int(age_h // 24)} ngày"
            cart = "🛒 " if v.get("hasTikTokShopProduct") else ""
            url = v.get("webVideoUrl") or f"https://www.tiktok.com/@{h}/video/{v['id']}"
            lines.append(f"• {cart}👁 {fmt_num(v.get('playCount'))} · ❤️ {fmt_num(v.get('diggCount'))} · {age} — "
                         f"<a href=\"{url}\">{esc((v.get('text') or 'Xem video')[:50])}</a>")
        if len(vs) > 8:
            lines.append(f"  … và {len(vs) - 8} video nữa (xem trong app)")
    send_chunks(lines)

    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "latest.json").write_text(json.dumps({
        "run_at": now, "days": days, "min_views": min_views, "handles": handles,
        "reported": [it["id"] for it in hits], "items": items,
    }, ensure_ascii=False), encoding="utf-8")
    print(f"Xong: {len(items)} video, {len(hits)} video đạt mức, {len(chans)} kênh.")


if __name__ == "__main__":
    main()
