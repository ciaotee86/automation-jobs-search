"use client";

import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import {
  formatRelativeAge,
  formatUtcDateShort,
  getTimezoneAbbreviation,
} from "@/lib/datetime";
import { sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  DashboardFunnelData,
  SourceHealthItem,
  TimeRangeKey,
} from "@/lib/types";
import { IconRefresh } from "@/components/ui/Icons";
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

export default function AnalyticsPage() {
  const operatorTimezone = useOperatorTimezone();
  const tzAbbr = getTimezoneAbbreviation(operatorTimezone);
  const [range, setRange] = useState<TimeRangeKey>("7d");
  const [funnel, setFunnel] = useState<DashboardFunnelData | null>(null);
  const [sources, setSources] = useState<SourceHealthItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const loadAnalytics = useCallback(async (selectedRange: TimeRangeKey) => {
    setLoading(true);
    setError(null);
    try {
      const [funnelRes, sourceRes] = await Promise.all([
        apiClient.dashboard.funnel(selectedRange),
        apiClient.dashboard.sourceHealth(selectedRange),
      ]);
      setFunnel(funnelRes.data);
      setSources(Array.isArray(sourceRes.data) ? sourceRes.data : []);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load funnel analytics." });
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAnalytics(range);
  }, [range, loadAnalytics]);

  return (
    <div className="space-y-5">
      <PageHeader
        title="Analytics"
        description="Conversion funnel breakdown with explicit denominators and per-source discovery, qualification, noise, and cost telemetry."
        badge={
          <StatusBadge tone="primary" mono>
            S08 · Funnel Metrics
          </StatusBadge>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="analytics-range" className="sr-only">
              Time range
            </label>
            <select
              id="analytics-range"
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
              onClick={() => void loadAnalytics(range)}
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
          title="Analytics request failed"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadAnalytics(range)}
        />
      ) : null}

      {loading && !funnel ? (
        <LoadingSkeleton rows={6} label="Loading funnel analytics…" />
      ) : null}

      {funnel ? (
        <>
          <section
            aria-label="Funnel window summary"
            className="panel flex flex-wrap items-center justify-between gap-3 px-4 py-3"
          >
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
              <span className="t-caption">Window:</span>
              <span className="t-mono text-ink">
                {formatUtcDateShort(funnel.range_start_utc, operatorTimezone)} →{" "}
                {formatUtcDateShort(funnel.range_end_utc, operatorTimezone)} {tzAbbr}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-3 font-mono text-xs">
              <span className="text-ink">
                Gmail Ready: <strong>{funnel.gmail_ready_jobs}</strong>
              </span>
              <span className="text-muted">vs</span>
              <span className="text-ink">
                Platform Only: <strong>{funnel.platform_only_jobs}</strong>
              </span>
              <span className="text-border-strong">|</span>
              <span className="text-ink">
                Drafts Created: <strong>{funnel.drafts_created}</strong>
              </span>
              <span className="text-muted">vs</span>
              <span className="text-primary">
                Emails Sent: <strong>{funnel.emails_sent}</strong>
              </span>
            </div>
          </section>

          {/* Funnel Conversion Table with Denominators */}
          <section aria-label="Funnel conversion stages" className="panel p-4">
            <div className="border-b border-border pb-3">
              <h2 className="t-h3">
                Conversion Funnel (Explicit Denominators)
              </h2>
              <p className="t-small">
                Every stage reports both its count and denominator so drop-off
                rates remain verifiable.
              </p>
            </div>

            {funnel.stages.length === 0 ? (
              <div className="mt-4">
                <EmptyState
                  title="No funnel stages recorded"
                  description="No jobs were processed inside the selected time range. Try expanding the range or running a source scan."
                />
              </div>
            ) : (
              <div className="mt-3 overflow-x-auto">
                <table className="w-full border-collapse text-left text-sm">
                  <thead>
                    <tr className="border-b border-border text-xs uppercase text-muted">
                      <th className="py-2 pr-4 font-medium">Stage</th>
                      <th className="py-2 pr-4 text-right font-medium">Count</th>
                      <th className="py-2 pr-4 font-medium">Denominator</th>
                      <th className="py-2 pr-4 text-right font-medium">
                        Conversion
                      </th>
                      <th className="w-48 py-2 font-medium">Ratio Bar</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {funnel.stages.map((stage) => {
                      const clampedPct = Math.max(
                        0,
                        Math.min(100, stage.conversion_rate_pct)
                      );
                      return (
                        <tr key={stage.key}>
                          <td className="py-2.5 pr-4">
                            <div className="font-medium text-ink">
                              {sanitizeText(stage.label)}
                            </div>
                            {stage.note ? (
                              <div className="t-small text-xs">
                                {sanitizeText(stage.note)}
                              </div>
                            ) : null}
                          </td>
                          <td className="t-mono py-2.5 pr-4 text-right font-semibold text-ink">
                            {stage.count.toLocaleString()}
                          </td>
                          <td className="t-mono py-2.5 pr-4 text-xs text-muted">
                            {stage.denominator_count.toLocaleString()}{" "}
                            {sanitizeText(stage.denominator_label)}
                          </td>
                          <td className="t-mono py-2.5 pr-4 text-right text-ink">
                            {stage.conversion_rate_pct.toFixed(1)}%
                          </td>
                          <td className="py-2.5">
                            <div className="h-2.5 w-full overflow-hidden rounded-sm bg-surface-alt">
                              <div
                                className="h-full bg-primary"
                                style={{ width: `${clampedPct}%` }}
                              />
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}

      {/* Source Discovery / Qualification / Noise / Cost Breakdown */}
      <section aria-label="Source yield and cost table" className="panel p-4">
        <div className="border-b border-border pb-3">
          <h2 className="t-h3">Source Quality, Yield, Noise & Cost Table</h2>
          <p className="t-small">
            Evaluates which approved sources produce qualified leads vs hard-rejected
            noise and AI analysis cost.
          </p>
        </div>

        {sources.length === 0 && !loading ? (
          <div className="mt-4">
            <EmptyState
              title="No source metrics available"
              description="Register and approve sources in the Sources Registry to measure qualification yield and noise."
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
                    Discovered
                  </th>
                  <th className="py-2 pr-3 text-right font-medium">
                    Qualified
                  </th>
                  <th className="py-2 pr-3 text-right font-medium">
                    Qual Rate
                  </th>
                  <th className="py-2 pr-3 text-right font-medium">
                    Noise Rate
                  </th>
                  <th className="py-2 pr-3 text-right font-medium">
                    Failure Rate
                  </th>
                  <th className="py-2 pr-3 text-right font-medium">
                    Est. Cost
                  </th>
                  <th className="py-2 text-right font-medium">Last Success</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {sources.map((src) => (
                  <tr key={src.source_id}>
                    <td className="py-2.5 pr-3">
                      <div className="font-medium text-ink">
                        {sanitizeText(src.name)}
                      </div>
                      <div className="font-mono text-xs text-muted">
                        {sanitizeText(src.access_method || "—")}
                      </div>
                    </td>
                    <td className="py-2.5 pr-3">
                      <StatusBadge tone={policyTone(src.policy_status)} mono>
                        {sanitizeText(src.policy_status)}
                      </StatusBadge>
                    </td>
                    <td className="py-2.5 pr-3">
                      <StatusBadge tone={healthTone(src.health_status)} mono>
                        {sanitizeText(src.health_status)}
                      </StatusBadge>
                    </td>
                    <td className="t-mono py-2.5 pr-3 text-right text-ink">
                      {src.discovered_count.toLocaleString()}
                    </td>
                    <td className="t-mono py-2.5 pr-3 text-right font-medium text-primary">
                      {src.qualified_count.toLocaleString()}
                    </td>
                    <td className="t-mono py-2.5 pr-3 text-right text-ink">
                      {src.qualification_rate_pct.toFixed(1)}%
                    </td>
                    <td className="t-mono py-2.5 pr-3 text-right text-muted">
                      {src.noise_rate_pct.toFixed(1)}%
                    </td>
                    <td className="t-mono py-2.5 pr-3 text-right text-danger">
                      {src.failure_rate_pct.toFixed(1)}%
                    </td>
                    <td className="t-mono py-2.5 pr-3 text-right text-ink">
                      {typeof src.estimated_cost_usd === "number"
                        ? `$${src.estimated_cost_usd.toFixed(2)}`
                        : "—"}
                    </td>
                    <td className="t-mono py-2.5 text-right text-xs text-muted">
                      {formatRelativeAge(src.last_success_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
