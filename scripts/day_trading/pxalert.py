#!/usr/bin/env python3
"""
到價提醒（2026-12-31 使用者：「在選定的個股裡多一個欄位，可以設定到價提醒」）。

儀表板「即時」區塊輸入價位 → 設在目前這一檔。比現價高 = 漲到（成交價 ≥ 價位就提醒），比現價低 = 跌到（≤ 就提醒）。
monitor 快迴圈每輪（永豐串流 3 秒、MIS 10 秒）檢查一次；兩輪之間急拉又拉回的也算：今高 / 今低比上一輪更新而且碰到價位就算到。
到了：叮叮叮（notify 的 price）＋ 通知（儀表板開著跳瀏覽器通知，沒開跳 Mac 橫幅）＋ 警示區一則，每個提醒只響一次。

存在 .cache/price_alerts.json：只留這台（.cache/* 在 .gitignore，sync_logs 也只推 daily_* / calibration_*），
因為設在哪個價位是你自己的交易打算，repo 是公開的。
沒到的提醒跨日保留，到價或按 ✕ 才消失；到過的只顯示到當天收盤，隔天開 monitor 時清掉。
只檢查監控中的股票（要有即時報價）；盤中移除監控的那檔，提醒留著，下次監控再接著看。
"""
import datetime as dt
import json
import os
import secrets
import threading

from config import CACHE_DIR

PATH = os.path.join(CACHE_DIR, "price_alerts.json")
MAX_PER_CODE = 10

_lock = threading.Lock()
_alerts = None          # code -> [{id, px, dir, set_d, set_t, set_ref, hit?}]
_seen = {}              # id -> (日期, 今高, 今低)：上一輪看到的，抓兩輪之間碰到又回去的


def _load():
    global _alerts
    if _alerts is not None:
        return
    try:
        with open(PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    today = dt.date.today().isoformat()
    out = {}
    for c, L in (raw.items() if isinstance(raw, dict) else []):
        keep = [a for a in L if isinstance(a, dict) and a.get("px") and a.get("dir") in ("up", "dn")
                and (not a.get("hit") or a["hit"].get("d") == today)]        # 到過的只留當天
        if keep:
            out[str(c)] = keep
    _alerts = out


def _save():
    tmp = PATH + ".tmp"
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_alerts, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PATH)
    except OSError as e:
        print(f"[到價提醒] 存檔失敗：{str(e)[:80]}")


def all_json():
    """GET /api/pxalert：{code: [提醒…]}。"""
    with _lock:
        _load()
        return json.dumps(_alerts, ensure_ascii=False)


def action(body, cur_px=None, day=None):
    """POST /api/pxalert：{code, action: add, price, ref?} / {code, action: del, id}。
    cur_px：monitor 手上的現價（沒有就用頁面送來的 ref，那是頁面上顯示的價）；day：今天的 {h, l}，記下來當基準。回 (ok, dict)。"""
    if not isinstance(body, dict):
        return False, {"error": "參數錯誤"}
    c = str(body.get("code") or "")
    if not (4 <= len(c) <= 6 and c.isalnum()):
        return False, {"error": "代碼錯誤"}
    act = body.get("action")
    now = dt.datetime.now()
    with _lock:
        _load()
        L = _alerts.setdefault(c, [])
        if act == "del":
            aid = str(body.get("id") or "")
            n = len(L)
            L[:] = [a for a in L if a.get("id") != aid]
            if len(L) == n:
                return False, {"error": "找不到這個提醒"}
        elif act == "add":
            try:
                px = round(float(body.get("price")), 2)
            except (TypeError, ValueError):
                return False, {"error": "價位要是數字"}
            ref = cur_px
            if not ref:
                try:
                    ref = float(body.get("ref"))
                except (TypeError, ValueError):
                    ref = None
            if not px or px <= 0:
                return False, {"error": "價位要大於 0"}
            if not ref:
                return False, {"error": "還沒有現價，等有報價再設"}
            if abs(px / ref - 1) > 0.3:
                return False, {"error": f"{px:g} 離現價 {ref:g} 超過 30%，是不是打錯了？"}
            if px == ref:
                return False, {"error": f"現價就是 {px:g}：設高一點（漲到）或低一點（跌到）"}
            if any(a.get("px") == px and not a.get("hit") for a in L):
                return False, {"error": f"{px:g} 已經設過了"}
            if sum(1 for a in L if not a.get("hit")) >= MAX_PER_CODE:
                return False, {"error": f"一檔最多 {MAX_PER_CODE} 個提醒"}
            a = {"id": secrets.token_hex(4), "px": px, "dir": "up" if px > ref else "dn",
                 "set_d": now.date().isoformat(), "set_t": now.strftime("%H:%M:%S"), "set_ref": ref}
            L.append(a)
            L.sort(key=lambda x: -x["px"])
            if day:
                _seen[a["id"]] = (now.date().isoformat(), day.get("h"), day.get("l"))
        else:
            return False, {"error": "不認得的動作"}
        if not L:
            _alerts.pop(c, None)
        _save()
        return True, {"code": c, "alerts": list(_alerts.get(c, []))}


def check(c, q, now):
    """快迴圈每輪：q = 這檔的報價 {ref, h, l}。回這一輪到價的提醒 [提醒…]（已標 hit、已存檔），沒有就 []。"""
    p = q.get("ref") if q else None
    if not p:
        return []
    today = now.date().isoformat()
    hits = []
    with _lock:
        _load()
        for a in _alerts.get(c) or []:
            if a.get("hit"):
                continue
            up = a["dir"] == "up"
            h, l = q.get("h"), q.get("l")
            d0, h0, l0 = _seen.get(a["id"]) or (None, None, None)
            touched = (p >= a["px"]) if up else (p <= a["px"])
            how = None
            if not touched and d0 == today:          # 兩輪之間碰到又回去：今高 / 今低比上一輪新，而且碰到價位
                if up and h and h0 and h > h0 and h >= a["px"]:
                    touched, how = True, f"今高 {h}"
                elif not up and l and l0 and l < l0 and l <= a["px"]:
                    touched, how = True, f"今低 {l}"
            _seen[a["id"]] = (today, h, l)
            if touched:
                a["hit"] = {"d": today, "t": now.strftime("%H:%M:%S"), "px": p, "via": how}
                hits.append(dict(a))
        if hits:
            _save()
    return hits
