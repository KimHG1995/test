# PM2 Incident & ALB Log Toolkit

PM2 기반 서비스 장애 분석을 위해 만든 운영용 스크립트 모음입니다.  
기본 흐름은 `원격 PM2 로그/메타 수집 -> 시간 슬라이스 분석 -> Markdown/JSON 리포트 발행`이며, ALB Export 집계 스크립트도 포함되어 있습니다.

## 1) 프로젝트 개요

### 목적

- PM2 로그 번들을 원격 서버에서 빠르게 수집
- 특정 시간 구간(Start~End) 기준으로 재기동/HTTP 에러를 교차 분석
- ALB Export(JSON Lines)에서 도메인/경로 지연 상위 구간을 추출

### 스크립트 역할 맵

| 스크립트                  | 역할                                      | 주요 입력                      | 주요 출력                                                     |
| ------------------------- | ----------------------------------------- | ------------------------------ | ------------------------------------------------------------- |
| `fetch_pm2_bundle.sh`     | 원격 PM2 로그/메타 수집 및 로컬 압축/해제 | SSH 접속 정보, 앱명, sudo 정책 | `pm2_bundle_<host>_<ts>.tar.gz`, `pm2_bundle_<host>_<ts>/...` |
| `pm2_incident_report.py`  | 통합 파이프라인(수집+슬라이스+리포트)     | 시간구간, 타임존, 수집 모드    | `analysis-*.md`, `analysis-*.summary.json`, `slice_*.json*`   |
| `pm2_log_slice_report.py` | 단일 PM2 JSON 로그의 URL/에러율 빠른 집계 | 로그 파일, 날짜/시간           | 표준 출력(터미널 리포트)                                      |
| `analyze_alb_export.py`   | ALB Export 집계(도메인/도메인+경로)       | `SearchResult1.json`(고정)     | 표준 출력(집계 결과)                                          |

## 2) 사전 요구사항

### 공통

- `bash`
- `python3` (권장 3.9+, `zoneinfo` 사용)
- `ssh`, `scp`, `tar`

### 원격 수집/통합 분석 시

- 대상 서버 SSH 접근 가능
- 대상 서버에서 `pm2` 명령 실행 가능
- sudo 권한이 필요함(필수)
- 수집 스크립트 실행 중 sudo 비밀번호 입력이 필요할 수 있음

### 시간/타임존

- `pm2_incident_report.py` 기본 타임존: `Asia/Seoul`
- 입력 시간 형식: `YYYY-MM-DD HH:MM:SS`

## 3) 스크립트별 사용법

## 3.1 `fetch_pm2_bundle.sh`

### 용도

원격 서버의 PM2 로그/메타를 수집해 로컬 번들(`tar.gz` + 해제 디렉터리)을 생성합니다.

### 기본 실행

```bash
./fetch_pm2_bundle.sh --host <HOST>
```

### 자주 쓰는 실행 예시

```bash
./fetch_pm2_bundle.sh \
  --host 10.0.1.10 \
  --user kpec \
  --app cmes-server \
  --pm2-home /root/.pm2 \
  --meta-extended \
  --outdir ./artifacts
```

### 핵심 옵션

| 옵션                                     | 설명                          | 기본값                        |
| ---------------------------------------- | ----------------------------- | ----------------------------- |
| `--host <host>`                          | SSH 대상 호스트/IP (필수)     | 없음                          |
| `--user <user>`                          | SSH 사용자                    | `kpec` 또는 `SSH_USER`        |
| `--app <name>`                           | PM2 앱명                      | `cmes-server` 또는 `APP_NAME` |
| `--pm2-home <path>`                      | 원격 PM2 홈 경로              | `/root/.pm2`                  |
| `--meta-extended` / `--no-meta-extended` | 확장 PM2 메타 수집 on/off     | on                            |
| `--jump <user@host>`                     | ProxyJump 경유                | 없음                          |
| `--outdir <dir>`                         | 로컬 출력 디렉터리            | `.`                           |
| `--keep-remote`                          | 원격 tar.gz 삭제 생략         | 기본은 삭제                   |

### 수집 파일 목록

#### 기본 수집

- `${PM2_HOME}/pm2.log`
- `${PM2_HOME}/pm2-daemon.log`
- `pm2 list` 결과 (`pm2_list.txt`)
- `pm2 jlist` 결과 (`pm2_jlist.json`)
- `pm2 report` (`pm2_report.txt`)
- PM2 컨텍스트 진단 (`pm2_context_probe.txt`)
- `pm2 describe <app>` (`pm2_describe_<app>.txt`, 앱이 없으면 미존재 안내 메시지 기록)
- `${PM2_HOME}/logs/*` (PM2 앱 로그 전체)

#### 확장 수집(`--meta-extended`)

- `${PM2_HOME}/dump.pm2`
- `${PM2_HOME}/conf.js`
- `${PM2_HOME}/module_conf.json`
- `${PM2_HOME}/pids/*<app>*`
- `pm2 ls` (`pm2_ls.txt`)
- `pm2 prettylist` (`pm2_prettylist.json`)
- `pm2 env <pm_id>` (`pm2_env_<id>.txt`)
- `node -v`, `pm2 -v`, `uname -a`, `uptime`

