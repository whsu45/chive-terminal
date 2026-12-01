#!/usr/bin/env python3
"""
15 分 K 週期濾網與當沖參考指標（2026-11-30 使用者整理的觀念）。全部只當參考：不擋訊號、不進分數，
每個訊號記一份 sig["tf15"]（signal_outcomes 也有），累積後再分組驗證；回測結果見 README「15 分 K」段。

  1. 週期濾網：15 分 K 定方向，5 分 K 找點位。15 分 K「底底高、頭頭高」或 5/10/20 MA 多頭排列且都向上 → 只做多或觀望；
     反過來只做空或觀望；兩邊都不是 = 盤整（均線交叉容易被雙巴）。開盤前看日 K：昨收、昨高、昨低、月線、季線。
  2. 均價線（VWAP = 今天累積成交金額 ÷ 累積成交量）：站穩之上偏多；跌破、而且反彈過不去，才是空方取得優勢。
  3. 切線（5 分 K）：盤中兩個反彈高點連成下降切線，帶量紅 K 突破 = 空單停損；兩個回檔低點連成上升切線，跌破 = 多單減碼或停損。
  4. 量能（15 分 K）：突破時這根的量要大於前 5、10 根的均量，沒量都是假的。
  5. 昨高／昨低與跳空：開在昨高之上 = 強，只順勢低接不亂空，跌破開盤價且量縮反彈無力才轉弱；開在昨低之下對稱。
  6. 布林（15 分 K，20MA ± 2σ）：壓縮後帶量開口突破是起動；衝出上軌太遠（乖離大）不追，等拉回中軌。
  7. 三線交叉（2026-12-01 加）：5/10/20 MA 變成空頭排列（紫線在最上面）= 死亡交叉、變成多頭排列（紫線在最下面）= 黃金交叉。
     回測沒有優勢，只顯示 + 記錄（cross_state）。

資料：前幾個交易日的 15 分 K 由 src_shioaji.prior_bars 一次 kbars 查詢拿到（開盤前不算額度）；今天的用盤中 1 分 K 湊。
只有 MIS（沒有永豐帳號）時只有今天的 15 分 K，20MA 要等 20 根，方向判斷寫「資料不足」。
大盤（加權 t00、櫃買 o00，2026-12-01 加）也用同一套：量換成成交金額（億元，unit="億"），指數沒有均價線（金額欄給 0 → vwap = None）。
"""
import statistics

TF = 15
MIN_BARS = 20           # 方向判斷至少要幾根 15 分 K（20MA）
SWING_K = 2             # 轉折點：左右各 2 根
KEEP = 60               # 給儀表板畫的 15 分 K 根數（約 3 天多）


def _m(t):
    hh, mm = str(t).split(":")[:2]
    return (int(hh) - 9) * 60 + int(mm)


def _n(v):
    """價位 / 指數點數的文字：最多兩位小數、去掉尾巴的 0（62.0 → 62、41838.19 → 41838.19；:g 會把指數截成 41838.2）。"""
    return f"{float(v):.2f}".rstrip("0").rstrip(".")


def _lab(m):
    return f"{9 + m // 60:02d}:{m % 60:02d}"


