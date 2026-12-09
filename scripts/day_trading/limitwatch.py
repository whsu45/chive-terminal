"""
漲跌停追蹤與尬空風險（2026-12-08 加；只提醒、不擋單、不改訊號）。

起因：12/08 開盤策略建議放空的 6140 訊達，09:05 空在 39.7，09:12:01 鎖漲停 41.5、整天沒打開，空單買不回。
  - 開盤策略的「接近漲停」提醒是每 60 秒查一次 snapshots，09:12:05 才叫——已經鎖住 4 秒。
  - 鎖住的頭 3 分鐘（09:12–09:15）在漲停價成交了 3,182 張，那時排隊買回的大概都買到；之後 4 小時只成交約 1,500 張，
    漲停價的限價買單一直掛著約 2,700 張，11:27 證交所揭示的市價買單還有 6,660 張排在更前面。09:20 以後才排就買不到了。
  所以重點是「多快知道、排在第幾個」，不是事後的停損價。

這個模組：每次餵最新成交價、五檔（含市價單張數）、今日累計量，判斷每檔股票在漲停 / 跌停這一側的狀態：
  normal → warn（離停板 ≤3%）→ near（≤1.5%）→ at（在停板價成交、還有對手單：現在掛停板價就買得到 / 賣得掉）
  → locked（鎖住：對手單沒了，只能排隊）→ opened（打開：鎖過或碰過之後成交價離開停板）。
  鎖住時算：封單（停板價限價單張數 + 市價單張數）、封單金額、封單 ÷ 今日成交量、鎖住後每分鐘在停板價成交幾張、
  照這個速度現在排隊要多久才輪到（市價單 / 停板價限價單分開算），跟離 13:25 還剩幾分鐘比。
  事件：near、lock、sellers（鎖住後又出現委賣：空單現在買得到）、qdrop（封單 5 分鐘內掉一半：可能打開）、open、relock、last_call（13:20 還鎖著）。
monitor 決定誰要叫（你有單的、開盤策略建議的叮咚；其他監控的只寫進警示列表），儀表板顯示狀態和每個狀態的做法（advice）。

交易所規則（2026-12 查；證交所「逐筆交易」制度頁、「當日沖銷」制度頁、證交所學苑借券說明）：
  - 撮合：價格優先、同價時間優先，但市價單排在所有限價單前面——包括漲停價的限價買單。所以鎖漲停時要買回，13:25 前掛「市價買」
    會排在既有市價買單後面、所有漲停價限價買單前面；掛漲停價限價就排到全部封單後面。
  - 13:25–13:30 收盤集合競價只收限價 ROD，盤中沒成交的市價單 13:25 自動刪除（要改限價重排，排到最後）。
    之後只剩 14:00–14:30 盤後定價（用收盤價撮合一次；民間說明說順序隨機，官方原文沒找到）。
  - 現股當沖先賣、沒買回 = 券差：T 日券商申報；T+1 證金標借（費率上限每天收盤價的 7%）/ 議借（10%），同時強制買回；
    T+2 起交割需求借券、每天強制買回到補齊；費用和價差都由投資人付，沒繳清就是違約（2026 新制初次違約列管 5 年）。
回測（研究腳本在當天的 scratchpad，數字寫死在這裡；2026-12-08）：
  - 全市場日 K 2026-03～12，開盤策略範圍（A∪B，18,012 筆）：開盤離漲停 × 前 5 日漲幅 → 碰漲停 / 收漲停（PRIOR）。
    不停損、收漲停照漲停價補得到：每筆 +0.27%；收漲停那天買不回、隔天開盤才補：−0.03%；一碰漲停就照漲停價補：+0.09%。
    收漲停的隔天平均開 +2.85%、73% 開高、7% 開在漲停（又買不回）。開盤前的特徵挑不出「少賠」的子集（危險的那幾格平均反而賺最多），
    所以開盤前只標風險、不擋（遵守「過濾要有證據」）。
  - tw_stocker 5 分 K 2024-02～2026-04（997 檔、28 萬個股票日）：碰漲停後 69% 收漲停（09:30 前碰 72%、12:00 後 63%）；碰跌停只有 51% 收跌停；
    09:05 空單第一次逼近漲停 1.5% 內 → 之後 35% 碰漲停、23% 收漲停（09:30 前逼近 40% / 27%）；
    漲停打開回落 1% → 50% 再碰漲停、35% 收漲停；打開後回落 2% 放空到收盤：09:30 前 +0.9%、勝率 55%（n=203），12:00 後 −0.5%；
    跌停打開反彈 2% 買進到收盤：09:30–10:30 +1.0%、勝率 57%（n=102）。打開後進場的只寫參考、不發訊號（樣本小、沒有實盤）。

急拉警報（2026-12-08 使用者：「突然爆量漲（斜率快碰 80～90 度）到 7.5% 就要警告」、「要強制通知被尬空的危險」）：
  條件：漲幅（對昨收）到 +7.5%，而且最近 10 分鐘從最低點拉了 ≥4 個百分點（平均每分鐘 ≥0.4%）。儀表板個股江波圖（970×300、當天 +10% / −1%）上量起來約 65～75 度；
  字面上的 80～90 度大約是每分鐘拉 1%（6 分鐘就從 +4% 到漲停），那時多半已經來不及，所以門檻放寬到這裡（訊達這種才叫得到、還早 3.5 分鐘）。還沒碰過漲停的才叫，回到 +6% 以下再上來會再叫。monitor 對所有在看的股票（監控中、開盤策略建議的）都強制通知。
  12/08 6140：09:08:19 到 +7.5%（5 分鐘從 38.95 拉到 40.6，4.4 個百分點）→ 會叫，09:12:01 才鎖漲停，早 3 分 42 秒。
  tw_stocker 5 分 K 回測（第一次盤中碰到 +7.5%、開盤不在 7.5% 以上；昨成交值 ≥3 億的 5,563 次，全部 12,319 次結論一樣）：
    急拉（10 分鐘拉 ≥4 個百分點，2,242 次）：42% 之後碰漲停、30% 收漲停；慢慢漲上來的（3,321 次）：32% / 21%。
    09:30 前碰到 +7.5% 的不管急不急都危險（急拉 45% / 33%、慢漲 44% / 31%）；09:30 以後急拉的危險多很多（10–11 點 32% / 21% 對 29% / 20%，11 點後差更多）。
    「爆量」本身沒有多帶來區分力：那根量是昨天平均每根的 ≥5 倍的，碰漲停 / 收漲停跟全部一樣（35% / 23% 對 36% / 25%），所以只看斜率，量只顯示。
    在 +7.5% 那一刻空單「抱著」對「馬上買回」：平均是抱著好一點（收漲停就隔天開盤補也還有 +0.30%），但 22% 會再多賠 3% 以上，
    收漲停的隔天平均開 +2.65%（還沒算券差的借券費）。所以這是風險警報、不是回補訊號：要不要先買回 / 減碼是你決定。
"""
import collections
import datetime as dt

