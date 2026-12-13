"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  apiClient,
  ApiClientError,
  toBackendOutreachMode,
} from "@/lib/api-client";
import { formatUtcToLocal, getTimezoneAbbreviation } from "@/lib/datetime";
import { sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  DlqItemRecord,
  GeminiPoolSlotStatus,
  SendingMode,
  SystemSettingsSnapshot,
} from "@/lib/types";
import {
  IconAlertTriangle,
  IconCheckCircle,
  IconPauseCircle,
  IconPlayCircle,
  IconRefresh,
  IconShieldLock,
} from "@/components/ui/Icons";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  ConfirmDialog,
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
} from "@/components/ui/StatePanels";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

function dlqTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "RESOLVED") return "success";
  if (upper === "RETRYING") return "info";
  if (upper === "PENDING") return "danger";
  return "neutral";
}

function renderPoolSlotStatusBadge(slot: GeminiPoolSlotStatus) {
  if (slot.status === "active") {
    return (
      <StatusBadge tone="success" icon={<IconCheckCircle size={12} />} mono>
        Active
      </StatusBadge>
    );
  }
  if (slot.status === "cooldown") {
    const remaining = Math.max(0, Math.round(slot.cooldown_remaining_seconds));
    return (
      <StatusBadge tone="warning" icon={<IconPauseCircle size={12} />} mono>
        {`Cooldown (${remaining}s)`}
      </StatusBadge>
    );
  }
  if (slot.status === "disabled") {
    return (
      <StatusBadge tone="danger" icon={<IconAlertTriangle size={12} />} mono>
        Disabled
      </StatusBadge>
    );
  }
  return (
    <StatusBadge tone="neutral" icon={<IconShieldLock size={12} />} mono>
      Unconfigured
    </StatusBadge>
  );
}

type PendingControlChange =
  | { kind: "mode"; targetMode: SendingMode }
  | {
      kind: "pause";
      key: "discovery_pause" | "ai_pause" | "outreach_global_pause";
      label: string;
      nextValue: boolean;
    };

