"""
個股交戰紀錄（logs/stock_history_<裝置ID>.json，讀取時合併各台）：當沖要做熟悉的股票，所以每檔記
  - 監控過哪些天（同一天開幾次 monitor 都算一天；launches 另計）
  - 每一次「建議做空/做多」訊號的結果：贏 / 輸 / 平、5 分鐘內就反向（估錯）、可疑原因
  - 使用者備註（notes），例如「連三次開高走低」
model.evaluate 會拿 summary() 當參考：該股某一邊的訊號勝率夠差就壓那一邊的勝率並警告；儀表板開「交戰紀錄」卡。
"""
import os
import re
import json
import threading
import datetime as dt

from config import LOG_DIR, dev_path, dev_files, one_device
import tw_calendar as cal

# 每台電腦寫自己的 stock_history_<裝置ID>.json（git 才不會兩台互撞）；讀取（get / summary / 儀表板）合併所有裝置的檔
PATH = dev_path(LOG_DIR, "stock_history", ".json")
_lock = threading.Lock()
_EMPTY = lambda: {"name": None, "market": None, "group": None, "days": [], "launches": 0, "signals": [], "notes": []}


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _load():
    """只讀這台自己的檔（寫入用）。"""
    return _read(PATH)


def _save(db):
    os.makedirs(LOG_DIR, exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PATH)


def _merged():
    """所有裝置（含加裝置 ID 前的舊檔）合併：監控日取聯集、啟動次數相加、
    訊號同一天兩台都有時只留一台的（避免重複計勝率）、備註全收。"""
    out = {}
    for dev, path in dev_files(LOG_DIR, "stock_history", ".json"):
        for code, e in _read(path).items():
            if not isinstance(e, dict):
                continue
            m = out.setdefault(code, _EMPTY())
            for k in ("name", "market", "group"):
                if e.get(k):
                    m[k] = e[k]
            m["days"] = sorted(set(m["days"]) | set(e.get("days") or []))
            m["launches"] += e.get("launches", 0) or 0
            m["signals"] += [dict(s, _dev=dev) for s in (e.get("signals") or [])
                             if isinstance(s, dict) and cal.is_trading_date_str(s.get("date"))]   # 週末/休市日的假訊號不算
            m["notes"] += [n for n in (e.get("notes") or []) if isinstance(n, dict)]
    for m in out.values():
        m["signals"] = sorted(one_device(m["signals"], key=lambda s: s.get("date")),
                              key=lambda s: (s.get("date") or "", s.get("time") or ""))[-300:]
        m["notes"].sort(key=lambda n: n.get("date") or "")
    return out


def record_launch(code, name=None, market=None, group=None, today=None):
    """monitor 啟動時呼叫：記監控日（一天算一次）與啟動次數。回該股紀錄。"""
    today = today or dt.date.today().isoformat()
    with _lock:
        db = _load()
        e = db.setdefault(code, dict(_EMPTY(), name=name, market=market, group=group))
        if name: e["name"] = name
        if market: e["market"] = market
        if group: e["group"] = group
        if today not in e["days"]:
            e["days"].append(today)
            e["days"].sort()
        e["launches"] = e.get("launches", 0) + 1
        _save(db)
    return _merged().get(code, e)


def record_signal(code, rec):
    """訊號結案時呼叫：rec = {date,time,side,price,stop,t1,t2,verdict,fast_adverse,ret_5m,ret_10m,ret_30m,suspects,why}。"""
    with _lock:
        db = _load()
        e = db.setdefault(code, _EMPTY())
        key = (rec.get("date"), rec.get("time"), rec.get("side"))
        if any((s.get("date"), s.get("time"), s.get("side")) == key for s in e["signals"]):
            return
        e["signals"].append(rec)
        e["signals"] = e["signals"][-300:]
        _save(db)


def add_note(code, text):
    with _lock:
        db = _load()
        e = db.setdefault(code, _EMPTY())
        e["notes"].append({"date": dt.date.today().isoformat(), "text": text})
        _save(db)


def get(code):
    return _merged().get(code)


