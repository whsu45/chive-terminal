import time
from datetime import datetime, timezone
from .utils import DATA_SOURCES


def fetch_us_indices(session):
    symbols = {'DJI': '^DJI', 'IXIC': '^IXIC', 'SOX': '^SOX'}
    us_data_by_date = {}
    headers = {'User-Agent': 'Mozilla/5.0'}
    base_url = DATA_SOURCES["yahoo_finance"]["chart_api_url"]

    for key, symbol in symbols.items():
        url = f"{base_url.format(symbol=symbol)}?interval=1d&range=2mo"
        try:
            resp = session.get(url, headers=headers, timeout=5)
            if resp.status_code == 200:
                res_json = resp.json()
                result = res_json.get('chart', {}).get('result', [])[0]
                timestamps = result.get('timestamp', [])
                quote = result.get('indicators', {}).get('quote', [])[0]
                closes = quote.get('close', [])
                opens = quote.get('open', [])

                for idx in range(len(timestamps)):
                    if idx < len(closes) and closes[idx] is not None:
                        ts = timestamps[idx]
                        date_dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                        date_str = date_dt.strftime("%Y/%m/%d")

                        c_price = closes[idx]
                        o_price = opens[idx] if idx < len(opens) and opens[idx] is not None else c_price
                        prev_c = closes[idx - 1] if idx > 0 and closes[idx - 1] is not None else o_price

                        pt_change = c_price - prev_c
                        pt_str = f"+{pt_change:.0f}" if pt_change > 0 else f"{pt_change:.0f}"

                        if date_str not in us_data_by_date:
                            us_data_by_date[date_str] = {}

                        us_data_by_date[date_str][key] = {
                            "pts": pt_str,
                            "raw_pts": pt_change
                        }
        except Exception as e:
            print(f"Fetch US index {symbol} error: {e}")

    return us_data_by_date


def get_us_info_for_date(us_data_by_date, prev_date_str):
    if prev_date_str in us_data_by_date:
        return us_data_by_date[prev_date_str]
    avail = sorted([d for d in us_data_by_date.keys() if d <= prev_date_str], reverse=True)
    if avail:
        return us_data_by_date[avail[0]]
    return {}


MA_PERIOD = 20


def _attach_ma_and_trim(ohlc_list, months=3):
    """
    以完整抓到的日 K 計算月線 (20 日收盤均線)，再裁成近 N 個月。
    多抓的前段歷史讓圖表第一根 K 棒就有月線，不會前 20 根空白。
    """
    closes = [d["close"] for d in ohlc_list]
    for i, d in enumerate(ohlc_list):
        d["ma20"] = round(sum(closes[i - MA_PERIOD + 1:i + 1]) / MA_PERIOD, 1) if i >= MA_PERIOD - 1 else None
    if not ohlc_list:
        return ohlc_list
    last = datetime.strptime(ohlc_list[-1]["time"], "%Y-%m-%d")
    y, m = last.year, last.month - months
    if m <= 0:
        y, m = y - 1, m + 12
    cutoff = f"{y:04d}-{m:02d}-{min(last.day, 28):02d}"
    return [d for d in ohlc_list if d["time"] >= cutoff]


def fetch_twse_turnover(session, start_date, end_date):
    """
    證交所「每日市場成交資訊」(FMTQIK)：回傳 {YYYY-MM-DD: 成交金額(元)}，涵蓋 start_date～end_date 的月份。
    Yahoo 的 ^TWII 成交量和證交所對不上（2026/11/24 Yahoo 301 萬、證交所 4,326 億元），台股量能以證交所為準。
    一個月一次請求、間隔 1 秒；證交所擋連線或回傳異常就停，圖上那幾天不畫量。
    """
    out = {}
    url = DATA_SOURCES.get("twse", {}).get("market_turnover_url", "https://www.twse.com.tw/exchangeReport/FMTQIK")
    y, m = int(start_date[:4]), int(start_date[5:7])
    end_y, end_m = int(end_date[:4]), int(end_date[5:7])
    first = True
    while (y, m) <= (end_y, end_m):
        if not first:
            time.sleep(1)
        first = False
        try:
            resp = session.get(url, params={"response": "json", "date": f"{y:04d}{m:02d}01"},
                               headers={'User-Agent': 'Mozilla/5.0'}, timeout=10)
            body = resp.json() if resp.status_code == 200 else {}
        except Exception as e:
            print(f"TWSE 成交金額抓取失敗 {y}-{m:02d}: {e}")
            break
        if body.get("stat") != "OK":
            # 本月第一個交易日開盤前還沒資料屬正常；其他情況多半是被擋，停止
            if (y, m) != (end_y, end_m):
                print(f"TWSE 成交金額沒有資料 {y}-{m:02d}: {body.get('stat')}")
                break
        for row in body.get("data", []):
            try:
                ry, rm, rd = (int(x) for x in row[0].split("/"))
                out[f"{ry + 1911:04d}-{rm:02d}-{rd:02d}"] = int(row[2].replace(",", ""))
            except (ValueError, IndexError, AttributeError):
                continue
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _finish_ohlc(session, ohlc_list, is_tw):
    data = _attach_ma_and_trim(ohlc_list)
    if is_tw and data:
        # 台股量能改用證交所成交金額（元）；抓不到的日子留空、不畫
        turnover = fetch_twse_turnover(session, data[0]["time"], data[-1]["time"])
        for d in data:
            d["vol"] = turnover.get(d["time"])
    return data


