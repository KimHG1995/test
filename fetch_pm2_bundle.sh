#!/usr/bin/env bash
set -euo pipefail

# ---------------------------
# Defaults (env var first, else fallback)
# ---------------------------
SSH_USER_DEFAULT="${SSH_USER:-kpec}"
SSH_HOST_DEFAULT="${SSH_HOST:-10.0.9.6}"
APP_NAME_DEFAULT="${APP_NAME:-cmes-server}"
REMOTE_PM2_HOME_DEFAULT="${REMOTE_PM2_HOME:-/root/.pm2}"
OUTDIR_DEFAULT="${OUTDIR:-.}"
PROXYJUMP_DEFAULT="${PROXYJUMP:-}"
META_EXTENDED_DEFAULT="${META_EXTENDED:-1}"   # 1: collect extra pm2 metadata
KEEP_REMOTE_DEFAULT="${KEEP_REMOTE:-0}"       # 1: keep remote tar.gz
ASKPASS_DEFAULT="${ASKPASS:-1}"               # 1: prompt sudo password

usage() {
  cat <<'USAGE'
사용법:
  ./fetch_pm2_bundle.sh --host <host> [options]

옵션:
  --host <host>            SSH 대상 호스트/IP (기본값이 placeholder면 필수)
  --user <user>            SSH 사용자 (기본: env SSH_USER 또는 kpec)
  --app <name>             PM2 앱 이름 (기본: env APP_NAME 또는 cmes-server)
  --pm2-home <path>        원격 PM2_HOME 경로 (기본: env REMOTE_PM2_HOME 또는 /root/.pm2)
  --meta-extended          확장 PM2 메타데이터 수집(기본: 켜짐)
  --no-meta-extended       확장 PM2 메타데이터 수집 끔
  --jump <user@host>       ProxyJump 경유 (예: bastion@1.2.3.4)
  --outdir <dir>           로컬 출력 디렉터리 (기본: 현재 디렉터리 '.')
  --keep-remote            다운로드 후 원격 번들(tar.gz) 유지 (기본: 삭제)
  --no-askpass             sudo 비번 입력 프롬프트 비활성화(ASKPASS=0)
  -h, --help               도움말 출력

예시:
  ./fetch_pm2_bundle.sh --host 10.0.9.6
  ./fetch_pm2_bundle.sh --host 10.0.9.6 --app cmes-server --pm2-home /root/.pm2
  ./fetch_pm2_bundle.sh --host 10.0.1.10 --jump bastion@203.0.113.10
USAGE
}

# ---------------------------
# CLI parse
# ---------------------------
SSH_USER="$SSH_USER_DEFAULT"
SSH_HOST="$SSH_HOST_DEFAULT"
APP_NAME="$APP_NAME_DEFAULT"
REMOTE_PM2_HOME="$REMOTE_PM2_HOME_DEFAULT"
OUTDIR="$OUTDIR_DEFAULT"
PROXYJUMP="$PROXYJUMP_DEFAULT"
META_EXTENDED="$META_EXTENDED_DEFAULT"
KEEP_REMOTE="$KEEP_REMOTE_DEFAULT"
ASKPASS="$ASKPASS_DEFAULT"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --user) SSH_USER="$2"; shift 2;;
    --host) SSH_HOST="$2"; shift 2;;
    --app) APP_NAME="$2"; shift 2;;
    --pm2-home) REMOTE_PM2_HOME="$2"; shift 2;;
    --meta-extended) META_EXTENDED="1"; shift 1;;
    --no-meta-extended) META_EXTENDED="0"; shift 1;;
    --jump) PROXYJUMP="$2"; shift 2;;
    --outdir) OUTDIR="$2"; shift 2;;
    --keep-remote) KEEP_REMOTE="1"; shift 1;;
    --no-askpass) ASKPASS="0"; shift 1;;
    -h|--help) usage; exit 0;;
    *) echo "알 수 없는 옵션: $1"; usage; exit 1;;
  esac
done

if [[ -z "$SSH_HOST" || "$SSH_HOST" == "YOUR_SERVER_IP_OR_HOST" ]]; then
  echo "ERROR: --host가 필요합니다."
  usage
  exit 1
fi

if [[ "$META_EXTENDED" != "0" && "$META_EXTENDED" != "1" ]]; then
  echo "ERROR: META_EXTENDED 값은 0 또는 1이어야 합니다."
  exit 1
fi

mkdir -p "$OUTDIR"

# ---------------------------
# SSH/SCP options
# ---------------------------
SSH_OPTS=(-o ServerAliveInterval=30 -o ServerAliveCountMax=3)
if [[ -n "$PROXYJUMP" ]]; then
  SSH_OPTS+=(-o "ProxyJump=${PROXYJUMP}")
fi

# ---------------------------
# Names with timestamp
# ---------------------------
TS="$(date +%Y%m%d_%H%M%S)"
REMOTE_DIR="/tmp/pm2_bundle_${TS}"
REMOTE_TGZ="${REMOTE_DIR}.tar.gz"

