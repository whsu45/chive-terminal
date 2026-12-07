#!/usr/bin/env python3
"""
盤後筆記 NOTE → 隔天早盤提醒（2026-11-30 加）。

有特殊新聞或事件時（例如 11/30 景碩 MSCI 生效日尾盤沒有被動買盤），收盤後在儀表板「復盤」畫面第 8 塊寫一則筆記，
或讓程式自動偵測；指定從哪個交易日開始提醒、提醒幾個交易日。隔天早盤選股頁最上面列出來，名單裡有那一檔的卡片也標 📌，
開始監控後頂端有 📌 數字、該檔的「盤前摘要」最上面也有。

    python3 notes.py                                   # 列出下一個交易日會提醒的
    python3 notes.py add 3189 "MSCI 尾盤沒買盤，可能延後" --days 5
    python3 notes.py add - "國安基金護盤到 12/11" --from 2026-12-01 --days 9   # 代碼寫 - = 大盤／全市場
    python3 notes.py list [--all]                      # 全部（--all 連不再提醒、刪掉的）
    python3 notes.py done <id> / rm <id>               # 不再提醒 / 刪除
    python3 notes.py add 2330 "內容" --local           # 只存這台，不放進公開版
    python3 notes.py public                            # 看推上 GitHub 的公開版（略過了哪些）
    python3 notes.py scan [YYYY-MM-DD] [--codes 3189,8046]   # 自動偵測（預設：那天監控過的 + 下一個交易日的選股名單）
    python3 notes.py import strategies/etf_0050_0056_202612.json   # 匯入一份有時效的策略（同一個 key 不重複加）
    python3 notes.py show --at 2026-12-18T13:24              # 模擬某個時間點會看到哪些（驗證時效用）

有時效的策略筆記（2026-12-05 加，0050／0056 換股策略）：
  t_from / t_until  每個提醒日的時段（HH:MM）。t_from 之前顯示「HH:MM 開始」，過了 t_until 那天就作廢（不顯示）。
  end_t             最後一天（until）幾點作廢，例如 12/18 13:30 生效後被動買賣就沒了。
  tag / bias        影響因子：短標籤（「0050 新增·偏多」）＋方向 long / short / warn，顯示在個股「因子」區（參考、不計分），
                    跟筆記一起作廢。
  plain             研究文件（沒有自己的成交）：公開版只略過個資，不略過「買進、停損、價位」這些策略字眼。

自動偵測（只寫提醒、不進分數、不擋訊號；都只提醒下一個交易日）：
  1. 尾盤集合競價爆量：收盤那一盤成交 ≥ 全天 25% 且 ≥ 1 億（MIS 收盤後的 tv / v）。當沖常看的中小型股平常多在一成以下，
     這麼大通常是指數調整生效（MSCI、富時、台灣 50）或法人換股；3 檔以上一起爆量另寫一則大盤提醒。
     11/30 MSCI 生效日：南電 54%、台燿 52%（新增）、台積電 52%、鴻海 50%、日月光 29%（權重調整），景碩 3%（沒被買）。
  2. 重大訊息：證交所 / 櫃買開放資料「每日重大訊息」（t187ap04_L / mopsfin_t187ap04_O，隔天早上才有前一天的公告）。
  3. 處置：明天開始處置、或明天解除處置（只看當天監控過的；選股本來就排除處置股）。

存放（11/30 晚上改成公開）：
  logs/notes-local_<裝置ID>.jsonl  這台寫的原文，append-only（add / dismiss / undismiss / delete 一列一筆，讀的時候重播）。不推（.gitignore）。
  logs/notes_<裝置ID>.jsonl        公開版，每次寫入後從原文重新產生，跟每天的資料一起推上 GitHub（repo 是公開的）：
                                   手動筆記裡的個資（email、電話、身分證、帳號…）和自己的成交張數／金額／損益／成本換成〔略〕，
                                   勾「只存這台」的整則不放，刪掉的只留空殼（沒有內容）。另一台讀的是這個公開版。
  python3 notes.py public           看公開版會長什麼樣子（哪些被略過）。.env 設 NOTES_SYNC=0 就完全不推。
"""
import os
import re
import sys
import json
import shutil
import secrets
import threading
import datetime as dt

import config
import tw_calendar as cal

LOG_DIR = config.LOG_DIR            # 測試時可以改掉，不要寫進真的 logs
STEM = "notes"                      # 公開版 notes_<裝置>.jsonl（推上 GitHub；另一台讀這個）
LOCAL_STEM = "notes-local"          # 這台的原文 notes-local_<裝置>.jsonl（不推）
PUB_MARK = "pub"                    # 公開版每一列都有 pub: 1；sync_logs 看到沒標的就不推（還沒轉成公開版的舊檔）
MASK = "〔略〕"
MAX_TEXT = 500                      # 一則最多幾個字
MAX_DAYS = 20                       # 最多連續提醒幾個交易日
AUCTION_SHARE = float(os.environ.get("NOTE_AUCTION_SHARE", "0.25") or 0.25)   # 尾盤集合競價佔全天量
AUCTION_MIN_E8 = float(os.environ.get("NOTE_AUCTION_MIN_E8", "1") or 1)       # 尾盤集合競價金額至少幾億
MI_URLS = (("上市", "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"),
           ("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"))
KINDS = {"auction": "尾盤爆量", "mi": "重大訊息", "disposal": "處置"}
_ID_RE = re.compile(r"[0-9A-Za-z-]{6,64}")
_CODE_RE = re.compile(r"[0-9A-Z]{4,6}")
_HM_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_lock = threading.RLock()
_cache = {"sig": None, "notes": {}, "keys": set()}
on_change = None                    # monitor 設：筆記有變動時呼叫（排一次推上 GitHub）


# ------------------------------------------------------------------ 日期

def _d(x):
    if isinstance(x, dt.date):
        return x
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except (TypeError, ValueError):
        return None


