"""只用標準庫的 HTTP 小工具：重試、UA、Referer、簡單檔案快取、網站擋連線時暫停（見 BLOCK_SECS）。"""
import json
import os
import ssl
import time
import hashlib
import http.client as _hc
import urllib.request
import urllib.parse
import urllib.error

from config import CACHE_DIR, HTTP_TIMEOUT, USER_AGENT, load_env


class HttpError(Exception):
    pass


class HostBlocked(HttpError):
    """這個網站最近擋連線，暫停期間直接失敗、不送出請求。"""


# ── 網站擋連線就暫停（每個網站各算各的）──
# 2026-12-01 證交所 www.twse.com.tw 擋了這台電腦：連線一進去就被斷掉（Remote end closed connection without response）。
# 原本每個查詢重試 3 次、一檔要 1.5–2 分鐘，monitor 啟動卡了約 10 分鐘，一直撞牆也可能讓封鎖拖更久。
# 現在：同一個網站連續 DROP_LIMIT 次被直接斷線或回 403，或回 429、或回「太頻繁」的網頁（不是資料），
# 就停用這個網站 BLOCK_SECS 秒，期間的請求直接拋 HostBlocked，不送出。
# 只停那一個網站（網址的主機名）：證交所被擋時，MIS（mis.twse.com.tw）、openapi.twse.com.tw、櫃買、Yahoo、MoneyDJ 照常。
# MIS 是盤中即時報價，只停 60 秒（快迴圈本身另有退避）。逾時、DNS 失敗這類一般網路問題不算，照舊重試。
# 暫停狀態寫進 .cache/http_block.json：重開 monitor、另外跑 prep 也會遵守，不會一重開又去撞。
BLOCK_SECS = 600
BLOCK_SECS_HOST = {"mis.twse.com.tw": 60}
DROP_LIMIT = 2
_BLOCK_FILE = os.path.join(CACHE_DIR, "http_block.json")
_HOSTS = {}            # 主機 → {"drops": 連續被斷幾次, "until": 暫停到（epoch 秒）, "why": 原因}
_FILE_MT = [None]      # 上次讀 _BLOCK_FILE 時的修改時間（別的程式寫了就重讀）
_NAMES = {"www.twse.com.tw": "證交所", "mis.twse.com.tw": "證交所即時報價（MIS）", "openapi.twse.com.tw": "證交所 openapi",
          "www.tpex.org.tw": "櫃買中心", "www.taifex.com.tw": "期交所", "query1.finance.yahoo.com": "Yahoo"}
# 證交所 / 一般 WAF 擋人時回的網頁關鍵字（只在「應該是 JSON 卻不是」時檢查）
_BLOCK_PAGE = ("頻繁", "CANNOT BE ACCESSED", "Too Many Requests", "Request Rejected")


def _host(url):
    return urllib.parse.urlparse(url).netloc.lower()


def _host_name(h):
    return _NAMES.get(h, h)


