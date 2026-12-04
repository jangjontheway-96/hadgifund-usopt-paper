"""SPX 아이언 플라이 가상투자 장부 — 여러 방식을 같은 실제 호가로 동시에 비교 (방식마다 원금 1.1억원, 실제 주문 없음).

방식 (모두 등가격 콜·풋 매도 + 날개 매수, 날개 거리는 예상움직임 EM 의 배수, EM = S × VIX1D × √(남은 거래일/252)):
  A 마감·대칭2배·호가 : 15:45 ET 이후, 다음 만기(1일물). 날개 ±2EM. 매도는 bid, 날개는 ask 로 체결 (지금까지의 기준)
  B 마감·대칭2배·중간가: A 와 같은 행사가인데 중간가로 체결됐다고 가정 (지정가 주문으로 얻을 수 있는 상한선)
  C 마감·풋3배·호가   : A 와 같지만 비싼 풋 날개를 -3EM 으로 멀리 (싸게 사는 대신 폭락 시 최대손실 커짐)
  D 10시·당일만기·호가: 10:00 ET 에 그날 만기(0일물) 플라이, 날개 ±2EM (남은 시간 기준 EM)
  E 13시·당일만기·호가: 13:00 ET 에 그날 만기, 날개 ±2EM
공통: 계약 수 = floor(그 방식 원금의 10% ÷ 1계약 최대손실), 0이면 쉼.
      수수료(한투 해외옵션) 진입 4다리 × $7.5, 만기 현금결제 다리마다 $12.5. 정산 = 만기일 S&P500 종가. 환율 = 진입일 원/달러 종가.
      세금은 1달 실험이라 뺌. 모델 보험료 = 블랙숄즈(변동성 VIX1D 하나, 같은 행사가) — 비교용.
데이터: collector.py 가 모은 usopt/data/quotes.db 의 snapshots·quotes 표(SPX = SPXW 데일리).
사용: .venv/bin/python usopt/paper_spx.py   (클라우드에서는 --wait-close 로 16:15 ET 까지 기다렸다가 정산)
"""
import sqlite3
from datetime import datetime
from math import floor, sqrt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

from collector import bs, trading_days_left

HERE = Path(__file__).resolve().parent
DB, OUT = HERE / "data" / "quotes.db", HERE / "data" / "paper_spx_ledger.csv"
ET = ZoneInfo("America/New_York")
CAPITAL0, BUDGET, MULT = 110_000_000, 0.10, 100
FEE_ENTRY, FEE_SETTLE = 4 * 7.5, 12.5
START = "2026-12-03"      # 가상투자 시작일(ET)
VARIANTS = {
    "A 마감·대칭2배·호가": dict(when="close", put=2.0, call=2.0, fill="real"),
    "B 마감·대칭2배·중간가": dict(when="close", put=2.0, call=2.0, fill="mid"),
    "C 마감·풋3배·호가": dict(when="close", put=3.0, call=2.0, fill="real"),
    "D 10시·당일만기·호가": dict(when="10:00", put=2.0, call=2.0, fill="real"),
    "E 13시·당일만기·호가": dict(when="13:00", put=2.0, call=2.0, fill="real"),
}
WINDOWS = {"close": (1545, 1600), "10:00": (955, 1030), "13:00": (1255, 1330)}   # ET 시각(HHMM) 범위


def load():
    if not DB.exists():
        return pd.DataFrame(), pd.DataFrame()
    con = sqlite3.connect(DB)
    if not con.execute("SELECT name FROM sqlite_master WHERE name='snapshots'").fetchone():
        return pd.DataFrame(), pd.DataFrame()
    snap = pd.read_sql("SELECT * FROM snapshots WHERE und='SPX'", con)
    quotes = pd.read_sql("SELECT ts_utc, expiry, cp, strike, bid, ask FROM quotes WHERE und='SPX'", con)
    if snap.empty:
        return snap, quotes
    snap["et"] = pd.to_datetime(snap.ts_utc, utc=True).dt.tz_convert(ET)
    snap["day"] = snap.et.dt.strftime("%Y-%m-%d")
    snap["hm"] = snap.et.dt.hour * 100 + snap.et.dt.minute
    return snap[(snap.day >= START) & (snap.et.dt.weekday < 5)], quotes


def pick(snap, when):
    lo, hi = WINDOWS[when]
    s = snap[(snap.hm >= lo) & (snap.hm < hi)].sort_values("ts_utc")
    return s.groupby("day").tail(1) if when == "close" else s.groupby("day").head(1)


def fly(q, s, expiry, v):
    """q: 그 시각·만기의 호가. 행사가와 받는 보험료(pt), 모델 보험료, 최대 날개폭."""
    book = {(r.cp, r.strike): (r.bid, r.ask) for r in q.itertuples()}
    ks = np.array(sorted({k for cp, k in book if ("C", k) in book and ("P", k) in book}))
    if len(ks) < 5:
        return None
    exd = datetime.strptime(expiry, "%Y-%m-%d").date()
    dte = trading_days_left(s.et.to_pydatetime(), exd)
    vol = s.vix1d / 100
    em = s.spot * vol * sqrt(max(dte, 0.05) / 252)
    atm = float(ks[np.argmin(abs(ks - s.spot))])
    kp = float(ks[np.argmin(abs(ks - (atm - v["put"] * em)))])
    kc = float(ks[np.argmin(abs(ks - (atm + v["call"] * em)))])
    if not kp < atm < kc:
        return None
    legs = [("C", atm, -1), ("P", atm, -1), ("C", kc, +1), ("P", kp, +1)]
    px = []
    for cp, k, side in legs:
        b, a = book[(cp, k)]
        if v["fill"] == "mid":
            if not (b > 0 and a > 0):
                return None
            px.append((b + a) / 2)
        else:
            p = b if side < 0 else a
            if not p > 0:
                return None
            px.append(p)
    credit = sum(-side * p for (_, _, side), p in zip(legs, px))
    model = sum(-side * bs(s.spot, k, vol, max(dte, 0.05) / 252, cp) for cp, k, side in legs)
    return dict(atm=atm, kp=kp, kc=kc, credit=credit, model=model, width=max(kc - atm, atm - kp), dte=dte)


