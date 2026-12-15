import { clearAuthSession, getStoredToken } from "@/lib/auth-storage";
import type {
  ApiErrorEnvelope,
  ApiMeta,
  ApiSuccessEnvelope,
  AuditEventFilters,
  AuditEventRecord,
  AuthSession,
  BackendOutreachMode,
  CapabilityCreateInput,
  CapabilityRecord,
  CapabilityUpdateInput,
  DashboardFunnelData,
  DashboardSummary,
  DlqItemRecord,
  GeminiPoolSlotState,
  GeminiPoolSlotStatus,
  GeminiRotationStrategy,
  HealthCheckResponse,
  JobContactItem,
  JobDetail,
  JobDisposition,
  JobListFilters,
  JobNoteItem,
  JobSummary,
  OperatorProfile,
  OutreachDraftRecord,
  OutreachEventRecord,
  PriorityQueueResponse,
  SendingMode,
  SourceApproveInput,
  SourceCreateInput,
  SourceHealthItem,
  SourceRecord,
  SourceRunRecord,
  SourceUpdateInput,
  SuppressionCreateInput,
  SuppressionEntryRecord,
  SystemSettingsPatchInput,
  SystemSettingsSnapshot,
  TimeRangeKey,
  WorkerHealthItem,
} from "@/lib/types";

const DEFAULT_API_BASE_URL = "/api/v1";
const DEFAULT_TIMEOUT_MS = 65_000;
const COLD_START_RETRY_DELAY_MS = 2_000;
const TRANSIENT_WAKE_STATUSES = new Set([502, 503, 504]);

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details?: Record<string, unknown>;
  readonly requestId?: string;

  constructor(params: {
    status: number;
    code: string;
    message: string;
    details?: Record<string, unknown>;
    requestId?: string;
  }) {
    super(params.message);
    this.name = "ApiClientError";
    this.status = params.status;
    this.code = params.code;
    this.details = params.details;
    this.requestId = params.requestId;
  }
}

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  if (!configured) {
    return DEFAULT_API_BASE_URL;
  }
  return configured.replace(/\/+$/, "");
}

export function generateIdempotencyKey(prefix = "op"): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

const settingsListeners = new Set<() => void>();

export function subscribeSettingsChanged(listener: () => void): () => void {
  settingsListeners.add(listener);
  return () => {
    settingsListeners.delete(listener);
  };
}

export function notifySettingsChanged(): void {
  for (const listener of settingsListeners) {
    listener();
  }
}

export function toSendingMode(raw: string | null | undefined): SendingMode {
  const normalized = (raw || "shadow").trim().toUpperCase();
  if (normalized === "APPROVAL") return "APPROVAL";
  if (normalized === "AUTO" || normalized === "CONTROLLED_AUTO") {
    return "CONTROLLED_AUTO";
  }
  return "SHADOW";
}

export function toBackendOutreachMode(mode: SendingMode | BackendOutreachMode): BackendOutreachMode {
  const normalized = mode.trim().toLowerCase();
  if (normalized === "approval") return "approval";
  if (normalized === "auto" || normalized === "controlled_auto") return "auto";
  return "shadow";
}

function normalizeMaskedKey(rawValue: unknown): string {
  if (typeof rawValue !== "string") {
    return "—";
  }
  const trimmed = rawValue.trim();
  if (!trimmed) {
    return "—";
  }
  const alreadyMasked =
    trimmed.includes("*") ||
    trimmed.includes("...") ||
    trimmed.includes("…") ||
    trimmed.includes("•");
  if (alreadyMasked) {
    return trimmed;
  }
  // Never surface unmasked secret tokens even if an unexpected full key arrives.
  if (trimmed.length >= 16 || trimmed.startsWith("AIza")) {
    if (trimmed.length <= 8) {
      return "****";
    }
    return `${trimmed.slice(0, 4)}...${trimmed.slice(-4)}`;
  }
  return trimmed;
}

function normalizePoolSlotState(rawStatus: unknown): GeminiPoolSlotState {
  if (typeof rawStatus !== "string") {
    return "unconfigured";
  }
  const normalized = rawStatus.trim().toLowerCase();
  if (
    normalized === "active" ||
    normalized === "cooldown" ||
    normalized === "disabled" ||
    normalized === "unconfigured"
  ) {
    return normalized;
  }
  return "unconfigured";
}

