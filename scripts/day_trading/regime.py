"""大盤盤勢（2026-12-07 起）：用加權指數日收盤算，前一個交易日收盤後就定了，給隔天的開盤策略和復盤分組用。

大趨勢：收盤在季線（60 日均線）之下、而且季線比 5 天前低 → 大空頭；收盤在季線之上、季線比 5 天前高 → 大多頭；其他 → 轉折。
短線：收盤在 5 日線和 10 日線之下 → 空頭；兩條都在之上 → 多頭；其他 → 盤整。

資料：證交所 FMTQIK（每月一張表，只有收盤）。自己存一份 .cache/taiex_close.json，缺前一個交易日才連線（一天最多幾次）。
算不出來（連不上、資料不夠）回 None：用的人要退回原本的規則。"""
import datetime as dt
import json
import os

import http_client as http
import tw_calendar as cal
from config import CACHE_DIR

BASE = "https://www.twse.com.tw"
_CACHE = os.path.join(CACHE_DIR, "taiex_close.json")
NEED = 66            # 季線 60 天 + 跟 5 天前比 = 至少 65 天收盤
MONTHS = 5           # 抓幾個月（66 個交易日大約 3.3 個月，多抓一點給長假）


def _load():
    try:
        with open(_CACHE, encoding="utf-8") as f:
            return {k: float(v) for k, v in json.load(f).items()}
    except Exception:
        return {}


def _save(h):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(h.items())), f)
        os.replace(tmp, _CACHE)
    except Exception:
        pass


def _month(y, m, fresh):
    """一個月的加權指數收盤 {YYYY-MM-DD: 收盤}。fresh = 這張表可能還在長（含前一個交易日的月份），不用快取。"""
    j = http.get_json(f"{BASE}/rwd/zh/afterTrading/FMTQIK", params={"date": f"{y}{m:02d}01", "response": "json"},
                      cache_ttl=0 if fresh else 86400 * 30)
    out = {}
    for r in j.get("data", []) or []:
        try:
            ry, rm, rd = (int(x) for x in r[0].strip().split("/"))
            c = http.to_float(r[4])
        except (ValueError, AttributeError, IndexError):
            continue
        if c:
            out[f"{ry + 1911:04d}-{rm:02d}-{rd:02d}"] = c
    return out


def closes(today, months=MONTHS):
    """today 之前（不含 today）的加權指數收盤，舊到新 [(YYYY-MM-DD, 收盤)]，涵蓋 today 往前 months 個月。
    快取裡已有前一個交易日、最舊那個月也有資料就不連線。"""
    h = _load()
    prev = cal.prev_trading_day(today).isoformat()
    y, m = today.year, today.month
    ym = []
    for _ in range(months):
        ym.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    oldest = f"{ym[-1][0]:04d}-{ym[-1][1]:02d}-20"          # 最舊那個月至少要有 20 號以前的資料
    past = [d for d in h if d < today.isoformat()]
    if prev not in h or len(past) < NEED or not past or min(past) > oldest:
        pv = (int(prev[:4]), int(prev[5:7]))
        for y, m in ym:
            h.update(_month(y, m, fresh=(y, m) >= pv))
        _save(h)
    return sorted((d, c) for d, c in h.items() if d < today.isoformat())


def label(seq):
    """seq = 舊到新 [(日期, 收盤)] → 最後一天收盤後的盤勢 dict；天數不夠回 None。"""
    cs = [c for _, c in seq]
    if len(cs) < NEED - 1:
        return None
    c = cs[-1]
    m5, m10 = sum(cs[-5:]) / 5, sum(cs[-10:]) / 10
    m60, m60p = sum(cs[-60:]) / 60, sum(cs[-65:-5]) / 60
    if c < m60 and m60 < m60p:
        big = "大空頭"
    elif c > m60 and m60 > m60p:
        big = "大多頭"
    else:
        big = "轉折"
    short = "空頭" if (c < m5 and c < m10) else ("多頭" if (c > m5 and c > m10) else "盤整")
    d = seq[-1][0]
    text = (f"{big}·短線{short}（{d[5:7]}/{d[8:]} 收 {c:,.0f}；季線 {m60:,.0f} {'往下' if m60 < m60p else '往上'}、"
            f"5 日線 {m5:,.0f}、10 日線 {m10:,.0f}）")
    return {"as_of": d, "close": c, "ma5": round(m5, 2), "ma10": round(m10, 2), "ma60": round(m60, 2), "ma60_prev": round(m60p, 2),
            "big": big, "short": short, "text": text}


def state(today=None):
    """今天開盤用的盤勢（前一個交易日收盤算的）。失敗回 None。"""
    today = today or cal.today_tw()
    try:
        return label(closes(today))
    except Exception:
        return None


def label_days(seq):
    """整段歷史 → {日期: (大趨勢, 短線)}：那天收盤後的盤勢（隔天用）。給復盤 / 回測分組。"""
    out = {}
    for i in range(len(seq)):
        r = label(seq[: i + 1])
        if r:
            out[seq[i][0]] = (r["big"], r["short"])
    return out


def for_dates(dates):
    """交易日 → {日期: (大趨勢, 短線)}：那天開盤用的盤勢（前一個交易日收盤算的）。算不出來的日期不在結果裡。"""
    dates = sorted(set(dates))
    if not dates:
        return {}
    last = dt.date.fromisoformat(dates[-1]) + dt.timedelta(days=1)
    first = dt.date.fromisoformat(dates[0])
    months = (last.year * 12 + last.month) - (first.year * 12 + first.month) + MONTHS
    try:
        seq = closes(last, months=months)
    except Exception:
        return {}
    lab = label_days(seq)
    days = [d for d, _ in seq]
    out = {}
    import bisect
    for d in dates:
        i = bisect.bisect_left(days, d)
        if i > 0 and days[i - 1] in lab:
            out[d] = lab[days[i - 1]]
    return out


if __name__ == "__main__":
    s = state()
    print(s["text"] if s else "盤勢算不出來（加權指數收盤抓不到或天數不夠）")
