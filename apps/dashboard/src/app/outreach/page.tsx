"use client";

import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { formatUtcToLocal, getTimezoneAbbreviation } from "@/lib/datetime";
import { sanitizeExternalUrl, sanitizeText } from "@/lib/sanitize";
import { useOperatorTimezone } from "@/lib/timezone-context";
import type {
  OutreachDraftRecord,
  OutreachEventRecord,
  SuppressionEntryRecord,
  SystemSettingsSnapshot,
} from "@/lib/types";
import {
  IconAlertTriangle,
  IconCheckCircle,
  IconEdit,
  IconExternalLink,
  IconPauseCircle,
  IconPlayCircle,
  IconPlus,
  IconRefresh,
  IconSend,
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

type OutreachTabKey =
  | "DRAFTS"
  | "PENDING_APPROVAL"
  | "APPROVED"
  | "SENT"
  | "REPLIES"
  | "BLOCKED"
  | "SUPPRESSIONS";

const TABS: { key: OutreachTabKey; label: string; apiTab?: string }[] = [
  { key: "DRAFTS", label: "Drafts", apiTab: "drafts" },
  {
    key: "PENDING_APPROVAL",
    label: "Pending Approval",
    apiTab: "pending_approval",
  },
  { key: "APPROVED", label: "Approved", apiTab: "approved" },
  { key: "SENT", label: "Sent", apiTab: "sent" },
  { key: "REPLIES", label: "Replies", apiTab: "replies" },
  { key: "BLOCKED", label: "Blocked", apiTab: "blocked" },
  { key: "SUPPRESSIONS", label: "Suppression List" },
];

function draftStatusTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "SENT" || upper === "APPROVED") return "success";
  if (upper === "PENDING_APPROVAL") return "warning";
  if (upper === "FAILED" || upper === "CANCELLED" || upper === "REJECTED") {
    return "danger";
  }
  return "info";
}

function replyStatusTone(status: string): BadgeTone {
  const upper = status.toUpperCase();
  if (upper === "POSITIVE") return "success";
  if (upper === "REPLIED") return "primary";
  if (upper === "NEGATIVE" || upper === "OPT_OUT") return "danger";
  return "neutral";
}

