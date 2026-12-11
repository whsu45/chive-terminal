#!/usr/bin/env python3
"""
把每天本機拿到的資料 commit 回 GitHub：
  logs/*.jsonl、logs/*.json（monitor 估算紀錄、警示/訊號結果、交戰紀錄；每台電腦一個裝置 ID 後綴，兩台不會撞檔）、.cache/daily_*.json（盤前資料）、.cache/calibration_*.json
  logs/notes_*.jsonl（盤後筆記的公開版：個資和自己的交易金額已換成〔略〕，見 notes.py；.env 設 NOTES_SYNC=0 就不推）
  logs/traded_*.json（哪天哪幾檔在持倉面板有成交，只有日期和代碼，不帶價格、張數、方向、損益；每次同步前從 trades.jsonl 重新產生，
  給隔天選股頁「昨天監控過」標出有成交的，另一台 pull 下來也看得到；2026-12-11 加）
不碰 .env、.cache/http/（原始 HTTP 快取 450MB）、.cache/ticks/、logs/trades.jsonl（你的實際交易，個人資料）、
logs/notes-local_*.jsonl（盤後筆記的原文，只留這台）。
    python3 sync_logs.py            # add + commit + push
    python3 sync_logs.py --no-push  # 只 commit
    python3 sync_logs.py --notes    # 只推盤後筆記的公開版（monitor 在筆記改完 5 分鐘後會自己跑）
monitor.py 收盤後（13:35）會自動跑一次；環境變數 LOG_SYNC=0 關掉。
只 commit 這裡加的資料檔（git commit -- 檔名），你自己 git add 了一半的程式不會被一起 commit 進去。
"""
import os
import re
import sys
import glob
import subprocess
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
PRIVATE = {"trades.jsonl"}   # 持倉面板的實際交易紀錄：repo 是公開的，不推（也在 .gitignore）
LOCAL_RE = re.compile(r"notes-local(_[a-z0-9-]+)?\.jsonl")   # 盤後筆記原文：只留這台（也在 .gitignore）
NOTES_RE = re.compile(r"notes(_[a-z0-9-]+)?\.jsonl")         # 盤後筆記公開版


def _notes_sync():
    try:
        from config import load_env
        load_env()
    except Exception:
        pass
    return os.environ.get("NOTES_SYNC", "1") != "0"


def _notes_public_ok(path):
    """公開版每一列都有 pub: 1。沒標的（還沒轉成公開版的舊原文檔）不推。"""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            return all(json.loads(ln).get("pub") == 1 for ln in f if ln.strip())
    except (OSError, ValueError, AttributeError):
        return False


def git(*args, check=True):
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return (r.stdout or "").strip()


def main(push=True, notes_only=False):
    root = git("rev-parse", "--show-toplevel")
    sync_notes = _notes_sync()
    if sync_notes:
        try:        # 從原文重新產生這台的公開版（規則改過也會套用到舊筆記）
            sys.path.insert(0, HERE)
            import notes as _notes
            _notes.export_public()
        except Exception as e:
            print(f"盤後筆記公開版沒更新：{str(e)[:120]}")
    if not notes_only:
        try:        # 有成交的代碼公開版（history.export_traded：只有日期和代碼）
            sys.path.insert(0, HERE)
            import history as _history
            _history.export_traded()
        except Exception as e:
            print(f"有成交的代碼沒更新：{str(e)[:120]}")
    paths = []
    pats = ("logs/notes_*.jsonl",) if notes_only else ("logs/*.jsonl", "logs/*.json", ".cache/daily_*.json", ".cache/calibration_*.json", "model_params.json")
    for pat in pats:
        for p in glob.glob(os.path.join(HERE, pat)):
            b = os.path.basename(p)
            if b in PRIVATE or LOCAL_RE.fullmatch(b):
                continue
            if NOTES_RE.fullmatch(b):
                if not sync_notes:
                    continue
                if not _notes_public_ok(p):
                    print(f"{b} 不是公開版格式（還有沒略過的原文），這次不推"); continue
            paths.append(os.path.relpath(p, root))
    if not paths:
        print("沒有資料檔"); return 0
    subprocess.run(["git", "add", "--", *paths], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    staged = (subprocess.run(["git", "diff", "--cached", "--name-only", "--", *paths], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout or "").split()
    if not staged:
        print("資料沒有變動，不用 commit"); return 0
    today = dt.date.today().isoformat()
    names = sorted({os.path.basename(p) for p in staged})
    kind = "盤後筆記（公開版）" if notes_only else "資料"
    msg = f"day_trading {kind} {today}：{', '.join(names[:6])}{'…' if len(names) > 6 else ''}（{len(staged)} 檔）"
    r = subprocess.run(["git", "commit", "-q", "-m", msg, "--", *staged], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"commit 失敗：{r.stderr.strip()[:200]}"); return 1
    sha = (subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout or "").strip()
    print(f"已 commit {sha}：{msg}")
    if push:
        r = subprocess.run(["git", "push"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if r.returncode != 0 and ("non-fast-forward" in (r.stderr + r.stdout) or "fetch first" in (r.stderr + r.stdout)):
            # GitHub Actions 每天會自動 commit data/*.json，先把遠端拉下來 rebase 再推
            pr = subprocess.run(["git", "pull", "--rebase", "--autostash", "-q"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            if pr.returncode != 0:
                # 常見原因：兩台機器同一天都寫了同一個 logs 檔。不要把 repo 卡在 rebase 中途，退回去、commit 留在本機
                subprocess.run(["git", "rebase", "--abort"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
                print(f"遠端有新 commit 且 rebase 衝突（多半是另一台也推了同一天的 logs），已取消 rebase，commit 留在本機請手動合併："
                      f"{(pr.stderr or pr.stdout).strip()[:200]}"); return 1
            r = subprocess.run(["git", "push"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if r.returncode != 0:
            print(f"push 失敗（commit 已留在本機，下次再推）：{(r.stderr or r.stdout).strip()[:200]}"); return 1
        print("已 push 到 GitHub")
    return 0


if __name__ == "__main__":
    sys.exit(main(push="--no-push" not in sys.argv, notes_only="--notes" in sys.argv))