def main():
    snap, quotes = load()
    if snap.empty:
        print("아직 가상투자 기록이 없습니다 (클라우드 수집이 시작되면 쌓입니다).")
        return
    px = yf.download(["^GSPC", "KRW=X"], start=snap.day.min(), progress=False, auto_adjust=False)["Close"]
    px.index = px.index.strftime("%Y-%m-%d")
    fx_last = float(px["KRW=X"].dropna().iloc[-1])
    rows, summary = [], []
    for name, v in VARIANTS.items():
        cap = float(CAPITAL0)
        for s in pick(snap, v["when"]).itertuples():
            qs = quotes[quotes.ts_utc == s.ts_utc]
            exps = sorted(qs.expiry.unique())
            expiry = next((e for e in exps if e > s.day), None) if v["when"] == "close" else (s.day if s.day in exps else None)
            row = {"방식": name, "진입일": s.day, "시각": s.et.strftime("%H:%M"), "만기": expiry}
            f = fly(qs[qs.expiry == expiry], s, expiry, v) if expiry else None
            if f is None:
                row.update({"상태": "호가 없음", "손익(만원)": 0.0, "원금(만원)": round(cap / 1e4)})
                rows.append(row)
                continue
            fx = px["KRW=X"].get(s.day)
            fx = float(fx) if pd.notna(fx) else fx_last
            loss1 = ((f["width"] - f["credit"]) * MULT + FEE_ENTRY + 2 * FEE_SETTLE) * fx
            n = floor(BUDGET * cap / loss1) if loss1 > 0 else 0
            row.update({"S&P": round(s.spot, 1), "VIX1D": round(s.vix1d, 1), "풋날개": f["kp"], "중심": f["atm"],
                        "콜날개": f["kc"], "받은보험료(pt)": round(f["credit"], 2), "모델보험료(pt)": round(f["model"], 2),
                        "실제/모델": round(f["credit"] / f["model"], 3), "계약": n, "1계약최대손실(만원)": round(loss1 / 1e4)})
            close = px["^GSPC"].get(expiry)
            if close is None or pd.isna(close):
                row.update({"상태": "만기 대기", "손익(만원)": None})
            else:
                S = float(close)
                atm, kp, kc = f["atm"], f["kp"], f["kc"]
                pay = max(0, S - atm) - max(0, S - kc) + max(0, atm - S) - max(0, kp - S)
                itm = (S > atm) + (S > kc) + (S < atm) + (S < kp)
                pnl1 = ((f["credit"] - pay) * MULT - FEE_ENTRY - FEE_SETTLE * itm) * fx   # 10% 규칙 무시, 1계약 기준
                row.update({"만기종가": round(S, 1), "1계약손익(만원)": round(pnl1 / 1e4, 1)})
                if n == 0:
                    row.update({"상태": "쉼(1계약이 원금 10% 초과)", "손익(만원)": 0.0})
                else:
                    cap += n * pnl1
                    row.update({"상태": "정산", "손익(만원)": round(n * pnl1 / 1e4, 1)})
            row["원금(만원)"] = round(cap / 1e4)
            rows.append(row)
        led = pd.DataFrame([r for r in rows if r["방식"] == name])
        done = led[led["상태"] == "정산"] if len(led) else led
        p = done["손익(만원)"] if len(done) else pd.Series(dtype=float)
        summary.append({"방식": name, "원금(만원)": round(cap / 1e4), "수익률%": round(100 * (cap / CAPITAL0 - 1), 1),
                        "정산": len(done), "이긴날": int((p > 0).sum()), "진날": int((p < 0).sum()),
                        "최대손실(만원)": round(p.min()) if len(p) else None,
                        "1계약 누적(만원)": round(led["1계약손익(만원)"].sum()) if "1계약손익(만원)" in led else 0,
                        "1계약 최대손실 평균(만원)": round(led["1계약최대손실(만원)"].mean()) if "1계약최대손실(만원)" in led else None,
                        "실제/모델 평균": round(led["실제/모델"].mean(), 3) if "실제/모델" in led else None,
                        "쉼": int((led["상태"].astype(str).str.startswith("쉼")).sum()) if len(led) else 0,
                        "호가없음": int((led["상태"] == "호가 없음").sum()) if len(led) else 0})
    pd.DataFrame(rows).to_csv(OUT, index=False, encoding="utf-8-sig")
    pd.set_option("display.width", 250)
    print(f"[방식별 요약] 시작 원금 각 {CAPITAL0 / 1e4:,.0f}만원, {snap.day.min()} ~ {snap.day.max()} (ET)")
    print(pd.DataFrame(summary).to_string(index=False))
    print(f"\n자세한 장부: {OUT}")


if __name__ == "__main__":
    import sys
    import time
    from datetime import timezone
    if "--wait-close" in sys.argv:   # 클라우드용: 오늘 종가가 나오도록 16:15 ET 까지 기다린 뒤 정산
        et = datetime.now(timezone.utc).astimezone(ET)
        target = et.replace(hour=16, minute=15, second=0, microsecond=0)
        if et.weekday() < 5 and et < target and (target - et).total_seconds() < 3600:
            time.sleep((target - et).total_seconds())
    main()
