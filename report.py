"""수집한 실제 호가 요약 — '실제 보험료 / 모델 보험료' 비율과 만기 손익.

판단 기준(2단계): 1일물 장 마감 전(15:30 ET 이후) 실제 비율 중앙값이 0.93 이상이고
                  만기까지 간 것들의 실제 손익 합이 플러스면 다음 단계, 아니면 중단.
실제 보험료 = 매도 다리는 bid, 매수 다리(날개)는 ask. 모델 = 블랙숄즈(변동성 VIX1D), 같은 행사가.
만기 정산: XSP 는 S&P500 종가/10, SPY 는 SPY 종가(실제로는 SPY 는 실물·미국형이라 실전에서는 쓰지 않음, 비교용).
사용: .venv/bin/python usopt/report.py [--db 경로]
"""
import argparse
import sqlite3
from pathlib import Path

import pandas as pd
import yfinance as yf

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--db", default=str(HERE / "data" / "quotes.db"))
a = ap.parse_args()
con = sqlite3.connect(a.db)
f = pd.read_sql("SELECT * FROM flies", con, parse_dates=["ts_utc"])
if f.empty:
    raise SystemExit("아직 수집된 데이터가 없습니다.")
f["ts_utc"] = pd.to_datetime(f.ts_utc, utc=True)
f["ts_et"] = f.ts_utc.dt.tz_convert("America/New_York")
f["hm"] = f.ts_et.dt.hour * 100 + f.ts_et.dt.minute
f["kind"] = pd.cut(f.dte_days, [-1, 0.99, 1.5, 99], labels=["0일물(당일)", "1일물", "2일물+"])
f["real_ratio"] = f.real_credit / f.model_credit
f["mid_ratio"] = f.mid_credit / f.model_credit
f["spread_cost"] = 1 - f.real_credit / f.mid_credit
live = f.dropna(subset=["real_credit"])
print(f"수집 {f.ts_et.dt.date.nunique()}일, 스냅샷 {f.ts_utc.nunique()}개, 호가 있는 아이언 플라이 {len(live)}건 "
      f"({f.ts_et.min():%Y-%m-%d} ~ {f.ts_et.max():%Y-%m-%d} ET)")
g = live.groupby(["und", "kind"], observed=True).agg(
    건수=("real_ratio", "size"), 실제비율_중앙=("real_ratio", "median"), 실제비율_평균=("real_ratio", "mean"),
    중간가비율_중앙=("mid_ratio", "median"), 호가차이손실_중앙=("spread_cost", "median"))
print("\n[전체 시간대]\n" + g.round(3).to_string())
close = live[(live.hm >= 1530) & (live.kind == "1일물")]
if len(close):
    c = close.groupby("und").agg(건수=("real_ratio", "size"), 실제비율_중앙=("real_ratio", "median"),
                                 실제비율_하위25=("real_ratio", lambda s: s.quantile(0.25)))
    print("\n[핵심: 1일물, 장 마감 전 15:30 ET 이후 — 시뮬레이션과 같은 조건]\n" + c.round(3).to_string())

# 만기 손익 (만기가 지난 것, 하루 중 마지막 스냅샷만)
done = live[pd.to_datetime(live.expiry) < pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()]
if len(done):
    px = yf.download(["^GSPC", "SPY"], start=str(done.expiry.min()), progress=False, auto_adjust=False)["Close"]
    px.index = px.index.strftime("%Y-%m-%d")
    last = done.sort_values("ts_utc").groupby(["und", "expiry", done.ts_et.dt.date]).tail(1)
    rows = []
    for r in last.itertuples():
        if r.expiry not in px.index:
            continue
        s = px.loc[r.expiry, "^GSPC"] / 10 if r.und == "XSP" else px.loc[r.expiry, "SPY"]
        pay = max(0, s - r.atm) - max(0, s - r.k_call) + max(0, r.atm - s) - max(0, r.k_put - s)
        rows.append({"und": r.und, "kind": r.kind, "손익(포인트)": r.real_credit - pay, "보험료": r.real_credit})
    if rows:
        p = pd.DataFrame(rows).groupby(["und", "kind"], observed=True).agg(
            건수=("손익(포인트)", "size"), 손익합=("손익(포인트)", "sum"), 보험료합=("보험료", "sum"),
            승률=("손익(포인트)", lambda s: (s > 0).mean()))
        p["보험료 대비 손익"] = p.손익합 / p.보험료합
        print("\n[만기까지 간 것의 실제 손익 (XSP 1포인트 = $100, 수수료 전)]\n" + p.round(3).to_string())
err = pd.read_sql("SELECT COUNT(*) n, MAX(ts_utc) last FROM errors", con).iloc[0]
print(f"\n오류 기록 {err.n}건" + (f" (마지막 {err['last']})" if err.n else ""))
print("판단 기준: 1일물 장 마감 전 실제비율 중앙값 ≥ 0.93 그리고 만기 손익 합 > 0 → 다음 단계")
