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
    # mạng tới Telegram thỉnh thoảng bị ngắt giữa chừng: thử lại vài lần, không để cả lượt quét dừng vì 1 tin nhắn
    for i, wait in enumerate((0, 5, 15, 40)):
        time.sleep(wait)
        try:
            r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", timeout=30, data={
                "chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"})
        except requests.RequestException as e:
            print(f"Telegram: lỗi mạng lần {i + 1}: {e}")
            continue
        if r.ok:
            return True
        print("Telegram lỗi", r.status_code, r.text[:200])
        if r.status_code < 500 and r.status_code != 429:
            return False
    return False


def send_chunks(lines):
    chunk, ok = "", True
    for ln in lines:
        if len(chunk) + len(ln) > 3800:
            ok = tg_send(chunk) is not False and ok
            chunk = ""
        chunk += ln + "\n"
    if chunk:
        ok = tg_send(chunk) is not False and ok
    return ok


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


def collect(handles, now):
    """Đọc trang nhúng của mọi kênh (10 video mới nhất/kênh, miễn phí) và gom vào kho 8 ngày.
    Chạy mỗi giờ nên kênh đăng nhiều cũng không bị sót video."""
    pool = {str(it["id"]): it for it in (load("results/pool.json", {}).get("items") or [])
            if int(it.get("createTime") or 0) >= now - 8 * 86400 and it.get("_handle") in handles}
    from concurrent.futures import ThreadPoolExecutor

    def get(h):   # 4 kênh cùng lúc; lỗi tạm thời thì thử lại 1 lần
        for attempt in (0, 1):
            try:
                return fetch_embed(h)
            except Exception as e:
                err = e
                time.sleep(3)
        return err
    with ThreadPoolExecutor(4) as ex:
        got = dict(zip(handles, ex.map(get, handles)))
    ok = 0
    for h in handles:
        if isinstance(got[h], Exception):
            print("Lỗi", h, got[h])
            continue
        u, vl = got[h]
        ok += 1
        for v in vl:
            vid = str(v.get("id") or "")
            if not vid.isdigit() or v.get("privateItem") or (int(vid) >> 32) < now - 8 * 86400:
                continue
            old = pool.get(vid) or {}
            pool[vid] = {**old, "id": vid, "_handle": h, "_seen": now, "text": v.get("desc") or old.get("text") or "",
                         "createTime": int(vid) >> 32,
                         "playCount": max(int(v.get("playCount") or 0), int(old.get("playCount") or 0)),
                         "webVideoUrl": f"https://www.tiktok.com/@{h}/video/{vid}",
                         "authorMeta": {"name": h, "nickName": u.get("nickname")},
                         "videoMeta": {"coverUrl": v.get("coverUrl") or v.get("originCoverUrl")}}
    return pool, ok


def refresh_near(pool, now, days, min_views, limit=150):
    """Video trong kho đã rơi khỏi 10 video mới nhất nhưng sắp chạm mức: lấy lượt xem mới qua tikwm (miễn phí)."""
    cand = sorted([it for it in pool.values() if int(it.get("_seen") or 0) != now
                   and int(it.get("createTime") or 0) >= now - days * 86400
                   and min_views / 3 <= int(it.get("playCount") or 0) < min_views],
                  key=lambda x: -int(x.get("playCount") or 0))[:limit]
    for it in cand:
        try:
            r = requests.post("https://www.tikwm.com/api/", timeout=30,
                              data={"url": f"https://www.tiktok.com/@{it['_handle']}/video/{it['id']}"}).json()
            d = r.get("data") or {}
            if r.get("code") == 0:
                it["playCount"] = max(int(d.get("play_count") or 0), int(it.get("playCount") or 0))
                it["diggCount"] = max(int(d.get("digg_count") or 0), int(it.get("diggCount") or 0))
        except Exception:
            pass
        time.sleep(1.2)
    return len(cand)


def alert_new(pool, now, days, min_views):
    """Báo Telegram video mới đạt mức view (mỗi video 1 lần). 23h–7h không gửi, để dành cho báo cáo sáng."""
    first = not (ROOT / "results" / "alerted.json").exists()
    alerted = load("results/alerted.json", {})
    alerted = {k: v for k, v in alerted.items() if int(v) >= now - 10 * 86400}
    hits = [it for it in pool.values() if int(it.get("playCount") or 0) >= min_views
            and int(it.get("createTime") or 0) >= now - days * 86400 and it["id"] not in alerted]
    if first:   # lần đầu: ghi nhớ video đã đạt mức, không gửi dồn một loạt
        save_alerted({**alerted, **{it["id"]: now for it in hits}})
        print(f"Lần đầu: ghi nhớ {len(hits)} video đã đạt mức, không gửi.")
        return
    hour = datetime.now(VN).hour
    if hits and 7 <= hour < 23:
        hits.sort(key=lambda x: (x["_handle"], -int(x.get("playCount") or 0)))
        lines = [f"🔔 <b>{len(hits)} video mới đạt ≥ {fmt_num(min_views)} view</b> ({datetime.now(VN).strftime('%H:%M')})\n"]
        for v in hits[:40]:
            age_h = max(1, (now - int(v.get("createTime") or now)) // 3600)
            age = f"{int(age_h)} giờ" if age_h < 48 else f"{int(age_h // 24)} ngày"
            lines.append(f"• <b>@{esc(v['_handle'])}</b> 👁 {fmt_num(v.get('playCount'))} · {age} — "
                         f"<a href=\"{v['webVideoUrl']}\">{esc((v.get('text') or 'Xem video')[:45])}</a>")
        if len(hits) > 40:
            lines.append(f"… và {len(hits) - 40} video nữa (xem trong app)")
        if send_chunks(lines):
            for v in hits:
                alerted[v["id"]] = now
            print(f"Đã báo {len(hits)} video mới đạt mức.")
        else:
            print("Chưa gửi được Telegram, lần quét sau sẽ báo lại các video này.")
    save_alerted(alerted)


def save_alerted(alerted):
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "alerted.json").write_text(json.dumps(alerted), encoding="utf-8")


