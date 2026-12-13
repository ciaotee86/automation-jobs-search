"use client";

import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import {
  formatRelativeAge,
  formatUtcDateShort,
  getTimezoneAbbreviation,
} from "@/lib/datetime";
import { sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type { ApiMeta, PriorityQueueResponse } from "@/lib/types";
import {
  IconChevronLeft,
  IconChevronRight,
  IconRefresh,
} from "@/components/ui/Icons";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
} from "@/components/ui/StatePanels";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

function queueStatusTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "DEEP_ANALYSIS_PENDING" || upper === "RUNNING") return "primary";
  if (upper === "QUEUED") return "info";
  if (upper === "COMPLETED" || upper === "DONE") return "success";
  if (upper === "FAILED") return "danger";
  return "neutral";
}

export default function PriorityQueuePage() {
  const operatorTimezone = useOperatorTimezone();
  const tzAbbr = getTimezoneAbbreviation(operatorTimezone);
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<PriorityQueueResponse | null>(null);
  const [meta, setMeta] = useState<ApiMeta | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const loadQueue = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.priorityQueue.list({
        status: statusFilter || undefined,
        page,
        page_size: 25,
      });
      setData(res.data);
      setMeta(res.meta);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load priority queue." });
      }
    } finally {
      setLoading(false);
    }
  }, [page, statusFilter]);

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  const limit = data?.daily_quota_limit ?? 0;
  const used = data?.daily_quota_used ?? 0;
  const remaining = data?.daily_quota_remaining ?? Math.max(0, limit - used);
  const usagePct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  const barColor =
    usagePct >= 95
      ? "bg-danger"
      : usagePct >= 75
      ? "bg-warning"
      : "bg-primary";

  const items = data?.items ?? [];
  const total = meta?.total ?? items.length;
  const totalPages = meta?.total_pages ?? 1;

  return (
    <div className="space-y-5">
      <PageHeader
        title="Priority Queue"
        description="Ranked high-fit overflow queue allocated against the daily Deep Analysis quota."
        badge={
          <StatusBadge tone="primary" mono>
            S05 · Quota Controlled
          </StatusBadge>
        }
        actions={
          <div className="flex items-center gap-2">
            <label htmlFor="pq-status-filter" className="sr-only">
              Queue status filter
            </label>
            <select
              id="pq-status-filter"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                setPage(1);
              }}
              className="input-field h-9 w-auto py-1 text-sm"
            >
              <option value="">All queue states</option>
              <option value="QUEUED">QUEUED (Overflow)</option>
              <option value="DEEP_ANALYSIS_PENDING">
                DEEP_ANALYSIS_PENDING
              </option>
              <option value="COMPLETED">COMPLETED</option>
            </select>
            <button
              type="button"
              onClick={() => void loadQueue()}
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
          title="Priority queue unavailable"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadQueue()}
        />
      ) : null}

      {/* Daily Deep-Analysis Quota Bar */}
      <section aria-label="Daily deep analysis quota" className="panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="t-h3">Daily Deep-Analysis Quota</h2>
            <p className="t-small">
              Qualified leads exceeding daily quota wait safely in ranked
              overflow without being dropped.
            </p>
          </div>
          <div className="t-mono text-sm font-semibold text-ink">
            {used} / {limit} used today ({remaining} remaining)
          </div>
        </div>
        <div
          className="mt-3 h-3 w-full overflow-hidden rounded-sm bg-surface-alt"
          role="progressbar"
          aria-valuenow={used}
          aria-valuemin={0}
          aria-valuemax={limit}
          aria-label="Daily Deep Analysis quota usage"
        >
          <div
            className={`h-full transition-all ${barColor}`}
            style={{ width: `${usagePct}%` }}
          />
        </div>
      </section>

      {loading && !data ? (
        <LoadingSkeleton rows={6} label="Loading priority queue…" />
      ) : null}

      {!loading && !error && items.length === 0 ? (
        <EmptyState
          title="Priority queue is empty"
          description="Qualified PRIORITY jobs awaiting Deep Analysis appear here ranked by score, evidence confidence, and freshness."
          action={
            <Link href="/jobs" className="btn btn-secondary btn-sm">
              Browse Jobs Explorer
            </Link>
          }
        />
      ) : null}

      {items.length > 0 ? (
        <section aria-label="Ranked overflow table" className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                  <th className="px-3 py-2.5 font-medium">Rank</th>
                  <th className="px-3 py-2.5 font-medium">Job Title</th>
                  <th className="px-3 py-2.5 font-medium">Source</th>
                  <th className="px-3 py-2.5 text-right font-medium">
                    Score Snapshot
                  </th>
                  <th className="px-3 py-2.5 text-right font-medium">
                    Evidence Conf
                  </th>
                  <th className="px-3 py-2.5 font-medium">Freshness</th>
                  <th className="px-3 py-2.5 font-medium">Queue Status</th>
                  <th className="px-3 py-2.5 text-right font-medium">
                    Scheduled ({tzAbbr})
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {items.map((item) => (
                  <tr
                    key={item.id}
                    className="transition-colors hover:bg-surface-alt/60"
                  >
                    <td className="t-mono px-3 py-2.5 font-semibold text-primary">
                      #{item.priority_rank}
                    </td>
                    <td className="px-3 py-2.5">
                      <Link
                        href={`/jobs/${encodeURIComponent(item.job_id)}`}
                        className="text-sm font-medium text-primary hover:underline"
                      >
                        {sanitizeText(item.job_title)}
                      </Link>
                    </td>
                    <td className="px-3 py-2.5 text-muted">
                      {sanitizeText(item.source_name || "—")}
                    </td>
                    <td className="t-mono px-3 py-2.5 text-right font-semibold text-ink">
                      {item.score_snapshot.toFixed(1)}
                    </td>
                    <td className="t-mono px-3 py-2.5 text-right text-ink">
                      {(item.evidence_confidence * 100).toFixed(0)}%
                    </td>
                    <td className="t-mono px-3 py-2.5 text-muted">
                      {formatRelativeAge(item.freshness_at)}
                    </td>
                    <td className="px-3 py-2.5">
                      <StatusBadge tone={queueStatusTone(item.status)} mono>
                        {sanitizeText(item.status)}
                      </StatusBadge>
                    </td>
                    <td className="t-mono px-3 py-2.5 text-right text-muted">
                      {formatUtcDateShort(item.scheduled_at, operatorTimezone)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between border-t border-border bg-surface-alt/40 px-4 py-2.5 text-xs">
            <span className="font-mono text-muted">
              Page {page} of {totalPages} ({total} queued items)
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={page <= 1 || loading}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="btn btn-secondary btn-sm"
              >
                <IconChevronLeft size={14} />
                <span>Prev</span>
              </button>
              <button
                type="button"
                disabled={page >= totalPages || loading}
                onClick={() => setPage((p) => p + 1)}
                className="btn btn-secondary btn-sm"
              >
                <span>Next</span>
                <IconChevronRight size={14} />
              </button>
            </div>
          </div>
        </section>
      ) : null}
    </div>
  );
}
