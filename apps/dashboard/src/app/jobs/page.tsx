"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import React, { Suspense, useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import {
  formatRelativeAge,
  formatUtcDateShort,
  getTimezoneAbbreviation,
} from "@/lib/datetime";
import { sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  ApiMeta,
  JobListFilters,
  JobSummary,
  SourceRecord,
} from "@/lib/types";
import {
  IconChevronLeft,
  IconChevronRight,
  IconRefresh,
  IconSearch,
} from "@/components/ui/Icons";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
} from "@/components/ui/StatePanels";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

const LIFECYCLE_OPTIONS = [
  "DISCOVERED",
  "PREFILTERED",
  "ANALYSIS_PENDING",
  "ANALYZED",
  "AI_FAILED",
  "QUALIFIED",
  "DEEP_ANALYSIS_PENDING",
  "DEEP_ANALYZED",
  "CONTACT_PENDING",
  "CONTACT_READY",
  "REJECTED",
  "ARCHIVED",
];

const DISPOSITION_OPTIONS = ["PRIORITY", "REVIEW", "REJECT"];
const DEMAND_OPTIONS = ["ACTIVE", "POTENTIAL", "UNKNOWN"];
const ENGAGEMENT_MODEL_OPTIONS = [
  "FREELANCE_PROJECT",
  "FREELANCE_CONTRACT",
  "EMPLOYEE",
  "UNKNOWN",
];
const DURATION_BUCKET_OPTIONS = [
  "MICRO_1_5_DAYS",
  "SHORT_1_8_WEEKS",
  "OVER_8_WEEKS",
  "UNKNOWN",
];
const ELIGIBILITY_OPTIONS = ["ELIGIBLE", "REVIEW", "REJECT"];
const REMOTE_OPTIONS = ["REMOTE", "HYBRID", "ONSITE", "UNKNOWN"];
const ENGAGEMENT_OPTIONS = [
  "FREELANCE",
  "CONTRACT",
  "PROJECT",
  "PART_TIME",
  "FULL_TIME",
  "UNKNOWN",
];
const CONTACT_OPTIONS = ["GMAIL_READY", "PLATFORM_ONLY", "REJECTED", "UNKNOWN"];

function engagementModelTone(model: string | null | undefined): BadgeTone {
  if (model === "FREELANCE_PROJECT" || model === "FREELANCE" || model === "PROJECT") {
    return "success";
  }
  if (model === "FREELANCE_CONTRACT" || model === "CONTRACT") {
    return "info";
  }
  if (model === "EMPLOYEE" || model === "FULL_TIME") {
    return "danger";
  }
  return "neutral";
}

function eligibilityTone(status: string | null | undefined): BadgeTone {
  if (status === "ELIGIBLE") return "success";
  if (status === "REVIEW") return "warning";
  if (status === "REJECT") return "danger";
  return "neutral";
}

function dispositionTone(disposition: string | null | undefined): BadgeTone {
  if (disposition === "PRIORITY") return "primary";
  if (disposition === "REVIEW") return "warning";
  if (disposition === "REJECT") return "danger";
  return "neutral";
}

function contactTone(status: string): BadgeTone {
  if (status === "GMAIL_READY") return "success";
  if (status === "PLATFORM_ONLY") return "info";
  if (status === "REJECTED") return "danger";
  return "neutral";
}

function hiringTone(status: string): BadgeTone {
  if (status === "OPEN") return "success";
  if (status === "CLOSED" || status === "FILLED" || status === "DELISTED") {
    return "danger";
  }
  return "neutral";
}