import indicators as I

NEAR_WARN = 3.0         # 離停板 ≤3%：注意（monitor 的急漲過濾也是 3%）
NEAR_ALERT = 1.5        # ≤1.5%：警告（開盤策略原本的提醒門檻）
QDROP_RATIO = 0.5       # 鎖住時封單掉到 5 分鐘內高點的一半以下 → 可能打開
QDROP_WIN = 300
QDROP_MIN = 100         # 高點至少這麼多張才算（冷門股幾十張的進出不算）
RATE_WIN = 600          # 「鎖住後每分鐘成交幾張」看最近 10 分鐘
MARKET_END = "13:25"    # 13:25 起收盤集合競價：市價單刪除
LAST_CALL = "13:20"
NEVER = 1e9             # 「排不完」（不用 inf：儀表板的 JSON 不能有 Infinity）
COOLDOWN = {"warn": 0, "near": 0, "lock": 0, "relock": 60, "open": 60, "sellers": 120, "qdrop": 180, "last_call": 0, "surge": 600}
SURGE_PCT = 7.5         # 急拉警報：漲幅（對昨收）到 +7.5%
SURGE_RISE = 4.0        # 而且最近 SURGE_WIN 秒從最低點拉了 ≥4 個百分點（江波圖上約 65～75 度）
SURGE_WIN = 600
SURGE_REARM = 6.0       # 回到 +6% 以下才重新起算（再上來會再叫）
# 回測（昨成交值 ≥3 億，見上面）：急拉 / 慢漲 → (碰漲停 %, 收漲停 %, 次數)
SURGE_STATS = {"steep": (42, 30, 2242), "slow": (32, 21, 3321), "early": (45, 33, 1530), "bad3": 22, "next_open": 2.65}