def next_remind_day(now=None):
    """現在寫的筆記，預設從哪個交易日開始提醒：交易日 08:30 前（還沒選股）是今天，其餘是下一個交易日。"""
    now = now or cal.now_tw()
    d = now.date()
    if cal.is_trading_day(d) and now.strftime("%H:%M") < "08:30":
        return d
    return cal.next_trading_day(d)


def view_day(now=None):
    """盤中畫面要看哪一天的提醒：交易日 13:35 前是今天，收盤後、休市日是下一個交易日。"""
    now = now or cal.now_tw()
    d = now.date()
    if cal.is_trading_day(d) and now.strftime("%H:%M") < "13:35":
        return d
    return cal.next_trading_day(d)


def window(start, days):
    """從 start（遇到休市日往後挪到交易日）連續 days 個交易日 → (第一天, 最後一天)。"""
    s = _d(start)
    if not cal.is_trading_day(s):
        s = cal.next_trading_day(s)
    e = s
    for _ in range(max(1, int(days)) - 1):
        e = cal.next_trading_day(e)
    return s, e


# ------------------------------------------------------------------ 公開版：略過個資和自己的交易金額

_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT = r"(?:張|股|元|塊|萬|千|億|[kKwW](?![A-Za-z]))"
_AMT = re.compile(rf"(?:{_NUM}|[一二兩三四五六七八九十百千萬半幾]+)\s*{_UNIT}|(?:NT)?\$\s*\d")
_DIGIT = re.compile(r"\d")
_PII = re.compile("|".join((
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",               # email
    r"(?<![A-Za-z0-9])[A-Za-z][12389A-Da-d]\d{8}(?!\d)",                 # 身分證、居留證
    r"(?<!\d)(?:\+?886[-\s]?|0)9\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)",      # 手機
    r"(?<![\d./])\(?0[2-8]\d?\)?[-\s]?\d{3,4}[-\s]?\d{4}(?!\d)",         # 市話
    r"(?<![\d.,])\d{10,}(?![\d,])",                                      # 帳號、卡號（10 碼以上連續數字）
    r"(?<!\d)\d{4}(?:[ -]\d{4}){3}(?!\d)",                              # 卡號 4-4-4-4
    r"(?<![0-9A-Za-z])[0-9A-Za-z]{4}-\d{7}(?!\d)",                       # 證券帳號：分公司代號-7 碼
    r"帳號|帳戶|戶號|卡號|身分證|身份證|統編|密碼|生日|地址|住址|信箱|e-?mail|LINE\s*ID|姓名|營業員|理專",
    r"(?:電話|手機)\s*[:：]?\s*\d",
    r"(?:市|縣)[一-鿿]{1,4}(?:區|鄉|鎮|市)[一-鿿0-9-]{1,20}號",   # 地址
)), re.I)
_ME = re.compile(r"我|本人|小弟|俺|(?<![A-Za-z])(?:I|[Mm]y)(?![A-Za-z])")
_MINE = re.compile(r"損益|盈虧|已實現|未實現|帳面|本金|手續費|交易稅|證交稅|淨賺|淨賠|淨損|入帳|交割款|保證金|對帳單")
_PNL = re.compile(r"賺|賠|虧|獲利|損失|報酬|輸了|贏了")
_COST = re.compile(r"成本|均價|買價|賣價|進價|出價|成交價|成交金額|庫存|持股|持有|部位|留倉|倉位|張數")
_TRADE = re.compile(r"買(?!盤|超|氣|單|方|壓|點)|賣(?!盤|超|壓|單|方|氣|點)|進場|出場|平倉|回補|補回|放空|做空|做多|加碼|減碼|攤平|停損|停利"
                    r"|下單|委託|掛單|當沖(?!比|率|量|客|族|熱)|空單|多單|砍倉|認賠|追價|追高|接刀|低接")
_PXACT = re.compile(rf"(?<![\d.]){_NUM}\s*(?:進|出|買|賣|空|補)(?!盤|超|壓|單|量|貨|氣|入|現|來|去|口|頭|點|場價|一步)|(?:進|出|買|賣|空|補)(?:在|於)\s*\d|@\s*\d")
# 句子裡有這些主詞／情境，講的是市場、法人、公司、回測，不是自己的交易（但有「我」的照樣略過）
_PUBLIC = re.compile(r"外資|投信|自營|法人|三大|主力|大戶|散戶|分點|隔日沖|券商|融資|融券|借券|集合競價|成交量|總量|量能|大單|ETF|基金|國安|政府"
                     r"|公司|營收|EPS|毛利|股利|配息|增資|庫藏股|董監|內部人|指數|權值|MSCI|富時|期貨|選擇權|台指|大盤|櫃買|族群|類股|買盤|賣盤|賣壓"
                     r"|買超|賣超|出貨|倒貨|市場|美股|特定人|作手|市場派|公司派|回測|統計|勝率|樣本|季報|財報|法說|Q[1-4]", re.I)


def _kind(c):
    """一個子句：'pii' 個資、'me' 自己的交易（有「我」或損益類字眼）、'trade' 交易動作／損益／成本加數字（不是在講法人、公司、回測）、None 可以公開。"""
    if _PII.search(c):
        return "pii"
    if not (_DIGIT.search(c) or _AMT.search(c)):
        return None
    if _ME.search(c) or _MINE.search(c):
        return "me"
    if _PUBLIC.search(c):
        return None
    if _PNL.search(c) or _COST.search(c) or _TRADE.search(c) or _PXACT.search(c):
        return "trade"
    return None


