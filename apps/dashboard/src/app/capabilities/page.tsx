"use client";

import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { sanitizeText } from "@/lib/sanitize";
import type { CapabilityLevel, CapabilityRecord } from "@/lib/types";
import {
  IconAlertTriangle,
  IconCheckCircle,
  IconEdit,
  IconPlus,
  IconRefresh,
} from "@/components/ui/Icons";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
} from "@/components/ui/StatePanels";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

const LEVELS: CapabilityLevel[] = [
  "L1_PROVEN",
  "L2_AI_ASSISTED",
  "L3_EXPERIMENTAL",
  "L4_OUT_OF_SCOPE",
];

function levelTone(level: CapabilityLevel | string): BadgeTone {
  switch (level) {
    case "L1_PROVEN":
      return "success";
    case "L2_AI_ASSISTED":
      return "primary";
    case "L3_EXPERIMENTAL":
      return "warning";
    case "L4_OUT_OF_SCOPE":
      return "danger";
    default:
      return "neutral";
  }
}

function requiresEvidence(level: CapabilityLevel): boolean {
  return level === "L1_PROVEN" || level === "L2_AI_ASSISTED";
}

export default function CapabilitiesPage() {
  const [capabilities, setCapabilities] = useState<CapabilityRecord[]>([]);
  const [levelFilter, setLevelFilter] = useState<string>("");
  const [activeFilter, setActiveFilter] = useState<string>("");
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

  // Create form state
  const [showCreate, setShowCreate] = useState(false);
  const [cGroup, setCGroup] = useState("");
  const [cName, setCName] = useState("");
  const [cLevel, setCLevel] = useState<CapabilityLevel>("L1_PROVEN");
  const [cEvidence, setCEvidence] = useState("");
  const [cLimitations, setCLimitations] = useState("");
  const [cActive, setCActive] = useState(true);
  const [cReason, setCReason] = useState("Added operator capability entry");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Edit form state
  const [editing, setEditing] = useState<CapabilityRecord | null>(null);
  const [eGroup, setEGroup] = useState("");
  const [eName, setEName] = useState("");
  const [eLevel, setELevel] = useState<CapabilityLevel>("L1_PROVEN");
  const [eEvidence, setEEvidence] = useState("");
  const [eLimitations, setELimitations] = useState("");
  const [eActive, setEActive] = useState(true);
  const [eReason, setEReason] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  const loadCapabilities = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.capabilities.list({
        level: levelFilter || undefined,
        active:
          activeFilter === ""
            ? undefined
            : activeFilter === "true"
            ? true
            : false,
        page: 1,
        page_size: 100,
      });
      setCapabilities(Array.isArray(res.data) ? res.data : []);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load capability matrix." });
      }
    } finally {
      setLoading(false);
    }
  }, [activeFilter, levelFilter]);

  useEffect(() => {
    void loadCapabilities();
  }, [loadCapabilities]);

  function startEdit(cap: CapabilityRecord) {
    setEditing(cap);
    setEGroup(cap.service_group);
    setEName(cap.capability_name);
    setELevel(cap.level);
    setEEvidence(cap.evidence_description || "");
    setELimitations(cap.limitations || "");
    setEActive(cap.active);
    setEReason("");
    setEditError(null);
  }

  async function handleCreateSubmit(e: React.FormEvent) {
    e.preventDefault();
    setCreateError(null);

    if (!cGroup.trim() || !cName.trim()) {
      setCreateError("Service group and capability name are required.");
      return;
    }
    if (requiresEvidence(cLevel)) {
      if (!cEvidence.trim() || !cLimitations.trim()) {
        setCreateError(
          "Both evidence_description and limitations are required for L1_PROVEN and L2_AI_ASSISTED."
        );
        return;
      }
    }
    if (cReason.trim().length < 3) {
      setCreateError("Audit reason must be at least 3 characters.");
      return;
    }

    setCreating(true);
    try {
      await apiClient.capabilities.create({
        service_group: cGroup.trim(),
        capability_name: cName.trim(),
        level: cLevel,
        evidence_description: cEvidence.trim(),
        limitations: cLimitations.trim(),
        active: cActive,
        version: "v1",
        reason: cReason.trim(),
      });
      setShowCreate(false);
      setCGroup("");
      setCName("");
      setCEvidence("");
      setCLimitations("");
      await loadCapabilities();
      setBanner({
        tone: "success",
        message: "Capability entry created and audited.",
      });
    } catch (err) {
      setCreateError(
        err instanceof ApiClientError ? err.message : "Failed to create capability."
      );
    } finally {
      setCreating(false);
    }
  }

  async function handleEditSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!editing) return;
    setEditError(null);

    if (!eGroup.trim() || !eName.trim()) {
      setEditError("Service group and capability name are required.");
      return;
    }
    if (requiresEvidence(eLevel)) {
      if (!eEvidence.trim() || !eLimitations.trim()) {
        setEditError(
          "Both evidence_description and limitations are required for L1_PROVEN and L2_AI_ASSISTED."
        );
        return;
      }
    }
    if (eReason.trim().length < 3) {
      setEditError("Enter an audit reason (min 3 characters) to bump version.");
      return;
    }

    setSavingEdit(true);
    try {
      const updated = await apiClient.capabilities.update(editing.id, {
        service_group: eGroup.trim(),
        capability_name: eName.trim(),
        level: eLevel,
        evidence_description: eEvidence.trim(),
        limitations: eLimitations.trim(),
        active: eActive,
        reason: eReason.trim(),
      });
      setEditing(null);
      await loadCapabilities();
      setBanner({
        tone: "success",
        message: `Updated "${sanitizeText(updated.data.capability_name)}" to ${sanitizeText(updated.data.version)}.`,
      });
    } catch (err) {
      setEditError(
        err instanceof ApiClientError ? err.message : "Failed to update capability."
      );
    } finally {
      setSavingEdit(false);
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="Capability Matrix"
        description="Versioned L1–L4 service delivery catalog. L1_PROVEN and L2_AI_ASSISTED strictly require evidence and explicit limitations."
        badge={
          <StatusBadge tone="primary" mono>
            S09 · Versioned L1–L4
          </StatusBadge>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter by level"
              value={levelFilter}
              onChange={(e) => setLevelFilter(e.target.value)}
              className="input-field h-9 w-auto py-1 text-sm"
            >
              <option value="">All levels</option>
              {LEVELS.map((lvl) => (
                <option key={lvl} value={lvl}>
                  {lvl}
                </option>
              ))}
            </select>
            <select
              aria-label="Filter by active state"
              value={activeFilter}
              onChange={(e) => setActiveFilter(e.target.value)}
              className="input-field h-9 w-auto py-1 text-sm"
            >
              <option value="">All states</option>
              <option value="true">Active only</option>
              <option value="false">Inactive only</option>
            </select>
            <button
              type="button"
              onClick={() => setShowCreate((v) => !v)}
              className="btn btn-primary"
            >
              <IconPlus size={14} />
              <span>Add Capability</span>
            </button>
            <button
              type="button"
              onClick={() => void loadCapabilities()}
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

      {showCreate ? (
        <form
          onSubmit={(e) => void handleCreateSubmit(e)}
          className="panel space-y-3 p-4"
          aria-label="Create capability entry"
        >
          <div className="border-b border-border pb-2.5">
            <h2 className="t-h3">New Capability Entry</h2>
            <p className="t-small">
              AI scoring never auto-upgrades capability levels. Operators own
              L1–L4 definitions.
            </p>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <label htmlFor="cap-c-group" className="t-caption mb-1 block">
                Service Group
              </label>
              <input
                id="cap-c-group"
                type="text"
                required
                value={cGroup}
                onChange={(e) => setCGroup(e.target.value)}
                placeholder="e.g. Automation & API"
                className="input-field"
              />
            </div>

            <div>
              <label htmlFor="cap-c-name" className="t-caption mb-1 block">
                Capability Name
              </label>
              <input
                id="cap-c-name"
                type="text"
                required
                value={cName}
                onChange={(e) => setCName(e.target.value)}
                placeholder="e.g. Webhook & CRM Sync"
                className="input-field"
              />
            </div>

            <div>
              <label htmlFor="cap-c-level" className="t-caption mb-1 block">
                Level
              </label>
              <select
                id="cap-c-level"
                value={cLevel}
                onChange={(e) => setCLevel(e.target.value as CapabilityLevel)}
                className="input-field"
              >
                {LEVELS.map((lvl) => (
                  <option key={lvl} value={lvl}>
                    {lvl}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="cap-c-evidence" className="t-caption mb-1 block">
                Evidence Description{" "}
                {requiresEvidence(cLevel) ? "(Required for L1/L2)" : "(Optional)"}
              </label>
              <textarea
                id="cap-c-evidence"
                rows={3}
                required={requiresEvidence(cLevel)}
                value={cEvidence}
                onChange={(e) => setCEvidence(e.target.value)}
                placeholder="Delivered portfolio systems, measurable artifacts, verifiable stack…"
                className="input-field min-h-[4.5rem] py-2"
              />
            </div>

            <div>
              <label
                htmlFor="cap-c-limitations"
                className="t-caption mb-1 block"
              >
                Explicit Limitations{" "}
                {requiresEvidence(cLevel) ? "(Required for L1/L2)" : "(Optional)"}
              </label>
              <textarea
                id="cap-c-limitations"
                rows={3}
                required={requiresEvidence(cLevel)}
                value={cLimitations}
                onChange={(e) => setCLimitations(e.target.value)}
                placeholder="Scope boundaries, team size limits, compliance exclusions…"
                className="input-field min-h-[4.5rem] py-2"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="cap-c-reason" className="t-caption mb-1 block">
                Audit Reason
              </label>
              <input
                id="cap-c-reason"
                type="text"
                required
                value={cReason}
                onChange={(e) => setCReason(e.target.value)}
                className="input-field"
              />
            </div>
            <div className="flex items-end pb-2">
              <label className="flex items-center gap-2 text-sm text-ink">
                <input
                  type="checkbox"
                  checked={cActive}
                  onChange={(e) => setCActive(e.target.checked)}
                />
                <span>Active for qualification matching</span>
              </label>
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
              onClick={() => setShowCreate(false)}
              className="btn btn-ghost"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={creating}
              className="btn btn-primary w-36"
            >
              {creating ? "Creating…" : "Create Entry"}
            </button>
          </div>
        </form>
      ) : null}

      {editing ? (
        <form
          onSubmit={(e) => void handleEditSubmit(e)}
          className="panel border-primary/40 space-y-3 p-4"
          aria-label="Edit capability entry"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2.5">
            <div>
              <h2 className="t-h3">
                Edit Capability: {sanitizeText(editing.capability_name)}
              </h2>
              <p className="t-small">
                Saving bumps version from{" "}
                <code className="t-mono">{sanitizeText(editing.version)}</code>{" "}
                and writes an immutable audit diff.
              </p>
            </div>
            <StatusBadge tone={levelTone(eLevel)} mono>
              {sanitizeText(eLevel)}
            </StatusBadge>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <label htmlFor="cap-e-group" className="t-caption mb-1 block">
                Service Group
              </label>
              <input
                id="cap-e-group"
                type="text"
                required
                value={eGroup}
                onChange={(e) => setEGroup(e.target.value)}
                className="input-field"
              />
            </div>

            <div>
              <label htmlFor="cap-e-name" className="t-caption mb-1 block">
                Capability Name
              </label>
              <input
                id="cap-e-name"
                type="text"
                required
                value={eName}
                onChange={(e) => setEName(e.target.value)}
                className="input-field"
              />
            </div>

            <div>
              <label htmlFor="cap-e-level" className="t-caption mb-1 block">
                Level
              </label>
              <select
                id="cap-e-level"
                value={eLevel}
                onChange={(e) => setELevel(e.target.value as CapabilityLevel)}
                className="input-field"
              >
                {LEVELS.map((lvl) => (
                  <option key={lvl} value={lvl}>
                    {lvl}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="cap-e-evidence" className="t-caption mb-1 block">
                Evidence Description{" "}
                {requiresEvidence(eLevel) ? "(Required for L1/L2)" : "(Optional)"}
              </label>
              <textarea
                id="cap-e-evidence"
                rows={3}
                required={requiresEvidence(eLevel)}
                value={eEvidence}
                onChange={(e) => setEEvidence(e.target.value)}
                className="input-field min-h-[4.5rem] py-2"
              />
            </div>

            <div>
              <label
                htmlFor="cap-e-limitations"
                className="t-caption mb-1 block"
              >
                Explicit Limitations{" "}
                {requiresEvidence(eLevel) ? "(Required for L1/L2)" : "(Optional)"}
              </label>
              <textarea
                id="cap-e-limitations"
                rows={3}
                required={requiresEvidence(eLevel)}
                value={eLimitations}
                onChange={(e) => setELimitations(e.target.value)}
                className="input-field min-h-[4.5rem] py-2"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="cap-e-reason" className="t-caption mb-1 block">
                Audit Reason (required)
              </label>
              <input
                id="cap-e-reason"
                type="text"
                required
                value={eReason}
                onChange={(e) => setEReason(e.target.value)}
                placeholder="Explain why capability evidence or level changed…"
                className="input-field"
              />
            </div>
            <div className="flex items-end pb-2">
              <label className="flex items-center gap-2 text-sm text-ink">
                <input
                  type="checkbox"
                  checked={eActive}
                  onChange={(e) => setEActive(e.target.checked)}
                />
                <span>Active for qualification matching</span>
              </label>
            </div>
          </div>

          {editError ? (
            <p role="alert" className="text-xs text-danger">
              {sanitizeText(editError)}
            </p>
          ) : null}

          <div className="flex justify-end gap-2 border-t border-border pt-3">
            <button
              type="button"
              disabled={savingEdit}
              onClick={() => setEditing(null)}
              className="btn btn-ghost"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={savingEdit}
              className="btn btn-primary w-36"
            >
              {savingEdit ? "Saving…" : "Save Version"}
            </button>
          </div>
        </form>
      ) : null}

      {error ? (
        <ErrorBanner
          title="Capability matrix unavailable"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadCapabilities()}
        />
      ) : null}

      {loading && capabilities.length === 0 ? (
        <LoadingSkeleton rows={6} label="Loading capability matrix…" />
      ) : null}

      {!loading && !error && capabilities.length === 0 ? (
        <EmptyState
          title="No capabilities match filters"
          description="Add a capability entry or reset level/active filters to inspect the L1–L4 matrix."
        />
      ) : null}

      {capabilities.length > 0 ? (
        <section aria-label="Capability matrix table" className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[920px] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                  <th className="px-3 py-2.5 font-medium">Service Group</th>
                  <th className="px-3 py-2.5 font-medium">Capability</th>
                  <th className="px-2.5 py-2.5 font-medium">Level</th>
                  <th className="px-2.5 py-2.5 font-medium">Version</th>
                  <th className="px-2.5 py-2.5 font-medium">Status</th>
                  <th className="px-3 py-2.5 font-medium">Evidence</th>
                  <th className="px-3 py-2.5 font-medium">Limitations</th>
                  <th className="px-3 py-2.5 text-right font-medium">Edit</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {capabilities.map((cap) => (
                  <tr key={cap.id} className="align-top hover:bg-surface-alt/50">
                    <td className="px-3 py-2.5 font-medium text-ink">
                      {sanitizeText(cap.service_group)}
                    </td>
                    <td className="px-3 py-2.5 text-sm font-medium text-ink">
                      {sanitizeText(cap.capability_name)}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <StatusBadge tone={levelTone(cap.level)} mono>
                        {sanitizeText(cap.level)}
                      </StatusBadge>
                    </td>
                    <td className="t-mono px-2.5 py-2.5 text-muted">
                      {sanitizeText(String(cap.version))}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <StatusBadge
                        tone={cap.active ? "success" : "neutral"}
                        mono
                      >
                        {cap.active ? "ACTIVE" : "INACTIVE"}
                      </StatusBadge>
                    </td>
                    <td className="max-w-[260px] whitespace-pre-wrap px-3 py-2.5 text-ink">
                      {sanitizeText(cap.evidence_description) || "—"}
                    </td>
                    <td className="max-w-[240px] whitespace-pre-wrap px-3 py-2.5 text-muted">
                      {sanitizeText(cap.limitations) || "—"}
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => startEdit(cap)}
                        className="btn btn-secondary btn-sm"
                      >
                        <IconEdit size={12} />
                        <span>Edit</span>
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </div>
  );
}
