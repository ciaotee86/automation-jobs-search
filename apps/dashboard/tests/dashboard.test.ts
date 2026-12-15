import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { afterEach, beforeEach, describe, it } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import nextConfig from "../next.config";
import type {
  AccessMethod,
  DeepAnalysisResult,
  InitialBatchAnalysisResult,
  JobDetail,
  SourceRecord,
  SourceType,
} from "../src/lib/types";
import {
  sanitizeExternalUrl,
  sanitizeInternalRedirectPath,
  sanitizeText,
} from "../src/lib/sanitize";
import {
  DEFAULT_TIMEZONE,
  formatUtcDateShort,
  formatUtcToLocal,
} from "../src/lib/datetime";
import {
  apiClient,
  subscribeSettingsChanged,
} from "../src/lib/api-client";
import { setStoredOperator, setStoredToken, clearAuthSession } from "../src/lib/auth-storage";
import { AppShell } from "../src/components/AppShell";
import OutreachPage from "../src/app/outreach/page";
import SettingsPage from "../src/app/settings/page";
import SourcesPage from "../src/app/sources/page";

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.has(key) ? store.get(key)! : null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, String(value));
    },
  };
}

describe("sanitize helpers", () => {
  it("sanitizeText strips control bytes while preserving readable whitespace and Vietnamese text", () => {
    assert.equal(sanitizeText(null), "");
    assert.equal(sanitizeText(undefined), "");
    assert.equal(
      sanitizeText("Xin chào\x00 \x07bạn\t\nBảo mật\x1B[31m\x7F"),
      "Xin chào bạn\t\nBảo mật[31m"
    );
  });

  it("sanitizeExternalUrl blocks javascript:, data:, vbscript:, file:, and invalid URLs", () => {
    assert.equal(sanitizeExternalUrl("javascript:alert(1)"), null);
    assert.equal(sanitizeExternalUrl("  JaVaScRiPt:alert(document.cookie)"), null);
    assert.equal(sanitizeExternalUrl("data:text/html,<script>alert(1)</script>"), null);
    assert.equal(sanitizeExternalUrl("vbscript:msgbox('xss')"), null);
    assert.equal(sanitizeExternalUrl("file:///etc/passwd"), null);
    assert.equal(sanitizeExternalUrl(""), null);
    assert.equal(sanitizeExternalUrl(null), null);
    assert.equal(sanitizeExternalUrl("not a valid url"), null);

    assert.equal(
      sanitizeExternalUrl("https://jobs.example.org/post/123?ref=feed"),
      "https://jobs.example.org/post/123?ref=feed"
    );
    assert.equal(
      sanitizeExternalUrl("http://boards.example.org/item"),
      "http://boards.example.org/item"
    );
  });

  it("sanitizeInternalRedirectPath blocks open redirects, XSS schemes, and /login loops", () => {
    assert.equal(sanitizeInternalRedirectPath("//evil.example/phish"), "/");
    assert.equal(sanitizeInternalRedirectPath("https://evil.example/phish"), "/");
    assert.equal(sanitizeInternalRedirectPath("javascript:alert(1)"), "/");
    assert.equal(sanitizeInternalRedirectPath("/jobs\\..\\admin"), "/");
    assert.equal(sanitizeInternalRedirectPath("/login"), "/");
    assert.equal(sanitizeInternalRedirectPath("/login?next=/jobs"), "/");
    assert.equal(sanitizeInternalRedirectPath("", "/jobs"), "/jobs");
    assert.equal(sanitizeInternalRedirectPath(null, "/jobs"), "/jobs");

    assert.equal(
      sanitizeInternalRedirectPath("/jobs?page=2&disposition=PRIORITY"),
      "/jobs?page=2&disposition=PRIORITY"
    );
  });
});

describe("datetime formatting (Asia/Ho_Chi_Minh)", () => {
  it("converts UTC ISO timestamps to ICT (UTC+7) accurately including day rollover", () => {
    assert.equal(DEFAULT_TIMEZONE, "Asia/Ho_Chi_Minh");
    assert.equal(
      formatUtcToLocal("2026-12-13T00:15:30Z"),
      "2026-12-13 07:15:30 ICT"
    );
    assert.equal(
      formatUtcToLocal("2026-12-13T20:45:00Z"),
      "2026-12-14 03:45:00 ICT"
    );
    assert.equal(
      formatUtcDateShort("2026-12-13T00:15:30Z"),
      "2026-12-13 07:15"
    );
    assert.equal(formatUtcToLocal(null), "—");
    assert.equal(formatUtcToLocal("invalid-iso"), "—");
  });
});