# 開盤策略範圍（A∪B）：開盤離漲停 % × 前 5 日漲幅 ≥15% → (碰漲停 %, 收漲停 %, 筆數)。全市場日 K 2026-03-04～12-07。
STRONG5 = 15.0
PRIOR = {(0, 4, False): (41, 29, 512), (0, 4, True): (52, 36, 246),
         (4, 5, False): (29, 19, 678), (4, 5, True): (41, 28, 237),
         (5, 6, False): (25, 19, 1254), (5, 6, True): (37, 27, 301),
         (6, 7, False): (15, 11, 2615), (6, 7, True): (29, 19, 403),
         (7, 99, False): (8, 5, 9937), (7, 99, True): (15, 10, 1829)}
PRIOR_ALL = (15, 10, 18012)


def prior(room, ret5):
    """開盤時的尬空風險（歷史機率）：room = 開盤 / 進場價離漲停 %，ret5 = 前 5 日漲幅 %。"""
    if room is None:
        return None
    strong = ret5 is not None and ret5 >= STRONG5
    for (lo, hi, s), (h, c, n) in PRIOR.items():
        if s == strong and lo <= room < hi:
            lv = "高" if c >= 25 else ("中" if c >= 15 else "低")
            return {"hit": h, "close": c, "n": n, "strong": strong, "level": lv,
                    "text": (f"離漲停 {room:.1f}%{'、前 5 日漲 ' + format(ret5, '.0f') + '%' if strong else ''}：歷史上 {h}% 盤中碰漲停、{c}% 收在漲停"
                             f"（全部平均 {PRIOR_ALL[0]}% / {PRIOR_ALL[1]}%；{n} 筆）")}
    return None


_SEEN = {}      # code -> 最後一次用即時五檔更新的 epoch（開盤策略看這個決定要不要自己再叫「接近漲停」）


def covered(code, within=20):
    t = _SEEN.get(code)
    return bool(t) and (dt.datetime.now().timestamp() - t) <= within


def _fmt_min(m):
    if m is None:
        return "算不出來"
    if m >= NEVER:
        return "排不完（鎖住後幾乎沒成交）"
    if m < 1:
        return "不到 1 分鐘"
    if m < 90:
        return f"約 {m:.0f} 分鐘"
    return f"約 {m / 60:.1f} 小時"


def _hms(t):
    return t.strftime("%H:%M:%S") if t else None


class _Side:
    def __init__(self, side):
        self.side = side                # "up" 漲停 / "dn" 跌停
        self.phase = "normal"
        self.touch_t = self.lock_t = None
        self.opens = self.relocks = 0
        self.q = self.qm = 0            # 封單：停板價限價張數、市價單張數
        self.opp = 0                    # 停板價上的對手單（漲停時的委賣）
        self.room = None
        self.qh = collections.deque(maxlen=600)     # (epoch, 封單合計)
        self.vh = collections.deque(maxlen=600)     # (epoch, 今日累計量, 鎖住?)
        self.near_fired = self.warn_fired = False
        self.last_ev = {}
        self.far_after = 0.0            # 碰過之後離停板最遠幾 %


