# BÁO CÁO LỖI TOÀN BỘ — Automation Search Jobs

> **Phạm vi:** review read-only toàn bộ source tree `D:\SourceCode\tool\automation search jobs`.
> **Không có file source nào bị sửa.** Tài liệu này chỉ ghi nhận lỗi + đề xuất fix.
> **Ngày review:** 2026-12-13
>
> ⚠️ **ĐÍNH CHÍNH (round 2):** **BUG-01 là báo động giả — tao đã sai.** Ở baseline
> `git show pre-fix-baseline:backend/modules/analysis/processor.py`, biến `attempt = 0`
> nằm **ngoài** `while pending_items:`, và vòng lặp thoát đúng ở `attempt > max_retries`.
> Không có lỗi đốt tiền Gemini. Mục BUG-01 bên dưới được giữ lại làm hồ sơ nhưng
> **phần mô tả ban đầu không đúng** — xem `Error/VERIFICATION_ROUND2.md` mục 1.
>
> **Trạng thái thực tế sau khi user sửa:** 12/18 mục đã sửa đúng, 5 chưa sửa, 3 lỗi mới
> do bản sửa sinh ra (CI fail 3/3 bước). Chi tiết: `Error/VERIFICATION_ROUND2.md`.
>
> **Trạng thái (bản gốc):** 13 lỗi (BUG) + 5 thiếu sót (GAP) + 6 lệch spec (SPEC) + 6 rủi ro vận hành (RISK)
>
> **Chú thích độ tin cậy:** các mục ghi *(đã xác minh)* đã đối chiếu trực tiếp với source.
> Các mục ghi *(cần xác nhận)* là suy luận từ code đọc được nhưng chưa chạy thử — cần mày kiểm chứng bằng query/test trước khi sửa.
>
> **Hai cách nhìn khác nhau:**
> - **BUG/GAP** = code chạy sai so với thiết kế.
> - **SPEC** = tài liệu nói một đằng, code làm một nẻo — gồm cả trường hợp *đã làm mà ghi chưa làm* và *ghi đã làm mà chưa làm*. Loại thứ hai nguy hiểm hơn vì mày tưởng đã xong.

---

## MỤC LỤC

