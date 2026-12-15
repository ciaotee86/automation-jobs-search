"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import {
  formatRelativeAge,
  formatUtcToLocal,
  getTimezoneAbbreviation,
} from "@/lib/datetime";
import { sanitizeExternalUrl, sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  AnalysisRiskItem,
  CapabilityMatchItem,
  DeepAnalysisResult,
  InitialBatchAnalysisResult,
  JobAnalysisItem,
  JobDetail,
  JobDisposition,
  RequiredSkillItem,
} from "@/lib/types";
import {
  IconAlertTriangle,
  IconArchive,
  IconCheckCircle,
  IconChevronLeft,
  IconExternalLink,
  IconRefresh,
} from "@/components/ui/Icons";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  ConfirmDialog,
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
} from "@/components/ui/StatePanels";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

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

function parseStringList(val: unknown): string[] {
  if (!Array.isArray(val)) return [];
  return val
    .map((item) => {
      if (typeof item === "string" || typeof item === "number" || typeof item === "boolean") {
        return sanitizeText(item).trim();
      }
      if (item && typeof item === "object") {
        const obj = item as Record<string, unknown>;
        const parts = [
          obj.type,
          obj.name,
          obj.label,
          obj.title,
          obj.reason,
          obj.description,
          obj.quoted_text,
          obj.quote,
          obj.text,
          obj.evidence,
        ]
          .filter((v): v is string => typeof v === "string" && v.trim().length > 0)
          .map((v) => sanitizeText(v).trim());
        return parts.join(": ");
      }
      return "";
    })
    .filter((s) => s.length > 0);
}

function parseRequiredSkills(val: unknown): RequiredSkillItem[] {
  if (!Array.isArray(val)) return [];
  const items: RequiredSkillItem[] = [];
  for (const raw of val) {
    if (typeof raw === "string" && raw.trim()) {
      items.push({ name: sanitizeText(raw.trim()), importance: "required", evidence_ids: [] });
    } else if (raw && typeof raw === "object") {
      const obj = raw as Record<string, unknown>;
      const name = typeof obj.name === "string" ? sanitizeText(obj.name).trim() : "";
      if (!name) continue;
      items.push({
        name,
        importance: typeof obj.importance === "string" ? sanitizeText(obj.importance) : "required",
        evidence_ids: Array.isArray(obj.evidence_ids)
          ? obj.evidence_ids.filter((id): id is string => typeof id === "string").map((id) => sanitizeText(id))
          : [],
      });
    }
  }
  return items;
}

function parseCapabilityMatches(val: unknown): CapabilityMatchItem[] {
  if (!Array.isArray(val)) return [];
  const items: CapabilityMatchItem[] = [];
  for (const raw of val) {
    if (raw && typeof raw === "object") {
      const obj = raw as Record<string, unknown>;
      const capabilityId =
        typeof obj.capability_id === "string" ? sanitizeText(obj.capability_id).trim() : "";
      if (!capabilityId) continue;
      items.push({
        capability_id: capabilityId,
        fit: typeof obj.fit === "string" ? sanitizeText(obj.fit) : "unknown",
        reason: typeof obj.reason === "string" ? sanitizeText(obj.reason).trim() : "",
      });
    }
  }
  return items;
}

function parseRisks(val: unknown): AnalysisRiskItem[] {
  if (!Array.isArray(val)) return [];
  const items: AnalysisRiskItem[] = [];
  for (const raw of val) {
    if (typeof raw === "string" && raw.trim()) {
      items.push({ type: sanitizeText(raw.trim()), severity: "medium", evidence_ids: [] });
    } else if (raw && typeof raw === "object") {
      const obj = raw as Record<string, unknown>;
      const riskType = typeof obj.type === "string" ? sanitizeText(obj.type).trim() : "";
      if (!riskType) continue;
      items.push({
        type: riskType,
        severity: typeof obj.severity === "string" ? sanitizeText(obj.severity) : "medium",
        evidence_ids: Array.isArray(obj.evidence_ids)
          ? obj.evidence_ids.filter((id): id is string => typeof id === "string").map((id) => sanitizeText(id))
          : [],
      });
    }
  }
  return items;
}

function fitTone(fit: string): BadgeTone {
  const normalized = fit.toLowerCase();
  if (normalized === "strong") return "success";
  if (normalized === "partial") return "info";
  if (normalized === "weak") return "warning";
  if (normalized === "none") return "danger";
  return "neutral";
}

function severityTone(severity: string): BadgeTone {
  const normalized = severity.toLowerCase();
  if (normalized === "critical" || normalized === "high") return "danger";
  if (normalized === "medium") return "warning";
  return "neutral";
}

function importanceTone(importance: string): BadgeTone {
  const normalized = importance.toLowerCase();
  if (normalized === "required") return "primary";
  if (normalized === "preferred") return "info";
  return "neutral";
}

function recommendedActionTone(action: string): BadgeTone {
  const normalized = action.toLowerCase();
  if (normalized === "pursue") return "success";
  if (normalized === "review") return "warning";
  if (normalized === "reject") return "danger";
  return "neutral";
}

function eligibilityTone(status: string | null | undefined): BadgeTone {
  const upper = (status || "UNKNOWN").toUpperCase();
  if (upper === "ELIGIBLE") return "success";
  if (upper === "REVIEW") return "warning";
  if (upper === "REJECT") return "danger";
  return "neutral";
}

function deliveryTone(mode: string | null | undefined): BadgeTone {
  const upper = (mode || "UNKNOWN").toUpperCase();
  if (upper === "ONSITE") return "danger";
  if (upper === "HYBRID") return "warning";
  return "neutral";
}

