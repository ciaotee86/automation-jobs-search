# KIỂM CHỨNG SAU SỬA — Round 2

> **Ngày kiểm:** 2026-12-13 (sau khi user sửa lúc 19:48–20:07)
> **Phương pháp:** chạy lại toàn bộ test, mọi lệnh CI, và đối chiếu từng mục `Error/BUG_REPORT.md` với source.
> **Không tin báo cáo của bên sửa** — mọi kết luận dưới đây là kết quả chạy thật.

---

## TỔNG KẾT NGẮN

| | Số lượng |
|---|---|
| Đã sửa **đúng** | 12 / 18 mục |
| Đã sửa **sai/thiếu** | 1 (SPEC-01 chưa chạm) |
| **Chưa sửa** | 5 |
| **Lỗi MỚI do bản sửa sinh ra** | 3 |
| **Báo động giả của tao (tao sai)** | 1 (BUG-01) |

**Trạng thái test:** `pytest -q` → **176 passed** ✅
**Trạng thái CI vừa thêm:** ❌ **sẽ fail đỏ ở 3/3 bước** (xem NEW-01)

---

## 1. LỖI CỦA TAO — BUG-01 LÀ BÁO ĐỘNG GIẢ

**Tao sai. Phải đính chính rõ.**

Bên sửa (và `assessment.md`) nói BUG-01 "invalid / already fixed". Tao đã kiểm chứng bằng git:

```bash
git show pre-fix-baseline:backend/modules/analysis/processor.py
```

Kết quả ở baseline:
```python
pending_items = list(jobs)
attempt = 0                          # <-- NGOÀI while, đúng

while pending_items:
    summary.attempts_used = attempt + 1
    ...
    pending_items = next_round_failures
    if not pending_items:
        break
    attempt += 1
    if attempt > max_retries:        # <-- THOÁT ĐÚNG
        break
```

**`attempt = 0` nằm ngoài vòng lặp. Vòng lặp có thoát đúng.** Không có lỗi đốt tiền Gemini.

Nghĩa là mục "BUG-01 CRITICAL" trong `BUG_REPORT.md` là **tao đọc sai** — bản rút gọn context đã làm tao thấy `attempt = 0` nằm trong `while`. Một CLAUDE-style summary của tool đã mô tả sai vị trí dòng và tao không mở lại file gốc để kiểm.

**Bài học áp dụng từ đây:** mọi kết luận "lỗi ở dòng X" phải mở `read` đúng file đó, đúng khoảng dòng đó, trong phiên hiện tại — không dựa vào ghi chú cũ.

`BUG_REPORT.md` đã được sửa lại cho khớp sự thật.

---

## 2. ĐÁNH GIÁ CHẤT LƯỢNG BẢN SỬA

Bản sửa này **tốt hơn mức tao kỳ vọng**. Cụ thể là làm đúng những thứ dễ làm ẩu:

- `run_ai_batch_tick` — commit **thật sự trong vòng lặp** (`main.py:196-210`), không chỉ đổi tên biến.
- `run_discovery_tick` — session **mỗi nguồn** (`main.py:98`), rollback riêng từng nguồn, không có session khổng lồ.
- Bỏ `session.refresh()` ở **cả 3 chỗ** `deduplicator.py` + `raw_store.py`, thêm `expunge()` ở `runner.py:272,274`.
- Adapter được `close()` trong `finally` (`runner.py:347-355`) — đúng chỗ, không leak.
- `backup_pg.sh` phân biệt được **trong-container** (dùng `BACKUP_PG_HOST` + `pg_dump` trực tiếp) và **ngoài host** (dùng `docker compose exec`) — chi tiết này nhiều người bỏ sót.
- Migration `0002` có `downgrade()` thật.

---

## 3. ĐÃ SỬA ĐÚNG — CÓ BẰNG CHỨNG