function normalizeGeminiKeyPool(rawPool: unknown): GeminiPoolSlotStatus[] {
  if (!Array.isArray(rawPool)) {
    return [];
  }
  const slots: GeminiPoolSlotStatus[] = [];
  rawPool.forEach((entry, index) => {
    if (!entry || typeof entry !== "object") {
      return;
    }
    const item = entry as Record<string, unknown>;
    const slotId =
      typeof item.slot_id === "string" && item.slot_id.trim()
        ? item.slot_id.trim()
        : `slot-${index + 1}`;
    const model =
      typeof item.model === "string" && item.model.trim()
        ? item.model.trim()
        : "—";
    const rawCooldown = item.cooldown_remaining_seconds;
    const cooldownSeconds =
      typeof rawCooldown === "number" && Number.isFinite(rawCooldown)
        ? Math.max(0, Math.round(rawCooldown))
        : typeof rawCooldown === "string" &&
            rawCooldown.trim() !== "" &&
            Number.isFinite(Number(rawCooldown))
          ? Math.max(0, Math.round(Number(rawCooldown)))
          : 0;
    const lastErrorCode =
      typeof item.last_error_code === "string" && item.last_error_code.trim()
        ? item.last_error_code.trim()
        : null;

    slots.push({
      slot_id: slotId,
      masked_key: normalizeMaskedKey(item.masked_key),
      model,
      status: normalizePoolSlotState(item.status),
      cooldown_remaining_seconds: cooldownSeconds,
      last_error_code: lastErrorCode,
    });
  });
  return slots;
}

function normalizeSettingsSnapshot(raw: Record<string, unknown>): SystemSettingsSnapshot {
  const rawMode =
    (typeof raw.outreach_mode === "string" && raw.outreach_mode) ||
    (typeof raw.sending_mode === "string" && raw.sending_mode) ||
    "shadow";
  const sendingMode = toSendingMode(rawMode);
  const outreachMode = toBackendOutreachMode(sendingMode);

  const rawPauses =
    raw.pauses && typeof raw.pauses === "object"
      ? (raw.pauses as Record<string, unknown>)
      : {};

  const discoveryPaused = Boolean(
    raw.discovery_pause ?? rawPauses.discovery_paused ?? false
  );
  const aiPaused = Boolean(raw.ai_pause ?? rawPauses.ai_paused ?? false);
  const globalSendPause = Boolean(
    raw.outreach_global_pause ?? rawPauses.global_send_pause ?? true
  );
  const outreachPaused = Boolean(
    rawPauses.outreach_paused ?? raw.outreach_global_pause ?? globalSendPause
  );

  const gmailAllowSend = Boolean(raw.gmail_mcp_allow_send ?? false);
  const effectiveSendEnabled = Boolean(
    raw.effective_send_enabled ??
      (outreachMode !== "shadow" && gmailAllowSend && !globalSendPause)
  );
  const lang =
    (typeof raw.language_preference === "string" && raw.language_preference) ||
    (typeof raw.preferred_language === "string" && raw.preferred_language) ||
    "en";
  const persistedOverrides =
    raw.persisted_overrides && typeof raw.persisted_overrides === "object"
      ? (raw.persisted_overrides as Record<string, unknown>)
      : undefined;
  const rawDailyCap =
    raw.outreach_daily_cap ??
    persistedOverrides?.outreach_daily_cap ??
    persistedOverrides?.daily_send_cap;
  const parsedDailyCap =
    typeof rawDailyCap === "number" && Number.isFinite(rawDailyCap)
      ? rawDailyCap
      : typeof rawDailyCap === "string" &&
          rawDailyCap.trim() !== "" &&
          Number.isFinite(Number(rawDailyCap))
        ? Number(rawDailyCap)
        : null;

  const rawRotationStrategy =
    typeof raw.gemini_rotation_strategy === "string"
      ? raw.gemini_rotation_strategy.trim().toLowerCase()
      : "";
  const geminiRotationStrategy: GeminiRotationStrategy =
    rawRotationStrategy === "round_robin"
      ? "round_robin"
      : rawRotationStrategy === "sticky" || rawRotationStrategy === ""
        ? "sticky"
        : rawRotationStrategy;
  const aiKeyPool = normalizeGeminiKeyPool(raw.ai_key_pool);

  return {
    sending_mode: sendingMode,
    outreach_mode: outreachMode,
    gmail_mcp_allow_send: gmailAllowSend,
    effective_send_enabled: effectiveSendEnabled,
    pauses: {
      discovery_paused: discoveryPaused,
      ai_paused: aiPaused,
      outreach_paused: outreachPaused,
      global_send_pause: globalSendPause,
    },
    outreach_global_pause: globalSendPause,
    discovery_pause: discoveryPaused,
    ai_pause: aiPaused,
    deep_analysis_daily_quota: Number(raw.deep_analysis_daily_quota ?? 20),
    outreach_daily_cap: parsedDailyCap,
    source_default_rate_limit_rpm: Number(raw.source_default_rate_limit_rpm ?? 10),
    preferred_language: lang,
    language_preference: lang,
    timezone: String(raw.timezone || "Asia/Ho_Chi_Minh"),
    raw_retention_days: Number(raw.raw_retention_days ?? 30),
    gemini_rotation_strategy: geminiRotationStrategy,
    ai_key_pool: aiKeyPool,
    updated_at: typeof raw.updated_at === "string" ? raw.updated_at : null,
    persisted_overrides: persistedOverrides,
  };
}