function JobsExplorerInner() {
  const operatorTimezone = useOperatorTimezone();
  const tzAbbr = getTimezoneAbbreviation(operatorTimezone);
  const router = useRouter();
  const searchParams = useSearchParams();

  const [qInput, setQInput] = useState(searchParams.get("q") || "");
  const [countryInput, setCountryInput] = useState(
    searchParams.get("country") || ""
  );
  const [minScoreInput, setMinScoreInput] = useState(
    searchParams.get("min_score") || ""
  );

  const filters: JobListFilters = {
    q: searchParams.get("q") || undefined,
    status: searchParams.get("status") || undefined,
    disposition: searchParams.get("disposition") || undefined,
    demand_type: searchParams.get("demand_type") || undefined,
    country: searchParams.get("country") || undefined,
    remote_status: searchParams.get("remote_status") || undefined,
    engagement_type: searchParams.get("engagement_type") || undefined,
    engagement_model: searchParams.get("engagement_model") || undefined,
    eligibility_status: searchParams.get("eligibility_status") || undefined,
    duration_bucket: searchParams.get("duration_bucket") || undefined,
    contact_status: searchParams.get("contact_status") || undefined,
    source_id: searchParams.get("source_id") || undefined,
    min_score: searchParams.get("min_score") || undefined,
    sort_by: searchParams.get("sort_by") || "discovered_at",
    sort_dir:
      searchParams.get("sort_dir") === "asc" ? "asc" : "desc",
    page: Math.max(1, Number(searchParams.get("page") || "1") || 1),
    page_size: Math.min(
      100,
      Math.max(10, Number(searchParams.get("page_size") || "25") || 25)
    ),
  };

  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [meta, setMeta] = useState<ApiMeta | null>(null);
  const [sources, setSources] = useState<SourceRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const pushFilterParams = useCallback(
    (patch: Record<string, string | number | undefined>) => {
      const next = new URLSearchParams(searchParams.toString());
      for (const [key, value] of Object.entries(patch)) {
        if (value === undefined || value === "") {
          next.delete(key);
        } else {
          next.set(key, String(value));
        }
      }
      if (!("page" in patch)) {
        next.set("page", "1");
      }
      const qs = next.toString();
      router.replace(qs ? `/jobs?${qs}` : "/jobs");
    },
    [router, searchParams]
  );

  const loadJobs = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.jobs.list({
        q: searchParams.get("q") || undefined,
        status: searchParams.get("status") || undefined,
        disposition: searchParams.get("disposition") || undefined,
        demand_type: searchParams.get("demand_type") || undefined,
        country: searchParams.get("country") || undefined,
        remote_status: searchParams.get("remote_status") || undefined,
        engagement_type: searchParams.get("engagement_type") || undefined,
        engagement_model: searchParams.get("engagement_model") || undefined,
        eligibility_status: searchParams.get("eligibility_status") || undefined,
        duration_bucket: searchParams.get("duration_bucket") || undefined,
        contact_status: searchParams.get("contact_status") || undefined,
        source_id: searchParams.get("source_id") || undefined,
        min_score: searchParams.get("min_score") || undefined,
        sort_by: searchParams.get("sort_by") || "discovered_at",
        sort_dir: searchParams.get("sort_dir") === "asc" ? "asc" : "desc",
        page: Math.max(1, Number(searchParams.get("page") || "1") || 1),
        page_size: Math.min(
          100,
          Math.max(10, Number(searchParams.get("page_size") || "25") || 25)
        ),
      });
      setJobs(Array.isArray(res.data) ? res.data : []);
      setMeta(res.meta);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to query jobs inventory." });
      }
    } finally {
      setLoading(false);
    }
  }, [searchParams]);

  useEffect(() => {
    void loadJobs();
  }, [loadJobs]);

  useEffect(() => {
    apiClient.sources
      .list({ page: 1, page_size: 100 })
      .then((res) => {
        if (Array.isArray(res.data)) setSources(res.data);
      })
      .catch(() => {
        // Non-blocking: source dropdown remains optional
      });
  }, []);

  function handleSearchSubmit(e: React.FormEvent) {
    e.preventDefault();
    pushFilterParams({
      q: qInput.trim() || undefined,
      country: countryInput.trim().toUpperCase() || undefined,
      min_score: minScoreInput.trim() || undefined,
    });
  }

  function handleResetFilters() {
    setQInput("");
    setCountryInput("");
    setMinScoreInput("");
    router.replace("/jobs");
  }

  const page = meta?.page ?? filters.page ?? 1;
  const pageSize = meta?.page_size ?? filters.page_size ?? 25;
  const total = meta?.total ?? jobs.length;
  const totalPages =
    meta?.total_pages ?? Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="space-y-4">
      <PageHeader
        title="Jobs Explorer"
        description="Server-paginated and server-filtered job inventory with deterministic disposition, freshness, and contact readiness."
        badge={
          <StatusBadge tone="primary" mono>
            S03 · Server-Paginated
          </StatusBadge>
        }
        actions={
          <button
            type="button"
            onClick={() => void loadJobs()}
            disabled={loading}
            className="btn btn-secondary"
          >
            <IconRefresh size={14} className={loading ? "animate-spin" : ""} />
            <span>Refresh</span>
          </button>
        }
      />

      {/* Server-side Filter Bar */}
      <form
        onSubmit={handleSearchSubmit}
        className="panel space-y-3 p-4"
        aria-label="Server-side job filters"
      >
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="lg:col-span-2">
            <label htmlFor="jobs-search" className="t-caption mb-1 block">
              Search Title / URL
            </label>
            <div className="flex gap-2">
              <div className="relative flex-1">
                <input
                  id="jobs-search"
                  type="text"
                  value={qInput}
                  onChange={(e) => setQInput(e.target.value)}
                  placeholder="Search title or canonical URL…"
                  className="input-field pr-8"
                />
                <IconSearch
                  size={15}
                  className="pointer-events-none absolute right-2.5 top-3 text-muted"
                />
              </div>
              <button type="submit" className="btn btn-primary shrink-0">
                Apply
              </button>
            </div>
          </div>

          <div>
            <label htmlFor="jobs-country" className="t-caption mb-1 block">
              Country (ISO-2)
            </label>
            <input
              id="jobs-country"
              type="text"
              maxLength={2}
              value={countryInput}
              onChange={(e) => setCountryInput(e.target.value.toUpperCase())}
              placeholder="US, CA, AU, VN…"
              className="input-field t-mono uppercase"
            />
          </div>

          <div>
            <label htmlFor="jobs-min-score" className="t-caption mb-1 block">
              Min Score (0–100)
            </label>
            <input
              id="jobs-min-score"
              type="number"
              min={0}
              max={100}
              value={minScoreInput}
              onChange={(e) => setMinScoreInput(e.target.value)}
              placeholder="e.g. 60"
              className="input-field t-mono"
            />
          </div>
        </div>

        <div className="grid gap-2.5 sm:grid-cols-2 md:grid-cols-4 lg:grid-cols-5">
          <div>
            <label
              htmlFor="filter-engagement-model"
              className="t-caption mb-1 block"
            >
              Engagement Model
            </label>
            <select
              id="filter-engagement-model"
              value={filters.engagement_model || ""}
              onChange={(e) =>
                pushFilterParams({
                  engagement_model: e.target.value || undefined,
                })
              }
              className="input-field text-xs"
            >
              <option value="">All models</option>
              {ENGAGEMENT_MODEL_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="filter-duration-bucket"
              className="t-caption mb-1 block"
            >
              Duration Bucket
            </label>
            <select
              id="filter-duration-bucket"
              value={filters.duration_bucket || ""}
              onChange={(e) =>
                pushFilterParams({
                  duration_bucket: e.target.value || undefined,
                })
              }
              className="input-field text-xs"
            >
              <option value="">All durations</option>
              {DURATION_BUCKET_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="filter-eligibility"
              className="t-caption mb-1 block"
            >
              Eligibility
            </label>
            <select
              id="filter-eligibility"
              value={filters.eligibility_status || ""}
              onChange={(e) =>
                pushFilterParams({
                  eligibility_status: e.target.value || undefined,
                })
              }
              className="input-field text-xs"
            >
              <option value="">All</option>
              {ELIGIBILITY_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="filter-demand" className="t-caption mb-1 block">
              Demand
            </label>
            <select
              id="filter-demand"
              value={filters.demand_type || ""}
              onChange={(e) =>
                pushFilterParams({ demand_type: e.target.value || undefined })
              }
              className="input-field text-xs"
            >
              <option value="">All</option>
              {DEMAND_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="filter-disposition"
              className="t-caption mb-1 block"
            >
              Disposition
            </label>
            <select
              id="filter-disposition"
              value={filters.disposition || ""}
              onChange={(e) =>
                pushFilterParams({ disposition: e.target.value || undefined })
              }
              className="input-field text-xs"
            >
              <option value="">All</option>
              {DISPOSITION_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="filter-status" className="t-caption mb-1 block">
              Lifecycle
            </label>
            <select
              id="filter-status"
              value={filters.status || ""}
              onChange={(e) =>
                pushFilterParams({ status: e.target.value || undefined })
              }
              className="input-field text-xs"
            >
              <option value="">All statuses</option>
              {LIFECYCLE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="filter-remote" className="t-caption mb-1 block">
              Delivery Mode
            </label>
            <select
              id="filter-remote"
              value={filters.remote_status || ""}
              onChange={(e) =>
                pushFilterParams({ remote_status: e.target.value || undefined })
              }
              className="input-field text-xs"
            >
              <option value="">All</option>
              {REMOTE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="filter-engagement" className="t-caption mb-1 block">
              Legacy Engagement
            </label>
            <select
              id="filter-engagement"
              value={filters.engagement_type || ""}
              onChange={(e) =>
                pushFilterParams({
                  engagement_type: e.target.value || undefined,
                })
              }
              className="input-field text-xs"
            >
              <option value="">All</option>
              {ENGAGEMENT_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="filter-contact" className="t-caption mb-1 block">
              Contact
            </label>
            <select
              id="filter-contact"
              value={filters.contact_status || ""}
              onChange={(e) =>
                pushFilterParams({
                  contact_status: e.target.value || undefined,
                })
              }
              className="input-field text-xs"
            >
              <option value="">All</option>
              {CONTACT_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="filter-source" className="t-caption mb-1 block">
              Source
            </label>
            <select
              id="filter-source"
              value={filters.source_id || ""}
              onChange={(e) =>
                pushFilterParams({ source_id: e.target.value || undefined })
              }
              className="input-field text-xs"
            >
              <option value="">All sources</option>
              {sources.map((src) => (
                <option key={src.id} value={src.id}>
                  {sanitizeText(src.name)}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2.5">
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
            <span>Sort:</span>
            <select
              aria-label="Sort field"
              value={filters.sort_by || "discovered_at"}
              onChange={(e) => pushFilterParams({ sort_by: e.target.value })}
              className="input-field h-8 w-auto py-0.5 text-xs"
            >
              <option value="discovered_at">Discovered Date</option>
              <option value="total_score">Score</option>
              <option value="last_verified_at">Freshness</option>
            </select>
            <select
              aria-label="Sort direction"
              value={filters.sort_dir || "desc"}
              onChange={(e) => pushFilterParams({ sort_dir: e.target.value })}
              className="input-field h-8 w-auto py-0.5 text-xs"
            >
              <option value="desc">Desc</option>
              <option value="asc">Asc</option>
            </select>
          </div>

          <button
            type="button"
            onClick={handleResetFilters}
            className="btn btn-ghost btn-sm"
          >
            Reset filters
          </button>
        </div>
      </form>

      {error ? (
        <ErrorBanner
          title="Jobs query failed"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadJobs()}
        />
      ) : null}

      {loading && jobs.length === 0 ? (
        <LoadingSkeleton rows={8} label="Loading jobs list…" />
      ) : null}

      {!loading && !error && jobs.length === 0 ? (
        <EmptyState
          title="No jobs matched the active server filters"
          description="Try clearing country, score threshold, or lifecycle status filters, or trigger a manual source scan in Sources Registry."
          action={
            <button
              type="button"
              onClick={handleResetFilters}
              className="btn btn-secondary btn-sm"
            >
              Clear All Filters
            </button>
          }
        />
      ) : null}

      {jobs.length > 0 ? (
        <section aria-label="Jobs table" className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1160px] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                  <th className="px-3 py-2.5 font-medium">Title</th>
                  <th className="px-2.5 py-2.5 font-medium">Source</th>
                  <th className="px-2.5 py-2.5 font-medium">Country</th>
                  <th className="px-2.5 py-2.5 font-medium">Demand</th>
                  <th className="px-2.5 py-2.5 font-medium">Project Fit</th>
                  <th className="px-2.5 py-2.5 font-medium">Duration</th>
                  <th className="px-2.5 py-2.5 font-medium">
                    Delivery / Onsite
                  </th>
                  <th className="px-2.5 py-2.5 font-medium">Budget</th>
                  <th className="px-2.5 py-2.5 font-medium">
                    Score / Disp
                  </th>
                  <th className="px-2.5 py-2.5 font-medium">
                    Hiring / Fresh
                  </th>
                  <th className="px-2.5 py-2.5 font-medium">Contact</th>
                  <th className="px-3 py-2.5 text-right font-medium">
                    Discovered ({tzAbbr})
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {jobs.map((job) => {
                  const primaryEngagement =
                    job.engagement_model || job.engagement_type || "UNKNOWN";
                  const deliveryValue = (
                    job.delivery_mode ||
                    job.remote_status ||
                    "UNKNOWN"
                  ).toUpperCase();
                  return (
                  <tr
                    key={job.id}
                    className="transition-colors hover:bg-surface-alt/60"
                  >
                    <td className="max-w-[260px] px-3 py-2.5">
                      <Link
                        href={`/jobs/${encodeURIComponent(job.id)}`}
                        className="line-clamp-2 text-sm font-medium text-primary hover:underline"
                      >
                        {sanitizeText(job.title)}
                      </Link>
                      <span className="font-mono text-[11px] text-muted">
                        {sanitizeText(job.lifecycle_status)}
                      </span>
                    </td>
                    <td className="px-2.5 py-2.5 text-ink">
                      {sanitizeText(job.source_name)}
                    </td>
                    <td className="t-mono px-2.5 py-2.5 text-ink">
                      {sanitizeText(job.country_code || "UNKNOWN")}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <StatusBadge
                        tone={
                          job.demand_type === "ACTIVE"
                            ? "info"
                            : job.demand_type === "POTENTIAL"
                            ? "warning"
                            : "neutral"
                        }
                        mono
                      >
                        {sanitizeText(job.demand_type)}
                      </StatusBadge>
                    </td>
                    <td className="px-2.5 py-2.5">
                      <div className="flex flex-wrap items-center gap-1">
                        <StatusBadge
                          tone={engagementModelTone(primaryEngagement)}
                          mono
                        >
                          {sanitizeText(primaryEngagement)}
                        </StatusBadge>
                        {job.eligibility_status ? (
                          <StatusBadge
                            tone={eligibilityTone(job.eligibility_status)}
                            mono
                          >
                            {sanitizeText(job.eligibility_status)}
                          </StatusBadge>
                        ) : null}
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] text-muted">
                        scope: {sanitizeText(job.scope_type || "UNKNOWN")}
                      </div>
                    </td>
                    <td className="t-mono px-2.5 py-2.5 text-ink">
                      <div>
                        {sanitizeText(job.duration_bucket || "UNKNOWN")}
                      </div>
                      {job.duration_label ? (
                        <div className="text-[11px] text-muted">
                          {sanitizeText(job.duration_label)}
                        </div>
                      ) : null}
                    </td>
                    <td className="px-2.5 py-2.5">
                      {deliveryValue === "ONSITE" ? (
                        <StatusBadge tone="danger" mono>
                          ONSITE (FLAGGED)
                        </StatusBadge>
                      ) : deliveryValue === "HYBRID" ? (
                        <StatusBadge tone="warning" mono>
                          HYBRID (FLAGGED)
                        </StatusBadge>
                      ) : (
                        <span className="font-mono text-[11px] text-muted">
                          {sanitizeText(deliveryValue)}
                        </span>
                      )}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <div className="font-mono text-ink">
                        {sanitizeText(job.budget_status)}
                      </div>
                      {job.budget_label ? (
                        <div className="text-[11px] text-muted">
                          {sanitizeText(job.budget_label)}
                        </div>
                      ) : null}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <div className="flex items-center gap-1.5">
                        <span className="t-mono font-semibold text-ink">
                          {typeof job.total_score === "number"
                            ? job.total_score.toFixed(0)
                            : "—"}
                        </span>
                        {job.disposition ? (
                          <StatusBadge
                            tone={dispositionTone(job.disposition)}
                            mono
                          >
                            {sanitizeText(job.disposition)}
                          </StatusBadge>
                        ) : null}
                      </div>
                    </td>
                    <td className="px-2.5 py-2.5">
                      <StatusBadge tone={hiringTone(job.hiring_status)} mono>
                        {sanitizeText(job.hiring_status)}
                      </StatusBadge>
                      <div className="mt-0.5 font-mono text-[11px] text-muted">
                        {formatRelativeAge(job.last_verified_at)}
                      </div>
                    </td>
                    <td className="px-2.5 py-2.5">
                      <StatusBadge tone={contactTone(job.contact_status)} mono>
                        {sanitizeText(job.contact_status)}
                      </StatusBadge>
                    </td>
                    <td className="t-mono px-3 py-2.5 text-right text-muted">
                      {formatUtcDateShort(job.discovered_at, operatorTimezone)}
                    </td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Server Pagination Footer */}
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border bg-surface-alt/40 px-4 py-2.5 text-xs">
            <div className="font-mono text-muted">
              Page {page} of {totalPages} ({total.toLocaleString()} server
              records)
            </div>

            <div className="flex items-center gap-2">
              <label htmlFor="jobs-page-size" className="text-muted">
                Rows:
              </label>
              <select
                id="jobs-page-size"
                value={pageSize}
                onChange={(e) =>
                  pushFilterParams({ page_size: Number(e.target.value), page: 1 })
                }
                className="input-field h-8 w-auto py-0.5 text-xs"
              >
                <option value={20}>20</option>
                <option value={25}>25</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
              </select>

              <button
                type="button"
                disabled={page <= 1 || loading}
                onClick={() => pushFilterParams({ page: page - 1 })}
                className="btn btn-secondary btn-sm"
              >
                <IconChevronLeft size={14} />
                <span>Prev</span>
              </button>
              <button
                type="button"
                disabled={page >= totalPages || loading}
                onClick={() => pushFilterParams({ page: page + 1 })}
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

export default function JobsPage() {
  return (
    <Suspense fallback={<LoadingSkeleton rows={8} label="Loading Jobs Explorer…" />}>
      <JobsExplorerInner />
    </Suspense>
  );
}