| Mục | Bằng chứng |
|---|---|
| **BUG-01** | ❌ báo động giả — xem mục 1 |
| **BUG-02** | `main.py:196-210` commit sau mỗi 5 job |
| **BUG-03a** | `main.py:237-239` `commit=True` |
| **BUG-03b** | `qualification/service.py` enqueue khi `QUALIFIED` + `PRIORITY`/`REVIEW` |
| **BUG-04** | `grep session.refresh` trong `deduplicator.py`/`raw_store.py` → **0 kết quả** |
| **BUG-05** | `cron(run_deep_analysis_tick, hour=3, minute=15)` ✅ |
| **BUG-06** | `runner.py:325-369` phân biệt transient/permanent, `consecutive_failures`, auto-disable ở 5 |
| **BUG-07** | `gemini/client.py` cache SDK theo `(api_key, timeout_ms)`, `aclose_cached_sdk_clients()` |
| **BUG-08** | `auth.py:38-48` đọc `CF-Connecting-IP` **chỉ khi** `trust_cloudflare_headers=True`, có validate IPv4/IPv6 |
| **BUG-09** | `main.py:98` session mỗi nguồn |
| **BUG-10** | `security.py` cache `RedisClientWrapper` |
| **BUG-11** | `job_timeout = 900`, `ai_batch_max_jobs = 10` |
| **BUG-12** | `git init` + tag `pre-fix-baseline` ✅ |
| **BUG-13** | `backup_pg.sh:64-67` `exit 1` ở production khi thiếu key ✅ |
| **GAP-01** | `remoteok.py` + `remotive.py` thật, đăng ký trong registry ✅ |
| **GAP-02** | profile `backup` trong compose, có `crond` ✅ |
| **GAP-03** | `WORKER_ENABLE_*` × 6 trong compose + config ✅ |
| **GAP-04** | `GET /api/v1/health/metrics` (`health.py:223`) ✅ |
| **GAP-05** | `.github/workflows/ci.yml` tồn tại — **nhưng sẽ fail**, xem NEW-01 |

**Chạy thật, không tin báo cáo:**
```
pytest -q                    → 176 passed, 1 warning in 89.79s   ✅
ruff check --select F,E9     → All checks passed                  ✅
docker compose config        → exit 0                             ✅
docker compose --profile backup config → exit 0                   ✅
bash -n backup_pg.sh / restore_pg.sh → exit 0                     ✅
npx tsc --noEmit (dashboard) → exit 0                             ✅
```

Ngoài ra tao đã **test thật parser `.env`** của `backup_pg.sh` bằng cách chạy nó với file `.env` chứa payload thử:
- `ARR[0]=inject` → bị regex key loại, không vào bash array. ✅ An toàn.
- `export QUOTED="a b"` → parse đúng, bỏ được dấu nháy. ✅
- Không có BOM trong `.env` thật của mày. ⚠️ Nhưng nếu sau này mày mở `.env` bằng Notepad và save as UTF-8 **có BOM**, dòng đầu (`APP_ENV`) sẽ bị parser bỏ qua im lặng. Xem NEW-03.

---

## 4. LỖI MỚI DO BẢN SỬA SINH RA

### NEW-01 — CI vừa thêm sẽ fail đỏ ngay lần push đầu 🔴

**Vị trí:** `.github/workflows/ci.yml`

**Bằng chứng — chạy đúng lệnh trong CI:**

| Bước CI | Lệnh trong `ci.yml` | Kết quả thật |
|---|---|---|
| Lint | `ruff check backend` | ❌ **363 errors** (130 tự fixable) |
| Typecheck | `mypy backend` | ❌ **80 errors / 30 files** |
| Test | `pytest -q` | ✅ 176 passed |
| Dashboard typecheck | `npm run typecheck` | ✅ exit 0 |
| Dashboard lint | `npm run lint` | ❌ **treo ở prompt tương tác** |

**Về `ruff`:** `fix.md` ghi đã chạy `ruff check --select F,E9` → pass. Nhưng `ci.yml:37` chạy `ruff check backend` **không có `--select`**. Đây là hai lệnh khác nhau. Với `--select F,E9` thì sạch; với config mặc định (I001, E501, B008…) thì 363 lỗi. **Mâu thuẫn trực tiếp giữa `fix.md` và hành vi CI.**

