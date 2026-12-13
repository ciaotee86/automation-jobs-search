"use client";

import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { formatRelativeAge, formatUtcToLocal } from "@/lib/datetime";
import { sanitizeExternalUrl, sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  AccessMethod,
  SourceHealthItem,
  SourceRecord,
  SourceRunRecord,
  SourceType,
} from "@/lib/types";
import {
  IconAlertTriangle,
  IconCheckCircle,
  IconExternalLink,
  IconPauseCircle,
  IconPlayCircle,
  IconPlus,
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

function policyTone(status: string): BadgeTone {
  if (status === "APPROVED") return "success";
  if (status === "BLOCKED") return "danger";
  return "warning";
}

function healthTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "HEALTHY") return "success";
  if (upper === "FAILED") return "danger";
  if (upper === "PAUSED" || upper === "DEGRADED") return "warning";
  return "neutral";
}

function runStatusTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "SUCCESS") return "success";
  if (upper === "PARTIAL_SUCCESS") return "warning";
  if (upper === "FAILED") return "danger";
  return "info";
}

function formatRatePct(val: number | null | undefined): string {
  return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(1)}%` : "—";
}

export default function SourcesPage() {
  const operatorTimezone = useOperatorTimezone();
  const [sources, setSources] = useState<SourceRecord[]>([]);
  const [healthBySourceId, setHealthBySourceId] = useState<
    Record<string, SourceHealthItem>
  >({});
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [runs, setRuns] = useState<SourceRunRecord[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const [actionBanner, setActionBanner] = useState<{
    tone: "success" | "danger";
    message: string;
  } | null>(null);

  // Add Source Drawer/Form state
  const [showAddForm, setShowAddForm] = useState(false);
  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState<SourceType>("JOB_BOARD");
  const [newUrl, setNewUrl] = useState("");
  const [newMethod, setNewMethod] = useState<AccessMethod>("RSS");
  const [newInterval, setNewInterval] = useState(3600);
  const [newRateLimit, setNewRateLimit] = useState(10);
  const [newEvidenceUrl, setNewEvidenceUrl] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Approve Source Form state
  const [showApproveForm, setShowApproveForm] = useState(false);
  const [approveEvidenceUrl, setApproveEvidenceUrl] = useState("");
  const [approveReason, setApproveReason] = useState("");
  const [approveEnableNow, setApproveEnableNow] = useState(false);
  const [approving, setApproving] = useState(false);
  const [approveError, setApproveError] = useState<string | null>(null);

  // Busy flags
  const [mutatingSourceId, setMutatingSourceId] = useState<string | null>(null);

  // Block & Review Due confirmation dialogs
  const [blockTarget, setBlockTarget] = useState<SourceRecord | null>(null);
  const [blockSubmitting, setBlockSubmitting] = useState(false);
  const [blockError, setBlockError] = useState<string | null>(null);

  const [reviewDueTarget, setReviewDueTarget] = useState<SourceRecord | null>(
    null
  );
  const [reviewDueSubmitting, setReviewDueSubmitting] = useState(false);
  const [reviewDueError, setReviewDueError] = useState<string | null>(null);

  const loadSources = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [res, healthRes] = await Promise.all([
        apiClient.sources.list({ page: 1, page_size: 100 }),
        apiClient.dashboard.sourceHealth("7d").catch(() => null),
      ]);
      const rows = Array.isArray(res.data) ? res.data : [];
      setSources(rows);
      if (healthRes && Array.isArray(healthRes.data)) {
        const nextMap: Record<string, SourceHealthItem> = {};
        for (const item of healthRes.data) {
          nextMap[item.source_id] = item;
        }
        setHealthBySourceId(nextMap);
      }
      setSelectedId((prev) =>
        prev && rows.some((r) => r.id === prev) ? prev : rows[0]?.id ?? null
      );
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load source registry." });
      }
    } finally {
      setLoading(false);
    }
  }, []);

  const loadRuns = useCallback(async (sourceId: string) => {
    setRunsLoading(true);
    setRunsError(null);
    try {
      const res = await apiClient.sources.runs(sourceId, {
        page: 1,
        page_size: 15,
      });
      setRuns(Array.isArray(res.data) ? res.data : []);
    } catch (err) {
      setRunsError(
        err instanceof ApiClientError ? err.message : "Failed to load scan runs."
      );
    } finally {
      setRunsLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSources();
  }, [loadSources]);

  useEffect(() => {
    if (selectedId) {
      void loadRuns(selectedId);
    } else {
      setRuns([]);
    }
  }, [selectedId, loadRuns]);

  const selectedSource = sources.find((s) => s.id === selectedId) ?? null;

  async function handleCreateSource(e: React.FormEvent) {
    e.preventDefault();
    setCreateError(null);
    if (!newName.trim() || !newUrl.trim()) {
      setCreateError("Source name and base URL are required.");
      return;
    }
    setCreating(true);
    try {
      const res = await apiClient.sources.create({
        name: newName.trim(),
        source_type: newType,
        base_url: newUrl.trim(),
        access_method: newMethod,
        scan_interval_seconds: Math.max(60, Number(newInterval) || 3600),
        rate_limit_rpm: Math.max(1, Number(newRateLimit) || 10),
        policy_evidence_url: newEvidenceUrl.trim() || undefined,
      });
      setShowAddForm(false);
      setNewName("");
      setNewUrl("");
      setNewEvidenceUrl("");
      setSelectedId(res.data.id);
      await loadSources();
      setActionBanner({
        tone: "success",
        message: `Source "${sanitizeText(res.data.name)}" created in PENDING_REVIEW.`,
      });
    } catch (err) {
      setCreateError(
        err instanceof ApiClientError ? err.message : "Failed to create source."
      );
    } finally {
      setCreating(false);
    }
  }

  async function handleApproveSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSource) return;
    if (!sanitizeExternalUrl(approveEvidenceUrl)) {
      setApproveError("Provide a valid http:// or https:// policy evidence URL.");
      return;
    }
    if (approveReason.trim().length < 3) {
      setApproveError("Enter an audit reason of at least 3 characters.");
      return;
    }
    setApproving(true);
    setApproveError(null);
    try {
      await apiClient.sources.approve(selectedSource.id, {
        policy_evidence_url: approveEvidenceUrl.trim(),
        reason: approveReason.trim(),
        enable: approveEnableNow,
      });
      setShowApproveForm(false);
      setApproveEvidenceUrl("");
      setApproveReason("");
      await loadSources();
      setActionBanner({
        tone: "success",
        message: `Source "${sanitizeText(selectedSource.name)}" approved.`,
      });
    } catch (err) {
      setApproveError(
        err instanceof ApiClientError ? err.message : "Approval failed."
      );
    } finally {
      setApproving(false);
    }
  }

  async function handleToggleEnable(source: SourceRecord) {
    if (source.policy_status !== "APPROVED") {
      setActionBanner({
        tone: "danger",
        message:
          "Policy gate: a source cannot be enabled unless policy_status is APPROVED.",
      });
      return;
    }
    setMutatingSourceId(source.id);
    setActionBanner(null);
    try {
      if (source.enabled) {
        await apiClient.sources.pause(source.id, {
          reason: "Operator paused source from Sources Registry S07",
        });
      } else {
        await apiClient.sources.update(source.id, { enabled: true });
      }
      await loadSources();
      setActionBanner({
        tone: "success",
        message: `Source "${sanitizeText(source.name)}" ${
          source.enabled ? "paused" : "enabled"
        }.`,
      });
    } catch (err) {
      setActionBanner({
        tone: "danger",
        message:
          err instanceof ApiClientError ? err.message : "Failed to update source state.",
      });
    } finally {
      setMutatingSourceId(null);
    }
  }

  async function handleManualScan(source: SourceRecord) {
    if (source.policy_status !== "APPROVED") {
      setActionBanner({
        tone: "danger",
        message: "Cannot scan a source whose policy_status is not APPROVED.",
      });
      return;
    }
    setMutatingSourceId(source.id);
    setActionBanner(null);
    try {
      const runRes = await apiClient.sources.scan(source.id);
      await Promise.all([loadSources(), loadRuns(source.id)]);
      setActionBanner({
        tone: "success",
        message: `Manual scan ${sanitizeText(runRes.data.status)} for "${sanitizeText(source.name)}" (seen: ${runRes.data.records_seen}, created: ${runRes.data.records_created}).`,
      });
    } catch (err) {
      setActionBanner({
        tone: "danger",
        message:
          err instanceof ApiClientError ? err.message : "Failed to enqueue manual scan.",
      });
    } finally {
      setMutatingSourceId(null);
    }
  }

  async function handleConfirmBlock(reason: string) {
    if (!blockTarget) return;
    setBlockSubmitting(true);
    setBlockError(null);
    try {
      await apiClient.sources.block(blockTarget.id, { reason });
      const blockedName = blockTarget.name;
      setBlockTarget(null);
      await loadSources();
      setActionBanner({
        tone: "success",
        message: `Source "${sanitizeText(blockedName)}" marked BLOCKED and disabled.`,
      });
    } catch (err) {
      setBlockError(
        err instanceof ApiClientError ? err.message : "Failed to block source."
      );
    } finally {
      setBlockSubmitting(false);
    }
  }

  async function handleConfirmReviewDue(reason: string) {
    if (!reviewDueTarget) return;
    setReviewDueSubmitting(true);
    setReviewDueError(null);
    try {
      await apiClient.sources.reviewDue(reviewDueTarget.id, { reason });
      const targetName = reviewDueTarget.name;
      setReviewDueTarget(null);
      await loadSources();
      setActionBanner({
        tone: "success",
        message: `Source "${sanitizeText(targetName)}" marked REVIEW_DUE and paused until re-approved.`,
      });
    } catch (err) {
      setReviewDueError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to mark source review due."
      );
    } finally {
      setReviewDueSubmitting(false);
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="Sources Registry"
        description="Policy review gates, compliance evidence, adaptive scan cadence, and source run error telemetry."
        badge={
          <StatusBadge tone="primary" mono>
            S07 · Policy Enforced
          </StatusBadge>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setShowAddForm((v) => !v)}
              className="btn btn-primary"
            >
              <IconPlus size={14} />
              <span>Add Source</span>
            </button>
            <button
              type="button"
              onClick={() => void loadSources()}
              disabled={loading}
              className="btn btn-secondary"
            >
              <IconRefresh
                size={14}
                className={loading ? "animate-spin" : ""}
              />
              <span>Refresh</span>
            </button>
          </div>
        }
      />

      {actionBanner ? (
        <div
          role="status"
          className={`panel flex items-center justify-between gap-2 px-4 py-2.5 text-sm ${
            actionBanner.tone === "success"
              ? "border-success/30 bg-success-soft/40 text-success"
              : "border-danger/30 bg-danger-soft/40 text-danger"
          }`}
        >
          <div className="flex items-center gap-2">
            {actionBanner.tone === "success" ? (
              <IconCheckCircle size={16} />
            ) : (
              <IconAlertTriangle size={16} />
            )}
            <span>{sanitizeText(actionBanner.message)}</span>
          </div>
          <button
            type="button"
            onClick={() => setActionBanner(null)}
            className="btn btn-ghost btn-sm"
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {showAddForm ? (
        <form
          onSubmit={(e) => void handleCreateSource(e)}
          className="panel space-y-3 p-4"
          aria-label="Register new source"
        >
          <div className="flex items-center justify-between border-b border-border pb-2.5">
            <div>
              <h2 className="t-h3">Register Source (Starts in PENDING_REVIEW)</h2>
              <p className="t-small">
                New sources stay disabled until policy evidence is reviewed and
                explicitly approved.
              </p>
            </div>
            <StatusBadge tone="warning" mono>
              PENDING_REVIEW
            </StatusBadge>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <label htmlFor="src-name" className="t-caption mb-1 block">
                Source Name
              </label>
              <input
                id="src-name"
                type="text"
                required
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="e.g. WeWorkRemotely RSS"
                className="input-field"
              />
            </div>

            <div>
              <label htmlFor="src-type" className="t-caption mb-1 block">
                Source Type
              </label>
              <select
                id="src-type"
                value={newType}
                onChange={(e) => setNewType(e.target.value as SourceType)}
                className="input-field"
              >
                <option value="JOB_BOARD">JOB_BOARD</option>
                <option value="MARKETPLACE">MARKETPLACE</option>
                <option value="COMMUNITY">COMMUNITY</option>
                <option value="COMPANY_SITE">COMPANY_SITE</option>
                <option value="RFP">RFP</option>
              </select>
            </div>

            <div>
              <label htmlFor="src-method" className="t-caption mb-1 block">
                Access Method
              </label>
              <select
                id="src-method"
                value={newMethod}
                onChange={(e) => setNewMethod(e.target.value as AccessMethod)}
                className="input-field"
              >
                <option value="RSS">RSS</option>
                <option value="OFFICIAL_API">OFFICIAL_API</option>
                <option value="PUBLIC_WEB">PUBLIC_WEB</option>
                <option value="MANUAL_IMPORT">MANUAL_IMPORT</option>
              </select>
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="src-url" className="t-caption mb-1 block">
                Base URL (http/https only)
              </label>
              <input
                id="src-url"
                type="url"
                required
                value={newUrl}
                onChange={(e) => setNewUrl(e.target.value)}
                placeholder="https://example.com/jobs.rss"
                className="input-field t-mono"
              />
            </div>

            <div>
              <label htmlFor="src-evidence" className="t-caption mb-1 block">
                Policy / ToS Evidence URL (optional)
              </label>
              <input
                id="src-evidence"
                type="url"
                value={newEvidenceUrl}
                onChange={(e) => setNewEvidenceUrl(e.target.value)}
                placeholder="https://example.com/terms"
                className="input-field t-mono"
              />
            </div>

            <div>
              <label htmlFor="src-interval" className="t-caption mb-1 block">
                Scan Interval (sec)
              </label>
              <input
                id="src-interval"
                type="number"
                min={60}
                value={newInterval}
                onChange={(e) => setNewInterval(Number(e.target.value))}
                className="input-field t-mono"
              />
            </div>

            <div>
              <label htmlFor="src-rpm" className="t-caption mb-1 block">
                Rate Limit (req/min)
              </label>
              <input
                id="src-rpm"
                type="number"
                min={1}
                value={newRateLimit}
                onChange={(e) => setNewRateLimit(Number(e.target.value))}
                className="input-field t-mono"
              />
            </div>
          </div>

          {createError ? (
            <p role="alert" className="text-xs text-danger">
              {sanitizeText(createError)}
            </p>
          ) : null}

          <div className="flex justify-end gap-2 border-t border-border pt-3">
            <button
              type="button"
              disabled={creating}
              onClick={() => setShowAddForm(false)}
              className="btn btn-ghost"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={creating}
              className="btn btn-primary w-36"
            >
              {creating ? "Creating…" : "Create Source"}
            </button>
          </div>
        </form>
      ) : null}

      {error ? (
        <ErrorBanner
          title="Sources registry error"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadSources()}
        />
      ) : null}

      {loading && sources.length === 0 ? (
        <LoadingSkeleton rows={5} label="Loading sources registry…" />
      ) : null}

      {!loading && !error && sources.length === 0 ? (
        <EmptyState
          title="No sources registered"
          description="Register an approved RSS, Official API, or MockFixture source to begin discovery."
          action={
            <button
              type="button"
              onClick={() => setShowAddForm(true)}
              className="btn btn-primary btn-sm"
            >
              Add First Source
            </button>
          }
        />
      ) : null}

      {sources.length > 0 ? (
        <div className="grid gap-5 lg:grid-cols-12">
          {/* Left/Top: Sources Table */}
          <section
            aria-label="Registered sources table"
            className="panel overflow-hidden lg:col-span-7"
          >
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                    <th className="px-3 py-2.5 font-medium">Source</th>
                    <th className="px-2.5 py-2.5 font-medium">Method</th>
                    <th className="px-2.5 py-2.5 font-medium">Policy</th>
                    <th className="px-2.5 py-2.5 font-medium">State</th>
                    <th className="px-2.5 py-2.5 font-medium">Health</th>
                    <th className="px-2.5 py-2.5 text-right font-medium">
                      Qual / Noise / Fail
                    </th>
                    <th className="px-3 py-2.5 text-right font-medium">
                      Next Scan
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {sources.map((src) => {
                    const isSelected = src.id === selectedId;
                    const health = healthBySourceId[src.id];
                    const qualRate =
                      src.qualification_rate_pct ?? health?.qualification_rate_pct;
                    const noiseRate =
                      src.noise_rate_pct ?? health?.noise_rate_pct;
                    const failureRate =
                      src.failure_rate_pct ?? health?.failure_rate_pct;
                    return (
                      <tr
                        key={src.id}
                        onClick={() => setSelectedId(src.id)}
                        className={`cursor-pointer transition-colors ${
                          isSelected
                            ? "bg-primary-soft/50"
                            : "hover:bg-surface-alt/60"
                        }`}
                      >
                        <td className="px-3 py-2.5">
                          <div className="text-sm font-medium text-ink">
                            {sanitizeText(src.name)}
                          </div>
                          <div className="font-mono text-[11px] text-muted">
                            {sanitizeText(src.source_type)}
                          </div>
                        </td>
                        <td className="t-mono px-2.5 py-2.5 text-ink">
                          {sanitizeText(src.access_method)}
                        </td>
                        <td className="px-2.5 py-2.5">
                          <StatusBadge tone={policyTone(src.policy_status)} mono>
                            {sanitizeText(src.policy_status)}
                          </StatusBadge>
                        </td>
                        <td className="px-2.5 py-2.5">
                          <StatusBadge
                            tone={src.enabled ? "success" : "neutral"}
                            icon={
                              src.enabled ? (
                                <IconPlayCircle size={12} />
                              ) : (
                                <IconPauseCircle size={12} />
                              )
                            }
                            mono
                          >
                            {src.enabled ? "ENABLED" : "PAUSED"}
                          </StatusBadge>
                        </td>
                        <td className="px-2.5 py-2.5">
                          <StatusBadge tone={healthTone(src.health_status)} mono>
                            {sanitizeText(src.health_status)}
                          </StatusBadge>
                        </td>
                        <td className="t-mono px-2.5 py-2.5 text-right text-muted">
                          <span className="text-ink">{formatRatePct(qualRate)}</span>
                          {" / "}
                          <span>{formatRatePct(noiseRate)}</span>
                          {" / "}
                          <span className="text-danger">{formatRatePct(failureRate)}</span>
                        </td>
                        <td className="t-mono px-3 py-2.5 text-right text-muted">
                          {src.policy_status !== "APPROVED"
                            ? "Blocked"
                            : formatRelativeAge(src.next_scan_at)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {/* Right: Selected Source Policy Gate & Runs Inspector */}
          <section
            aria-label="Selected source policy and scan runs"
            className="space-y-4 lg:col-span-5"
          >
            {selectedSource ? (
              <>
                <div className="panel p-4">
                  <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border pb-3">
                    <div>
                      <h2 className="t-h3">
                        {sanitizeText(selectedSource.name)}
                      </h2>
                      <p className="t-mono text-xs text-muted">
                        {sanitizeText(selectedSource.base_url)}
                      </p>
                    </div>
                    <StatusBadge
                      tone={policyTone(selectedSource.policy_status)}
                      mono
                    >
                      {sanitizeText(selectedSource.policy_status)}
                    </StatusBadge>
                  </div>

                  {selectedSource.policy_status !== "APPROVED" ? (
                    <div className="mt-3 flex items-start gap-2 rounded-sm border border-warning/40 bg-warning-soft/50 p-3 text-xs text-ink">
                      <IconShieldLock
                        size={15}
                        className="mt-0.5 shrink-0 text-warning"
                      />
                      <div>
                        <p className="font-semibold text-warning">
                          Policy Gate Locked ({sanitizeText(selectedSource.policy_status)})
                        </p>
                        <p className="mt-0.5">
                          Sources cannot be enabled or scanned until{" "}
                          <code className="t-mono">policy_status === APPROVED</code>{" "}
                          with documented evidence.
                        </p>
                      </div>
                    </div>
                  ) : null}

                  <dl className="mt-3 grid grid-cols-2 gap-3 text-xs">
                    <div>
                      <dt className="t-caption">Last Attempt</dt>
                      <dd className="t-mono mt-0.5 text-muted">
                        {formatUtcToLocal(
                          selectedSource.last_attempt_at,
                          operatorTimezone
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt className="t-caption">Last Success</dt>
                      <dd className="t-mono mt-0.5 text-muted">
                        {formatUtcToLocal(
                          selectedSource.last_success_at,
                          operatorTimezone
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt className="t-caption">Reviewer</dt>
                      <dd className="t-mono mt-0.5 text-ink">
                        {sanitizeText(
                          selectedSource.policy_reviewed_by || "Not reviewed"
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt className="t-caption">Interval / RPM</dt>
                      <dd className="t-mono mt-0.5 text-ink">
                        {selectedSource.scan_interval_seconds}s /{" "}
                        {selectedSource.rate_limit_rpm ?? "default"} rpm
                      </dd>
                    </div>
                  </dl>

                  {(() => {
                    const selectedHealth = healthBySourceId[selectedSource.id];
                    const qualRate =
                      selectedSource.qualification_rate_pct ??
                      selectedHealth?.qualification_rate_pct;
                    const noiseRate =
                      selectedSource.noise_rate_pct ??
                      selectedHealth?.noise_rate_pct;
                    const failureRate =
                      selectedSource.failure_rate_pct ??
                      selectedHealth?.failure_rate_pct;
                    return (
                      <dl className="mt-3 grid grid-cols-3 gap-2 border-t border-border pt-3 text-xs">
                        <div className="panel-muted p-2">
                          <dt className="t-caption">Qualification</dt>
                          <dd className="t-mono mt-0.5 font-semibold text-primary">
                            {formatRatePct(qualRate)}
                          </dd>
                        </div>
                        <div className="panel-muted p-2">
                          <dt className="t-caption">Noise Rate</dt>
                          <dd className="t-mono mt-0.5 font-semibold text-ink">
                            {formatRatePct(noiseRate)}
                          </dd>
                        </div>
                        <div className="panel-muted p-2">
                          <dt className="t-caption">Failure Rate</dt>
                          <dd className="t-mono mt-0.5 font-semibold text-danger">
                            {formatRatePct(failureRate)}
                          </dd>
                        </div>
                      </dl>
                    );
                  })()}

                  <div className="mt-3 border-t border-border pt-3 text-xs">
                    <span className="t-caption block">Policy Evidence URL</span>
                    {(() => {
                      const safeEv = sanitizeExternalUrl(
                        selectedSource.policy_evidence_url
                      );
                      if (!safeEv) {
                        return (
                          <span className="t-small">
                            No valid policy evidence URL attached.
                          </span>
                        );
                      }
                      return (
                        <a
                          href={safeEv}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="mt-0.5 inline-flex items-center gap-1 font-mono text-primary hover:underline"
                        >
                          <span className="break-all">
                            {sanitizeText(safeEv)}
                          </span>
                          <IconExternalLink size={11} className="shrink-0" />
                        </a>
                      );
                    })()}
                  </div>

                  <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-border pt-3">
                    {selectedSource.policy_status !== "BLOCKED" &&
                    selectedSource.policy_status !== "APPROVED" ? (
                      <button
                        type="button"
                        onClick={() => {
                          setApproveEvidenceUrl(
                            selectedSource.policy_evidence_url || ""
                          );
                          setShowApproveForm(true);
                        }}
                        className="btn btn-primary btn-sm"
                      >
                        Approve Policy
                      </button>
                    ) : null}

                    <button
                      type="button"
                      disabled={
                        selectedSource.policy_status !== "APPROVED" ||
                        mutatingSourceId === selectedSource.id
                      }
                      onClick={() => void handleToggleEnable(selectedSource)}
                      className="btn btn-secondary btn-sm w-28"
                    >
                      {selectedSource.enabled ? "Pause Source" : "Enable Source"}
                    </button>

                    <button
                      type="button"
                      disabled={
                        selectedSource.policy_status !== "APPROVED" ||
                        mutatingSourceId === selectedSource.id
                      }
                      onClick={() => void handleManualScan(selectedSource)}
                      className="btn btn-primary btn-sm w-28"
                    >
                      {mutatingSourceId === selectedSource.id
                        ? "Working…"
                        : "Scan Now"}
                    </button>

                    {selectedSource.policy_status !== "BLOCKED" &&
                    selectedSource.policy_status !== "REVIEW_DUE" ? (
                      <button
                        type="button"
                        disabled={mutatingSourceId === selectedSource.id}
                        onClick={() => setReviewDueTarget(selectedSource)}
                        className="btn btn-secondary btn-sm"
                      >
                        Review Due
                      </button>
                    ) : null}

                    {selectedSource.policy_status !== "BLOCKED" ? (
                      <button
                        type="button"
                        disabled={mutatingSourceId === selectedSource.id}
                        onClick={() => setBlockTarget(selectedSource)}
                        className="btn btn-secondary btn-sm text-danger"
                      >
                        Block
                      </button>
                    ) : null}
                  </div>
                </div>

                {/* Recent source_runs & errors */}
                <div className="panel p-4">
                  <div className="flex items-center justify-between border-b border-border pb-2.5">
                    <h3 className="t-h3">Recent Scan Runs</h3>
                    <StatusBadge tone="neutral" mono>
                      {runs.length} RUNS
                    </StatusBadge>
                  </div>

                  {runsError ? (
                    <p role="alert" className="mt-3 text-xs text-danger">
                      {sanitizeText(runsError)}
                    </p>
                  ) : null}

                  {runsLoading && runs.length === 0 ? (
                    <p className="t-small mt-3">Loading scan history…</p>
                  ) : runs.length === 0 ? (
                    <p className="t-small mt-3">
                      No scan runs recorded for this source yet.
                    </p>
                  ) : (
                    <ul className="mt-3 space-y-2">
                      {runs.map((run) => (
                        <li
                          key={run.id}
                          className="rounded-sm border border-border bg-bg p-2.5 text-xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <StatusBadge tone={runStatusTone(run.status)} mono>
                              {sanitizeText(run.status)}
                            </StatusBadge>
                            <span className="t-mono text-muted">
                              {formatUtcToLocal(run.started_at, operatorTimezone)}
                            </span>
                          </div>
                          <div className="t-mono mt-1.5 text-ink">
                            seen: {run.records_seen} | created:{" "}
                            {run.records_created} | updated:{" "}
                            {run.records_updated}
                          </div>
                          {run.error_summary || run.error_code ? (
                            <div className="mt-1.5 rounded-sm border border-danger/30 bg-danger-soft/40 p-2 font-mono text-[11px] text-danger">
                              {run.error_code
                                ? `[${sanitizeText(run.error_code)}] `
                                : ""}
                              {sanitizeText(
                                run.error_summary || "Run error recorded"
                              )}
                            </div>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </>
            ) : (
              <EmptyState
                title="Select a source"
                description="Choose a registered source from the table to inspect policy evidence, toggle enablement, or view run errors."
              />
            )}
          </section>
        </div>
      ) : null}

      {/* Policy Approval Dialog */}
      {showApproveForm && selectedSource ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="approve-source-title"
        >
          <div className="panel w-full max-w-lg p-5 shadow-lg">
            <h2 id="approve-source-title" className="t-h2">
              Approve Policy: {sanitizeText(selectedSource.name)}
            </h2>
            <p className="t-small mt-1 text-ink">
              Policy approval requires a verifiable ToS / API permission URL and
              audit reason.
            </p>
            <form
              onSubmit={(e) => void handleApproveSubmit(e)}
              className="mt-4 space-y-3"
            >
              <div>
                <label
                  htmlFor="approve-evidence-url"
                  className="mb-1 block text-xs font-medium text-ink"
                >
                  Policy Evidence URL (required)
                </label>
                <input
                  id="approve-evidence-url"
                  type="url"
                  required
                  disabled={approving}
                  value={approveEvidenceUrl}
                  onChange={(e) => setApproveEvidenceUrl(e.target.value)}
                  placeholder="https://example.com/api-terms"
                  className="input-field t-mono"
                />
              </div>

              <div>
                <label
                  htmlFor="approve-reason"
                  className="mb-1 block text-xs font-medium text-ink"
                >
                  Audit Reason (required)
                </label>
                <textarea
                  id="approve-reason"
                  rows={3}
                  required
                  disabled={approving}
                  value={approveReason}
                  onChange={(e) => setApproveReason(e.target.value)}
                  placeholder="Document ToS / robots / official feed verification…"
                  className="input-field min-h-[4.5rem] py-2"
                />
              </div>

              <label className="flex items-center gap-2 text-xs text-ink">
                <input
                  type="checkbox"
                  disabled={approving}
                  checked={approveEnableNow}
                  onChange={(e) => setApproveEnableNow(e.target.checked)}
                />
                <span>Enable scheduled scanning immediately after approval</span>
              </label>

              {approveError ? (
                <div
                  role="alert"
                  className="rounded-sm border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
                >
                  {sanitizeText(approveError)}
                </div>
              ) : null}

              <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
                <button
                  type="button"
                  disabled={approving}
                  onClick={() => {
                    setShowApproveForm(false);
                    setApproveError(null);
                  }}
                  className="btn btn-ghost"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={approving}
                  className="btn btn-primary w-36"
                >
                  {approving ? "Approving…" : "Approve Source"}
                </button>
              </div>
            </form>
          </div>
        </div>
      ) : null}

      <ConfirmDialog
        open={blockTarget !== null}
        title={`Block Source: ${sanitizeText(blockTarget?.name ?? "")}`}
        description="Blocking permanently marks this source BLOCKED, disables scheduled discovery, and writes an immutable audit event."
        confirmLabel="Block Source"
        confirmTone="danger"
        requireReason
        reasonPlaceholder="Document compliance, ToS, or noise reason for blocking…"
        isSubmitting={blockSubmitting}
        error={blockError}
        onCancel={() => {
          setBlockTarget(null);
          setBlockError(null);
        }}
        onConfirm={(reason) => void handleConfirmBlock(reason)}
      />

      <ConfirmDialog
        open={reviewDueTarget !== null}
        title={`Mark Review Due: ${sanitizeText(reviewDueTarget?.name ?? "")}`}
        description="Marking REVIEW_DUE pauses discovery fail-closed until an operator re-verifies policy evidence and re-approves this source."
        confirmLabel="Mark Review Due"
        confirmTone="primary"
        requireReason
        reasonPlaceholder="Explain why policy re-review is required…"
        isSubmitting={reviewDueSubmitting}
        error={reviewDueError}
        onCancel={() => {
          setReviewDueTarget(null);
          setReviewDueError(null);
        }}
        onConfirm={(reason) => void handleConfirmReviewDue(reason)}
      />
    </div>
  );
}
