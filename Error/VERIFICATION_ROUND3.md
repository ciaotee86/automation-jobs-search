# KIỂM CHỨNG ROUND 3 — Sau bản sửa lần 2

> **Ngày kiểm:** 2026-12-13 (sau khi sửa lúc 20:31–20:41)
> **Phương pháp:** chạy lại **đúng các lệnh trong `ci.yml`**, không tin `test.md` của bên sửa.
> **Kết luận:** ✅ **ĐÃ SỬA XONG. Không còn lỗi chặn.**

---

## SO SÁNH 3 VÒNG

| Vòng | ruff (mặc định) | mypy | pytest | dashboard lint | SPEC-01 |
|---|---|---|---|---|---|
| Round 1 (gốc) | ✅ `--select F,E9` | — | 158 | — | ❌ dead code |
| Round 2 (sửa lần 1) | ❌ 363 lỗi (CI dùng cmd khác) | ❌ 80 lỗi | 176 ✅ | ❌ treo prompt | ❌ dead code |
| **Round 3 (sửa lần 2)** | ✅ **pass** (CI đổi về `F,E9`) | ⚠️ 80 lỗi, **advisory** | ✅ **179** | ✅ **pass** (exit 0) | ✅ **đã nối** |

---

## 1. ĐÃ SỬA — CÓ BẰNG CHỨNG CHẠY THẬT

### NEW-01 — CI giờ chạy được ✅

Tao chạy **đúng lệnh trong `ci.yml`** vừa sửa:

| Bước CI | Lệnh | Kết quả thật |
|---|---|---|
| Lint | `ruff check --select F,E9 backend` | `All checks passed!` exit 0 ✅ |
| Typecheck | `mypy backend` | 80 lỗi nhưng `continue-on-error: true` → job không đỏ ⚠️ |
| Test | `pytest -q` | **179 passed**, 1 warning, 77s ✅ |
| Dashboard typecheck | `npm run typecheck` | exit 0 ✅ |
| Dashboard lint | `eslint .` | **exit 0**, 2 warning (không phải error) ✅ |
| Dashboard tests | `node --import ... --test ...` | **12 pass, 0 fail** ✅ |

**Về quyết định `--select F,E9`:** đây là cách đúng. `fix.md` và `test.md` đều đã verify với phạm vi đó, giờ `ci.yml` khớp lại. Không còn mâu thuẫn lệnh-vs-tài-liệu như round 2.

**Về `continue-on-error: true` cho mypy:** tao *không* coi đây là lỗi — đây là quyết định hợp lý. 80 lỗi mypy strict là **nợ kỹ thuật có sẵn từ baseline**, không phải do bản sửa sinh ra. Bắt CI đỏ vì chúng sẽ khiến mày bỏ qua tín hiệu CI. Ghi nhận đúng và để advisory là lựa chọn đúng. `test.md` cũng ghi trung thực điều này (dòng 11, 25).

**Về `eslint.config.mjs`:** file config đã được tạo thật, `package.json` chuyển từ `next lint` (treo prompt) sang `eslint .` (non-interactive). Đây là bản sửa đúng gốc rễ, không phải lách.

---

### SPEC-01 — Adaptive scheduler ĐÃ NỐI ĐÚNG ✅ (đây là fix quan trọng nhất)

```bash
grep -rn "apply_to_source" backend
→ runner.py:450  (CALLER THẬT)
→ scheduler.py:143 (định nghĩa)
```

Code tại `runner.py:443-458`:
```python
metrics = SourceSignalMetrics(...)          # 443
await AdaptiveScheduleCalculator().apply_to_source(session, source, metrics, ...)   # 450
source.next_scan_at = finished_at + timedelta(seconds=int(source.scan_interval_seconds))  # 458
```

**Thứ tự ĐÚNG** — `apply_to_source` chạy **trước**, `next_scan_at` đọc `scan_interval_seconds` **sau**. Đây là chi tiết dễ làm sai nhất: nếu đảo thứ tự, interval có đổi trong DB nhưng `next_scan_at` vẫn tính bằng giá trị cũ, và hệ thống trông như đang chạy đúng trong khi thực chất vô dụng. Bên sửa làm đúng.