export default function SettingsPage() {
  const operatorTimezone = useOperatorTimezone();
  const [settings, setSettings] = useState<SystemSettingsSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const [banner, setBanner] = useState<{
    tone: "success" | "danger";
    message: string;
  } | null>(null);

  // Quota & preferences form state
  const [deepQuota, setDeepQuota] = useState(20);
  const [rateLimitRpm, setRateLimitRpm] = useState(10);
  const [retentionDays, setRetentionDays] = useState(30);
  const [timezone, setTimezone] = useState("Asia/Ho_Chi_Minh");
  const [language, setLanguage] = useState<"en" | "vi">("en");
  const [quotaReason, setQuotaReason] = useState("");
  const [savingQuotas, setSavingQuotas] = useState(false);
  const [quotaError, setQuotaError] = useState<string | null>(null);

  // Mode / Pause confirmation dialog
  const [pendingChange, setPendingChange] =
    useState<PendingControlChange | null>(null);
  const [controlSubmitting, setControlSubmitting] = useState(false);
  const [controlError, setControlError] = useState<string | null>(null);

  // DLQ state
  const [dlqItems, setDlqItems] = useState<DlqItemRecord[]>([]);
  const [dlqStatusFilter, setDlqStatusFilter] = useState("PENDING");
  const [dlqLoading, setDlqLoading] = useState(true);
  const [dlqError, setDlqError] = useState<string | null>(null);
  const [retryingDlqId, setRetryingDlqId] = useState<string | null>(null);
  const [discardTarget, setDiscardTarget] = useState<DlqItemRecord | null>(null);
  const [discardSubmitting, setDiscardSubmitting] = useState(false);
  const [discardError, setDiscardError] = useState<string | null>(null);

  const syncFormFromSettings = useCallback((snap: SystemSettingsSnapshot) => {
    setDeepQuota(snap.deep_analysis_daily_quota);
    setRateLimitRpm(snap.source_default_rate_limit_rpm);
    setRetentionDays(snap.raw_retention_days);
    setTimezone(snap.timezone || "Asia/Ho_Chi_Minh");
    setLanguage(snap.language_preference === "vi" ? "vi" : "en");
  }, []);

  const loadSettings = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.settings.get();
      setSettings(res.data);
      syncFormFromSettings(res.data);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load system settings." });
      }
    } finally {
      setLoading(false);
    }
  }, [syncFormFromSettings]);

  const loadDlq = useCallback(async () => {
    setDlqLoading(true);
    setDlqError(null);
    try {
      const res = await apiClient.dlq.list({
        status: dlqStatusFilter || undefined,
        page: 1,
        page_size: 25,
      });
      setDlqItems(Array.isArray(res.data) ? res.data : []);
    } catch (err) {
      setDlqError(
        err instanceof ApiClientError ? err.message : "Failed to load DLQ items."
      );
    } finally {
      setDlqLoading(false);
    }
  }, [dlqStatusFilter]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    void loadDlq();
  }, [loadDlq]);

  async function handleConfirmControlChange(reason: string) {
    if (!pendingChange) return;
    setControlSubmitting(true);
    setControlError(null);
    try {
      if (pendingChange.kind === "mode") {
        const res = await apiClient.settings.patch({
          outreach_mode: toBackendOutreachMode(pendingChange.targetMode),
          confirm_high_risk: pendingChange.targetMode === "CONTROLLED_AUTO",
          reason,
        });
        setSettings(res.data);
        setBanner({
          tone: "success",
          message: `Sending mode switched to ${res.data.sending_mode}.`,
        });
      } else {
        const res = await apiClient.settings.patch({
          [pendingChange.key]: pendingChange.nextValue,
          reason,
        });
        setSettings(res.data);
        setBanner({
          tone: "success",
          message: `${pendingChange.label} set to ${
            pendingChange.nextValue ? "PAUSED" : "ACTIVE"
          }.`,
        });
      }
      setPendingChange(null);
    } catch (err) {
      setControlError(
        err instanceof ApiClientError
          ? err.message
          : "Settings update rejected by policy gate."
      );
    } finally {
      setControlSubmitting(false);
    }
  }

  async function handleSaveQuotas(e: React.FormEvent) {
    e.preventDefault();
    setQuotaError(null);
    if (quotaReason.trim().length < 3) {
      setQuotaError("Enter an audit reason (min 3 characters).");
      return;
    }
    setSavingQuotas(true);
    try {
      const res = await apiClient.settings.patch({
        deep_analysis_daily_quota: Number(deepQuota),
        source_default_rate_limit_rpm: Number(rateLimitRpm),
        raw_retention_days: Number(retentionDays),
        timezone: timezone.trim(),
        language_preference: language,
        reason: quotaReason.trim(),
      });
      setSettings(res.data);
      syncFormFromSettings(res.data);
      setQuotaReason("");
      setBanner({
        tone: "success",
        message: "Quotas, rate limits, and retention settings saved.",
      });
    } catch (err) {
      setQuotaError(
        err instanceof ApiClientError ? err.message : "Failed to save settings."
      );
    } finally {
      setSavingQuotas(false);
    }
  }

  async function handleRetryDlq(item: DlqItemRecord) {
    setRetryingDlqId(item.id);
    setBanner(null);
    try {
      await apiClient.dlq.retry(item.id, {
        reason: "Operator manual retry from Settings & Ops S10",
      });
      await loadDlq();
      setBanner({
        tone: "success",
        message: `DLQ task "${sanitizeText(item.task_name)}" requeued.`,
      });
    } catch (err) {
      setBanner({
        tone: "danger",
        message:
          err instanceof ApiClientError ? err.message : "Failed to retry DLQ item.",
      });
    } finally {
      setRetryingDlqId(null);
    }
  }

  async function handleConfirmDiscardDlq(reason: string) {
    if (!discardTarget) return;
    setDiscardSubmitting(true);
    setDiscardError(null);
    try {
      await apiClient.dlq.discard(discardTarget.id, { reason });
      setDiscardTarget(null);
      await loadDlq();
      setBanner({
        tone: "success",
        message: "DLQ item discarded and recorded in audit_events.",
      });
    } catch (err) {
      setDiscardError(
        err instanceof ApiClientError ? err.message : "Failed to discard DLQ item."
      );
    } finally {
      setDiscardSubmitting(false);
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="Settings & Operations"
        description="Privileged sending mode controls, independent subsystem pause switches, quotas, retention, and Dead-Letter Queue triage."
        badge={
          <StatusBadge tone="primary" mono>
            S10 · Privileged Controls
          </StatusBadge>
        }
        actions={
          <button
            type="button"
            onClick={() => {
              void loadSettings();
              void loadDlq();
            }}
            disabled={loading || dlqLoading}
            className="btn btn-secondary"
          >
            <IconRefresh
              size={14}
              className={loading || dlqLoading ? "animate-spin" : ""}
            />
            <span>Refresh</span>
          </button>
        }
      />

      {banner ? (
        <div
          role="status"
          className={`panel flex items-center justify-between gap-2 px-4 py-2.5 text-sm ${
            banner.tone === "success"
              ? "border-success/30 bg-success-soft/40 text-success"
              : "border-danger/30 bg-danger-soft/40 text-danger"
          }`}
        >
          <div className="flex items-center gap-2">
            {banner.tone === "success" ? (
              <IconCheckCircle size={16} />
            ) : (
              <IconAlertTriangle size={16} />
            )}
            <span>{sanitizeText(banner.message)}</span>
          </div>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="btn btn-ghost btn-sm"
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {error ? (
        <ErrorBanner
          title="Settings unavailable"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadSettings()}
        />
      ) : null}

      {loading && !settings ? (
        <LoadingSkeleton rows={5} label="Loading operational settings…" />
      ) : null}

      {settings ? (
        <div className="grid gap-5 lg:grid-cols-12">
          {/* Sending Mode Selector */}
          <section
            aria-label="Outreach sending mode"
            className="panel p-4 lg:col-span-6"
          >
            <div className="flex items-center justify-between border-b border-border pb-3">
              <div>
                <h2 className="t-h3">Outreach Sending Mode</h2>
                <p className="t-small">
                  Environment flag{" "}
                  <code className="t-mono">GMAIL_MCP_ALLOW_SEND</code>:{" "}
                  <strong>{String(settings.gmail_mcp_allow_send)}</strong>
                </p>
              </div>
              <StatusBadge
                tone={
                  settings.sending_mode === "SHADOW"
                    ? "info"
                    : settings.sending_mode === "APPROVAL"
                    ? "warning"
                    : "success"
                }
                icon={<IconShieldLock size={12} />}
                mono
              >
                {sanitizeText(settings.sending_mode)}
              </StatusBadge>
            </div>

            {!settings.gmail_mcp_allow_send ? (
              <div className="mt-3 rounded-sm border border-info/30 bg-info-soft/40 p-3 text-xs text-ink">
                <strong>Environment Gate Locked:</strong>{" "}
                <code className="t-mono">GMAIL_MCP_ALLOW_SEND=false</code> on
                the backend prevents switching out of Shadow Mode until the VPS
                environment enables sending.
              </div>
            ) : null}

            <div className="mt-3 space-y-2.5">
              {(
                [
                  {
                    mode: "SHADOW" as SendingMode,
                    title: "Shadow Mode (Default)",
                    desc: "Generates drafts and logs policy gates; outbound Gmail send is strictly blocked.",
                  },
                  {
                    mode: "APPROVAL" as SendingMode,
                    title: "Approval Mode",
                    desc: "Requires explicit operator approval per immutable draft version before sending.",
                  },
                  {
                    mode: "CONTROLLED_AUTO" as SendingMode,
                    title: "Controlled Auto Mode (Gate D)",
                    desc: "Auto-sends only when all 13 policy gates, caps, and legal rules pass.",
                  },
                ] as const
              ).map((opt) => {
                const isActive = settings.sending_mode === opt.mode;
                const blockedByEnv =
                  opt.mode !== "SHADOW" && !settings.gmail_mcp_allow_send;
                return (
                  <div
                    key={opt.mode}
                    className={`flex flex-wrap items-center justify-between gap-3 rounded-sm border p-3 ${
                      isActive
                        ? "border-primary bg-primary-soft/30"
                        : "border-border bg-bg"
                    }`}
                  >
                    <div className="max-w-md">
                      <p className="text-sm font-semibold text-ink">
                        {opt.title}
                      </p>
                      <p className="t-small">{opt.desc}</p>
                    </div>
                    <button
                      type="button"
                      disabled={isActive || blockedByEnv}
                      onClick={() =>
                        setPendingChange({ kind: "mode", targetMode: opt.mode })
                      }
                      className={`btn btn-sm w-28 ${
                        isActive ? "btn-primary" : "btn-secondary"
                      }`}
                    >
                      {isActive ? "Active" : "Select"}
                    </button>
                  </div>
                );
              })}
            </div>
          </section>

          {/* Independent Global Pause Switches */}
          <section
            aria-label="Independent subsystem pause switches"
            className="panel p-4 lg:col-span-6"
          >
            <div className="border-b border-border pb-3">
              <h2 className="t-h3">Independent Global Pause Switches</h2>
              <p className="t-small">
                Halt discovery, AI batching, or outbound email independently
                with audited reasons.
              </p>
            </div>

            <div className="mt-3 space-y-2.5">
              {[
                {
                  key: "discovery_pause" as const,
                  label: "Discovery Pause",
                  desc: "Stops scheduled source adapters from polling external feeds.",
                  paused: settings.discovery_pause,
                },
                {
                  key: "ai_pause" as const,
                  label: "AI Analysis Pause",
                  desc: "Stops Gemini batch extraction and deep analysis workers.",
                  paused: settings.ai_pause,
                },
                {
                  key: "outreach_global_pause" as const,
                  label: "Outreach Global Send Pause",
                  desc: "Master kill switch halting all outbound Gmail sends and follow-ups.",
                  paused: settings.outreach_global_pause,
                },
              ].map((sw) => (
                <div
                  key={sw.key}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-sm border border-border bg-bg p-3"
                >
                  <div className="max-w-md">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-semibold text-ink">
                        {sw.label}
                      </span>
                      <StatusBadge
                        tone={sw.paused ? "warning" : "success"}
                        icon={
                          sw.paused ? (
                            <IconPauseCircle size={12} />
                          ) : (
                            <IconPlayCircle size={12} />
                          )
                        }
                        mono
                      >
                        {sw.paused ? "PAUSED" : "ACTIVE"}
                      </StatusBadge>
                    </div>
                    <p className="t-small mt-0.5">{sw.desc}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() =>
                      setPendingChange({
                        kind: "pause",
                        key: sw.key,
                        label: sw.label,
                        nextValue: !sw.paused,
                      })
                    }
                    className="btn btn-secondary btn-sm w-28"
                  >
                    {sw.paused ? "Unpause" : "Pause"}
                  </button>
                </div>
              ))}
            </div>
          </section>

          {/* Quotas, Rate Limits & Retention */}
          <form
            onSubmit={(e) => void handleSaveQuotas(e)}
            className="panel space-y-3 p-4 lg:col-span-12"
            aria-label="Quotas, rate limits, and retention settings"
          >
            <div className="border-b border-border pb-3">
              <h2 className="t-h3">
                Quotas, Rate Limits, Preferences & Retention
              </h2>
              <p className="t-small">
                All modifications write before/after snapshots to{" "}
                <code className="t-mono">audit_events</code>.
              </p>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
              <div>
                <label htmlFor="set-quota" className="t-caption mb-1 block">
                  Deep Analysis Daily Quota
                </label>
                <input
                  id="set-quota"
                  type="number"
                  min={0}
                  max={500}
                  value={deepQuota}
                  onChange={(e) => setDeepQuota(Number(e.target.value))}
                  className="input-field t-mono"
                />
              </div>

              <div>
                <label htmlFor="set-rpm" className="t-caption mb-1 block">
                  Default Source RPM
                </label>
                <input
                  id="set-rpm"
                  type="number"
                  min={1}
                  max={600}
                  value={rateLimitRpm}
                  onChange={(e) => setRateLimitRpm(Number(e.target.value))}
                  className="input-field t-mono"
                />
              </div>

              <div>
                <label htmlFor="set-retention" className="t-caption mb-1 block">
                  Raw Retention (days)
                </label>
                <input
                  id="set-retention"
                  type="number"
                  min={1}
                  max={365}
                  value={retentionDays}
                  onChange={(e) => setRetentionDays(Number(e.target.value))}
                  className="input-field t-mono"
                />
              </div>

              <div>
                <label htmlFor="set-lang" className="t-caption mb-1 block">
                  Draft / UI Language
                </label>
                <select
                  id="set-lang"
                  value={language}
                  onChange={(e) =>
                    setLanguage(e.target.value as "en" | "vi")
                  }
                  className="input-field"
                >
                  <option value="en">English (en)</option>
                  <option value="vi">Tiếng Việt (vi)</option>
                </select>
              </div>

              <div>
                <label htmlFor="set-tz" className="t-caption mb-1 block">
                  Operator Timezone
                </label>
                <input
                  id="set-tz"
                  type="text"
                  value={timezone}
                  onChange={(e) => setTimezone(e.target.value)}
                  className="input-field t-mono"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-end justify-between gap-3 pt-1">
              <div className="min-w-[260px] flex-1">
                <label htmlFor="set-reason" className="t-caption mb-1 block">
                  Audit Reason (required)
                </label>
                <input
                  id="set-reason"
                  type="text"
                  required
                  value={quotaReason}
                  onChange={(e) => setQuotaReason(e.target.value)}
                  placeholder="Reason for adjusting quotas or retention…"
                  className="input-field"
                />
              </div>
              <button
                type="submit"
                disabled={savingQuotas}
                className="btn btn-primary w-40"
              >
                {savingQuotas ? "Saving…" : "Save Settings"}
              </button>
            </div>

            {quotaError ? (
              <p role="alert" className="text-xs text-danger">
                {sanitizeText(quotaError)}
              </p>
            ) : null}
          </form>

          {/* AI Quota & Key Pool (Read-only) */}
          <section
            aria-label="AI Quota and Key Pool"
            className="panel p-4 lg:col-span-12"
          >
            {(() => {
              const pool = settings.ai_key_pool ?? [];
              const activeCount = pool.filter(
                (slot) => slot.status === "active"
              ).length;
              const configuredCount = pool.filter(
                (slot) => slot.status !== "unconfigured"
              ).length;
              const strategy = sanitizeText(
                settings.gemini_rotation_strategy || "sticky"
              );

              return (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3">
                    <div>
                      <h2 className="t-h3">AI Quota &amp; Key Pool</h2>
                      <p className="t-small">
                        Read-only Gemini API key rotation pool and quota cooldown
                        status. Secrets remain masked server-side.
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusBadge tone="info" mono>
                        {`Strategy: ${strategy}`}
                      </StatusBadge>
                      <StatusBadge tone="neutral" mono>
                        {`Daily quota: ${settings.deep_analysis_daily_quota}`}
                      </StatusBadge>
                      <StatusBadge
                        tone={activeCount > 0 ? "success" : "neutral"}
                        icon={
                          activeCount > 0 ? (
                            <IconCheckCircle size={12} />
                          ) : (
                            <IconShieldLock size={12} />
                          )
                        }
                        mono
                      >
                        {configuredCount > 0
                          ? `${activeCount}/${configuredCount} active`
                          : "0 keys configured"}
                      </StatusBadge>
                    </div>
                  </div>

                  {pool.length === 0 ? (
                    <div className="mt-3">
                      <EmptyState
                        title="No Gemini API keys configured"
                        description="No Gemini key pool slots are configured on the backend. Add GEMINI_API_KEYS (or GEMINI_API_KEY) in the server environment to enable AI job analysis."
                      />
                    </div>
                  ) : (
                    <>
                      {configuredCount === 0 ? (
                        <div className="mt-3 rounded-sm border border-info/30 bg-info-soft/40 p-3 text-xs text-ink">
                          <strong>No Gemini Keys Set:</strong> Pool slots are
                          currently unconfigured. Configure Gemini API keys in
                          the backend environment to activate AI workers.
                        </div>
                      ) : null}

                      <div className="mt-3 overflow-x-auto">
                        <table className="w-full min-w-[680px] border-collapse text-left text-xs">
                          <thead>
                            <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                              <th className="px-3 py-2 font-medium">Slot</th>
                              <th className="px-3 py-2 font-medium">
                                Masked Key
                              </th>
                              <th className="px-3 py-2 font-medium">Model</th>
                              <th className="px-2.5 py-2 font-medium">
                                Status
                              </th>
                              <th className="px-3 py-2 font-medium">
                                Last Error
                              </th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-border">
                            {pool.map((slot) => (
                              <tr key={slot.slot_id} className="align-middle">
                                <td className="t-mono px-3 py-2.5 font-semibold text-ink">
                                  {sanitizeText(slot.slot_id)}
                                </td>
                                <td className="t-mono px-3 py-2.5 text-ink">
                                  {sanitizeText(slot.masked_key || "—")}
                                </td>
                                <td className="t-mono px-3 py-2.5 text-muted">
                                  {sanitizeText(slot.model || "—")}
                                </td>
                                <td className="px-2.5 py-2.5">
                                  {renderPoolSlotStatusBadge(slot)}
                                </td>
                                <td className="px-3 py-2.5">
                                  {slot.last_error_code ? (
                                    <code className="t-mono rounded-sm bg-danger-soft px-1.5 py-0.5 text-[11px] text-danger">
                                      {sanitizeText(slot.last_error_code)}
                                    </code>
                                  ) : (
                                    <span className="t-mono text-muted">—</span>
                                  )}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </>
                  )}
                </>
              );
            })()}
          </section>
        </div>
      ) : null}

      {/* Dead-Letter Queue (DLQ) Panel */}
      <section aria-label="Dead-letter queue triage" className="panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3">
          <div>
            <h2 className="t-h3">Dead-Letter Queue (DLQ)</h2>
            <p className="t-small">
              Exhausted AI or worker tasks. Retry uses an idempotency key;
              Discard requires an explicit audit reason.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <select
              aria-label="Filter DLQ status"
              value={dlqStatusFilter}
              onChange={(e) => setDlqStatusFilter(e.target.value)}
              className="input-field h-9 w-auto py-1 text-xs"
            >
              <option value="">All statuses</option>
              <option value="PENDING">PENDING</option>
              <option value="RETRYING">RETRYING</option>
              <option value="RESOLVED">RESOLVED</option>
              <option value="DISCARDED">DISCARDED</option>
            </select>
          </div>
        </div>

        {dlqError ? (
          <div className="mt-3">
            <ErrorBanner
              title="DLQ load error"
              message={dlqError}
              onRetry={() => void loadDlq()}
            />
          </div>
        ) : null}

        {dlqLoading && dlqItems.length === 0 ? (
          <div className="mt-3">
            <LoadingSkeleton rows={4} label="Loading DLQ items…" />
          </div>
        ) : dlqItems.length === 0 ? (
          <div className="mt-3">
            <EmptyState
              title="No DLQ items in this state"
              description="Failed background tasks that exhaust bounded retries appear here for manual retry or discard."
            />
          </div>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full min-w-[880px] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                  <th className="px-3 py-2 font-medium">Task / Queue</th>
                  <th className="px-3 py-2 font-medium">Entity</th>
                  <th className="px-3 py-2 font-medium">Error</th>
                  <th className="px-2.5 py-2 text-right font-medium">
                    Retries
                  </th>
                  <th className="px-2.5 py-2 font-medium">Status</th>
                  <th className="px-3 py-2 font-medium">
                    Created ({getTimezoneAbbreviation(settings?.timezone || operatorTimezone)})
                  </th>
                  <th className="px-3 py-2 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {dlqItems.map((item) => (
                  <tr key={item.id} className="align-top">
                    <td className="px-3 py-2.5">
                      <div className="t-mono font-semibold text-ink">
                        {sanitizeText(item.task_name)}
                      </div>
                      <div className="t-mono text-[11px] text-muted">
                        {sanitizeText(item.queue_name)}
                      </div>
                    </td>
                    <td className="t-mono px-3 py-2.5 text-ink">
                      {sanitizeText(item.entity_type || "—")}:{" "}
                      {sanitizeText(item.entity_id || "—")}
                    </td>
                    <td className="max-w-[300px] px-3 py-2.5">
                      {item.error_code ? (
                        <code className="t-mono mr-1.5 rounded-sm bg-danger-soft px-1.5 py-0.5 text-[11px] text-danger">
                          {sanitizeText(item.error_code)}
                        </code>
                      ) : null}
                      <span className="text-ink">
                        {sanitizeText(item.error_message || "—")}
                      </span>
                    </td>
                    <td className="t-mono px-2.5 py-2.5 text-right text-ink">
                      {item.retry_count}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <StatusBadge tone={dlqTone(item.status)} mono>
                        {sanitizeText(item.status)}
                      </StatusBadge>
                    </td>
                    <td className="t-mono px-3 py-2.5 text-muted">
                      {formatUtcToLocal(
                        item.created_at,
                        settings?.timezone || operatorTimezone
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      {item.status === "PENDING" ? (
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={retryingDlqId === item.id}
                            onClick={() => void handleRetryDlq(item)}
                            className="btn btn-secondary btn-sm w-20"
                          >
                            {retryingDlqId === item.id ? "Queuing…" : "Retry"}
                          </button>
                          <button
                            type="button"
                            onClick={() => setDiscardTarget(item)}
                            className="btn btn-ghost btn-sm text-danger"
                          >
                            Discard
                          </button>
                        </div>
                      ) : (
                        <span className="text-muted">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Confirm Mode / Pause Switch Dialog */}
      <ConfirmDialog
        open={pendingChange !== null}
        title={
          pendingChange?.kind === "mode"
            ? `Switch Sending Mode to ${pendingChange.targetMode}`
            : pendingChange
            ? `${pendingChange.nextValue ? "Pause" : "Unpause"} ${pendingChange.label}`
            : ""
        }
        description={
          pendingChange?.kind === "mode"
            ? "Changing the global sending mode affects all outreach queues and is permanently logged to audit_events."
            : "Changing a subsystem pause switch immediately affects background workers and is audited."
        }
        confirmLabel="Confirm Change"
        confirmTone={
          pendingChange?.kind === "mode" &&
          pendingChange.targetMode === "CONTROLLED_AUTO"
            ? "danger"
            : "primary"
        }
        requireReason
        requireAcknowledgeLabel={
          pendingChange?.kind === "mode" &&
          pendingChange.targetMode === "CONTROLLED_AUTO"
            ? "I confirm Gate D legal/jurisdiction review and pilot limits are approved for Controlled Auto Mode."
            : undefined
        }
        isSubmitting={controlSubmitting}
        error={controlError}
        onCancel={() => {
          setPendingChange(null);
          setControlError(null);
        }}
        onConfirm={(reason) => void handleConfirmControlChange(reason)}
      />

      {/* Confirm DLQ Discard Dialog */}
      <ConfirmDialog
        open={discardTarget !== null}
        title="Discard DLQ Task"
        description={`Discarding "${sanitizeText(
          discardTarget?.task_name || ""
        )}" marks it DISCARDED without retrying.`}
        confirmLabel="Discard Item"
        confirmTone="danger"
        requireReason
        isSubmitting={discardSubmitting}
        error={discardError}
        onCancel={() => {
          setDiscardTarget(null);
          setDiscardError(null);
        }}
        onConfirm={(reason) => void handleConfirmDiscardDlq(reason)}
      />
    </div>
  );
}
