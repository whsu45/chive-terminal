"""交易日推算：週末與台股休市日表（_TW_HOLIDAYS，證交所公告）內的日子不交易；
其他過去的日期以 TWSE 每日收盤行情 (MI_INDEX) 是否有資料判定（抓得到颱風停市），結果快取；
今天 / 未來不在表內的日子視為交易日（盤中查不到收盤資料）。"""
import datetime as dt
import json
import os

from config import CACHE_DIR
import http_client as http

_CAL_FILE = os.path.join(CACHE_DIR, "trading_days.json")

# ---------------------------------------------------------------- 台股休市日（2026-12-05 加）
# 只列「平日」休市的日子（週末本來就不交易）：國定假日、補假、春節前「市場無交易，僅辦理結算交割作業」的日子。
# 颱風停市沒辦法事先知道，不在表內（過去的日子 MI_INDEX 查得到，會照實判定）。
# 來源：證交所「市場開休市日期」https://www.twse.com.tw/zh/trading/holiday.html
#   （API：https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?date=20270101&response=json）
#   2026（115 年）、2027（116 年）都是證交所正式公告的日期，2026-12-05 抓下來逐筆對過。
# ⚠ 每年要補下一年：證交所通常在年底前公告下一年（人事行政總處 6 月左右先公布政府行政機關辦公日曆表）。
#   表裡沒有的年份，未來日期只排除週末 —— 休市日會被當成交易日（next_trading_day 會錯），記得補。
_TW_HOLIDAYS = {
    2026: [("2026-01-01", "開國紀念日"),
           ("2026-02-12", "春節前無交易（僅結算交割）"), ("2026-02-13", "春節前無交易（僅結算交割）"),
           ("2026-02-16", "農曆春節"), ("2026-02-17", "農曆春節"), ("2026-02-18", "農曆春節"), ("2026-02-19", "農曆春節"),
           ("2026-02-20", "農曆春節補假"), ("2026-02-27", "和平紀念日補假"),
           ("2026-04-03", "兒童節補假"), ("2026-04-06", "民族掃墓節補假"),
           ("2026-05-01", "勞動節"), ("2026-06-19", "端午節"), ("2026-09-25", "中秋節"), ("2026-09-28", "教師節"),
           ("2026-10-09", "國慶日補假"), ("2026-10-26", "臺灣光復節補假"), ("2026-12-25", "行憲紀念日")],
    2027: [("2027-01-01", "開國紀念日"),
           ("2027-02-02", "春節前無交易（僅結算交割）"), ("2027-02-03", "春節前無交易（僅結算交割）"),
           ("2027-02-04", "農曆除夕"), ("2027-02-05", "農曆春節"), ("2027-02-08", "農曆春節"),
           ("2027-02-09", "農曆春節補假"), ("2027-02-10", "農曆春節補假"),
           ("2027-03-01", "和平紀念日補假"), ("2027-04-05", "民族掃墓節"), ("2027-04-06", "兒童節補假"),
           ("2027-04-30", "勞動節補假"), ("2027-06-09", "端午節"), ("2027-09-15", "中秋節"), ("2027-09-28", "教師節"),
           ("2027-10-11", "國慶日補假"), ("2027-10-25", "臺灣光復節"),
           ("2027-12-24", "行憲紀念日補假"), ("2027-12-31", "開國紀念日補假（2028-01-01 週六）")],
}
_HOLIDAY = {dt.date.fromisoformat(d): name for rows in _TW_HOLIDAYS.values() for d, name in rows}


def tw_holiday(d: dt.date):
    """d 在台股休市日表內就回假日名稱，否則 None（不看週末）。"""
    return _HOLIDAY.get(d)


def has_holiday_table(year: int) -> bool:
    """這一年的休市日表有沒有建；沒有時未來日期只排除週末。"""
    return year in _TW_HOLIDAYS


def _load():
    if os.path.exists(_CAL_FILE):
        with open(_CAL_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save(d):
    with open(_CAL_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f)


def is_trading_day(d: dt.date) -> bool:
    if d.weekday() >= 5 or d in _HOLIDAY:
        return False  # 週末、證交所公告的休市日（先查表：舊快取有幾天休市日在查詢失敗時被存成 True）
    if d >= dt.date.today():
        return True  # 今天/未來：盤中查不到收盤資料，不在休市日表內的視為交易日
    cal = _load()
    k = d.strftime("%Y%m%d")
    if k in cal:
        return cal[k]
    try:
        j = http.get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                          params={"date": k, "type": "MS", "response": "json"}, cache_ttl=86400 * 30)
        ok = j.get("stat") == "OK"
    except http.HttpError:
        ok = True
    cal[k] = ok
    _save(cal)
    return ok


def is_trading_date_str(s) -> bool:
    """紀錄裡的日期字串（2026-11-07 或 20261107）是不是交易日；讀紀錄時用來丟掉週末 / 休市日的假資料。
    舊版 monitor 週末照樣跑，拿凍結的報價發了一堆假訊號（11/07、11/08）。格式不對或查不到時當作交易日（不誤刪）。"""
    try:
        s = str(s).replace("-", "")[:8]
        d = dt.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except (ValueError, TypeError):
        return True
    try:
        return is_trading_day(d)
    except Exception:
        return d.weekday() < 5


def prev_trading_day(d: dt.date, n=1) -> dt.date:
    cur = d
    while n > 0:
        cur -= dt.timedelta(days=1)
        if is_trading_day(cur):
            n -= 1
    return cur


def last_n_trading_days(ref: dt.date, n: int, include_ref=False):
    out = []
    cur = ref if include_ref else prev_trading_day(ref)
    while len(out) < n:
        if is_trading_day(cur):
            out.append(cur)
        cur -= dt.timedelta(days=1)
    return out


def next_trading_day(d: dt.date) -> dt.date:
    cur = d + dt.timedelta(days=1)
    while not is_trading_day(cur):
        cur += dt.timedelta(days=1)
    return cur


def roc_period(s):
    """處置期間字串「115/11/04～115/11/10」（民國年；上市用全形 ～、上櫃用 ~）→ (起日, 迄日)；解析不了回 None。"""
    import re
    m = re.findall(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", str(s or ""))
    if len(m) < 2:
        return None
    try:
        a, b = (dt.date(int(y) + 1911, int(mo), int(dd)) for y, mo, dd in m[:2])
        return (a, b) if a <= b else None
    except ValueError:
        return None


def period_state(period, day):
    """處置期間相對於 day：'active'（當天在期間內）/ 'future'（還沒開始）/ 'past'（已經結束）/ 'unknown'（字串解析不了）。"""
    p = roc_period(period)
    if not p:
        return "unknown"
    return "past" if day > p[1] else "future" if day < p[0] else "active"


def today_tw() -> dt.date:
    return (dt.datetime.utcnow() + dt.timedelta(hours=8)).date()


def now_tw() -> dt.datetime:
    return dt.datetime.utcnow() + dt.timedelta(hours=8)