**Về `mypy`:** `pyproject.toml` có `[tool.mypy] strict = true`. Với strict, **48 lỗi nằm trong code production**, không chỉ test:

```
backend\apps\api\deps.py:37: "AsyncGenerator[AsyncSession, None]" has no attribute "__aenter__"
backend\modules\qualification\scorer.py:194-322: 8 × union-attr "None" has no attribute "get"
backend\integrations\gmail\client.py:310,313,332: union-attr / arg-type
backend\integrations\gemini\pool.py:113-126: 4 × union-attr trên redis wrapper
backend\modules\outreach\service.py:892: assignment ColumnElement[bool] vs BooleanClauseList
backend\apps\api\routes\settings.py:145, jobs.py:136,193, gemini\client.py:621: unused "type: ignore"
... + 30 dòng nữa
```

`deps.py:37` đáng chú ý nhất — đó là **dependency injection của toàn bộ API**, nếu nó thật sự sai thì mọi route sẽ chết. Thực tế test pass nên đây là lỗi **annotation**, không phải lỗi runtime. Nhưng nó vẫn chặn CI.

**Về `npm run lint`:** `package.json` khai `"lint": "next lint"`, nhưng **không có** `.eslintrc*` / `eslint.config.*` và **không có** key `eslintConfig` trong `package.json`. Khi chạy, Next.js mở **prompt tương tác** ("How would you like to configure ESLint?"). Chạy tay thì tao thấy prompt; trong GitHub Actions **không có TTY** → prompt treo tới khi job bị timeout. Thêm nữa `next lint` đã deprecated và sẽ bị bỏ ở Next.js 16.

**Cách sửa — chọn theo ý mày:**

*Nhanh (giữ CI xanh, chấp nhận nợ kỹ thuật):*
```yaml
- name: Lint with ruff
  run: ruff check --select F,E9 backend     # khớp đúng phạm vi fix.md đã verify

- name: Typecheck with mypy
  run: mypy backend --ignore-missing-imports || true   # hoặc bỏ hẳn bước này
```
Và trong `apps/dashboard`, tạo `eslint.config.mjs` trước khi bật bước lint.

*Đúng (làm thật):*
1. `ruff check --fix backend` → tự sửa 130 lỗi → còn ~233 lỗi E501 (dòng dài) → thêm `line-length` hoặc format.
2. Sửa 48 lỗi mypy production. Bắt đầu từ `scorer.py` (`None` check trước `.get()`) và `pool.py` (redis wrapper có thể `None`).
3. Tạo ESLint flat config thật cho dashboard, chuyển sang `eslint .` thay `next lint`.

**Khuyến nghị của tao:** làm **nhanh trước** để CI không chặn (nếu không, mọi push sau này đều đỏ và mày sẽ bắt đầu bỏ qua CI — tệ hơn là không có CI), rồi mở task riêng sửa mypy dần.

---

### NEW-02 — `run_discovery_tick` bỏ phí exception có sẵn trong bài toán lock 🟡

**Vị trí:** `backend/apps/worker/main.py:113-118`

```python
except ConflictError:
    await src_session.rollback()
    logger.info(
        "Discovery tick skipped source: scan lock already held",
        extra={"entity_id": str(source_id)},
    )
```

**Vấn đề:** nhánh này **giả định** mọi `ConflictError` nghĩa là "lock đã bị giữ". Nhưng `ConflictError` là exception **dùng chung** trong toàn hệ thống — nó cũng được raise bởi:
- `lifecycle.py:152` — transition lifecycle không hợp lệ
- `jobs.py:564` — duplicate Idempotency-Key
- `jobs.py:613` — job đã archived
- các route sources/jobs khác

Nếu trong lúc discovery có một `ConflictError` **không phải** từ lock (ví dụ nguồn đang ở trạng thái lifecycle xung đột), nó sẽ bị log thành "scan lock already held" ở mức `INFO` và **không tăng bộ đếm `errors`**. Nghĩa là: nguồn đó **âm thầm không được quét** và dashboard báo "ok".

Đây là đúng loại lỗi BUG-06 mà bản sửa vừa khắc phục — lỗi bị che giấu — quay lại ở một nhánh khác.

