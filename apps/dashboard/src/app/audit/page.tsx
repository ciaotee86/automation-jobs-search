"use client";

import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { formatUtcToLocal, getTimezoneAbbreviation } from "@/lib/datetime";
import { sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type { ApiMeta, AuditEventRecord } from "@/lib/types";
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

function actorTone(actorType: string): BadgeTone {
  const upper = actorType.toUpperCase();
  if (upper === "OPERATOR") return "primary";
  if (upper === "GATE") return "warning";
  if (upper === "SYSTEM" || upper === "WORKER") return "info";
  return "neutral";
}

interface AppliedAuditQuery {
  actorType: string;
  action: string;
  entityType: string;
  entityId: string;
  correlationId: string;
  page: number;
}

const INITIAL_AUDIT_QUERY: AppliedAuditQuery = {
  actorType: "",
  action: "",
  entityType: "",
  entityId: "",
  correlationId: "",
  page: 1,
};

export default function AuditPage() {
  const operatorTimezone = useOperatorTimezone();
  const tzAbbr = getTimezoneAbbreviation(operatorTimezone);

  const [actorType, setActorType] = useState("");
  const [action, setAction] = useState("");
  const [entityType, setEntityType] = useState("");
  const [entityId, setEntityId] = useState("");
  const [correlationId, setCorrelationId] = useState("");
  const [appliedQuery, setAppliedQuery] =
    useState<AppliedAuditQuery>(INITIAL_AUDIT_QUERY);

  const [events, setEvents] = useState<AuditEventRecord[]>([]);
  const [meta, setMeta] = useState<ApiMeta | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    code?: string;
    requestId?: string;
  } | null>(null);

  const loadAuditEvents = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.audit.list({
        actor_type: appliedQuery.actorType.trim() || undefined,
        action: appliedQuery.action.trim() || undefined,
        entity_type: appliedQuery.entityType.trim() || undefined,
        entity_id: appliedQuery.entityId.trim() || undefined,
        correlation_id: appliedQuery.correlationId.trim() || undefined,
        page: appliedQuery.page,
        page_size: 25,
      });
      setEvents(Array.isArray(res.data) ? res.data : []);
      setMeta(res.meta);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load audit events." });
      }
    } finally {
      setLoading(false);
    }
  }, [appliedQuery]);

  useEffect(() => {
    void loadAuditEvents();
  }, [loadAuditEvents]);

  function handleFilterSubmit(e: React.FormEvent) {
    e.preventDefault();
    setAppliedQuery({
      actorType,
      action,
      entityType,
      entityId,
      correlationId,
      page: 1,
    });
  }

  function handleReset() {
    setActorType("");
    setAction("");
    setEntityType("");
    setEntityId("");
    setCorrelationId("");
    setAppliedQuery({ ...INITIAL_AUDIT_QUERY });
  }

  const page = appliedQuery.page;
  const total = meta?.total ?? events.length;
  const totalPages = meta?.total_pages ?? 1;

  return (
    <div className="space-y-5">
      <PageHeader
        title="Audit Log"
        description="Immutable ledger of operator overrides, policy gate blocks, mode changes, and system transitions."
        badge={
          <StatusBadge tone="primary" mono>
            S11 · Immutable Ledger
          </StatusBadge>
        }
        actions={
          <button
            type="button"
            onClick={() => void loadAuditEvents()}
            disabled={loading}
            className="btn btn-secondary"
          >
            <IconRefresh size={14} className={loading ? "animate-spin" : ""} />
            <span>Refresh</span>
          </button>
        }
      />

      <form
        onSubmit={handleFilterSubmit}
        className="panel space-y-3 p-4"
        aria-label="Audit event filters"
      >
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <div>
            <label htmlFor="audit-actor-type" className="t-caption mb-1 block">
              Actor Type
            </label>
            <select
              id="audit-actor-type"
              value={actorType}
              onChange={(e) => {
                const nextActorType = e.target.value;
                setActorType(nextActorType);
                setAppliedQuery((prev) => ({
                  ...prev,
                  actorType: nextActorType,
                  page: 1,
                }));
              }}
              className="input-field text-xs"
            >
              <option value="">All actors</option>
              <option value="OPERATOR">OPERATOR</option>
              <option value="SYSTEM">SYSTEM</option>
              <option value="GATE">GATE</option>
              <option value="WORKER">WORKER</option>
            </select>
          </div>

          <div>
            <label htmlFor="audit-action" className="t-caption mb-1 block">
              Action
            </label>
            <input
              id="audit-action"
              type="text"
              value={action}
              onChange={(e) => setAction(e.target.value)}
              placeholder="e.g. UPDATE_SETTINGS"
              className="input-field t-mono text-xs"
            />
          </div>

          <div>
            <label htmlFor="audit-entity-type" className="t-caption mb-1 block">
              Entity Type
            </label>
            <input
              id="audit-entity-type"
              type="text"
              value={entityType}
              onChange={(e) => setEntityType(e.target.value)}
              placeholder="job, source, capability…"
              className="input-field t-mono text-xs"
            />
          </div>

          <div>
            <label htmlFor="audit-entity-id" className="t-caption mb-1 block">
              Entity ID
            </label>
            <input
              id="audit-entity-id"
              type="text"
              value={entityId}
              onChange={(e) => setEntityId(e.target.value)}
              placeholder="UUID or global"
              className="input-field t-mono text-xs"
            />
          </div>

          <div>
            <label htmlFor="audit-corr-id" className="t-caption mb-1 block">
              Correlation ID
            </label>
            <input
              id="audit-corr-id"
              type="text"
              value={correlationId}
              onChange={(e) => setCorrelationId(e.target.value)}
              placeholder="Request UUID…"
              className="input-field t-mono text-xs"
            />
          </div>
        </div>

        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={handleReset}
            className="btn btn-ghost btn-sm"
          >
            Reset
          </button>
          <button type="submit" className="btn btn-primary btn-sm">
            Apply Filters
          </button>
        </div>
      </form>

      {error ? (
        <ErrorBanner
          title="Audit log unavailable"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadAuditEvents()}
        />
      ) : null}

      {loading && events.length === 0 ? (
        <LoadingSkeleton rows={6} label="Loading audit events…" />
      ) : null}

      {!loading && !error && events.length === 0 ? (
        <EmptyState
          title="No audit events matched"
          description="Try clearing entity, action, or correlation ID filters to view all immutable state transitions."
          action={
            <button
              type="button"
              onClick={handleReset}
              className="btn btn-secondary btn-sm"
            >
              Clear Filters
            </button>
          }
        />
      ) : null}

      {events.length > 0 ? (
        <section aria-label="Audit events timeline" className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[920px] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                  <th className="px-3 py-2.5 font-medium">Timestamp ({tzAbbr})</th>
                  <th className="px-2.5 py-2.5 font-medium">Actor</th>
                  <th className="px-2.5 py-2.5 font-medium">Action</th>
                  <th className="px-2.5 py-2.5 font-medium">Entity</th>
                  <th className="px-3 py-2.5 font-medium">Reason</th>
                  <th className="px-2.5 py-2.5 font-medium">Correlation ID</th>
                  <th className="px-3 py-2.5 text-right font-medium">Diff</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {events.map((ev) => {
                  const isExpanded = expandedId === ev.id;
                  const hasDiff =
                    ev.before_json !== null &&
                    ev.before_json !== undefined ||
                    (ev.after_json !== null && ev.after_json !== undefined);
                  return (
                    <React.Fragment key={ev.id}>
                      <tr className="align-top hover:bg-surface-alt/50">
                        <td className="t-mono whitespace-nowrap px-3 py-2.5 text-muted">
                          {formatUtcToLocal(ev.created_at, operatorTimezone)}
                        </td>
                        <td className="px-2.5 py-2.5">
                          <div className="flex items-center gap-1.5">
                            <StatusBadge tone={actorTone(ev.actor_type)} mono>
                              {sanitizeText(ev.actor_type)}
                            </StatusBadge>
                            <span className="t-mono text-ink">
                              {sanitizeText(ev.actor_id || "—")}
                            </span>
                          </div>
                        </td>
                        <td className="t-mono px-2.5 py-2.5 font-semibold text-ink">
                          {sanitizeText(ev.action)}
                        </td>
                        <td className="t-mono px-2.5 py-2.5 text-ink">
                          {sanitizeText(ev.entity_type)}:{" "}
                          {sanitizeText(ev.entity_id || "—")}
                        </td>
                        <td className="max-w-[260px] px-3 py-2.5 text-ink">
                          {sanitizeText(ev.reason || "—")}
                        </td>
                        <td className="t-mono max-w-[160px] truncate px-2.5 py-2.5 text-muted">
                          {sanitizeText(ev.correlation_id || "—")}
                        </td>
                        <td className="px-3 py-2.5 text-right">
                          {hasDiff ? (
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedId(isExpanded ? null : ev.id)
                              }
                              className="btn btn-secondary btn-sm"
                            >
                              {isExpanded ? "Hide" : "Inspect"}
                            </button>
                          ) : (
                            <span className="text-muted">—</span>
                          )}
                        </td>
                      </tr>
                      {isExpanded ? (
                        <tr className="bg-surface-alt/40">
                          <td colSpan={7} className="p-3">
                            <div className="grid gap-3 md:grid-cols-2">
                              <div>
                                <p className="t-caption mb-1">Before JSON</p>
                                <pre className="t-mono max-h-60 overflow-auto rounded-sm border border-border bg-surface p-2.5 text-[11px] text-ink">
                                  {sanitizeText(
                                    ev.before_json
                                      ? JSON.stringify(ev.before_json, null, 2)
                                      : "null"
                                  )}
                                </pre>
                              </div>
                              <div>
                                <p className="t-caption mb-1">After JSON</p>
                                <pre className="t-mono max-h-60 overflow-auto rounded-sm border border-border bg-surface p-2.5 text-[11px] text-ink">
                                  {sanitizeText(
                                    ev.after_json
                                      ? JSON.stringify(ev.after_json, null, 2)
                                      : "null"
                                  )}
                                </pre>
                              </div>
                            </div>
                          </td>
                        </tr>
                      ) : null}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between border-t border-border bg-surface-alt/40 px-4 py-2.5 text-xs">
            <span className="font-mono text-muted">
              Page {page} of {totalPages} ({total.toLocaleString()} audit
              events)
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={page <= 1 || loading}
                onClick={() =>
                  setAppliedQuery((prev) => ({
                    ...prev,
                    page: Math.max(1, prev.page - 1),
                  }))
                }
                className="btn btn-secondary btn-sm"
              >
                <IconChevronLeft size={14} />
                <span>Prev</span>
              </button>
              <button
                type="button"
                disabled={page >= totalPages || loading}
                onClick={() =>
                  setAppliedQuery((prev) => ({ ...prev, page: prev.page + 1 }))
                }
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