def _read_block_file():
    try:
        with open(_BLOCK_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _sync_from_file():
    """別的程式（prep、另一個 monitor）記下的暫停也要遵守；檔案沒變就不重讀。"""
    try:
        mt = os.path.getmtime(_BLOCK_FILE)
    except OSError:
        return
    if mt == _FILE_MT[0]:
        return
    _FILE_MT[0] = mt
    now = time.time()
    for h, v in _read_block_file().items():
        try:
            until = float(v.get("until") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if until > now and until > _HOSTS.get(h, {}).get("until", 0):
            _HOSTS.setdefault(h, {"drops": 0}).update(until=until, why=v.get("why") or "擋連線")


def _save_blocks():
    now = time.time()
    d = {h: v for h, v in _read_block_file().items() if isinstance(v, dict) and float(v.get("until") or 0) > now}
    for h, v in _HOSTS.items():
        if v.get("until", 0) > now:
            d[h] = {"until": v["until"], "why": v.get("why")}
    try:
        os.makedirs(os.path.dirname(_BLOCK_FILE), exist_ok=True)
        tmp = _BLOCK_FILE + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, _BLOCK_FILE)
        _FILE_MT[0] = os.path.getmtime(_BLOCK_FILE)
    except Exception:
        pass


def blocked(url_or_host):
    """這個網站正在暫停 → (還剩幾秒, 原因)；沒有 → None。"""
    h = _host(url_or_host) if "/" in url_or_host else url_or_host.lower()
    _sync_from_file()
    v = _HOSTS.get(h)
    if v and v.get("until", 0) > time.time():
        return v["until"] - time.time(), v.get("why") or "擋連線"
    return None


def _blocked_error(h, left, why, url):
    mins = max(1, round(left / 60))
    return HostBlocked(f"{_host_name(h)}暫時擋連線（{why}），約 {mins} 分鐘內不再連：{url.split('?')[0]}")


def _block(h, why, url):
    secs = BLOCK_SECS_HOST.get(h, BLOCK_SECS)
    _HOSTS.setdefault(h, {}).update(until=time.time() + secs, why=why, drops=0)
    _save_blocks()
    print(f"[http] {_host_name(h)}（{h}）擋連線：{why}。{max(1, round(secs / 60))} 分鐘內不再連這個網站，其他網站照常")
    return _blocked_error(h, secs, why, url)


def _block_signal(e):
    """被網站擋的跡象 → ("now" 立刻暫停 / "drop" 算一次, 原因)；逾時、DNS 這類一般網路問題 → None（照舊重試）。"""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 429:
            return "now", "回 429 請求太頻繁"
        if e.code == 403:
            return "drop", "回 403 拒絕連線"
        return None
    r = getattr(e, "reason", e) if isinstance(e, urllib.error.URLError) else e
    if isinstance(r, (_hc.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError)) or "Remote end closed" in str(r):
        return "drop", "連線一進去就被斷掉"
    return None


def _open(url, make_req, retries, timeout):
    """送出請求（含重試）。網站在暫停中就不送；出現被擋的跡象就停止重試、暫停這個網站。"""
    h = _host(url)
    b = blocked(h)
    if b:
        raise _blocked_error(h, b[0], b[1], url)
    last = None
    for i in range(retries + 1):
        try:
            with _OPENER.open(make_req(), timeout=timeout) as r:
                data = r.read()
            if _HOSTS.get(h, {}).get("drops"):
                _HOSTS[h]["drops"] = 0
            return data
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
            last = e
            sig = _block_signal(e)
            if sig:
                v = _HOSTS.setdefault(h, {})
                v["drops"] = v.get("drops", 0) + 1
                if sig[0] == "now" or v["drops"] >= DROP_LIMIT:
                    raise _block(h, sig[1], url) from e
            if i < retries:
                time.sleep(0.8 * (i + 1))
    raise HttpError(_err_text(url, last))


def _ssl_context():
    """
    完整驗證憑證，只是多加信任來源：系統憑證庫 + certifi（有裝的話）+ DAYTRADE_CA_BUNDLE / SSL_CERT_FILE 指定的 PEM。
    公司網路 / 防毒做 HTTPS 檢查時會換上自己的根憑證，把那張根憑證加進來才連得到證交所。
    """
    load_env()   # .env 裡的 DAYTRADE_CA_BUNDLE / DAYTRADE_SSL_NOSTRICT 要在建 context 前讀到（monitor 的 load_env 比 import 晚）
    ctx = ssl.create_default_context()
    # Python 3.13 起預設開 VERIFY_X509_STRICT：憑證鏈裡任一張缺 Subject/Authority Key Identifier 就拒絕
    # （錯誤訊息「Missing Subject Key Identifier」）。公司 HTTPS 檢查的根憑證常缺這欄。
    # 只有明確設 DAYTRADE_SSL_NOSTRICT=1 才關這個旗標（回到 3.12 以前的預設）；憑證鏈、到期日、網域照樣完整驗證。
    if os.environ.get("DAYTRADE_SSL_NOSTRICT") == "1" and hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        print("[http] DAYTRADE_SSL_NOSTRICT=1：已關閉嚴格 X.509 檢查（憑證鏈與網域仍驗證）")
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    for var in ("DAYTRADE_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        p = os.environ.get(var)
        if p and os.path.exists(p):
            try:
                ctx.load_verify_locations(p)
            except Exception as e:
                print(f"[http] 讀不到 {var}={p}：{e}")
    return ctx


_CTX = _ssl_context()

# 帶 cookie 的 opener：MIS 偶爾要先有首頁的 session cookie 才回報價（見 src_mis.fetch 的重試）
import http.cookiejar as _cj
_JAR = _cj.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_JAR), urllib.request.HTTPSHandler(context=_CTX))


def _err_text(url, e):
    """SSL 失敗要把原因印完整（原本只印到「<urlopen error [SSL: 」就被截斷）。"""
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLError) or isinstance(e, ssl.SSLError):
        host = urllib.parse.urlparse(url).netloc
        return (f"{host} SSL 憑證驗證失敗：{getattr(reason, 'verify_message', None) or reason}。"
                f"多半是公司網路或防毒軟體的 HTTPS 檢查：跟 IT 要公司根憑證，設 DAYTRADE_CA_BUNDLE 指向它"
                f"{'；錯誤是缺 Key Identifier 的話，也可在 .env 加 DAYTRADE_SSL_NOSTRICT=1' if 'Key Identifier' in str(getattr(reason, 'verify_message', '') or reason) else ''}"
                f"（見 README「Windows」段）")
    return f"{url}: {e}"