LOCAL_TGZ="${OUTDIR%/}/pm2_bundle_${SSH_HOST}_${TS}.tar.gz"
LOCAL_DIR="${OUTDIR%/}/pm2_bundle_${SSH_HOST}_${TS}"

# ---------------------------
# Read sudo password (local prompt)
# ---------------------------
SUDOPASS=""
if [[ "$ASKPASS" == "1" ]]; then
  # -s: silent input
  read -r -s -p "[sudo] password for ${SSH_USER}@${SSH_HOST}: " SUDOPASS
  echo
  if [[ -z "$SUDOPASS" ]]; then
    echo "ERROR: sudo 비밀번호가 비어있습니다."
    exit 10
  fi
fi

# ---------------------------
# Remote script template
# (Runs as root via sudo -S bash -s)
# ---------------------------
REMOTE_SCRIPT="$(cat <<'__REMOTE__'
set -euo pipefail

REMOTE_DIR="__REMOTE_DIR__"
REMOTE_TGZ="__REMOTE_TGZ__"
REMOTE_PM2_HOME="__REMOTE_PM2_HOME__"
APP_NAME="__APP_NAME__"
SSH_USER="__SSH_USER__"
META_EXTENDED="__META_EXTENDED__"

mkdir -p "$REMOTE_DIR"

# PM2 daemon logs (if exist)
cp -a "${REMOTE_PM2_HOME}/pm2.log" "$REMOTE_DIR/" 2>/dev/null || true
cp -a "${REMOTE_PM2_HOME}/pm2-daemon.log" "$REMOTE_DIR/" 2>/dev/null || true

# PM2 context probe
{
  echo "## whoami"; whoami || true
  echo "## date"; date || true
  echo
  echo "## pm2 version"; pm2 -v 2>&1 || true
  echo "## node version"; node -v 2>&1 || true
  echo
  echo "## pm2 list"; pm2 list 2>&1 || true
  echo
  echo "## env | grep PM2"; env | grep -E '^PM2|PM2_HOME' 2>&1 || true
} > "$REMOTE_DIR/pm2_context_probe_root.txt" 2>&1 || true

# PM2 snapshots (root context)
pm2 list   > "$REMOTE_DIR/pm2_list.txt"   2>&1 || true
pm2 jlist  > "$REMOTE_DIR/pm2_jlist.json" 2>&1 || true
pm2 report > "$REMOTE_DIR/pm2_report.txt" 2>&1 || true

# describe if exists
if grep -Fq "\"name\":\"${APP_NAME}\"" "$REMOTE_DIR/pm2_jlist.json" 2>/dev/null \
  || grep -Fq "\"name\": \"${APP_NAME}\"" "$REMOTE_DIR/pm2_jlist.json" 2>/dev/null; then
  pm2 describe "$APP_NAME" > "$REMOTE_DIR/pm2_describe_${APP_NAME}.txt" 2>&1 || true
else
  echo "PM2 앱 '${APP_NAME}' 을(를) root PM2 컨텍스트에서 찾지 못했습니다." > "$REMOTE_DIR/pm2_describe_${APP_NAME}.txt"
fi

# Extended metadata (optional)
if [[ "$META_EXTENDED" == "1" ]]; then
  cp -a "${REMOTE_PM2_HOME}/dump.pm2" "$REMOTE_DIR/" 2>/dev/null || true
  cp -a "${REMOTE_PM2_HOME}/conf.js" "$REMOTE_DIR/" 2>/dev/null || true
  cp -a "${REMOTE_PM2_HOME}/module_conf.json" "$REMOTE_DIR/" 2>/dev/null || true

  mkdir -p "$REMOTE_DIR/pids" 2>/dev/null || true
  if [[ -d "${REMOTE_PM2_HOME}/pids" ]]; then
    cp -a "${REMOTE_PM2_HOME}/pids/." "$REMOTE_DIR/pids/" 2>/dev/null || true
  fi

  pm2 ls > "$REMOTE_DIR/pm2_ls.txt" 2>&1 || true
  pm2 prettylist > "$REMOTE_DIR/pm2_prettylist.json" 2>&1 || true

  uname -a > "$REMOTE_DIR/uname.txt" 2>&1 || true
  uptime > "$REMOTE_DIR/uptime.txt" 2>&1 || true
fi

# PM2 app logs (copy entire logs dir)
LOG_DIR="${REMOTE_PM2_HOME}/logs"
mkdir -p "$REMOTE_DIR/logs" 2>/dev/null || true
if [[ -d "$LOG_DIR" ]]; then
  # include everything under logs
  cp -a "${LOG_DIR}/." "$REMOTE_DIR/logs/" 2>/dev/null || true
  ls -lah "$LOG_DIR" > "$REMOTE_DIR/pm2_logs_ls.txt" 2>&1 || true
else
  echo "LOG_DIR not found: $LOG_DIR" > "$REMOTE_DIR/pm2_logs_ls.txt"
fi

# Compress
tar -czf "$REMOTE_TGZ" -C /tmp "$(basename "$REMOTE_DIR")"

