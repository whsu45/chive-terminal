#!/usr/bin/env python3
"""
盤中通知（2026-11-19 加）：出現建議的進場 / 出場點時，monitor 自己發一聲清脆的「叮」，不用開儀表板網頁、不用一直盯盤。

  進場「叮」（一聲）：開盤策略 09:05 建議的單、你排的單成交
  出場「叮咚」（兩聲，第二聲低一點）：開盤策略接近漲停 / 13:20 回補、你自己的單撤單警告、到停損 / 到目標 / 13:20 還沒平倉
  到價「叮叮叮」（三聲同音，2026-12-31 加）：你在儀表板「即時」區塊設的到價提醒（pxalert.py）
  主訊號（支撐壓力的做空 / 做多）2026-11-27 起只當參考、不出聲（monitor.MAIN_NOTIFY）；DAYTRADE_MAIN_NOTIFY=1 時恢復
  「▶ 建議做空 / 做多」「▶ 掛單成交」叮、訊號結案叮咚。
  被過濾擋掉的、只記錄的觀察（開高放空、⏸ 環境過濾）不出聲。

怎麼發聲（都不用另外安裝東西，也不設排程或開機自動執行）：
  Mac：afplay 播放（系統內建），另外跳系統通知橫幅（osascript display notification；第一次可能要在「系統設定 → 通知」允許）。
  Windows：winsound 播放（Python 內建），終端機印出同一行文字。
  其他系統：有 paplay / aplay 就用，沒有就只印文字。
音效檔第一次用到時用純 Python 產生在 .cache/sounds/（不進 git）。
關掉：環境變數 DAYTRADE_SOUND=0（聲音）、DAYTRADE_BANNER=0（Mac 橫幅），或 monitor.py --no-sound。

尬空強制警報（alarm，2026-12-08 使用者：「要強制通知使用者被尬空的危險」）：急拉到 +7.5%、空單逼近 / 鎖漲停時 monitor 叫這個。
  專用警報聲（高音「嗶嗶嗶」兩組，跟叮 / 叮咚分得出來；不受 MIN_GAP 限制），--no-sound / DAYTRADE_SOUND=0 也照響；
  Mac 系統通知橫幅照跳（不看 DAYTRADE_BANNER）。不跳要按掉的視窗（2026-12-09 使用者：「不要有彈跳視窗，要有即時通知就好」）。
  注意：勿擾 / 專注模式會擋掉橫幅，警報聲照響。真的要關：DAYTRADE_DANGER=0（改回一般叮咚＋橫幅）。

儀表板通知（2026-12-10 使用者：「通知點下去會跑出資料夾」→ 改成儀表板通知）：
  osascript 發的橫幅掛在「工序指令編寫程式」名下，點下去會打開它的開檔視窗。現在每則通知先放進 feed，
  儀表板（瀏覽器允許通知時）用 /api/notify/stream 收、自己跳瀏覽器通知：點了切回儀表板、跳到那一檔；同一檔只留最新一則。
  有儀表板在收時就不跳 Mac 橫幅；送出 3 秒內沒有儀表板回報「跳出來了」（分頁剛關、連線斷了、跳通知失敗）才補 Mac 橫幅。
  沒開儀表板就跟以前一樣。
  聲音照舊由 monitor 播（瀏覽器通知是靜音的，不會響兩次）。DAYTRADE_BANNER=0 一般通知兩種都不跳；尬空警報照跳。

    python3 notify.py           # 試聽：先「叮」（進場），再「叮咚」（出場），Mac 會跳一則測試橫幅
"""
import collections
import json
import math
import os
import re
import secrets
import struct
import subprocess
import sys
import threading
import time
import wave

from config import CACHE_DIR

SOUND_DIR = os.path.join(CACHE_DIR, "sounds")
SR = 44100
KINDS = {"entry": "進場「叮」", "exit": "出場「叮咚」", "kd": "KD 共振「叮叮」", "danger": "尬空警報「嗶嗶嗶」", "price": "到價提醒「叮叮叮」"}
ENABLED = os.environ.get("DAYTRADE_SOUND", "1") != "0"
BANNER = os.environ.get("DAYTRADE_BANNER", "1") != "0"
DANGER = os.environ.get("DAYTRADE_DANGER", "1") != "0"              # 尬空強制警報（--no-sound 也照響）
SOUND_VER = 2            # 改音色就加 1（快取的音效檔名帶版本）
MIN_GAP = 1.5            # 兩聲之間至少隔幾秒（同時好幾檔出訊號時不要疊在一起變成噪音）
_lock = threading.Lock()
_last_play = 0.0

# 儀表板通知的 feed（見檔頭）
FALLBACK_SECS = 3.0      # 送出幾秒內沒有儀表板收到就補 Mac 橫幅
REPLAY_SECS = 60         # 儀表板斷線重連時，補送幾秒內漏掉的
_BOOT = secrets.token_hex(3)                         # 這次程序的代號：monitor 重開後舊的事件編號作廢
_feed = collections.deque(maxlen=200)
_seq = 0
_cond = threading.Condition()
_web_clients = 0
_CODE_RE = re.compile(r"^(\d{4,6}[A-Z]?) ")