def redact(text, pii_only=False):
    """
    手動筆記 → (公開版文字, 略過幾處)。以子句（，；、→ 分開）為單位換成〔略〕：
      個資（email、電話、身分證、帳號、卡號、地址、姓名…）；
      有數字、又講到自己的交易：「我」、損益／本金／手續費，或沒有法人／公司／回測等主詞的 買賣／進出場／停損／賺賠／成本／持股。
    同一句（。！？換行 分開）只要有一個子句是自己的交易，同句其他帶數字的子句也一起略過（「540 進，2 張，530 出」不會只剩「2 張」）。
    寧可多略：原文留在這台，另一台和 GitHub 上看到的是公開版。
    pii_only = 研究文件（plain 筆記，例如 ETF 換股策略）：只略過個資，策略裡的買賣、停損、價位照留。
    """
    t = str(text or "")
    out, n = [], 0
    for sent in re.split(r"([。！？!?\n])", t):
        if sent in ("。", "！", "？", "!", "?", "\n") or not sent:
            out.append(sent)
            continue
        parts = re.split(r"([，；、→;／]|,(?!\d{3}))", sent)
        kinds = [None if i % 2 else _kind(p) for i, p in enumerate(parts)]
        if pii_only:
            kinds = [k if k == "pii" else None for k in kinds]
        mine = any(k in ("me", "trade") for k in kinds)
        for i, p in enumerate(parts):
            if i % 2 == 0 and (kinds[i] or (mine and _DIGIT.search(p) and not _PUBLIC.search(p))):
                parts[i] = MASK
                n += 1
        out.append("".join(parts))
    s = "".join(out)
    s = re.sub(MASK + r"(?:[，；、→;,／\s]*" + MASK + ")+", MASK, s)    # 連在一起的併成一個
    return s, (s.count(MASK) if n else 0)


# ------------------------------------------------------------------ 存取

def _local_path():
    return config.dev_path(LOG_DIR, LOCAL_STEM, ".jsonl")


def _pub_path():
    return config.dev_path(LOG_DIR, STEM, ".jsonl")


def _read(p, dev):
    rows = []
    try:
        with open(p, encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict):
                    r["_dev"] = dev
                    rows.append(r)
    except OSError:
        pass
    return rows


def _migrate():
    """舊版只有 notes_<裝置>.jsonl（原文）：第一次用新版時搬成 notes-local_<裝置>.jsonl，再產生公開版。
    原文不見了、只剩公開版（例如 logs 被清掉後從 GitHub 拉回來）就拿公開版當原文（內容已經是略過的版本）。"""
    lp, pp = _local_path(), _pub_path()
    if os.path.exists(lp) or not os.path.exists(pp):
        return
    with _lock:
        if os.path.exists(lp):
            return
        rows = _read(pp, "")
        if any(r.get("op") == "add" and not r.get(PUB_MARK) for r in rows):
            os.replace(pp, lp)
        else:
            shutil.copyfile(pp, lp)
        export_public()


def export_public():
    """
    從這台的原文重新產生公開版 notes_<裝置>.jsonl（每天的資料同步會推上 GitHub）。內容沒變就不寫。回路徑。
      手動筆記：text 換成 redact() 的結果（hidden = 略過幾處）；自動偵測的是公開資料，原樣。
      勾「只存這台」的：整則（含它的 不再提醒／刪除）都不放。
      刪掉的：只留空殼（日期、代碼、key，沒有內容），另一台才知道刪了、自動偵測也不會再加一次。
    """
    _migrate()                      # 舊版的原文還在 notes_<裝置>.jsonl：先搬走，不然會被空的公開版蓋掉
    with _lock:
        lp, pp = _local_path(), _pub_path()
        if not os.path.exists(lp):
            return pp               # 這台還沒寫過筆記
        rows = _read(lp, "")
        local_ids = {r.get("id") for r in rows if r.get("op") == "add" and r.get("local")}
        deleted = {r.get("id") for r in rows if r.get("op") == "delete"}
        out = []
        for r in rows:
            if not _ID_RE.fullmatch(str(r.get("id") or "")) or r.get("id") in local_ids:
                continue
            r = {k: v for k, v in r.items() if k not in ("_dev", "hidden", PUB_MARK)}
            if r.get("op") == "add":
                if r["id"] in deleted:
                    r = {k: r[k] for k in ("op", "id", "created", "date", "code", "from", "until", "source", "kind", "key", "at") if k in r}
                    r["text"] = ""
                elif r.get("source") != "auto":
                    r["text"], h = redact(r.get("text"), pii_only=bool(r.get("plain")))
                    r.pop("detail", None)
                    if h:
                        r["hidden"] = h
                r[PUB_MARK] = 1
            elif r.get("op") in ("dismiss", "undismiss", "delete"):
                r[PUB_MARK] = 1
            else:
                continue
            out.append(json.dumps(r, ensure_ascii=False))
        body = "".join(x + "\n" for x in out)
        try:
            with open(pp, encoding="utf-8") as f:
                old = f.read()
        except OSError:
            old = None
        if old != body and (out or old is not None):
            tmp = f"{pp}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(body)
            os.replace(tmp, pp)
        return pp


def _sources():
    """[(裝置, 路徑)]：這台讀原文（notes-local），其他台讀它們推上來的公開版。"""
    me = config.DEVICE_ID
    return [(d, p) for d, p in config.dev_files(LOG_DIR, STEM, ".jsonl") if d != me] + [(me, _local_path())]


