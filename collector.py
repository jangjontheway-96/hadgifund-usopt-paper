"""미국 지수옵션 실제 호가 수집기 (XSP, SPY) — 1일물 아이언 플라이 '실제 보험료' 확인용.

데이터: yfinance(야후) 공개 시세, 약 15분 지연. 계좌·키 필요 없음. 주문 기능 없음.
저장: usopt/data/quotes.db (SQLite)
  snapshots : 수집 시각마다 기초자산 가격과 VIX1D
  quotes    : 만기 가까운 3개(0·1·2일물 등), 등가격 ± 예상 움직임 4배 안쪽 행사가의 매수·매도 호가
  flies     : 그 시각에 등가격 매도 + 예상움직임×2 날개로 짰을 때
              중간가 보험료 / 실제 보험료(매도는 bid, 매수는 ask) / 모델 보험료(블랙숄즈, 변동성=VIX1D, 같은 행사가)
실행:
  --once   : 한 번만 수집 (장 시간 아니어도 --force 와 함께 시험용)
  --loop   : 미국 장 시간 동안 30분마다 + 장 마감 10분 전 1번 수집하고, 장이 끝나면 종료
             (launchd 가 한국 시간 밤에 caffeinate 와 함께 실행)
"""
import argparse
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from math import erf, log, sqrt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import yfinance as yf

HERE = Path(__file__).resolve().parent
ET = ZoneInfo("America/New_York")
UNDERLYINGS = {"XSP": "^XSP", "SPX": "^SPX", "SPY": "SPY"}   # 이름: 야후 옵션 티커 (SPX 는 데일리 SPXW 만 씀)
N_EXPIRIES, BAND_EM, WING_EM = 3, 4.0, 2.0
OPEN, CLOSE = (9, 35), (16, 0)
SNAP_EVERY_MIN, LAST_SNAP = 30, (15, 50)

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (ts_utc TEXT, ts_et TEXT, und TEXT, spot REAL, vix1d REAL, PRIMARY KEY (ts_utc, und));
CREATE TABLE IF NOT EXISTS quotes (ts_utc TEXT, und TEXT, expiry TEXT, cp TEXT, strike REAL, bid REAL, ask REAL,
    last REAL, iv REAL, volume REAL, oi REAL, PRIMARY KEY (ts_utc, und, expiry, cp, strike));
CREATE TABLE IF NOT EXISTS flies (ts_utc TEXT, und TEXT, expiry TEXT, dte_days REAL, spot REAL, vix1d REAL,
    atm REAL, k_put REAL, k_call REAL, mid_credit REAL, real_credit REAL, model_credit REAL,
    PRIMARY KEY (ts_utc, und, expiry));
