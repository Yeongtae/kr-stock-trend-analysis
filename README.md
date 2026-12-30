# 코스피·코스닥 시가총액 상위 종목 동향

**보고서를 보려면 [reports](reports)에서 날짜를 선택하고 `index.html` 한 파일만 다운로드해 브라우저로 연다.** 인터넷 연결 없이도 공통 추천, 당일·3거래일 추천과 후보, 당일·3거래일·5거래일의 외국인·기관 순매수 및 순매도를 볼 수 있다. 2026-12-29까지의 기존 자료는 원래 파일과 링크를 유지한다. 이전 형식의 날짜에서는 `report-pairs.html`을 먼저 연다.

## 분석 기준

매 실행일 종가 기준 시가총액 상위 종목을 새로 구성해 다음 결과를 누적한다.

- 코스피 상위 200종목, 코스닥 상위 150종목
- 알고리즘 실행 전 시장별 시가총액 순위를 조회하고 해당 실행일의 스냅샷을 저장
- 같은 실행일 재실행은 저장된 스냅샷을 재사용
- 장중에는 시가총액이 변하므로 종가 스냅샷을 만들지 않고 실행을 중단

- 주간 수익률: 해당 주 첫 거래일 시가 대비 마지막 거래일 종가
- 최근 2거래일 수익률: 최근 2거래일 첫 거래일 시가 대비 마지막 거래일 종가
- 하락률 TOP15
- 외국인·기관 순매수/순매도 TOP15
- 수급 차트: 순매수 거래대금 기준, 단위 억원
- 당일 수급: KRX 기준 전체 구성종목의 실제 최근 거래일 구간 조회
- 최근 5거래일 수급: KRX 기준 정확한 최근 5거래일 구간 조회
- 최근 2·3거래일 수급: KRX 기준 정확한 거래일 구간 조회
- 다음증권은 종목 제한 가능성이 있어 수급 원천에서 사용하지 않는다.
- 60일선 후보: 돌파·강한 돌파 추세·눌림목 단계별 저장
- 당일과 최근 3거래일의 강한 돌파 후보를 각각 계산하고 한 CSV에서 기간별로 구분
- 추천종목은 강한 돌파 후보 중 외국인·기관 합산 순매수 거래대금이 해당 기간에 50억원 이상인 종목만 포함

## 실행

Python 3.9 이상에서 표준 라이브러리만 사용한다. 오전에는 임시 DB에서 계산하고 이 PC에 최신 미리보기 `.morning/index.html` 하나만 남긴다. 저녁에는 별도로 종목을 수집해 Git 공유용 보고서와 데이터를 생성한다.

```sh
python3 scripts/weekly_pipeline.py --preview  # 오전 미리보기
python3 scripts/weekly_pipeline.py            # 장 마감 후 정식 실행
python3 -m unittest discover -s tests -v      # 저장된 자료로 오프라인 검증
```

Windows에서 과거 실행일을 지정하는 예시

```powershell
& 'C:\Users\hwak1\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe' .\scripts\weekly_pipeline.py --end-date 2026-09-18

# 60일선 후보 및 강한 돌파 추세 분석
& 'C:\Users\hwak1\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe' .\scripts\analyze_ma60.py --run-id 2026-09-18
```

`--end-date`를 생략하면 현재 날짜를 기준으로 실행한다. 동일한 종료일로 다시 실행하면 해당 날짜의 결과를 교체하므로 중복이 생기지 않는다.

## 다른 PC와 공유하기

이 프로젝트는 Git 원격 저장소를 기준으로 공유한다. GitHub·GitLab·Bitbucket·사내 Git 서버 중 하나에 빈 저장소를 만든 뒤, 최초 한 번만 아래를 실행한다.

```powershell
git remote add origin <원격 저장소 URL>
git branch -M main
git add -A
git commit -m "chore: initialize shared stock analysis workspace"
git push -u origin main
```

다른 PC에서는 저장소를 복제하고 환경 확인 스크립트를 실행한다.

