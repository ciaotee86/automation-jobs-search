"use client";

import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import {
  formatRelativeAge,
  formatUtcDateShort,
  getTimezoneAbbreviation,
} from "@/lib/datetime";
import { sanitizeInternalRedirectPath, sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  DashboardSummary,
  SourceHealthItem,
  TimeRangeKey,
  WorkerHealthItem,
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
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
} from "@/components/ui/StatePanels";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

const TIME_RANGES: { key: TimeRangeKey; label: string }[] = [
  { key: "24h", label: "Last 24h" },
  { key: "7d", label: "Last 7 Days" },
  { key: "30d", label: "Last 30 Days" },
  { key: "90d", label: "Last 90 Days" },
];

function pct(numerator: number, denominator: number): string {
  if (!denominator || denominator <= 0) return "0.0%";
  return `${((numerator / denominator) * 100).toFixed(1)}%`;
}

function workerTone(status: WorkerHealthItem["status"]): BadgeTone {
  switch (status) {
    case "OK":
      return "success";
    case "PAUSED":
      return "warning";
    case "DEGRADED":
      return "warning";
    case "DOWN":
      return "danger";
    default:
      return "neutral";
  }
}

function sourceHealthTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "HEALTHY") return "success";
  if (upper === "PAUSED" || upper === "DEGRADED") return "warning";
  if (upper === "FAILED") return "danger";
  return "neutral";
}

function alertTone(severity: "INFO" | "WARNING" | "DANGER"): BadgeTone {
  if (severity === "DANGER") return "danger";
  if (severity === "WARNING") return "warning";
  return "info";
}