def fetch_ohlc_3m(session, symbol):
    ohlc_list = []
    headers = {'User-Agent': 'Mozilla/5.0'}

    is_tw = "TW" in symbol or "TAIEX" in symbol
    yf_symbol = "^TWII" if is_tw else "^IXIC"
    base_url = DATA_SOURCES["yahoo_finance"]["chart_api_url"]
    url = f"{base_url.format(symbol=yf_symbol)}?interval=1d&range=6mo"  # 多抓 3 個月供月線暖機
    try:
        resp = session.get(url, headers=headers, timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            result = data.get('chart', {}).get('result', [])[0]
            timestamps = result.get('timestamp', [])
            quote = result.get('indicators', {}).get('quote', [])[0]
            opens = quote.get('open', [])
            highs = quote.get('high', [])
            lows = quote.get('low', [])
            closes = quote.get('close', [])

            for i in range(len(timestamps)):
                if (i < len(opens) and opens[i] is not None and
                        i < len(highs) and highs[i] is not None and
                        i < len(lows) and lows[i] is not None and
                        i < len(closes) and closes[i] is not None):
                    ts = timestamps[i]
                    date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

                    ohlc_list.append({
                        "time": date_str,
                        "open": round(opens[i], 1),
                        "high": round(highs[i], 1),
                        "low": round(lows[i], 1),
                        "close": round(closes[i], 1)
                    })
            if len(ohlc_list) > 10:
                return _finish_ohlc(session, ohlc_list, is_tw)
    except Exception as e:
        print(f"Yahoo OHLC fetch error for {yf_symbol}: {e}")

    stooq_symbol = "^TWII" if "TW" in symbol or "TAIEX" in symbol else "^IXIC"
    stooq_base_url = DATA_SOURCES["stooq"]["daily_csv_url"]
    stooq_url = f"{stooq_base_url}?s={stooq_symbol}&i=d"
    ohlc_list = []
    try:
        resp = session.get(stooq_url, headers=headers, timeout=5)
        if resp.status_code == 200 and "Date,Open" in resp.text:
            lines = resp.text.strip().split('\n')[1:]
            for line in lines[-130:]:
                parts = line.split(',')
                if len(parts) >= 5:
                    date_str, o, h, l, c = parts[0], parts[1], parts[2], parts[3], parts[4]
                    if all(x.replace('.', '').isdigit() for x in [o, h, l, c]):
                        ohlc_list.append({
                            "time": date_str,
                            "open": round(float(o), 1),
                            "high": round(float(h), 1),
                            "low": round(float(l), 1),
                            "close": round(float(c), 1)
                        })
            if len(ohlc_list) > 10:
                return _finish_ohlc(session, ohlc_list, is_tw)
    except Exception as e:
        print(f"Stooq OHLC fetch error for {stooq_symbol}: {e}")

    return ohlc_list


def get_stock_price(session, code, price_cache):
    if not code or code in price_cache:
        return price_cache.get(code)

    headers = {'User-Agent': 'Mozilla/5.0'}
    base_url = DATA_SOURCES["yahoo_finance"]["chart_api_url"]

    for suffix in ['.TW', '.TWO']:
        sym = f"{code}{suffix}"
        url = f"{base_url.format(symbol=sym)}?interval=1d&range=1d"
        try:
            resp = session.get(url, headers=headers, timeout=3)
            if resp.status_code == 200:
                data = resp.json()
                res = data.get('chart', {}).get('result', [])
                if res:
                    meta = res[0].get('meta', {})
                    price = meta.get('regularMarketPrice')
                    if price is not None:
                        price_cache[code] = round(price, 2)
                        return price_cache[code]
        except Exception:
            pass

    price_cache[code] = None
    return None