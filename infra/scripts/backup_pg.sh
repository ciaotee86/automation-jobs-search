#!/usr/bin/env bash
# =============================================================================
# PostgreSQL Automated Compressed & Encrypted Backup Script
# Target: Solare KVM VPS (8 GB RAM / 25 GB Disk, zero-SLA -> sync off-VPS!)
#
# Optional Off-VPS Sync (Cloudflare R2 / S3 via rclone):
#   1. Configure `rclone config` (e.g. remote named `r2` pointing to R2 bucket)
#   2. Set RCLONE_REMOTE="r2:jobhunter-backups/postgres" in .env
#   3. Or set BACKUP_SYNC_CMD='aws s3 cp "$BACKUP_FILE" s3://my-bucket/pg/'
#   4. Schedule daily via cron:
#      15 3 * * * /opt/job-hunter/infra/scripts/backup_pg.sh >> /var/log/jobhunter-backup.log 2>&1
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ -f "${PROJECT_ROOT}/.env" ]]; then
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    line="${line#$'\xEF\xBB\xBF'}"
    [[ "${line}" =~ ^[[:space:]]*$ || "${line}" =~ ^[[:space:]]*# ]] && continue
    line="${line#export }"
    if [[ "${line}" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      if [[ ( "${val}" == \"*\" && "${val}" == *\" ) || ( "${val}" == \'*\' && "${val}" == *\' ) ]]; then
        val="${val:1:${#val}-2}"
      fi
      if [[ -z "${!key+x}" ]]; then
        export "${key}=${val}"
      fi
    elif [[ "${line}" == *=* ]]; then
      echo "[backup_pg] WARNING: Skipping unparseable .env line: ${line%%=*}" >&2
    fi
  done < "${PROJECT_ROOT}/.env"
fi

COMPOSE_FILE="${COMPOSE_FILE:-${PROJECT_ROOT}/docker-compose.yml}"
BACKUP_DIR="${BACKUP_DIR:-${PROJECT_ROOT}/backups/postgres}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
BACKUP_MAX_FILES="${BACKUP_MAX_FILES:-14}"
POSTGRES_USER="${POSTGRES_USER:-jobhunter}"
POSTGRES_DB="${POSTGRES_DB:-jobhunter}"
if [[ ! "${POSTGRES_USER}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "[backup_pg] ERROR: Invalid POSTGRES_USER '${POSTGRES_USER}'." >&2
  exit 1
fi
if [[ ! "${POSTGRES_DB}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "[backup_pg] ERROR: Invalid POSTGRES_DB '${POSTGRES_DB}'." >&2
  exit 1
fi
if [[ -n "${BACKUP_PG_HOST:-}" && ! "${BACKUP_PG_HOST}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "[backup_pg] ERROR: Invalid BACKUP_PG_HOST '${BACKUP_PG_HOST}'." >&2
  exit 1
fi
BACKUP_PG_PORT="${BACKUP_PG_PORT:-5432}"
if [[ ! "${BACKUP_PG_PORT}" =~ ^[0-9]+$ ]]; then
  echo "[backup_pg] ERROR: Invalid BACKUP_PG_PORT '${BACKUP_PG_PORT}'." >&2
  exit 1
fi

APP_ENV_NORM="$(printf '%s' "${APP_ENV:-production}" | tr '[:upper:]' '[:lower:]')"
ALLOW_UNENCRYPTED_NORM="$(printf '%s' "${ALLOW_UNENCRYPTED_BACKUP:-false}" | tr '[:upper:]' '[:lower:]')"

if [[ "${APP_ENV_NORM}" == "production" && -z "${BACKUP_ENCRYPTION_KEY:-}" && "${ALLOW_UNENCRYPTED_NORM}" != "true" ]]; then
  echo "[backup_pg] ERROR: BACKUP_ENCRYPTION_KEY must be set when APP_ENV=production (or set ALLOW_UNENCRYPTED_BACKUP=true to override)." >&2
  exit 1
fi

if [[ "${APP_ENV_NORM}" == "production" && -z "${RCLONE_REMOTE:-}" && -z "${BACKUP_SYNC_CMD:-}" ]]; then
  echo "[backup_pg] WARNING: Neither RCLONE_REMOTE nor BACKUP_SYNC_CMD is set in production; backup is local-only (not synced off-VPS)." >&2
fi
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BASE_NAME="${POSTGRES_DB}_${TIMESTAMP}"
RAW_DUMP="${BACKUP_DIR}/${BASE_NAME}.sql.gz"
ENC_DUMP="${RAW_DUMP}.enc"
TMP_DUMP="${RAW_DUMP}.tmp"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

cleanup() {
  rm -f "${TMP_DUMP}"
}
trap cleanup EXIT

echo "[backup_pg] Starting PostgreSQL backup for db='${POSTGRES_DB}' at ${TIMESTAMP}"

if [[ -n "${BACKUP_PG_HOST:-}" ]]; then
  pg_dump -h "${BACKUP_PG_HOST}" -p "${BACKUP_PG_PORT}" \
    -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" \
    --no-owner --no-privileges --clean --if-exists \
    | gzip -9 > "${TMP_DUMP}"
else
  docker compose -f "${COMPOSE_FILE}" exec -T postgres \
    pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" \
    --no-owner --no-privileges --clean --if-exists \
    | gzip -9 > "${TMP_DUMP}"
fi

if [[ ! -s "${TMP_DUMP}" ]]; then
  echo "[backup_pg] ERROR: Dump file is empty." >&2
  exit 1
fi

mv "${TMP_DUMP}" "${RAW_DUMP}"

FINAL_FILE="${RAW_DUMP}"
if [[ -n "${BACKUP_ENCRYPTION_KEY:-}" ]]; then
  openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt \
    -pass env:BACKUP_ENCRYPTION_KEY \
    -in "${RAW_DUMP}" -out "${ENC_DUMP}"
  rm -f "${RAW_DUMP}"
  FINAL_FILE="${ENC_DUMP}"
  echo "[backup_pg] Encrypted backup created: ${FINAL_FILE}"
else
  echo "[backup_pg] WARNING: BACKUP_ENCRYPTION_KEY not set (APP_ENV=${APP_ENV_NORM}, ALLOW_UNENCRYPTED_BACKUP=${ALLOW_UNENCRYPTED_NORM}); backup stored unencrypted at ${FINAL_FILE}" >&2
fi

chmod 600 "${FINAL_FILE}"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "${FINAL_FILE}" > "${FINAL_FILE}.sha256"
elif command -v shasum >/dev/null 2>&1; then
  shasum -a 256 "${FINAL_FILE}" > "${FINAL_FILE}.sha256"
fi

# -----------------------------------------------------------------------------
# Local Disk Rotation (25 GB VPS Protection)
# -----------------------------------------------------------------------------
find "${BACKUP_DIR}" -maxdepth 1 -type f \( -name "${POSTGRES_DB}_*.sql.gz" -o -name "${POSTGRES_DB}_*.sql.gz.enc" -o -name "${POSTGRES_DB}_*.sha256" \) \
  -mtime +"${BACKUP_RETENTION_DAYS}" -delete

mapfile -t ALL_BACKUPS < <(
  find "${BACKUP_DIR}" -maxdepth 1 -type f \( -name "${POSTGRES_DB}_*.sql.gz" -o -name "${POSTGRES_DB}_*.sql.gz.enc" \) \
    -printf '%T@ %p\n' 2>/dev/null | sort -rn | awk '{print $2}'
)

if (( ${#ALL_BACKUPS[@]} > BACKUP_MAX_FILES )); then
  for old_file in "${ALL_BACKUPS[@]:BACKUP_MAX_FILES}"; do
    echo "[backup_pg] Pruning excess local backup: ${old_file}"
    rm -f "${old_file}" "${old_file}.sha256"
  done
fi

# -----------------------------------------------------------------------------
# Off-VPS Sync Hook (Cloudflare R2 / S3 / rclone)
# -----------------------------------------------------------------------------
if [[ -n "${RCLONE_REMOTE:-}" ]]; then
  if command -v rclone >/dev/null 2>&1; then
    echo "[backup_pg] Syncing backup to rclone remote: ${RCLONE_REMOTE}"
    rclone copy "${FINAL_FILE}" "${RCLONE_REMOTE}"
    if [[ -f "${FINAL_FILE}.sha256" ]]; then
      rclone copy "${FINAL_FILE}.sha256" "${RCLONE_REMOTE}"
    fi
  else
    echo "[backup_pg] ERROR: RCLONE_REMOTE is set but 'rclone' binary is not installed." >&2
    exit 1
  fi
elif [[ -n "${BACKUP_SYNC_CMD:-}" ]]; then
  echo "[backup_pg] Running custom BACKUP_SYNC_CMD hook"
  BACKUP_FILE="${FINAL_FILE}" bash -c "${BACKUP_SYNC_CMD}"
fi

echo "[backup_pg] Completed successfully: ${FINAL_FILE}"