class LimitWatch:
    def __init__(self):
        self.st = {}          # code -> {"up": _Side, "dn": _Side, "day": date, "last": 價, "vol": 量, "t": epoch}

    def _get(self, code, day):
        s = self.st.get(code)
        if not s or s["day"] != day:
            s = self.st[code] = {"up": _Side("up"), "dn": _Side("dn"), "day": day, "last": None, "vol": None, "t": None, "mkt_known": True, "live": True,
                                 "ph": collections.deque(maxlen=1200), "surge_armed": True, "surge": None}
        return s

    def update(self, code, now, last, up, dn, bids, asks, vol, mkt_bid=0, mkt_ask=0, live_book=True, mkt_known=True, ref=None):
        """餵一次最新資料，回這次的事件 [{"code", "side", "kind", "at"}]。bids / asks = [[價, 張]]（價 0 的是市價單，也可以另外給 mkt_bid / mkt_ask）。
        ref = 昨收（急拉警報用；沒給就用漲跌停價中間估）。
        live_book = 五檔是即時串流（不是 10 秒快照），開盤策略就交給這裡叫。
        mkt_known = 看得到市價單張數（證交所 MIS 五檔會揭示；永豐五檔不一定有）：看不到時不說「市價單排得到」。"""
        if not (last and (up or dn)):
            return []
        s = self._get(code, now.date())
        ts = now.timestamp()
        s["last"], s["vol"], s["t"], s["mkt_known"], s["live"] = last, vol, ts, mkt_known, live_book
        if live_book:
            _SEEN[code] = ts
        bids = [b for b in (bids or []) if b and len(b) >= 2 and (b[1] or 0) > 0]
        asks = [a for a in (asks or []) if a and len(a) >= 2 and (a[1] or 0) > 0]
        mkt_bid = (mkt_bid or 0) + sum(v for p, v in bids if not p)
        mkt_ask = (mkt_ask or 0) + sum(v for p, v in asks if not p)
        bids = [b for b in bids if b[0]]
        asks = [a for a in asks if a[0]]
        evs = []
        for side, lim in (("up", up), ("dn", dn)):
            if not lim:
                continue
            x = s[side]
            tol = I.tick_size(lim) / 2
            if side == "up":
                room = (lim / last - 1) * 100
                at = last >= lim - tol
                q = sum(v for p, v in bids if abs(p - lim) < tol)
                qm = mkt_bid
                opp = sum(v for p, v in asks if abs(p - lim) < tol)
                top = bids[0][0] >= lim - tol if bids else False
                locked = (top or (qm > 0 and at)) and not asks
            else:
                room = (1 - lim / last) * 100
                at = last <= lim + tol
                q = sum(v for p, v in asks if abs(p - lim) < tol)
                qm = mkt_ask
                opp = sum(v for p, v in bids if abs(p - lim) < tol)
                top = asks[0][0] <= lim + tol if asks else False
                locked = (top or (qm > 0 and at)) and not bids
            x.room, x.q, x.qm, x.opp = round(room, 2), q, qm, opp
            if locked:
                ph = "locked"
            elif at:
                ph = "at"
            elif x.touch_t:
                ph = "opened"
            elif room <= NEAR_ALERT:
                ph = "near"
            elif room <= NEAR_WARN:
                ph = "warn"
            else:
                ph = "normal"
            if (locked or at) and not x.touch_t:
                x.touch_t = now
            if x.touch_t and not (locked or at):
                x.far_after = max(x.far_after, room)
            if room > NEAR_WARN + 1 and not x.touch_t:
                x.near_fired = x.warn_fired = False       # 走遠了，之後再靠近要再叫一次
            prev = x.phase
            hm = now.strftime("%H:%M")

            def fire(kind):
                cd = COOLDOWN.get(kind, 60)
                lt = x.last_ev.get(kind)
                if lt is not None and (cd == 0 or ts - lt < cd):
                    return
                x.last_ev[kind] = ts
                evs.append({"code": code, "side": side, "kind": kind, "at": _hms(now)})

            if ph == "warn" and prev == "normal" and not x.warn_fired and not x.touch_t:
                x.warn_fired = True
                fire("warn")
            if ph in ("near", "at") and prev in ("normal", "warn") and not x.near_fired and not x.lock_t:
                x.near_fired = True
                fire("near")
            if ph == "locked" and prev != "locked":
                if x.lock_t is None:
                    x.lock_t = now
                    fire("lock")
                else:
                    x.relocks += 1
                    fire("relock")
            if prev == "locked" and ph == "at" and opp > 0:
                fire("sellers")
            if prev in ("locked", "at") and ph == "opened" and x.lock_t:
                x.opens += 1
                fire("open")
            tot = q + qm
            if ph == "locked":
                x.qh.append((ts, tot))
                peak = max((v for t, v in x.qh if ts - t <= QDROP_WIN), default=0)
                if peak >= QDROP_MIN and tot <= peak * QDROP_RATIO:
                    fire("qdrop")
                if hm >= LAST_CALL and hm < MARKET_END:
                    fire("last_call")
            if vol is not None:
                x.vh.append((ts, vol, ph == "locked"))
            x.phase = ph
        sg = self._surge(s, code, now, ts, last, up, dn, ref, vol)
        if sg:
            evs.append(sg)
        return evs

    def _surge(self, s, code, now, ts, last, up, dn, ref, vol):
        """急拉警報：到 +7.5% 而且最近 10 分鐘從最低點拉 ≥4 個百分點、還沒碰過漲停 → 回事件（kind = surge，side = up）。"""
        ref = ref or ((up + dn) / 2 if up and dn else None)
        if not ref:
            return None
        pct = (last / ref - 1) * 100
        ph = s["ph"]
        ph.append((ts, pct, vol))
        while ph and ts - ph[0][0] > SURGE_WIN:
            ph.popleft()
        if pct < SURGE_REARM:
            s["surge_armed"] = True
            return None
        if not s["surge_armed"] or pct < SURGE_PCT or s["up"].touch_t:
            return None
        lo_t, lo, lo_v = min(ph, key=lambda p: p[1])
        rise = pct - lo
        if rise < SURGE_RISE:
            return None
        s["surge_armed"] = False
        x = s["up"]
        lt = x.last_ev.get("surge")
        if lt is not None and ts - lt < COOLDOWN["surge"]:
            return None
        x.last_ev["surge"] = ts
        v0 = ph[0][2]
        s["surge"] = {"at": _hms(now), "pct": round(pct, 2), "rise": round(rise, 2), "mins": round(max(ts - lo_t, 1) / 60, 1),
                      "low_pct": round(lo, 2), "vol_win": (vol - v0) if (vol is not None and v0 is not None and vol >= v0) else None,
                      "vol": vol, "early": now.strftime("%H:%M") < "09:30"}
        return {"code": code, "side": "up", "kind": "surge", "at": _hms(now)}

    @staticmethod
    def _rate(x, now_ts):
        """鎖住後每分鐘在停板價成交幾張（最近 10 分鐘裡兩次都是鎖住的區間）；鎖不到 1 分鐘回 None。"""
        dv = secs = 0.0
        pts = [p for p in x.vh if now_ts - p[0] <= RATE_WIN]
        for a, b in zip(pts, pts[1:]):
            if a[2] and b[2] and b[1] >= a[1]:
                dv += b[1] - a[1]
                secs += b[0] - a[0]
        if secs < 60:
            return None
        return dv / (secs / 60)

    def view(self, code, now=None):
        """給儀表板：比較要緊的那一側（鎖住 > 在停板 > 打開 > 逼近）；兩側都正常回 None。"""
        s = self.st.get(code)
        if not s:
            return None
        now = now or dt.datetime.now()
        order = {"locked": 5, "at": 4, "opened": 3, "near": 2, "warn": 1, "normal": 0}
        x = max((s["up"], s["dn"]), key=lambda z: (order[z.phase], -(z.room or 99)))
        if x.phase == "normal":
            return None
        ts = s["t"] or now.timestamp()
        tot = x.q + x.qm
        rate = self._rate(x, ts) if x.phase == "locked" else None
        end = now.replace(hour=13, minute=25, second=0, microsecond=0)
        left = max(0.0, (end - now).total_seconds() / 60)
        drain_mkt = drain_lim = None
        if x.phase == "locked":
            if rate is None:
                pass
            elif rate <= 0.05:
                drain_mkt = drain_lim = NEVER if tot else 0.0
                if not x.qm:
                    drain_mkt = 0.0
            else:
                drain_mkt, drain_lim = x.qm / rate, tot / rate
            if not s.get("mkt_known"):
                drain_mkt = None                          # 看不到市價單張數：市價單要排多久不知道
        q5 = next((v for t, v in x.qh if ts - t >= QDROP_WIN - 30), None) if x.qh else None
        return {"code": code, "side": x.side, "phase": x.phase, "room": x.room, "last": s["last"],
                "q": x.q, "qm": x.qm, "q_total": tot, "opp": x.opp, "vol": s["vol"],
                "q_ratio": round(tot / s["vol"], 2) if s["vol"] else None,
                "rate": round(rate, 1) if rate is not None else None,
                "drain_mkt": drain_mkt, "drain_lim": drain_lim, "mins_left": round(left, 1),
                "q_5m": q5, "touch_t": _hms(x.touch_t), "lock_t": _hms(x.lock_t), "opens": x.opens, "relocks": x.relocks,
                "far_after": round(x.far_after, 2), "mkt_known": bool(s.get("mkt_known")), "live": bool(s.get("live")),
                "surge": s.get("surge") if x.side == "up" else None}

    def surge(self, code):
        s = self.st.get(code)
        return s and s.get("surge")