CREATE TABLE IF NOT EXISTS errors (ts_utc TEXT, und TEXT, msg TEXT);
"""


def N(x):
    return 0.5 * (1 + erf(x / sqrt(2)))


def bs(s, k, sig, t, cp):
    sd = sig * sqrt(t)
    d1 = (log(s / k) + 0.5 * sd * sd) / sd
    c = s * N(d1) - k * N(d1 - sd)
    return c if cp == "C" else c - s + k   # 금리 0 가정


def trading_days_left(now_et, expiry):
    """지금부터 만기일 장 마감까지 남은 거래일 수(오늘 남은 장 비율 + 사이 평일)."""
    close_today = now_et.replace(hour=CLOSE[0], minute=CLOSE[1], second=0, microsecond=0)
    frac = max(0.0, (close_today - now_et).total_seconds() / (6.5 * 3600))
    d, n = now_et.date(), 0
    while d < expiry:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return min(frac, 1.0) + n


def latest(ticker):
    fi = yf.Ticker(ticker).fast_info
    return float(fi["last_price"])


def collect(con, now_utc):
    now_et = now_utc.astimezone(ET)
    ts = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    vix1d = latest("^VIX1D") / 100
    spx = latest("^GSPC")
    for und, tk in UNDERLYINGS.items():
        try:
            spot = spx / 10 if und == "XSP" else spx if und == "SPX" else latest(tk)
            con.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?)",
                        (ts, now_et.strftime("%Y-%m-%d %H:%M"), und, spot, vix1d * 100))
            t = yf.Ticker(tk)
            for ex in t.options[:N_EXPIRIES]:
                exd = datetime.strptime(ex, "%Y-%m-%d").date()
                if exd < now_et.date():
                    continue
                dte = trading_days_left(now_et, exd)
                em = spot * vix1d * sqrt(max(dte, 0.05) / 252)
                ch = t.option_chain(ex)
                rows, book = [], {}
                for cp, df in (("C", ch.calls), ("P", ch.puts)):
                    df = df[(df.strike - spot).abs() <= BAND_EM * em]
                    if und == "SPX":   # 셋째 금요일엔 오전 정산 SPX 월물이 섞여 있어 오후 정산 데일리(SPXW)만 남김
                        df = df[df.contractSymbol.str.startswith("SPXW")]
                    for r in df.itertuples():
                        rows.append((ts, und, ex, cp, float(r.strike), float(r.bid), float(r.ask), float(r.lastPrice),
                                     float(r.impliedVolatility), float(np.nan_to_num(r.volume)),
                                     float(np.nan_to_num(r.openInterest))))
                        book[(cp, float(r.strike))] = (float(r.bid), float(r.ask))
                con.executemany("INSERT OR REPLACE INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
                ks = np.array(sorted({k for _, k in book}))
                if len(ks) < 3:
                    continue
                atm = float(ks[np.argmin(abs(ks - spot))])
                kc = float(ks[np.argmin(abs(ks - (atm + WING_EM * em)))])
                kp = float(ks[np.argmin(abs(ks - (atm - WING_EM * em)))])
                legs = [("C", atm, -1), ("P", atm, -1), ("C", kc, +1), ("P", kp, +1)]   # -1 매도, +1 매수
                if any(lg[:2] not in book for lg in legs) or kc <= atm or kp >= atm:
                    continue
                q = [book[lg[:2]] for lg in legs]
                live = all(b > 0 and a > 0 for b, a in q)
                mid = sum(-s * (b + a) / 2 for (_, _, s), (b, a) in zip(legs, q)) if live else None
                real = sum(-s * (b if s < 0 else a) for (_, _, s), (b, a) in zip(legs, q)) if live else None
                tt = max(dte, 0.05) / 252
                model = sum(-s * bs(spot, k, vix1d, tt, cp) for cp, k, s in legs)
                con.execute("INSERT OR REPLACE INTO flies VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (ts, und, ex, dte, spot, vix1d * 100, atm, kp, kc, mid, real, model))
        except Exception as e:  # 한 종목 실패가 전체를 멈추지 않게 기록만
            con.execute("INSERT INTO errors VALUES (?,?,?)", (ts, und, repr(e)[:500]))
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM flies WHERE ts_utc=?", (ts,)).fetchone()[0]
    print(f"[{now_et:%Y-%m-%d %H:%M} ET] 수집 완료: 아이언 플라이 {n}건")


def market_open(now_et):
    if now_et.weekday() >= 5:
        return False
    return OPEN <= (now_et.hour, now_et.minute) < CLOSE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(HERE / "data" / "quotes.db"))
    ap.add_argument("--loop", action="store_true", help="장 시간 동안 반복 수집 후 종료")
    ap.add_argument("--force", action="store_true", help="장 시간이 아니어도 1회 수집(시험용)")
    ap.add_argument("--at", help="클라우드용: 오늘 이 ET 시각(HH:MM)까지 기다렸다가 1번만 수집. 이미 했으면 건너뜀")
    a = ap.parse_args()
    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(a.db)
    con.executescript(SCHEMA)
    if a.at:
        h, m = map(int, a.at.split(":"))
        et = datetime.now(timezone.utc).astimezone(ET)
        target = et.replace(hour=h, minute=m, second=0, microsecond=0)
        day = et.strftime("%Y-%m-%d")
        lo, hi = target - timedelta(minutes=5), min(target + timedelta(minutes=30), et.replace(hour=16, minute=0))
        have = con.execute("SELECT COUNT(*) FROM snapshots WHERE und='SPX' AND ts_et >= ? AND ts_et < ?",
                           (lo.strftime("%Y-%m-%d %H:%M"), hi.strftime("%Y-%m-%d %H:%M"))).fetchone()[0]
        if have:
            print(f"[{day}] {a.at} ET 수집은 이미 했습니다")
            return
        if et.weekday() >= 5 or et >= hi:
            print(f"[{et:%Y-%m-%d %H:%M} ET] {a.at} ET 수집 시간이 지나서 건너뜁니다")
            return
        wait = (target - et).total_seconds()
        if wait > 0:
            print(f"[{et:%H:%M} ET] {a.at} ET 까지 {wait / 60:.0f}분 기다립니다")
            time.sleep(wait)
        collect(con, datetime.now(timezone.utc))
        return
    if not a.loop:
        now = datetime.now(timezone.utc)
        if a.force or market_open(now.astimezone(ET)):
            collect(con, now)
        else:
            print("미국 장 시간이 아니라 수집하지 않았습니다 (--force 로 강제 가능)")
        return
    # --loop: 장 시작 전이면 기다렸다가, 장 중 30분마다 + 15:50 ET 에 수집, 장이 끝나면 종료 (최대 10시간)
    deadline = datetime.now(timezone.utc) + timedelta(hours=10)
    done = set()
    while datetime.now(timezone.utc) < deadline:
        now = datetime.now(timezone.utc)
        et = now.astimezone(ET)
        if et.weekday() >= 5 or (et.hour, et.minute) >= CLOSE:
            break
        if market_open(et):
            slot = (et.hour, et.minute // SNAP_EVERY_MIN)
            last = (et.hour, et.minute) >= LAST_SNAP and "last" not in done
            if slot not in done or last:
                try:
                    collect(con, now)
                except Exception as e:
                    con.execute("INSERT INTO errors VALUES (?,?,?)", (now.isoformat(), "ALL", repr(e)[:500]))
                    con.commit()
                done.add(slot)
                if last:
                    done.add("last")
        time.sleep(60)
    print("오늘 수집 종료")
    try:   # SPX 1.1억 가상투자 장부 갱신 (실제 주문 없음)
        import paper_spx
        paper_spx.main()
    except Exception as e:
        print("가상투자 장부 갱신 실패:", repr(e)[:300])


if __name__ == "__main__":
    main()