def _load():
    """重播各台的紀錄 → ({id: note}, 自動偵測用過的 key)。檔案沒變就用快取。"""
    _migrate()
    files = _sources()
    sig = tuple((p, os.path.getmtime(p), os.path.getsize(p)) for _, p in files if os.path.exists(p))
    if _cache["sig"] == sig and _cache["sig"] is not None:
        return _cache["notes"], _cache["keys"]
    rows = [r for d, p in files for r in _read(p, d)]
    notes, keys, ops = {}, set(), []
    for r in rows:                      # 先收所有新增，再照時間套用 不再提醒 / 刪除（不同電腦的時鐘可能差一點）
        if not _ID_RE.fullmatch(str(r.get("id") or "")):
            continue
        if r.get("op") == "add":
            n = {k: v for k, v in r.items() if k not in ("op", "_dev", "at", PUB_MARK)}
            n["dismissed"], n["deleted"] = None, None
            n["mine"] = r["_dev"] == config.DEVICE_ID
            if n["mine"] and n.get("source") != "auto" and not n.get("local"):
                pub, h = redact(n.get("text"), pii_only=bool(n.get("plain")))   # 這台寫的：附上公開版長什麼樣子（畫面上給你看略過了哪些）
                n.pop("hidden", None)
                if h:
                    n["pub_text"], n["hidden"] = pub, h
            notes[r["id"]] = n
            if r.get("key"):
                keys.add(r["key"])      # 刪掉、不再提醒的也算用過：自動偵測不會再加回來
        elif r.get("op") in ("dismiss", "undismiss", "delete"):
            ops.append(r)
    for r in sorted(ops, key=lambda r: str(r.get("at") or "")):
        n = notes.get(r["id"])
        if not n:
            continue
        if r["op"] == "delete":
            n["deleted"] = r.get("at")
        else:
            n["dismissed"] = r.get("at") if r["op"] == "dismiss" else None
    _cache.update(sig=sig, notes=notes, keys=keys)
    return notes, keys