export default function OutreachPage() {
  const operatorTimezone = useOperatorTimezone();
  const [activeTab, setActiveTab] = useState<OutreachTabKey>("DRAFTS");
  const [settings, setSettings] = useState<SystemSettingsSnapshot | null>(null);

  const [drafts, setDrafts] = useState<OutreachDraftRecord[]>([]);
  const [selectedDraftId, setSelectedDraftId] = useState<string | null>(null);
  const [events, setEvents] = useState<OutreachEventRecord[]>([]);

  const [suppressions, setSuppressions] = useState<SuppressionEntryRecord[]>([]);
  const [suppQuery, setSuppQuery] = useState("");
  const [suppActiveOnly, setSuppActiveOnly] = useState(true);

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

  // Inline Edit state
  const [isEditing, setIsEditing] = useState(false);
  const [editSubject, setEditSubject] = useState("");
  const [editBody, setEditBody] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  // Action dialogs
  const [rejectDraftId, setRejectDraftId] = useState<string | null>(null);
  const [rejectSubmitting, setRejectSubmitting] = useState(false);
  const [rejectError, setRejectError] = useState<string | null>(null);

  const [sendConfirmDraftId, setSendConfirmDraftId] = useState<string | null>(
    null
  );
  const [sendSubmitting, setSendSubmitting] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);

  const [pauseConfirmOpen, setPauseConfirmOpen] = useState(false);
  const [pauseSubmitting, setPauseSubmitting] = useState(false);
  const [pauseError, setPauseError] = useState<string | null>(null);

  const [approvingId, setApprovingId] = useState<string | null>(null);

  // Suppression creation & deactivation
  const [newSuppEmail, setNewSuppEmail] = useState("");
  const [newSuppDomain, setNewSuppDomain] = useState("");
  const [newSuppReason, setNewSuppReason] = useState("");
  const [addingSupp, setAddingSupp] = useState(false);
  const [suppFormError, setSuppFormError] = useState<string | null>(null);
  const [deactivateTarget, setDeactivateTarget] =
    useState<SuppressionEntryRecord | null>(null);
  const [deactivating, setDeactivating] = useState(false);
  const [deactivateError, setDeactivateError] = useState<string | null>(null);

  const loadSettings = useCallback(async () => {
    try {
      const res = await apiClient.settings.get();
      setSettings(res.data);
    } catch {
      // Fail-closed: if settings fail, leave null so UI defaults to non-sending safety
    }
  }, []);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      await loadSettings();
      if (activeTab === "SUPPRESSIONS") {
        const res = await apiClient.suppressions.list({
          active: suppActiveOnly ? true : undefined,
          q: suppQuery.trim() || undefined,
          page: 1,
          page_size: 100,
        });
        setSuppressions(Array.isArray(res.data) ? res.data : []);
      } else {
        const tabMeta = TABS.find((t) => t.key === activeTab);
        const [draftRes, eventRes] = await Promise.all([
          apiClient.outreach.listDrafts({
            tab: tabMeta?.apiTab,
            page: 1,
            page_size: 50,
          }),
          activeTab === "REPLIES"
            ? apiClient.outreach.events({ page: 1, page_size: 25 }).catch(() => null)
            : Promise.resolve(null),
        ]);
        const rows = Array.isArray(draftRes.data) ? draftRes.data : [];
        setDrafts(rows);
        setSelectedDraftId((prev) =>
          prev && rows.some((d) => d.id === prev) ? prev : rows[0]?.id ?? null
        );
        if (eventRes && Array.isArray(eventRes.data)) {
          setEvents(eventRes.data);
        }
      }
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          code: err.code,
          requestId: err.requestId,
        });
      } else {
        setError({ message: "Failed to load outreach console data." });
      }
    } finally {
      setLoading(false);
    }
  }, [activeTab, loadSettings, suppActiveOnly, suppQuery]);

  useEffect(() => {
    setIsEditing(false);
    void loadData();
  }, [loadData]);

  const selectedDraft =
    drafts.find((d) => d.id === selectedDraftId) ?? null;

  useEffect(() => {
    if (selectedDraft && !isEditing) {
      setEditSubject(selectedDraft.subject);
      setEditBody(selectedDraft.body_text);
    }
  }, [selectedDraft, isEditing]);

  // Fail-closed posture checks
  const isShadowMode =
    !settings ||
    settings.sending_mode === "SHADOW" ||
    !settings.gmail_mcp_allow_send;
  const isApprovalMode =
    settings?.sending_mode === "APPROVAL" && settings.gmail_mcp_allow_send;
  const isOutreachPaused = Boolean(
    settings?.pauses.outreach_paused || settings?.pauses.global_send_pause
  );
  const activeTimezone = settings?.timezone || operatorTimezone;
  const tzAbbr = getTimezoneAbbreviation(activeTimezone);

  async function handleSaveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedDraft) return;
    if (!editSubject.trim() || !editBody.trim()) {
      setEditError("Subject and body text cannot be empty.");
      return;
    }
    setSavingEdit(true);
    setEditError(null);
    try {
      await apiClient.outreach.updateDraft(selectedDraft.id, {
        subject: editSubject.trim(),
        body_text: editBody.trim(),
      });
      setIsEditing(false);
      await loadData();
      setBanner({
        tone: "success",
        message:
          "Draft updated. Any previous approval was invalidated; re-approval is required before sending.",
      });
    } catch (err) {
      setEditError(
        err instanceof ApiClientError ? err.message : "Failed to save draft edit."
      );
    } finally {
      setSavingEdit(false);
    }
  }

  async function handleApproveDraft(draftId: string) {
    setApprovingId(draftId);
    setBanner(null);
    try {
      await apiClient.outreach.approveDraft(draftId, {
        reason: "Approved immutable draft version in Outreach Console S06",
      });
      await loadData();
      setBanner({
        tone: "success",
        message: "Draft approved for its current immutable version hash.",
      });
    } catch (err) {
      setBanner({
        tone: "danger",
        message:
          err instanceof ApiClientError ? err.message : "Approval failed.",
      });
    } finally {
      setApprovingId(null);
    }
  }

  async function handleConfirmReject(reason: string) {
    if (!rejectDraftId) return;
    setRejectSubmitting(true);
    setRejectError(null);
    try {
      await apiClient.outreach.rejectDraft(rejectDraftId, { reason });
      setRejectDraftId(null);
      await loadData();
      setBanner({
        tone: "success",
        message: "Draft rejected and audited.",
      });
    } catch (err) {
      setRejectError(
        err instanceof ApiClientError ? err.message : "Failed to reject draft."
      );
    } finally {
      setRejectSubmitting(false);
    }
  }

  async function handleConfirmSend() {
    if (!sendConfirmDraftId || isShadowMode) return;
    setSendSubmitting(true);
    setSendError(null);
    try {
      await apiClient.outreach.sendDraft(sendConfirmDraftId);
      setSendConfirmDraftId(null);
      await loadData();
      setBanner({
        tone: "success",
        message: "Email sent via Gmail API and thread identifiers persisted.",
      });
    } catch (err) {
      setSendError(
        err instanceof ApiClientError ? err.message : "Policy gate blocked send."
      );
    } finally {
      setSendSubmitting(false);
    }
  }

  async function handleConfirmPauseToggle(reason: string) {
    setPauseSubmitting(true);
    setPauseError(null);
    try {
      await apiClient.outreach.pause({
        paused: !isOutreachPaused,
        reason,
      });
      setPauseConfirmOpen(false);
      await loadSettings();
      setBanner({
        tone: "success",
        message: !isOutreachPaused
          ? "Outreach sending globally paused."
          : "Outreach pause switch updated.",
      });
    } catch (err) {
      setPauseError(
        err instanceof ApiClientError ? err.message : "Failed to toggle pause."
      );
    } finally {
      setPauseSubmitting(false);
    }
  }

  async function handleAddSuppression(e: React.FormEvent) {
    e.preventDefault();
    setSuppFormError(null);
    const email = newSuppEmail.trim();
    const domain = newSuppDomain.trim();
    const reason = newSuppReason.trim();
    if (!email && !domain) {
      setSuppFormError("Enter an email address and/or domain to suppress.");
      return;
    }
    if (reason.length < 3) {
      setSuppFormError("Provide a reason (min 3 characters).");
      return;
    }
    setAddingSupp(true);
    try {
      await apiClient.suppressions.create({
        email: email || undefined,
        domain: domain || undefined,
        reason,
        source: "OPERATOR_DASHBOARD",
      });
      setNewSuppEmail("");
      setNewSuppDomain("");
      setNewSuppReason("");
      await loadData();
      setBanner({
        tone: "success",
        message: "Suppression entry added and enforced across all outreach.",
      });
    } catch (err) {
      setSuppFormError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to add suppression."
      );
    } finally {
      setAddingSupp(false);
    }
  }

  async function handleConfirmDeactivateSuppression(reason: string) {
    if (!deactivateTarget) return;
    setDeactivating(true);
    setDeactivateError(null);
    try {
      await apiClient.suppressions.deactivate(deactivateTarget.id, { reason });
      setDeactivateTarget(null);
      await loadData();
      setBanner({
        tone: "success",
        message: "Suppression entry deactivated.",
      });
    } catch (err) {
      setDeactivateError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to deactivate suppression."
      );
    } finally {
      setDeactivating(false);
    }
  }

  const canRenderSendButton =
    !isShadowMode &&
    selectedDraft !== null &&
    (selectedDraft.approval_status === "APPROVED" ||
      selectedDraft.draft_status === "APPROVED") &&
    selectedDraft.draft_status !== "SENT";

  return (
    <div className="space-y-5">
      <PageHeader
        title="Outreach Console"
        description="Evidence-grounded EN/VI draft inspection, edit invalidation, policy gate matrix, and suppression list."
        badge={
          <StatusBadge
            tone={isShadowMode ? "info" : isApprovalMode ? "warning" : "success"}
            icon={<IconShieldLock size={12} />}
            mono
          >
            MODE: {sanitizeText(settings?.sending_mode ?? "SHADOW")}
          </StatusBadge>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setPauseConfirmOpen(true)}
              className="btn btn-secondary"
            >
              {isOutreachPaused ? (
                <IconPlayCircle size={14} />
              ) : (
                <IconPauseCircle size={14} />
              )}
              <span>
                {isOutreachPaused ? "Resume Outreach" : "Pause Outreach"}
              </span>
            </button>
            <button
              type="button"
              onClick={() => void loadData()}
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

      {/* Mode Posture Banner */}
      <section
        aria-label="Active outreach sending posture"
        className={`panel flex flex-wrap items-center justify-between gap-3 px-4 py-3 ${
          isShadowMode
            ? "border-info/30 bg-info-soft/40"
            : isApprovalMode
            ? "border-warning/30 bg-warning-soft/40"
            : "border-primary/30 bg-primary-soft/30"
        }`}
      >
        <div className="text-xs text-ink">
          {isShadowMode ? (
            <span>
              <strong>SHADOW MODE ACTIVE</strong> (
              <code className="t-mono">
                GMAIL_MCP_ALLOW_SEND={String(settings?.gmail_mcp_allow_send ?? false)}
              </code>
              ) — Drafts are generated for verification only. No Send action is
              available in this mode.
            </span>
          ) : isApprovalMode ? (
            <span>
              <strong>APPROVAL MODE</strong> — Operator must approve each
              immutable draft version before Send unlocks. Any edit invalidates
              prior approval.
            </span>
          ) : (
            <span>
              <strong>CONTROLLED AUTO MODE</strong> — Active daily send cap:{" "}
              <code className="t-mono">
                {typeof settings?.outreach_daily_cap === "number"
                  ? `${settings.outreach_daily_cap}/day`
                  : "server-enforced"}
              </code>
              . Any failed policy gate falls back to manual approval.
            </span>
          )}
        </div>
        <StatusBadge
          tone={isOutreachPaused ? "warning" : "success"}
          mono
        >
          GLOBAL OUTREACH: {isOutreachPaused ? "PAUSED" : "ACTIVE"}
        </StatusBadge>
      </section>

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

      {/* Navigation Tabs */}
      <div
        role="tablist"
        aria-label="Outreach views"
        className="flex flex-wrap gap-1 border-b border-border pb-2"
      >
        {TABS.map((tab) => {
          const active = activeTab === tab.key;
          return (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setActiveTab(tab.key)}
              className={`rounded-sm px-3 py-1.5 text-xs font-medium transition-colors ${
                active
                  ? "bg-primary text-white"
                  : "bg-surface text-muted hover:bg-surface-alt hover:text-ink"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {error ? (
        <ErrorBanner
          title="Outreach request failed"
          message={error.message}
          code={error.code}
          requestId={error.requestId}
          onRetry={() => void loadData()}
        />
      ) : null}

      {loading &&
      ((activeTab === "SUPPRESSIONS" && suppressions.length === 0) ||
        (activeTab !== "SUPPRESSIONS" && drafts.length === 0)) ? (
        <LoadingSkeleton rows={6} label="Loading outreach workspace…" />
      ) : null}

      {/* SUPPRESSION LIST TAB */}
      {activeTab === "SUPPRESSIONS" ? (
        <div className="space-y-4">
          <form
            onSubmit={(e) => void handleAddSuppression(e)}
            className="panel space-y-3 p-4"
            aria-label="Add suppression entry"
          >
            <h2 className="t-h3">Add Suppression / Do-Not-Contact Entry</h2>
            <p className="t-small">
              Active email or domain suppressions block all outreach drafts and
              sends across the policy gate.
            </p>
            <div className="grid gap-3 sm:grid-cols-3">
              <div>
                <label htmlFor="supp-email" className="t-caption mb-1 block">
                  Email Address (optional if domain set)
                </label>
                <input
                  id="supp-email"
                  type="email"
                  value={newSuppEmail}
                  onChange={(e) => setNewSuppEmail(e.target.value)}
                  placeholder="person@company.example"
                  className="input-field t-mono"
                />
              </div>
              <div>
                <label htmlFor="supp-domain" className="t-caption mb-1 block">
                  Domain (optional if email set)
                </label>
                <input
                  id="supp-domain"
                  type="text"
                  value={newSuppDomain}
                  onChange={(e) => setNewSuppDomain(e.target.value)}
                  placeholder="company.example"
                  className="input-field t-mono"
                />
              </div>
              <div>
                <label htmlFor="supp-reason" className="t-caption mb-1 block">
                  Reason (required)
                </label>
                <input
                  id="supp-reason"
                  type="text"
                  required
                  value={newSuppReason}
                  onChange={(e) => setNewSuppReason(e.target.value)}
                  placeholder="Opt-out request / existing client…"
                  className="input-field"
                />
              </div>
            </div>
            {suppFormError ? (
              <p role="alert" className="text-xs text-danger">
                {sanitizeText(suppFormError)}
              </p>
            ) : null}
            <div className="flex justify-end">
              <button
                type="submit"
                disabled={addingSupp}
                className="btn btn-primary w-40"
              >
                <IconPlus size={14} />
                <span>{addingSupp ? "Adding…" : "Add Suppression"}</span>
              </button>
            </div>
          </form>

          <div className="panel flex flex-wrap items-center justify-between gap-3 p-3">
            <input
              type="text"
              aria-label="Filter suppressions"
              value={suppQuery}
              onChange={(e) => setSuppQuery(e.target.value)}
              placeholder="Filter by email, domain, or reason…"
              className="input-field max-w-sm"
            />
            <label className="flex items-center gap-2 text-xs text-ink">
              <input
                type="checkbox"
                checked={suppActiveOnly}
                onChange={(e) => setSuppActiveOnly(e.target.checked)}
              />
              <span>Active entries only</span>
            </label>
          </div>

          {!loading && suppressions.length === 0 ? (
            <EmptyState
              title="No suppression entries found"
              description="Opt-out replies and manual do-not-contact entries appear here."
            />
          ) : (
            <section
              aria-label="Suppression entries table"
              className="panel overflow-hidden"
            >
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-border bg-surface-alt text-[11px] uppercase tracking-wider text-muted">
                      <th className="px-3 py-2.5 font-medium">Email</th>
                      <th className="px-3 py-2.5 font-medium">Domain</th>
                      <th className="px-3 py-2.5 font-medium">Reason</th>
                      <th className="px-3 py-2.5 font-medium">Source</th>
                      <th className="px-3 py-2.5 font-medium">Status</th>
                      <th className="px-3 py-2.5 font-medium">Created ({tzAbbr})</th>
                      <th className="px-3 py-2.5 text-right font-medium">
                        Action
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {suppressions.map((entry) => (
                      <tr key={entry.id}>
                        <td className="t-mono px-3 py-2.5 text-ink">
                          {sanitizeText(entry.email_normalized || "—")}
                        </td>
                        <td className="t-mono px-3 py-2.5 text-ink">
                          {sanitizeText(entry.domain || "—")}
                        </td>
                        <td className="px-3 py-2.5 text-ink">
                          {sanitizeText(entry.reason)}
                        </td>
                        <td className="t-mono px-3 py-2.5 text-muted">
                          {sanitizeText(entry.source)}
                        </td>
                        <td className="px-3 py-2.5">
                          <StatusBadge
                            tone={entry.active ? "danger" : "neutral"}
                            mono
                          >
                            {entry.active ? "ACTIVE" : "INACTIVE"}
                          </StatusBadge>
                        </td>
                        <td className="t-mono px-3 py-2.5 text-muted">
                          {formatUtcToLocal(entry.created_at, activeTimezone)}
                        </td>
                        <td className="px-3 py-2.5 text-right">
                          {entry.active ? (
                            <button
                              type="button"
                              onClick={() => setDeactivateTarget(entry)}
                              className="btn btn-secondary btn-sm"
                            >
                              Deactivate
                            </button>
                          ) : (
                            <span className="text-muted">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      ) : null}

      {/* MESSAGE TABS: Split-pane Queue + Preview / Evidence / Policy Gate */}
      {activeTab !== "SUPPRESSIONS" && !loading && !error && drafts.length === 0 ? (
        <EmptyState
          title={`No outreach items in ${TABS.find((t) => t.key === activeTab)?.label ?? activeTab}`}
          description="Qualified GMAIL_READY jobs generate personalized drafts here. Switch tabs or inspect Jobs Explorer."
        />
      ) : null}

      {activeTab !== "SUPPRESSIONS" && drafts.length > 0 ? (
        <div className="grid gap-5 lg:grid-cols-12">
          {/* Left: Draft Queue */}
          <section
            aria-label="Outreach draft queue"
            className="panel overflow-hidden lg:col-span-5"
          >
            <div className="border-b border-border bg-surface-alt px-3 py-2.5 text-xs font-semibold uppercase tracking-wider text-muted">
              Queue ({drafts.length})
            </div>
            <ul className="divide-y divide-border">
              {drafts.map((draft) => {
                const selected = draft.id === selectedDraftId;
                return (
                  <li key={draft.id}>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedDraftId(draft.id);
                        setIsEditing(false);
                        setEditError(null);
                      }}
                      className={`w-full px-3.5 py-3 text-left transition-colors ${
                        selected
                          ? "bg-primary-soft/50"
                          : "hover:bg-surface-alt/60"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="t-mono text-xs font-semibold text-ink">
                          {sanitizeText(
                            draft.recipient_email || "No email address"
                          )}
                        </span>
                        <StatusBadge
                          tone={draftStatusTone(draft.draft_status)}
                          mono
                        >
                          {sanitizeText(draft.draft_status)}
                        </StatusBadge>
                      </div>
                      <p className="mt-1 line-clamp-1 text-sm font-medium text-ink">
                        {sanitizeText(draft.subject)}
                      </p>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-muted">
                        <span className="font-mono">
                          lang: {sanitizeText(draft.language)}
                        </span>
                        <span>·</span>
                        <span className="font-mono">
                          approval: {sanitizeText(draft.approval_status)}
                        </span>
                        {draft.reply_status !== "NONE" ? (
                          <>
                            <span>·</span>
                            <StatusBadge
                              tone={replyStatusTone(draft.reply_status)}
                              mono
                            >
                              {sanitizeText(draft.reply_status)}
                            </StatusBadge>
                          </>
                        ) : null}
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>

          {/* Right: Preview, Inline Edit, Evidence, Policy Gate */}
          <section
            aria-label="Draft preview and policy gate"
            className="space-y-4 lg:col-span-7"
          >
            {selectedDraft ? (
              <>
                <div className="panel p-4">
                  <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border pb-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="t-caption">To:</span>
                        <span className="t-mono text-sm font-semibold text-ink">
                          {sanitizeText(
                            selectedDraft.recipient_email || "UNKNOWN"
                          )}
                        </span>
                        {selectedDraft.contact_status ? (
                          <StatusBadge
                            tone={
                              selectedDraft.contact_status === "GMAIL_READY"
                                ? "success"
                                : "warning"
                            }
                            mono
                          >
                            {sanitizeText(selectedDraft.contact_status)}
                          </StatusBadge>
                        ) : null}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted">
                        <Link
                          href={`/jobs/${encodeURIComponent(selectedDraft.job_id)}`}
                          className="text-primary hover:underline"
                        >
                          {sanitizeText(
                            selectedDraft.job_title || `Job ${selectedDraft.job_id}`
                          )}
                        </Link>
                        <span>·</span>
                        <span className="font-mono">
                          template:{" "}
                          {sanitizeText(selectedDraft.template_version || "v1")}
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <StatusBadge
                        tone={draftStatusTone(selectedDraft.draft_status)}
                        mono
                      >
                        {sanitizeText(selectedDraft.draft_status)}
                      </StatusBadge>
                      <StatusBadge
                        tone={
                          selectedDraft.approval_status === "APPROVED"
                            ? "success"
                            : "warning"
                        }
                        mono
                      >
                        APPROVAL: {sanitizeText(selectedDraft.approval_status)}
                      </StatusBadge>
                    </div>
                  </div>

                  {/* Explicit Edit Approval-Invalidation Warning */}
                  {(isEditing || selectedDraft.approval_status === "APPROVED") &&
                  selectedDraft.draft_status !== "SENT" ? (
                    <div className="mt-3 flex items-start gap-2 rounded-sm border border-warning/40 bg-warning-soft/50 p-2.5 text-xs text-ink">
                      <IconAlertTriangle
                        size={14}
                        className="mt-0.5 shrink-0 text-warning"
                      />
                      <span>
                        <strong>Approval Integrity Rule:</strong> Editing subject
                        or body immediately invalidates any prior approval and
                        requires re-approval of the new immutable version hash.
                      </span>
                    </div>
                  ) : null}

                  {isEditing ? (
                    <form
                      onSubmit={(e) => void handleSaveEdit(e)}
                      className="mt-3 space-y-3"
                    >
                      <div>
                        <label
                          htmlFor="draft-edit-subject"
                          className="t-caption mb-1 block"
                        >
                          Subject
                        </label>
                        <input
                          id="draft-edit-subject"
                          type="text"
                          required
                          disabled={savingEdit}
                          value={editSubject}
                          onChange={(e) => setEditSubject(e.target.value)}
                          className="input-field"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="draft-edit-body"
                          className="t-caption mb-1 block"
                        >
                          Body (Plain Text)
                        </label>
                        <textarea
                          id="draft-edit-body"
                          rows={10}
                          required
                          disabled={savingEdit}
                          value={editBody}
                          onChange={(e) => setEditBody(e.target.value)}
                          className="input-field min-h-[12rem] py-2 font-sans"
                        />
                      </div>
                      {editError ? (
                        <p role="alert" className="text-xs text-danger">
                          {sanitizeText(editError)}
                        </p>
                      ) : null}
                      <div className="flex justify-end gap-2">
                        <button
                          type="button"
                          disabled={savingEdit}
                          onClick={() => {
                            setIsEditing(false);
                            setEditError(null);
                          }}
                          className="btn btn-ghost"
                        >
                          Cancel
                        </button>
                        <button
                          type="submit"
                          disabled={savingEdit}
                          className="btn btn-primary w-44"
                        >
                          {savingEdit
                            ? "Saving…"
                            : "Save Edit (Re-verify)"}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <div className="mt-3 space-y-3">
                      <div>
                        <p className="t-caption">Subject</p>
                        <p className="mt-0.5 text-sm font-semibold text-ink">
                          {sanitizeText(selectedDraft.subject)}
                        </p>
                      </div>
                      <div>
                        <p className="t-caption">Complete Body Preview</p>
                        <div className="mt-1 max-h-80 overflow-y-auto whitespace-pre-wrap rounded-sm border border-border bg-bg p-3 text-sm leading-relaxed text-ink">
                          {sanitizeText(selectedDraft.body_text)}
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Metadata & Provider Thread IDs */}
                  <dl className="mt-3 grid grid-cols-2 gap-2 border-t border-border pt-3 text-xs sm:grid-cols-3">
                    <div>
                      <dt className="t-caption">Version Hash</dt>
                      <dd className="t-mono truncate text-muted">
                        {sanitizeText(
                          selectedDraft.approval_version_hash || "—"
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt className="t-caption">Gmail Message ID</dt>
                      <dd className="t-mono truncate text-muted">
                        {sanitizeText(selectedDraft.provider_message_id || "—")}
                      </dd>
                    </div>
                    <div>
                      <dt className="t-caption">Gmail Thread ID</dt>
                      <dd className="t-mono truncate text-muted">
                        {sanitizeText(selectedDraft.provider_thread_id || "—")}
                      </dd>
                    </div>
                  </dl>

                  {selectedDraft.last_error ? (
                    <div className="mt-3 rounded-sm border border-danger/30 bg-danger-soft/40 p-2.5 font-mono text-xs text-danger">
                      {sanitizeText(selectedDraft.last_error)}
                    </div>
                  ) : null}

                  {/* Action Bar — STRICT SHADOW MODE SAFETY: NO SEND BUTTON IN SHADOW MODE */}
                  {!isEditing && selectedDraft.draft_status !== "SENT" ? (
                    <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => setIsEditing(true)}
                          className="btn btn-secondary btn-sm"
                        >
                          <IconEdit size={13} />
                          <span>Edit Draft</span>
                        </button>

                        {selectedDraft.approval_status !== "APPROVED" ? (
                          <button
                            type="button"
                            disabled={approvingId === selectedDraft.id}
                            onClick={() =>
                              void handleApproveDraft(selectedDraft.id)
                            }
                            className="btn btn-primary btn-sm w-28"
                          >
                            {approvingId === selectedDraft.id
                              ? "Approving…"
                              : "Approve"}
                          </button>
                        ) : null}

                        <button
                          type="button"
                          onClick={() => setRejectDraftId(selectedDraft.id)}
                          className="btn btn-ghost btn-sm text-danger"
                        >
                          Reject
                        </button>
                      </div>

                      {isShadowMode ? (
                        <span className="font-mono text-xs text-info">
                          Shadow Mode: Send disabled & hidden
                        </span>
                      ) : canRenderSendButton ? (
                        <button
                          type="button"
                          disabled={
                            isOutreachPaused ||
                            (selectedDraft.policy_gates?.some(
                              (g) => !g.passed
                            ) ??
                              false)
                          }
                          onClick={() =>
                            setSendConfirmDraftId(selectedDraft.id)
                          }
                          className="btn btn-primary btn-sm"
                        >
                          <IconSend size={13} />
                          <span>Send via Gmail</span>
                        </button>
                      ) : (
                        <span className="font-mono text-xs text-muted">
                          Approve draft version to unlock Send
                        </span>
                      )}
                    </div>
                  ) : null}
                </div>

                {/* Personalization Evidence IDs & Snippets */}
                <div className="panel p-4">
                  <div className="flex items-center justify-between border-b border-border pb-2.5">
                    <h3 className="t-h3">Personalization Evidence</h3>
                    <StatusBadge tone="info" mono>
                      {selectedDraft.evidence_ids.length} EVIDENCE IDS
                    </StatusBadge>
                  </div>

                  <div className="mt-2.5 flex flex-wrap gap-1.5">
                    {selectedDraft.evidence_ids.length === 0 ? (
                      <span className="t-small">
                        No evidence IDs attached to this draft.
                      </span>
                    ) : (
                      selectedDraft.evidence_ids.map((eid) => (
                        <code
                          key={eid}
                          className="t-mono rounded-sm border border-border bg-surface-alt px-2 py-0.5 text-xs text-ink"
                        >
                          {sanitizeText(eid)}
                        </code>
                      ))
                    )}
                  </div>

                  {selectedDraft.evidence_snippets &&
                  selectedDraft.evidence_snippets.length > 0 ? (
                    <ul className="mt-3 space-y-2">
                      {selectedDraft.evidence_snippets.map((ev) => {
                        const safeUrl = sanitizeExternalUrl(ev.source_url);
                        return (
                          <li
                            key={ev.id}
                            className="rounded-sm border border-border bg-bg p-2.5 text-xs"
                          >
                            <div className="flex items-center justify-between">
                              <span className="font-mono font-semibold text-primary">
                                {sanitizeText(ev.field_name)}
                              </span>
                              {safeUrl ? (
                                <a
                                  href={safeUrl}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 font-mono text-primary hover:underline"
                                >
                                  <span>Source</span>
                                  <IconExternalLink size={11} />
                                </a>
                              ) : null}
                            </div>
                            <p className="mt-1 whitespace-pre-wrap font-mono text-ink">
                              {sanitizeText(ev.quoted_text)}
                            </p>
                          </li>
                        );
                      })}
                    </ul>
                  ) : null}
                </div>

                {/* Policy Gate Checklist */}
                <div className="panel p-4">
                  <h3 className="t-h3 border-b border-border pb-2.5">
                    Server Policy Gate Checklist
                  </h3>
                  {(() => {
                    const gates =
                      selectedDraft.policy_gates &&
                      selectedDraft.policy_gates.length > 0
                        ? selectedDraft.policy_gates
                        : [
                            {
                              gate_key: "contact_status",
                              label: "Contact status is GMAIL_READY",
                              passed:
                                selectedDraft.contact_status === "GMAIL_READY",
                            },
                            {
                              gate_key: "approval_status",
                              label: "Immutable draft version approved",
                              passed:
                                selectedDraft.approval_status === "APPROVED",
                            },
                            {
                              gate_key: "global_pause",
                              label: "Outreach global pause is OFF",
                              passed: !isOutreachPaused,
                            },
                            {
                              gate_key: "sending_mode",
                              label:
                                "Sending mode & GMAIL_MCP_ALLOW_SEND permit send",
                              passed: !isShadowMode,
                            },
                          ];

                    return (
                      <ul className="mt-3 space-y-2 text-xs">
                        {gates.map((gate) => (
                          <li
                            key={gate.gate_key}
                            className="flex items-center justify-between gap-2 rounded-sm border border-border bg-bg px-3 py-2"
                          >
                            <span className="text-ink">
                              {sanitizeText(gate.label)}
                              {gate.detail
                                ? ` — ${sanitizeText(gate.detail)}`
                                : ""}
                            </span>
                            <StatusBadge
                              tone={gate.passed ? "success" : "danger"}
                              mono
                            >
                              {gate.passed ? "PASS" : "BLOCKED"}
                            </StatusBadge>
                          </li>
                        ))}
                      </ul>
                    );
                  })()}
                </div>

                {/* Outreach Events in Replies tab */}
                {activeTab === "REPLIES" && events.length > 0 ? (
                  <div className="panel p-4">
                    <h3 className="t-h3 border-b border-border pb-2.5">
                      Recent Outreach & Reply Events
                    </h3>
                    <ul className="mt-3 divide-y divide-border text-xs">
                      {events.map((ev) => (
                        <li key={ev.id} className="py-2 first:pt-0 last:pb-0">
                          <div className="flex items-center justify-between">
                            <StatusBadge tone="info" mono>
                              {sanitizeText(ev.event_type)}
                            </StatusBadge>
                            <span className="t-mono text-muted">
                              {formatUtcToLocal(ev.created_at, activeTimezone)}
                            </span>
                          </div>
                          {ev.detail ? (
                            <p className="mt-1 text-ink">
                              {sanitizeText(ev.detail)}
                            </p>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </>
            ) : null}
          </section>
        </div>
      ) : null}

      {/* Dialogs */}
      <ConfirmDialog
        open={rejectDraftId !== null}
        title="Reject Outreach Draft"
        description="Rejecting cancels this draft and records the operator reason in audit_events."
        confirmLabel="Reject Draft"
        confirmTone="danger"
        requireReason
        isSubmitting={rejectSubmitting}
        error={rejectError}
        onCancel={() => {
          setRejectDraftId(null);
          setRejectError(null);
        }}
        onConfirm={(reason) => void handleConfirmReject(reason)}
      />

      <ConfirmDialog
        open={sendConfirmDraftId !== null && !isShadowMode}
        title="Confirm Gmail Send"
        description="This will dispatch the approved email via the official Gmail API with an idempotency key and persist thread tracking."
        confirmLabel="Send Email"
        isSubmitting={sendSubmitting}
        error={sendError}
        onCancel={() => {
          setSendConfirmDraftId(null);
          setSendError(null);
        }}
        onConfirm={() => void handleConfirmSend()}
      />

      <ConfirmDialog
        open={pauseConfirmOpen}
        title={isOutreachPaused ? "Resume Outreach" : "Pause Global Outreach"}
        description={
          isOutreachPaused
            ? "Unpauses outreach processing (still blocked if Shadow Mode or GMAIL_MCP_ALLOW_SEND=false)."
            : "Immediately halts all outbound sends and follow-up scheduling."
        }
        confirmLabel={isOutreachPaused ? "Resume" : "Pause Now"}
        confirmTone={isOutreachPaused ? "primary" : "danger"}
        requireReason
        isSubmitting={pauseSubmitting}
        error={pauseError}
        onCancel={() => {
          setPauseConfirmOpen(false);
          setPauseError(null);
        }}
        onConfirm={(reason) => void handleConfirmPauseToggle(reason)}
      />

      <ConfirmDialog
        open={deactivateTarget !== null}
        title="Deactivate Suppression Entry"
        description={`Deactivating suppression for ${
          sanitizeText(
            deactivateTarget?.email_normalized ||
              deactivateTarget?.domain ||
              ""
          )
        } allows future contacts to pass suppression checks.`}
        confirmLabel="Deactivate"
        requireReason
        isSubmitting={deactivating}
        error={deactivateError}
        onCancel={() => {
          setDeactivateTarget(null);
          setDeactivateError(null);
        }}
        onConfirm={(reason) => void handleConfirmDeactivateSuppression(reason)}
      />
    </div>
  );
}
