"""費城半導體指數（SOX）盤中推算（2026-12-07 起）。

美股 2026-12-07（台灣時間）起 23 小時交易：美東 21:00～04:00 夜盤（台灣 10:00～17:00），20:00～21:00 維護（台灣 09:00～10:00）。
但 SOX 官方值只在美東 09:30～17:16 算、發布，台股盤中看不到。成分股夜盤有成交，所以自己算：

  推算 SOX = 最近一次官方收盤 × Σ 股數_i × 現價_i ÷ Σ 股數_i × 收盤_i
  股數_i = Nasdaq 官方權重表（www.nasdaq.com/docs/global-indexes/SOX，PDF，「Data as of」那天收盤的權重）÷ 那天收盤價

驗證（2026-12-07）：用 11/02 權重表、11/03～12/04 共 23 天的成分股官方收盤推算每日漲跌，跟 SOX 實際值最大差 0.001%。
每天開盤前再驗一次最近一天（check_err）：季度調整（3、6、9、12 月第三個週五）後權重表還沒更新，誤差會變大，卡片會提醒。

資料：api.nasdaq.com（Nasdaq 官網用的資料，成分股報價是即時的 Nasdaq Last Sale）。
  - 每天第一次：權重表 PDF（約 0.6 MB，一天一次）、31 次歷史收盤（30 檔 + SOX，每次停 0.4 秒），存 .cache/sox_ref.json。
  - 盤中（08:30～13:40）每 30 秒 2 次 watchlist（一次最多 20 檔）。被擋（429 / 403）http_client 會暫停這個網站 10 分鐘。
只顯示、不進訊號。
"""
import datetime as dt
import json
import os
import re
import threading
import time
import zlib

import http_client as http
from config import CACHE_DIR

WEIGHTS_URL = "https://www.nasdaq.com/docs/global-indexes/SOX"
API = "https://api.nasdaq.com/api/quote"
POLL = 30                       # 盤中幾秒查一次
WINDOW = ("08:30", "13:40")     # 台灣時間：這段才查
CHART = ("09:00", "13:30")      # 圖的時間軸
FRESH_MIN = 15                  # 成分股最後成交在幾分鐘內算「有在動」
CHECK_WARN = 0.05               # 開盤前驗證：推算 vs 官方的日漲跌差超過 0.05% 就提醒權重可能過期
TW = dt.timezone(dt.timedelta(hours=8))

_lock = threading.Lock()
_ref = None                     # 今天用的參考（prepare）
_px = {}                        # sym -> (價格, 最後成交時間 datetime 台灣)
_series = {}                    # "HH:MM" -> 推算值
_state = {"t": None, "note": None, "day": None}