describe("Shadow-mode render guards (OutreachPage & AppShell)", () => {
  const originalWindow = globalThis.window;

  afterEach(() => {
    (globalThis as unknown as { window?: unknown }).window = originalWindow;
    delete (globalThis as unknown as { __TEST_NEXT_PATHNAME__?: string }).__TEST_NEXT_PATHNAME__;
  });

  it("OutreachPage fails closed to SHADOW MODE on render with no Send button", () => {
    const html = renderToStaticMarkup(React.createElement(OutreachPage));

    assert.match(html, /MODE:\s*(<!-- -->)?SHADOW/);
    assert.match(html, /SHADOW MODE ACTIVE/);
    assert.match(html, /GMAIL_MCP_ALLOW_SEND=false/);
    assert.match(html, /No Send action is available in this mode/);
    assert.equal(html.includes("Send via Gmail"), false);
  });

  it("AppShell blocks protected workspace when unauthenticated and isolates /login route", () => {
    (globalThis as unknown as { __TEST_NEXT_PATHNAME__?: string }).__TEST_NEXT_PATHNAME__ =
      "/outreach";
    const protectedHtml = renderToStaticMarkup(
      React.createElement(
        AppShell,
        null,
        React.createElement("div", null, "SENSITIVE_WORKSPACE_CONTENT")
      )
    );
    assert.match(protectedHtml, /Verifying operator session/);
    assert.equal(protectedHtml.includes("SENSITIVE_WORKSPACE_CONTENT"), false);
    assert.equal(protectedHtml.includes("Sign out"), false);

    (globalThis as unknown as { __TEST_NEXT_PATHNAME__?: string }).__TEST_NEXT_PATHNAME__ =
      "/login";
    const loginHtml = renderToStaticMarkup(
      React.createElement(
        AppShell,
        null,
        React.createElement("form", null, "LOGIN_FORM_CONTENT")
      )
    );
    assert.match(loginHtml, /LOGIN_FORM_CONTENT/);
    assert.equal(loginHtml.includes("Sign out"), false);
  });
});