**Cách sửa:**
```python
except ConflictError as exc:
    await src_session.rollback()
    details = getattr(exc, "details", None) or {}
    if details.get("lock_key") or "lock" in str(exc).lower():
        logger.info("Discovery skipped: scan lock held", extra={"entity_id": str(source_id)})
    else:
        errors += 1
        logger.warning(
            "Discovery tick hit unexpected ConflictError",
            extra={"entity_id": str(source_id), "detail": str(exc)[:200]},
        )
```

`SourceScanLockManager.acquire` nên raise một `ConflictError` có `details={"lock_key": ...}` để phân biệt được chắc chắn, thay vì dò chuỗi.

---

### NEW-03 — Parser `.env` bỏ qua im lặng mọi dòng không khớp regex 🟡

**Vị trí:** `infra/scripts/backup_pg.sh:20-35`

**Vấn đề:** vòng lặp chỉ `export` khi dòng khớp `^([A-Za-z_][A-Za-z0-9_]*)=(.*)$`. Mọi dòng khác bị **bỏ qua không báo**. Các trường hợp thực tế:

| Tình huống | Hành vi |
|---|---|
| File có BOM UTF-8 (Notepad "Save as UTF-8") | Dòng đầu `APP_ENV=production` **bị bỏ**, `APP_ENV` lấy default `production` — may mắn đúng nhưng ngẫu nhiên |
| `${VAR}` trong value | Không expand, key nhận literal `${VAR}` |
| Value có `#` giữa dòng | Được giữ nguyên (thực ra đúng, nhưng khác `source`) |
| Dòng có ký tự trước `=` | Bỏ qua im lặng |

Tao đã **test thật** cả 4 trường hợp trên bằng cách chạy parser với `.env` dựng sẵn. Kết quả: file sạch → đúng hết; file có BOM → mất dòng đầu và chương trình vẫn tiếp tục (với `set -euo pipefail` nó thoát ở chỗ khác).

**Đánh giá mức độ:** không phải lỗ hổng bảo mật. Nhưng nó là "fail silent" — đúng thứ mà chính repo này đang cố tránh ở mọi nơi khác.

**Cách sửa (2 dòng):**
```bash
# Ngay sau khi mở file, strip BOM khỏi dòng đầu:
line="${line#$'\xEF\xBB\xBF'}"
# Và cảnh báo thay vì im lặng khi dòng trông giống biến nhưng không parse được:
elif [[ "${line}" == *=* ]]; then
  echo "[backup_pg] WARNING: Skipping unparseable .env line: ${line%%=*}" >&2
fi
```

---

## 5. CHƯA SỬA

### STILL-01 — SPEC-01: adaptive scheduler vẫn là dead code 🔴

**Đây là lỗi nghiêm trọng nhất còn lại, và bản sửa hoàn toàn không đụng tới.**

```bash
grep -rn "apply_to_source" toàn repo
→ 1 kết quả: chính dòng định nghĩa scheduler.py:143
```

`AdaptiveIntervalCalculator.apply_to_source` vẫn **không có caller nào**. Trong khi đó:
- `tasks.md:28` vẫn ghi `[x] T011 ... [1.2.5] adaptive interval calculator`
- `spec.md:134` vẫn liệt kê `1.2.5 Điều chỉnh chu kỳ quét thích ứng` là chức năng có thật
- `assessment.md` **không nhắc tới SPEC-01..06** — bên sửa chỉ đọc `Error/BUG_REPORT.md`, mà lúc đó file chưa có phần SPEC

**Hệ quả thực tế với mày:** `scan_interval_seconds` vẫn là **hằng số** mày nhập lúc tạo nguồn. Nguồn chết (403, sai URL, API đổi schema) vẫn quét mỗi giờ mãi mãi, ăn CPU + băng thông của VPS. Nguồn tốt không được tăng tần suất.

Với `BUG-06` đã sửa (auto-disable sau 5 lần fail) thì **đỡ hơn trước** — nguồn chết sẽ tự tắt sau 5 giờ. Nhưng đó là "cứu hộ", không phải "tối ưu". Adaptive interval lẽ ra phải giảm tần suất quét **trước khi** phải tắt hẳn.