def _append(rec):
    """寫進這台的原文，再重新產生公開版；有設 on_change（monitor）就通知。"""
    _migrate()
    rec = {**rec, "at": dt.datetime.now().isoformat(timespec="seconds")}
    with _lock:
        with open(_local_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        export_public()
    _cache["sig"] = None
    if on_change:
        try:
            on_change(rec)
        except Exception:
            pass
    return rec


def _clean_text(text, limit=MAX_TEXT):
    t = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = "\n".join(re.sub(r"[ \t　]+", " ", ln).strip() for ln in t.split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t[:limit]


def _hm(x, what):
    """'HH:MM' 或空 → 字串或 None；格式不對丟 ValueError。"""
    if x in (None, ""):
        return None
    t = str(x).strip()
    if len(t) == 4 and t[1] == ":":
        t = "0" + t
    if not _HM_RE.fullmatch(t):
        raise ValueError(f"{what}格式不對：{x}（HH:MM）")
    return t


def add(text, code="", start=None, days=1, date=None, source="manual", kind=None, key=None, name=None, detail=None, now=None, local=False,
        until=None, t_from=None, t_until=None, end_t=None, tag=None, bias=None, plain=False):
    """
    新增一則。code 空白 = 大盤／全市場；start 預設 next_remind_day()；days = 連續提醒幾個交易日；date = 寫在哪一天的復盤。
    自動偵測給 key：同一個 key 加過（就算已經刪掉）就不再加。local = 只存這台（不放進公開版）。回 (note, 是不是新加的)；格式不對丟 ValueError。
    有時效的策略（2026-12-05）：until = 直接給最後一天（取代 days；tw_calendar 不知道未來的休市日，例如 12/25，寫明日期比數交易日準）；
    t_from / t_until = 每天的時段，過了 t_until 那天作廢；end_t = 最後一天幾點作廢；tag / bias = 影響因子（參考、不計分）；
    plain = 研究文件，公開版只略過個資。
    """
    raw = str(text or "")
    t = _clean_text(raw, MAX_TEXT if source == "manual" else 300)
    if not t:
        raise ValueError("內容是空的")
    if source == "manual" and len(raw.strip()) > MAX_TEXT * 2:
        raise ValueError(f"太長了：最多 {MAX_TEXT} 個字")
    c = str(code or "").strip().upper()
    if c in ("-", "大盤"):
        c = ""
    if c and not _CODE_RE.fullmatch(c):
        raise ValueError(f"代碼格式不對：{c}（4～6 碼英數，空白 = 大盤）")
    try:
        days = 1 if days in (None, "") else int(days)
    except (TypeError, ValueError):
        raise ValueError("提醒天數要是數字")
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"提醒天數要在 1～{MAX_DAYS} 個交易日")
    s0 = _d(start) if start else next_remind_day(now)
    if s0 is None:
        raise ValueError(f"日期格式不對：{start}（YYYY-MM-DD）")
    if s0 > dt.date.today() + dt.timedelta(days=400):
        raise ValueError("開始日期太遠了（一年內）")
    s, e = window(s0, days)
    if until:
        e = _d(until)
        if e is None:
            raise ValueError(f"日期格式不對：{until}（YYYY-MM-DD）")
        if e < s:
            raise ValueError(f"最後一天 {e} 在開始日 {s} 之前")
        if (e - s).days > MAX_DAYS * 7 // 5 + 4:
            raise ValueError(f"提醒期間太長（最多約 {MAX_DAYS} 個交易日）")
    t_from, t_until, end_t = _hm(t_from, "開始時間"), _hm(t_until, "作廢時間"), _hm(end_t, "最後一天作廢時間")
    if t_from and t_until and t_from >= t_until:
        raise ValueError(f"時段不對：{t_from}–{t_until}")
    if bias not in (None, "", "long", "short", "warn"):
        raise ValueError(f"bias 只能是 long / short / warn：{bias}")
    notes, keys = _load()
    if key and key in keys:
        old = next((n for n in notes.values() if n.get("key") == key), None)
        return old, False
    nid = f"{dt.datetime.now():%Y%m%d%H%M%S}-{config.DEVICE_ID}-{secrets.token_hex(2)}"
    d = _d(date) or cal.prev_trading_day(s)
    rec = {"op": "add", "id": nid, "created": dt.datetime.now().isoformat(timespec="seconds"), "date": d.isoformat(),
           "code": c, "name": _clean_text(name, 20) if c else "", "text": t, "from": s.isoformat(), "until": e.isoformat(),
           "source": "auto" if source == "auto" else "manual"}
    if kind:
        rec["kind"] = str(kind)[:20]
    if key:
        rec["key"] = str(key)[:120]
    if detail:
        rec["detail"] = _clean_text(detail, 600)
    if local and source != "auto":
        rec["local"] = True
    for k, v in (("t_from", t_from), ("t_until", t_until), ("end_t", end_t)):
        if v:
            rec[k] = v
    if tag:
        rec["tag"] = _clean_text(tag, 16)
        rec["bias"] = bias or "warn"
    if plain and source != "auto":
        rec["plain"] = True
    _append(rec)
    notes, _ = _load()
    return notes.get(nid) or rec, True


def _op(op, nid):
    notes, _ = _load()
    nid = str(nid or "").strip()
    if nid not in notes or notes[nid].get("deleted"):
        raise ValueError(f"找不到這則筆記：{nid}")
    _append({"op": op, "id": nid})
    return _load()[0].get(nid)


def dismiss(nid):
    """不再提醒（自動的也可以）。"""
    return _op("dismiss", nid)


def undismiss(nid):
    return _op("undismiss", nid)


def delete(nid):
    """刪除（寫錯的）。這台的原文檔裡還在；公開版只留空殼（沒有內容），下次同步時 GitHub 上的內容就沒了（但 git 歷史裡還查得到）。"""
    return _op("delete", nid)


def _order(n):
    return (n.get("source") != "manual", n.get("code") or "", n.get("created") or "")


def all_notes(include_deleted=False):
    notes, _ = _load()
    return sorted((dict(n) for n in notes.values() if include_deleted or not n.get("deleted")), key=lambda n: (n.get("from") or "", _order(n)))


def cutoff(n, day):
    """這則在 day（ISO 字串）當天幾點作廢（HH:MM）：每天的 t_until、最後一天的 end_t，取早的；都沒有回 None（照舊到收盤後換天）。"""
    cs = [n.get("t_until")] + ([n.get("end_t")] if day == n.get("until") else [])
    cs = [c for c in cs if c]
    return min(cs) if cs else None


def _md(iso):
    return str(iso or "")[5:10].replace("-", "/")


def when_text(n, day=None, hm=None):
    """時效說明 → (文字, 狀態)。文字像「每天 09:15–10:30」「12/18 13:00–13:20」「12/18 13:30 作廢」；
    hm = 現在幾點（只有 day 是今天才給）：狀態 'wait'（還沒到 t_from）、'live'（時段內／今天會作廢）、''。"""
    tf, tu, et = n.get("t_from"), n.get("t_until"), n.get("end_t")
    if not (tf or tu or et):
        return "", ""
    multi = n.get("from") != n.get("until")
    win = f"{tf}–{tu}" if tf and tu else (f"{tu} 前" if tu else (f"{tf} 起" if tf else ""))
    txt = ("每天 " if multi else _md(n.get("from")) + " ") + win if win else ""
    if et and not (tu and et >= tu):        # 每天的 t_until 比較早的話，最後一天的 end_t 不用另外寫
        txt = (txt + "，" if txt else "") + f"{_md(n.get('until'))} {et} 作廢"
    if hm is None:
        return txt, ""
    cut = cutoff(n, day)
    if tf and hm < tf:
        return txt + f"（{tf} 開始）", "wait"
    if cut:
        m = (int(cut[:2]) * 60 + int(cut[3:])) - (int(hm[:2]) * 60 + int(hm[3:]))
        return txt + (f"（進行中，剩 {m} 分）" if m <= 90 else f"（今天 {cut} 作廢）"), "live"
    return txt, ""


def _timed(n, day, hm):
    t, st = when_text(n, day, hm)
    if t:
        n = {**n, "t_text": t, "t_state": st}
    return n


def active(day=None, now=None):
    """
    day（預設 view_day()）要提醒的：還沒刪、沒按不再提醒、day 在提醒期間內。手動的排前面。
    day 是今天時，過了 cutoff()（每天的 t_until、最後一天的 end_t）就作廢、不列出（策略和它的影響因子一起拿掉）。
    now 給模擬時間（驗證用），預設台灣現在時間。每則附 t_text（時效說明）、t_state（wait / live）。
    """
    now = now or cal.now_tw()
    day = (_d(day) or view_day(now)).isoformat()
    hm = now.strftime("%H:%M") if day == now.date().isoformat() else None
    out = []
    for n in all_notes():
        if n.get("dismissed") or not ((n.get("from") or "") <= day <= (n.get("until") or "")):
            continue
        cut = cutoff(n, day)
        if hm and cut and hm >= cut:
            continue
        out.append(_timed(n, day, hm))
    return sorted(out, key=_order)


def voided(day=None, now=None):
    """day 是今天時，今天已經過了時效、作廢的（復盤第 8 塊列出來，看得到哪些拿掉了）。"""
    now = now or cal.now_tw()
    day = (_d(day) or now.date()).isoformat()
    if day != now.date().isoformat():
        return []
    hm = now.strftime("%H:%M")
    out = []
    for n in all_notes():
        if n.get("dismissed") or not ((n.get("from") or "") <= day <= (n.get("until") or "")):
            continue
        cut = cutoff(n, day)
        if cut and hm >= cut:
            t, _ = when_text(n, day)
            out.append({**n, "t_text": t, "voided_at": cut})
    return sorted(out, key=_order)


def upcoming(day=None):
    """day 之後才開始提醒的（排程）。"""
    day = (_d(day) or view_day()).isoformat()
    return [n for n in all_notes() if not n.get("dismissed") and (n.get("from") or "") > day]


def for_date(date):
    """寫在 date 那天復盤的（含已不再提醒的）。"""
    iso = (_d(date) or dt.date.today()).isoformat()
    return sorted((n for n in all_notes() if n.get("date") == iso), key=_order)


def by_code(notes):
    """[note] → {code: [note]}（大盤的 code 是空字串）。"""
    out = {}
    for n in notes:
        out.setdefault(n.get("code") or "", []).append(n)
    return out


# ------------------------------------------------------------------ 自動偵測

def closing_auction(day, codes):
    """
    day 的收盤集合競價（MIS 收盤後 tv = 最後一盤的量、v = 全天量、t = 最後一盤時間）→ {code: {...}}。
    MIS 的報價日期要是 day、最後一盤在 13:30 以後才算（隔天試撮後就變成新的一天，這時查不到就跳過）。
    """
    import src_mis
    import http_client as http
    import time
    ymd = day.strftime("%Y%m%d")
    codes = [c for c in dict.fromkeys(codes) if c]
    out = {}
    for i in range(0, len(codes), 20):
        part = codes[i:i + 20]
        syms = [f"{ex}_{c}.tw" for c in part for ex in ("tse", "otc")]
        try:
            q = src_mis.fetch(syms)
        except http.HttpError:
            # MIS 偶爾連兩次回空白的 200（12/07 10:50 那次），一天只跑一次，隔 3 秒再試一次
            time.sleep(3)
            q = src_mis.fetch(syms)
        for c, x in q.items():
            if c not in part or x.get("d") != ymd or (x.get("t") or "") < "13:30:00":
                continue
            tv, v, px = x.get("tv") or 0, x.get("v") or 0, x.get("z") or x.get("ref")
            if not v or not px:
                continue
            out[c] = {"name": x.get("name") or "", "tv": tv, "v": v, "share": tv / v, "px": px, "e8": tv * px * 1000 / 1e8,
                      "t": x.get("t"), "chg": (px / x["y"] - 1) * 100 if x.get("y") else None}
    return out


def _roc_date(s):
    s = str(s or "").strip()
    if not re.fullmatch(r"\d{6,7}", s):
        return None
    try:
        return dt.date(int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:]))
    except ValueError:
        return None


