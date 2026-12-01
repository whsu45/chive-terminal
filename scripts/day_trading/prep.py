"""
盤前資料（每天一次，結果快取）：
日K技術面、三大法人 3 日、融資融券/借券、分點（隔日沖庫存、外資主力）、處置/注意、
大盤前日與夜盤/美股、族群成員。monitor.py 啟動時自動呼叫；也可單獨執行：
    python3 prep.py 3042 [--peers 2484,8081] [--refresh]
"""
import sys
import json
import os
import argparse
import time
import datetime as dt

from config import CACHE_DIR, load_groups, find_groups_for, dev_path, dev_files
import http_client as http
import tw_calendar as cal
import src_mis, src_twse, src_tpex, src_moneydj, src_yahoo, src_taifex
import indicators as I
import winners
import daytraders
import src_warrants as W
import theme_screener


def _safe(fn, default=None, label=""):
    try:
        return fn()
    except Exception as e:
        print(f"  [warn] {label or getattr(fn, '__name__', '')}: {str(e)[:120]}")
        return default


def resolve_peers(code, peers_arg=None):
    groups = load_groups()
    if peers_arg:
        peers = [p.strip() for p in peers_arg.split(",") if p.strip()]
        gname = "自訂"
    else:
        gs = find_groups_for(code, groups)
        gname = gs[0] if gs else None
        peers = [c for c in groups.get(gname, []) if c != code] if gname else []
    return gname, peers


def markets_for(codes):
    """一次用 MIS 判定上市/上櫃並拿名稱。"""
    ex = []
    for c in codes:
        ex += [f"tse_{c}.tw", f"otc_{c}.tw"]
    out = {}
    global _MIS_ERR
    _MIS_ERR = None
    for i in range(0, len(ex), 40):
        try:
            q = src_mis.fetch(ex[i:i + 40])
        except Exception as e:
            _MIS_ERR = str(e)
            print(f"  [warn] mis: {_MIS_ERR}")
            q = {}
        for c, v in q.items():
            out[c] = {"ex": v["ex"], "name": v["name"], "y": v["y"]}
    missing = [c for c in codes if c not in out]
    if missing:
        # 備援：MIS 沒給的，用前一交易日的證交所 / 櫃買收盤檔判定市場、名稱、昨收（盤前資料只需要這三個）
        try:
            prev = cal.prev_trading_day(cal.today_tw())
            tw = _safe(lambda: src_twse.all_quotes(prev), {}, "twse 收盤檔")
            tp = _safe(lambda: src_tpex.daily_quotes(prev), {}, "tpex 收盤檔")
            for c in missing:
                if c in tw and tw[c].get("c"):
                    out[c] = {"ex": "tse", "name": tw[c]["name"], "y": tw[c]["c"]}
                elif c in tp and tp[c].get("c"):
                    out[c] = {"ex": "otc", "name": tp[c]["name"], "y": tp[c]["c"]}
            got = [c for c in missing if c in out]
            if got:
                print(f"  [prep] MIS 沒給 {','.join(got)}，改用 {prev} 收盤檔判定上市櫃與昨收")
        except Exception as e:
            print(f"  [warn] 收盤檔備援失敗：{str(e)[:100]}")
    return out


_MIS_ERR = None


