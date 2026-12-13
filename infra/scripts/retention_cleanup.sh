#!/usr/bin/env bash
# =============================================================================
# Retention & Disk Hygiene Cleanup Script (25 GB Solare VPS Protection)
# - Purges expired `raw_records` where retention_expires_at < NOW() in batches
# - Preserves `job_evidence` rows (`raw_record_id` FK is ON DELETE SET NULL)
# - Prunes dangling Docker images & stale build cache
#
# Suggested daily cron:
#   30 3 * * * /opt/job-hunter/infra/scripts/retention_cleanup.sh >> /var/log/jobhunter-retention.log 2>&1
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
  echo "[retention_cleanup] ERROR: Invalid POSTGRES_USER '${POSTGRES_USER}'." >&2
  exit 1
fi
if [[ ! "${POSTGRES_DB}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "[retention_cleanup] ERROR: Invalid POSTGRES_DB '${POSTGRES_DB}'." >&2
  exit 1
fi
BATCH_SIZE="${BATCH_SIZE:-5000}"
DRY_RUN=false
SKIP_DOCKER_PRUNE=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --skip-docker-prune)
      SKIP_DOCKER_PRUNE=true
      shift
      ;;
    --batch-size)
      BATCH_SIZE="${2:-5000}"
      shift 2
      ;;
    *)
      echo "[retention_cleanup] ERROR: Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

if [[ ! "${BATCH_SIZE}" =~ ^[0-9]+$ ]] || (( BATCH_SIZE < 1 )); then
  echo "[retention_cleanup] ERROR: --batch-size must be a positive integer." >&2
  exit 1
fi

echo "[retention_cleanup] Checking expired raw_records in '${POSTGRES_DB}'..."
EXPIRED_COUNT="$(
  docker compose -f "${COMPOSE_FILE}" exec -T postgres \
    psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -t -A -v ON_ERROR_STOP=1 \
    -c "SELECT COUNT(*) FROM raw_records WHERE retention_expires_at IS NOT NULL AND retention_expires_at < NOW();"
)"

echo "[retention_cleanup] Expired raw_records found: ${EXPIRED_COUNT}"

if [[ "${DRY_RUN}" == true ]]; then
  echo "[retention_cleanup] Dry run enabled; no rows deleted and no Docker prune executed."
  exit 0
fi

TOTAL_DELETED=0
if (( EXPIRED_COUNT > 0 )); then
  while true; do
    DELETED_BATCH="$(
      docker compose -f "${COMPOSE_FILE}" exec -T postgres \
        psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -t -A -v ON_ERROR_STOP=1 \
        -c "
          WITH target AS (
            SELECT id
            FROM raw_records
            WHERE retention_expires_at IS NOT NULL
              AND retention_expires_at < NOW()
            ORDER BY retention_expires_at ASC
            LIMIT ${BATCH_SIZE}
          ),
          deleted AS (
            DELETE FROM raw_records
            USING target
            WHERE raw_records.id = target.id
            RETURNING raw_records.id
          )
          SELECT COUNT(*) FROM deleted;
        "
    )"
    TOTAL_DELETED=$(( TOTAL_DELETED + DELETED_BATCH ))
    if (( DELETED_BATCH < BATCH_SIZE )); then
      break
    fi
  done

  echo "[retention_cleanup] Deleted ${TOTAL_DELETED} expired raw_records; running VACUUM (ANALYZE)..."
  docker compose -f "${COMPOSE_FILE}" exec -T postgres \
    psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -v ON_ERROR_STOP=1 \
    -c "VACUUM (ANALYZE) raw_records;" >/dev/null
fi

if [[ "${SKIP_DOCKER_PRUNE}" == false ]]; then
  echo "[retention_cleanup] Pruning dangling Docker images and stale build cache..."
  docker image prune -f
  docker builder prune --filter "until=168h" -f
fi

echo "[retention_cleanup] Current disk usage:"
df -h /
echo "[retention_cleanup] Completed (deleted_raw_records=${TOTAL_DELETED})."