def summary(code, e=None):
    """給 model / 儀表板用的摘要。"""
    e = e or get(code)
    if not e:
        return None
    all_sig = e.get("signals") or []
    # 勝率只算永豐串流（或舊紀錄沒標來源）的訊號；MIS 10 秒快照模式的訊號時機不準，另外計數不進勝率
    sig = [s for s in all_sig if s.get("src") != "mis"]
    n_mis = len(all_sig) - len(sig)
    # 11/09 改判法（scoring=2：逆向 >3 tick 輸、順向 2 倍風險贏、60 分鐘看扣成本損益）；有新判法的紀錄就只算新的，不跟舊的「平」混
    rule = "new" if any(s.get("scoring") == 2 for s in sig) else "old"
    if rule == "new":
        sig = [s for s in sig if s.get("scoring") == 2]
    def side_stats(side):
        xs = [s for s in sig if s.get("side") == side]
        w = sum(1 for s in xs if s.get("verdict") == "win")
        l = sum(1 for s in xs if s.get("verdict") == "loss")
        fa = sum(1 for s in xs if s.get("fast_adverse"))
        nf = sum(1 for s in xs if s.get("verdict") == "nofill")
        nets = [s["net_pct"] for s in xs if s.get("net_pct") is not None]
        return {"n": len(xs), "win": w, "loss": l, "flat": len(xs) - w - l - nf, "nofill": nf, "fast_adverse": fa,
                "win_rate": (w / (w + l) * 100) if (w + l) else None, "avg_net": (sum(nets) / len(nets)) if nets else None}
    # 失敗原因排行（只數輸的）
    reasons = {}
    for s in sig:
        if s.get("verdict") == "loss" or s.get("fast_adverse"):
            for r in s.get("suspects") or []:
                reasons[r] = reasons.get(r, 0) + 1
    top = sorted(reasons.items(), key=lambda x: -x[1])[:5]
    return {"code": code, "name": e.get("name"), "group": e.get("group"), "days": len(e.get("days") or []),
            "first": (e.get("days") or [None])[0], "last": (e.get("days") or [None])[-1], "launches": e.get("launches", 0),
            "short": side_stats("short"), "long": side_stats("long"), "n_signals": len(sig),
            "n_mis": n_mis, "rule": rule, "recent": all_sig[-8:], "loss_reasons": top, "notes": (e.get("notes") or [])[-5:]}


def all_summary():
    db = _merged()
    out = [summary(c, e) for c, e in db.items()]
    out.sort(key=lambda s: (-s["days"], -s["n_signals"]))
    return out


# ------------------------------------------------------------ 有成交的個股（2026-12-11 使用者：「當天收盤就要把今天操作過的個股自動 commit 上去，供隔日選股用」）
# logs/trades.jsonl（持倉面板的實際交易）只留這台、不進 git。收盤後 sync_logs 先叫 export_traded() 產生公開版
# logs/traded_<裝置ID>.json：只有「哪天、哪幾檔有成交」，不帶價格、張數、方向、損益；跟其他資料一起 commit + push，
# 另一台 pull 下來，選股頁「昨天監控過」也標得出有成交的。
TRADED_STEM = "traded"
TRADED_KEEP_DAYS = 120