def material_info(day, target, codes):
    """證交所 / 櫃買「每日重大訊息」裡，codes 在 day ～ target 之間發的公告 → ([row], [錯誤])。開放資料隔天早上才有前一天的。"""
    import http_client as http
    want, rows, errs = set(codes), [], []
    for mk, url in MI_URLS:
        try:
            j = http.get_json(url, headers={"Accept": "application/json"}, cache_ttl=1800)
        except Exception as e:
            errs.append(f"{mk}重大訊息：{str(e)[:80]}")
            continue
        for r in j if isinstance(j, list) else []:
            r = {str(k).strip(): v for k, v in r.items()}
            code = str(r.get("公司代號") or r.get("SecuritiesCompanyCode") or "").strip()
            d = _roc_date(r.get("發言日期"))
            if code not in want or not d or not (day <= d <= target):
                continue
            hm = str(r.get("發言時間") or "").strip().zfill(6)
            rows.append({"code": code, "name": str(r.get("公司名稱") or r.get("CompanyName") or "").strip(), "date": d,
                         "time": f"{hm[:2]}:{hm[2:4]}", "subject": _clean_text(r.get("主旨"), 300).replace("\n", " "),
                         "detail": _clean_text(r.get("說明"), 600), "rule": str(r.get("符合條款") or "").strip()})
    return rows, errs


def disposal_changes(day, target, codes):
    """codes 裡 target 那天開始處置、或 target 解除處置的 → ([(code, 'start' / 'end', 期間)], [錯誤])。"""
    import src_twse
    import src_tpex
    out, errs = [], []
    states = {}
    for nm, fn in (("上市", src_twse.punish_on), ("上櫃", src_tpex.disposal_on)):
        try:
            states[nm] = (fn(day)[0], fn(target)[0])
        except Exception as e:
            errs.append(f"{nm}處置：{str(e)[:80]}")
    a0 = {c: p for s in states.values() for c, p in s[0].items()}
    a1 = {c: p for s in states.values() for c, p in s[1].items()}
    for c in dict.fromkeys(codes):
        if c in a1 and c not in a0:
            out.append((c, "start", a1[c]))
        elif c in a0 and c not in a1:
            out.append((c, "end", a0[c]))
    return out, errs


