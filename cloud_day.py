"""클라우드(GitHub Actions)용 하루 실행기 — 예약 실행이 늦게 시작돼도 놓치지 않게, 켜진 뒤 목표 시각까지 기다렸다가 수집.

하루 목표 (ET): 10:00(방식 D), 13:00(방식 E), 15:50(방식 A·B·C) 호가 수집 → 16:15 정산(paper_spx).
- 각 목표는 '목표-5분 ~ 목표+30분(16:00 넘지 않음)' 안에 SPX 스냅샷이 있으면 이미 한 것으로 보고 건너뜀
- 그 창이 지났으면 놓친 것으로 건너뜀. 이 작업의 시간 한도(5시간 40분) 안에 못 닿는 목표는 다음 작업에 넘김
- 수집·정산할 때마다 data/ 를 커밋·푸시해서 다음 작업이 이어받음 (--no-push 면 커밋 안 함)
GitHub Actions 는 한 번에 하나만 돌게(concurrency) 해서 SQLite 파일 충돌이 없게 함.
"""
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import collector

HERE = Path(__file__).resolve().parent
DB = HERE / "data" / "quotes.db"
ET = ZoneInfo("America/New_York")
TARGETS = ["10:00", "13:00", "15:50"]
SETTLE = (16, 15)
BUDGET = timedelta(hours=5, minutes=40)
PUSH = "--no-push" not in sys.argv


def now():
    return datetime.now(timezone.utc).astimezone(ET)


def window(at):
    h, m = map(int, at.split(":"))
    t = now().replace(hour=h, minute=m, second=0, microsecond=0)
    return t, t - timedelta(minutes=5), min(t + timedelta(minutes=30), t.replace(hour=16, minute=0))


def done(con, lo, hi):
    return con.execute("SELECT COUNT(*) FROM snapshots WHERE und='SPX' AND ts_et >= ? AND ts_et < ?",
                       (lo.strftime("%Y-%m-%d %H:%M"), hi.strftime("%Y-%m-%d %H:%M"))).fetchone()[0] > 0


def push(msg):
    if not PUSH:
        return
    git = lambda *a: subprocess.run(["git", *a], cwd=HERE, check=False, capture_output=True, text=True)  # noqa: E731
    files = [f for f in ("data/quotes.db", "data/paper_spx_ledger.csv") if (HERE / f).exists()]   # 없는 파일이 섞이면 git add 전체가 실패함
    r = git("add", *files)
    if r.returncode != 0:
        print("  git add 실패:", r.stderr.strip()[:300])
    if git("diff", "--cached", "--quiet").returncode == 0:
        print("  저장할 변경 없음")
        return
    r = git("commit", "-m", msg)
    if r.returncode != 0:
        print("  git commit 실패:", (r.stderr or r.stdout).strip()[:300])
        return
    for _ in range(3):
        p, q = git("pull", "--rebase", "--quiet"), None
        if p.returncode == 0:
            q = git("push", "--quiet")
            if q.returncode == 0:
                print(f"  저장소에 기록: {msg}")
                return
        print("  저장 재시도:", ((q or p).stderr or "").strip()[:300])
        time.sleep(10)
    print("  저장소 기록 실패 (다음 작업에서 다시 시도)")


def sleep_until(t):
    wait = (t - now()).total_seconds()
    if wait > 0:
        print(f"[{now():%H:%M} ET] {t:%H:%M} ET 까지 {wait / 60:.0f}분 기다립니다", flush=True)
        time.sleep(wait)


def main():
    start = now()
    end = start + BUDGET
    print(f"[{start:%Y-%m-%d %H:%M} ET] 시작, 이 작업은 {end:%H:%M} ET 까지", flush=True)
    if start.weekday() < 5:
        DB.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB)
        con.executescript(collector.SCHEMA)
        for at in TARGETS:
            t, lo, hi = window(at)
            if done(con, lo, hi):
                print(f"  {at} ET: 이미 수집함")
                continue
            if now() >= hi:
                print(f"  {at} ET: 시간이 지나 놓침")
                continue
            if t > end:
                print(f"  {at} ET: 이 작업 시간 안에 못 닿아 다음 작업에 넘김")
                break
            sleep_until(t)
            collector.collect(con, datetime.now(timezone.utc))
            push(f"수집 {now():%Y-%m-%d} {at} ET")
        con.close()
        s = now().replace(hour=SETTLE[0], minute=SETTLE[1], second=0, microsecond=0)
        if now() < s <= end:
            sleep_until(s)
    if now().hour * 60 + now().minute >= SETTLE[0] * 60 + SETTLE[1] or start.weekday() >= 5:
        import paper_spx
        paper_spx.main()
        push(f"정산 {now():%Y-%m-%d}")


if __name__ == "__main__":
    main()