describe("api-client settings normalization and Idempotency-Key attachment", () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;

  beforeEach(() => {
    const storage = createMemoryStorage();
    (globalThis as unknown as { window: { sessionStorage: Storage } }).window = {
      sessionStorage: storage,
    };
    setStoredToken("test-jwt-token-xyz");
    setStoredOperator({ username: "operator", role: "operator" });
  });

  afterEach(() => {
    clearAuthSession();
    globalThis.fetch = originalFetch;
    (globalThis as unknown as { window?: unknown }).window = originalWindow;
  });

  it("normalizes backend settings payloads cleanly and notifies subscribers on patch", async () => {
    const calls: Array<{ url: string; init: RequestInit }> = [];
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), init: init ?? {} });
      if (init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            data: {
              outreach_mode: "approval",
              gmail_mcp_allow_send: true,
              outreach_global_pause: false,
              pauses: {
                discovery_paused: false,
                ai_paused: true,
                outreach_paused: false,
                global_send_pause: false,
              },
              language_preference: "en",
              timezone: "Asia/Ho_Chi_Minh",
            },
            meta: { request_id: "req-patch-1" },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(
        JSON.stringify({
          data: {
            outreach_mode: "shadow",
            gmail_mcp_allow_send: false,
            outreach_global_pause: true,
            discovery_pause: false,
            ai_pause: false,
            language_preference: "vi",
          },
          meta: { request_id: "req-get-1" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    const getRes = await apiClient.settings.get();
    assert.equal(getRes.data.sending_mode, "SHADOW");
    assert.equal(getRes.data.outreach_mode, "shadow");
    assert.equal(getRes.data.effective_send_enabled, false);
    assert.deepEqual(getRes.data.pauses, {
      discovery_paused: false,
      ai_paused: false,
      outreach_paused: true,
      global_send_pause: true,
    });
    assert.equal(getRes.data.preferred_language, "vi");
    assert.equal(getRes.data.timezone, "Asia/Ho_Chi_Minh");

    let notified = 0;
    const unsub = subscribeSettingsChanged(() => {
      notified += 1;
    });
    try {
      const patchRes = await apiClient.settings.patch({
        outreach_mode: "approval",
        reason: "Enable manual approval gate",
      });
      assert.equal(notified, 1);
      assert.equal(patchRes.data.sending_mode, "APPROVAL");
      assert.equal(patchRes.data.effective_send_enabled, true);
      assert.equal(patchRes.data.pauses.ai_paused, true);
    } finally {
      unsub();
    }

    assert.equal(calls.length, 2);
    const patchCall = calls[1];
    assert.ok(patchCall);
    const patchHeaders = patchCall.init.headers as Record<string, string>;
    assert.equal(patchHeaders.Authorization, "Bearer test-jwt-token-xyz");
  });

  it("attaches unique Idempotency-Key headers on scan, reanalyze, sendDraft, and dlq retry", async () => {
    const capturedHeaders: Array<{ url: string; headers: Record<string, string> }> = [];
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      capturedHeaders.push({
        url: String(input),
        headers: (init?.headers ?? {}) as Record<string, string>,
      });
      return new Response(
        JSON.stringify({ data: { ok: true }, meta: { request_id: "req-idemp" } }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    await apiClient.sources.scan("src-1");
    await apiClient.jobs.reanalyze("job-2");
    await apiClient.outreach.sendDraft("draft-3");
    await apiClient.outreach.sendDraft("draft-3");
    await apiClient.dlq.retry("dlq-4");

    assert.equal(capturedHeaders.length, 5);
    const [scanCall, reanalyzeCall, sendCall1, sendCall2, dlqCall] = capturedHeaders;
    assert.ok(scanCall && reanalyzeCall && sendCall1 && sendCall2 && dlqCall);
    assert.match(scanCall.headers["Idempotency-Key"] ?? "", /^scan-[A-Za-z0-9-]+$/);
    assert.match(reanalyzeCall.headers["Idempotency-Key"] ?? "", /^reanalyze-[A-Za-z0-9-]+$/);
    assert.match(sendCall1.headers["Idempotency-Key"] ?? "", /^send-[A-Za-z0-9-]+$/);
    assert.match(sendCall2.headers["Idempotency-Key"] ?? "", /^send-[A-Za-z0-9-]+$/);
    assert.notEqual(
      sendCall1.headers["Idempotency-Key"],
      sendCall2.headers["Idempotency-Key"]
    );
    assert.match(dlqCall.headers["Idempotency-Key"] ?? "", /^dlq-retry-[A-Za-z0-9-]+$/);
  });
});

describe("next.config.ts security headers", () => {
  it("exports strict Content-Security-Policy and framing/MIME security headers", async () => {
    assert.equal(nextConfig.poweredByHeader, false);
    assert.equal(nextConfig.reactStrictMode, true);
    assert.equal(typeof nextConfig.headers, "function");

    const rules = await nextConfig.headers!();
    assert.equal(rules.length, 1);
    const catchAllRule = rules[0];
    assert.ok(catchAllRule);
    assert.equal(catchAllRule.source, "/(.*)");

    const headerMap = new Map(
      catchAllRule.headers.map((entry) => [entry.key, entry.value])
    );

    const csp = headerMap.get("Content-Security-Policy") ?? "";
    const directives = new Set(
      csp
        .split(";")
        .map((part) => part.trim())
        .filter(Boolean)
    );
    assert.equal(directives.has("default-src 'self'"), true);
    assert.equal(directives.has("frame-ancestors 'none'"), true);
    assert.equal(directives.has("object-src 'none'"), true);
    assert.equal(directives.has("base-uri 'self'"), true);
    assert.equal(directives.has("form-action 'self'"), true);

    assert.equal(headerMap.get("X-Frame-Options"), "DENY");
    assert.equal(headerMap.get("X-Content-Type-Options"), "nosniff");
    assert.equal(headerMap.get("Referrer-Policy"), "strict-origin-when-cross-origin");
    assert.equal(
      headerMap.get("Permissions-Policy"),
      "camera=(), microphone=(), geolocation=()"
    );
  });
});

describe("JobDetailPage INITIAL_BATCH and DEEP_ANALYSIS contracts", () => {
  it("renders structured INITIAL_BATCH and DEEP_ANALYSIS fields without JSON.stringify fallback and typechecks cleanly", () => {
    const dashboardRoot = path.resolve("apps/dashboard");
    const pagePath = path.join(dashboardRoot, "src", "app", "jobs", "[id]", "page.tsx");
    const typesPath = path.join(dashboardRoot, "src", "lib", "types.ts");

    const pageSource = fs.readFileSync(pagePath, "utf8");
    const typesSource = fs.readFileSync(typesPath, "utf8");

    // Must never fall back to raw JSON.stringify dump on JobDetailPage
    assert.equal(pageSource.includes("JSON.stringify"), false);

    // Must explicitly branch on DEEP_ANALYSIS and INITIAL_BATCH
    assert.match(pageSource, /analysis_kind\s*===\s*"DEEP_ANALYSIS"/);
    assert.match(pageSource, /analysis_kind\s*===\s*"INITIAL_BATCH"/);

    // Must render structured DEEP_ANALYSIS fields cleanly
    for (const deepField of [
      "deliverables_summary",
      "implementation_scope",
      "skill_gaps",
      "delivery_risks",
      "clarification_questions",
      "recommended_action",
      "proposal_outline",
    ]) {
      assert.equal(
        pageSource.includes(`deepResult.${deepField}`),
        true,
        `Expected JobDetailPage to read deepResult.${deepField}`
      );
      assert.equal(
        typesSource.includes(`${deepField}?:`),
        true,
        `Expected DeepAnalysisResult in types.ts to declare ${deepField}`
      );
    }

    // Must render structured INITIAL_BATCH fields cleanly
    for (const initialField of [
      "demand_type",
      "scope_summary",
      "required_skills",
      "deliverables",
      "capability_matches",
      "risks",
      "missing_information",
    ]) {
      assert.equal(
        pageSource.includes(`initialResult.${initialField}`),
        true,
        `Expected JobDetailPage to read initialResult.${initialField}`
      );
    }

    // Verify JobDetail contract accepts both INITIAL_BATCH and DEEP_ANALYSIS payloads
    const initialPayload: InitialBatchAnalysisResult = {
      demand_type: "ACTIVE",
      required_skills: [
        { name: "FastAPI", importance: "required", evidence_ids: ["ev-1"] },
      ],
      deliverables: ["Webhook receiver", "Automated tests"],
      capability_matches: [
        { capability_id: "cap-1", fit: "strong", reason: "Proven backend skill" },
      ],
      risks: [{ type: "scope_ambiguity", severity: "medium", evidence_ids: ["ev-1"] }],
      missing_information: ["Signing secret rotation cadence"],
      confidence: 0.91,
    };
    const deepPayload: DeepAnalysisResult = {
      schema_version: "deep-analysis-output.v1",
      deliverables_summary: "Async FastAPI webhook handler with audit logging.",
      implementation_scope: "Validate HMAC signatures and persist raw events.",
      skill_gaps: ["Custom ERP payload mapping"],
      delivery_risks: ["Unverified retry backoff headers"],
      clarification_questions: ["Which HMAC header is emitted?"],
      recommended_action: "pursue",
      proposal_outline: "1. Confirm signature spec.\n2. Implement handler.",
      confidence: 0.92,
      evidence_ids: ["ev-1"],
    };
    const sampleDetail: JobDetail = {
      id: "job-1",
      title: "Remote FastAPI Webhook Bridge",
      source_name: "Trusted Board",
      canonical_url: "https://jobs.example.org/post/1",
      description: "Build webhook receiver.",
      demand_type: "ACTIVE",
      remote_status: "REMOTE",
      engagement_type: "FREELANCE",
      budget_status: "KNOWN",
      hiring_status: "OPEN",
      contact_status: "GMAIL_READY",
      lifecycle_status: "CONTACT_READY",
      discovered_at: "2026-12-13T00:00:00Z",
      availability_confidence: 0.9,
      evidences: [],
      analyses: [
        {
          id: "an-initial",
          analysis_kind: "INITIAL_BATCH",
          analysis_version: "v1",
          provider: "gemini",
          model: "gemini-2.5-flash",
          prompt_version: "p1",
          schema_version: "s1",
          confidence: 0.91,
          status: "COMPLETED",
          result_json: initialPayload as Record<string, unknown>,
          created_at: "2026-12-13T00:01:00Z",
        },
        {
          id: "an-deep",
          analysis_kind: "DEEP_ANALYSIS",
          analysis_version: "deep-analysis.v1",
          provider: "gemini",
          model: "gemini-2.5-flash",
          prompt_version: "deep-analysis-prompt.v1",
          schema_version: "deep-analysis-output.v1",
          confidence: 0.92,
          status: "COMPLETED",
          result_json: deepPayload as Record<string, unknown>,
          created_at: "2026-12-13T00:02:00Z",
        },
      ],
      contacts: [],
      notes: [],
    };
    assert.equal(sampleDetail.analyses.length, 2);
    assert.equal(sampleDetail.analyses[0]?.analysis_kind, "INITIAL_BATCH");
    assert.equal(sampleDetail.analyses[1]?.analysis_kind, "DEEP_ANALYSIS");

    // Run TypeScript compiler typecheck over src/app/jobs/[id]/page.tsx
    const require = createRequire(path.join(dashboardRoot, "package.json"));
    const ts = require(path.join(dashboardRoot, "node_modules", "typescript"));
    const tsconfigRaw = ts.readConfigFile(
      path.join(dashboardRoot, "tsconfig.json"),
      ts.sys.readFile
    );
    const parsedConfig = ts.parseJsonConfigFileContent(
      tsconfigRaw.config,
      ts.sys,
      dashboardRoot
    );
    const program = ts.createProgram([pagePath, typesPath], {
      ...parsedConfig.options,
      noEmit: true,
    });
    const diagnostics = ts
      .getPreEmitDiagnostics(program)
      .filter((d: { file?: { fileName: string } }) => {
        const fname = d.file ? path.resolve(d.file.fileName) : "";
        return fname === path.resolve(pagePath) || fname === path.resolve(typesPath);
      });
    assert.equal(
      diagnostics.length,
      0,
      `Expected zero TypeScript diagnostics in JobDetailPage/types, got: ${diagnostics
        .map((d: { messageText: unknown }) => ts.flattenDiagnosticMessageText(d.messageText, "\n"))
        .join("; ")}`
    );
  });
});

describe("Gemini key pool normalization and SettingsPage contracts", () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;

  beforeEach(() => {
    const storage = createMemoryStorage();
    (globalThis as unknown as { window: { sessionStorage: Storage } }).window = {
      sessionStorage: storage,
    };
    setStoredToken("test-jwt-pool-token");
    setStoredOperator({ username: "operator", role: "operator" });
  });

  afterEach(() => {
    clearAuthSession();
    globalThis.fetch = originalFetch;
    (globalThis as unknown as { window?: unknown }).window = originalWindow;
  });

  it("normalizes gemini_rotation_strategy and ai_key_pool (active, cooldown, disabled, unconfigured) without exposing raw keys", async () => {
    const rawLeakedKey = "AIzaSyLeakedRawKeyShouldBeMasked9876";
    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({
          data: {
            outreach_mode: "shadow",
            gmail_mcp_allow_send: false,
            outreach_global_pause: true,
            deep_analysis_daily_quota: 25,
            gemini_rotation_strategy: "ROUND_ROBIN",
            ai_key_pool: [
              {
                slot_id: "gemini#1",
                masked_key: "...1111",
                model: "gemini-2.5-flash",
                status: "active",
                cooldown_remaining_seconds: 0,
                last_error_code: null,
              },
              {
                slot_id: "gemini#2",
                masked_key: rawLeakedKey,
                model: "gemini-2.5-flash",
                status: "cooldown",
                cooldown_remaining_seconds: 24.4,
                last_error_code: "AI_RATE_LIMITED",
              },
              {
                slot_id: "gemini#3",
                masked_key: "...3333",
                model: "gemini-2.5-flash",
                status: "disabled",
                cooldown_remaining_seconds: 86400,
                last_error_code: "AI_KEY_INVALID",
              },
              {
                slot_id: "gemini#4",
                masked_key: "",
                model: "gemini-2.5-flash",
                status: "unconfigured",
                cooldown_remaining_seconds: -5,
                last_error_code: null,
              },
              {
                slot_id: "gemini#5",
                masked_key: "...5555",
                model: "",
                status: "unexpected_unknown_state",
                cooldown_remaining_seconds: "12.6",
                last_error_code: "  ",
              },
            ],
          },
          meta: { request_id: "req-pool-1" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )) as typeof fetch;

    const res = await apiClient.settings.get();
    assert.equal(res.data.gemini_rotation_strategy, "round_robin");
    assert.equal(res.data.deep_analysis_daily_quota, 25);
    assert.equal(res.data.ai_key_pool.length, 5);

    assert.deepEqual(res.data.ai_key_pool[0], {
      slot_id: "gemini#1",
      masked_key: "...1111",
      model: "gemini-2.5-flash",
      status: "active",
      cooldown_remaining_seconds: 0,
      last_error_code: null,
    });

    assert.deepEqual(res.data.ai_key_pool[1], {
      slot_id: "gemini#2",
      masked_key: "AIza...9876",
      model: "gemini-2.5-flash",
      status: "cooldown",
      cooldown_remaining_seconds: 24,
      last_error_code: "AI_RATE_LIMITED",
    });
    assert.equal(JSON.stringify(res.data).includes(rawLeakedKey), false);

    assert.deepEqual(res.data.ai_key_pool[2], {
      slot_id: "gemini#3",
      masked_key: "...3333",
      model: "gemini-2.5-flash",
      status: "disabled",
      cooldown_remaining_seconds: 86400,
      last_error_code: "AI_KEY_INVALID",
    });

    assert.deepEqual(res.data.ai_key_pool[3], {
      slot_id: "gemini#4",
      masked_key: "—",
      model: "gemini-2.5-flash",
      status: "unconfigured",
      cooldown_remaining_seconds: 0,
      last_error_code: null,
    });

    assert.deepEqual(res.data.ai_key_pool[4], {
      slot_id: "gemini#5",
      masked_key: "...5555",
      model: "—",
      status: "unconfigured",
      cooldown_remaining_seconds: 13,
      last_error_code: null,
    });

    // Verify sticky default when pool & strategy are omitted
    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({
          data: {
            outreach_mode: "shadow",
            gmail_mcp_allow_send: false,
            outreach_global_pause: true,
          },
          meta: { request_id: "req-pool-2" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )) as typeof fetch;

    const fallbackRes = await apiClient.settings.get();
    assert.equal(fallbackRes.data.gemini_rotation_strategy, "sticky");
    assert.deepEqual(fallbackRes.data.ai_key_pool, []);
  });

  it("renders SettingsPage cleanly and enforces AI Quota & Key Pool + renderPoolSlotStatusBadge contracts with zero raw keys", () => {
    const ssrHtml = renderToStaticMarkup(React.createElement(SettingsPage));
    assert.match(ssrHtml, /Settings &amp; Operations/);
    assert.match(ssrHtml, /Loading operational settings/);

    const dashboardRoot = path.resolve("apps/dashboard");
    const settingsPagePath = path.join(dashboardRoot, "src", "app", "settings", "page.tsx");
    const apiClientPath = path.join(dashboardRoot, "src", "lib", "api-client.ts");
    const typesPath = path.join(dashboardRoot, "src", "lib", "types.ts");

    const settingsSource = fs.readFileSync(settingsPagePath, "utf8");

    // Must never render raw key fields or raw JSON dumps
    assert.equal(settingsSource.includes("JSON.stringify"), false);
    assert.equal(settingsSource.includes("gemini_api_key"), false);
    assert.equal(settingsSource.includes("gemini_api_keys"), false);

    // Must render AI Quota & Key Pool section with masked key columns and strategy badge
    assert.match(settingsSource, /aria-label="AI Quota and Key Pool"/);
    assert.match(settingsSource, /AI Quota &amp; Key Pool/);
    assert.match(settingsSource, /`Strategy: \$\{strategy\}`/);
    assert.match(settingsSource, /sanitizeText\(slot\.slot_id\)/);
    assert.match(settingsSource, /sanitizeText\(slot\.masked_key \|\| "—"\)/);
    assert.match(settingsSource, /sanitizeText\(slot\.model \|\| "—"\)/);
    assert.match(settingsSource, /renderPoolSlotStatusBadge\(slot\)/);
    assert.match(settingsSource, /sanitizeText\(slot\.last_error_code\)/);

    // Must map all pool slot statuses cleanly in renderPoolSlotStatusBadge
    assert.match(settingsSource, /function renderPoolSlotStatusBadge\(slot: GeminiPoolSlotStatus\)/);
    assert.match(settingsSource, /slot\.status === "active"[\s\S]*?<StatusBadge tone="success"[\s\S]*?>\s*Active\s*<\/StatusBadge>/);
    assert.match(settingsSource, /slot\.status === "cooldown"[\s\S]*?<StatusBadge tone="warning"[\s\S]*?\{`Cooldown \(\$\{remaining\}s\)`\}/);
    assert.match(settingsSource, /slot\.status === "disabled"[\s\S]*?<StatusBadge tone="danger"[\s\S]*?>\s*Disabled\s*<\/StatusBadge>/);
    assert.match(settingsSource, /<StatusBadge tone="neutral"[\s\S]*?>\s*Unconfigured\s*<\/StatusBadge>/);

    // Run TypeScript compiler typecheck over settings/page.tsx, api-client.ts, and types.ts
    const require = createRequire(path.join(dashboardRoot, "package.json"));
    const ts = require(path.join(dashboardRoot, "node_modules", "typescript"));
    const tsconfigRaw = ts.readConfigFile(
      path.join(dashboardRoot, "tsconfig.json"),
      ts.sys.readFile
    );
    const parsedConfig = ts.parseJsonConfigFileContent(
      tsconfigRaw.config,
      ts.sys,
      dashboardRoot
    );
    const program = ts.createProgram([settingsPagePath, apiClientPath, typesPath], {
      ...parsedConfig.options,
      typeRoots: [path.join(dashboardRoot, "node_modules", "@types")],
      noEmit: true,
    });
    const diagnostics = ts
      .getPreEmitDiagnostics(program)
      .filter((d: { file?: { fileName: string } }) => {
        const fname = d.file ? path.resolve(d.file.fileName) : "";
        return (
          fname === path.resolve(settingsPagePath) ||
          fname === path.resolve(apiClientPath) ||
          fname === path.resolve(typesPath)
        );
      });
    assert.equal(
      diagnostics.length,
      0,
      `Expected zero TypeScript diagnostics in SettingsPage/api-client/types, got: ${diagnostics
        .map((d: { messageText: unknown }) => ts.flattenDiagnosticMessageText(d.messageText, "\n"))
        .join("; ")}`
    );
  });
});

describe("v1.1 Project-First Taxonomy & SourcesPage contracts", () => {
  it("verifies JobDetailPage v2 taxonomy fields (engagement_model, duration_bucket, freelance_evidence) and SourcesPage PROJECT_MARKETPLACE/AUTHORIZED_ALERT/compliance notice", () => {
    const sourcesSsrHtml = renderToStaticMarkup(React.createElement(SourcesPage));
    assert.match(sourcesSsrHtml, /Sources Registry/);
    assert.match(sourcesSsrHtml, /Loading sources registry/);

    const dashboardRoot = path.resolve("apps/dashboard");
    const jobDetailPath = path.join(dashboardRoot, "src", "app", "jobs", "[id]", "page.tsx");
    const sourcesPagePath = path.join(dashboardRoot, "src", "app", "sources", "page.tsx");
    const typesPath = path.join(dashboardRoot, "src", "lib", "types.ts");

    const jobDetailSource = fs.readFileSync(jobDetailPath, "utf8");
    const sourcesSource = fs.readFileSync(sourcesPagePath, "utf8");

    for (const v2Field of ["engagement_model", "duration_bucket", "freelance_evidence"]) {
      assert.equal(
        jobDetailSource.includes(v2Field),
        true,
        `Expected JobDetailPage to render v2 field ${v2Field}`
      );
    }

    assert.equal(sourcesSource.includes("PROJECT_MARKETPLACE"), true);
    assert.equal(sourcesSource.includes("AUTHORIZED_ALERT"), true);
    assert.match(sourcesSource, /Compliance &amp; Project-Relevance Rules/);
    assert.match(sourcesSource, /Adding a source does NOT approve it/);
    assert.match(sourcesSource, /RSS or API access does NOT grant permission/);

    const v2JobSample: JobDetail = {
      id: "job-v2-1",
      title: "Fixed-Price FastAPI Project",
      source_name: "freelancermap",
      canonical_url: "https://www.freelancermap.com/projects/1",
      description: "2-week remote fixed-price project with defined deliverables.",
      demand_type: "ACTIVE",
      remote_status: "REMOTE",
      engagement_type: "PROJECT",
      engagement_model: "FREELANCE_PROJECT",
      employment_term: "SHORT_TERM",
      delivery_mode: "REMOTE",
      scope_type: "DEFINED_DELIVERABLES",
      duration_bucket: "SHORT_1_8_WEEKS",
      eligibility_status: "ELIGIBLE",
      eligibility_reason_codes: ["FREELANCE_ELIGIBLE"],
      budget_status: "KNOWN",
      hiring_status: "OPEN",
      contact_status: "PLATFORM_ONLY",
      lifecycle_status: "QUALIFIED",
      discovered_at: "2026-12-15T00:00:00Z",
      availability_confidence: 0.92,
      evidences: [],
      analyses: [
        {
          id: "an-v2",
          analysis_kind: "INITIAL_BATCH",
          analysis_version: "initial-batch.v2",
          provider: "gemini",
          model: "gemini-2.5-flash",
          prompt_version: "initial-batch-prompt.v2",
          schema_version: "job-analysis-output.v2",
          confidence: 0.93,
          status: "COMPLETED",
          result_json: {
            engagement_model: "freelance_project",
            duration_bucket: "short_1_8_weeks",
            freelance_evidence: ["fixed-price project"],
          } satisfies InitialBatchAnalysisResult as Record<string, unknown>,
          created_at: "2026-12-15T00:01:00Z",
        },
      ],
      contacts: [],
      notes: [],
    };
    assert.equal(v2JobSample.engagement_model, "FREELANCE_PROJECT");
    assert.equal(v2JobSample.duration_bucket, "SHORT_1_8_WEEKS");

    const sourceType: SourceType = "PROJECT_MARKETPLACE";
    const accessMethod: AccessMethod = "AUTHORIZED_ALERT";
    const sampleSource: SourceRecord = {
      id: "src-v2-1",
      name: "Workana",
      source_type: sourceType,
      base_url: "https://www.workana.com/en/jobs",
      access_method: accessMethod,
      policy_status: "PENDING_REVIEW",
      enabled: false,
      scan_interval_seconds: 3600,
      health_status: "HEALTHY",
      source_fit_status: "UNKNOWN",
    };
    assert.equal(sampleSource.source_type, "PROJECT_MARKETPLACE");
    assert.equal(sampleSource.access_method, "AUTHORIZED_ALERT");

    const require = createRequire(path.join(dashboardRoot, "package.json"));
    const ts = require(path.join(dashboardRoot, "node_modules", "typescript"));
    const tsconfigRaw = ts.readConfigFile(
      path.join(dashboardRoot, "tsconfig.json"),
      ts.sys.readFile
    );
    const parsedConfig = ts.parseJsonConfigFileContent(
      tsconfigRaw.config,
      ts.sys,
      dashboardRoot
    );
    const program = ts.createProgram([sourcesPagePath, jobDetailPath, typesPath], {
      ...parsedConfig.options,
      typeRoots: [path.join(dashboardRoot, "node_modules", "@types")],
      noEmit: true,
    });
    const diagnostics = ts
      .getPreEmitDiagnostics(program)
      .filter((d: { file?: { fileName: string } }) => {
        const fname = d.file ? path.resolve(d.file.fileName) : "";
        return (
          fname === path.resolve(sourcesPagePath) ||
          fname === path.resolve(jobDetailPath) ||
          fname === path.resolve(typesPath)
        );
      });
    assert.equal(
      diagnostics.length,
      0,
      `Expected zero TypeScript diagnostics in SourcesPage/JobDetailPage/types, got: ${diagnostics
        .map((d: { messageText: unknown }) => ts.flattenDiagnosticMessageText(d.messageText, "\n"))
        .join("; ")}`
    );
  });
});