def auto_scan(day, codes, monitored=None, names=None):
    """
    day（收盤的交易日）收盤後自動偵測，寫成提醒 target = 下一個交易日的筆記（同一件事只寫一次）。
    codes = 要看的代碼（當天監控的 + 下一個交易日的選股名單）；monitored = 只看處置的那幾檔（預設同 codes）。
    回 {"day", "target", "added": [note], "checked": {種類: 檔數}, "errors": [...]}。
    """
    day = _d(day)
    target = cal.next_trading_day(day)
    codes = [c for c in dict.fromkeys(str(c).strip().upper() for c in codes or []) if _CODE_RE.fullmatch(c)]
    names = dict(names or {})
    added, errs, checked = [], [], {}

    def put(kind, code, text, key, detail=None, name=None):
        n, new = add(text, code=code, start=target, days=1, date=day, source="auto", kind=KINDS[kind], key=key,
                     name=name or names.get(code) or "", detail=detail)
        if new:
            added.append(n)

    # MIS 只有「最近一盤」的報價：day 13:30 收盤後才有收盤那一盤，下一個交易日 08:30 試撮一開始就換成新的一天。
    # 過了這段時間（例如隔天盤中打開復盤）去查只會白打 MIS、每檔都對不上日期，所以直接略過，不當成錯誤
    now = dt.datetime.now()
    auction_ok = dt.datetime.combine(day, dt.time(13, 30)) <= now < dt.datetime.combine(target, dt.time(8, 30))
    if codes and not auction_ok:
        checked["尾盤爆量"] = f"略過（{target:%m/%d} 08:30 後 MIS 已換成新的一天）" if now >= dt.datetime.combine(target, dt.time(8, 30)) \
            else f"略過（{day:%m/%d} 13:30 收盤後才有）"
    elif codes:
        try:
            ca = closing_auction(day, codes)
            checked["尾盤爆量"] = len(ca)
            hits = []
            for c, x in sorted(ca.items(), key=lambda kv: -kv[1]["share"]):
                names.setdefault(c, x["name"])
                if x["share"] >= AUCTION_SHARE and x["e8"] >= AUCTION_MIN_E8:
                    hits.append(c)
                    put("auction", c, f"{day:%m/%d} 尾盤集合競價 {x['tv']:,} 張，佔全天 {x['share'] * 100:.0f}%（約 {x['e8']:.0f} 億）。"
                                      f"這麼大通常是指數調整生效（MSCI、富時、台灣 50）或法人換股：被動買賣只在收盤那一盤，隔天就沒有這股力量",
                        f"auction:{c}:{day.isoformat()}", name=x["name"],
                        detail=f"收盤 {x['px']:g}（{x['chg']:+.1f}%）、全天 {x['v']:,} 張、最後一盤 {x['t']}" if x.get("chg") is not None else None)
            if len(hits) >= 3:      # 好幾檔一起爆量：多半是指數調整生效日（11/30 MSCI：台積電 52%、鴻海 50%、南電 54%）
                who = "、".join(f"{c} {names.get(c) or ''}".strip() for c in hits[:6]) + ("…" if len(hits) > 6 else "")
                put("auction", "", f"{day:%m/%d} 尾盤集合競價多檔爆量（{who}，共 {len(hits)} 檔）：多半是指數調整生效日，收盤價被被動買賣推動",
                    f"auction:market:{day.isoformat()}")
        except Exception as e:
            errs.append(f"尾盤集合競價：{str(e)[:100]}")
    if codes:
        rows, e2 = material_info(day, target, codes)
        errs += e2
        checked["重大訊息"] = len(rows)
        for r in rows:
            names.setdefault(r["code"], r["name"])
            put("mi", r["code"], f"重大訊息 {r['date']:%m/%d} {r['time']}：{r['subject']}",
                f"mi:{r['code']}:{r['date'].isoformat()}:{r['time']}:{r['subject'][:30]}", detail=r["detail"], name=r["name"])
    mon = [c for c in dict.fromkeys(str(c).strip().upper() for c in (monitored if monitored is not None else codes)) if _CODE_RE.fullmatch(c)]
    if mon:
        ch, e3 = disposal_changes(day, target, mon)
        errs += e3
        checked["處置"] = len(mon)
        for c, how, period in ch:
            if how == "start":
                put("disposal", c, f"{target:%m/%d} 起處置（{period}）：分盤撮合，模型不做這檔當沖", f"disposal:{c}:{target.isoformat()}:start")
            else:
                put("disposal", c, f"{target:%m/%d} 解除處置（原本 {period}），恢復一般撮合", f"disposal:{c}:{target.isoformat()}:end")
    return {"day": day.isoformat(), "target": target.isoformat(), "added": added, "checked": checked, "errors": errs}


def monitored_codes(day):
    """day 那天 monitor 紀錄裡出現過的代碼（各台合併）。"""
    out = []
    for _, p in config.dev_files(LOG_DIR, f"monitor_{_d(day):%Y%m%d}", ".jsonl"):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    m = re.search(r'"code": "([0-9A-Z]{4,6})"', line)       # 每列最前面幾個欄位就是 code
                    if m and m.group(1) not in out:
                        out.append(m.group(1))
        except OSError:
            continue
    return out


def screener_codes(res):
    """theme_screener 的結果 → 名單上所有代碼（做空、做多、隔日沖倒貨、兩個觀察名單）。"""
    out = []
    for k in ("short", "long", "nds", "strong", "warrant"):
        for r in (res or {}).get(k) or []:
            if r.get("code") and r["code"] not in out:
                out.append(r["code"])
    return out


# ------------------------------------------------------------------ 文字

def line(n, day=None):
    who = f"{n['code']} {n.get('name') or ''}".strip() if n.get("code") else "大盤"
    src = f"自動·{n.get('kind') or ''}" if n.get("source") == "auto" else ("手動·只存這台" if n.get("local") else ("手動·" + n["kind"] if n.get("kind") else "手動"))
    if n.get("tag"):
        who += f"［{n['tag']}］"
    tt = n.get("t_text") or when_text(n)[0]
    if tt:
        who += f"〔⏱ {tt}〕"
    win = n["from"][5:].replace("-", "/") + ("" if n["from"] == n["until"] else "–" + n["until"][5:].replace("-", "/"))
    tail = f"（{src}，{(n.get('date') or '')[5:].replace('-', '/')} 寫，提醒 {win}" + ("，已不再提醒" if n.get("dismissed") else "") + "）"
    return f"📌 {who}：{n['text'].replace(chr(10), '／')}{tail}"


def print_reminders(day, out=sys.stdout, now=None):
    """選股報表、指令列用：day 要提醒的筆記（已過時效的不印）。沒有就不印。"""
    ns = active(day, now=now)
    if ns:
        print(f"\n📌 提醒（{_d(day):%m/%d}，{len(ns)} 則；盤後筆記，python3 notes.py 管理）", file=out)
        for n in ns:
            print("   " + line(n), file=out)
    return ns


# ------------------------------------------------------------------ 匯入一份策略

def import_file(path, verbose=False):
    """
    匯入一份有時效的策略 JSON（例如 strategies/etf_0050_0056_202612.json）：
      {"key": "etf2612", "kind": "0050/0056 換股", "date": "2026-12-04", "plain": true,
       "notes": [{"id": "1301-factor", "code": "1301", "name": "台塑", "from": "2026-12-07", "until": "2026-12-18",
                  "end_t": "13:30", "t_from": null, "t_until": null, "tag": "0050 新增·偏多", "bias": "long", "text": "…"}, …]}
    每則的 key = 檔案 key + ":" + id，同一個 key 加過（就算刪掉、不再提醒）就不再加，重跑不會重複。回 (新增幾則, 已經有幾則)。
    """
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    base = str(spec.get("key") or "").strip()
    if not base:
        raise ValueError("策略檔要有 key")
    rows = spec.get("notes") or []
    ids = [str(r.get("id") or "") for r in rows]
    if "" in ids or len(set(ids)) != len(ids):
        raise ValueError("每則都要有不重複的 id")
    n_new = n_old = 0
    for r in rows:
        n, new = add(r["text"], code=r.get("code") or "", start=r["from"], until=r.get("until") or r["from"], date=r.get("date") or spec.get("date"),
                     kind=r.get("kind") or spec.get("kind"), key=f"{base}:{r['id']}", name=r.get("name"),
                     t_from=r.get("t_from"), t_until=r.get("t_until"), end_t=r.get("end_t"), tag=r.get("tag"), bias=r.get("bias"),
                     plain=bool(r.get("plain", spec.get("plain"))), local=bool(r.get("local")))
        n_new, n_old = n_new + new, n_old + (not new)
        if verbose:
            print(("＋ " if new else "＝ ") + line(n))
    return n_new, n_old