def surge_odds(g):
    """急拉警報的歷史機率文字：(碰漲停 %, 收漲停 %, 說明)。"""
    st = SURGE_STATS
    if g and g.get("early"):
        return st["early"][0], st["early"][1], " 09:30 前急拉到 +7.5% "
    return st["steep"][0], st["steep"][1], "這樣急拉到 +7.5% "


def surge_line(g):
    a, b, nm = surge_odds(g)
    return (f"{g['at']} 急拉：{g['mins']:.0f} 分鐘從 {g['low_pct']:+.1f}% 拉到 {g['pct']:+.1f}%"
            + (f"（這段成交 {g['vol_win']:,} 張）" if g.get("vol_win") else "")
            + f"。歷史上{nm}的 {a}% 會碰漲停、{b}% 收漲停（慢慢漲上來的 {SURGE_STATS['slow'][0]}% / {SURGE_STATS['slow'][1]}%）")


def _amt(q, px):
    a = q * px * 1000
    return f"{a / 1e8:.1f} 億" if a >= 1e8 else f"{a / 1e4:,.0f} 萬"


def advice(v, lim, holder=None, who=None, now=None):
    """
    v = LimitWatch.view；lim = 停板價；holder = "short" / "long" / None（有沒有被這一側卡住的單）；who = 「你的空單」「開盤策略的空單」。
    回 (一句話狀態, [做法])。holder 跟這一側無關（例如做多的人看漲停）就當旁觀者。
    """
    now = now or dt.datetime.now()
    up = v["side"] == "up"
    nm, opp_nm, q_nm = ("漲停", "委賣", "委買") if up else ("跌停", "委買", "委賣")
    stuck = (holder == "short" and up) or (holder == "long" and not up)
    act = "買回" if up else "賣出"
    who = who or ("空單" if up else "多單")
    ph = v["phase"]
    tot, qm, q = v["q_total"], v["qm"], v["q"]
    late = now.strftime("%H:%M") >= MARKET_END
    if ph == "locked":
        head = (f"🔒 鎖{nm} {lim}（{v['lock_t'] or '-'} 起{'，打開過 ' + str(v['opens']) + ' 次' if v['opens'] else ''}）："
                f"封單 {tot:,} 張（{_amt(tot, lim)}{'；市價 ' + format(qm, ',') + ' 張排最前面' if qm else ''}）"
                + ((f"，是今天成交量的 {v['q_ratio']:.1f} 倍" if v["q_ratio"] >= 1 else f"，是今天成交量的 {v['q_ratio'] * 100:.0f}%") if v.get("q_ratio") else "")
                + (f"；鎖住後每分鐘成交 {v['rate']:.0f} 張" if v.get("rate") is not None else ""))
    elif ph == "at":
        head = f"在{nm}價 {lim} 成交，還有{opp_nm} {v['opp']:,} 張（沒鎖死）；{q_nm}掛在{nm}價的 {tot:,} 張"
    elif ph == "opened":
        head = f"{nm}打開{'（第 ' + str(v['opens']) + ' 次）' if v['opens'] else ''}：現價 {v['last']}，離{nm} {v['room']:.1f}%（{v['touch_t'] or '-'} 第一次碰到）"
    else:
        head = f"{'⚠' if ph == 'near' else '注意'} 離{nm} {lim} 只剩 {v['room']:.1f}%（現價 {v['last']}）"
    tips = []
    g = v.get("surge") if up else None
    if g and ph in ("warn", "near", "at"):
        if stuck:
            tips.append(f"⚡ {surge_line(g)}。平均來說抱著不一定比較差，但 {SURGE_STATS['bad3']}% 會再多賠 3% 以上，"
                        f"收漲停就買不回、隔天平均開 +{SURGE_STATS['next_open']}%。要不要先買回 / 減碼你決定；要買就趁現在還有委賣。")
        else:
            tips.append(f"⚡ {surge_line(g)}。有空單的要小心（鎖住就買不回）；不追空。")
    if stuck:
        if ph in ("warn", "near"):
            tips.append(f"{who}要{act}就趁現在還有{opp_nm}（掛{opp_nm}一的價）；鎖住之後只能排隊。")
            if up:
                tips.append("回測：09:05 空單第一次逼近漲停 1.5% 內，之後 35% 碰漲停、23% 收漲停（09:30 前就逼近的 40% / 27%）。"
                            "一碰漲停就照漲停價補每筆 +0.09%、不補而且收盤補得到 +0.27%、補不到隔天開盤補 −0.03%。")
            else:
                tips.append("回測：碰跌停的只有 51% 收在跌停（比漲停容易打開），但鎖住時多單一樣賣不掉。")
        elif ph == "at":
            tips.append(f"現在掛{nm}價就{'買' if up else '賣'}得到（{opp_nm}還有 {v['opp']:,} 張），{who}要{act}的話馬上掛，鎖死就要排隊。")
        elif ph == "locked":
            if late:
                tips.append(f"13:25 起是收盤集合競價：市價單已刪除，只能掛{nm}價限價排在最後；收盤沒{'買' if up else '賣'}到，14:00–14:30 盤後定價（收盤價撮合一次）是當天最後機會。")
            else:
                dm, dl = v.get("drain_mkt"), v.get("drain_lim")
                mk = f"既有市價單（{qm:,} 張）" if v.get("mkt_known", True) else "既有市價單（張數看不到，可能很多）"
                tips.append(f"要{act}：13:25 前掛「市價{'買' if up else '賣'}」，會排在{mk}後面、所有{nm}價限價單（{q:,} 張）前面；"
                            f"掛{nm}價限價就排在全部 {tot:,} 張後面。越早掛越前面，不要等打開。")
                if v.get("rate") is not None:
                    ok = lambda m: m is not None and m <= v["mins_left"] * 0.8
                    mtxt = (f"市價單輪到要 {_fmt_min(dm)}、" if dm is not None else "")
                    verdict = ((('市價單有機會' if ok(dm) else '市價單也排不到') + '、') if dm is not None else '') + ('限價單有機會' if ok(dl) else '限價單排不到')
                    tips.append(f"照鎖住後的成交速度：{mtxt}限價單 {_fmt_min(dl)}；離 13:25 還有 {v['mins_left']:.0f} 分鐘 → {verdict}。")
                tips.append(f"13:25 起市價單會被刪掉；還是沒{'買' if up else '賣'}到，14:00–14:30 盤後定價是最後機會。")
            if up:
                tips.append("現股當沖先賣沒買回 = 券差：T+1 證金標借（費率上限每天收盤價 7%）/ 議借（10%）＋強制買回，T+2 起每天強制買回到補齊，"
                            "費用和價差都自己付，沒繳清算違約（2026 新制列管 5 年）。收漲停的隔天平均開 +2.85%、73% 開高、7% 開在漲停。")
            else:
                tips.append("現股多單鎖跌停賣不掉就是留倉到隔天（沒有違約問題，但隔天可能續跌）；當沖先買的要準備交割款。")
        elif ph == "opened":
            tips.append(f"{nm}打開 = {who}{act}的機會。回測：打開後回落 1% 的，"
                        + ("50% 會再碰漲停、35% 收在漲停。" if up else "47% 會再碰跌停、只有 24% 收在跌停。"))
    else:
        if ph == "locked":
            tips.append(("鎖漲停：排隊買不到、也不能空（離漲停 3% 內本來就不發做空訊號）。回測：碰漲停的 69% 收在漲停（09:30 前碰 72%、12:00 後 63%）；"
                         "收漲停隔天平均開 +2.85%，但隔日沖鎖單隔天開盤倒貨，開高後常走低。")
                        if up else
                        ("鎖跌停：排隊賣不掉、也不能追空。回測：碰跌停的只有 51% 收在跌停（09:30–10:30 碰的 34%），比漲停容易打開。"))
        elif ph == "at":
            tips.append(f"在{nm}價有成交但沒鎖死：{'追多' if up else '追空'}的買在{nm}價，打開就套；{'放空' if up else '做多'}的等它真的打開再說。")
        elif ph == "opened":
            tips.append(("參考（不發訊號）：漲停打開後回落 2% 放空到收盤，09:30 前打開的 +0.9%、勝率 55%（203 筆），10:30 後打開的平均是賠的、12:00 後 −0.5%。"
                         "打開後回落 1% 的有一半會再碰漲停。")
                        if up else
                        ("參考（不發訊號）：跌停打開後反彈 2% 買進到收盤，09:30–10:30 打開的 +1.0%、勝率 57%（102 筆）；12:00 後打開的 −0.3%。"))
        elif ph in ("warn", "near"):
            tips.append(f"離{nm}近：{'不追空——鎖住時空單買不回（離漲停 3% 內不發做空訊號）' if up else '不追多——鎖住時多單賣不掉（離跌停 3% 內不發做多訊號）'}。")
    return head, tips