def _num(x):
    try:
        return float(str(x).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _pdf_text(raw):
    """權重表 PDF → 文字片段（解 FlateDecode 串流裡的 Tj / TJ 字串；這份 PDF 夠簡單，不用 PDF 套件）。"""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        try:
            s = zlib.decompress(m.group(1))
        except Exception:
            continue
        for bt in re.finditer(rb"BT(.*?)ET", s, re.S):
            parts = []
            for t in re.finditer(rb"\((.*?)(?<!\\)\)\s*Tj|\[(.*?)\]\s*TJ", bt.group(1), re.S):
                if t.group(1) is not None:
                    parts.append(t.group(1).decode("latin-1"))
                else:
                    parts.append("".join(x.decode("latin-1") for x in re.findall(rb"\((.*?)(?<!\\)\)", t.group(2))))
            txt = "".join(parts).strip()
            if txt and txt != ":":
                out.append(txt)
    return out


def parse_weights(raw):
    """→ (as-of 日期 'YYYY-MM-DD', {代碼: 權重 %})；格式不對回 (None, {})。"""
    toks = _pdf_text(raw)
    asof = None
    for i, t in enumerate(toks):
        m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", t)
        if m and i > 0 and "as of" in " ".join(toks[max(0, i - 2):i]):
            asof = f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
            break
    w = {}
    for i in range(len(toks) - 2):
        name, sym, x = toks[i], toks[i + 1], toks[i + 2]
        if re.fullmatch(r"[A-Z]{1,5}", sym) and re.fullmatch(r"\d+\.\d{2}", x) and len(name) > 3 and not re.fullmatch(r"[\d.]+", name):
            w[sym] = float(x)
    if not asof or len(w) < 20 or not 98.0 <= sum(w.values()) <= 102.0:
        return None, {}
    return asof, w


def _hist(sym, start, end, index=False):
    """官方日收盤 {YYYY-MM-DD: 收盤}（api.nasdaq.com historical）。"""
    j = http.get_json(f"{API}/{sym}/historical", params={"assetclass": "index" if index else "stocks", "fromdate": start,
                                                          "todate": end, "limit": "90"}, retries=1, timeout=20)
    rows = ((j.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    out = {}
    for r in rows:
        try:
            m, d, y = r["date"].split("/")
            c = _num(r["close"])
        except (KeyError, ValueError, AttributeError):
            continue
        if c:
            out[f"{y}-{m}-{d}"] = c
    return out


def _load_ref():
    try:
        with open(os.path.join(CACHE_DIR, "sox_ref.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _save(name, obj):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        p = os.path.join(CACHE_DIR, name)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    except Exception:
        pass


def prepare(today=None):
    """今天要用的參考：股數、成分股與 SOX 最近一次官方收盤、驗證誤差。一天算一次（存 .cache/sox_ref.json）。"""
    today = today or dt.datetime.now(TW).date()
    old = _load_ref()
    if old and old.get("day") == today.isoformat() and old.get("shares"):
        return old
    raw = http.get(WEIGHTS_URL, cache_ttl=86400, timeout=30, retries=1)
    asof, w = parse_weights(raw)
    if not w:
        if old and old.get("weights"):
            asof, w = old["asof"], old["weights"]          # 權重表讀不到：沿用上次的
        else:
            raise RuntimeError("SOX 權重表讀不到")
    start = (min(dt.date.fromisoformat(asof), today - dt.timedelta(days=12)) - dt.timedelta(days=3)).isoformat()
    sox = _hist("SOX", start, today.isoformat(), index=True)
    days = sorted(d for d in sox if d < today.isoformat())
    if len(days) < 2:
        raise RuntimeError("SOX 歷史收盤抓不到")
    last, prev = days[-1], days[-2]
    hist = {}
    for s in sorted(w):
        time.sleep(0.4)
        hist[s] = _hist(s, start, today.isoformat())
    shares, close, miss = {}, {}, []
    for s, x in w.items():
        h = hist.get(s) or {}
        if h.get(asof) and h.get(last):
            shares[s] = x / h[asof]
            close[s] = h[last]
        else:
            miss.append(s)
    chk = None
    if all((hist.get(s) or {}).get(prev) for s in shares):
        imp = sum(shares[s] * close[s] for s in shares) / sum(shares[s] * hist[s][prev] for s in shares) - 1
        act = sox[last] / sox[prev] - 1
        chk = round((imp - act) * 100, 4)
    ref = {"day": today.isoformat(), "asof": asof, "weights": w, "shares": shares, "close": close, "close_date": last,
           "sox_close": sox[last], "sox_prev": sox[prev], "check_err": chk, "missing": miss}
    _save("sox_ref.json", ref)
    return ref


def _watchlist(syms):
    out = {}
    for i in range(0, len(syms), 20):
        url = f"{API}/watchlist?" + "&".join(f"symbol={s.lower()}%7cstocks" for s in syms[i:i + 20])
        j = http.get_json(url, retries=0, timeout=15)
        for r in j.get("data") or []:
            p = _num(r.get("lastSalePrice"))
            t = r.get("lastTradeTimestampDateTime")
            try:
                t = dt.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", t)).astimezone(TW).replace(tzinfo=None) if t else None
            except ValueError:
                t = None
            if p and r.get("symbol"):
                out[r["symbol"].upper()] = (p, t)
    return out


def poll(now=None):
    """查一次成分股、更新推算值和分時。"""
    global _ref
    now = now or dt.datetime.now(TW).replace(tzinfo=None)
    with _lock:
        ref = _ref
    if ref is None or ref.get("day") != now.date().isoformat():
        ref = prepare(now.date())
        with _lock:
            _ref = ref
            if _state.get("day") != ref["day"]:
                _px.clear()
                _series.clear()
                _series.update(_load_series(ref["day"]))
                _state["day"] = ref["day"]
    q = _watchlist(sorted(ref["shares"]))
    with _lock:
        for s, v in q.items():
            if s in ref["shares"]:
                _px[s] = v
        v = _value(ref)
        if v is not None:
            m = now.strftime("%H:%M")
            if CHART[0] <= m <= CHART[1]:
                _series[m] = round(v, 2)
        _state.update(t=now.strftime("%H:%M:%S"), note=None)
        ser = dict(_series)
    _save(f"sox_live_{now:%Y%m%d}.json", ser)
    return v


def _load_series(day):
    try:
        with open(os.path.join(CACHE_DIR, f"sox_live_{day.replace('-', '')}.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _value(ref):
    """（在 _lock 裡）推算 SOX；沒有報價的成分股用收盤價（等於沒動）。"""
    sh, cl = ref["shares"], ref["close"]
    num = sum(sh[s] * (_px[s][0] if s in _px else cl[s]) for s in sh)
    den = sum(sh[s] * cl[s] for s in sh)
    return ref["sox_close"] * num / den if den else None


def view(now=None):
    """儀表板用：{value, ref, ref_date, chg_pct, base, series, t, last_trade, cover_n, cover_w, n, asof, check_err, note, movers}。"""
    now = now or dt.datetime.now(TW).replace(tzinfo=None)
    with _lock:
        ref = _ref
        if ref is None:
            return {"note": _state.get("note") or f"台灣時間 {WINDOW[0]} 開始推算", "series": []}
        v = _value(ref)
        sh, cl = ref["shares"], ref["close"]
        tot = sum(sh[s] * (_px[s][0] if s in _px else cl[s]) for s in sh)
        fresh = [s for s, (p, t) in _px.items() if t and (now - t).total_seconds() <= FRESH_MIN * 60]
        cover_w = sum(sh[s] * _px[s][0] for s in fresh) / tot * 100 if tot else 0
        lt = max((t for _, t in _px.values() if t), default=None)
        mv = []
        for s, (p, t) in _px.items():
            pts = ref["sox_close"] * sh[s] * (p - cl[s]) / sum(sh[x] * cl[x] for x in sh)
            mv.append({"sym": s, "pct": round((p / cl[s] - 1) * 100, 2), "pts": round(pts, 1), "t": t.strftime("%H:%M") if t else None})
        mv.sort(key=lambda x: -abs(x["pts"]))
        ser = sorted(_series.items())
        return {"value": round(v, 2) if v else None, "ref": ref["sox_close"], "ref_date": ref["close_date"],
                "chg_pct": round((v / ref["sox_close"] - 1) * 100, 2) if v else None,
                "base": next((x for k, x in ser if k >= "09:00"), None), "series": [[k, x] for k, x in ser],
                "t": _state.get("t"), "last_trade": lt.strftime("%H:%M:%S") if lt else None,
                "cover_n": len(fresh), "cover_w": round(cover_w, 1), "n": len(sh), "quoted": len(_px),
                "asof": ref["asof"], "check_err": ref.get("check_err"), "check_warn": ref.get("check_err") is not None and abs(ref["check_err"]) > CHECK_WARN,
                "missing": ref.get("missing") or [], "note": _state.get("note"), "movers": mv[:6]}


def run(stop, put=None, is_trading=None):
    """背景執行緒：台灣交易日 08:30～13:40 每 30 秒推算一次；其他時間不連線。put(view) 給 monitor 放進儀表板。"""
    is_trading = is_trading or (lambda d: d.weekday() < 5)
    while not stop.is_set():
        now = dt.datetime.now(TW).replace(tzinfo=None)
        wait = 60
        if is_trading(now.date()) and WINDOW[0] <= now.strftime("%H:%M") < WINDOW[1]:
            try:
                poll(now)
                wait = POLL
            except Exception as e:
                with _lock:
                    _state["note"] = f"推算暫停：{e.__class__.__name__}: {str(e)[:80]}"
                print(f"[費半推算] {_state['note']}")
                wait = 120
        if put:
            try:
                put(view())
            except Exception:
                pass
        stop.wait(wait)


if __name__ == "__main__":
    r = prepare()
    print(f"權重表 {r['asof']}、官方收盤 {r['close_date']} SOX {r['sox_close']:,.2f}、驗證誤差 {r['check_err']}%、缺 {r['missing']}")
    v = poll()
    x = view()
    print(f"推算 SOX {x['value']:,.2f}（{x['chg_pct']:+.2f}%），{x['quoted']}/{x['n']} 檔有報價、{x['cover_n']} 檔 {FRESH_MIN} 分鐘內有成交（權重 {x['cover_w']}%）")
    for m in x["movers"]:
        print(f"  {m['sym']:<5} {m['pct']:+.2f}%  {m['pts']:+.1f} 點  最後成交 {m['t']}")