#### 로컬 점검 파일

- 압축 해제 후 `bundle_check.txt`를 생성해 핵심 파일 존재 여부를 기록
- 점검 대상: `pm2_jlist.json`, `pm2_report.txt`, `pm2_list.txt`
- 누락 시 스크립트는 실패하지 않고 경고만 출력

#### 예시 출력(요약)

```text
[1/4] 원격 서버에서 번들을 생성합니다: kpec@10.0.9.6
[2/4] 로컬로 번들을 다운로드합니다: ./pm2_bundle_10.0.9.6_20260213_090000.tar.gz
[3/4] 로컬에 압축을 해제합니다: ./pm2_bundle_10.0.9.6_20260213_090000
[점검] 번들 루트: ./pm2_bundle_10.0.9.6_20260213_090000/pm2_bundle_20260213_090000
[점검] 핵심 파일 점검 결과: 정상
[4/4] 완료되었습니다.
LOCAL_DIR=./pm2_bundle_10.0.9.6_20260213_090000
```

### 실패 지점(`ERROR_STAGE`)

| 값                  | 의미                                                   |
| ------------------- | ------------------------------------------------------ |
| `sudo`              | sudo 정책 검증/인증 실패 |
| `ssh_remote_bundle` | 원격 번들 생성 단계 실패                               |
| `scp_download`      | 로컬 다운로드 실패                                     |
| `extract`           | 로컬 압축 해제 실패                                    |

- 파일 수집 명령은 가능한 한 `|| true`로 처리하므로, 일부 파일 누락은 경고로 남기고 진행합니다.

## 3.2 `pm2_incident_report.py`

### 용도

통합 CLI입니다. 원격 수집(`--fetch`) 또는 로컬 번들(`--no-fetch`) 기반으로 시간 슬라이스 분석 리포트를 생성합니다.

### 모드 A: 원격 수집 + 리포트

```bash
python3 pm2_incident_report.py \
  --host <HOST> \
  --user <USER> \
  --app cmes-server \
  --start "2026-02-12 14:00:00" \
  --end "2026-02-12 15:40:00" \
  --timezone Asia/Seoul \
  --outdir ./reports
```

### 모드 B: 로컬 번들 재분석

```bash
python3 pm2_incident_report.py \
  --no-fetch \
  --bundle-dir ./pm2_bundle_10.0.1.10_20260212_160000 \
  --app cmes-server \
  --start "2026-02-12 14:00:00" \
  --end "2026-02-12 15:40:00" \
  --timezone Asia/Seoul \
  --outdir ./reports
```

### 핵심 옵션

| 옵션                                     | 설명                                   | 기본값       |
| ---------------------------------------- | -------------------------------------- | ------------ |
| `--start`                                | 분석 시작 시각 (`YYYY-MM-DD HH:MM:SS`) | 필수         |
| `--end`                                  | 분석 종료 시각 (`YYYY-MM-DD HH:MM:SS`) | 필수         |
| `--fetch` / `--no-fetch`                 | 원격 수집 수행 여부                    | `--fetch`    |
| `--bundle-dir`                           | `--no-fetch`일 때 분석 입력 디렉터리   | 없음         |
| `--timezone`                             | 분석 타임존(IANA)                      | `Asia/Seoul` |
| `--top`                                  | 상위 통계 개수                         | `20`         |
| `--min-total`                            | 에러율 계산 최소 표본                  | `20`         |
| `--meta-extended` / `--no-meta-extended` | 원격 수집 시 확장 메타 on/off          | on           |

### 출력 파일(5종)

- `analysis-<start>_<end>.md`
- `analysis-<start>_<end>.summary.json`
- `slice_events.jsonl`
- `slice_restart_events.json`
- `slice_http_stats.json`

### 시간 파싱 지원(슬라이스 기준)

- `YYYY-MM-DD HH:MM:SS`
- `YYYY-MM-DDTHH:MM:SS(.sss)Z` (UTC -> 지정 타임존 변환)
- `MM/DD/YYYY HH:MM:SS`
- `MM/DD/YYYY, HH:MM:SS`
- 타임스탬프 없는 스택 라인은 직전 타임스탬프 이벤트에 귀속

## 3.3 `pm2_log_slice_report.py`

### 용도

PM2 out/error JSON 로그 1개 파일을 대상으로 URL 호출량, 4xx/5xx 수, 에러율을 빠르게 확인합니다.

### 실행 예시(`--hour` 방식)

```bash
python3 pm2_log_slice_report.py \
  --log ./out-nest.log \
  --date 2026-02-12 \
  --hour 14 \
  --top 20
```

### 실행 예시(`--from/--to` 방식)

```bash
python3 pm2_log_slice_report.py \
  --log ./out-nest.log \
  --date 2026-02-12 \
  --from 14:00:00 \
  --to 15:40:00 \
  --host api.example.com \
  --min-total 10
```

### 규칙