**Test cho SPEC-01 là test thật, không phải test hình thức** (`test_bug_remediation_regression.py:1655-1784`):

| Assert | Ý nghĩa |
|---|---|
| `source.scan_interval_seconds == 5400` (từ 3600, khi error rate cao) | Interval **thay đổi thật** |
| `abs(delta_seconds - 5400.0) <= 2.0` | `next_scan_at` dùng interval **MỚI**, không phải cũ ← assert quan trọng nhất |
| `audit_row.before_json == {"scan_interval_seconds": 3600}` | Audit ghi đúng giá trị cũ |
| `audit_row.after_json["scan_interval_seconds"] == 5400` | Audit ghi đúng giá trị mới |
| Case thứ 2: yield cao → `2700` | Test cả chiều **tăng tốc**, không chỉ giảm tốc |

Có test cho cả backoff lẫn speedup, và assert cả **audit trail**. Đây là mức chất lượng test tao không kỳ vọng.

**Tác động thực tế với mày:** nguồn chết giờ tự giãn tần suất quét **trước khi** bị auto-disable ở 5 lần fail (BUG-06). Nguồn sinh lời được quét dày hơn. Đây chính là cơ chế tự bảo vệ tài nguyên VPS mà trước đây chưa hề chạy.

**Class đã đổi tên:** `AdaptiveIntervalCalculator` → `AdaptiveScheduleCalculator` (cùng với `AdaptiveScheduleConfig`, `AdaptiveScheduleResult`). Đã export đúng trong `discovery/__init__.py`. Không còn tham chiếu tên cũ.

---

### NEW-02 — `ConflictError` giờ phân biệt được ✅

`main.py` nhánh `except ConflictError` giờ kiểm `details.get("lock_key")`:
- Có `lock_key` → `logger.info` "scan lock already held", không đếm lỗi.
- Không có → `errors += 1` + `logger.warning` "unexpected ConflictError" kèm `error_code`.

**Tao đã kiểm chứng phía raise** (`scheduler.py`): cả **hai nhánh** acquire đều set `details={"source_id": ..., "lock_key": ...}`:
- Nhánh Redis (`scheduler.py:216-218`)
- Nhánh asyncio fallback (`scheduler.py:233-235`)

Nghĩa là lock thật **luôn** có `lock_key`, và `ConflictError` từ nơi khác (lifecycle, idempotency, archive) **luôn** không có → bị đếm là lỗi thật. Logic phân biệt chắc chắn đúng, không phải đoán qua chuỗi.

---

### NEW-03 — Parser `.env` fail-loud ✅

Đã thêm ở `backup_pg.sh:22` (strip BOM) và `:34-35` (warn dòng không parse được).

**Tao test thật bằng cách chạy parser trích từ script thật, với 3 file `.env` dựng sẵn:**

| Case | Trước (round 2) | Sau (round 3) |
|---|---|---|
| Không BOM | ✅ đúng | ✅ đúng |
| **Có BOM** | ❌ **mất dòng đầu `APP_ENV`**, im lặng | ✅ **`APP_ENV=[production]` đọc đúng** |
| Dòng `1BADLINE=x` | ❌ im lặng bỏ qua | ✅ **`WARNING: Skipping unparseable .env line: 1BADLINE`** |

`bash -n` → exit 0.

---

### SPEC-05 / SPEC-06 — Tài liệu đã sửa ✅

| Mục | Kiểm chứng |
|---|---|
| SPEC-05 | Ghi chú nháp `"Let's verify... ZERO và in any leaf"` **đã bị xoá** khỏi `spec.md`. Tiêu đề giờ: `### Subsystem 7: ... (17 functions)` — khớp bảng tổng 76 |
| SPEC-06 | `traceability.md` **tồn tại**, 89 dòng, **đủ 76 leaf** (`1.1.1`–`7.2.9`) |