def save_pool(pool, now):
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "pool.json").write_text(json.dumps({"run_at": now, "items": list(pool.values())}, ensure_ascii=False), encoding="utf-8")


def main():
    handles = [h for h in load("competitors.json", []) if h]
    only = [h.strip().lstrip("@").lower() for h in (os.environ.get("ONLY") or "").split(",") if h.strip()]
    if only:   # chạy thử vài kênh
        handles = only
    cfg = load("config.json", {})
    now = int(time.time())
    if not handles:
        print("Chưa có đối thủ nào (competitors.json trống).")
        return
    report = os.environ.get("FORCE") == "1" or due(cfg, now)
    bg_hours = max(1, int(float(cfg.get("bg_hours") or 1)))
    last_pool = int(load("results/pool.json", {}).get("run_at") or 0)
    if not report and now - last_pool < bg_hours * 3600 - 15 * 60:
        print("Chưa tới giờ quét nền, chưa tới giờ báo cáo.")
        return
    days = max(1, int(float(cfg.get("days") or 5)))
    min_views = int(float(cfg.get("min_views") or 0))
    pool, ok = collect(handles, now)
    print(f"Quét nền: {ok}/{len(handles)} kênh, kho có {len(pool)} video 8 ngày.")
    if not report:
        if datetime.now(VN).hour % 3 == 0:   # 3 tiếng/lần: cập nhật view video cũ sắp chạm mức (tiết kiệm phút chạy GitHub)
            n = refresh_near(pool, now, days, min_views, limit=100)
            print(f"Cập nhật lượt xem {n} video sắp chạm mức.")
        save_pool(pool, now)
        if cfg.get("bg_alert", False) and min_views > 0:   # mặc định TẮT: chỉ báo Telegram lúc 7:30 sáng
            alert_new(pool, now, days, min_views)
        return
    save_pool(pool, now)
    since = now - days * 86400
    prev = {}
    for it in (load("known.json", []) or []) + (load("results/latest.json", {}).get("items") or []) + list(pool.values()):
        vid = str(it.get("id"))
        if int(it.get("createTime") or 0) >= since and it.get("_handle") in handles:
            o = prev.get(vid) or {}
            prev[vid] = {**o, **{k: v for k, v in it.items() if v not in (None, "", 0)}, "id": vid,
                         "playCount": max(int(it.get("playCount") or 0), int(o.get("playCount") or 0)),
                         "diggCount": max(int(it.get("diggCount") or 0), int(o.get("diggCount") or 0))}
    fresh_ids = {vid for vid, it in pool.items() if int(it.get("_seen") or 0) == now}
    items = []
    for vid, it in prev.items():   # video không có trong lần đọc vừa rồi: lấy lượt xem mới qua tikwm (miễn phí)
        it = dict(it)
        if vid in fresh_ids or int(it.get("playCount") or 0) < min_views / 3:   # vừa đọc xong / còn quá xa mức báo
            items.append(it)
            continue
        try:
            r = requests.post("https://www.tikwm.com/api/", timeout=30,
                              data={"url": f"https://www.tiktok.com/@{it['_handle']}/video/{vid}"}).json()
            d = r.get("data") or {}
            if r.get("code") == 0:
                it["playCount"] = max(int(d.get("play_count") or 0), int(it.get("playCount") or 0))
                it["diggCount"] = max(int(d.get("digg_count") or 0), int(it.get("diggCount") or 0))
        except Exception:
            pass
        items.append(it)
        time.sleep(1.2)
    hits = sorted([it for it in items if int(it.get("playCount") or 0) >= min_views],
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

    (ROOT / "results" / "latest.json").write_text(json.dumps({
        "run_at": now, "days": days, "min_views": min_views, "handles": handles,
        "reported": [it["id"] for it in hits], "items": items,
    }, ensure_ascii=False), encoding="utf-8")
    alerted = load("results/alerted.json", {})   # đã có trong báo cáo sáng → không báo lẻ lại
    alerted.update({it["id"]: now for it in hits})
    save_alerted({k: v for k, v in alerted.items() if int(v) >= now - 10 * 86400})
    print(f"Báo cáo: {len(items)} video, {len(hits)} video đạt mức, {len(chans)} kênh.")


if __name__ == "__main__":
    main()