# Make it downloadable by SSH user
chown "${SSH_USER}:${SSH_USER}" "$REMOTE_TGZ" 2>/dev/null || true

ls -lh "$REMOTE_TGZ" || true
__REMOTE__
)"

# Placeholder replace (safe enough for these simple values; avoid weird chars in args)
REMOTE_SCRIPT="${REMOTE_SCRIPT//__REMOTE_DIR__/${REMOTE_DIR}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__REMOTE_TGZ__/${REMOTE_TGZ}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__REMOTE_PM2_HOME__/${REMOTE_PM2_HOME}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__APP_NAME__/${APP_NAME}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__SSH_USER__/${SSH_USER}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__META_EXTENDED__/${META_EXTENDED}}"

echo "[1/4] 원격 서버에서 번들을 생성합니다: ${SSH_USER}@${SSH_HOST}"
if [[ "$ASKPASS" == "1" ]]; then
  # 비번 + 스크립트를 같은 stdin으로 보내서 sudo -S가 비번을 먹고, bash가 스크립트를 먹게 한다.
  cat <(printf '%s\n' "$SUDOPASS") <(printf '%s\n' "$REMOTE_SCRIPT") \
    | ssh "${SSH_OPTS[@]}" "${SSH_USER}@${SSH_HOST}" "sudo -S -p '' bash -s"
else
  # 비번 없이 시도(원격 sudoers가 NOPASSWD인 경우)
  printf '%s\n' "$REMOTE_SCRIPT" \
    | ssh "${SSH_OPTS[@]}" "${SSH_USER}@${SSH_HOST}" "sudo -S -p '' bash -s"
fi

echo "[2/4] 로컬로 번들을 다운로드합니다: ${LOCAL_TGZ}"
scp "${SSH_OPTS[@]}" "${SSH_USER}@${SSH_HOST}:${REMOTE_TGZ}" "${LOCAL_TGZ}"

echo "[3/4] 로컬에 압축을 해제합니다: ${LOCAL_DIR}"
mkdir -p "${LOCAL_DIR}"
tar -xzf "${LOCAL_TGZ}" -C "${LOCAL_DIR}"

# Determine bundle root
EXPECTED_REMOTE_BUNDLE_DIR="${LOCAL_DIR}/$(basename "${REMOTE_DIR}")"
BUNDLE_ROOT="$EXPECTED_REMOTE_BUNDLE_DIR"
if [[ ! -d "$BUNDLE_ROOT" ]]; then
  CANDIDATE="$(find "${LOCAL_DIR}" -mindepth 1 -maxdepth 2 -type d -name 'pm2_bundle_*' | head -n 1 || true)"
  if [[ -n "$CANDIDATE" ]]; then
    BUNDLE_ROOT="$CANDIDATE"
  else
    BUNDLE_ROOT="${LOCAL_DIR}"
  fi
fi

echo "[INFO] 번들 루트: ${BUNDLE_ROOT}"
echo "[INFO] 핵심 파일:"
ls -lah "${BUNDLE_ROOT}/pm2_list.txt" "${BUNDLE_ROOT}/pm2_jlist.json" "${BUNDLE_ROOT}/pm2_report.txt" 2>/dev/null || true
echo "[INFO] 로그 디렉토리:"
ls -lah "${BUNDLE_ROOT}/logs" 2>/dev/null || true

if [[ "$KEEP_REMOTE" == "0" ]]; then
  echo "[cleanup] 원격 번들 파일 삭제"
  if [[ "$ASKPASS" == "1" ]]; then
    cat <(printf '%s\n' "$SUDOPASS") <(printf '%s\n' "rm -rf '${REMOTE_DIR}' '${REMOTE_TGZ}' || true") \
      | ssh "${SSH_OPTS[@]}" "${SSH_USER}@${SSH_HOST}" "sudo -S -p '' bash -s"
  else
    printf '%s\n' "rm -rf '${REMOTE_DIR}' '${REMOTE_TGZ}' || true" \
      | ssh "${SSH_OPTS[@]}" "${SSH_USER}@${SSH_HOST}" "sudo -S -p '' bash -s"
  fi
fi

# Clear password from memory as best-effort
SUDOPASS=""

echo "[4/4] 완료되었습니다."
echo "로컬 아카이브: ${LOCAL_TGZ}"
echo "로컬 폴더  : ${LOCAL_DIR}"
echo "번들 루트  : ${BUNDLE_ROOT}"
echo
echo "확인할 파일:"
echo "  ${BUNDLE_ROOT}/pm2_jlist.json"
echo "  ${BUNDLE_ROOT}/pm2_list.txt"
echo "  ${BUNDLE_ROOT}/pm2_report.txt"
echo "  ${BUNDLE_ROOT}/pm2_context_probe_root.txt"
echo "  ${BUNDLE_ROOT}/pm2_describe_${APP_NAME}.txt"
echo "  ${BUNDLE_ROOT}/logs/ (PM2 logs 전체)"