BRIGHT = [(1.0, 1.0), (2.0, 0.32), (3.01, 0.12), (4.17, 0.05)]     # 清脆：泛音多
DEEP = [(1.0, 1.0), (2.0, 0.18), (3.0, 0.05)]                         # 低沉：泛音少、以基音為主


def _bell(f0, secs, amp=1.0, parts=BRIGHT, tau=0.32):
    """鈴聲：基音 + 幾個泛音，泛音衰減得比較快；2 ms 起音避免爆音。tau 越大餘音越長。"""
    n = int(SR * secs)
    out = []
    for i in range(n):
        t = i / SR
        att = min(1.0, t / 0.002)
        v = 0.0
        for k, (mul, a) in enumerate(parts):
            v += a * math.exp(-t / (tau / (1 + 0.7 * k))) * math.sin(2 * math.pi * f0 * mul * t)
        out.append(amp * att * v)
    return out


def render(kind):
    """產生音效 → [-1, 1] 的樣本。
    進場：A6（1760 Hz）一聲，清脆。出場：G5（784 Hz）接 C5（523 Hz）的叮咚，低沉、泛音少、餘音長一點（2026-11-19 使用者要出場低沉一點）。"""
    if kind == "entry":
        s = _bell(1760.0, 0.9)
    elif kind == "danger":
        # 尬空警報：A6 短促三聲 ×2 組（每聲 0.12 秒、間隔 0.14 秒，兩組之間停 0.2 秒），明顯比叮 / 叮咚急
        beep = _bell(1760.0, 0.12, parts=[(1.0, 1.0), (2.0, 0.25)], tau=0.08)
        step, gap = int(SR * 0.14), int(SR * 0.2)
        starts = [0, step, 2 * step]
        starts += [3 * step + gap + x for x in starts]
        s = [0.0] * (starts[-1] + len(beep))
        for st in starts:
            for i, x in enumerate(beep):
                s[st + i] += x
    elif kind == "price":
        # 到價提醒（2026-12-31 加，pxalert.py）：C6 同一個音輕快三聲「叮叮叮」，比進場的 A6 低、比 KD 的兩聲多一聲
        one = _bell(1046.5, 0.45, tau=0.14)
        step = int(SR * 0.17)
        s = [0.0] * (2 * step + len(one))
        for k in range(3):
            for i, x in enumerate(one):
                s[k * step + i] += x * (0.8 if k < 2 else 1.0)
    elif kind == "kd":
        # KD 共振（2026-11-26 加）：E6 → G6 兩聲短促的「叮叮」，跟進場的單聲「叮」分得出來；只是提醒，不是進場點
        a = _bell(1318.5, 0.35, tau=0.12)
        b = _bell(1568.0, 0.7, tau=0.22)
        off = int(SR * 0.16)
        s = [0.0] * (off + len(b))
        for i, x in enumerate(a):
            s[i] += x
        for i, x in enumerate(b):
            s[off + i] += 0.9 * x
    else:
        a = _bell(784.0, 1.0, parts=DEEP, tau=0.45)
        b = _bell(523.25, 1.3, parts=DEEP, tau=0.55)
        off = int(SR * 0.28)
        s = [0.0] * (off + len(b))
        for i, x in enumerate(a):
            s[i] += x
        for i, x in enumerate(b):
            s[off + i] += 0.9 * x
    peak = max(abs(x) for x in s) or 1.0
    return [x / peak * 0.6 for x in s]                 # 峰值 −4.4 dBFS，清楚但不刺耳