def traded_local():
    """這台持倉面板有成交的日子 → {日期: [代碼…]}。照 trades.jsonl 的順序重放，按「復原」撤掉的成交不算。"""
    stacks = {}
    try:
        with open(os.path.join(LOG_DIR, "trades.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                d, c, a = e.get("date"), str(e.get("code") or ""), e.get("action")
                if not (d and c and a):
                    continue
                st = stacks.setdefault((d, c), [])
                if a == "undo":
                    if st:
                        st.pop()
                else:
                    st.append(a)
    except OSError:
        pass
    out = {}
    for (d, c), st in stacks.items():
        if "fill" in st:
            out.setdefault(d, []).append(c)
    return {d: sorted(v) for d, v in sorted(out.items())}


def export_traded(today=None):
    """產生這台的公開版 logs/traded_<裝置ID>.json（只有日期和代碼，留最近 TRADED_KEEP_DAYS 天）；內容沒變就不寫。回 (路徑或 None, 天數)。"""
    days = traded_local()
    if not days:
        return None, 0
    cut = ((today or dt.date.today()) - dt.timedelta(days=TRADED_KEEP_DAYS)).isoformat()
    days = {d: v for d, v in days.items() if d >= cut}
    path = dev_path(LOG_DIR, TRADED_STEM, ".json")
    new = json.dumps({"days": days}, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == new:
                return path, len(days)
    except OSError:
        pass
    os.makedirs(LOG_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new)
    os.replace(tmp, path)
    return path, len(days)


def traded_on(day):
    """那天有成交的代碼：這台的 trades.jsonl ∪ 各台推上來的 traded_<裝置>.json。"""
    iso = day if isinstance(day, str) else day.isoformat()
    s = set(traded_local().get(iso, []))
    for _, p in dev_files(LOG_DIR, TRADED_STEM, ".json"):
        s |= {str(c) for c in ((_read(p).get("days") or {}).get(iso) or [])}
    return s


# monitor_YYYYMMDD_<裝置>.jsonl 每列開頭固定是 time、code、name、price（json.dumps 的順序），用 regex 掃，不整列解析（一天的檔可到 20 MB）
_ROW_RE = re.compile(r'\{"time": "(\d\d:\d\d)(?::\d\d)?", "code": "([0-9A-Z]{4,6})", "name": "((?:[^"\\]|\\.)*)", "price": (-?[0-9.]+|null)')
_CHG_RE = re.compile(r'"chg_pct": (-?[0-9.]+(?:[eE]-?\d+)?)')


def watched(day):
    """
    day 那天監控過的個股（各台合併）→ 下一個交易日選股頁的「昨天監控過」那一區（2026-12-07 使用者要求：當天當沖、監控過的放進隔天的選股清單）。
    - 名單：交戰紀錄裡那天有監控日的 + 那天 monitor 紀錄裡出現過的（兩邊聯集，各台合併）
    - last：那天 monitor 紀錄的最後一筆（時間、價、漲跌 %），沒有紀錄就 None
    - sig：那天的訊號數與勝敗（交戰紀錄）
    - traded：那天在持倉面板有成交（traded_on：這台的 logs/trades.jsonl ＋ 各台收盤後推上來的 logs/traded_<裝置>.json；
      只給 True/False，不帶價格張數）
    排序：有成交的在前，再依訊號數、監控天數。
    """
    iso = day if isinstance(day, str) else day.isoformat()
    db = _merged()
    codes = [c for c, e in db.items() if iso in (e.get("days") or [])]
    last = {}
    for _, path in dev_files(LOG_DIR, "monitor_" + iso.replace("-", ""), ".jsonl"):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = _ROW_RE.match(line)
                    if not m:
                        continue
                    t, c, name, px = m.groups()
                    if c not in codes:
                        codes.append(c)
                    if px == "null" or (c in last and last[c]["time"] >= t):
                        continue
                    ch = _CHG_RE.search(line)
                    last[c] = {"time": t, "price": float(px), "chg": round(float(ch.group(1)), 2) if ch else None, "name": name}
        except OSError:
            continue
    traded = traded_on(iso)
    for c in sorted(traded):          # 有成交、但那天的 monitor 紀錄還沒同步過來的，也放進名單
        if c not in codes:
            codes.append(c)
    out = []
    for c in codes:
        e = db.get(c) or _EMPTY()
        sig = [s for s in (e.get("signals") or []) if s.get("date") == iso]
        days = e.get("days") or []
        lt = last.get(c)
        out.append({"code": c, "name": e.get("name") or (lt or {}).get("name") or "", "market": e.get("market"),
                    "days": len(days), "first": days[0] if days else None, "traded": c in traded,
                    "sig": {"n": len(sig), "win": sum(1 for s in sig if s.get("verdict") == "win"),
                            "loss": sum(1 for s in sig if s.get("verdict") == "loss"),
                            "short": sum(1 for s in sig if s.get("side") == "short"), "long": sum(1 for s in sig if s.get("side") == "long")},
                    "last": {k: v for k, v in lt.items() if k != "name"} if lt else None})
    out.sort(key=lambda r: (not r["traded"], -r["sig"]["n"], -r["days"]))
    return {"date": iso, "list": out}