# ------------------------------------------------------------------ 指令列

def _main(argv):
    args, opt, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            k = a[2:]
            if k in ("days", "from", "codes", "at") and i + 1 < len(argv):
                opt[k] = argv[i + 1]
                i += 1
            else:
                opt[k] = True
        else:
            args.append(a)
        i += 1
    cmd = args[0] if args else "show"
    at = None
    if opt.get("at"):               # 模擬時間：--at 2026-12-18T13:24（驗證時效）
        try:
            at = dt.datetime.fromisoformat(str(opt["at"]))
        except ValueError:
            raise SystemExit(f"--at 格式不對：{opt['at']}（YYYY-MM-DDTHH:MM）")
    if cmd == "show":
        d = view_day(at)
        if at:
            print(f"（模擬時間 {at:%Y-%m-%d %H:%M}）")
        if not print_reminders(d, now=at):
            print(f"{d:%m/%d} 沒有要提醒的筆記")
        gone = voided(d, now=at)
        if gone:
            print(f"\n今天已過時效、作廢（不再顯示）：{len(gone)} 則")
            for n in gone:
                print("   " + line(n))
        up = upcoming(d)
        if up:
            print("\n之後排程：")
            for n in up:
                print("   " + line(n))
    elif cmd == "add":
        if len(args) < 3:
            raise SystemExit('用法：python3 notes.py add <代碼或 -> "內容" [--days N] [--from YYYY-MM-DD]')
        name = ""
        if args[1] not in ("-", "大盤"):
            try:
                import src_mis
                c = args[1].strip().upper()
                name = (src_mis.fetch([f"tse_{c}.tw", f"otc_{c}.tw"]).get(c) or {}).get("name") or ""
            except Exception:
                pass
        n, _ = add(" ".join(args[2:]), code=args[1], start=opt.get("from"), days=opt.get("days") or 1, name=name, local=bool(opt.get("local")))
        print("已加入：" + line(n) + f"\n   id {n['id']}")
        if n.get("local"):
            print("   只存這台，不會推上 GitHub")
        elif n.get("hidden"):
            print(f"   公開版（推上 GitHub、另一台看到的）略過 {n['hidden']} 處：{n['pub_text']}")
        else:
            print("   公開版跟原文一樣（沒有偵測到個資或自己的交易金額）")
    elif cmd == "import":
        if len(args) < 2:
            raise SystemExit("用法：python3 notes.py import <策略.json>")
        n_new, n_old = import_file(args[1], verbose=True)
        print(f"新增 {n_new} 則、已經有的 {n_old} 則（同一個 key 不重複加）")
    elif cmd == "list":
        for n in all_notes(include_deleted=bool(opt.get("all"))):
            if opt.get("all") or not n.get("dismissed"):
                print(f"{n['id']}  " + line(n) + ("  [已刪除]" if n.get("deleted") else ""))
    elif cmd in ("done", "rm", "undo"):
        if len(args) < 2:
            raise SystemExit(f"用法：python3 notes.py {cmd} <id>")
        n = {"done": dismiss, "rm": delete, "undo": undismiss}[cmd](args[1])
        print({"done": "不再提醒：", "rm": "已刪除：", "undo": "恢復提醒："}[cmd] + line(n))
    elif cmd == "public":
        p = export_public()
        rows = _read(p, "")
        print(f"公開版：{p}（{len(rows)} 列；這個檔會跟每天的資料一起推上 GitHub）")
        for r in rows:
            if r.get("op") == "add":
                print(f"  {r['id']}  {r.get('code') or '大盤'}  " + (r.get("text") or "（已刪除，只留空殼）").replace("\n", "／")
                      + (f"  ← 略過 {r['hidden']} 處" if r.get("hidden") else ""))
        local = [n for n in all_notes(include_deleted=True) if n.get("local")]
        if local:
            print(f"只存這台、不在公開版：{len(local)} 則")
    elif cmd == "scan":
        day = _d(args[1]) if len(args) > 1 else None
        if day is None:
            now = cal.now_tw()
            day = now.date() if cal.is_trading_day(now.date()) and now.strftime("%H:%M") >= "13:31" else cal.prev_trading_day(now.date())
        mon = monitored_codes(day)
        codes = [c.strip().upper() for c in str(opt.get("codes") or "").split(",") if c.strip()] or list(mon)
        if not opt.get("codes"):
            try:
                import theme_screener as TS
                res = TS.load_precomputed(want=day.isoformat())
                if res and res.get("date") == day.isoformat():
                    codes += [c for c in screener_codes(res) if c not in codes]
            except Exception as e:
                print(f"（讀選股名單失敗：{str(e)[:80]}，只看監控過的）")
        print(f"自動偵測 {day}（提醒 {cal.next_trading_day(day)}）：{len(codes)} 檔 {'、'.join(codes[:20])}{'…' if len(codes) > 20 else ''}")
        r = auto_scan(day, codes, monitored=mon or codes)
        print("檢查：" + "、".join(f"{k} {v} 檔" for k, v in r["checked"].items()))
        for n in r["added"]:
            print("新增 " + line(n))
        if not r["added"]:
            print("沒有新的事件")
        for e in r["errors"]:
            print("⚠ " + e)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    try:
        _main(sys.argv[1:])
    except ValueError as e:
        raise SystemExit(f"⚠ {e}")