export default function OverviewPage() {
  const operatorTimezone = useOperatorTimezone();
  const tzAbbr = getTimezoneAbbreviation(operatorTimezone);
  const [range, setRange] = useState<TimeRangeKey>("7d");
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [workers, setWorkers] = useState<WorkerHealthItem[]>([]);
  const [sources, setSources] = useState<SourceHealthItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const loadOverview = useCallback(async (selectedRange: TimeRangeKey) => {
    setLoading(true);
    setError(null);
    try {
      const [summaryRes, workerRes, sourceRes] = await Promise.all([
        apiClient.dashboard.summary(selectedRange),
        apiClient.dashboard.workerHealth().catch(() => null),
        apiClient.dashboard.sourceHealth(selectedRange).catch(() => null),
      ]);
      setSummary(summaryRes.data);
      setWorkers(
        workerRes?.data && Array.isArray(workerRes.data)
          ? workerRes.data
          : summaryRes.data.workers ?? []
      );
      setSources(
        sourceRes?.data && Array.isArray(sourceRes.data) ? sourceRes.data : []
      );
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load operational overview." });
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOverview(range);
  }, [range, loadOverview]);

  return (
    <div className="space-y-5">
      <PageHeader
        title="Overview"
        description="Operational funnel telemetry with strict Draft vs Sent separation, worker/source health, and action alerts."
        badge={
          <StatusBadge tone="primary" mono>
            S02 · {sanitizeText(operatorTimezone)}
          </StatusBadge>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="overview-range" className="sr-only">
              Time range
            </label>
            <select
              id="overview-range"
              value={range}
              onChange={(e) => setRange(e.target.value as TimeRangeKey)}
              className="input-field h-9 w-auto py-1 text-sm"
            >
              {TIME_RANGES.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.label}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void loadOverview(range)}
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

      {error ? (
        <ErrorBanner
          title="Overview telemetry unavailable"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadOverview(range)}
        />
      ) : null}

      {loading && !summary ? (
        <LoadingSkeleton rows={6} label="Loading overview metrics…" />
      ) : null}

      {summary ? (
        <>
          {/* Time Window & Mode Posture Bar */}
          <section
            aria-label="Window and safety posture"
            className="panel flex flex-wrap items-center justify-between gap-3 px-4 py-3"
          >
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
              <span className="t-caption">Window:</span>
              <span className="t-mono text-ink">
                {formatUtcDateShort(summary.range_start_utc, operatorTimezone)} →{" "}
                {formatUtcDateShort(summary.range_end_utc, operatorTimezone)} {tzAbbr}
              </span>
              <span className="text-border-strong">|</span>
              <span>Range: {sanitizeText(summary.time_range)}</span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge
                tone={
                  summary.sending_mode === "SHADOW"
                    ? "info"
                    : summary.sending_mode === "APPROVAL"
                    ? "warning"
                    : "success"
                }
                icon={<IconShieldLock size={12} />}
                mono
              >
                MODE: {sanitizeText(summary.sending_mode)}
              </StatusBadge>
              <StatusBadge
                tone={summary.gmail_mcp_allow_send ? "success" : "neutral"}
                mono
              >
                SEND GATE:{" "}
                {summary.gmail_mcp_allow_send ? "ALLOW_ENV=TRUE" : "BLOCKED_ENV=FALSE"}
              </StatusBadge>
              <StatusBadge
                tone={summary.pauses.discovery_paused ? "warning" : "success"}
                icon={
                  summary.pauses.discovery_paused ? (
                    <IconPauseCircle size={12} />
                  ) : (
                    <IconPlayCircle size={12} />
                  )
                }
                mono
              >
                DISC: {summary.pauses.discovery_paused ? "PAUSED" : "ON"}
              </StatusBadge>
              <StatusBadge
                tone={summary.pauses.ai_paused ? "warning" : "success"}
                mono
              >
                AI: {summary.pauses.ai_paused ? "PAUSED" : "ON"}
              </StatusBadge>
              <StatusBadge
                tone={
                  summary.pauses.outreach_paused ||
                  summary.pauses.global_send_pause
                    ? "warning"
                    : "success"
                }
                mono
              >
                OUTREACH:{" "}
                {summary.pauses.outreach_paused ||
                summary.pauses.global_send_pause
                  ? "PAUSED"
                  : "ON"}
              </StatusBadge>
              <Link href="/settings" className="btn btn-secondary btn-sm">
                Manage Controls
              </Link>
            </div>
          </section>

          {/* Primary Discovery & Qualification Funnel (Gmail Ready vs Platform Only separated) */}
          <section aria-label="Qualification and contact readiness metrics">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
              <div className="panel p-4">
                <p className="t-caption">Discovered Jobs</p>
                <p className="t-mono mt-1.5 text-2xl font-semibold text-ink">
                  {summary.discovered_jobs.toLocaleString()}
                </p>
                <p className="t-small mt-1">
                  Raw collected in {sanitizeText(summary.time_range)}
                </p>
              </div>

              <div className="panel p-4">
                <p className="t-caption">Unique Jobs</p>
                <p className="t-mono mt-1.5 text-2xl font-semibold text-ink">
                  {summary.unique_jobs.toLocaleString()}
                </p>
                <p className="t-small mt-1">
                  {pct(summary.unique_jobs, summary.discovered_jobs)} of{" "}
                  {summary.discovered_jobs} discovered
                </p>
              </div>

              <div className="panel p-4">
                <p className="t-caption">Qualified Jobs</p>
                <p className="t-mono mt-1.5 text-2xl font-semibold text-primary">
                  {summary.qualified_jobs.toLocaleString()}
                </p>
                <p className="t-small mt-1">
                  {pct(summary.qualified_jobs, summary.unique_jobs)} of{" "}
                  {summary.unique_jobs} unique
                </p>
              </div>

              <div className="panel border-primary/30 p-4">
                <div className="flex items-center justify-between">
                  <p className="t-caption text-primary">Gmail Ready</p>
                  <StatusBadge tone="primary" mono>
                    GMAIL
                  </StatusBadge>
                </div>
                <p className="t-mono mt-1.5 text-2xl font-semibold text-primary">
                  {summary.gmail_ready_jobs.toLocaleString()}
                </p>
                <p className="t-small mt-1">
                  {pct(summary.gmail_ready_jobs, summary.qualified_jobs)} of{" "}
                  {summary.qualified_jobs} qualified
                </p>
              </div>

              <div className="panel p-4">
                <div className="flex items-center justify-between">
                  <p className="t-caption">Platform Only</p>
                  <StatusBadge tone="neutral" mono>
                    NO EMAIL
                  </StatusBadge>
                </div>
                <p className="t-mono mt-1.5 text-2xl font-semibold text-ink">
                  {summary.platform_only_jobs.toLocaleString()}
                </p>
                <p className="t-small mt-1">
                  {pct(summary.platform_only_jobs, summary.qualified_jobs)} of{" "}
                  {summary.qualified_jobs} qualified
                </p>
              </div>
            </div>
          </section>

          {/* Outreach Outcomes — Drafts Created strictly separated from Emails Sent */}
          <section
            aria-label="Outreach pipeline separation"
            className="panel p-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
              <div>
                <h2 className="t-h3">
                  Outreach Pipeline (Drafts Created vs Emails Sent Separated)
                </h2>
                <p className="t-small">
                  Draft generation never implies outbound delivery.{" "}
                  {summary.sending_mode === "SHADOW"
                    ? "Shadow Mode keeps Emails Sent at 0."
                    : `Active Mode: ${sanitizeText(summary.sending_mode)}.`}
                </p>
              </div>
              <Link href="/analytics" className="btn btn-secondary btn-sm">
                Full Funnel Analytics
              </Link>
            </div>

            <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
              <div className="panel-muted p-3">
                <p className="t-caption">Drafts Created</p>
                <p className="t-mono mt-1 text-xl font-semibold text-ink">
                  {summary.drafts_created.toLocaleString()}
                </p>
                <p className="t-small mt-0.5">
                  {pct(summary.drafts_created, summary.gmail_ready_jobs)} of{" "}
                  {summary.gmail_ready_jobs} Gmail Ready
                </p>
              </div>

              <div className="panel-muted p-3">
                <div className="flex items-center justify-between gap-1">
                  <p className="t-caption">Emails Sent</p>
                  <StatusBadge
                    tone={summary.sending_mode === "SHADOW" ? "info" : "success"}
                    mono
                  >
                    {summary.sending_mode === "SHADOW" ? "SHADOW" : "LIVE"}
                  </StatusBadge>
                </div>
                <p className="t-mono mt-1 text-xl font-semibold text-ink">
                  {summary.emails_sent.toLocaleString()}
                </p>
                <p className="t-small mt-0.5">
                  {pct(summary.emails_sent, summary.drafts_created)} of{" "}
                  {summary.drafts_created} drafts
                </p>
              </div>

              <div className="panel-muted p-3">
                <p className="t-caption">Replies</p>
                <p className="t-mono mt-1 text-xl font-semibold text-ink">
                  {summary.replies_total.toLocaleString()}
                </p>
                <p className="t-small mt-0.5">
                  {pct(summary.replies_total, summary.emails_sent)} of{" "}
                  {summary.emails_sent} sent
                </p>
              </div>

              <div className="panel-muted p-3">
                <p className="t-caption">Positive Replies</p>
                <p className="t-mono mt-1 text-xl font-semibold text-success">
                  {summary.positive_replies.toLocaleString()}
                </p>
                <p className="t-small mt-0.5">
                  {pct(summary.positive_replies, summary.replies_total)} of{" "}
                  {summary.replies_total} replies
                </p>
              </div>

              <div className="panel-muted p-3">
                <p className="t-caption">Projects Won</p>
                <p className="t-mono mt-1 text-xl font-semibold text-primary">
                  {summary.projects_won.toLocaleString()}
                </p>
                <p className="t-small mt-0.5">
                  {pct(summary.projects_won, summary.qualified_jobs)} of{" "}
                  {summary.qualified_jobs} qualified
                </p>
              </div>
            </div>
          </section>

          {/* Split-pane: Worker & Source Health vs Action Alerts */}
          <div className="grid gap-4 lg:grid-cols-12">
            <section
              aria-label="Worker and source health"
              className="space-y-4 lg:col-span-7"
            >
              <div className="panel p-4">
                <div className="flex items-center justify-between border-b border-border pb-3">
                  <h2 className="t-h3">Worker Health</h2>
                  <Link href="/settings" className="t-small text-primary hover:underline">
                    Ops & DLQ
                  </Link>
                </div>

                {workers.length === 0 ? (
                  <div className="mt-3">
                    <EmptyState
                      title="No worker heartbeats reported"
                      description="Start the ARQ worker service to observe live queue depth and heartbeat timestamps."
                    />
                  </div>
                ) : (
                  <div className="mt-3 divide-y divide-border">
                    {workers.map((worker) => (
                      <div
                        key={worker.name}
                        className="flex flex-wrap items-center justify-between gap-2 py-2.5 first:pt-0 last:pb-0"
                      >
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-medium text-ink">
                              {sanitizeText(worker.name)}
                            </span>
                            <StatusBadge tone={workerTone(worker.status)} mono>
                              {sanitizeText(worker.status)}
                            </StatusBadge>
                          </div>
                          {worker.detail ? (
                            <p className="t-small mt-0.5">
                              {sanitizeText(worker.detail)}
                            </p>
                          ) : null}
                        </div>
                        <div className="text-right font-mono text-xs text-muted">
                          <div>
                            queue: {worker.queue_depth ?? 0}
                            {typeof worker.dlq_pending === "number"
                              ? ` | dlq: ${worker.dlq_pending}`
                              : ""}
                          </div>
                          <div>
                            heartbeat:{" "}
                            {formatRelativeAge(worker.last_heartbeat_at)}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="panel p-4">
                <div className="flex items-center justify-between border-b border-border pb-3">
                  <h2 className="t-h3">Source Health Snapshot</h2>
                  <Link href="/sources" className="t-small text-primary hover:underline">
                    Sources Registry
                  </Link>
                </div>

                {sources.length === 0 ? (
                  <div className="mt-3">
                    <EmptyState
                      title="No source health rows yet"
                      description="Approve and run a source in the Sources Registry to populate discovery yield and error metrics."
                      action={
                        <Link href="/sources" className="btn btn-secondary btn-sm">
                          Open Sources Registry
                        </Link>
                      }
                    />
                  </div>
                ) : (
                  <div className="mt-3 overflow-x-auto">
                    <table className="w-full border-collapse text-left text-sm">
                      <thead>
                        <tr className="border-b border-border text-xs uppercase text-muted">
                          <th className="py-2 pr-3 font-medium">Source</th>
                          <th className="py-2 pr-3 font-medium">Policy</th>
                          <th className="py-2 pr-3 font-medium">Health</th>
                          <th className="py-2 pr-3 text-right font-medium">
                            Qual %
                          </th>
                          <th className="py-2 text-right font-medium">
                            Last Success
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-border">
                        {sources.slice(0, 6).map((src) => (
                          <tr key={src.source_id}>
                            <td className="py-2 pr-3 font-medium text-ink">
                              {sanitizeText(src.name)}
                            </td>
                            <td className="py-2 pr-3">
                              <StatusBadge
                                tone={
                                  src.policy_status === "APPROVED"
                                    ? "success"
                                    : src.policy_status === "BLOCKED"
                                    ? "danger"
                                    : "warning"
                                }
                                mono
                              >
                                {sanitizeText(src.policy_status)}
                              </StatusBadge>
                            </td>
                            <td className="py-2 pr-3">
                              <StatusBadge
                                tone={sourceHealthTone(src.health_status)}
                                mono
                              >
                                {sanitizeText(src.health_status)}
                              </StatusBadge>
                            </td>
                            <td className="t-mono py-2 pr-3 text-right text-ink">
                              {src.qualification_rate_pct.toFixed(1)}%
                            </td>
                            <td className="t-mono py-2 text-right text-xs text-muted">
                              {formatRelativeAge(src.last_success_at)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>

            {/* Right: Alerts Requiring Action */}
            <section
              aria-label="Alerts requiring action"
              className="panel p-4 lg:col-span-5"
            >
              <div className="flex items-center justify-between border-b border-border pb-3">
                <h2 className="t-h3">Alerts Requiring Action</h2>
                <StatusBadge
                  tone={summary.alerts.length > 0 ? "warning" : "success"}
                  mono
                >
                  {summary.alerts.length} OPEN
                </StatusBadge>
              </div>

              {summary.alerts.length === 0 ? (
                <div className="mt-3 rounded-sm border border-success/30 bg-success-soft/40 p-4">
                  <div className="flex items-center gap-2 text-success">
                    <IconCheckCircle size={16} />
                    <span className="text-sm font-semibold">
                      No operational alerts requiring intervention
                    </span>
                  </div>
                  <p className="t-small mt-1">
                    Workers, policy gates, and source scans have no pending
                    failures in the selected range.
                  </p>
                </div>
              ) : (
                <ul className="mt-3 space-y-2.5">
                  {summary.alerts.map((alert) => {
                    const safeHref = alert.href
                      ? sanitizeInternalRedirectPath(alert.href, "/")
                      : null;
                    return (
                      <li
                        key={alert.id}
                        className="rounded-sm border border-border bg-bg p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <StatusBadge
                            tone={alertTone(alert.severity)}
                            icon={<IconAlertTriangle size={12} />}
                            mono
                          >
                            {sanitizeText(alert.severity)} ·{" "}
                            {sanitizeText(alert.code)}
                          </StatusBadge>
                          <span className="font-mono text-xs text-muted">
                            {formatRelativeAge(alert.created_at)}
                          </span>
                        </div>
                        <p className="mt-1.5 text-sm text-ink">
                          {sanitizeText(alert.message)}
                        </p>
                        {safeHref ? (
                          <div className="mt-2">
                            <Link
                              href={safeHref}
                              className="text-xs font-medium text-primary hover:underline"
                            >
                              Inspect & resolve →
                            </Link>
                          </div>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </div>
        </>
      ) : null}
    </div>
  );
}