export default function JobDetailPage() {
  const params = useParams<{ id: string }>();
  const jobId = params?.id ? String(params.id) : "";
  const operatorTimezone = useOperatorTimezone();
  const tzAbbr = getTimezoneAbbreviation(operatorTimezone);

  const [job, setJob] = useState<JobDetail | null>(null);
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

  // Manual Disposition Override dialog state
  const [overrideTarget, setOverrideTarget] = useState<JobDisposition | null>(null);
  const [overrideSubmitting, setOverrideSubmitting] = useState(false);
  const [overrideError, setOverrideError] = useState<string | null>(null);

  // Archive dialog state
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archiveSubmitting, setArchiveSubmitting] = useState(false);
  const [archiveError, setArchiveError] = useState<string | null>(null);

  // Reanalyze state
  const [reanalyzing, setReanalyzing] = useState(false);

  // Contact validation state
  const [validatingContactId, setValidatingContactId] = useState<string | null>(null);

  // Operator notes state
  const [noteText, setNoteText] = useState("");
  const [addingNote, setAddingNote] = useState(false);
  const [noteError, setNoteError] = useState<string | null>(null);

  const loadJob = useCallback(async () => {
    if (!jobId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.jobs.get(jobId);
      setJob(res.data);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load job record." });
      }
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    void loadJob();
  }, [loadJob]);

  async function handleConfirmOverride(reason: string) {
    if (!job || !overrideTarget) return;
    setOverrideSubmitting(true);
    setOverrideError(null);
    try {
      const res = await apiClient.jobs.updateDisposition(job.id, {
        disposition: overrideTarget,
        reason,
      });
      setJob(res.data);
      setOverrideTarget(null);
      setActionBanner({
        tone: "success",
        message: `Manual disposition updated to ${overrideTarget}. Original score preserved.`,
      });
    } catch (err) {
      setOverrideError(
        err instanceof ApiClientError ? err.message : "Failed to override disposition."
      );
    } finally {
      setOverrideSubmitting(false);
    }
  }

  async function handleConfirmArchive(reason: string) {
    if (!job) return;
    setArchiveSubmitting(true);
    setArchiveError(null);
    try {
      const res = await apiClient.jobs.archive(job.id, { reason });
      setJob(res.data);
      setArchiveOpen(false);
      setActionBanner({
        tone: "success",
        message: "Job archived and removed from active outreach triage.",
      });
    } catch (err) {
      setArchiveError(
        err instanceof ApiClientError ? err.message : "Failed to archive job."
      );
    } finally {
      setArchiveSubmitting(false);
    }
  }

  async function handleReanalyze() {
    if (!job) return;
    setReanalyzing(true);
    setActionBanner(null);
    try {
      await apiClient.jobs.reanalyze(job.id, {
        reason: "Operator requested reanalysis from Job Detail S04",
      });
      setActionBanner({
        tone: "success",
        message: "Reanalysis task enqueued for the next AI worker batch.",
      });
      await loadJob();
    } catch (err) {
      setActionBanner({
        tone: "danger",
        message:
          err instanceof ApiClientError ? err.message : "Failed to enqueue reanalysis.",
      });
    } finally {
      setReanalyzing(false);
    }
  }

  async function handleValidateContact(contactId: string) {
    if (!job) return;
    setValidatingContactId(contactId);
    setActionBanner(null);
    try {
      await apiClient.jobs.validateContact(job.id, contactId);
      await loadJob();
      setActionBanner({
        tone: "success",
        message: "Contact syntax and domain validation completed.",
      });
    } catch (err) {
      setActionBanner({
        tone: "danger",
        message:
          err instanceof ApiClientError ? err.message : "Contact validation failed.",
      });
    } finally {
      setValidatingContactId(null);
    }
  }

  async function handleAddNote(e: React.FormEvent) {
    e.preventDefault();
    if (!job) return;
    const cleaned = noteText.trim();
    if (cleaned.length < 2) {
      setNoteError("Enter at least 2 characters for an operator note.");
      return;
    }
    setAddingNote(true);
    setNoteError(null);
    try {
      const res = await apiClient.jobs.addNote(job.id, cleaned);
      setJob((prev) =>
        prev ? { ...prev, notes: [res.data, ...(prev.notes || [])] } : prev
      );
      setNoteText("");
    } catch (err) {
      setNoteError(
        err instanceof ApiClientError ? err.message : "Failed to save note."
      );
    } finally {
      setAddingNote(false);
    }
  }

  const safeCanonicalUrl = job ? sanitizeExternalUrl(job.canonical_url) : null;
  const latestScore = job?.latest_score || (job?.scores && job.scores[0]) || null;
  const analyses: JobAnalysisItem[] = job?.analyses || [];
  const deepAnalysis =
    analyses.find((a) => a.analysis_kind === "DEEP_ANALYSIS") ?? null;
  const initialAnalysis =
    analyses.find((a) => a.analysis_kind === "INITIAL_BATCH") ?? null;
  const fallbackAnalysis =
    !deepAnalysis && !initialAnalysis && analyses.length > 0 ? analyses[0] : null;
  const deepResult = (deepAnalysis?.result_json || {}) as DeepAnalysisResult &
    Record<string, unknown>;
  const initialResult = ((initialAnalysis ?? fallbackAnalysis)?.result_json ||
    {}) as InitialBatchAnalysisResult & Record<string, unknown>;

  const initialRequiredSkills = parseRequiredSkills(initialResult.required_skills);
  const initialDeliverables = parseStringList(initialResult.deliverables);
  const initialCapabilityMatches = parseCapabilityMatches(
    initialResult.capability_matches
  );
  const initialRisks = parseRisks(initialResult.risks);
  const initialMissingInfo = parseStringList(initialResult.missing_information);
  const initialFreelanceEvidence = parseStringList(
    initialResult.freelance_evidence
  );
  const initialEmploymentEvidence = parseStringList(
    initialResult.employment_evidence
  );
  const initialOnsiteTravelEvidence = parseStringList(
    initialResult.onsite_travel_evidence
  );
  const initialOngoingResponsibilities = parseStringList(
    initialResult.ongoing_responsibilities
  );
  const initialLocationEvidence = parseStringList(
    initialResult.location_evidence
  );

  const deepSkillGaps = parseStringList(deepResult.skill_gaps);
  const deepDeliveryRisks = parseStringList(deepResult.delivery_risks);
  const deepClarificationQuestions = parseStringList(
    deepResult.clarification_questions
  );

  return (
    <div className="space-y-5">
      <div className="flex items-center gap-2 text-xs text-muted">
        <Link
          href="/jobs"
          className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
        >
          <IconChevronLeft size={14} />
          <span>Back to Jobs Explorer</span>
        </Link>
        <span>/</span>
        <span className="font-mono">{sanitizeText(jobId)}</span>
      </div>

      {error ? (
        <ErrorBanner
          title="Unable to load job detail"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadJob()}
        />
      ) : null}

      {loading && !job ? (
        <LoadingSkeleton rows={7} label="Loading job evidence and analysis…" />
      ) : null}

      {job ? (
        <>
          <PageHeader
            title={sanitizeText(job.title)}
            description={`Source: ${sanitizeText(job.source_name)} · Discovered ${formatUtcToLocal(job.discovered_at, operatorTimezone)}`}
            badge={
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge tone={dispositionTone(job.disposition)} mono>
                  {typeof job.total_score === "number"
                    ? `${job.total_score.toFixed(0)}/100`
                    : "UNSCORED"}{" "}
                  · {sanitizeText(job.disposition || "PENDING")}
                </StatusBadge>
                <StatusBadge tone="neutral" mono>
                  {sanitizeText(job.lifecycle_status)}
                </StatusBadge>
                <StatusBadge tone={contactTone(job.contact_status)} mono>
                  {sanitizeText(job.contact_status)}
                </StatusBadge>
              </div>
            }
            actions={
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setOverrideTarget("PRIORITY")}
                  className="btn btn-primary btn-sm"
                >
                  Mark Priority
                </button>
                <button
                  type="button"
                  onClick={() => setOverrideTarget("REVIEW")}
                  className="btn btn-secondary btn-sm"
                >
                  Mark Review
                </button>
                <button
                  type="button"
                  onClick={() => setOverrideTarget("REJECT")}
                  className="btn btn-secondary btn-sm text-danger"
                >
                  Reject
                </button>
                <button
                  type="button"
                  disabled={reanalyzing}
                  onClick={() => void handleReanalyze()}
                  className="btn btn-secondary btn-sm w-28"
                >
                  <IconRefresh
                    size={13}
                    className={reanalyzing ? "animate-spin" : ""}
                  />
                  <span>{reanalyzing ? "Queuing…" : "Reanalyze"}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setArchiveOpen(true)}
                  className="btn btn-ghost btn-sm"
                >
                  <IconArchive size={13} />
                  <span>Archive</span>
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

          {/* Signal Desk Signature Move: Split-pane Evidence vs AI Analysis & Score */}
          <div className="grid gap-5 lg:grid-cols-12">
            {/* LEFT PANE: Source Summary, Raw Plain-Text Description, Immutable Evidence, Freshness */}
            <div className="space-y-5 lg:col-span-6">
              <section
                aria-label="Normalized job summary and source link"
                className="panel p-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
                  <h2 className="t-h3">Source & Normalized Details</h2>
                  {safeCanonicalUrl ? (
                    <a
                      href={safeCanonicalUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-secondary btn-sm no-underline"
                    >
                      <span>Open Original Source</span>
                      <IconExternalLink size={13} />
                    </a>
                  ) : (
                    <StatusBadge tone="danger" mono>
                      Blocked / Invalid URL
                    </StatusBadge>
                  )}
                </div>

                <dl className="mt-3 grid grid-cols-2 gap-3 text-xs sm:grid-cols-3">
                  <div>
                    <dt className="t-caption">Engagement Model</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.engagement_model || job.engagement_type || "UNKNOWN")}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Employment Term</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.employment_term || "UNKNOWN")}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Scope Type</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.scope_type || "UNKNOWN")}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Duration Bucket</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.duration_bucket || "UNKNOWN")}
                      {job.duration_label
                        ? ` (${sanitizeText(job.duration_label)})`
                        : ""}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Delivery Mode</dt>
                    <dd className="mt-0.5">
                      {(() => {
                        const dMode = (
                          job.delivery_mode ||
                          job.remote_status ||
                          "UNKNOWN"
                        ).toUpperCase();
                        return dMode === "ONSITE" || dMode === "HYBRID" ? (
                          <StatusBadge tone={deliveryTone(dMode)} mono>
                            {sanitizeText(dMode)}
                          </StatusBadge>
                        ) : (
                          <span className="t-mono text-ink">
                            {sanitizeText(dMode)}
                          </span>
                        );
                      })()}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Demand Type</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.demand_type)}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Eligibility Gate</dt>
                    <dd className="mt-0.5 flex flex-wrap items-center gap-1.5">
                      {job.eligibility_status ? (
                        <StatusBadge
                          tone={eligibilityTone(job.eligibility_status)}
                          mono
                        >
                          {sanitizeText(job.eligibility_status)}
                        </StatusBadge>
                      ) : (
                        <span className="t-mono text-muted">PENDING</span>
                      )}
                      {typeof job.classification_confidence === "number" ? (
                        <span className="t-mono text-muted">
                          ({(job.classification_confidence * 100).toFixed(0)}%)
                        </span>
                      ) : null}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Country / Location</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.country_code || "UNKNOWN")}{" "}
                      {job.location_text
                        ? `(${sanitizeText(job.location_text)})`
                        : ""}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Budget Status</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {sanitizeText(job.budget_status)}
                      {job.budget_label
                        ? ` (${sanitizeText(job.budget_label)})`
                        : ""}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Legacy Engagement</dt>
                    <dd className="t-mono mt-0.5 text-muted">
                      {sanitizeText(job.engagement_type)}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">External ID</dt>
                    <dd className="t-mono mt-0.5 truncate text-muted">
                      {sanitizeText(job.external_id || "—")}
                    </dd>
                  </div>
                </dl>

                {(job.eligibility_reason_codes &&
                  job.eligibility_reason_codes.length > 0) ||
                job.classification_reason ? (
                  <div className="mt-3 space-y-2 border-t border-border pt-3 text-xs">
                    {job.eligibility_reason_codes &&
                    job.eligibility_reason_codes.length > 0 ? (
                      <div>
                        <span className="t-caption block">
                          Eligibility Reason Codes
                        </span>
                        <div className="mt-1 flex flex-wrap gap-1.5">
                          {job.eligibility_reason_codes.map((code, idx) => (
                            <StatusBadge
                              key={`elig-code-${idx}`}
                              tone={eligibilityTone(job.eligibility_status)}
                              mono
                            >
                              {sanitizeText(code)}
                            </StatusBadge>
                          ))}
                        </div>
                      </div>
                    ) : null}
                    {job.classification_reason ? (
                      <div>
                        <span className="t-caption block">
                          Classification Rationale
                        </span>
                        <p className="mt-0.5 text-ink">
                          {sanitizeText(job.classification_reason)}
                        </p>
                      </div>
                    ) : null}
                  </div>
                ) : null}

                <div className="mt-4 border-t border-border pt-3">
                  <p className="t-caption mb-1.5">
                    Sanitized Job Description (Plain Text)
                  </p>
                  <div className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-sm border border-border bg-bg p-3 text-sm leading-relaxed text-ink">
                    {sanitizeText(job.description) || "No description captured."}
                  </div>
                </div>
              </section>

              {/* Immutable job_evidence Spans */}
              <section
                aria-label="Immutable job evidence spans"
                className="panel p-4"
              >
                <div className="flex items-center justify-between border-b border-border pb-3">
                  <div>
                    <h2 className="t-h3">Immutable Source Evidence</h2>
                    <p className="t-small">
                      Quoted spans captured directly from raw records before AI
                      synthesis.
                    </p>
                  </div>
                  <StatusBadge tone="info" mono>
                    {job.evidences.length} SPANS
                  </StatusBadge>
                </div>

                {job.evidences.length === 0 ? (
                  <div className="mt-3">
                    <EmptyState
                      title="No evidence spans recorded"
                      description="This job does not yet have linked job_evidence spans."
                    />
                  </div>
                ) : (
                  <ul className="mt-3 space-y-2.5">
                    {job.evidences.map((ev) => {
                      const safeEvUrl = sanitizeExternalUrl(ev.source_url);
                      return (
                        <li
                          key={ev.id}
                          className="rounded-sm border border-border bg-bg p-3"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <StatusBadge tone="primary" mono>
                                {sanitizeText(ev.field_name)}
                              </StatusBadge>
                              <span className="font-mono text-xs text-muted">
                                {sanitizeText(ev.evidence_type)}
                              </span>
                            </div>
                            <span className="font-mono text-xs text-muted">
                              conf: {(ev.confidence * 100).toFixed(0)}% ·{" "}
                              {formatUtcToLocal(ev.observed_at, operatorTimezone)}
                            </span>
                          </div>
                          <blockquote className="mt-2 whitespace-pre-wrap border-l-2 border-primary pl-3 font-mono text-xs leading-relaxed text-ink">
                            {sanitizeText(ev.quoted_text)}
                          </blockquote>
                          {safeEvUrl ? (
                            <div className="mt-2">
                              <a
                                href={safeEvUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex items-center gap-1 font-mono text-xs text-primary hover:underline"
                              >
                                <span>{sanitizeText(safeEvUrl)}</span>
                                <IconExternalLink size={11} />
                              </a>
                            </div>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              {/* Freshness & Availability */}
              <section
                aria-label="Freshness and hiring availability"
                className="panel p-4"
              >
                <h2 className="t-h3 border-b border-border pb-3">
                  Freshness & Availability
                </h2>
                <dl className="mt-3 grid grid-cols-2 gap-3 text-xs sm:grid-cols-3">
                  <div>
                    <dt className="t-caption">Hiring Status</dt>
                    <dd className="t-mono mt-0.5 font-semibold text-ink">
                      {sanitizeText(job.hiring_status)}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Availability Confidence</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {(job.availability_confidence * 100).toFixed(1)}%
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Applications</dt>
                    <dd className="t-mono mt-0.5 text-ink">
                      {typeof job.application_count === "number"
                        ? job.application_count
                        : "UNKNOWN"}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Posted At ({tzAbbr})</dt>
                    <dd className="t-mono mt-0.5 text-muted">
                      {formatUtcToLocal(job.posted_at, operatorTimezone)}
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Last Verified</dt>
                    <dd className="t-mono mt-0.5 text-muted">
                      {formatRelativeAge(job.last_verified_at)} (
                      {formatUtcToLocal(job.last_verified_at, operatorTimezone)})
                    </dd>
                  </div>
                  <div>
                    <dt className="t-caption">Next Re-check</dt>
                    <dd className="t-mono mt-0.5 text-muted">
                      {formatUtcToLocal(job.next_check_at, operatorTimezone)}
                    </dd>
                  </div>
                </dl>
              </section>
            </div>

            {/* RIGHT PANE: AI Analysis, 6-Component Score, Contact Evidence, Notes, Audit */}
            <div className="space-y-5 lg:col-span-6">
              {/* 6-Component Score Breakdown */}
              <section
                aria-label="Deterministic 6-component score breakdown"
                className="panel p-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
                  <div>
                    <h2 className="t-h3">6-Component Score Breakdown</h2>
                    <p className="t-small">
                      Deterministic rule version:{" "}
                      <span className="t-mono">
                        {sanitizeText(latestScore?.score_version || "—")}
                      </span>
                    </p>
                  </div>
                  {latestScore ? (
                    <StatusBadge
                      tone={dispositionTone(latestScore.disposition)}
                      mono
                    >
                      {latestScore.total_score.toFixed(1)} / 100 ·{" "}
                      {sanitizeText(latestScore.disposition)}
                    </StatusBadge>
                  ) : null}
                </div>

                {latestScore?.is_manual_override ? (
                  <div className="mt-3 rounded-sm border border-warning/40 bg-warning-soft/50 p-3 text-xs">
                    <p className="font-semibold text-warning">
                      Manual Disposition Override Active (by{" "}
                      {sanitizeText(latestScore.overridden_by || "operator")})
                    </p>
                    <p className="mt-1 text-ink">
                      Reason:{" "}
                      {sanitizeText(
                        latestScore.override_reason || "No reason provided"
                      )}
                    </p>
                  </div>
                ) : null}

                {!latestScore ? (
                  <div className="mt-3">
                    <EmptyState
                      title="Score breakdown not yet computed"
                      description="Deterministic scoring runs after AI extraction completes."
                    />
                  </div>
                ) : (
                  <div className="mt-3 space-y-2.5">
                    {[
                      {
                        label: "Skill / Capability Fit",
                        value: latestScore.skill_fit_score,
                        max: 30,
                      },
                      {
                        label: "Scope & Clarity",
                        value: latestScore.scope_score,
                        max: 20,
                      },
                      {
                        label: "Demand Signal",
                        value: latestScore.demand_score,
                        max: 15,
                      },
                      {
                        label: "Budget Transparency",
                        value: latestScore.budget_score,
                        max: 15,
                      },
                      {
                        label: "Contact Readiness",
                        value: latestScore.contact_score,
                        max: 10,
                      },
                      {
                        label: "Delivery Fit",
                        value: latestScore.delivery_fit_score,
                        max: 10,
                      },
                    ].map((comp) => {
                      const pctVal = Math.max(
                        0,
                        Math.min(100, (comp.value / comp.max) * 100)
                      );
                      return (
                        <div key={comp.label}>
                          <div className="flex items-center justify-between text-xs">
                            <span className="font-medium text-ink">
                              {comp.label}
                            </span>
                            <span className="t-mono text-ink">
                              {comp.value.toFixed(1)} / {comp.max}
                            </span>
                          </div>
                          <div className="mt-1 h-2 w-full overflow-hidden rounded-sm bg-surface-alt">
                            <div
                              className="h-full bg-primary"
                              style={{ width: `${pctVal}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>

              {/* AI Analysis & Capability Match (DEEP_ANALYSIS + INITIAL_BATCH) */}
              <section
                aria-label="AI analysis and capability gaps"
                className="panel p-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
                  <h2 className="t-h3">AI Analysis & Capability Match</h2>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {deepAnalysis ? (
                      <StatusBadge tone="primary" mono>
                        DEEP · conf {(deepAnalysis.confidence * 100).toFixed(0)}%
                      </StatusBadge>
                    ) : null}
                    {initialAnalysis ? (
                      <StatusBadge tone="info" mono>
                        INITIAL · conf {(initialAnalysis.confidence * 100).toFixed(0)}%
                      </StatusBadge>
                    ) : null}
                    {fallbackAnalysis ? (
                      <StatusBadge tone="info" mono>
                        {sanitizeText(fallbackAnalysis.analysis_kind)} · conf{" "}
                        {(fallbackAnalysis.confidence * 100).toFixed(0)}%
                      </StatusBadge>
                    ) : null}
                  </div>
                </div>

                {analyses.length === 0 ? (
                  <div className="mt-3">
                    <EmptyState
                      title="No AI analysis stored"
                      description="Use Reanalyze above to queue this job for Gemini structured extraction."
                    />
                  </div>
                ) : (
                  <div className="mt-3 space-y-5 text-sm">
                    {/* DEEP_ANALYSIS Section */}
                    {deepAnalysis ? (
                      <div className="space-y-3 rounded-sm border border-primary/25 bg-bg p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
                          <div>
                            <p className="t-caption text-primary">
                              Deep Analysis (Non-Committal Proposal & Scope)
                            </p>
                            <div className="mt-0.5 flex flex-wrap gap-2 font-mono text-[11px] text-muted">
                              <span>model: {sanitizeText(deepAnalysis.model)}</span>
                              <span>|</span>
                              <span>prompt: {sanitizeText(deepAnalysis.prompt_version)}</span>
                              <span>|</span>
                              <span>schema: {sanitizeText(deepAnalysis.schema_version)}</span>
                            </div>
                          </div>
                          {typeof deepResult.recommended_action === "string" ? (
                            <StatusBadge
                              tone={recommendedActionTone(deepResult.recommended_action)}
                              mono
                            >
                              ACTION: {sanitizeText(deepResult.recommended_action).toUpperCase()}
                            </StatusBadge>
                          ) : null}
                        </div>

                        {typeof deepResult.deliverables_summary === "string" &&
                        deepResult.deliverables_summary.trim() ? (
                          <div>
                            <p className="t-caption">Deliverables Summary</p>
                            <p className="mt-1 whitespace-pre-wrap text-ink">
                              {sanitizeText(deepResult.deliverables_summary)}
                            </p>
                          </div>
                        ) : null}

                        {typeof deepResult.implementation_scope === "string" &&
                        deepResult.implementation_scope.trim() ? (
                          <div>
                            <p className="t-caption">Implementation Scope</p>
                            <p className="mt-1 whitespace-pre-wrap text-ink">
                              {sanitizeText(deepResult.implementation_scope)}
                            </p>
                          </div>
                        ) : null}

                        {deepSkillGaps.length > 0 || deepDeliveryRisks.length > 0 ? (
                          <div className="rounded-sm border border-warning/40 bg-warning-soft/40 p-3">
                            <p className="t-caption text-warning">
                              Skill Gaps & Delivery Risks
                            </p>
                            {deepSkillGaps.length > 0 ? (
                              <div className="mt-1.5">
                                <p className="font-mono text-[11px] font-semibold text-ink">
                                  Skill Gaps
                                </p>
                                <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                                  {deepSkillGaps.map((g, idx) => (
                                    <li key={`deep-gap-${idx}`}>{g}</li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}
                            {deepDeliveryRisks.length > 0 ? (
                              <div className="mt-2">
                                <p className="font-mono text-[11px] font-semibold text-ink">
                                  Delivery Risks
                                </p>
                                <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                                  {deepDeliveryRisks.map((r, idx) => (
                                    <li key={`deep-risk-${idx}`}>{r}</li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}
                          </div>
                        ) : null}

                        {deepClarificationQuestions.length > 0 ? (
                          <div>
                            <p className="t-caption">Clarification Questions</p>
                            <ol className="mt-1 list-decimal space-y-1 pl-5 text-xs text-ink">
                              {deepClarificationQuestions.map((q, idx) => (
                                <li key={`clarify-${idx}`}>{q}</li>
                              ))}
                            </ol>
                          </div>
                        ) : null}

                        {typeof deepResult.proposal_outline === "string" &&
                        deepResult.proposal_outline.trim() ? (
                          <div>
                            <p className="t-caption">
                              Proposal Outline (Non-Committal Technical Approach)
                            </p>
                            <div className="mt-1 whitespace-pre-wrap rounded-sm border border-border bg-surface p-3 font-mono text-xs leading-relaxed text-ink">
                              {sanitizeText(deepResult.proposal_outline)}
                            </div>
                          </div>
                        ) : null}
                      </div>
                    ) : null}

                    {/* INITIAL_BATCH Section */}
                    {(initialAnalysis || fallbackAnalysis) ? (
                      <div className="space-y-3 rounded-sm border border-border bg-bg p-3.5">
                        {(() => {
                          const srcAnalysis = initialAnalysis ?? fallbackAnalysis!;
                          return (
                            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
                              <div>
                                <p className="t-caption">
                                  Initial Batch Extraction ({sanitizeText(srcAnalysis.analysis_kind)})
                                </p>
                                <div className="mt-0.5 flex flex-wrap gap-2 font-mono text-[11px] text-muted">
                                  <span>model: {sanitizeText(srcAnalysis.model)}</span>
                                  <span>|</span>
                                  <span>prompt: {sanitizeText(srcAnalysis.prompt_version)}</span>
                                  <span>|</span>
                                  <span>schema: {sanitizeText(srcAnalysis.schema_version)}</span>
                                </div>
                              </div>
                              {typeof initialResult.demand_type === "string" ? (
                                <StatusBadge tone="info" mono>
                                  DEMAND: {sanitizeText(initialResult.demand_type).toUpperCase()}
                                </StatusBadge>
                              ) : null}
                            </div>
                          );
                        })()}

                        {typeof initialResult.scope_summary === "string" &&
                        initialResult.scope_summary.trim() ? (
                          <div>
                            <p className="t-caption">Scope Summary</p>
                            <p className="mt-1 whitespace-pre-wrap text-ink">
                              {sanitizeText(initialResult.scope_summary)}
                            </p>
                          </div>
                        ) : null}

                        {(initialResult.engagement_model ||
                          initialResult.employment_term ||
                          initialResult.delivery_mode ||
                          initialResult.scope_type ||
                          initialResult.duration_bucket ||
                          initialResult.classification_reason) ? (
                          <div className="space-y-2 rounded-sm border border-border bg-surface p-2.5 text-xs">
                            <p className="t-caption">
                              6-Dimension Opportunity Classification
                            </p>
                            <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                              <div>
                                <dt className="t-caption">Engagement Model</dt>
                                <dd className="t-mono mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.engagement_model || "UNKNOWN"
                                  )}
                                </dd>
                              </div>
                              <div>
                                <dt className="t-caption">Employment Term</dt>
                                <dd className="t-mono mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.employment_term || "UNKNOWN"
                                  )}
                                </dd>
                              </div>
                              <div>
                                <dt className="t-caption">Delivery Mode</dt>
                                <dd className="t-mono mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.delivery_mode ||
                                      initialResult.remote_status ||
                                      "UNKNOWN"
                                  )}
                                </dd>
                              </div>
                              <div>
                                <dt className="t-caption">Scope Type</dt>
                                <dd className="t-mono mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.scope_type || "UNKNOWN"
                                  )}
                                </dd>
                              </div>
                              <div>
                                <dt className="t-caption">Duration Bucket</dt>
                                <dd className="t-mono mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.duration_bucket || "UNKNOWN"
                                  )}
                                </dd>
                              </div>
                              <div>
                                <dt className="t-caption">Demand Type</dt>
                                <dd className="t-mono mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.demand_type || "UNKNOWN"
                                  )}
                                </dd>
                              </div>
                            </dl>
                            {typeof initialResult.classification_reason ===
                              "string" &&
                            initialResult.classification_reason.trim() ? (
                              <div className="border-t border-border pt-2">
                                <span className="t-caption block">
                                  Classification Reason
                                </span>
                                <p className="mt-0.5 text-ink">
                                  {sanitizeText(
                                    initialResult.classification_reason
                                  )}
                                </p>
                              </div>
                            ) : null}
                          </div>
                        ) : null}

                        {initialFreelanceEvidence.length > 0 ? (
                          <div className="rounded-sm border border-success/30 bg-success-soft/30 p-3">
                            <p className="t-caption text-success">
                              Freelance Evidence
                            </p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialFreelanceEvidence.map((item, idx) => (
                                <li key={`freelance-ev-${idx}`}>
                                  {sanitizeText(item)}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialEmploymentEvidence.length > 0 ? (
                          <div className="rounded-sm border border-danger/30 bg-danger-soft/40 p-3">
                            <p className="t-caption text-danger">
                              Employment Signals
                            </p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialEmploymentEvidence.map((item, idx) => (
                                <li key={`emp-ev-${idx}`}>
                                  {sanitizeText(item)}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialOnsiteTravelEvidence.length > 0 ? (
                          <div className="rounded-sm border border-danger/30 bg-danger-soft/40 p-3">
                            <p className="t-caption text-danger">
                              Onsite / Travel Evidence
                            </p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialOnsiteTravelEvidence.map((item, idx) => (
                                <li key={`onsite-ev-${idx}`}>
                                  {sanitizeText(item)}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialOngoingResponsibilities.length > 0 ? (
                          <div className="rounded-sm border border-warning/40 bg-warning-soft/40 p-3">
                            <p className="t-caption text-warning">
                              Ongoing Responsibilities
                            </p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialOngoingResponsibilities.map(
                                (item, idx) => (
                                  <li key={`ongoing-resp-${idx}`}>
                                    {sanitizeText(item)}
                                  </li>
                                )
                              )}
                            </ul>
                          </div>
                        ) : null}

                        {initialLocationEvidence.length > 0 ? (
                          <div className="rounded-sm border border-border bg-surface p-3">
                            <p className="t-caption">Location Evidence</p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialLocationEvidence.map((item, idx) => (
                                <li key={`loc-ev-${idx}`}>
                                  {sanitizeText(item)}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialRequiredSkills.length > 0 ? (
                          <div>
                            <p className="t-caption">Required Skills</p>
                            <ul className="mt-1.5 flex flex-wrap gap-2">
                              {initialRequiredSkills.map((skill, idx) => (
                                <li
                                  key={`${skill.name}-${idx}`}
                                  className="inline-flex items-center gap-1.5 rounded-sm border border-border bg-surface px-2 py-1 text-xs"
                                >
                                  <span className="font-medium text-ink">{skill.name}</span>
                                  <StatusBadge tone={importanceTone(skill.importance)} mono>
                                    {skill.importance}
                                  </StatusBadge>
                                  {skill.evidence_ids.length > 0 ? (
                                    <span className="font-mono text-[11px] text-muted">
                                      [{skill.evidence_ids.length} ev]
                                    </span>
                                  ) : null}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialDeliverables.length > 0 ? (
                          <div>
                            <p className="t-caption">Extracted Deliverables</p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialDeliverables.map((d, idx) => (
                                <li key={`deliv-${idx}`}>{d}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialCapabilityMatches.length > 0 ? (
                          <div>
                            <p className="t-caption text-success">
                              Capability Matches
                            </p>
                            <ul className="mt-1.5 space-y-2">
                              {initialCapabilityMatches.map((match, idx) => (
                                <li
                                  key={`${match.capability_id}-${idx}`}
                                  className="rounded-sm border border-border bg-surface p-2.5 text-xs"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <code className="t-mono font-semibold text-ink">
                                      {match.capability_id}
                                    </code>
                                    <StatusBadge tone={fitTone(match.fit)} mono>
                                      FIT: {match.fit.toUpperCase()}
                                    </StatusBadge>
                                  </div>
                                  {match.reason ? (
                                    <p className="mt-1 text-muted">{match.reason}</p>
                                  ) : null}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialRisks.length > 0 ? (
                          <div>
                            <p className="t-caption text-danger">Identified Risks</p>
                            <ul className="mt-1.5 space-y-1.5">
                              {initialRisks.map((risk, idx) => (
                                <li
                                  key={`${risk.type}-${idx}`}
                                  className="flex flex-wrap items-center justify-between gap-2 rounded-sm border border-border bg-surface px-2.5 py-2 text-xs"
                                >
                                  <div className="flex flex-wrap items-center gap-2">
                                    <StatusBadge tone={severityTone(risk.severity)} mono>
                                      {risk.severity.toUpperCase()}
                                    </StatusBadge>
                                    <span className="font-medium text-ink">
                                      {risk.type}
                                    </span>
                                  </div>
                                  {risk.evidence_ids.length > 0 ? (
                                    <span className="font-mono text-[11px] text-muted">
                                      ev: {risk.evidence_ids.join(", ")}
                                    </span>
                                  ) : null}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {initialMissingInfo.length > 0 ? (
                          <div className="rounded-sm border border-warning/40 bg-warning-soft/40 p-3">
                            <p className="t-caption text-warning">
                              Missing Information
                            </p>
                            <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-ink">
                              {initialMissingInfo.map((item, idx) => (
                                <li key={`missing-${idx}`}>{item}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                )}
              </section>

              {/* Contact Evidence */}
              <section aria-label="Contact evidence" className="panel p-4">
                <div className="flex items-center justify-between border-b border-border pb-3">
                  <div>
                    <h2 className="t-h3">Contact Discovery & Evidence</h2>
                    <p className="t-small">
                      Zero guessed emails; only evidence-backed public contacts.
                    </p>
                  </div>
                  <StatusBadge tone={contactTone(job.contact_status)} mono>
                    {sanitizeText(job.contact_status)}
                  </StatusBadge>
                </div>

                {job.contacts.length === 0 ? (
                  <div className="mt-3">
                    <EmptyState
                      title="No public contact email extracted"
                      description="Jobs without an evidence-backed email remain PLATFORM_ONLY and never enter Gmail outreach."
                    />
                  </div>
                ) : (
                  <ul className="mt-3 space-y-2.5">
                    {job.contacts.map((contact) => {
                      const safeContactUrl = sanitizeExternalUrl(
                        contact.evidence_url
                      );
                      return (
                        <li
                          key={contact.id}
                          className="rounded-sm border border-border bg-bg p-3 text-xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <StatusBadge
                                tone={contactTone(contact.contact_status)}
                                mono
                              >
                                {sanitizeText(contact.contact_status)}
                              </StatusBadge>
                              <span className="t-mono font-semibold text-ink">
                                {sanitizeText(
                                  contact.email_address || "Platform contact only"
                                )}
                              </span>
                            </div>
                            <button
                              type="button"
                              disabled={validatingContactId === contact.id}
                              onClick={() => void handleValidateContact(contact.id)}
                              className="btn btn-secondary btn-sm w-28"
                            >
                              {validatingContactId === contact.id
                                ? "Validating…"
                                : "Re-validate"}
                            </button>
                          </div>

                          <div className="mt-1.5 text-muted">
                            {contact.contact_name ? (
                              <span>
                                Name: {sanitizeText(contact.contact_name)}{" "}
                                {contact.contact_role
                                  ? `(${sanitizeText(contact.contact_role)})`
                                  : ""}{" "}
                                ·{" "}
                              </span>
                            ) : null}
                            <span>
                              Method:{" "}
                              {sanitizeText(
                                contact.verification_method || "not_run"
                              )}{" "}
                              · Verified: {formatUtcToLocal(contact.verified_at, operatorTimezone)}
                            </span>
                          </div>

                          {contact.evidence_text ? (
                            <p className="mt-1.5 whitespace-pre-wrap rounded-sm border border-border bg-surface p-2 font-mono text-ink">
                              {sanitizeText(contact.evidence_text)}
                            </p>
                          ) : null}

                          {safeContactUrl ? (
                            <a
                              href={safeContactUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="mt-1.5 inline-flex items-center gap-1 font-mono text-primary hover:underline"
                            >
                              <span>{sanitizeText(safeContactUrl)}</span>
                              <IconExternalLink size={11} />
                            </a>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              {/* Operator Notes */}
              <section aria-label="Operator notes" className="panel p-4">
                <h2 className="t-h3 border-b border-border pb-3">
                  Operator Notes
                </h2>

                <form onSubmit={(e) => void handleAddNote(e)} className="mt-3 space-y-2">
                  <label
                    htmlFor="job-operator-note"
                    className="t-caption block"
                  >
                    Add Internal Note
                  </label>
                  <textarea
                    id="job-operator-note"
                    rows={2}
                    disabled={addingNote}
                    value={noteText}
                    onChange={(e) => setNoteText(e.target.value)}
                    placeholder="Record triage observations, client context, or scope notes…"
                    className="input-field min-h-[4rem] py-2"
                  />
                  {noteError ? (
                    <p role="alert" className="text-xs text-danger">
                      {sanitizeText(noteError)}
                    </p>
                  ) : null}
                  <div className="flex justify-end">
                    <button
                      type="submit"
                      disabled={addingNote}
                      className="btn btn-primary btn-sm w-28"
                    >
                      {addingNote ? "Saving…" : "Save Note"}
                    </button>
                  </div>
                </form>

                {job.notes.length === 0 ? (
                  <p className="t-small mt-3">No operator notes added yet.</p>
                ) : (
                  <ul className="mt-3 divide-y divide-border">
                    {job.notes.map((note) => (
                      <li key={note.id} className="py-2.5 first:pt-0 last:pb-0">
                        <div className="flex items-center justify-between text-xs text-muted">
                          <span className="font-mono font-medium text-ink">
                            {sanitizeText(note.author)}
                          </span>
                          <span className="font-mono">
                            {formatUtcToLocal(note.created_at, operatorTimezone)}
                          </span>
                        </div>
                        <p className="mt-1 whitespace-pre-wrap text-sm text-ink">
                          {sanitizeText(note.note_text)}
                        </p>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          </div>

          <ConfirmDialog
            open={overrideTarget !== null}
            title={`Override Disposition to ${overrideTarget ?? ""}`}
            description="Manual disposition overrides preserve the original automated score breakdown and create an immutable audit event."
            confirmLabel="Apply Override"
            confirmTone={overrideTarget === "REJECT" ? "danger" : "primary"}
            requireReason
            reasonPlaceholder="Explain why you are overriding the automated disposition…"
            isSubmitting={overrideSubmitting}
            error={overrideError}
            onCancel={() => {
              setOverrideTarget(null);
              setOverrideError(null);
            }}
            onConfirm={(reason) => void handleConfirmOverride(reason)}
          />

          <ConfirmDialog
            open={archiveOpen}
            title="Archive Job Record"
            description="Archiving transitions this job to ARCHIVED and removes it from active triage queues without deleting audit or evidence records."
            confirmLabel="Archive Job"
            requireReason
            reasonPlaceholder="Reason for archiving…"
            isSubmitting={archiveSubmitting}
            error={archiveError}
            onCancel={() => {
              setArchiveOpen(false);
              setArchiveError(null);
            }}
            onConfirm={(reason) => void handleConfirmArchive(reason)}
          />
        </>
      ) : null}
    </div>
  );
}