export interface ApiRequestOptions {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  query?: Record<string, string | number | boolean | null | undefined>;
  body?: unknown;
  headers?: Record<string, string>;
  idempotencyKey?: string;
  skipAuth?: boolean;
  timeoutMs?: number;
  signal?: AbortSignal;
}

function buildUrl(path: string, query?: ApiRequestOptions["query"]): string {
  const base = getApiBaseUrl();
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const fullPath = `${base}${normalizedPath}`;

  if (!query) {
    return fullPath;
  }

  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `${fullPath}?${qs}` : fullPath;
}

type UnauthorizedHandler = () => void;
let onUnauthorizedHandler: UnauthorizedHandler | null = null;

export function registerUnauthorizedHandler(
  handler: UnauthorizedHandler | null
): void {
  onUnauthorizedHandler = handler;
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {}
): Promise<ApiSuccessEnvelope<T>> {
  const {
    method = "GET",
    query,
    body,
    headers = {},
    idempotencyKey,
    skipAuth = false,
    timeoutMs = DEFAULT_TIMEOUT_MS,
    signal,
  } = options;

  const requestHeaders: Record<string, string> = {
    Accept: "application/json",
    ...headers,
  };

  if (body !== undefined) {
    requestHeaders["Content-Type"] = "application/json";
  }
  if (idempotencyKey) {
    requestHeaders["Idempotency-Key"] = idempotencyKey;
  }
  if (!skipAuth) {
    const token = getStoredToken();
    if (token) {
      requestHeaders.Authorization = `Bearer ${token}`;
    }
  }

  const canRetryColdStart = method === "GET" || path === "/auth/login";
  const maxAttempts = canRetryColdStart ? 2 : 1;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    if (signal) {
      if (signal.aborted) {
        controller.abort();
      } else {
        signal.addEventListener("abort", () => controller.abort(), { once: true });
      }
    }

    try {
      const response = await fetch(buildUrl(path, query), {
        method,
        headers: requestHeaders,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        signal: controller.signal,
        cache: "no-store",
      });

      if (
        attempt < maxAttempts &&
        TRANSIENT_WAKE_STATUSES.has(response.status) &&
        !signal?.aborted
      ) {
        await new Promise((resolve) => setTimeout(resolve, COLD_START_RETRY_DELAY_MS));
        continue;
      }

      const rawText = await response.text();
      let parsed: unknown = null;
      if (rawText) {
        try {
          parsed = JSON.parse(rawText);
        } catch {
          parsed = null;
        }
      }

      if (!response.ok) {
        if (response.status === 401 && !skipAuth) {
          clearAuthSession();
          onUnauthorizedHandler?.();
        }
        const errEnv = parsed as ApiErrorEnvelope | null;
        if (errEnv?.error) {
          throw new ApiClientError({
            status: response.status,
            code: errEnv.error.code || `HTTP_${response.status}`,
            message: errEnv.error.message || response.statusText || "Request failed",
            details: errEnv.error.details,
            requestId: errEnv.meta?.request_id,
          });
        }
        throw new ApiClientError({
          status: response.status,
          code: `HTTP_${response.status}`,
          message: response.statusText || "Unexpected API error",
        });
      }

      if (
        parsed &&
        typeof parsed === "object" &&
        "data" in parsed &&
        "meta" in parsed
      ) {
        return parsed as ApiSuccessEnvelope<T>;
      }

      const fallbackMeta: ApiMeta = {
        request_id:
          response.headers.get("X-Request-Id") || "client-unwrapped-response",
      };
      return {
        data: parsed as T,
        meta: fallbackMeta,
      };
    } catch (err) {
      if (err instanceof ApiClientError) {
        throw err;
      }
      if (err instanceof Error && err.name === "AbortError") {
        throw new ApiClientError({
          status: 408,
          code: "REQUEST_TIMEOUT",
          message: "API request timed out or was cancelled.",
        });
      }
      if (attempt < maxAttempts && !signal?.aborted) {
        await new Promise((resolve) => setTimeout(resolve, COLD_START_RETRY_DELAY_MS));
        continue;
      }
      throw new ApiClientError({
        status: 0,
        code: "NETWORK_ERROR",
        message: "Unable to reach the backend API.",
      });
    } finally {
      clearTimeout(timer);
    }
  }

  throw new ApiClientError({
    status: 0,
    code: "NETWORK_ERROR",
    message: "Unable to reach the backend API.",
  });
}

