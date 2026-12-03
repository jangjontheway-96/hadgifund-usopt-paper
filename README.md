# 미국 옵션 호가 수집기 (usopt)

목적: 1일물 아이언 플라이의 **실제 보험료가 시뮬레이션(VIX1D 기반)의 93% 이상인지** 4~8주 동안 확인합니다.
계좌·키가 필요 없고 주문 기능도 없습니다. 데이터는 yfinance 공개 시세(약 15분 지연)를 씁니다.

## 파일
- `collector.py`: 미국 장중 30분마다 + 15:50 ET에 XSP·SPY 옵션 호가를 `data/quotes.db`에 저장
- `report.py`: 실제/모델 보험료 비율과 만기 손익 요약 (`.venv/bin/python usopt/report.py`)
- `paper_spx.py`: SPX 아이언 플라이 **1.1억 가상투자 장부**, 방식 A~E 동시 비교 (2026-12-03 시작, 1달). 결과는 `data/paper_spx_ledger.csv`
  - A 마감·대칭2배·호가 / B 같은 행사가 중간가 체결 / C 풋 날개 3배 / D 10시 당일만기 / E 13시 당일만기
- `.github/workflows/paper.yml`: GitHub Actions 가 평일 10:00·13:00·15:50 ET 에 수집하고 16:15 ET 에 정산 (맥 꺼져 있어도 됨)
- `launchd/com.hadgifund.usopt.plist`: 한국 시간 월~금 22:20에 자동 시작, 미국 장이 끝나면 스스로 종료

## 등록 (본인이 터미널에서 한 번만)
```bash
cp usopt/launchd/com.hadgifund.usopt.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.hadgifund.usopt.plist
```
맥이 밤에 잠들어 있으면 수집이 안 되니 22:15에 자동으로 깨우기 (관리자 비밀번호 필요):
```bash
sudo pmset repeat wakeorpoweron MTWRF 22:15:00
```
- 전원을 연결해 두세요. 배터리 상태에서 덮개를 닫으면 잠들 수 있습니다.
- `pmset repeat`는 예약을 하나만 둘 수 있습니다. 이미 다른 예약이 있으면 덮어씁니다(`pmset -g sched`로 확인).

## 확인 / 중지
```bash
tail -n 20 usopt/data/collector.log
launchctl unload ~/Library/LaunchAgents/com.hadgifund.usopt.plist
```

## 쓰임 (실전 전에 기다리는 관문이 아님)
- 실전 1계약과 **동시에** 돌리는 공짜 참고 자료입니다. 이 결과를 기다렸다가 실전을 시작하지 않습니다.
- 참고 기준: 1일물, 15:30 ET 이후 실제 비율(매도 bid, 날개 ask ÷ 모델) 중앙값 **0.93 이상**, 만기 손익 합 **플러스**
- 실전 체결가가 나오면 그게 더 정확합니다(콤보 주문은 bid/ask보다 유리하게 체결될 수 있음). 수집기는 실전과 비교하는 용도입니다.

참고: SPY는 미국형·실물인수도라 실전에서는 쓰지 않습니다(빚 위험 규칙). 비교용으로만 수집합니다. 미국 휴장일에도 지난 호가가 저장될 수 있으니 리포트에서 감안합니다.