def _hist_fallback(code, is_tse, today, prev, have):
    """
    日 K 兩個來源（證交所 / 櫃買、Yahoo）都不夠時的備援。2026-12-01 證交所擋連線、Yahoo 回 429，6 檔整天沒有日 K
    （沒有昨高低、均線、ATR，模型價位和 15 分 K 圖的昨高低都空白）。依序併，同一天以先拿到的為準：
      1. 之前的盤前快取 hist_tail（官方日 K，最多 30 天，到那份快取的前一交易日）
      2. 證交所 openapi 全市場日成交（不同主機，www 被擋時照常；只有最近一天，只用來補前一交易日；只有上市）
      3. 永豐前幾天 15 分 K 的快取（src_shioaji.prior_bars 存的 .cache/k15_<代碼>_<日期>.json，不連線）湊成日 K
    回 (rows 舊到新, 說明 dict)；什麼都沒有回 (have, None)。
    """
    import glob
    import re
    rows = {r["date"]: r for r in have if r.get("date") and r.get("c")}
    used = []
    t_iso, p_iso = today.isoformat(), prev.isoformat()
    # 1) 之前的盤前快取（這台和別台推上來的），挑資料最新的那份
    best = []
    for path in glob.glob(os.path.join(CACHE_DIR, f"daily_{code}_*.json")):
        m = re.match(rf"daily_{re.escape(code)}_(\d{{4}}-\d{{2}}-\d{{2}})", os.path.basename(path))
        if not m or m.group(1) >= t_iso:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                ht = json.load(f).get("hist_tail") or []
        except (OSError, ValueError):
            continue
        if ht and ht[-1].get("date") and (not best or ht[-1]["date"] > best[-1]["date"]):
            best = ht
    n = 0
    for r in best:
        if r.get("date") and r["date"] < t_iso and r.get("c") and r["date"] not in rows:
            rows[r["date"]] = {k: r.get(k) for k in ("date", "o", "h", "l", "c", "v")}
            n += 1
    if n:
        used.append(f"之前的盤前快取 {n} 天")
    # 2) 證交所 openapi：只補前一交易日（官方日成交，比 15 分 K 湊的準，所以排在前面）
    if is_tse and p_iso not in rows:
        q = _safe(lambda: src_twse.stock_day_all().get(code), None, "openapi 日成交")
        if q and q.get("date") == p_iso:
            rows[p_iso] = {k: q.get(k) for k in ("date", "o", "h", "l", "c", "v")}
            used.append("證交所 openapi 補前一交易日")
    # 3) 永豐 15 分 K 快取：今天的（重開時已有）或最近一份
    k15 = sorted(p for p in glob.glob(os.path.join(CACHE_DIR, f"k15_{code}_*.json"))
                 if re.search(r"_(\d{8})\.json$", p) and re.search(r"_(\d{8})\.json$", p).group(1) <= today.strftime("%Y%m%d"))
    if k15:
        try:
            with open(k15[-1], encoding="utf-8") as f:
                bars = json.load(f)
        except (OSError, ValueError):
            bars = []
        days = {}
        for b in sorted(bars, key=lambda b: (b.get("d", ""), b.get("t", ""))):
            d = b.get("d")
            if not d or d >= t_iso or None in (b.get("o"), b.get("h"), b.get("l"), b.get("c")):
                continue
            x = days.get(d)
            if x is None:
                days[d] = {"date": d, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": int(b.get("v") or 0)}
            else:
                x["h"], x["l"], x["c"], x["v"] = max(x["h"], b["h"]), min(x["l"], b["l"]), b["c"], x["v"] + int(b.get("v") or 0)
        n = 0
        for d, r in days.items():
            if d not in rows:
                rows[d] = r
                n += 1
        if n:
            used.append(f"永豐 15 分 K 湊 {n} 天")
    if not used:
        return have, None
    out = sorted(rows.values(), key=lambda r: r["date"])
    # 最近 30 根之間缺哪些交易日（均線、ATR 會偏），最後一根是不是前一交易日（不是的話昨收、漲跌停不能用它）
    missing = []
    if out:
        cur = dt.date.fromisoformat(out[-30:][0]["date"])
        while cur <= prev:
            if cal.is_trading_day(cur) and cur.isoformat() not in rows:
                missing.append(cur.isoformat())
            cur += dt.timedelta(days=1)
    return out, {"used": used, "missing": missing, "last": out[-1]["date"] if out else None}



PREP_VERSION = 9  # 快取結構版本：欄位有增減就 +1，舊快取會自動重建


def _complete(d):
    """盤前快取有沒有缺東西：日 K 是空的、日 K 是備援湊的、法人有抓不到的天，或舊版把抓不到的法人寫成全 0（2026-12-01 以前）。"""
    if not d.get("hist_tail") or (d.get("tech") or {}).get("hist_fallback") or d.get("insti_missing"):
        return False
    ins = [v for v in (d.get("insti") or {}).values()]
    if "insti_missing" not in d and ins and all(v and not any(v.values()) for v in ins):
        return False
    return True


def build(code, peers_arg=None, refresh=False):
    today = cal.today_tw()
    prev = cal.prev_trading_day(today)
    stem = f"daily_{code}_{today.isoformat()}"
    cache = dev_path(CACHE_DIR, stem, ".json")   # 寫這台自己的檔，兩台同一天都建盤前資料時 git 不會撞
    if not refresh:
        # 先用這台的，再用別台已推上來的（同一天的盤前資料內容一樣，省得重抓）。
        # 缺日 K 或法人的（證交所擋連線那次建的）不算數：超過 10 分鐘就重建一次（被擋的話 http_client 會直接跳過，不會一直撞）
        partial = None
        for _, path in sorted(dev_files(CACHE_DIR, stem, ".json"), key=lambda x: x[1] != cache):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                continue
            if d.get("version") == PREP_VERSION and ((not peers_arg) or d.get("peers_arg") == peers_arg):
                if _complete(d):
                    return d
                if partial is None and time.time() - os.path.getmtime(path) < http.BLOCK_SECS:
                    partial = d
        if partial is not None:
            return partial

    print(f"[prep] 建立 {code} 盤前資料（前一交易日 {prev}）...")
    gname, peers = resolve_peers(code, peers_arg)
    mk = markets_for([code] + peers)
    if code not in mk:
        if _MIS_ERR:
            raise SystemExit(f"連不上證交所 MIS，不是代碼錯：{_MIS_ERR}")
        raise SystemExit(f"MIS 查不到 {code}，請確認代碼。")
    market = mk[code]["ex"]
    name = mk[code]["name"]
    is_tse = market == "tse"

    # --- 日K / 技術面 ---
    hist = _safe(lambda: (src_twse.daily_history if is_tse else src_tpex.daily_history)(code, 5), [], "日K")
    hist = [r for r in hist if r["date"] < today.isoformat()]
    if len(hist) < 30:
        yh = _safe(lambda: src_yahoo.tw_daily(code, market), [], "yahoo日K")
        if len(yh) > len(hist):
            hist = yh
    hist_fb = None
    if len(hist) < 30 or hist[-1]["date"] < prev.isoformat():
        hist, hist_fb = _hist_fallback(code, is_tse, today, prev, hist)
        if hist_fb:
            print(f"  [prep] {code} 日 K 用備援湊：{'、'.join(hist_fb['used'])}，共 {len(hist)} 天到 {hist_fb['last']}"
                  + (f"；缺 {'、'.join(d[5:] for d in hist_fb['missing'])}" if hist_fb["missing"] else ""))
    tech = I.daily_snapshot(hist)
    if hist_fb:
        tech["hist_fallback"] = hist_fb
    # 日 K 最後一根不是前一交易日（備援也沒補到）：昨收、漲跌停改用 MIS 的官方參考價，不能用舊的那根收盤
    stale = bool(hist) and hist[-1]["date"] < prev.isoformat()
    prev_close = (mk[code]["y"] if stale else tech.get("close")) or mk[code]["y"]
    up, dn = I.limits(prev_close) if prev_close else (None, None)

    # --- 當沖適合度（權值股 / 振幅 / 股本）：只提醒，不進分數 ---
    fit = _safe(lambda: theme_screener.fit_for(code, hist), None, "當沖適合度")

    # --- 法人 3 日 ---
    # 整張表抓不到（證交所擋連線、還沒公布）記 None，不能當成 0：2026-12-01 證交所被擋，畫面顯示「外資 +0 投信 +0」像是法人沒買賣。
    # 表有抓到、只是這檔不在表上，才是法人真的沒買賣（0）。insti_sum 只加抓到的那幾天，insti_missing 記缺哪幾天。
    days3 = cal.last_n_trading_days(today, 3)
    insti, insti_missing = {}, []
    for d in days3:
        tbl = _safe(lambda d=d: (src_twse.t86 if is_tse else src_tpex.insti)(d), {}, f"法人 {d}")
        if tbl:
            insti[d.isoformat()] = tbl.get(code, {"foreign": 0, "trust": 0, "dealer": 0, "total": 0})
        else:
            insti[d.isoformat()] = None
            insti_missing.append(d.isoformat())
    got = [v for v in insti.values() if v]
    insti_sum = {k: sum(v.get(k, 0) for v in got) for k in ("foreign", "trust", "dealer", "total")} if got else None

    # --- 弱勢股篩選（theme_screener.short_conditions，跟每晚清單同一套）：前一交易日收盤是否五條件全中 + 大盤是否偏弱 ---
    weak = None
    try:
        tx = src_twse.taiex_history(today, months=3)
        closes = [r["c"] for r in hist if r.get("c")]
        if hist and tx and tx[-1][0] == hist[-1]["date"]:
            last = insti.get(hist[-1]["date"]) or {}
            weak = theme_screener.short_conditions(closes, [c for _, c in tx], last.get("foreign"), last.get("trust"))
    except Exception as e:
        print(f"  [warn] 弱勢股篩選: {str(e)[:120]}")

    # --- 信用 / 借券 ---
    margin = _safe(lambda: (src_twse.margin if is_tse else src_tpex.margin)(prev).get(code), None, "融資融券")
    sbl = _safe(lambda: src_twse.sbl(prev).get(code), None, "借券") if is_tse else None

    # --- 分點 ---
    vol_prev = tech.get("vol") or 0
    # 隔日沖分點名單先補到最新（每天第一次才會連線；失敗就用現有的名單）
    _safe(lambda: daytraders.update(today, max_days=3), 0, "隔日沖名單")
    br1 = _safe(lambda: src_moneydj.broker_summary(code), None, "分點(昨)")
    br4 = _safe(lambda: src_moneydj.broker_summary_range(code, cal.prev_trading_day(today, 4), prev), None, "分點(4日)")
    brokers = {
        "day": src_moneydj.classify(br1, vol_prev) if br1 else None,
        "day_date": br1.get("date") if br1 else None,
        "range4": src_moneydj.classify(br4, sum(r["v"] for r in hist[-4:]) or None) if br4 else None,
        # 昨天買進的隔日沖分點明細（儀表板「隔日沖分點」卡與啟動摘要用）
        "daytraders": _safe(lambda: daytraders.for_stock(br1, vol_prev), None, "隔日沖分點") if br1 else None,
    }

    # --- 常勝主力（近 20 日分點勝率）---
    win = None
    try:
        bd = winners.broker_daily_history(code, 20, today)
        sc = winners.score_branches(hist, bd)
        win = winners.summarize(sc, prev.isoformat(), vol_prev)
        if brokers.get("daytraders"):
            daytraders.add_local_habit(brokers["daytraders"], bd, {r["date"]: r["v"] for r in hist})
    except Exception as e:
        print(f"  [warn] 常勝主力: {str(e)[:120]}")

    # --- 權證：前日認購/認售成交、發行商避險、權證清單（供盤中彙總）---
    warr = None
    try:
        wd = W.warrants_for(code, name, market, prev)
        wsum = W.summarize(wd)
        wsum["hedge_net"] = W.hedge_net(prev, code, market)
        wsum["hedge_pct"] = wsum["hedge_net"] / vol_prev * 100 if vol_prev else None
        wsum["call_amt_5d"] = None
        wsum["put_amt_5d"] = None
        amts, pamts = [], []
        for dd in cal.last_n_trading_days(prev, 5):
            try:
                s5 = W.summarize(W.warrants_for(code, name, market, dd))
                amts.append(s5["call_amt"]); pamts.append(s5["put_amt"])
            except Exception:
                pass
        if amts:
            wsum["call_amt_5d"] = sum(amts) / len(amts)
            wsum["call_surge"] = wsum["call_amt"] / wsum["call_amt_5d"] if wsum["call_amt_5d"] else None
            # 認售也記 5 日均（2026-12-01：三線交叉警示對照使用者的做空挑法「前一天權證做空」）
            wsum["put_amt_5d"] = sum(pamts) / len(pamts)
            wsum["put_surge"] = wsum["put_amt"] / wsum["put_amt_5d"] if wsum["put_amt_5d"] else None
        wsum["list"] = [{k: w[k] for k in ("code", "name", "right", "ex")} for w in wd["call"] + wd["put"]]
        warr = wsum
    except Exception as e:
        print(f"  [warn] 權證: {str(e)[:120]}")

    # --- 處置 / 注意 ---
    flags = []
    if is_tse:
        pun, soon = _safe(lambda: src_twse.punish_on(today), ({}, {}), "處置")       # 只算今天真的在處置期間內的
        if code in pun:
            flags.append(f"處置股 {pun[code]}")
        elif code in soon:
            flags.append(f"即將處置（{soon[code]} 起分盤撮合，今天還不是）")
        if code in _safe(lambda: src_twse.notice(prev), set(), "注意"):
            flags.append("注意股(前日)")
    else:
        disp, soon = _safe(lambda: src_tpex.disposal_on(today), ({}, {}), "處置")
        if code in disp:
            flags.append(f"處置股 {disp[code]}")
        elif code in soon:
            flags.append(f"即將處置（{soon[code]} 起分盤撮合，今天還不是）")
        if code in _safe(src_tpex.attention, set(), "注意"):
            flags.append("注意股")

    # --- 大盤 / 夜盤 / 美股 ---
    mkt = {}
    mkt["prev_date"] = prev.isoformat()
    mkt["breadth"] = _safe(lambda: src_twse.market_breadth(prev), {}, "漲跌家數")
    bfi = _safe(lambda: src_twse.bfi82u(prev), {}, "法人金額")
    mkt["foreign_amt_b"] = round(sum(v for k, v in bfi.items() if k.startswith("外資及陸資")) / 1e8, 1) if bfi else None
    mkt["trust_amt_b"] = round(sum(v for k, v in bfi.items() if "投信" in k) / 1e8, 1) if bfi else None
    mkt["tx_night"] = _safe(lambda: src_taifex.tx_session(today, night=True), None, "夜盤")
    mkt["tx_day_prev"] = _safe(lambda: src_taifex.tx_session(prev, night=False), None, "日盤")
    mkt["foreign_oi"] = _safe(lambda: src_taifex.foreign_tx_oi(prev), None, "外資OI")
    # 美股：Yahoo 常回 429（11/02–11/10 的 31 份快取只有 3 份抓到），缺的用期交所美國指數期貨夜盤補（官方來源，src=taifex）
    us = _safe(src_yahoo.us_overnight, {}, "美股") or {}
    if "SOX" not in us or "SPX" not in us:
        fut = _safe(lambda: src_taifex.us_futures_night(today), {}, "美股期貨夜盤") or {}
        for k, v in fut.items():
            us.setdefault(k, v)
    mkt["us"] = us

    # --- 族群成員前日資料 ---
    peer_info = {}
    all_tse = _safe(lambda: src_twse.all_quotes(prev), {}, "上市收盤")
    all_otc = _safe(lambda: src_tpex.daily_quotes(prev), {}, "上櫃收盤")
    for p in peers:
        if p not in mk:
            continue
        src = all_tse if mk[p]["ex"] == "tse" else all_otc
        peer_info[p] = {"name": mk[p]["name"], "ex": mk[p]["ex"], "y": mk[p]["y"],
                        "prev_chg_pct": (src.get(p) or {}).get("chg_pct"), "prev_vol": (src.get(p) or {}).get("v")}

    if hist_fb:
        flags = list(flags or []) + [
            "日 K 抓不到，用備援湊（" + "、".join(hist_fb["used"]) + "）"
            + (f"：缺 {'、'.join(d[5:] for d in hist_fb['missing'])}，均線、ATR 只供參考" if hist_fb["missing"] else "")
            + (f"；最後一根是 {hist_fb['last']}，不是前一交易日，昨高低是舊的" if stale else "")]
    elif not hist:
        flags = list(flags or []) + ["日 K 抓不到（證交所 / 櫃買、Yahoo 都沒回）：沒有昨高低、均線、ATR"]
    out = {
        "version": PREP_VERSION,
        "code": code, "name": name, "market": market, "date": today.isoformat(), "prev_date": prev.isoformat(),
        "group": gname, "peers": peers, "peers_arg": peers_arg, "peer_info": peer_info,
        "tech": tech, "hist_tail": hist[-30:], "limit_up": up, "limit_down": dn,
        "insti": insti, "insti_sum": insti_sum, "insti_missing": insti_missing, "weak_screen": weak, "margin": margin, "sbl": sbl, "brokers": brokers, "winners": win, "warrants": warr, "flags": flags,
        "market_ctx": mkt, "fit": fit,
    }
    if fit:
        if fit.get("heavy"):
            out["flags"] = list(out["flags"] or []) + [f"權值股（市值第 {fit['mcap_rank']} 名）：程式單多、盤口籌碼不好判讀"]
        if fit.get("amp5") is not None and fit["amp5"] < theme_screener.FIT_AMP:
            out["flags"] = list(out["flags"] or []) + [f"近 5 日平均振幅只有 {fit['amp5']:.1f}%（來回成本的 {fit['amp_x_cost']:.0f} 倍），當沖空間小"]
    with open(cache, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    print(f"[prep] 完成，快取 {cache}")
    return out


def describe(d):
    """盤前資料的文字摘要（monitor 啟動時印一次）。"""
    t = d["tech"]; L = []
    L.append(f"=== {d['code']} {d['name']} ({'上市' if d['market']=='tse' else '上櫃'})  族群：{d['group'] or '未定義'}  同族群：{','.join(d['peers']) or '-'}")
    if d["flags"]:
        L.append("  !! " + "；".join(d["flags"]))
    if t:
        L.append(f"  前日 {t['date']} 收 {t['close']} ({t.get('chg_pct') or 0:+.2f}%)  量 {t['vol']} 張 (5日均 {t['vol_ma5'] and round(t['vol_ma5'])})  連{'漲' if t['streak']>0 else '跌'} {abs(t['streak'])} 天")
        L.append(f"  MA5 {t['ma5'] and round(t['ma5'],2)}  MA10 {t['ma10'] and round(t['ma10'],2)}  MA20 {t['ma20'] and round(t['ma20'],2)}  MA60 {t['ma60'] and round(t['ma60'],2)}  BB {t['bb_dn'] and round(t['bb_dn'],1)}~{t['bb_up'] and round(t['bb_up'],1)}  ATR {t['atr14'] and round(t['atr14'],2)} ({t['atr_pct'] and round(t['atr_pct'],1)}%)  RSI {t['rsi14'] and round(t['rsi14'],1)}")
        L.append(f"  今日漲停 {d['limit_up']} / 跌停 {d['limit_down']}  20日高低 {t['high20']}/{t['low20']}  昨日高低 {t.get('high')}/{t.get('low')}（前一日 {t['prev_high']}/{t['prev_low']}）")
    if d.get("fit") and d["fit"].get("tags"):
        mark = {"ok": "✓", "no": "✗", "warn": "⚠", "info": "·"}
        L.append("  當沖適合度：" + "；".join(f"{mark.get(k, '·')} {t}" for k, t in d["fit"]["tags"]))
    s, miss = d.get("insti_sum"), d.get("insti_missing") or []
    days = " ".join(f"{k[5:]}:外{v['foreign']:+}/投{v['trust']:+}" if v else f"{k[5:]}:抓不到" for k, v in (d.get("insti") or {}).items())
    if not s:
        L.append(f"  法人3日：抓不到（證交所 / 櫃買沒回資料，不是法人沒買賣）  | 逐日 {days}")
    else:
        L.append(f"  法人{'3' if not miss else 3 - len(miss)}日：外資 {s['foreign']:+} 投信 {s['trust']:+} 自營 {s['dealer']:+} 張"
                 + (f"（{'、'.join(k[5:] for k in miss)} 抓不到，沒算進去）" if miss else "") + f"  | 逐日 {days}")
    m = d["margin"]
    if m:
        ratio = (m["short_now"] / m["fin_now"] * 100) if m["fin_now"] else 0
        L.append(f"  融資 {m['fin_now']} ({m['fin_chg']:+})  融券 {m['short_now']} ({m['short_chg']:+})  券資比 {ratio:.1f}%")
    if d["sbl"]:
        L.append(f"  借券賣出 {d['sbl']['sbl_sell']} 還券 {d['sbl']['sbl_return']} 餘額 {d['sbl']['sbl_bal']} 張")
    b = d["brokers"]
    if b.get("day"):
        bd = b["day"]
        L.append(f"  分點({b['day_date']})：外資淨 {bd['foreign_net']:+}  前五買 {bd['top5_buy']} / 前五賣 {bd['top5_sell']}")
        L.append("    買：" + "  ".join(f"{r['broker']} {r['net']:+}" for r in bd["top_buyers"]))
        L.append("    賣：" + "  ".join(f"{r['broker']} {r['net']:+}" for r in bd["top_sellers"]))
        if b.get("daytraders"):
            L.append(daytraders.describe_stock(b["daytraders"]))
        else:
            L.append(f"  隔日沖分點買 {bd['daytrade_buy']} 張 ({bd.get('daytrade_buy_pct', 0):.1f}% 量) {','.join(bd['daytrade_names']) or ''}")
    if b.get("range4"):
        r4 = b["range4"]
        L.append(f"  4日分點：外資淨 {r4['foreign_net']:+}  隔日沖淨 {r4['daytrade_net']:+}  主買 " + "  ".join(f"{r['broker']} {r['net']:+}" for r in r4["top_buyers"][:3]) + "  主賣 " + "  ".join(f"{r['broker']} {r['net']:+}" for r in r4["top_sellers"][:3]))
    if d.get("winners"):
        L.append(winners.describe(d["winners"]))
    w = d.get("warrants")
    if w and (w["n_call"] or w["n_put"]):
        L.append(f"  權證(前日)：認購 {w['call_vol']} 張 / 認售 {w['put_vol']} 張（{w['n_call_active']}/{w['n_call']} 檔認購有量）  認購金額 {w['call_amt']/1e4:.0f} 萬"
                 + (f"（= 5日均 ×{w['call_surge']:.1f}）" if w.get('call_surge') else "")
                 + f"  發行商避險 {w['hedge_net']:+} 張 ({(w['hedge_pct'] or 0):+.1f}% 量)")
    elif w is not None:
        hn = w.get("hedge_net") or 0
        L.append("  權證：此標的無權證" + (f"；自營商避險欄 {hn:+} 張 ({(w.get('hedge_pct') or 0):+.1f}% 量) 非權證避險，多為可轉債套利或其他避險" if abs(w.get("hedge_pct") or 0) >= 2 else ""))
    mc = d["market_ctx"]
    tx = mc.get("tx_night")
    us = mc.get("us", {})
    br, oi = mc.get("breadth") or {}, (mc.get("foreign_oi") or {}).get("net_oi")
    na = lambda v, fmt="{}": "抓不到" if v is None else fmt.format(v)
    L.append(f"  大盤前日：漲 {na(br.get('up'))} / 跌 {na(br.get('down'))}  外資 {na(mc.get('foreign_amt_b'), '{:+} 億')}"
             f"  投信 {na(mc.get('trust_amt_b'), '{:+} 億')}  外資期貨淨OI {na(oi)}")
    if tx:
        L.append(f"  台指夜盤({tx.get('title')})：{tx['c']} ({tx['chg']:+} / {tx['chg_pct']:+.2f}%)  美股：" + "  ".join(f"{v.get('label') or k} {v['pct']:+.2f}%" for k, v in us.items())
                 + ("（期交所美國指數期貨夜盤）" if any(v.get("src") == "taifex" for v in us.values()) else ""))
    return "\n".join(L)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--peers", default=None)
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    d = build(a.code, a.peers, a.refresh)
    print(describe(d))