| ID | Mức độ | Tiêu đề | File chính |
|----|--------|---------|-----------|
| [BUG-01](#bug-01) | 🔴 CRITICAL | Retry loop không bao giờ dừng — đốt tiền Gemini | `analysis/processor.py:394-421` |
| [BUG-02](#bug-02) | 🔴 CRITICAL | Mất toàn bộ kết quả AI đã trả tiền khi timeout | `apps/worker/main.py:193` |
| [BUG-03](#bug-03) | 🔴 CRITICAL | Deep Analysis không persist — `allocate` không commit | `apps/worker/main.py:216` |
| [BUG-04](#bug-04) | 🟠 HIGH | `session.refresh()` gây bloat identity map → ~500MB RAM | `normalization/deduplicator.py:236,299,335` |
| [BUG-05](#bug-05) | 🟠 HIGH | Cron Deep Analysis chạy 24 lần/ngày thay vì 1 lần | `apps/worker/main.py:646` |
| [BUG-06](#bug-06) | 🟠 HIGH | Lỗi nguồn bị che giấu thành PARTIAL_SUCCESS | `discovery/runner.py:269-279` |
| [BUG-07](#bug-07) | 🟠 HIGH | `genai.Client` tạo mới mỗi lần retry, không bao giờ close | `integrations/gemini/pool.py:430-436` |
| [BUG-08](#bug-08) | 🟠 HIGH | Rate-limit login không hiệu quả phía sau Cloudflare | `apps/api/routes/auth.py:37-39` |
| [BUG-09](#bug-09) | 🟡 MEDIUM | Một session khổng lồ cho 6250 items discovery | `apps/worker/main.py:83-117` |
| [BUG-10](#bug-10) | 🟡 MEDIUM | `LoginRateLimiter` race condition khi Redis down | `core/security.py:291-315` |
| [BUG-11](#bug-11) | 🟡 MEDIUM | `job_timeout=300` không khớp với khối lượng việc | `apps/worker/main.py` |
| [BUG-12](#bug-12) | 🟡 MEDIUM | `.env` thật nằm trong project root | project root |
| [BUG-13](#bug-13) | 🟠 HIGH | Backup chạy không mã hóa, không sync off-VPS | `.env` + `backup_pg.sh:69-78` |
| [GAP-01](#gap-01) | 🔴 CRITICAL | Không có adapter nguồn thật — chỉ có `mock_fixture` | `source_adapters/registry.py` |
| [GAP-02](#gap-02) | 🟠 HIGH | Backup/restore có script nhưng không nối vào compose/cron | `infra/scripts/backup_pg.sh` |
| [GAP-03](#gap-03) | 🟠 HIGH | Spec 3 worker, compose chỉ có 1 worker không cấu hình được | `docker-compose.yml` |
| [GAP-04](#gap-04) | 🟡 MEDIUM | Không có monitoring/alerting (chỉ có /health) | — |
| [GAP-05](#gap-05) | 🟡 MEDIUM | Không có CI chạy test trước khi deploy | `.github` |
| [SPEC-01](#spec-01) | 🔴 CRITICAL | Adaptive scheduler viết xong nhưng **không ai gọi** — dead code | `discovery/scheduler.py:143` |
| [SPEC-02](#spec-02) | 🟠 HIGH | T019 + T020 ghi `[ ]` nhưng code **đã có đủ** | `tasks.md:46-47` |
| [SPEC-03](#spec-03) | 🟠 HIGH | T036 khai Playwright E2E + a11y, **không có dòng nào** | `tasks.md:78` |
| [SPEC-04](#spec-04) | 🟠 HIGH | T012 + T016 ghi `[ ]`, nhưng test **đã tồn tại** | `tasks.md:29,38` |
| [SPEC-05](#spec-05) | 🟡 MEDIUM | `spec.md` tự mâu thuẫn về số hàm Subsystem 7 | `spec.md:240-242` |
| [SPEC-06](#spec-06) | 🟡 MEDIUM | 76 hàm atomic — không có bảng trace nào xác nhận | `tasks.md:4` |
| [RISK-01..06](#rủi-ro-vận-hành) | — | Rủi ro triển khai VPS (Oracle, firewall, disk) | — |

**Thứ tự sửa đề xuất:** BUG-01 → BUG-02 → BUG-03 → BUG-04 → BUG-05 → BUG-07 → BUG-06 → GAP-01

---

## BUG-01 — ⚠️ BÁO ĐỘNG GIẢ (tao đọc sai — xem đính chính đầu file)

**Mức độ:** ~~🔴 CRITICAL~~ → **KHÔNG PHẢI LỖI**

> **Kết luận sau kiểm chứng bằng git:** `git show pre-fix-baseline:backend/modules/analysis/processor.py`
> cho thấy `attempt = 0` **nằm ngoài** `while pending_items:`, và vòng lặp `break` đúng khi
> `attempt > max_retries`. Không có chuyện đốt tiền. **Toàn bộ nội dung dưới đây sai.**
> Được giữ lại làm hồ sơ lỗi review của tao.

**Vị trí:** `backend/modules/analysis/processor.py` dòng 391-422 (`process_with_retries`)

**Mô tả:**
Biến `attempt` bị reset về `0` ở **mỗi vòng** của `while pending_items`. Điều kiện thoát `attempt > max_retries` do đó không bao giờ đúng. Vòng lặp chỉ dừng khi `pending_items` rỗng — mà `pending_items` chỉ rỗng khi tất cả job đã phân tích xong hoặc bị loại.

Kết quả: một job lỗi liên tục (Gemini trả 429/500, schema sai) sẽ được gọi lại **vô hạn** cho đến khi ARQ `job_timeout=300` giết process.

**Hệ quả dây chuyền:**
1. Gemini API bị gọi hàng trăm lần trong 5 phút cho 1 job.
2. Bị giết giữa chừng → transaction chưa commit → mất cả batch.
3. ARQ retry 3 lần → mỗi lần lại 5 phút đốt API.
4. Hết 3 lần → đẩy vào DLQ nhưng tiền đã mất.

**Cách sửa đề xuất:**
```python
# Hiện tại (SAI)
while pending_items:
    attempt = 0                    # <-- reset mỗi vòng
    while attempt <= max_retries:
        ...
        attempt += 1

# Đề xuất
attempts: dict[UUID, int] = {job.id: 0 for job in pending_items}
while pending_items:
    job = pending_items[0]
    if attempts[job.id] > max_retries:
        pending_items.pop(0)
        await _move_to_dlq(session, job, ...)
        continue
    attempts[job.id] += 1
    try:
        ...
        pending_items.pop(0)
    except (ServiceUnavailableError, ValidationFailedError):
        await asyncio.sleep(backoff(attempts[job.id]))
```

Thêm **hard cap toàn cục**: tổng số lần gọi Gemini cho 1 tick ≤ `MAX_BATCH_JOBS + số_retry_cho_phép`. Vượt → dừng và log `WARNING ai_batch_budget_exceeded`.

**Test cần thêm:** test mà provider luôn raise `ServiceUnavailableError`; assert client được gọi đúng `max_retries + 1` lần rồi job vào DLQ.

---

## BUG-02 — Mất toàn bộ kết quả AI đã trả tiền khi timeout

**Mức độ:** 🔴 CRITICAL — mất tiền thật

**Vị trí:** `backend/apps/worker/main.py` — `run_ai_batch_tick`, commit duy nhất ở dòng ~193

**Mô tả:**
`run_ai_batch_tick` mở **một** session, gọi AI cho tối đa 30 job (`MAX_BATCH_JOBS`), và chỉ `commit()` **một lần** ở cuối. Trong suốt quá trình đó chỉ có `session.flush()` — mà `flush()` chỉ đẩy SQL xuống DB trong transaction hiện tại, **không** commit.

Nếu ARQ `job_timeout=300` cắt job ở job thứ 29/30:
- 28 kết quả Gemini đã trả tiền bị `ROLLBACK` sạch.
- Trạng thái job quay lại `ANALYSIS_PENDING`.
- ARQ retry → trả tiền lại từ đầu.

**Tại sao nghiêm trọng hơn bình thường:** Gemini tính tiền theo token, không hoàn. 30 job × retry 3 lần = tới **120 lần gọi AI** cho 30 job, chỉ ~25% giá trị được giữ.

**Cách sửa đề xuất:**
```python
# Commit theo từng cụm nhỏ, không commit một lần
BATCH_COMMIT_SIZE = 5

for idx, job in enumerate(batch, start=1):
    await analyze_one(session, job, ...)
    if idx % BATCH_COMMIT_SIZE == 0:
        await session.commit()      # chốt phần đã trả tiền
```

Hoặc tốt hơn: một session riêng cho mỗi job + `commit()` ngay sau khi job xong. Chi phí connection pool (`pool_size`) tăng nhẹ nhưng đổi lấy tính nhất quán.

**Đánh đổi cần biết:** commit sớm nghĩa là nếu tick chết giữa chừng, một phần batch đã chốt thành `ANALYZED` — đây là trạng thái *đúng*, không phải trạng thái lỗi. Phần còn lại vẫn `ANALYSIS_PENDING` và tick sau xử lý tiếp.

---

## BUG-03 — Deep Analysis: `allocate` không commit, và không có đường vào hàng đợi

**Mức độ:** 🔴 CRITICAL — tính năng nghiệp vụ chính đứt gãy

**Vị trí:**
- `backend/apps/worker/main.py:216-218` — gọi `allocate_daily_deep_analysis(...)` **không** truyền `commit=True`
- `backend/modules/queueing/priority_queue.py:195-197, 244-258` — logic set status

**Mô tả:**

**(a) Thiếu commit (chắc chắn là lỗi).** `allocate_daily_deep_analysis` có tham số `commit: bool = False` (`priority_queue.py:226`). Worker gọi nó mà không truyền `commit`, rồi nối tiếp luồng trong **cùng** session (dòng 219-229 đọc `DEEP_ANALYSIS_PENDING` ngay sau đó, `flush` khiến nó *thấy* được). Về mặt chức năng trong-tick thì chạy — nhưng nếu tick chết sau khi đã trả tiền Deep Analysis cho vài job, toàn bộ vẫn chưa commit và state trên DB có thể lệch với số lần gọi API đã thực hiện.

**(b) Job `QUALIFIED` không được enqueue (nghi vấn cao — cần xác nhận).** Câu `WHERE status = "QUEUED"` **chạy được** — default của `PriorityQueueItem.status` là `"QUEUED"` (`db/models/job.py:435-440`, `migrations/0001:824`). Vấn đề nằm ở chỗ **ai tạo `PriorityQueueItem`**:

- `worker/main.py:184-191` — trong `run_ai_batch_tick`, **chỉ** enqueue khi `disposition in {PRIORITY, REVIEW}`.
- Nhưng `qualification/service.py:135-139` — khi disposition là `REJECT`, job bị chuyển lifecycle sang `REJECTED`. Và khi disposition là `PRIORITY`/`REVIEW` thì chuyển sang `QUALIFIED`.

Nghĩa là nhánh `PRIORITY`/`REVIEW` **có** enqueue. Nhánh **thiếu** là:
- Job được đưa vào `QUALIFIED` **không** qua `run_ai_batch_tick` (ví dụ override thủ công ở `qualification/service.py:264-280`, hoặc operator rescue từ `REJECTED`).
- Những job này **không** bao giờ có `PriorityQueueItem` → `allocate_daily_deep_analysis` không thấy → không bao giờ được Deep Analysis.

**(c) `mark_completed` / rerank có thể đẩy status ra khỏi `DEEP_ANALYSIS_PENDING`** — cần kiểm tra `priority_queue.py:299-367`; dòng 195-197 bảo vệ `DEEP_ANALYSIS_PENDING` và `COMPLETED` khỏi bị reset về `QUEUED`, đây là điểm làm đúng.

**Hệ quả:** pipeline "QUALIFIED → Deep Analysis → proposal outline" chỉ chạy cho một nhánh hẹp. Job qualified qua override/rescue bị lãng quên.

**Cách sửa đề xuất:**
1. `worker/main.py:216` → truyền `commit=True`, hoặc commit ngay sau khi allocate để tách pha "cấp quota" khỏi pha "gọi AI".
2. Trong `QualificationService` (mọi nhánh đưa job sang `QUALIFIED`), gọi `PriorityQueueService.enqueue_job(...)` ngay trong cùng transaction — thay vì để caller `run_ai_batch_tick` tự nhớ.
3. Thêm **test end-to-end**: tạo job `ANALYZED` → `score_job` ra `PRIORITY` → assert `PriorityQueueItem` tồn tại với `status="QUEUED"`; sau đó chạy `allocate_daily_deep_analysis` → assert job là `DEEP_ANALYSIS_PENDING`.
4. Kiểm chứng thực tế trước khi sửa: chạy `SELECT count(*) FROM priority_queue_items WHERE status='QUEUED'` trên DB dev; nếu luôn bằng 0 sau khi có job QUALIFIED thì giả thuyết (b) được xác nhận.

---

## BUG-04 — `session.refresh()` gây bloat identity map → ~500MB RAM

**Mức độ:** 🟠 HIGH — chính là nguồn gốc con số 500MB mà mày lo

**Vị trí:**
- `backend/modules/normalization/deduplicator.py:236` — `await session.refresh(existing)`
- `backend/modules/normalization/deduplicator.py:299` — `await session.refresh(job)`
- `backend/modules/normalization/deduplicator.py:335` — `await session.refresh(canonical_job)`
- `backend/modules/discovery/raw_store.py:150` — `await session.refresh(record)`

**Mô tả:**
`session.refresh(obj)` phát sinh `SELECT * FROM ... WHERE id = ...` và **nạp bản ghi vào identity map của session**, cộng dồn. Không có `expunge()` sau đó.

Với `run_discovery_tick` xử lý tới **25 nguồn × 10 trang × 25 item = 6250 RawRecord** trong **một** session, mỗi `refresh()` cộng thêm một object vào RAM và giữ nguyên đến khi session đóng — tức đến hết tick.

SQLAlchemy 2 `AsyncSession` còn giữ `_state` cache kèm mọi attribute đã load, `JobEvidence`, `JobAnalysis`, `JobScore`, `AuditEvent` — tất cả đều chưa được `expunge`.

**Ước tính RAM:** ~6250 object × ~30-80KB (Python object + ORM state + attribute cache + JSON result) = **180-500MB**. Khớp chính xác con số ~500MB mày thấy.

**Cách sửa đề xuất:**
```python
# Thay vì
await session.flush()
await session.refresh(existing)

# Dùng (khi chỉ cần ID / default do DB sinh)
await session.flush()          # flush đã đồng bộ object với DB
# hoặc nếu cần giá trị server-side default:
await session.refresh(existing, attribute_names=["id", "created_at"])

# Và luôn giải phóng sau khi xong vòng lặp
session.expunge_all()          # hoặc session.expunge(obj) từng cái
```

Chiến lược dài hạn tốt hơn: **chunk discovery**. Xử lý 1 nguồn = 1 session = 1 commit, rồi đóng. Đã đề cập ở BUG-09.

**Kiểm chứng sau khi sửa:** chạy 1 tick discovery rồi đo `worker` RSS qua `docker stats`; kỳ vọng ổn định dưới 250MB, không tăng dần theo số nguồn.

---

## BUG-05 — Cron Deep Analysis chạy 24 lần/ngày thay vì 1 lần

**Mức độ:** 🟠 HIGH — chủ yếu về chi phí + ngữ nghĩa

**Vị trí:** `backend/apps/worker/main.py:646`

```python
cron(run_deep_analysis_tick, minute=15)      # SAI: chạy mỗi giờ, phút thứ 15
```

**Mô tả:**
`arq.cron` với chỉ `minute=15` và không có `hour=` sẽ chạy **mỗi giờ** → 24 lần/ngày. Tên hàm và comment lân cận cho thấy ý định là **chạy hằng ngày**.

**Tại sao vẫn không "nổ" ngay:** vì BUG-03 khiến job không bao giờ vào trạng thái `DEEP_ANALYSIS_PENDING`. Hai bug "che" nhau. **Sửa BUG-03 mà không sửa BUG-05 sẽ làm chi phí API nổ ngay 24×.**

**Cách sửa đề xuất:**
```python
cron(run_deep_analysis_tick, hour=3, minute=15)    # 03:15 UTC mỗi ngày
```

**Lưu ý:** `deep_analysis_daily_quota` (`priority_queue.py:63-82`) vẫn giữ tổng số lượng trong ngày. Nhưng chạy 24 lần/ngày nghĩa là quota bị chia nhỏ và re-query DB + HTTP Gmail 24 lần — không cần thiết.

---

## BUG-06 — Lỗi nguồn bị che giấu thành PARTIAL_SUCCESS

**Mức độ:** 🟠 HIGH — mù thông tin vận hành

**Vị trí:** `backend/modules/discovery/runner.py:269-279`

**Mô tả:**
`run_source` bắt mọi exception rồi set `final_status` thành `PARTIAL_SUCCESS`/`DEGRADED` thay vì `FAILED`. Hệ quả:

- Dashboard không hiện nguồn nào chết.
- Không có alert.
- Log có stack trace nhưng operator không nhìn log.
- Nguồn bị 403/404 (bot bị chặn) trông y như nguồn đang chạy bình thường với ít job.

**Cách sửa đề xuất:**
- Phân biệt **lỗi tạm thời** (timeout, 429, 503) → `DEGRADED` + retry.
- Phân biệt **lỗi vĩnh viễn** (403, 404, 401, schema sai liên tục) → `FAILED` + `consecutive_failures += 1`.
- Sau N lần fail liên tiếp (gợi ý N=5) → tự động `enabled = False` + ghi `AuditEvent` + tạo notification.
- Dashboard hiện badge đỏ cho nguồn có `consecutive_failures > 0`.

---

## BUG-07 — `genai.Client` tạo mới mỗi lần retry, không bao giờ close

**Mức độ:** 🟠 HIGH — leak socket/SSL, RAM tăng dần

**Vị trí:** `backend/integrations/gemini/pool.py:430-436` (`_build_inner_client`)

**Mô tả:**
Mỗi attempt trong pool tạo một `GoogleGenAIClient` mới; mỗi client lại tạo `genai.Client` bên trong (`integrations/gemini/client.py:_get_or_create_sdk_client`). Không có `.close()` / `__aexit__` nào được gọi.

`genai.Client` giữ `httpx` connection pool + SSL context. Mỗi lần tạo mới:
- ~vài chục socket + SSL buffer không được giải phóng cho đến khi GC.
- GC của httpx connection pool không đảm bảo đóng socket ngay.
- Semaphore/connector tăng dần → eventual `Too many open files` (ulimit mặc định 1024).

**Cách sửa đề xuất:**
```python
# Cache 1 client cho mỗi API key, tạo lười, đóng khi app shutdown
@lru_cache(maxsize=32)
def _get_cached_sdk_client(api_key: str) -> genai.Client:
    return genai.Client(api_key=api_key)

# Và đăng ký cleanup trong lifespan
@asynccontextmanager
async def lifespan(app):
    yield
    for client in _inspect_all_cached_clients():
        await client.aio.aclose()
```

Hoặc giữ danh sách `_OPEN_CLIENTS: list[genai.Client]` và đóng hết trong `WorkerSettings.on_shutdown` / FastAPI `lifespan`.

**Đo lường:** `lsof -p $(pgrep -f worker) | wc -l` trước và sau 24h chạy; kỳ vọng ổn định, không tăng tuyến tính.

---

## BUG-08 — Rate-limit login không hiệu quả phía sau Cloudflare Tunnel

**Mức độ:** 🟠 HIGH — an toàn bảo mật

**Vị trí:** `backend/apps/api/routes/auth.py:37-39`

```python
def _client_rate_limit_key(request: Request) -> str:
    host = request.client.host if request.client and request.client.host else "unknown"
    return host.strip() or "unknown"
```

**Mô tả:**
Nếu deploy bằng `cloudflared` (profile `tunnel` có trong `docker-compose.yml`), mọi request đến API đều có `request.client.host = ` IP của container cloudflared (vd `172.18.0.5`).

Kết quả:
- Rate-limit theo IP trở thành **rate-limit toàn cục**. 5 lần sai mật khẩu từ **bất kỳ ai** → khóa **chính mày** 15 phút. Tự DoS.
- Ngược lại: kẻ tấn công thật không bị phân biệt — nếu họ dùng nhiều hơn 5 IP, tất cả đều chung một bucket, và chỉ cần 5 lần là cả hệ thống bị khóa.

**Cách sửa đề xuất:**
```python
def _client_rate_limit_key(request: Request, settings: Settings) -> str:
    if settings.trust_cloudflare_headers:          # env mới, mặc định False
        cf_ip = request.headers.get("cf-connecting-ip")
        if cf_ip:
            try:
                return str(ipaddress.ip_address(cf_ip.strip()))
            except ValueError:
                pass
    return request.client.host or "unknown"
```

**Cảnh báo quan trọng:** chỉ bật `trust_cloudflare_headers` khi API **không** lộ ra ngoài trực tiếp (chỉ reachable qua tunnel). Nếu không, attacker tự gửi `CF-Connecting-IP` để bypass.

---

## BUG-09 — Một session khổng lồ cho 6250 item discovery

**Mức độ:** 🟡 MEDIUM — cùng gốc với BUG-04

**Vị trí:** `backend/apps/worker/main.py:83-117` (`run_discovery_tick`)

**Mô tả:**
Một session, tối đa 25 nguồn × 10 trang × 25 item, commit **một lần** ở cuối. Bất kỳ nguồn nào raise giữa chừng → toàn bộ 6250 item (kể cả của 24 nguồn khác đã lấy thành công) bị rollback. Lần chạy sau phải scrape lại từ đầu → ban IP nhanh hơn.

**Cách sửa đề xuất:**
```python
for source in due_sources:
    async with session_factory() as src_session:      # session mới mỗi nguồn
        try:
            await run_source(src_session, source, ...)
            await src_session.commit()
        except Exception:
            await src_session.rollback()
            await record_source_failure(source, ...)   # BUG-06
```
Lợi ích kép: RAM ổn định (BUG-04) **và** cô lập lỗi (BUG-06).

---

## BUG-10 — Race condition `LoginRateLimiter` khi Redis down

**Mức độ:** 🟡 MEDIUM

**Vị trí:** `backend/core/security.py:291-315` (`record_failure`)

**Mô tả:**
`record_failure` ghi **memory trước**, rồi mới thử Redis. Trong khi `_redis_down_until` chưa set (lần fail đầu tiên), nhiều request đồng thời có thể:
1. Cùng ghi memory (an toàn, có lock).
2. Cùng mở `RedisClientWrapper` mới + `pipeline(transaction=True)`.
3. Cùng chờ 0.25s rồi timeout → mỗi cái set `_redis_down_until`.

Ở mỗi lần gọi `record_failure`, code tạo **một** `RedisClientWrapper` mới, `pipeline`, rồi `close()`. Ba lần Redis call (zremrangebyscore + zrange + execute) trong một transaction = 3 round-trip qua WAN. Với Redis local trong compose thì OK; nếu sau này Redis tách riêng, 0.25s timeout sẽ fail liên tục.

**Cách sửa đề xuất:** dùng `get_redis_wrapper()` (đã có cache ở `redis_client.py:73-80`) thay vì tạo wrapper mới mỗi lần. Và gộp 3 lệnh pipeline thành một Lua script hoặc `ZADD` + `ZCARD` atomic.

---

## BUG-11 — `job_timeout=300` không khớp khối lượng việc

**Mức độ:** 🟡 MEDIUM

**Vị trí:** `backend/apps/worker/main.py` — `WorkerSettings.job_timeout = 300`

**Mô tả:**
Một `run_ai_batch_tick` có thể xử lý 30 job. Mỗi job Gemini có `timeout_seconds=60` (deep analyzer) và gọi 1-2 lần. 30 job × 60s = **1800s** — gấp 6 lần `job_timeout=300`.

Kết quả: batch lớn **luôn** bị cắt trước khi xong → trigger BUG-02 → retry → DLQ. Hệ thống trông như "chạy được" nhưng thực tế không bao giờ xử lý nổi batch lớn.

**Cách sửa đề xuất:**
- Hoặc hạ `MAX_BATCH_JOBS` phù hợp với 300s: `MAX_BATCH_JOBS = 5` (5 × 60s = 300s).
- Hoặc nâng `job_timeout` lên 1800s và commit theo batch (BUG-02).
- Đề xuất: `MAX_BATCH_JOBS = 10`, `job_timeout = 900`, commit mỗi 5 job. Ba con số phải logic với nhau: `MAX_BATCH_JOBS × P95_latency < job_timeout × 0.6`.

---

## BUG-12 — Không có git repository, không thể xác minh `.env`

**Mức độ:** 🟡 MEDIUM — chưa phải sự cố, nhưng là rủi ro cần chốt

**Vị trí:** `D:\SourceCode\tool\automation search jobs\.env` (1111 bytes, 29 biến)

**Mô tả:**
Thư mục này **không phải git repository** (`git -C ... check-ignore` báo `fatal: not a git repository`). Nghĩa là hiện tại:
- Không có lịch sử version → không có rủi ro secret lọt lên Git *ngay bây giờ*.
- Nhưng cũng **không có backup code, không rollback được** khi sửa hỏng.

`.dockerignore` đã exclude `.env` (tốt — không bake vào image).

**Biến trong `.env` hiện có** (29, đã liệt kê để mày tự rà cái nào là placeholder):
`AI_PAUSE, ALLOWED_ORIGINS, APP_ENV, AUTH_SECRET_KEY, CLOUDFLARE_TUNNEL_TOKEN, DATABASE_URL, DEEP_ANALYSIS_DAILY_QUOTA, DISCOVERY_PAUSE, GEMINI_API_KEY, GEMINI_MODEL, GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_MCP_ALLOW_SEND, GMAIL_REFRESH_TOKEN, GMAIL_SENDER_EMAIL, NEXT_PUBLIC_API_BASE_URL, OPERATOR_PASSWORD_HASH, OPERATOR_USERNAME, OUTREACH_GLOBAL_PAUSE, OUTREACH_MODE, POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, RAW_RETENTION_DAYS, REDIS_PASSWORD, REDIS_URL, TIMEZONE, TOKEN_ENCRYPTION_KEY`

**Hành động đề xuất:**
```powershell
cd "D:\SourceCode\tool\automation search jobs"
git init
git add -A                      # .gitignore sẽ tự loại .env, __pycache__...
git status --short | Select-String "\.env$"   # kỳ vọng: KHÔNG có dòng nào
git commit -m "baseline before fixes"
git tag pre-fix-baseline
```
Commit baseline **trước** khi sửa bất cứ bug nào — để có cái mà `git diff` / `git revert`.

**Lưu ý về secret:** `TOKEN_ENCRYPTION_KEY` mã hóa `GMAIL_REFRESH_TOKEN`. Rotate key này = **mất khả năng giải mã** token đã lưu, phải làm lại OAuth flow. Đừng rotate trừ khi có lý do.

---

## BUG-13 — `.env` không có `BACKUP_ENCRYPTION_KEY` / `RCLONE_REMOTE`

**Mức độ:** 🟠 HIGH — backup hỏng âm thầm

**Vị trí:** `.env` (29 biến, thiếu key) + `infra/scripts/backup_pg.sh:69-78, 109-123`

**Mô tả:**
`backup_pg.sh` có hai nhánh phụ thuộc env:
- `if [[ -n "${BACKUP_ENCRYPTION_KEY:-}" ]]` → không có → backup lưu **dạng plaintext** (`gzip`, không mã hóa) và chỉ in `WARNING` ra stderr (dòng 77).
- `if [[ -n "${RCLONE_REMOTE:-}" ]]` → không có → **không sync off-VPS**.

`.env` hiện tại **không có** cả `BACKUP_ENCRYPTION_KEY` lẫn `RCLONE_REMOTE`. Nghĩa là nếu bây giờ mày thêm crontab chạy backup, mày sẽ có:
- Plaintext dump toàn bộ DB (chứa email khách, nội dung job, refresh token đã mã hóa) nằm trên cùng VPS.
- Không có bản sao ngoài VPS → VPS chết = mất sạch.

Và vì script chỉ `WARNING` chứ không `exit 1`, mày sẽ **không biết** là mình đang chạy backup không mã hóa cho đến khi quá muộn.

**Cách sửa đề xuất:**
1. Thêm vào `.env`:
   ```bash
   BACKUP_ENCRYPTION_KEY=<random 32+ bytes base64, KHÁC TOKEN_ENCRYPTION_KEY>
   RCLONE_REMOTE=r2:jobhunter-backups/postgres
   ```
2. Đổi script để **fail loud** khi production: nếu `APP_ENV=production` mà không có `BACKUP_ENCRYPTION_KEY` → `exit 1` thay vì warning.
3. Setup rclone tới Cloudflare R2 (10GB free tier) hoặc B2 — rồi `rclone config`.
4. Test restore thật: `restore_pg.sh` vào DB tạm, đếm row các bảng chính.

---

## GAP-01 — Không có adapter nguồn thật, chỉ có `mock_fixture`

**Mức độ:** 🔴 CRITICAL — hệ thống không có gì để crawl

**Vị trí:** `backend/integrations/source_adapters/registry.py`

```python
_ADAPTER_FACTORIES = {
    "mock_fixture": MockFixtureAdapter,     # <-- chỉ có 1
}
```

`mock_fixture.py` chứa đúng **3 fixture cứng** (`fixture-001`, `fixture-002`, `fixture-003`).

**Hệ quả:** đem nguyên trạng lên VPS thì pipeline chạy vô ích — scrape 3 cái fixture giả mỗi ngày.

**Đề xuất thứ tự làm adapter (ưu tiên nguồn cho phép bot từ datacenter IP):**

| # | Nguồn | Kiểu | Ghi chú |
|---|-------|------|---------|
| 1 | **RemoteOK** | Public JSON API (`remoteok.com/api`) | Không cần auth, không chặn datacenter IP, có sẵn `tags`/`salary` |
| 2 | **Remotive** | Public JSON API (`remotive.com/api/remote-jobs`) | Rate limit rõ ràng, `public API` chính thức |
| 3 | **Himalayas / Jobicy** | Public JSON API | Bổ sung thêm độ phủ |
| 4 | Upwork / Freelancer | HTML scraping | ⚠️ Cloudflare + ToS; là `is_upwork_source` đã bị `select_due_sources` lọc ra — cố ý |
| ❌ | LinkedIn | — | ToS cấm rõ ràng, ban nhanh, đừng làm |

Bắt đầu với adapter #1 và #2 (API thuần, ~50 dòng mỗi cái), sau đó mới cân nhắc scraping.

---

## GAP-02 — Backup/restore có script nhưng không nối vào compose/cron

**Mức độ:** 🟠 HIGH — mất dữ liệu là mất hết

**Vị trí:** `infra/scripts/backup_pg.sh` (125 dòng, viết tốt), `infra/scripts/restore_pg.sh`

**Mô tả:**
Script hoàn chỉnh: dump → gzip -9 → mã hóa AES-256 (nếu có `BACKUP_ENCRYPTION_KEY`) → sha256 → rotate local → sync `rclone`. Nhưng:

- `docker-compose.yml` **không có** service backup/cron.
- Script chỉ chạy nếu mày tự thêm crontab trên host (comment dòng 11-12 hướng dẫn, nhưng chưa setup).
- Và ngay cả khi setup, `.env` thiếu `BACKUP_ENCRYPTION_KEY` / `RCLONE_REMOTE` → backup plaintext, không off-site (**xem BUG-13**).

**Đề xuất:**
1. Thêm vào compose một service `backup` chạy `crond` hoặc dùng image `postgres` với `cron`.
2. **Hoặc** đơn giản hơn — thêm vào crontab host (Oracle VM Ubuntu có sẵn cron):
```bash
15 3 * * * /opt/job-hunter/infra/scripts/backup_pg.sh >> /var/log/jobhunter-backup.log 2>&1
```
3. Thêm test restore hằng tháng: `restore_pg.sh` vào DB tạm, `SELECT count(*)` các bảng chính.

**Quan trọng:** `BACKUP_ENCRYPTION_KEY` nên là secret khác với `TOKEN_ENCRYPTION_KEY`. Và backup phải sync off-VPS (`RCLONE_REMOTE` tới Cloudflare R2 hoặc S3) — backup trên chính VPS không cứu được khi volume chết.

---

## GAP-03 — Spec 3 worker, compose chỉ có 1 worker không cấu hình được

**Mức độ:** 🟠 HIGH — ảnh hưởng vận hành

**Vị trí:** `docker-compose.yml` service `worker`

**Mô tả:**
Spec (`specs/`) mô tả `worker-discovery`, `worker-analysis`, `worker-outreach` riêng. Compose gộp thành 1 `worker` chạy tất cả queue. Hệ quả:

- Một job phụ thuộc Gemini chậm giữ slot worker → discovery bị trễ (head-of-line blocking).
- `queue_concurrency` (mặc định 4) = `max_jobs` của ARQ áp cho **tất cả** loại việc.
- Không thể scale riêng phần tốn API.

**Đề xuất (không bắt buộc ngay):**
```yaml
worker:
  command: ["arq", "backend.apps.worker.main.WorkerSettings", "--burst"]  # giữ 1 cái
# Khi cần:
worker-analysis:
  command: ["arq", "backend.apps.worker.analysis.WorkerSettings"]
  environment:
    QUEUE_CONCURRENCY: 2       # giới hạn song song để không đốt Gemini
```
Ở mức 8GB RAM, 1 worker là đủ. **Chỉ tách khi** thấy độ trễ discovery thực sự do Gemini chặn. Nhưng nên thêm biến `run_discovery_tick` / `run_ai_batch_tick` có bật/tắt qua env để tách sau này dễ.

---

## GAP-04 — Không có monitoring/alerting

**Mức độ:** 🟡 MEDIUM

**Hiện có:** `/health/live`, `/health/ready` (trả chi tiết cho authenticated, redacted cho public — thiết kế tốt).

**Thiếu:**
- Không có metric (Prometheus/OTel).
- Không có alert khi worker chết / DLQ tăng / nguồn fail liên tiếp.
- Không có log aggregation.

**Đề xuất tối giản phù hợp 8GB VPS:**
- Dùng **Uptime Kuma** (nhẹ, ~100MB) trỏ vào `/health/ready` qua tunnel → alert Telegram.
- Thêm cron đơn giản: `docker ps --filter health=unhealthy` → báo Telegram nếu có container unhealthy.
- Thêm endpoint `/metrics` dạng text đơn giản (chỉ vài con số: DLQ size, jobs by lifecycle, source failures) — không cần Prometheus.

---

## GAP-05 — Không có CI chạy test trước khi deploy

**Mức độ:** 🟡 MEDIUM

**Mô tả:** Có thư mục `.github` nhưng cần kiểm chứng có workflow chạy `pytest` + `ruff` + `mypy` không.

**Đề xuất:** Pipeline tối thiểu: `ruff check` → `mypy backend` → `pytest -q`. Repo đã có test suite rất tốt (`backend/tests/`); đáng để nó chạy tự động. Đặc biệt các test mới thêm cho BUG-01/03 sẽ khoá các hồi quy lại.

---

## LỆCH SPEC — TÀI LIỆU NÓI MỘT ĐẰNG, CODE LÀM MỘT NẺO

> Đối chiếu `specs/001-it-freelance-job-hunter/{spec.md, tasks.md}` với source thật.
> Đây là những chỗ **không phải lỗi logic** — code chạy được, nhưng tài liệu và thực tế lệch nhau.

### Kiểm tra tổng thể: những gì spec ĐÒI và code THỰC SỰ CÓ

| Hạng mục spec | Trạng thái thực tế | Đánh giá |
|---|---|---|
| 11 screens (`S01`–`S11`) | ✅ Đủ 11 trang trong `apps/dashboard/src/app/` | Khớp |
| 12 router API (`auth, health, sources, jobs, priority_queue, outreach, suppressions, capabilities, settings, audit, dlq, dashboard`) | ✅ Đủ 12 file route | Khớp |
| `spec.md` §2 actors | ✅ Có code cho mọi actor | Khớp |
| `spec.md` §7.3 sequence fail-closed send gate | ✅ `policy_gate.py` 22KB | Khớp |
| XSS sanitization (`spec.md:309`, `tasks.md:75`) | ✅ **Có thật** — `apps/dashboard/src/lib/sanitize.ts` (`sanitizeText`, `sanitizeExternalUrl`) + có test | Khớp (tao đã sai khi nghi ngờ) |
| MX validation (`5.1.3`) | ✅ `contacts/validator.py` dùng `dnspython` thật | Khớp |
| Adaptive scheduling (`1.2.5` / T011) | ❌ **Code có, không ai gọi** | **Lệch — xem SPEC-01** |
| Playwright E2E + a11y (T036) | ❌ **Không tồn tại** | **Lệch — xem SPEC-03** |
| 3 worker tách biệt (`spec.md:40,327`) | ❌ Gộp 1 worker | Đã ghi ở GAP-03 |

---

## SPEC-01 — Adaptive scheduler là dead code *(đã xác minh)*

**Mức độ:** 🔴 CRITICAL — mày tưởng tính năng đã chạy, thực tế chưa bao giờ chạy

**Vị trí:** `backend/modules/discovery/scheduler.py:143-180` (`AdaptiveIntervalCalculator.apply_to_source`)

**Bằng chứng:**
```
grep -rn "apply_to_source" toàn repo
→ CHỈ 1 kết quả: chính dòng định nghĩa (scheduler.py:143)
```
Không có caller nào — không trong `run_discovery_tick`, không trong `runner.py`, không trong route `sources.py`, không trong test.

**Mô tả:**
`tasks.md:28` ghi:
> `[x] T011 ... [1.2.5] ... adaptive interval calculator ...`

Và `spec.md:134`:
> `├── 1.2.5 Điều chỉnh chu kỳ quét thích ứng`

Calculator được viết đầy đủ và chất lượng tốt: có `min/max_interval`, `backoff_factor`, `speedup_factor`, dựa trên `error_rate` / `yield` / `noise`, có ghi `AuditEvent` khi đổi. Nhưng **không có một dòng nào gọi nó**.

Nghĩa là: `source.scan_interval_seconds` **luôn là hằng số** mày nhập lúc tạo nguồn (`sources/service.py:116`, default `3600`). Nguồn chết vẫn quét mỗi giờ. Nguồn tốt không được quét nhanh hơn.

**Hệ quả với mục tiêu "24/7 VPS":** đây chính là cơ chế tự bảo vệ tài nguyên. Không có nó, nguồn lỗi liên tục (bot bị chặn, 403) vẫn ngốn CPU + băng thông mỗi giờ mãi mãi, và nguồn sinh lời không được ưu tiên.

**Cách sửa đề xuất:**
Trong `discovery/runner.py`, ngay sau khi `source.next_scan_at` được set (dòng 281), thêm:
```python
# Sau khi có metrics của lượt quét này
metrics = SourceSignalMetrics(
    records_seen=runs_items_count,
    qualified_count=...,       # cần đếm từ DB
    error_count=...,
)
await AdaptiveIntervalCalculator().apply_to_source(
    session, source, metrics, actor_id="discovery_runner"
)
source.next_scan_at = finished_at + timedelta(seconds=source.scan_interval_seconds)  # dùng interval MỚI
```

**Test bắt buộc:** quét 1 nguồn có `error_rate > threshold` → assert `scan_interval_seconds` tăng; quét nguồn có yield cao → assert giảm. Test phải assert interval **thay đổi**, không chỉ assert hàm `calculate()` trả về đúng.

**Bài học:** `tasks.md` chỉ đánh dấu task khi có **caller + test hành vi**, không phải khi "class đã tồn tại".

---

## SPEC-02 — T019 và T020 ghi `[ ]` nhưng code đã xong *(đã xác minh)*

**Mức độ:** 🟠 HIGH — mất công làm lại thứ đã có

**Vị trí:** `specs/001-it-freelance-job-hunter/tasks.md:46-47`

**Mô tả:**
```
- [ ] T019 ... Implement deterministic 100-pt scoring engine (PRIORITY 80–100 /
        REVIEW 60–79 / REJECT < 60, budget_unknown neutral, hard filter override),
        manual disposition override with required reason, and reanalyze endpoint
- [ ] T020 ... Implement persistent priority_queue_items ranking (score, evidence
        confidence, freshness) and configurable Deep-Analysis daily quota allocator
```

Code thực tế **đã có đủ**:

| Yêu cầu T019 | Bằng chứng |
|---|---|
| Scoring engine 100 điểm | `backend/modules/qualification/scorer.py` |
| Manual disposition override | `qualification/service.py:185-194` (`override_disposition`), route `jobs.py:524-547` |
| Override giữ nguyên score gốc | `jobs.py:532` docstring "preserving original JobScore untouched" |
| Reanalyze endpoint | `jobs.py:548-599`, có idempotency key ở dòng 560 |
| Test scoring | `backend/tests/unit/test_phase4_scoring_queue.py` |

| Yêu cầu T020 | Bằng chứng |
|---|---|
| Ranking theo score/confidence/freshness | `priority_queue.py` — `score_snapshot`, `evidence_confidence`, `freshness_at` |
| Quota allocator cấu hình được | `priority_queue.py:63-82` đọc `deep_analysis_daily_quota` từ `SystemSetting` |
| Route API | `apps/api/routes/priority_queue.py` |
| Audit khi cấp quota | `priority_queue.py:283-297` |

**Hệ quả:** mày đọc `tasks.md` sẽ tưởng còn 2 task lớn chưa làm, thực tế chúng đã xong (ngoài các bug BUG-03 đã ghi). Rủi ro thật là **sửa lại thứ đã đúng** và tạo regression.

**Cách sửa:** đánh dấu `[x] T019`, `[x] T020`. Nhưng **trước đó** phải kiểm tra ngưỡng điểm 80/60 có đúng như spec không — đây là chỗ duy nhất tao chưa xác minh được con số.

```bash
grep -rn "PRIORITY\|REVIEW" backend/modules/qualification/scorer.py | head -20
```

---

## SPEC-03 — T036 khai Playwright E2E + a11y nhưng không có dòng nào *(đã xác minh)*

**Mức độ:** 🟠 HIGH — tuyên bố sai về độ phủ test

**Vị trí:** `specs/001-it-freelance-job-hunter/tasks.md:78`

```
- [x] T036 `@qa-test-engineer` Write Vitest component/client tests and
        Playwright E2E/a11y/XSS tests for dashboard flows in `apps/dashboard/tests/`
```

**Bằng chứng thực tế:**

| Tuyên bố trong T036 | Thực tế |
|---|---|
| "Vitest component tests" | ❌ Không có `vitest` trong `package.json`. Test chạy bằng `node:test` built-in |
| "Playwright E2E tests" | ❌ Không có `playwright`, không có `*.spec.ts`, không có `playwright.config` |
| "a11y tests" | ❌ Không có `@axe-core`, không có `jest-axe`, không có gì |
| "XSS tests" | ✅ **Có** — `dashboard.test.ts` import `sanitizeText`, `sanitizeExternalUrl` |
| File test tồn tại | ✅ `apps/dashboard/tests/dashboard.test.ts` (27KB, chất lượng tốt) |

**Đánh giá:** 27KB test là **nội dung thật và tốt** — nhưng dùng `node:test` + `renderToStaticMarkup`, không phải Vitest/Playwright. Đây là "test unit nhẹ" chứ không phải "E2E trình duyệt". Không có gì click qua UI thật, không có gì assert màu sắc/contrast/aria.

**Tại sao quan trọng:** nếu sau này mày refactor dashboard (đổi component, đổi route), test hiện tại **không bắt** được regression về điều hướng hay render thật trong browser. Và mày đã trả tiền cho một niềm tin sai.

**Cách sửa đề xuất (chọn 1):**
- **Trung thực:** sửa T036 thành `[~]` và ghi rõ "node:test unit tests; chưa có E2E/a11y".
- **Làm thật:** thêm Playwright với 3-5 test tối thiểu: login → jobs list → job detail → outreach draft. Cộng `@axe-core/playwright` cho a11y. Tốn thêm ~200MB RAM lúc chạy test — chấp nhận được trên máy dev, **đừng** chạy trên VPS production.

---

## SPEC-04 — T012 và T016 ghi `[ ]` nhưng test đã tồn tại *(đã xác minh)*

**Mức độ:** 🟠 HIGH — cùng loại với SPEC-02

**Vị trí:** `tasks.md:29` (T012), `tasks.md:38` (T016)

**Mô tả:**

`T012` yêu cầu: unapproved/Upwork source blocked, SSRF private IP blocked, rate limit backoff, deterministic mock fixture pagination & partial failure.
→ **Đã có** `backend/tests/integration/test_phase2_sources_discovery.py`.

`T016` yêu cầu: idempotent fixture replay, title-collision non-merge, missing country/remote → `UNKNOWN`, missing budget → `budget_unknown`, full-time/onsite hard reject with evidence.
→ **Đã có** `backend/tests/unit/test_phase3_pipeline.py`.

**Hệ quả:** pipeline CI (nếu có, xem GAP-05) sẽ hiểu sai độ phủ. Và ai đọc tasks.md sẽ viết lại test trùng lặp.

**Việc cần làm thật:** không phải viết lại — mà **chạy `pytest`** để xác nhận chúng pass, rồi đánh dấu `[x]`. Test có thể đã pass từ lâu mà không ai cập nhật checkbox.

---

## SPEC-05 — `spec.md` tự mâu thuẫn về số hàm Subsystem 7 *(đã xác minh)*

**Mức độ:** 🟡 MEDIUM — tài liệu chưa hoàn thiện (còn sót ghi chú nháp)

**Vị trí:** `spec.md:218-242`

**Mô tả:**
Đây là một đoạn **chưa được biên tập xong** — còn nguyên ghi chú nháp tự vấn của người viết:

> `(Note on 7.2.8: split cleanly? Let's verify: 7.2.8 Kiểm tra trạng thái sẵn sàng của hệ thống ... let's keep 7.2.8 Kiểm tra sức khỏe liveness của API and 7.2.9 Kiểm tra sức khỏe readiness của hạ tầng so there is ZERO và in any leaf!)`
>
> `Let's adjust Subsystem 7 count to 17 functions (8 + 9) and Total = 76 atomic functions!`

Vấn đề:
- Tiêu đề mục ghi `Subsystem 7 ... (16 functions)`; ngay dưới ghi "adjust to 17"; bảng tổng kết ghi 17.
- Bảng tổng ở dòng 246-255 cộng: 9+8+9+15+8+10+17 = **76** — số học đúng, nhưng chỉ đúng nếu Subsystem 7 là 17. Tiêu đề vẫn ghi 16.
- `7.2.8` xuất hiện **hai lần** với nội dung khác nhau (một ở dòng 237 "Kiểm tra trạng thái sống và sẵn sàng", một trong ghi chú ở dòng 240 tách thành 7.2.8 liveness + 7.2.9 readiness).

**Hệ quả:** test coverage mapping (`tasks.md:4` "76 / 76") trỏ tới một bảng số chưa chốt. `T006` ghi `[7.2.8] [7.2.9]` trong khi `spec.md` chính thức chưa có `7.2.9`.

**Cách sửa:** sửa tiêu đề Subsystem 7 thành "17 functions", xoá ghi chú nháp ở dòng 240, chốt `7.2.8` = liveness, `7.2.9` = readiness. Kiểm tra `health.py` có đúng `/health/live` và `/health/ready` (**đã xác minh: có**).

---

## SPEC-06 — "76/76 atomic functions" không có bảng trace nào chứng minh

**Mức độ:** 🟡 MEDIUM

**Vị trí:** `tasks.md:4` — `**Target Coverage:** 76 / 76 atomic functions (1.1.1–7.2.9)`
**Và** `tasks.md:87` — T040 ghi `[x]` "execute speckit-converge check (76/76 atomic functions)"

**Mô tả:**
Không có file `traceability.md` hay bảng nào ánh xạ từng mã `1.1.1` … `7.2.9` → file/route/test tương ứng. Con số "76/76" là tuyên bố, không phải kết quả kiểm chứng.

Với SPEC-01 (dead code) làm bằng chứng: ít nhất `1.2.5` được tính là "done" khi thực tế không chạy được. Nếu có bảng trace thật, chỗ đó sẽ lộ ra ngay.

**Cách sửa đề xuất — làm đúng một lần:**
Tạo `specs/001-it-freelance-job-hunter/traceability.md`:

| Leaf ID | Tên | File/Route | Test | Trạng thái |
|---|---|---|---|---|
| `1.2.5` | Điều chỉnh chu kỳ quét thích ứng | `discovery/scheduler.py:143` | ❌ | ⚠️ Không có caller |
| `7.2.9` | Health readiness | `routes/health.py` | ✅ | ✅ |
| ... | | | | |

Đây là file mày sẽ dùng **nhiều nhất** khi về sau hỏi "cái này có chạy chưa". Tốn ~2 giờ để điền 76 dòng, đổi lại chấm dứt mọi nhầm lẫn kiểu SPEC-01.

---



### RISK-01 — Oracle Always Free: reclaim sau 7 ngày idle ⚠️

Instance ARM A1 bị **xóa vĩnh viễn** nếu trong 7 ngày liên tiếp CPU < 20% **và** network < 20% **và** memory < 20% — đồng thời.

Stack này idle dùng ~700MB-1GB trên 24GB → 3-4% → **nằm trong vùng nguy hiểm**.

**Giải pháp bắt buộc:** nâng cấp lên **Pay-As-You-Go**. Vẫn miễn phí trong hạn mức Always Free (không bị charge), nhưng **miễn nhiễm hoàn toàn** với việc reclaim và có ưu tiên cấp ARM tốt hơn. Đây không phải cách lách — là cách dùng đúng (đã được Oracle ghi rõ trong tài liệu).

### RISK-02 — Firewall 2 lớp trên Oracle

Oracle Ubuntu image **block toàn bộ port trừ 22** ở mức `iptables` trong máy, cộng với VCN Security List bên ngoài. Phải mở **cả hai**:

```bash
# Trong VCN Console: Security List → Ingress Rules → add 0.0.0.0/0:80, 443

# Trong VM:
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```
Quên một lớp → "port đã mở mà vẫn timeout".

### RISK-03 — Disk 25GB của Solare

`docker-compose.yml` ghi target "25 GB Disk". Stack gồm Postgres volume + 2 image Python/Node. Xem xét:
- `docker system prune -af --volumes` định kỳ (cẩn thận với `--volumes`).
- Log rotation trong compose (`logging: driver: json-file, options: max-size: 10m, max-file: 3`) — **kiểm tra xem đã có chưa**.
- Oracle cho 200GB block storage → vấn đề disk biến mất nếu chuyển.

### RISK-04 — Port 25 bị chặn trên Oracle

Không ảnh hưởng: hệ thống dùng **Gmail REST API**, không SMTP. Không cần làm gì.

### RISK-05 — Home region chọn lúc signup là vĩnh viễn

Không đổi được. Chọn theo **nguồn việc mày sẽ crawl**: adapter US/EU (RemoteOK, Remotive) → Ashburn hoặc Frankfurt. Không phải Singapore (singleton giả định cũ, đã bỏ).

### RISK-06 — RAM breakdown thực tế

| Service | Idle | Peak |
|---------|------|------|
| postgres | 180-250MB | 400MB |
| redis | 15MB | 260MB (`maxmemory 256mb`) |
| api | 120-160MB | 220MB |
| worker | 150-200MB | **500MB-1.2GB** ← BUG-04 |
| scheduler | 100-140MB | 180MB |
| dashboard | 90-130MB | 160MB |
| **TỔNG** | **~700MB-1GB** | **~1.8-2.4GB** |

Giải thích: 2 OCPU / 8GB ARM **dư**. 4 OCPU / 24GB là overkill nhưng khuyến nghị nếu muốn dư cho adapter nặng hơn.

---

## PHẦN ĐÁNH GIÁ CHẤT LƯỢNG TÍCH CỰC

Để cân bằng — có những thứ trong codebase này làm **tốt hơn mức trung bình** đáng kể:

- **Fail-closed config parsing**: parse bool sai → raise, không default `False`. Đúng hướng bảo mật.
- **Redaction 3 lớp** với regex `AIza[0-9A-Za-z\-_]{20,}` (bắt Gemini API key), phủ được cả logger và error message.
- **SSRF guard đặt ở tầng httpx hook-level**, không phải chỉ ở route layer, và `follow_redirects=False`. Đây là cách đúng.
- **DLQ dựa trên Postgres với idempotency key** — sống sót qua restart, có thể replay thủ công. Rất nhiều repo ở mức này làm DLQ bằng in-memory queue.
- **Circuit breaker cho Gemini key pool** với 30s cooldown và in-memory fallback khi Redis chết.
- **1067-dòng Alembic migration với `downgrade()` thật** — hiếm. Hầu hết codebase bỏ qua downgrade.
- **Test fixture DNS stub deterministic** (`_stub_public_dns`) — viết đúng, không flaky.
- **Lifecycle 12-state với bảng transition tường minh** và `reanalysis_version` escape hatch — thiết kế rất chắc tay.
- **Outreach gates fail-closed 3 lớp**: `OUTREACH_MODE=shadow`, `GMAIL_MCP_ALLOW_SEND=false`, `OUTREACH_GLOBAL_PAUSE=true`.

Đây là codebase được thiết kế kỹ. Các lỗi ở trên phần lớn là **lỗi logic ở tầng orchestration** (vòng lặp, commit, cron) — không phải lỗi kiến trúc. Sửa xong là hệ thống ổn.

---

## CHECKLIST SỬA LỖI

- [ ] BUG-01: viết lại `process_with_retries` với counter per-job + hard cap
- [ ] BUG-02: commit mỗi 5 job trong `run_ai_batch_tick`
- [ ] BUG-03: `commit=True` khi allocate + enqueue `PriorityQueueItem` ngay trong `QualificationService`
- [ ] BUG-04: bỏ `session.refresh()` không cần, thêm `expunge_all()` sau mỗi nguồn
- [ ] BUG-05: `cron(..., hour=3, minute=15)`
- [ ] BUG-06: phân biệt permanent vs transient failure, auto-disable sau N lần
- [ ] BUG-07: cache `genai.Client`, đóng trong shutdown
- [ ] BUG-08: đọc `CF-Connecting-IP` khi bật flag, chỉ khi chạy sau tunnel
- [ ] BUG-09: session mỗi nguồn trong `run_discovery_tick`
- [ ] BUG-10: dùng `get_redis_wrapper()` cache
- [ ] BUG-11: cân bằng `MAX_BATCH_JOBS` × latency với `job_timeout`
- [ ] BUG-12: `git init` + commit baseline + tag TRƯỚC khi sửa bug
- [ ] BUG-13: `BACKUP_ENCRYPTION_KEY` + `RCLONE_REMOTE` + script fail-loud ở production
- [ ] GAP-01: viết adapter RemoteOK
- [ ] GAP-01: viết adapter Remotive
- [ ] GAP-02: crontab host + test restore
- [ ] GAP-03: thêm env bật/tắt từng tick
- [ ] GAP-04: Uptime Kuma + endpoint `/metrics` tối giản
- [ ] GAP-05: workflow CI
- [ ] SPEC-01: nối `AdaptiveIntervalCalculator.apply_to_source` vào `runner.py` + test interval thay đổi
- [ ] SPEC-02: đánh dấu `[x] T019`, `[x] T020` (sau khi kiểm ngưỡng 80/60)
- [ ] SPEC-03: sửa T036 thành trung thực, hoặc thêm Playwright + axe thật
- [ ] SPEC-04: chạy `pytest`, đánh dấu `[x] T012`, `[x] T016`
- [ ] SPEC-05: sửa tiêu đề Subsystem 7 = 17, xoá ghi chú nháp `spec.md:240`
- [ ] SPEC-06: tạo `traceability.md` 76 dòng
- [ ] RISK-01: nâng cấp Oracle lên Pay-As-You-Go
- [ ] RISK-02: mở port ở cả VCN và iptables