def event_text(ev, v, lim, who):
    """推播用：(標題, 內文)。ev = LimitWatch.update 的事件；v = view；who = 「你的空單」「開盤策略的空單」。"""
    up = ev["side"] == "up"
    nm = "漲停" if up else "跌停"
    act = "買回" if up else "賣出"
    tot = v["q_total"]
    k = ev["kind"]
    if k == "surge":
        g = v.get("surge") or {}
        a, b, nm = surge_odds(g)
        room = v.get("room")
        return (f"🚨 急拉到 {g.get('pct', 0):+.1f}%（{g.get('mins', 0):.0f} 分鐘拉 {g.get('rise', 0):.1f}%）"
                + (f"，離漲停 {lim} 剩 {room:.1f}%" if room is not None else ""),
                f"{who}：尬空風險——歷史上{nm}的 {a}% 會碰漲停、{b}% 收漲停（慢慢漲的 {SURGE_STATS['slow'][1]}%）；"
                f"鎖住後空單只能排隊、可能買不回。要買回 / 減碼就趁現在還有委賣")
    if k == "warn":
        return (f"注意：離{nm} {lim} 剩 {v['room']:.1f}%",
                f"{who}：{'急拉時一兩秒就鎖住（12/08 訊達 2.3% → 鎖漲停不到 1 秒）' if up else '急殺時一兩秒就鎖住'}；要{act}就趁還有{'委賣' if up else '委買'}")
    if k == "near":
        return (f"⚠ 離{nm} {lim} 只剩 {v['room']:.1f}%",
                f"{who}要{act}就趁現在（還有{'委賣' if up else '委買'}）；鎖住後只能排隊")
    if k in ("lock", "relock"):
        return (f"🔒 {'又' if k == 'relock' else ''}鎖{nm} {lim}：封單 {tot:,} 張" + (f"（市價 {v['qm']:,}）" if v["qm"] else ""),
                f"{who}要{act}：13:25 前掛市價{'買' if up else '賣'}，排在所有{nm}價限價單前面；越早越前面，不要等打開")
    if k == "sellers":
        return (f"🟢 {nm}價出現{'委賣' if up else '委買'} {v['opp']:,} 張", f"{who}現在掛{nm}價就{'買' if up else '賣'}得到")
    if k == "qdrop":
        return (f"封單掉到 {tot:,} 張（5 分鐘內少一半）", f"可能打開：{who}準備{act}")
    if k == "open":
        return (f"{nm}打開（第 {v['opens']} 次），現價 {v['last']}", f"{who}{act}的機會；打開後回落 1% 的約一半會再{'碰漲停' if up else '碰跌停'}")
    if k == "last_call":
        return (f"13:20 還鎖{nm}：封單 {tot:,} 張", f"{who}還沒{act}的：13:25 起市價單刪除，之後只剩 14:00–14:30 盤後定價")
    return (k, "")
