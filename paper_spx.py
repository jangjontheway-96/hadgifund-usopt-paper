"""SPX 1일물 아이언 플라이 가상투자 장부 (원금 1.1억원, 실제 주문 없음).

규칙 (시뮬레이션에서 1억 이상일 때 쓰던 그대로):
  - 매일 장 마감 직전(15:45 ET 이후 마지막 스냅샷)에 다음 만기 SPXW 로 아이언 플라이 매도
  - 등가격 콜·풋 매도 + 예상움직임(VIX1D)×2 날개 매수. 받는 돈 = 매도는 bid, 날개는 ask (collector.py 의 real_credit)
  - 계약 수 = floor(원금 10% ÷ 1계약 최대손실). 0이면 그날은 쉼
  - 수수료(한투 해외옵션): 진입 4다리 × $7.5, 만기 현금결제되는 다리마다 $12.5 (전화주문 요율 적용 안내)
  - 정산: 만기일 S&P500 종가(^GSPC). 환율은 거래일 원/달러 종가. 세금은 1달 실험이라 뺌(연 250만 공제 후 11%)
데이터는 collector.py 가 모은 usopt/data/quotes.db 의 flies 표. 매번 처음부터 다시 계산(결정적).
사용: .venv/bin/python usopt/paper_spx.py
"""
import sqlite3
from math import floor
from pathlib import Path

import pandas as pd
import yfinance as yf

HERE = Path(__file__).resolve().parent
DB, OUT = HERE / "data" / "quotes.db", HERE / "data" / "paper_spx_ledger.csv"
CAPITAL0, BUDGET, MULT = 110_000_000, 0.10, 100
FEE_ENTRY, FEE_SETTLE = 4 * 7.5, 12.5
START = "2026-12-03"      # 가상투자 시작일(ET)


def entries():
    con = sqlite3.connect(DB)
    f = pd.read_sql("SELECT * FROM flies WHERE und='SPX' AND real_credit IS NOT NULL", con)
    if f.empty:
        return f
    f["ts_et"] = pd.to_datetime(f.ts_utc, utc=True).dt.tz_convert("America/New_York")
    f["day"] = f.ts_et.dt.strftime("%Y-%m-%d")
    f = f[(f.day >= START) & (f.ts_et.dt.hour * 100 + f.ts_et.dt.minute >= 1545) & (f.expiry > f.day)]
    f = f.sort_values("ts_utc")
    nxt = f.groupby("day").expiry.transform("min")          # 다음 만기(1일물, 금요일이면 월요일)
    return f[f.expiry == nxt].groupby("day").tail(1).reset_index(drop=True)


def main():
    e = entries()
    if e.empty:
        print("아직 가상투자 기록이 없습니다 (수집기가 15:45 ET 이후 SPX 를 저장해야 시작됩니다).")
        return
    px = yf.download(["^GSPC", "KRW=X"], start=e.day.min(), progress=False, auto_adjust=False)["Close"]
    px.index = px.index.strftime("%Y-%m-%d")
    cap, rows = float(CAPITAL0), []
    for r in e.itertuples():
        fx = px["KRW=X"].get(r.day)
        fx = float(fx) if pd.notna(fx) else float(px["KRW=X"].dropna().iloc[-1])
        width = max(r.k_call - r.atm, r.atm - r.k_put)
        loss1 = ((width - r.real_credit) * MULT + FEE_ENTRY + 2 * FEE_SETTLE) * fx
        n = floor(BUDGET * cap / loss1)
        row = {"진입일": r.day, "만기": r.expiry, "S&P": round(r.spot, 1), "VIX1D": round(r.vix1d, 1),
               "풋날개": r.k_put, "중심": r.atm, "콜날개": r.k_call, "받은보험료(pt)": round(r.real_credit, 2),
               "모델보험료(pt)": round(r.model_credit, 2), "계약": n, "1계약최대손실(만원)": round(loss1 / 1e4)}
        s = px["^GSPC"].get(r.expiry)
        if n == 0:
            row.update({"상태": "쉼(1계약이 원금 10% 초과)", "손익(만원)": 0.0})
        elif s is None or pd.isna(s):
            row.update({"상태": "만기 대기", "손익(만원)": None})
        else:
            s = float(s)
            pay = max(0, s - r.atm) - max(0, s - r.k_call) + max(0, r.atm - s) - max(0, r.k_put - s)
            itm = (s > r.atm) + (s > r.k_call) + (s < r.atm) + (s < r.k_put)
            usd = n * ((r.real_credit - pay) * MULT - FEE_ENTRY - FEE_SETTLE * itm)
            krw = usd * fx
            cap += krw
            row.update({"상태": "정산", "만기종가": round(s, 1), "손익(만원)": round(krw / 1e4, 1)})
        row["원금(만원)"] = round(cap / 1e4)
        rows.append(row)
    led = pd.DataFrame(rows)
    led.to_csv(OUT, index=False, encoding="utf-8-sig")
    done = led[led["상태"] == "정산"]
    pd.set_option("display.width", 250)
    print(led.to_string(index=False))
    print(f"\n시작 {CAPITAL0 / 1e4:,.0f}만원 → 지금 {cap / 1e4:,.0f}만원 ({100 * (cap / CAPITAL0 - 1):+.1f}%)")
    if len(done):
        p = done["손익(만원)"]
        print(f"정산 {len(done)}번: 이긴 날 {(p > 0).sum()}, 진 날 {(p < 0).sum()}, 최대 이익 {p.max():+.0f}만원, "
              f"최대 손실 {p.min():+.0f}만원, 실제/모델 보험료 평균 {(done['받은보험료(pt)'] / done['모델보험료(pt)']).mean():.3f}")
    print(f"쉰 날 {int((led['계약'] == 0).sum())}, 만기 대기 {int((led['상태'] == '만기 대기').sum())}")


if __name__ == "__main__":
    import sys
    import time
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    if "--wait-close" in sys.argv:   # 클라우드용: 오늘 종가가 나오도록 16:15 ET 까지 기다린 뒤 정산
        et = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York"))
        target = et.replace(hour=16, minute=15, second=0, microsecond=0)
        if et.weekday() < 5 and et < target and (target - et).total_seconds() < 3600:
            time.sleep((target - et).total_seconds())
    main()