**Cách sửa:** xem `BUG_REPORT.md` mục SPEC-01 — chỉ cần nối vào `runner.py` sau khi có metrics, dùng interval **mới** để tính `next_scan_at`.

---

### STILL-02 — SPEC-03: vẫn không có Playwright / a11y 🟠
`tasks.md:78` vẫn ghi `[x] T036 ... Playwright E2E/a11y/XSS tests`. Thực tế vẫn chỉ có `dashboard.test.ts` chạy bằng `node:test`. Không `playwright`, không `axe`.

### STILL-03 — SPEC-05: `spec.md:240` vẫn còn ghi chú nháp 🟡
Đoạn "Note on 7.2.8: split cleanly? Let's verify... so there is ZERO và in any leaf!)" vẫn nguyên trong tài liệu chính thức.

### STILL-04 — SPEC-06: vẫn không có `traceability.md` 🟡
Con số "76/76 atomic functions" vẫn không có bảng chứng minh. SPEC-01 là bằng chứng sống rằng con số đó sai.

### STILL-05 — SPEC-02 / SPEC-04: checkbox `tasks.md` vẫn chưa cập nhật 🟡
T019/T020/T012/T016 vẫn `[ ]` dù code và test đã có. Rủi ro: ai đó viết lại thứ đã tồn tại.

---

## 6. VIỆC CẦN LÀM THEO THỨ TỰ

| # | Việc | Lý do ưu tiên |
|---|---|---|
| 1 | **Sửa `ci.yml`** (NEW-01) | Nếu không, mọi push đều đỏ → mày bắt đầu bỏ qua CI → tệ hơn không có CI |
| 2 | **Chạy `alembic upgrade head`** trên DB có sẵn | Migration `0002` chưa apply ở đâu cả. `fix.md` ghi rõ nhưng chưa làm |
| 3 | **Nối `apply_to_source`** (STILL-01) | Lỗi thật duy nhất còn lại trong luồng chạy chính |
| 4 | **Điền `BACKUP_ENCRYPTION_KEY` + `RCLONE_REMOTE`** vào `.env` | Trước khi bật profile `backup`, nếu không nó `exit 1` mỗi đêm |
| 5 | NEW-02 (bắt nhầm `ConflictError`) | Che giấu lỗi — cùng loại với BUG-06 vừa sửa |
| 6 | NEW-03 (parser `.env` fail silent) | Nhỏ, 2 dòng |
| 7 | STILL-02..05 | Tài liệu — làm khi rảnh |

**Kiểm tra DB sau khi sửa:**
```sql
-- Xác nhận migration đã apply
SELECT column_name FROM information_schema.columns
WHERE table_name='sources' AND column_name='consecutive_failures';

-- Xác nhận BUG-03b thực sự hoạt động: có job QUALIFIED trong queue chưa
SELECT count(*) FROM priority_queue_items WHERE status='QUEUED';
```

Nếu query thứ hai vẫn trả 0 sau khi đã có job `QUALIFIED`, thì BUG-03b **chưa thực sự sửa** dù test pass — phải kiểm tại DB thật, không chỉ test SQLite in-memory.

---

## 7. NHỮNG ĐIỀU TAO XÁC NHẬN LÀ ĐÚNG (để mày yên tâm)

- Bản sửa **không làm hỏng gì** — 176/176 test pass, gồm 18 test regression mới.
- Không có secret nào bị log ra; redaction vẫn hoạt động (đã có test).
- `docker compose` và cả profile `backup` parse hợp lệ.
- `backup_pg.sh` chống được injection vào parser `.env` (đã test thật với `ARR[0]=inject`).
- `CF-Connecting-IP` chỉ được tin khi `TRUST_CLOUDFLARE_HEADERS=true` — mặc định `false`, an toàn khi API lộ trực tiếp.
- Adapter mới đều đi qua `create_ssrf_safe_async_client` và `validate_outbound_url_strict`.
- Migration `0002` có `downgrade()` — rollback được.