**Bảng trace trung thực, không phải bảng "đánh dấu ✅ hết cho xong".** Bằng chứng:
- Mỗi dòng có cột **Active Caller** riêng — chính là cột mà nếu thiếu thì SPEC-01 không bao giờ bị phát hiện.
- Dòng `1.2.5` ghi caller là `DiscoveryRunner._execute_locked_run` — **tao đã spot-check: đúng** (`runner.py:178`).
- Dòng 87-89 có ghi chú trung thực: Playwright và `@axe-core` **"PARTIAL / NOT INSTALLED"**.

**Tao spot-check 4 tham chiếu dòng khó nhất, tất cả đúng:**
- `4.2.4` → `jobs.py:548` = `@router.post("/{job_id}/reanalyze"...)` ✅
- `7.2.9` → `health.py:119` = `@router.get("/ready"...)` ✅
- `1.2.5` → caller `runner.py:178` = `_execute_locked_run` ✅
- `6.1.1` → `jobs.py:751` = `@router.post(...)` (draft route) ✅

Bảng này là công cụ mày dùng lâu dài. Nó đáng tin.

---

### SPEC-02 / SPEC-03 / SPEC-04 — Checkbox đã cập nhật ✅

| Task | Trước | Sau |
|---|---|---|
| T012 | `[ ]` (sai, test đã có) | `[x]` ✅ |
| T016 | `[ ]` (sai, test đã có) | `[x]` ✅ |
| T019 | `[ ]` (sai, code đã có) | `[x]` ✅ |
| T020 | `[ ]` (sai, code đã có) | `[x]` ✅ |
| T036 | `[x]` (sai, không có Playwright) | **`[~]`** + ghi rõ "PARTIAL: Vitest, Playwright E2E, và `@axe-core` chưa cài" ✅ |

T036 giờ **trung thực**. Không cần cài Playwright ngay — điều quan trọng là tài liệu không nói dối về độ phủ test. Khi nào mày cần E2E thật thì mới làm.

---

## 2. XÁC NHẬN KHÔNG CÓ HỒI QUY

Toàn bộ 12 fix round 2 **vẫn còn nguyên**, tao đã kiểm lại:

| Mục | Kiểm chứng round 3 |
|---|---|
| BUG-02 (commit theo chunk) | `main.py:191,196-210` còn nguyên |
| BUG-03a (`commit=True`) | `main.py:237-239` còn nguyên |
| BUG-04 (bỏ `session.refresh`) | vẫn 0 kết quả grep trong `deduplicator.py`/`raw_store.py` |
| BUG-05 (cron 1×/ngày) | `hour=3, minute=15` còn nguyên |
| BUG-06 (auto-disable nguồn) | `runner.py:325-369` còn nguyên |
| BUG-08 (CF-Connecting-IP) | `auth.py:38-48` còn nguyên |
| BUG-09 (session/nguồn) | `main.py:98` còn nguyên |
| BUG-11 (`job_timeout=900`) | còn nguyên |
| BUG-13 (backup fail-loud prod) | `backup_pg.sh:64-67` còn nguyên |
| GAP-01 (RemoteOK/Remotive) | adapter + registry còn nguyên |
| GAP-04 (`/metrics`) | `health.py:223` còn nguyên |
| Compose | `config --quiet` exit 0, cả profile `backup` |

Test tăng từ **176 → 179** (+3: 2 test SPEC-01 + 1 test NEW-02). Không có test nào bị xoá.

---

## 3. VIỆC CÒN LẠI — KHÔNG PHẢI LỖI, LÀ VIỆC CỦA MÀY

Đây là những thứ **code không tự làm được**, cần mày thao tác:

| # | Việc | Lý do |
|---|---|---|
| 1 | **`alembic upgrade head`** trên DB PostgreSQL thật | Migration `0002` (thêm `sources.consecutive_failures`) **chưa apply ở đâu cả**. Test chạy trên SQLite in-memory nên không phát hiện được. Nếu không chạy, worker sẽ crash khi query cột này |
| 2 | Điền **`BACKUP_ENCRYPTION_KEY`** (khác `TOKEN_ENCRYPTION_KEY`) vào `.env` | `.env` hiện **chưa có**. `.env.example:100` đã có placeholder. Nếu không điền, profile `backup` sẽ `exit 1` mỗi đêm — **đúng như thiết kế**, nhưng nghĩa là không có backup |
| 3 | Điền **`RCLONE_REMOTE`** + setup rclone | `.env.example:103` có (comment sẵn). Không có → backup chỉ nằm trên cùng VPS, VPS chết là mất |
| 4 | Commit code | Giờ đã có git (`pre-fix-baseline` tag). Nên commit thành 1 phát với message rõ ràng, để sau này `git diff pre-fix-baseline` thấy toàn bộ thay đổi |
| 5 | Chạy thử 1 nguồn RemoteOK trên staging | Adapter mới được test offline bằng `httpx.MockTransport`. Schema thật của remoteok.com có thể đã đổi — `test.md:40` ghi đúng rủi ro này |

---

## 4. GHI NHẬN VỀ CHẤT LƯỢNG QUY TRÌNH

Bản sửa lần 2 xử lý đúng **cả 6 mục SPEC** mà bản lần 1 bỏ sót — và chúng không hề có trong `BUG_REPORT.md` gốc lúc bên sửa đọc lần đầu. Nghĩa là họ đã đọc file `BUG_REPORT.md` **sau khi tao cập nhật** ở round 2.

Đáng chú ý nhất: lần 1 sửa CI bằng cách đổi code (`--select F,E9` trong `fix.md`) nhưng quên đổi `ci.yml`. Lần 2 sửa **đúng chỗ** là `ci.yml`, không phải đổi tài liệu cho khớp code sai.

Và quyết định `continue-on-error: true` cho mypy là trung thực — họ **không** hạ `strict = true` trong `pyproject.toml` để CI xanh giả tạo. Đó là lựa chọn đúng.

---

## 5. NHỮNG ĐIỀU CẦN NHỚ (đừng lặp lại)

1. **BUG-01 là lỗi của tao** — báo động giả, đã đính chính trong `BUG_REPORT.md`.
2. **`mypy strict` còn 80 lỗi** (48 ở production). Đây là nợ kỹ thuật, không chặn. Nếu muốn dọn: bắt đầu từ `qualification/scorer.py` (8 lỗi `None.get()`) và `gemini/pool.py` (4 lỗi redis wrapper có thể `None`) — đó là những chỗ **thật sự có thể crash runtime**, không chỉ lỗi annotation.
3. **`deps.py:37`** — mypy báo `AsyncGenerator` không có `__aenter__`. Test pass nên đây là lỗi annotation, nhưng nếu sau này ai refactor `get_async_session` thành sync, chỗ này sẽ vỡ thật.
4. **Playwright chưa có** — T036 đã ghi `[~]`, trung thực. Không cần làm ngay.
5. **Nợ nhỏ phát hiện thêm ở round 3 (không chặn, không phải hồi quy):** `SchedulerService.compute_next_scan_at()` (`scheduler.py:369-374`) là **dead code** — 0 caller. Logic tính `next_scan_at` bị viết lặp lại inline ở `runner.py:458` (`finished_at + timedelta(seconds=int(source.scan_interval_seconds))`) thay vì gọi helper. Có từ baseline, không do bản sửa sinh ra. Rủi ro thật: nếu sau này ai sửa công thức ở một chỗ mà quên chỗ kia thì hai chỗ lệch nhau. Cách sửa gọn: `runner.py:458` → `source.next_scan_at = SchedulerService.compute_next_scan_at(source, now=finished_at)`. Không cần làm ngay.

---

## KẾT LUẬN

**Không còn lỗi chặn.** CI xanh trên mọi bước enforce. 179 test pass. SPEC-01 — lỗi thật duy nhất còn lại ở round 2 — đã được nối đúng và có test chất lượng cao.

Việc còn lại là thao tác của mày: `alembic upgrade head`, điền 2 biến backup, commit.
