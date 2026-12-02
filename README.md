# Discharge_water_AI

비룡저수지의 저수위, 여수토(수문) 방류 상태, 강수량을 10분 간격으로 예측하고 관측자료와 비교하는 프로젝트입니다. 세 모델의 최종 연구 노트북과 Python 추론·수집 코드, Next.js 대시보드 소스를 포함합니다.

## 모델

| 대상 | 노트북 | 웹에서 사용하는 결과 |
| --- | --- | --- |
| 저수위 | [Adaptive Router V3](notebooks/Nomal_water/v4%2Bv7/reservoir_v7_loaded_adaptive_router_v3_holdout_replay.ipynb) | 저장된 모델과 전처리 파일로 향후 12시간의 저수위 72개를 계산합니다. 단위는 EL.m입니다. |
| 여수토(수문) 방류 | [물수지 V2](notebooks/Release_water/onoff_release/reservoir_spillway_release_v2_waterbalance_v3_bridge_12h.ipynb) | V3 저수위 예측과 관측 물수지로 향후 12시간의 ON/OFF를 추정합니다. 관측 ON은 WRMS 여수토(수문) 방류량이 양수인 기록입니다. 추정 상태는 실측 수문 개폐 로그와 구분합니다. |
| 강수량 | [Historical Pattern V2](notebooks/Rain_water/reservoir_rainfall_v2_historical_pattern_12h_replay.ipynb) | 당시 기상청 예보 총량을 과거 강우 패턴으로 10분 구간에 배분합니다. 과거 분석에서 공식 예보가 없을 때 사용할 수 있는 관측 기반 참고 추정은 출처를 따로 표시합니다. |

노트북은 연구·재현용 소스입니다. 웹 추론은 `services/inference`와 `scripts/build_dashboard_snapshot.py`에서 실행합니다. 노트북의 출력 셀은 소스 배포본에서 비웠습니다. 노트북에서 데이터를 읽을 때는 첫 설정 셀의 경로를 실행 PC에 맞추세요.

## 구성

- `apps/web`에 Next.js 화면과 데이터 API가 있습니다.
- `services`와 `scripts`에 수집, 전처리, 추론, 과거 예측 복원 및 Windows 실행 스크립트가 있습니다.
- `infra/models`에 고정 정책과 모델 실행 환경 버전이 있습니다.
- `config.json`에서 포트, Python 실행 파일, 모델·데이터 위치 및 수집 주소를 설정합니다. 상대경로는 설정 파일 위치를 기준으로 해석합니다.

자동 수집 작업은 새 관측자료를 가공하고 모델 추론 결과를 `dashboard.json`으로 발행합니다. 종합현황은 발행본을 읽고, 데이터 분석은 관측자료와 보관된 예측을 조회합니다. 복원이 필요한 과거 시점은 서버가 Python 작업으로 계산합니다.

## 실행

1. Node.js와 Python 모델 환경을 준비합니다. 추론 패키지 버전은 [runtime-versions.json](infra/models/runtime-versions.json), 수집 도구 의존성은 [requirements.txt](services/ingestion/requirements.txt)를 참고하세요.
2. 월별 관측 CSV와 저수위 모델 가중치·전처리 파일을 별도로 준비합니다. `paths.training`과 `paths.waterModel`을 실제 위치에 맞추고 `paths.python`에 Python 실행 파일 경로를 지정합니다. 여수토 V2는 저수위 V3의 예측을 사용합니다.
3. 저장된 발행본이 있으면 `paths.snapshot` 위치에 둡니다. 스냅샷이 없으면 웹은 관측자료 연결 상태를 표시합니다. 최신 예측은 수집·발행 작업에서 생성합니다.
4. Windows에서 저장소 루트의 `start_web.bat`을 실행하거나 다음 명령으로 웹을 시작합니다.

```powershell
Set-Location apps/web
npm ci
npm run build
npm start
```

기본 주소는 `http://localhost:3000`입니다. Windows에서 10분 수집을 자동 실행하려면 인증정보를 로컬에서 설정한 후 저장소 루트에서 `scripts/install-realtime-task.ps1`을 실행합니다. WRMS와 기상청 자격 증명은 환경변수 또는 `paths.credentials`로 지정한 로컬 파일에서 읽습니다.

이 저장소는 소스 배포용입니다. 학습 가중치, 원본 관측자료, 운영 스냅샷, 비밀번호 및 API 키는 별도로 관리합니다.