- `--hour`를 쓰지 않으면 `--from` + `--to`를 **둘 다** 지정해야 함
- 결과는 파일로 저장하지 않고 표준 출력으로만 제공
- `--host`는 exact match 필터

## 3.4 `analyze_alb_export.py`

### 용도

NCP ALB Access Log Export(JSON Lines)를 읽어서 다음 2가지 집계를 수행합니다.

- 도메인별 지연 합계(`SUM total_ms`) 상위
- 도메인+경로 템플릿별 지연 합계(`SUM total_ms`) 상위

### 입력 전제

- 입력 파일명 고정: 현재 작업 디렉터리의 `SearchResult1.json`

### 실행 예시

```bash
python3 analyze_alb_export.py
python3 analyze_alb_export.py --top 50
python3 analyze_alb_export.py --host kcmes-stg.api-kpec.kr
python3 analyze_alb_export.py --only-2xx --top 20
```

### 핵심 옵션

| 옵션         | 설명                       | 기본값 |
| ------------ | -------------------------- | ------ |
| `--host`     | 특정 host exact match 필터 | 없음   |
| `--top`      | 섹션별 출력 개수           | `30`   |
| `--only-2xx` | 2xx 상태코드만 집계        | off    |

## 4) 권장 실행 시나리오

### 시나리오 A: 원격 수집 + 통합 리포트 1회 실행

1. `pm2_incident_report.py`를 `--fetch` 모드로 실행
2. `analysis-*.md`와 `summary.json` 확인

### 시나리오 B: 이미 받은 번들로 재분석

1. `pm2_incident_report.py --no-fetch --bundle-dir ...` 실행
2. 타임존/시간 구간만 변경해 반복 분석

### 시나리오 C: 특정 로그 단건 빠른 점검

1. `pm2_log_slice_report.py`로 URL/4xx/5xx/에러율 빠르게 확인
2. 이상 구간을 통합 리포트로 확장 분석

### 시나리오 D: ALB export에서 고지연 경로 탐색

1. `analyze_alb_export.py` 실행
2. 도메인+경로 상위 지연 구간 확인 후 PM2 리포트와 교차 검증

## 5) 문제 해결 가이드

### `--host` 관련 오류

- 증상: `ERROR: --host가 필요합니다(또는 SSH_HOST 환경변수를 설정하세요).`
- 조치: `fetch_pm2_bundle.sh`/`pm2_incident_report.py --fetch` 실행 시 `--host`를 명시

### sudo 미가용 환경

- 현재 정책: sudo 필수
- sudo 인증에 실패하면 스크립트는 즉시 실패하는 것이 정상 동작
- 조치 예시:
  - sudoers에 NOPASSWD 권한 부여
  - 실행 계정의 sudo 권한 재구성

### `--no-fetch` 모드 오류

- 증상: `--bundle-dir is required when --no-fetch is used`
- 조치: `--bundle-dir <local_bundle_path>`를 함께 전달

### 소스 누락으로 결론 신뢰도 저하

- `pm2-daemon.log`, `pm2_jlist.json`, `pm2_report.txt` 누락 시 재기동 상관분석 정확도 하락
- `summary.json`의 `sources.missing` 확인 후 재수집

### ALB 입력 파일 없음

- 증상: `File not found: SearchResult1.json`
- 조치: `SearchResult1.json` 파일을 현재 작업 디렉터리에 위치시킨 뒤 실행

## 6) `analyze_alb_export.py` 분석

### 동작 구조

1. `SearchResult1.json`을 JSON Lines로 순회
2. 각 line의 `message`를 `shlex.split`으로 파싱
3. `request` 필드에서 `host/path` 분리
4. 경로의 숫자 세그먼트를 `/{id}`로 템플릿화
5. `DOMAIN` / `DOMAIN+PATH` 단위로 `cnt`, `sum_total_ms`, `sum_target_rt_ms` 집계

### 확인된 제약

- 입력 파일명이 코드에 고정(`SearchResult1.json`)
- 시간 범위 필터 기능 없음
- 상태코드 상세 분해 집계 없음(`--only-2xx` 필터만 존재)
- ALB 로그 필드 위치가 달라지면 파싱 실패 가능
- `json.loads` 예외 처리 부재로 비정상 라인 포함 시 중단 위험

### 운영상 해석 포인트

- 현재 출력은 "고지연 endpoint 후보 탐색"에 적합
- 오류율, 시간대 추세, p95/p99 지연 같은 SLO 분석에는 추가 로직 필요

### 개선 권고(후속 작업)

- `--file` 옵션 추가로 입력 파일명 고정 해제
- `--from/--to` 시간 필터 추가
- status code 분포(2xx/4xx/5xx) 집계 추가
- 비정상 JSON line skip 처리 및 파싱 실패 카운트 노출
- 필요 시 percentile(p95/p99) 계산 추가

## 7) 빠른 점검 명령

```bash
bash fetch_pm2_bundle.sh --help
python3 pm2_incident_report.py --help
python3 pm2_log_slice_report.py --help
python3 analyze_alb_export.py --help
```