def sound_path(kind):
    path = os.path.join(SOUND_DIR, f"ding_{kind}_v{SOUND_VER}.wav")
    if not os.path.exists(path):
        os.makedirs(SOUND_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with wave.open(tmp, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes(b"".join(struct.pack("<h", int(x * 32767)) for x in render(kind)))
        os.replace(tmp, path)
    return path


def play(kind):
    """非同步播放，不卡住快迴圈。"""
    path = sound_path(kind)
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform.startswith("win"):
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            for player in ("paplay", "aplay"):
                try:
                    subprocess.Popen([player, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    break
                except FileNotFoundError:
                    continue
    except Exception as e:
        print(f"[通知] 播放失敗：{str(e)[:80]}")


def _as(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _osascript(title, msg):
    if sys.platform != "darwin":
        return
    try:
        subprocess.Popen(["osascript", "-e", f"display notification {_as(msg[:200])} with title {_as(title[:80])}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"[通知] 橫幅失敗：{str(e)[:80]}")


def banner(title, msg):
    """Mac 系統通知橫幅（不開網頁也看得到）；其他系統不做。"""
    if BANNER:
        _osascript(title, msg)


# ------------------------------------------------------------ 儀表板通知（見檔頭）

def web_attach():
    """儀表板開始收通知（/api/notify/stream 連上，而且瀏覽器允許通知）。"""
    global _web_clients
    with _cond:
        _web_clients += 1


def web_detach():
    global _web_clients
    with _cond:
        _web_clients = max(0, _web_clients - 1)


def web_clients():
    return _web_clients


def _fallback(rec):
    """送出 FALLBACK_SECS 秒後還沒有儀表板收到 → 補 Mac 橫幅。"""
    if not rec.get("sent"):
        _osascript(rec["title"], rec["msg"])


def push(kind, title, msg=""):
    """放進 feed 給儀表板。現在有儀表板在收：等它送，沒送到才補 Mac 橫幅；沒有：直接跳 Mac 橫幅。回傳這筆。"""
    global _seq
    m = _CODE_RE.match(str(title))
    with _cond:
        _seq += 1
        rec = {"id": _seq, "ts": time.time(), "kind": kind, "title": str(title), "msg": str(msg or ""), "code": m.group(1) if m else None}
        _feed.append(rec)
        watched = _web_clients > 0
        _cond.notify_all()
    if watched:
        t = threading.Timer(FALLBACK_SECS, _fallback, (rec,))
        t.daemon = True
        t.start()
    else:
        _osascript(rec["title"], rec["msg"])
    return rec


def event_id(rec):
    return f"{_BOOT}-{rec['id']}"


def resume_from(last_event_id):
    """儀表板（重新）連上時從哪一筆之後送：同一次程序、REPLAY_SECS 內漏掉的補送；第一次連上或 monitor 重開過，只送之後的。"""
    boot, _, n = str(last_event_id or "").partition("-")
    with _cond:
        if boot == _BOOT and n.isdigit():
            cut = time.time() - REPLAY_SECS
            older = [r["id"] for r in _feed if r["id"] <= int(n) or r["ts"] < cut]
            return max(older) if older else 0
        return _seq


def wait_feed(after, timeout):
    """等 after 之後的新通知（最多 timeout 秒）→ [rec…]（可能是空的）。"""
    with _cond:
        if not any(r["id"] > after for r in _feed):
            _cond.wait(timeout)
        return [r for r in _feed if r["id"] > after]


def ack(eid):
    """儀表板確認跳出瀏覽器通知了（POST /api/notify/ack）。寫進連線不算數：分頁剛關時寫得進去但沒人收，要頁面回報才算送到。"""
    boot, _, n = str(eid or "").partition("-")
    if boot != _BOOT or not n.isdigit():
        return False
    with _cond:
        rec = next((r for r in _feed if r["id"] == int(n)), None)
    if rec:
        rec["sent"] = True
    return bool(rec)


def sse(rec):
    """一筆通知 → Server-Sent Events 的一段。"""
    data = {k: rec[k] for k in ("kind", "title", "msg", "code", "ts")}
    return f"id: {event_id(rec)}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def alarm(title, msg=""):
    """尬空強制警報：終端機、專用警報聲（不看 ENABLED / MIN_GAP）、通知（儀表板 / Mac 橫幅，不看 BANNER）；不跳視窗。DAYTRADE_DANGER=0 改回一般叮咚。"""
    global _last_play
    if not DANGER:
        return notify("exit", title, msg)
    print(f"[警報] 🚨 {title}" + (f"｜{msg}" if msg else ""))
    with _lock:
        _last_play = time.time()
    play("danger")
    push("danger", title, msg)


def notify(kind, title, msg=""):
    """kind = entry / exit / kd / price。聲音太密時（MIN_GAP 內）只跳通知、不重複發聲；終端機一律印一行。"""
    global _last_play
    print(f"[通知] {({'entry': '🔔', 'kd': '📶', 'price': '🎯'}).get(kind, '🔕')} {title}" + (f"｜{msg}" if msg else ""))
    if ENABLED:
        with _lock:
            now = time.time()
            ok = now - _last_play >= MIN_GAP
            if ok:
                _last_play = now
        if ok:
            play(kind)
    if BANNER:
        push(kind, title, msg)


if __name__ == "__main__" and sys.argv[1:] == ["alarm"]:
    alarm("6140 訊達｜🚨 急拉到 +7.5%（測試）", "這是警報測試，不是真的訊號")
    time.sleep(1.5)
    sys.exit(0)

if __name__ == "__main__":
    print("試聽：進場「叮」")
    play("entry")
    time.sleep(1.6)
    print("試聽：出場「叮咚」")
    play("exit")
    time.sleep(2.0)
    print("試聽：KD 共振「叮叮」")
    play("kd")
    time.sleep(1.2)
    print("試聽：尬空警報「嗶嗶嗶」（整套警報含橫幅：python3 notify.py alarm）")
    play("danger")
    time.sleep(1.6)
    banner("▶ 建議做空 1815 富喬 @122.5（測試）", "停損 124.0，目標 119.0｜這是通知測試，不是真的訊號")
    time.sleep(1.5)
    print(f"音效檔：{sound_path('entry')}、{sound_path('exit')}、{sound_path('kd')}")