export const apiClient = {
  auth: {
    login(username: string, password: string) {
      return apiRequest<AuthSession>("/auth/login", {
        method: "POST",
        body: { username, password },
        skipAuth: true,
      });
    },
    me() {
      return apiRequest<OperatorProfile>("/auth/me");
    },
    logout() {
      return apiRequest<{ logged_out: boolean }>("/auth/logout", {
        method: "POST",
      });
    },
  },
  health: {
    live() {
      return apiRequest<HealthCheckResponse>("/health/live", {
        skipAuth: true,
        timeoutMs: 5_000,
      });
    },
    ready() {
      return apiRequest<HealthCheckResponse>("/health/ready", {
        skipAuth: true,
        timeoutMs: 5_000,
      });
    },
  },
  dashboard: {
    summary(range: TimeRangeKey = "7d") {
      return apiRequest<DashboardSummary>("/dashboard/summary", {
        query: { range },
      });
    },
    funnel(range: TimeRangeKey = "7d") {
      return apiRequest<DashboardFunnelData>("/dashboard/funnel", {
        query: { range },
      });
    },
    sourceHealth(range: TimeRangeKey = "7d") {
      return apiRequest<SourceHealthItem[]>("/dashboard/source-health", {
        query: { range },
      });
    },
    workerHealth() {
      return apiRequest<WorkerHealthItem[]>("/dashboard/worker-health");
    },
  },
  jobs: {
    list(filters: JobListFilters = {}) {
      return apiRequest<JobSummary[]>("/jobs", {
        query: { ...filters },
      });
    },
    get(id: string) {
      return apiRequest<JobDetail>(`/jobs/${encodeURIComponent(id)}`);
    },
    updateDisposition(
      id: string,
      body: { disposition: JobDisposition; reason: string }
    ) {
      return apiRequest<JobDetail>(
        `/jobs/${encodeURIComponent(id)}/disposition`,
        {
          method: "PATCH",
          body,
        }
      );
    },
    reanalyze(id: string, body?: { reason?: string; analysis_kind?: string }) {
      return apiRequest<{ queued: boolean; job_id: string }>(
        `/jobs/${encodeURIComponent(id)}/reanalyze`,
        {
          method: "POST",
          body: body ?? {},
          idempotencyKey: generateIdempotencyKey("reanalyze"),
        }
      );
    },
    archive(id: string, body?: { reason?: string }) {
      return apiRequest<JobDetail>(`/jobs/${encodeURIComponent(id)}/archive`, {
        method: "POST",
        body: body ?? {},
      });
    },
    listNotes(id: string) {
      return apiRequest<JobNoteItem[]>(
        `/jobs/${encodeURIComponent(id)}/notes`
      );
    },
    addNote(id: string, note_text: string) {
      return apiRequest<JobNoteItem>(
        `/jobs/${encodeURIComponent(id)}/notes`,
        {
          method: "POST",
          body: { note_text },
        }
      );
    },
    listContacts(id: string) {
      return apiRequest<JobContactItem[]>(
        `/jobs/${encodeURIComponent(id)}/contacts`
      );
    },
    validateContact(jobId: string, contactId: string) {
      return apiRequest<JobContactItem>(
        `/jobs/${encodeURIComponent(jobId)}/contacts/${encodeURIComponent(contactId)}/validate`,
        {
          method: "POST",
        }
      );
    },
  },
  priorityQueue: {
    list(params: { status?: string; page?: number; page_size?: number } = {}) {
      return apiRequest<PriorityQueueResponse>("/priority-queue", {
        query: { ...params },
      });
    },
  },
  sources: {
    list(params: { policy_status?: string; enabled?: boolean; page?: number; page_size?: number } = {}) {
      return apiRequest<SourceRecord[]>("/sources", {
        query: { ...params },
      });
    },
    create(body: SourceCreateInput) {
      return apiRequest<SourceRecord>("/sources", {
        method: "POST",
        body,
      });
    },
    update(id: string, body: SourceUpdateInput) {
      return apiRequest<SourceRecord>(`/sources/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body,
      });
    },
    approve(id: string, body: SourceApproveInput) {
      return apiRequest<SourceRecord>(
        `/sources/${encodeURIComponent(id)}/approve`,
        {
          method: "POST",
          body,
        }
      );
    },
    pause(id: string, body?: { reason?: string }) {
      return apiRequest<SourceRecord>(
        `/sources/${encodeURIComponent(id)}/pause`,
        {
          method: "POST",
          body: body ?? {},
        }
      );
    },
    block(id: string, body: { reason: string }) {
      return apiRequest<SourceRecord>(
        `/sources/${encodeURIComponent(id)}/block`,
        {
          method: "POST",
          body,
        }
      );
    },
    reviewDue(id: string, body?: { reason?: string }) {
      return apiRequest<SourceRecord>(
        `/sources/${encodeURIComponent(id)}/review-due`,
        {
          method: "POST",
          body: body ?? {},
        }
      );
    },
    scan(
      id: string,
      body?: { page_limit?: number; max_pages?: number; reason?: string }
    ) {
      return apiRequest<SourceRunRecord>(
        `/sources/${encodeURIComponent(id)}/scan`,
        {
          method: "POST",
          body: body ?? undefined,
          idempotencyKey: generateIdempotencyKey("scan"),
          timeoutMs: 120_000,
        }
      );
    },
    triggerScan(
      id: string,
      body?: { page_limit?: number; max_pages?: number; reason?: string }
    ) {
      return apiClient.sources.scan(id, body);
    },
    runs(id: string, params: { page?: number; page_size?: number } = {}) {
      return apiRequest<SourceRunRecord[]>(
        `/sources/${encodeURIComponent(id)}/runs`,
        {
          query: { ...params },
        }
      );
    },
  },
  capabilities: {
    list(params: { level?: string; service_group?: string; active?: boolean; page?: number; page_size?: number } = {}) {
      return apiRequest<CapabilityRecord[]>("/capabilities", {
        query: { ...params },
      });
    },
    create(body: CapabilityCreateInput) {
      return apiRequest<CapabilityRecord>("/capabilities", {
        method: "POST",
        body,
      });
    },
    update(id: string, body: CapabilityUpdateInput) {
      return apiRequest<CapabilityRecord>(
        `/capabilities/${encodeURIComponent(id)}`,
        {
          method: "PATCH",
          body,
        }
      );
    },
  },
  outreach: {
    listDrafts(params: { tab?: string; status?: string; page?: number; page_size?: number } = {}) {
      return apiRequest<OutreachDraftRecord[]>("/outreach/drafts", {
        query: { ...params },
      });
    },
    getDraft(id: string) {
      return apiRequest<OutreachDraftRecord>(
        `/outreach/drafts/${encodeURIComponent(id)}`
      );
    },
    updateDraft(id: string, body: { subject: string; body_text: string }) {
      return apiRequest<OutreachDraftRecord>(
        `/outreach/drafts/${encodeURIComponent(id)}`,
        {
          method: "PATCH",
          body,
        }
      );
    },
    approveDraft(id: string, body?: { reason?: string }) {
      return apiRequest<OutreachDraftRecord>(
        `/outreach/drafts/${encodeURIComponent(id)}/approve`,
        {
          method: "POST",
          body: body ?? {},
        }
      );
    },
    rejectDraft(id: string, body: { reason: string }) {
      return apiRequest<OutreachDraftRecord>(
        `/outreach/drafts/${encodeURIComponent(id)}/reject`,
        {
          method: "POST",
          body,
        }
      );
    },
    sendDraft(id: string) {
      return apiRequest<OutreachDraftRecord>(
        `/outreach/drafts/${encodeURIComponent(id)}/send`,
        {
          method: "POST",
          idempotencyKey: generateIdempotencyKey("send"),
        }
      );
    },
    async pause(body: { paused: boolean; reason: string }) {
      const res = await apiRequest<{ paused: boolean }>("/outreach/pause", {
        method: "POST",
        body,
      });
      notifySettingsChanged();
      return res;
    },
    events(params: { draft_id?: string; page?: number; page_size?: number } = {}) {
      return apiRequest<OutreachEventRecord[]>("/outreach/events", {
        query: { ...params },
      });
    },
  },
  suppressions: {
    list(params: { active?: boolean; q?: string; page?: number; page_size?: number } = {}) {
      return apiRequest<SuppressionEntryRecord[]>("/suppressions", {
        query: { ...params },
      });
    },
    create(body: SuppressionCreateInput) {
      return apiRequest<SuppressionEntryRecord>("/suppressions", {
        method: "POST",
        body,
      });
    },
    deactivate(id: string, body?: { reason?: string }) {
      return apiRequest<SuppressionEntryRecord>(
        `/suppressions/${encodeURIComponent(id)}/deactivate`,
        {
          method: "POST",
          body: body ?? {},
        }
      );
    },
  },
  settings: {
    async get(): Promise<ApiSuccessEnvelope<SystemSettingsSnapshot>> {
      const res = await apiRequest<Record<string, unknown>>("/settings");
      return {
        data: normalizeSettingsSnapshot(res.data ?? {}),
        meta: res.meta,
      };
    },
    async patch(
      body: SystemSettingsPatchInput
    ): Promise<ApiSuccessEnvelope<SystemSettingsSnapshot>> {
      const res = await apiRequest<Record<string, unknown>>("/settings", {
        method: "PATCH",
        body,
      });
      notifySettingsChanged();
      return {
        data: normalizeSettingsSnapshot(res.data ?? {}),
        meta: res.meta,
      };
    },
  },
  audit: {
    list(filters: AuditEventFilters = {}) {
      return apiRequest<AuditEventRecord[]>("/audit-events", {
        query: { ...filters },
      });
    },
  },
  dlq: {
    list(params: { status?: string; entity_type?: string; page?: number; page_size?: number } = {}) {
      return apiRequest<DlqItemRecord[]>("/dlq", {
        query: { ...params },
      });
    },
    retry(id: string, body?: { reason?: string }) {
      return apiRequest<DlqItemRecord>(
        `/dlq/${encodeURIComponent(id)}/retry`,
        {
          method: "POST",
          body: body ?? {},
          idempotencyKey: generateIdempotencyKey("dlq-retry"),
        }
      );
    },
    discard(id: string, body: { reason: string }) {
      return apiRequest<DlqItemRecord>(
        `/dlq/${encodeURIComponent(id)}/discard`,
        {
          method: "POST",
          body,
        }
      );
    },
  },
};