```powershell
git clone <원격 저장소 URL>
cd <복제된 저장소 폴더>
.\scripts\setup_shared.ps1
```

이후 작업 순서는 항상 `pull → 작업/실행 → commit → push`로 맞춘다.

```powershell
git pull --rebase
.\scripts\setup_shared.ps1
.\scripts\run_pipeline.ps1 -EndDate 2026-09-18
git add -- reports/2026-09-18 raw/2026-09-18 exports/2026-09-18 stock_history.db
git commit -m "data: update 2026-09-18 stock analysis"
git push
```

현재 이력 재현을 위해 `stock_history.db`, `raw/`, `reports/`, `exports/`는 공유 대상에 포함한다. SQLite는 단일 작성 방식이므로 두 PC에서 동시에 파이프라인을 실행하지 말고, 실행 전 반드시 `git pull --rebase`를 한다. 동시에 수정하는 팀 작업이 필요해지면 DB만 PostgreSQL 등 중앙 DB로 분리하는 것이 다음 단계다.

## 보관 구조

- `stock_history.db`: 누적 조회용 SQLite
- `raw/YYYY-MM-DD/`: 구성종목·가격·KRX 수급 원천 JSON
- `reports/YYYY-MM-DD/index.html` 한 파일에 표시용 표와 차트를 모두 저장
- `exports/YYYY-MM-DD/` 분석용 CSV 네 개를 저장
- `schema.sql` 데이터베이스 구조

| CSV | 내용 |
| --- | --- |
| `ma60_candidates.csv` | 당일과 최근 3거래일의 전체 후보, 돌파 단계, 추천순위, 점수, 수급 |
| `investor_flows.csv` | 종목·기간·투자자별 수급 원자료를 표로 정리한 값 |
| `flow_rankings.csv` | 시장·기간·투자자별 순매수 및 순매도 순위 |
| `return_rankings.csv` | 기간별 상승·하락 수익률 순위 |

`ma60_candidates.csv`는 `code`를 문자열로 읽고 `flow_period`를 `daily`와 `recent3`로 나눈다. 전체 행은 후보, `stage`가 ‘강한 돌파 추세’인 행은 강한 돌파 목록이다. `recommendation_rank`가 비어 있지 않은 행만 추천이며, 각 기간의 추천순위를 숫자 오름차순으로 읽는다. 두 기간 모두 추천된 종목은 종목 코드로 대조한다. 과거 기간별 파일을 따로 만들 필요가 없다.

수급 원천은 `raw/YYYY-MM-DD/investor_flow_sources.json`에서 확인할 수 있다. 후보 이력은 `ma60_candidate_sets` 테이블에 기간별로 저장한다.

`*_value`는 원 단위, `*_eok`는 억 원 단위다. 합산 조건은 반올림 전의 원 단위 금액으로 판정한다. 종가 시가총액 유니버스 스냅샷도 매 실행일 저장해 순위 변동 이후 과거 결과를 재현할 수 있게 한다.

유니버스는 네이버 금융의 시장별 시가총액 순위에서 코스피 200개와 코스닥 150개를 가져온다. API 상태가 장중(`OPEN`)이면 종가 자료가 아니므로 분석을 시작하지 않는다. 상위 종목 수, 시장, 종목 코드와 이름, 시가총액, 코스피·코스닥 기준일 일치를 확인한다. 수집한 시가총액과 종가, 기준일, 원본 주소는 `raw/YYYY-MM-DD/constituents.json` 및 `constituent_source.json`에 보관한다. 같은 실행일 재실행은 이 스냅샷을 사용해 결과가 달라지지 않게 한다.

과거 날짜를 다시 실행할 때는 해당 날짜에 보관된 스냅샷을 사용한다. 과거 시가총액 순위 자료가 저장되어 있지 않으면 오늘의 종목 순위를 과거 유니버스로 대체하지 않고 분석을 중단한다. 이전 실행으로 저장된 KRX 지수 구성종목 스냅샷은 과거 결과 재생성에만 유지되며, 새 실행일의 종목 선택에는 사용하지 않는다.