def agg(series, tf, day=""):
    """盤中 1 分 K [[HH:MM, o, h, l, c, v, amt]] → tf 分 K [{d, t, m0, m1, o, h, l, c, v, a}]。
    13:30 收盤那筆、和收盤後 15 分鐘內的（指數的收盤值 13:33 左右才出來，收盤集合競價的量也在那筆）併進最後一根。"""
    out = []
    last_b = (269) // tf
    for row in series or []:
        try:
            m = _m(row[0])
            o, h, l, c = (float(x) for x in row[1:5])
        except (TypeError, ValueError, IndexError):
            continue
        if not 0 <= m <= 285:
            continue
        v = float(row[5] or 0) if len(row) > 5 else 0.0
        a = float(row[6] or 0) if len(row) > 6 else 0.0
        b = min(m // tf, last_b)
        if out and out[-1]["_b"] == b:
            x = out[-1]
            x["h"], x["l"], x["c"], x["v"], x["a"] = max(x["h"], h), min(x["l"], l), c, x["v"] + v, x["a"] + a
        else:
            out.append({"_b": b, "d": day, "t": _lab(b * tf), "m0": b * tf, "m1": min(270, (b + 1) * tf), "o": o, "h": h, "l": l, "c": c, "v": v, "a": a})
    for x in out:
        x.pop("_b", None)
    return out


def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def swings(bars, k=SWING_K):
    """確認過的轉折點（右邊也已經走完 k 根）→ (高點 [(i, 價)], 低點 [(i, 價)])。左邊 ≥、右邊 >，同價只算第一個。"""
    hs, ls = [], []
    for i in range(k, len(bars) - k):
        h, l = bars[i]["h"], bars[i]["l"]
        if all(h >= bars[j]["h"] for j in range(i - k, i)) and all(h > bars[j]["h"] for j in range(i + 1, i + k + 1)):
            hs.append((i, h))
        if all(l <= bars[j]["l"] for j in range(i - k, i)) and all(l < bars[j]["l"] for j in range(i + 1, i + k + 1)):
            ls.append((i, l))
    return hs, ls


def direction(done):
    """走完的 15 分 K → {dir: up / down / flat / na, why, allow, ma, rising, struct}。跟回測（scratchpad tf15_bt）同一個定義。"""
    out = {"dir": "na", "why": [], "allow": "", "ma": {}, "rising": {}, "struct": None, "n": len(done)}
    closes = [b["c"] for b in done]
    for n in (5, 10, 20):
        now, prev = sma(closes, n), sma(closes[:-1], n)
        out["ma"][n] = now
        out["rising"][n] = (now > prev) if (now is not None and prev is not None) else None
    if len(done) < MIN_BARS:
        out["why"] = [f"15 分 K 只有 {len(done)} 根（要 {MIN_BARS} 根）：前幾天的 15 分 K 沒抓到，方向先不判斷"]
        return out
    ma, r = out["ma"], out["rising"]
    bull = ma[5] > ma[10] > ma[20] and r[5] and r[10] and r[20]
    bear = ma[5] < ma[10] < ma[20] and r[5] is False and r[10] is False and r[20] is False
    hs, ls = swings(done)
    st = None
    if len(hs) >= 2 and len(ls) >= 2:
        if hs[-1][1] > hs[-2][1] and ls[-1][1] > ls[-2][1]:
            st = "up"
        elif hs[-1][1] < hs[-2][1] and ls[-1][1] < ls[-2][1]:
            st = "down"
        else:
            st = "mixed"
    out["struct"] = st
    up, dn = (st == "up" or bull), (st == "down" or bear)
    why = []
    if st == "up":
        why.append("底底高、頭頭高")
    elif st == "down":
        why.append("頭頭低、底底低")
    if bull:
        why.append("5/10/20 MA 多頭排列、都向上")
    elif bear:
        why.append("5/10/20 MA 空頭排列、都向下")
    if up and not dn:
        out.update(dir="up", allow="只做多或觀望（不放空）")
    elif dn and not up:
        out.update(dir="down", allow="只做空或觀望（不接多）")
    else:
        out.update(dir="flat", allow="盤整：均線交叉容易雙巴，等方向出來")
        if up and dn:
            why = ["結構和均線方向相反（" + "、".join(why) + "）"]
        elif not why:
            why = ["高低點沒有一致墊高或降低、均線沒有排列"]
    out["why"] = why
    return out


def _day_label(b):
    return "今天" if b.get("d") == "today" else str(b.get("d"))[5:].replace("-", "/")


def cross_state(done):
    """
    三線交叉（2026-12-01 使用者從群組帶來的看法）：15 分 K 的 5 / 10 / 20 MA，
    MA5 > MA10 > MA20（紫線在最下面）= 多頭排列，從別的狀態變成這樣的那根 = 黃金交叉（做多）；
    MA5 < MA10 < MA20（紫線在最上面）= 空頭排列，變成這樣的那根 = 死亡交叉（做空）。
    只看走完的 15 分 K、均線跨日連續算（跟看盤軟體一樣）。只當參考：回測 120 檔 × 515 天，當沖和波段扣成本後都是負的，
    跟隨便挑時間進場差不多（README「三線交叉」段）。回 {arr: 1 / -1 / 0 / None, last, marks, text}。
    """
    closes = [b["c"] for b in done]
    arr = []
    for i in range(len(closes)):
        if i < 19:
            arr.append(None)
            continue
        m5, m10, m20 = sum(closes[i - 4:i + 1]) / 5, sum(closes[i - 9:i + 1]) / 10, sum(closes[i - 19:i + 1]) / 20
        arr.append(1 if m5 > m10 > m20 else (-1 if m5 < m10 < m20 else 0))
    marks = []
    for i in range(1, len(arr)):
        if arr[i] in (1, -1) and arr[i - 1] is not None and arr[i - 1] != arr[i]:
            marks.append({"i": i, "kind": "golden" if arr[i] == 1 else "death", "d": _day_label(done[i]), "t": done[i]["t"], "px": done[i]["c"]})
    cur = arr[-1] if arr else None
    last = marks[-1] if marks else None
    nm = {"golden": "黃金交叉", "death": "死亡交叉"}
    when = (lambda m: f"{m['d']} {m['t']} 那根{nm[m['kind']]}（{_n(m['px'])}）") if last else None
    if cur is None:
        text = f"三線：15 分 K 只有 {len(done)} 根，20MA 還沒有"
    elif cur == 1:
        text = "三線多頭排列（紫線在最下面）" + (f"，{when(last)}" if last and last["kind"] == "golden" else "")
    elif cur == -1:
        text = "三線空頭排列（紫線在最上面）" + (f"，{when(last)}" if last and last["kind"] == "death" else "")
    else:
        text = "三線糾結（沒有排列）" + (f"，上次是 {when(last)}" if last else "")
    if last:
        last = dict(last, ago=len(done) - 1 - last["i"])
    return {"arr": cur, "last": last, "marks": [[m["d"], m["t"], m["kind"]] for m in marks], "text": text}


def vwap_state(series, price):
    """均價線：站穩之上 / 上下震盪 / 剛跌破 / 跌破且反彈過不去。用最近 15 根 1 分 K 判斷站穩或過不去。"""
    cv = ca = 0.0
    for row in series or []:
        if len(row) > 6 and row[5] and row[6]:
            cv += float(row[5])
            ca += float(row[6])
    if not cv or not price:
        return None
    vw = ca / cv
    tail = [r for r in (series or [])[-15:] if r[2] is not None and r[3] is not None]
    hi = max((float(r[2]) for r in tail), default=price)
    lo = min((float(r[3]) for r in tail), default=price)
    if price >= vw:
        side, txt = ("above_hold", f"站穩均價線 {vw:.2f} 之上（15 分鐘都沒跌破，偏多）") if lo > vw else ("above", f"在均價線 {vw:.2f} 之上，但 15 分鐘內跌破過（還沒站穩）")
    else:
        side, txt = ("below_fail", f"跌破均價線 {vw:.2f}、15 分鐘內反彈都沒站回（空方取得優勢）") if hi < vw else ("below", f"在均價線 {vw:.2f} 之下，15 分鐘內站上過（還沒確認轉弱）")
    return {"vwap": round(vw, 2), "side": side, "text": txt}


def vol_state(bars, now_m, unit="張"):
    """15 分 K 量能：這一根（可能還沒走完）跟前 5、10 根（走完的）均量比。unit：個股「張」、大盤「億」（成交金額）。"""
    if not bars:
        return None
    cur = bars[-1]
    prev = [b["v"] for b in bars[:-1]]
    ma5, ma10 = sma(prev, 5), sma(prev, 10)
    if not ma5:
        return None
    hot = cur["v"] > ma5 and (ma10 is None or cur["v"] > ma10)
    part = cur.get("d") == "today" and (cur.get("m1") or 0) > now_m
    return {"cur": round(cur["v"]), "ma5": round(ma5), "ma10": round(ma10) if ma10 else None, "hot": hot, "partial": part,
            "text": (f"這根 15 分 K {'成交金額' if unit == '億' else '量'} {cur['v']:,.0f} {unit}{'（還沒走完）' if part else ''}，"
                     f"5 根均量 {ma5:,.0f}" + (f"、10 根 {ma10:,.0f}" if ma10 else "") + ("：出量" if hot else "：量沒放大（突破、交叉可能是假的）"))}


def boll_state(bars, price, vol_hot):
    """15 分 K 布林（20MA ± 2σ，含還沒走完的這根）：壓縮、開口突破、衝出軌道太遠。"""
    closes = [b["c"] for b in bars]
    if len(closes) < 20:
        return None
    mid = sum(closes[-20:]) / 20
    sd = statistics.pstdev(closes[-20:])
    up, dn = mid + 2 * sd, mid - 2 * sd
    widths = []
    for i in range(20, len(closes) + 1):
        w = closes[i - 20:i]
        m_ = sum(w) / 20
        widths.append(4 * statistics.pstdev(w) / m_ * 100 if m_ else 0)
    width = widths[-1]
    hist = sorted(widths[-60:])
    squeeze = len(hist) >= 30 and width <= hist[max(0, int(len(hist) * 0.2) - 1)]
    recent_sq = len(hist) >= 30 and min(widths[-4:]) <= hist[max(0, int(len(hist) * 0.2) - 1)]
    band = up - mid
    st, txt = "inside", f"在布林通道內（上軌 {up:.2f}、中軌 {mid:.2f}、下軌 {dn:.2f}）"
    if price > up:
        if band and price - up > 0.5 * band:
            st, txt = "over_up", f"衝出上軌 {up:.2f} 太遠（乖離大）：不追多，等拉回中軌 {mid:.2f} 測支撐"
        else:
            st, txt = "break_up", (f"{'壓縮後' if recent_sq else ''}{'帶量' if vol_hot else '沒量'}突破上軌 {up:.2f}" + ("：起動訊號" if vol_hot and recent_sq else ""))
    elif price < dn:
        if band and dn - price > 0.5 * band:
            st, txt = "over_dn", f"跌出下軌 {dn:.2f} 太遠（乖離大）：不追空，等反彈中軌 {mid:.2f}"
        else:
            st, txt = "break_dn", (f"{'壓縮後' if recent_sq else ''}{'帶量' if vol_hot else '沒量'}跌破下軌 {dn:.2f}" + ("：起動訊號" if vol_hot and recent_sq else ""))
    elif squeeze:
        st, txt = "squeeze", f"布林壓縮（寬度 {width:.1f}%，近 60 根最窄的兩成）：等帶量開口方向"
    return {"up": round(up, 2), "mid": round(mid, 2), "dn": round(dn, 2), "width": round(width, 2), "squeeze": squeeze, "state": st, "text": txt}


def gap_state(q, tech, vol):
    """開盤跳空：開在昨高之上 / 昨低之下 / 昨日區間內，現在有沒有跌破（站回）開盤價。"""
    o, p = q.get("o"), q.get("ref")
    ph, pl, pc = tech.get("high"), tech.get("low"), tech.get("close")
    if not (o and p and ph and pl):
        return None
    weak_vol = bool(vol) and not vol.get("hot")
    if o > ph:
        if p >= o:
            txt = f"開 {_n(o)} 跳空在昨高 {_n(ph)} 之上（買盤強、空單被套）：只順勢低接不亂空，跌破開盤價 {_n(o)} 且量縮反彈無力才轉弱"
        else:
            txt = (f"跳空開在昨高 {_n(ph)} 之上，現在已跌破開盤價 {_n(o)}" + ("、量縮" if weak_vol else "")
                   + "：開始轉弱，但仍不宜重倉逆勢空")
        return {"kind": "gap_up", "open": o, "prev_high": ph, "below_open": p < o, "text": txt}
    if o < pl:
        if p <= o:
            txt = f"開 {_n(o)} 跳空在昨低 {_n(pl)} 之下（賣壓重、多單被套）：只順勢反彈空不亂接多，站回開盤價 {_n(o)} 且帶量才轉強"
        else:
            txt = f"跳空開在昨低 {_n(pl)} 之下，現在已站回開盤價 {_n(o)}" + ("、帶量" if vol and vol.get("hot") else "") + "：開始轉強，但仍不宜重倉逆勢多"
        return {"kind": "gap_down", "open": o, "prev_low": pl, "above_open": p > o, "text": txt}
    return {"kind": "inside", "open": o, "text": f"開 {_n(o)} 在昨日區間內（昨高 {_n(ph)}、昨低 {_n(pl)}" + (f"、昨收 {_n(pc)}" if pc else "") + "）"}


def levels(tech):
    """開盤前要畫的日 K 價位：昨收、昨高、昨低、月線（20 日）、季線（60 日）。年線要一年日 K，盤前資料只有 5 個月，沒有。"""
    out = []
    for k, lab in (("close", "昨收"), ("high", "昨高"), ("low", "昨低"), ("ma20", "月線"), ("ma60", "季線")):
        v = tech.get(k)
        if v:
            out.append({"kind": k, "label": lab, "price": round(float(v), 2)})
    return out


def _line(p1, p2, m):
    (m1, v1), (m2, v2) = p1, p2
    return v1 + (v2 - v1) * (m - m1) / (m2 - m1) if m2 != m1 else v1


def trendlines(series, now_m, tf=5):
    """
    今天 5 分 K 的切線（只用走完的 K）：
      down：最近兩個反彈高點、後一個比前一個低 → 下降切線。之後有一根走完的紅 K 收在線上、量大於前 5 根均量 = 帶量突破（空單停損）。
      up：最近兩個回檔低點、後一個比前一個高 → 上升切線。之後有一根走完的 K 收在線下 = 跌破（多單減碼或停損）。
    點用分鐘（09:00 = 0，取 K 棒中間）表示，畫在江波圖、K 線圖的時間軸上。
    """
    bars = [b for b in agg(series, tf) if b["m1"] <= now_m]
    if len(bars) < 2 * SWING_K + 2:
        return {}
    hs, ls = swings(bars)
    out = {}
    mid = lambda i: bars[i]["m0"] + tf / 2
    for key, pts, broke in (("down", hs, lambda b, v, vm: b["c"] > v and b["c"] > b["o"] and (vm is None or b["v"] > vm)),
                            ("up", ls, lambda b, v, vm: b["c"] < v)):
        if len(pts) < 2:
            continue
        (i1, v1), (i2, v2) = pts[-2], pts[-1]
        if (key == "down" and not v2 < v1) or (key == "up" and not v2 > v1):
            continue
        p1, p2 = (mid(i1), v1), (mid(i2), v2)
        hit = None
        for j in range(i2 + 1, len(bars)):
            vm = sma([b["v"] for b in bars[:j]], 5)
            if broke(bars[j], _line(p1, p2, mid(j)), vm):
                hit = j
                break
        now_v = _line(p1, p2, min(now_m, 270))
        d = {"p1": [p1[0], round(p1[1], 2)], "p2": [p2[0], round(p2[1], 2)], "now": round(now_v, 2), "broken": hit is not None}
        if hit is not None:
            d["break_t"] = bars[hit]["t"]
            d["break_m"] = bars[hit]["m1"]
            d["text"] = (f"{bars[hit]['t']} 那根 5 分 K 帶量紅 K 突破下降切線 → 空單停損" if key == "down"
                         else f"{bars[hit]['t']} 那根 5 分 K 跌破上升切線 → 多單減碼或停損")
        else:
            d["text"] = (f"下降切線現在約 {now_v:.2f}：帶量紅 K 突破就是空單停損點" if key == "down"
                         else f"上升切線現在約 {now_v:.2f}：跌破就減碼或停損")
        out[key] = d
    return out


TL1_RISE = 2.0          # 1 分 K 切線突破：線的起點前要先急拉 / 急殺至少這麼多 %
TL1_PULL = 1.5          # 起點之後要拉回 / 反彈至少這麼多 %，才算一段可以畫線的回檔
TL1_GAP = 3             # 起點到突破那根至少隔幾根
TL1_VOL = 1.5           # 突破那根的量至少是前 5 根均量的幾倍（使用者的量能觀念：突破沒量都是假的）
TL1_WIN = 30            # 急拉要在起點前 30 根內完成、回檔不超過 30 根（圖上的型態是幾分鐘到十幾分鐘的回檔）


def tl_break_1m(series, now_m):
    """
    1 分 K 切線突破（2026-12-01 使用者的圖：台玻、華經「點跟點對齊畫下來」「突破線買」）。只用走完的 1 分 K，回 [事件]：
      做多：起點 P1 = 突破前最後一根「高點 ≥ 今天之前所有高點」的 K（急拉的頂，同價取最後一根），P1 前 TL1_WIN 根內要先急拉 ≥TL1_RISE%、
            之後拉回 ≥TL1_PULL%，突破要在 P1 後 TL1_WIN 根內。從 P1 往右畫一條讓中間每根 K 的高點都在線下的最緩直線（碰到的那根 = 第二個點）= 下降切線；
            最新那根走完的紅 K 收在線上、前一根還在線下、量 ≥ 前 5 根均量 TL1_VOL 倍 = 帶量突破。
      做空：對稱，急殺的底 → 反彈 → 讓中間低點都在線上的上升切線，黑 K 收在線下、前一根還在線上 = 跌破。
    同一個起點只算一次（key = 起點時間）。事件 {side, key, t, close, line, p1, p2, ext（拉回低點 / 反彈高點）, vr（量 ÷ 前 5 根均量）}。
    只當警示、不進分數、不擋訊號。
    """
    bars = [b for b in agg(series, 1) if b["m1"] <= now_m]
    j = len(bars) - 1
    if j < TL1_GAP + 2:
        return []
    b, pb = bars[j], bars[j - 1]
    vm = sma([x["v"] for x in bars[:j]], 5)
    vr = round(b["v"] / vm, 1) if vm else None
    out = []
    for side in ("long", "short"):
        long_ = side == "long"
        ext_of = (lambda x: x["h"]) if long_ else (lambda x: x["l"])
        i1, run = None, None
        for k in range(j):                       # 突破那根之前，最後一個創今天新高（新低）的 K
            v = ext_of(bars[k])
            if run is None or (v >= run if long_ else v <= run):
                i1 = k
            run = v if run is None else (max(run, v) if long_ else min(run, v))
        if i1 is None or not TL1_GAP <= j - i1 <= TL1_WIN:
            continue
        v1 = ext_of(bars[i1])
        prior = bars[max(0, i1 - TL1_WIN):i1]
        if not prior:
            continue
        base = min(x["l"] for x in prior) if long_ else max(x["h"] for x in prior)
        move = (v1 / base - 1) * 100 if long_ else (1 - v1 / base) * 100
        seg = bars[i1 + 1:j]
        ext = min(x["l"] for x in seg) if long_ else max(x["h"] for x in seg)
        pull = (1 - ext / v1) * 100 if long_ else (ext / v1 - 1) * 100
        if move < TL1_RISE or pull < TL1_PULL:
            continue
        sl = [((ext_of(bars[k]) - v1) / (k - i1), k) for k in range(i1 + 1, j)]
        s, i2 = max(sl) if long_ else min(sl)    # 最緩的線：中間的高點（低點）都不會穿過
        line = lambda k: v1 + s * (k - i1)
        lj, lp = line(j), line(j - 1)
        hit = (b["c"] > lj and b["c"] > b["o"] and pb["c"] <= lp) if long_ else (b["c"] < lj and b["c"] < b["o"] and pb["c"] >= lp)
        if hit and vr is not None and vr >= TL1_VOL:
            out.append({"side": side, "key": bars[i1]["t"], "t": b["t"], "close": b["c"], "line": round(lj, 2),
                        "p1": [bars[i1]["t"], v1], "p2": [bars[i2]["t"], ext_of(bars[i2])], "ext": ext, "vr": vr})
    return out


def state(prior, series, q, tech, now_m, unit="張"):
    """
    prior = 前幾個交易日的 15 分 K（src_shioaji.prior_bars）；series = 今天 1 分 K；q = 報價（ref / o）；tech = 盤前日 K 指標；
    now_m = 現在是 09:00 後第幾分鐘（收盤後 ≥ 270）；unit = 量的單位（大盤用「億」）。回給儀表板與訊號標註用的 dict。
    """
    price = q.get("ref")
    today = agg(series, TF, "today")
    bars = [dict(b, m0=None, m1=None) for b in (prior or [])] + today
    done = [b for b in bars if b.get("d") != "today" or b["m1"] <= now_m]
    d = direction(done)
    vol = vol_state(bars, now_m, unit)
    out = {
        "dir": d["dir"], "allow": d["allow"], "why": d["why"], "ma": d["ma"], "rising": d["rising"], "struct": d["struct"], "n": d["n"],
        "n_prior": len(prior or []), "vwap": vwap_state(series, price), "vol": vol, "unit": unit,
        "bb": boll_state(bars, price, bool(vol and vol.get("hot"))) if price else None,
        "gap": gap_state(q, tech, vol), "levels": levels(tech), "lines": trendlines(series, now_m),
        "bars": [[_day_label(b), b["t"], b["o"], b["h"], b["l"], b["c"],
                  round(b["v"]) if unit == "張" else round(b["v"], 1)]
                 for b in bars[-KEEP:]],
    }
    cx = cross_state(done)
    shown = {(r[0], r[1]) for r in out["bars"]}
    cx["marks"] = [m for m in cx["marks"] if (m[0], m[1]) in shown]      # 圖上畫得到的才給
    out["cross"] = cx
    return out


def against(st, side):
    """這個方向的訊號跟 15 分 K 濾網、均價線、跳空、切線、布林衝突的地方 → [文字]（只當參考）。"""
    if not st:
        return []
    out = []
    if side == "short":
        if st["dir"] == "up":
            out.append("逆 15 分 K 多頭（" + "、".join(st["why"]) + "）：濾網說只做多或觀望")
        g = st.get("gap") or {}
        if g.get("kind") == "gap_up" and not g.get("below_open"):
            out.append("跳空開在昨高之上、還沒跌破開盤價：只順勢低接不亂空")
        if (st.get("vwap") or {}).get("side") == "above_hold":
            out.append("站穩均價線之上")
        ln = (st.get("lines") or {}).get("down") or {}
        if ln.get("broken"):
            out.append(ln["text"])
        if (st.get("bb") or {}).get("state") == "over_dn":
            out.append("跌出布林下軌太遠，不追空")
    else:
        if st["dir"] == "down":
            out.append("逆 15 分 K 空頭（" + "、".join(st["why"]) + "）：濾網說只做空或觀望")
        g = st.get("gap") or {}
        if g.get("kind") == "gap_down" and not g.get("above_open"):
            out.append("跳空開在昨低之下、還沒站回開盤價：只順勢反彈空不亂接多")
        if (st.get("vwap") or {}).get("side") == "below_fail":
            out.append("跌破均價線、反彈過不去")
        ln = (st.get("lines") or {}).get("up") or {}
        if ln.get("broken"):
            out.append(ln["text"])
        if (st.get("bb") or {}).get("state") == "over_up":
            out.append("衝出布林上軌太遠，不追多")
    return out


def tag(st, side):
    """記進 sig["tf15"] 的精簡版（signal_outcomes 之後分組比）。"""
    if not st:
        return None
    return {"dir": st["dir"], "with": (st["dir"] == ("up" if side == "long" else "down")) if st["dir"] in ("up", "down") else None,
            "against": against(st, side), "vwap": (st.get("vwap") or {}).get("side"), "gap": (st.get("gap") or {}).get("kind"),
            "vol_hot": (st.get("vol") or {}).get("hot"), "bb": (st.get("bb") or {}).get("state"),
            "line_broken": {k: v.get("broken") for k, v in (st.get("lines") or {}).items()}, "n": st.get("n"),
            "cross": _cross_tag(st.get("cross"), side)}


def _cross_tag(cx, side):
    """三線交叉記進 sig["tf15"]：排列、跟這筆同不同向、最近一次交叉是哪種、幾根前（之後用實盤結果再驗）。"""
    if not cx or cx.get("arr") is None:
        return None
    last = cx.get("last") or {}
    want = 1 if side == "long" else -1
    return {"arr": cx["arr"], "with": cx["arr"] == want if cx["arr"] else None, "kind": last.get("kind"), "ago": last.get("ago")}


def ref_text(st, side):
    """訊號參考那一行。"""
    if not st:
        return None
    ag = against(st, side)
    head = {"up": "15分K 多頭", "down": "15分K 空頭", "flat": "15分K 盤整", "na": "15分K 資料不足"}[st["dir"]]
    cx = st.get("cross") or {}
    tail = f"｜{cx['text']}" if cx.get("arr") is not None else ""
    if ag:
        return f"{head}，這筆{'做空' if side == 'short' else '做多'}有 {len(ag)} 點逆勢：" + "；".join(ag) + "（只提醒、不擋）" + tail
    return f"{head}（{'、'.join(st['why'])}）" + (f"，{st['allow']}" if st.get("allow") else "") + tail