def _cache_path(key):
    return os.path.join(CACHE_DIR, "http", hashlib.md5(key.encode()).hexdigest() + ".bin")


def _cache_fresh(cp, cache_ttl):
    """檔案快取是否仍可用：在 TTL 內，而且是「今天」寫的。
    日資料（月 K、法人、融資）每個交易日都會多一列，昨天 09:18 抓的月 K 到今天 09:00 仍在 24 小時 TTL 內，
    會讓盤前少掉昨天那根 K（6148 2026-11-05 昨收顯示 40.95，實際 44.2），所以跨日一律重抓。"""
    if cache_ttl <= 0 or not os.path.exists(cp):
        return False
    mt = os.path.getmtime(cp)
    if time.time() - mt >= cache_ttl:
        return False
    return time.localtime(mt).tm_yday == time.localtime().tm_yday and time.localtime(mt).tm_year == time.localtime().tm_year


def _full_url(url, params=None):
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params) if params else url


def get(url, params=None, headers=None, referer=None, retries=2, timeout=HTTP_TIMEOUT, cache_ttl=0):
    """GET 回 bytes。cache_ttl>0 時以秒為單位使用檔案快取（日資料用）。"""
    url = _full_url(url, params)
    key = "GET " + url
    cp = _cache_path(key)
    if _cache_fresh(cp, cache_ttl):
        with open(cp, "rb") as f:
            return f.read()
    h = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if referer:
        h["Referer"] = referer
    if headers:
        h.update(headers)
    data = _open(url, lambda: urllib.request.Request(url, headers=h), retries, timeout)
    if cache_ttl > 0:
        os.makedirs(os.path.dirname(cp), exist_ok=True)
        with open(cp, "wb") as f:
            f.write(data)
    return data


def post(url, data, headers=None, referer=None, retries=2, timeout=HTTP_TIMEOUT, cache_ttl=0):
    body = urllib.parse.urlencode(data).encode()
    key = "POST " + url + " " + body.decode()
    cp = _cache_path(key)
    if _cache_fresh(cp, cache_ttl):
        with open(cp, "rb") as f:
            return f.read()
    h = {"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"}
    if referer:
        h["Referer"] = referer
    if headers:
        h.update(headers)
    out = _open(url, lambda: urllib.request.Request(url, data=body, headers=h, method="POST"), retries, timeout)
    if cache_ttl > 0:
        os.makedirs(os.path.dirname(cp), exist_ok=True)
        with open(cp, "wb") as f:
            f.write(out)
    return out


def drop_cache(url, params=None):
    """刪掉 get() 存的這個網址的快取檔（key 跟 get() 一樣是「GET 完整網址」），下次重抓。"""
    try:
        os.remove(_cache_path("GET " + _full_url(url, params)))
    except OSError:
        pass


def get_json(url, params=None, **kw):
    """GET 並解析 JSON。MIS 偶爾回「只有空白行、沒有內容」的 200，這種非 JSON 回應會等 1 秒再試一次。"""
    last = None
    for attempt in range(2):
        raw = get(url, params=params, **kw)
        txt = raw.decode("utf-8", errors="ignore").strip()
        try:
            j = json.loads(txt)
        except json.JSONDecodeError as e:
            last = HttpError(f"{url}: 非 JSON 回應 ({e}; 長度 {len(raw)})")
            if kw.get("cache_ttl"):
                drop_cache(url, params)      # 原本算錯 key，壞掉的回應會被快取一整天
            if any(k in txt[:4000] for k in _BLOCK_PAGE):
                raise _block(_host(url), "回「太頻繁」的網頁、不是資料", url) from e
            time.sleep(1)
            continue
        if kw.get("cache_ttl") and isinstance(j, dict) and "沒有符合條件" in str(j.get("stat") or ""):
            # 證交所「很抱歉，沒有符合條件的資料!」多半是當天資料還沒公布（收盤行情約 14:30、法人約 15:00 後），不能快取：
            # 12/21 01:32 存到的空收盤檔、15:20 存到的空法人檔，讓當天之後再查都拿到「沒有資料」（12/22 修）
            drop_cache(url, params)
        return j
    raise last


def to_float(x, default=None):
    if x is None:
        return default
    s = str(x).replace(",", "").replace("+", "").strip()
    if s in ("", "-", "--", "X", "None", "null"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def to_int(x, default=0):
    v = to_float(x, None)
    return int(v) if v is not None else default
