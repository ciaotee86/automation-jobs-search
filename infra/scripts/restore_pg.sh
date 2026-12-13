#!/usr/bin/env bash
# =============================================================================
# PostgreSQL Safe Restore & Verification Script
# Supports both .sql.gz and AES-256-CBC encrypted .sql.gz.enc backups.
#
# Usage:
#   ./infra/scripts/restore_pg.sh backups/postgres/jobhunter_20261213T031500Z.sql.gz.enc --test-restore
#   ./infra/scripts/restore_pg.sh backups/postgres/jobhunter_20261213T031500Z.sql.gz.enc --target-db jobhunter --yes
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ -f "${PROJECT_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${PROJECT_ROOT}/.env"
  set +a
fi

COMPOSE_FILE="${COMPOSE_FILE:-${PROJECT_ROOT}/docker-compose.yml}"
POSTGRES_USER="${POSTGRES_USER:-jobhunter}"
POSTGRES_DB="${POSTGRES_DB:-jobhunter}"

if [[ ! "${POSTGRES_USER}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "[restore_pg] ERROR: Invalid POSTGRES_USER '${POSTGRES_USER}'." >&2
  exit 1
fi
if [[ ! "${POSTGRES_DB}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "[restore_pg] ERROR: Invalid POSTGRES_DB '${POSTGRES_DB}'." >&2
  exit 1
fi

usage() {
  cat <<EOF
Usage: $(basename "$0") <backup_file> [options]

Options:
  --test-restore          Restore into an isolated temporary DB and verify table counts (safe drill)
  --target-db <name>      Explicit target database name (default: POSTGRES_DB)
  --keep-test-db          Keep temporary test database after --test-restore
  --yes                   Skip interactive confirmation when restoring into live POSTGRES_DB
  -h, --help              Show this help message
EOF
}

if [[ $# -lt 1 ]]; then
  usage >&2
  exit 1
fi

BACKUP_FILE=""
TEST_RESTORE=false
KEEP_TEST_DB=false
AUTO_YES=false
TARGET_DB=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --test-restore)
      TEST_RESTORE=true
      shift
      ;;
    --target-db)
      TARGET_DB="${2:-}"
      shift 2
      ;;
    --keep-test-db)
      KEEP_TEST_DB=true
      shift
      ;;
    --yes)
      AUTO_YES=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "[restore_pg] ERROR: Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      if [[ -z "${BACKUP_FILE}" ]]; then
        BACKUP_FILE="$1"
      else
        echo "[restore_pg] ERROR: Unexpected argument: $1" >&2
        exit 1
      fi
      shift
      ;;
  esac
done

if [[ ! -f "${BACKUP_FILE}" ]]; then
  echo "[restore_pg] ERROR: Backup file not found: ${BACKUP_FILE}" >&2
  exit 1
fi

if [[ "${TEST_RESTORE}" == true ]]; then
  TARGET_DB="${TARGET_DB:-${POSTGRES_DB}_restore_test_$(date -u +%Y%m%d%H%M%S)}"
else
  TARGET_DB="${TARGET_DB:-${POSTGRES_DB}}"
fi

if [[ ! "${TARGET_DB}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "[restore_pg] ERROR: Invalid database name '${TARGET_DB}'." >&2
  exit 1
fi

# Verify SHA-256 checksum if present
if [[ -f "${BACKUP_FILE}.sha256" ]]; then
  echo "[restore_pg] Verifying SHA-256 checksum..."
  if command -v sha256sum >/dev/null 2>&1; then
    (cd "$(dirname "${BACKUP_FILE}")" && sha256sum -c "$(basename "${BACKUP_FILE}.sha256")")
  elif command -v shasum >/dev/null 2>&1; then
    (cd "$(dirname "${BACKUP_FILE}")" && shasum -a 256 -c "$(basename "${BACKUP_FILE}.sha256")")
  fi
fi

# Require explicit confirmation before overwriting live database
if [[ "${TEST_RESTORE}" == false && "${TARGET_DB}" == "${POSTGRES_DB}" && "${AUTO_YES}" == false ]]; then
  echo "WARNING: This will overwrite tables in live database '${TARGET_DB}' from '${BACKUP_FILE}'."
  read -r -p "Type 'RESTORE ${TARGET_DB}' to confirm: " CONFIRM
  if [[ "${CONFIRM}" != "RESTORE ${TARGET_DB}" ]]; then
    echo "[restore_pg] Aborted by operator."
    exit 1
  fi
fi

TMP_GZ="$(mktemp /tmp/jobhunter_restore_XXXXXX.sql.gz)"
cleanup() {
  rm -f "${TMP_GZ}"
  if [[ "${TEST_RESTORE}" == true && "${KEEP_TEST_DB}" == false ]]; then
    docker compose -f "${COMPOSE_FILE}" exec -T postgres \
      psql -U "${POSTGRES_USER}" -d postgres -v ON_ERROR_STOP=1 \
      -c "DROP DATABASE IF EXISTS \"${TARGET_DB}\";" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if [[ "${BACKUP_FILE}" == *.enc ]]; then
  if [[ -z "${BACKUP_ENCRYPTION_KEY:-}" ]]; then
    echo "[restore_pg] ERROR: BACKUP_ENCRYPTION_KEY must be set to decrypt ${BACKUP_FILE}." >&2
    exit 1
  fi
  echo "[restore_pg] Decrypting ${BACKUP_FILE}..."
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 \
    -pass env:BACKUP_ENCRYPTION_KEY \
    -in "${BACKUP_FILE}" -out "${TMP_GZ}"
else
  cp "${BACKUP_FILE}" "${TMP_GZ}"
fi

if [[ "${TEST_RESTORE}" == true ]]; then
  echo "[restore_pg] Creating temporary verification database '${TARGET_DB}'..."
  docker compose -f "${COMPOSE_FILE}" exec -T postgres \
    psql -U "${POSTGRES_USER}" -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS \"${TARGET_DB}\";" \
    -c "CREATE DATABASE \"${TARGET_DB}\" OWNER \"${POSTGRES_USER}\";"
fi

echo "[restore_pg] Restoring dump into '${TARGET_DB}'..."
gzip -dc "${TMP_GZ}" | docker compose -f "${COMPOSE_FILE}" exec -T postgres \
  psql -U "${POSTGRES_USER}" -d "${TARGET_DB}" -v ON_ERROR_STOP=1 >/dev/null

echo "[restore_pg] Verifying restored table row counts in '${TARGET_DB}':"
docker compose -f "${COMPOSE_FILE}" exec -T postgres \
  psql -U "${POSTGRES_USER}" -d "${TARGET_DB}" -v ON_ERROR_STOP=1 -c "
    SELECT table_name,
           (xpath('/row/cnt/text()', xml_count))[1]::text::int AS row_count
    FROM (
      SELECT table_name,
             query_to_xml(format('SELECT count(*) AS cnt FROM %I', table_name), false, true, '') AS xml_count
      FROM information_schema.tables
      WHERE table_schema = 'public'
        AND table_name IN ('sources', 'raw_records', 'jobs', 'outreach_messages', 'audit_events')
    ) t
    ORDER BY table_name;
  "

echo "[restore_pg] Restore verification completed successfully."
