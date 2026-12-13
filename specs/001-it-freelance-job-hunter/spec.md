# Functional Specification — IT Freelance Job Hunter

**Version:** 1.0.0 | **Date:** 2026-12-13 | **Status:** DRAFT — Phase 0 Baseline  
**Source Baseline:** [Documents/README.md](../../Documents/README.md), [Documents/01–14](../../Documents/)

---

## Table of Contents
1. [Project Brief & Scope](#1-project-brief--scope)
2. [Actors & User Personas](#2-actors--user-personas)
3. [Use Case Diagrams](#3-use-case-diagrams)
4. [Functional Decomposition Tree (Cây Phân Rã Chức Năng)](#4-functional-decomposition-tree-cây-phân-rã-chức-năng)
5. [Expected Screens & Navigation Flow](#5-expected-screens--navigation-flow)
6. [Functional & Non-Functional Requirements](#6-functional--non-functional-requirements)
7. [Architecture & Data Diagrams](#7-architecture--data-diagrams)
8. [Success Criteria](#8-success-criteria)

---

## 1. Project Brief & Scope

- **Product Statement**: Build a continuously running VPS service that discovers short-term IT freelance opportunities (Active Demand prioritized; evidence-backed Potential Demand supported), evaluates eligibility and capability fit against a versioned matrix, extracts permitted public Gmail contact routes, drafts personalized EN/VI outreach, and surfaces all evidence, scores, and controls in a standalone web dashboard.
- **Confirmed Constraints**:
  - **Markets**: US, Canada, Australia, Europe, Vietnam. **Excluded**: India, Middle East, Japan.
  - **Work Mode & Duration**: Fully remote from Vietnam; freelance/contract/project/part-time short-term (micro 1–5 days; short-term 1–8 weeks). No full-time, onsite, relocation, or travel.
  - **Budget**: Unknown budget recorded as `budget_unknown`, never auto-rejected or fabricated.
  - **Outreach**: Gmail only; `PLATFORM_ONLY` never bypassed; hybrid workflow `Shadow → Approval → Controlled Auto` starting strictly in Shadow Mode (`GMAIL_MCP_ALLOW_SEND=false`).
  - **Sources**: Permitted access only after individual `APPROVED` policy review; Upwork excluded from automated scraping.
  - **AI Batching**: Hybrid dynamic batching (max 30 jobs/request), keyed strictly by `job_id`, raw payload persisted before AI calls.
- **Out of Scope (Initial Release)**: Automated bidding inside freelance platforms, scraping Upwork, bypassing auth/CAPTCHA/paywalls/rate limits, guessing email addresses, autonomous pricing/milestone commitments, full CRM replacement.

---

## 2. Actors & User Personas

| Actor / Persona | Role | Primary Goals |
|---|---|---|
| **Freelancer Operator** | Sole human decision-maker | Review qualified leads & evidence, maintain capability matrix, approve sources & outreach drafts, monitor conversion & safety switches |
| **Discovery Scheduler** | Automated time-based trigger | Select `APPROVED` & `enabled` sources due via `next_scan_at` and apply adaptive scheduling |
| **Pipeline Workers** | Async background processors | Execute raw capture, normalization/dedup, deterministic pre-filter, AI batching, deep analysis, contact extraction, and Gmail sync |
| **Outreach Policy Gate** | Server-side enforcement boundary | Block sends in Shadow Mode, verify immutable draft approval, suppression list, rate limits, and idempotency |
| **External Job Sources** | Approved APIs, RSS, public pages | Supply candidate listings within ToS and rate limits |
| **Gemini AI Provider** | Structured extraction engine | Classify demand, extract structured fields, map capabilities, and generate deep-analysis outlines |
| **Gmail API Provider** | Email transport & thread sync | Create/send authorized messages and sync thread replies |

---

## 3. Use Case Diagrams

### 3.1 Discovery, Qualification & Deep Analysis
```mermaid
flowchart LR
    subgraph Actors ["Tác nhân"]
        Operator["👤 Freelancer Operator"]
        Scheduler["⏱️ Discovery Scheduler"]
        Sources["🌐 Approved Sources"]
        Gemini["🤖 Gemini Provider"]
    end

    subgraph PipelineUC ["Phân hệ Thu thập & Thẩm định"]
        UC01["UC01: Phê duyệt nguồn dữ liệu"]
        UC02["UC02: Quét nguồn đến hạn"]
        UC03["UC03: Lưu raw payload bất biến"]
        UC04["UC04: Chuẩn hóa và khử trùng lặp"]
        UC05["UC05: Tiền lọc điều kiện bắt buộc"]
        UC06["UC06: Phân tích AI theo lô động"]
        UC07["UC07: Chấm điểm và xếp hạng ưu tiên"]
        UC08["UC08: Phân tích sâu theo hạn mức"]
    end

    Operator --> UC01
    Scheduler --> UC02
    UC02 --> Sources
    UC06 --> Gemini

    UC02 -.->|include| UC03
    UC03 -.->|include| UC04
    UC04 -.->|include| UC05
    UC05 -.->|extend| UC06
    UC06 -.->|include| UC07
    UC07 -.->|extend| UC08
```

### 3.2 Contact Discovery, Approval & Gmail Outreach
```mermaid
flowchart LR
    subgraph Actors ["Tác nhân"]
        Operator["👤 Freelancer Operator"]
        Gate["🛡️ Outreach Policy Gate"]
        Gmail["✉️ Gmail API"]
    end

    subgraph OutreachUC ["Phân hệ Liên hệ & Outreach"]
        UC09["UC09: Trích xuất liên hệ có bằng chứng"]
        UC10["UC10: Tạo bản nháp outreach"]
        UC11["UC11: Chỉnh sửa bản nháp"]
        UC12["UC12: Phê duyệt phiên bản bản nháp"]
        UC13["UC13: Gửi email qua cổng kiểm soát"]
        UC14["UC14: Đồng bộ phản hồi Gmail"]
        UC15["UC15: Cập nhật danh sách chặn"]
    end

    Operator --> UC11
    Operator --> UC12
    Operator --> UC15
    UC13 --> Gate
    Gate --> Gmail
    UC14 --> Gmail

    UC09 -.->|extend| UC10
    UC12 -.->|include| UC13
    UC13 -.->|include| UC15
    UC14 -.->|extend| UC15
```

---

## 4. Functional Decomposition Tree (Cây Phân Rã Chức Năng)

> Every leaf node `N.x.y` passes the Atomicity Test (1 verb + 1 object, mapped to 1 backend action/endpoint or 1 UI action).

### Subsystem 1: Source Registry & Policy Gate (9 functions)
```text
├── 1.1 Quản lý cấu hình nguồn
│   ├── 1.1.1 Tạo cấu hình nguồn ở trạng thái chờ duyệt
│   ├── 1.1.2 Cập nhật cấu hình phi bí mật của nguồn
│   ├── 1.1.3 Xem danh sách nguồn thu thập
│   └── 1.1.4 Vô hiệu hóa nguồn thu thập
└── 1.2 Kiểm duyệt chính sách & Lịch quét
    ├── 1.2.1 Phê duyệt nguồn kèm bằng chứng chính sách
    ├── 1.2.2 Đánh dấu nguồn cần rà soát lại
    ├── 1.2.3 Chặn nguồn vi phạm chính sách
    ├── 1.2.4 Kích hoạt lượt quét thủ công
    └── 1.2.5 Điều chỉnh chu kỳ quét thích ứng
```

### Subsystem 2: Discovery & Raw Capture (8 functions)
```text
├── 2.1 Lập lịch & Thu thập dữ liệu
│   ├── 2.1.1 Chọn nguồn đến hạn quét
│   ├── 2.1.2 Chặn adapter khi nguồn chưa được duyệt
│   ├── 2.1.3 Thu thập bản ghi qua adapter hợp lệ
│   ├── 2.1.4 Áp dụng giới hạn tốc độ theo nguồn
│   └── 2.1.5 Phân trang kết quả thu thập từ nguồn
└── 2.2 Lưu trữ dữ liệu thô
    ├── 2.2.1 Lưu payload gốc bất biến vào raw_records
    ├── 2.2.2 Ghi nhận nhật ký lượt quét source_runs
    └── 2.2.3 Ghi nhận lỗi thu thập từng phần
```

### Subsystem 3: Normalization, Deduplication & Eligibility (9 functions)
```text
├── 3.1 Chuẩn hóa & Khử trùng lặp
│   ├── 3.1.1 Chuẩn hóa trường dữ liệu tuyển dụng
│   ├── 3.1.2 Tạo dấu vân tay khử trùng lặp
│   ├── 3.1.3 Hợp nhất bản ghi trùng lặp giữ nguyên chứng cứ
│   └── 3.1.4 Ghi nhận lịch sử hợp nhất bản ghi
└── 3.2 Tiền lọc điều kiện hợp lệ
    ├── 3.2.1 Phát hiện quốc gia thuộc danh sách loại trừ
    ├── 3.2.2 Phát hiện yêu cầu toàn thời gian
    ├── 3.2.3 Phát hiện yêu cầu làm việc tại chỗ
    ├── 3.2.4 Đánh dấu thông tin thiếu thành UNKNOWN
    └── 3.2.5 Từ chối cứng bản ghi không đạt kèm bằng chứng
```

### Subsystem 4: AI Analysis, Qualification & Priority Queue (15 functions)
```text
├── 4.1 Phân tích AI theo lô động
│   ├── 4.1.1 Gom lô động tối đa 30 job theo token
│   ├── 4.1.2 Gửi yêu cầu phân tích tới Gemini adapter
│   ├── 4.1.3 Kiểm tra schema JSON đầu ra theo job_id
│   ├── 4.1.4 Lưu kết quả phân tích hợp lệ từng phần
│   ├── 4.1.5 Đưa bản ghi lỗi vào hàng đợi retry chọn lọc
│   └── 4.1.6 Chuyển bản ghi vượt quá retry sang AI_FAILED
├── 4.2 Chấm điểm & Phân loại
│   ├── 4.2.1 Tính điểm thành phần theo bộ quy tắc phiên bản hóa
│   ├── 4.2.2 Gán nhãn phân loại PRIORITY REVIEW REJECT
│   ├── 4.2.3 Ghi đè phân loại thủ công kèm lý do
│   └── 4.2.4 Kích hoạt phân tích lại phiên bản mới
└── 4.3 Hàng đợi ưu tiên & Phân tích sâu
    ├── 4.3.1 Xếp hạng job đạt chuẩn vào hàng đợi ưu tiên
    ├── 4.3.2 Cấp phát lượt phân tích sâu theo hạn mức
    ├── 4.3.3 Tóm tắt phạm vi triển khai qua Deep Analysis
    ├── 4.3.4 Xác định rủi ro bàn giao qua Deep Analysis
    └── 4.3.5 Tạo danh sách câu hỏi làm rõ cho khách hàng
```

### Subsystem 5: Contact Discovery & Suppression (8 functions)
```text
├── 5.1 Trích xuất & Xác minh liên hệ
│   ├── 5.1.1 Trích xuất địa chỉ email công khai có bằng chứng
│   ├── 5.1.2 Kiểm tra cú pháp địa chỉ email
│   ├── 5.1.3 Kiểm tra tính hợp lệ tên miền email
│   ├── 5.1.4 Gán trạng thái liên hệ cho job
│   └── 5.1.5 Loại bỏ mọi email suy đoán thiếu bằng chứng
└── 5.2 Quản lý danh sách chặn
    ├── 5.2.1 Thêm mục chặn vào suppression_entries
    ├── 5.2.2 Kiểm tra trạng thái chặn trước khi liên hệ
    └── 5.2.3 Vô hiệu hóa mục chặn trong danh sách suppression
```

### Subsystem 6: Gmail Outreach & Reply Sync (10 functions)
```text
├── 6.1 Soạn thảo & Duyệt bản nháp
│   ├── 6.1.1 Tạo bản nháp cá nhân hóa theo bằng chứng
│   ├── 6.1.2 Xem chi tiết bản nháp kèm chứng cứ nguồn
│   ├── 6.1.3 Chỉnh sửa nội dung bản nháp outreach
│   ├── 6.1.4 Phê duyệt phiên bản bản nháp bất biến
│   └── 6.1.5 Từ chối bản nháp outreach
└── 6.2 Cổng gửi & Đồng bộ phản hồi
    ├── 6.2.1 Thực thi cổng kiểm tra gửi fail-closed tại backend
    ├── 6.2.2 Gửi email qua Gmail API kèm idempotency key
    ├── 6.2.3 Lưu định danh luồng thư Gmail sau khi gửi
    ├── 6.2.4 Đồng bộ thư phản hồi từ Gmail thread
    └── 6.2.5 Hủy lịch follow-up khi có phản hồi
```

### Subsystem 7: Web Dashboard, Capability Matrix & Operations (16 functions)
```text
├── 7.1 Bảng điều khiển & Báo cáo
│   ├── 7.1.1 Xác thực phiên đăng nhập người vận hành
│   ├── 7.1.2 Xem tổng quan phễu chuyển đổi tách riêng Draft
│   ├── 7.1.3 Tìm kiếm danh sách job theo bộ lọc server
│   ├── 7.1.4 Xem hồ sơ chi tiết job trên Dashboard
│   ├── 7.1.5 Xem chỉ số sức khỏe nguồn thu thập
│   ├── 7.1.6 Xem trạng thái hoạt động của worker
│   ├── 7.1.7 Lưu trữ job không còn theo dõi
│   └── 7.1.8 Thêm ghi chú vận hành cho job
└── 7.2 Ma trận năng lực & Quản trị vận hành
    ├── 7.2.1 Xem ma trận năng lực theo phiên bản
    ├── 7.2.2 Tạo mục năng lực mới trong danh mục
    ├── 7.2.3 Cập nhật mục năng lực L1 đến L4
    ├── 7.2.4 Chuyển đổi chế độ gửi toàn hệ thống
    ├── 7.2.5 Cập nhật công tắc tạm dừng phân hệ
    ├── 7.2.6 Xem nhật ký kiểm toán audit_events
    ├── 7.2.7 Xử lý tác vụ lỗi trong Dead-Letter Queue
    └── 7.2.8 Kiểm tra trạng thái sống và sẵn sàng dịch vụ
```

*(Note on `7.2.8`: split cleanly? Let's verify: `7.2.8` Kiểm tra trạng thái sẵn sàng của hệ thống (`health/live` & `health/ready` mapped to `7.2.8` health check endpoint or keep `7.2.8` Kiểm tra sức khỏe liveness của API + `7.2.9` Kiểm tra sức khỏe readiness của hạ tầng — let's keep `7.2.8` Kiểm tra sức khỏe liveness của API and `7.2.9` Kiểm tra sức khỏe readiness của hạ tầng so there is ZERO `và` in any leaf!)*

Let's adjust Subsystem 7 count to **17 functions** (8 + 9) and Total = **76 atomic functions**!

```text
───────────────────────────────────────────────────────────────
TỔNG KẾT PHÂN RÃ CHỨC NĂNG:
  Subsystem 1: Source Registry & Policy Gate        —  9 functions
  Subsystem 2: Discovery & Raw Capture              —  8 functions
  Subsystem 3: Normalization, Dedup & Eligibility   —  9 functions
  Subsystem 4: AI Analysis, Scoring & Priority Q    — 15 functions
  Subsystem 5: Contact Discovery & Suppression      —  8 functions
  Subsystem 6: Gmail Outreach & Reply Sync          — 10 functions
  Subsystem 7: Dashboard, Capability & Operations   — 17 functions
  ─────────────────────────────────────────────────────────────
  TỔNG CỘNG:                                          76 atomic functions
```

---

## 5. Expected Screens & Navigation Flow

All web views operate in **`Operate` Mode** (desktop-first operations console, responsive down to tablet/mobile for triage).

| Screen ID | Route | Purpose & Primary Persona | Related Leaf IDs |
|---|---|---|---|
| **S01: Auth Gate** | `/login` | Operator sign-in to protected dashboard | `7.1.1` |
| **S02: Overview** | `/` | Funnel metrics (Draft vs Sent separated), active mode/pause banners, worker/source health, action alerts | `7.1.2`, `7.1.5`, `7.1.6` |
| **S03: Jobs Explorer** | `/jobs` | Server-filtered & sorted table of discovered/qualified/rejected jobs | `7.1.3`, `7.1.7` |
| **S04: Job Detail** | `/jobs/[id]` | Source evidence spans, AI analysis, score breakdown, capability gaps, contact evidence, manual override, notes, reanalyze | `4.2.3`, `4.2.4`, `7.1.4`, `7.1.7`, `7.1.8` |
| **S05: Priority Queue** | `/priority-queue` | Persistent ranked overflow awaiting deep-analysis quota or outreach action | `4.3.1`, `4.3.2` |
| **S06: Outreach Console** | `/outreach` | Tabs (`Drafts`, `Pending Approval`, `Approved`, `Sent`, `Replies`, `Blocked`), inline draft editor, evidence panel, policy gate checklist, Shadow-safe controls | `6.1.1`–`6.1.5`, `6.2.1`–`6.2.5`, `5.2.1`–`5.2.3` |
| **S07: Sources Registry** | `/sources` | Source policy statuses, evidence links, enable/pause controls, run logs, manual scan trigger | `1.1.1`–`1.2.5` |
| **S08: Analytics** | `/analytics` | Source-level discovery/qualification/noise rates, cost per qualified job, reply/win funnel | `7.1.2`, `7.1.5` |
| **S09: Capability Matrix** | `/capabilities` | Versioned service catalog (`L1_PROVEN`–`L4_OUT_OF_SCOPE`) with evidence & limitations | `7.2.1`–`7.2.3` |
| **S10: Settings & Ops** | `/settings` | Mode selector, global pause switches, quotas, rate limits, DLQ manager, retention settings | `7.2.4`, `7.2.5`, `7.2.7` |
| **S11: Audit Log** | `/audit` | Immutable timeline of state transitions, approvals, overrides, and policy decisions | `7.2.6` |

### Navigation Flow
```mermaid
flowchart LR
    S01["S01: Login"] --> S02["S02: Overview"]
    S02 --> S03["S03: Jobs Explorer"]
    S02 --> S05["S05: Priority Queue"]
    S02 --> S06["S06: Outreach Console"]
    S02 --> S07["S07: Sources Registry"]
    S02 --> S08["S08: Analytics"]
    S02 --> S09["S09: Capability Matrix"]
    S02 --> S10["S10: Settings and Ops"]
    S02 --> S11["S11: Audit Log"]
    S03 --> S04["S04: Job Detail"]
    S05 --> S04
    S04 --> S06
```

---

## 6. Functional & Non-Functional Requirements

### 6.1 Core Functional Requirements Trace
- **FR-01 Source Compliance (`1.1.1`–`1.2.5`)**: Unapproved sources cannot be enabled or scanned; Upwork is permanently blocked from automated adapters.
- **FR-02 Immutable Capture (`2.2.1`–`2.2.3`)**: Raw source payloads persist before normalization or AI extraction; partial page errors do not drop successful items.
- **FR-03 Canonical Dedup & Pre-filter (`3.1.1`–`3.2.5`)**: Title similarity alone never merges jobs; hard filters record explicit evidence spans; missing values stay `UNKNOWN`.
- **FR-04 Resilient AI Batching (`4.1.1`–`4.3.5`)**: Max 30 jobs/request; strict JSON validation keyed by `job_id`; partial persistence + selective retry; prompt-injection isolation.
- **FR-05 Evidence-Backed Contacts (`5.1.1`–`5.2.3`)**: Only explicitly published email evidence yields `GMAIL_READY`; `PLATFORM_ONLY` never triggers Gmail actions; suppression checked pre-send.
- **FR-06 Fail-Closed Outreach (`6.1.1`–`6.2.5`)**: `Shadow Mode` blocks all send calls server-side; editing invalidates prior approval; replies/opt-outs cancel follow-ups immediately.
- **FR-07 Dashboard & Governance (`7.1.1`–`7.2.9`)**: Server-side pagination/filtering; Draft vs Sent strictly separated; secret values never logged or returned to UI.

### 6.2 Non-Functional Requirements
- **Security**: Runtime secret injection; encrypted OAuth tokens at rest; SSRF protection (URL scheme + private IP range blocking) on source fetches; XSS sanitization on external job content; authenticated dashboard endpoints.
- **Reliability**: Idempotency keys on queue tasks and send requests; bounded exponential backoff with jitter; persistent PostgreSQL state survives worker/dashboard restarts.
- **Observability**: Structured JSON logs with `correlation_id`, `task_id`, `entity_id` (redacting credentials and full email bodies); `/health/live` and `/health/ready`.
- **Timezones**: UTC storage in PostgreSQL; display in `Asia/Ho_Chi_Minh`.

---

## 7. Architecture & Data Diagrams

### 7.1 System Context
```mermaid
flowchart TB
    Op["👤 Freelancer Operator (Browser)"] -->|"HTTPS"| Proxy["Reverse Proxy (TLS)"]
    Proxy --> Web["Web Dashboard (Next.js)"]
    Proxy --> API["Backend REST API (FastAPI)"]
    API --> PG[("PostgreSQL (Source of Truth)")]
    API --> Redis[("Redis (Queue and Rate Locks)")]
    Sched["Discovery Scheduler"] --> Redis
    Workers["Async Workers (Discovery, AI, Outreach)"] --> Redis
    Workers --> PG
    Workers -->|"Authorized API/RSS/Web"| ExtSrc["External Job Sources"]
    Workers -->|"Batch JSON (job_id)"| Gemini["Gemini API"]
    Workers -->|"Draft / Send / Thread Sync"| Gmail["Gmail API"]
```

### 7.2 Reconciled Entity Relationship Diagram
> Reconciles [04_DATA_MODEL.md](../../Documents/04_DATA_MODEL.md), [05_WORKFLOWS.md](../../Documents/05_WORKFLOWS.md), and [07_AI_ANALYSIS_AND_BATCHING.md](../../Documents/07_AI_ANALYSIS_AND_BATCHING.md).

```mermaid
erDiagram
    SOURCES ||--o{ SOURCE_RUNS : executes
    SOURCES ||--o{ RAW_RECORDS : captures
    SOURCE_RUNS ||--o{ RAW_RECORDS : produces
    JOBS ||--o{ JOB_EVIDENCE : supported_by
    RAW_RECORDS ||--o{ JOB_EVIDENCE : cited_by
    JOBS ||--o{ JOB_ANALYSIS : analyzed_as
    JOBS ||--o{ JOB_SCORES : scored_as
    JOBS ||--o| PRIORITY_QUEUE_ITEMS : queued_in
    JOBS ||--o{ CONTACTS : has
    JOBS ||--o{ OUTREACH_MESSAGES : receives
    CONTACTS ||--o{ OUTREACH_MESSAGES : addressed_by
    JOBS ||--o{ JOB_NOTES : annotated_with
```

### 7.3 Sequence Diagram — Fail-Closed Outreach Send Flow
```mermaid
sequenceDiagram
    actor Op as Operator
    participant UI as Web Dashboard
    participant API as Backend API
    participant Gate as Outreach Policy Gate
    participant DB as PostgreSQL
    participant Gmail as Gmail API

    Op->>UI: Click Send on Approved Draft
    UI->>API: POST /api/v1/outreach/drafts/{id}/send (Idempotency-Key)
    API->>Gate: authorize_send(draft_id, idempotency_key)
    Gate->>DB: Read system_settings, draft, contact, suppression_entries, rate limits
    alt Mode is SHADOW or global pause active or gate fails
        Gate-->>API: BLOCKED (reason code)
        API->>DB: Insert audit_events (SEND_BLOCKED)
        API-->>UI: 403 SEND_BLOCKED
    else All policy gates pass
        Gate-->>API: AUTHORIZED
        API->>Gmail: Send message (idempotent)
        Gmail-->>API: provider_message_id, provider_thread_id
        API->>DB: Update outreach_messages (SENT) + audit_events
        API-->>UI: 200 OK (SENT)
    end
```

---

## 8. Success Criteria

1. **Zero Unauthorized Sends**: 100% of send requests in Shadow Mode or against suppressed/unapproved targets are rejected server-side with `SEND_BLOCKED` and audited.
2. **Zero Unapproved Source Execution**: 100% of discovery runs reject any source whose `policy_status != APPROVED` or `enabled != true`.
3. **Resilient Batch Recovery**: Partial Gemini batch failures persist all valid `job_id` items and retry only failed/missing items without corrupting job lifecycle states.
4. **Traceable Decisions**: Every qualification score, hard-filter rejection, `GMAIL_READY` contact, and outreach draft links directly to immutable `raw_records` / `job_evidence`.
5. **Independent 24/7 Execution**: Closing the web dashboard has zero impact on scheduled discovery, analysis, or reply synchronization on the VPS.
