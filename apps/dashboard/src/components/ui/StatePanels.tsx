"use client";

import React, { useEffect, useRef, useState } from "react";
import { sanitizeText } from "@/lib/sanitize";
import { IconAlertTriangle, IconRefresh } from "@/components/ui/Icons";

/**
 * Operate-mode skeleton placeholder for initial loading without centered spinners.
 */
export function LoadingSkeleton({
  rows = 5,
  label = "Loading operational data…",
}: {
  rows?: number;
  label?: string;
}) {
  return (
    <div
      className="panel p-4"
      role="status"
      aria-live="polite"
      aria-label={label}
    >
      <div className="flex items-center justify-between border-b border-border pb-3">
        <div className="h-4 w-44 rounded-sm bg-surface-alt" />
        <div className="h-4 w-24 rounded-sm bg-surface-alt" />
      </div>
      <div className="mt-4 space-y-2.5">
        {Array.from({ length: rows }).map((_, idx) => (
          <div
            key={idx}
            className="grid grid-cols-12 items-center gap-3 rounded-sm border border-border bg-bg px-3 py-2.5"
          >
            <div className="col-span-5 h-3.5 rounded-sm bg-surface-alt" />
            <div className="col-span-3 h-3.5 rounded-sm bg-surface-alt" />
            <div className="col-span-2 h-3.5 rounded-sm bg-surface-alt" />
            <div className="col-span-2 h-3.5 rounded-sm bg-surface-alt" />
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * Structured API / network error banner with retry control and optional request_id.
 */
export function ErrorBanner({
  title = "Unable to load data",
  message,
  code,
  requestId,
  onRetry,
}: {
  title?: string;
  message: string;
  code?: string;
  requestId?: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="panel border-danger/30 bg-danger-soft/40 p-4 text-ink"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <IconAlertTriangle size={18} className="mt-0.5 shrink-0 text-danger" />
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-sm font-semibold text-danger">
                {sanitizeText(title)}
              </p>
              {code ? (
                <code className="t-mono rounded-sm border border-danger/30 bg-surface px-1.5 py-0.5 text-[11px] text-danger">
                  {sanitizeText(code)}
                </code>
              ) : null}
            </div>
            <p className="mt-1 text-sm text-ink">{sanitizeText(message)}</p>
            {requestId ? (
              <p className="mt-1 font-mono text-xs text-muted">
                request_id: {sanitizeText(requestId)}
              </p>
            ) : null}
          </div>
        </div>
        {onRetry ? (
          <button
            type="button"
            onClick={onRetry}
            className="btn btn-secondary btn-sm shrink-0"
          >
            <IconRefresh size={13} />
            <span>Retry</span>
          </button>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Empty state that teaches what the view displays and offers a reset/next action.
 */
export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="panel-muted p-6 text-left">
      <p className="t-h3">{sanitizeText(title)}</p>
      <p className="t-small mt-1 max-w-[65ch]">{sanitizeText(description)}</p>
      {action ? <div className="mt-3 flex flex-wrap gap-2">{action}</div> : null}
    </div>
  );
}

/**
 * Accessible confirmation overlay escaping parent overflow:hidden.
 * Uses quiet .btn-ghost for Cancel and deferred spinner (~200ms) on fixed-width Confirm.
 */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "Confirm",
  confirmTone = "primary",
  requireReason = false,
  reasonLabel = "Audit reason (required)",
  reasonPlaceholder = "Explain why this action is being executed…",
  requireAcknowledgeLabel,
  isSubmitting = false,
  error,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  confirmTone?: "primary" | "danger";
  requireReason?: boolean;
  reasonLabel?: string;
  reasonPlaceholder?: string;
  requireAcknowledgeLabel?: string;
  isSubmitting?: boolean;
  error?: string | null;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [showSpinner, setShowSpinner] = useState(false);
  const onCancelRef = useRef(onCancel);

  useEffect(() => {
    onCancelRef.current = onCancel;
  }, [onCancel]);

  useEffect(() => {
    if (!open) {
      setReason("");
      setAcknowledged(false);
      setLocalError(null);
      setShowSpinner(false);
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !isSubmitting) {
        onCancelRef.current();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, isSubmitting]);

  useEffect(() => {
    if (!isSubmitting) {
      setShowSpinner(false);
      return;
    }
    const timer = setTimeout(() => setShowSpinner(true), 200);
    return () => clearTimeout(timer);
  }, [isSubmitting]);

  if (!open) {
    return null;
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const cleaned = reason.trim();
    if (requireReason && cleaned.length < 3) {
      setLocalError("Enter an audit reason of at least 3 characters.");
      return;
    }
    if (requireAcknowledgeLabel && !acknowledged) {
      setLocalError("Confirm the high-risk acknowledgment checkbox.");
      return;
    }
    setLocalError(null);
    onConfirm(cleaned);
  }

  const displayError = localError || error;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
    >
      <div className="panel w-full max-w-lg p-5 shadow-lg">
        <h2 id="confirm-dialog-title" className="t-h2">
          {sanitizeText(title)}
        </h2>
        <p className="t-small mt-1.5 text-ink">{sanitizeText(description)}</p>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3">
          {requireReason ? (
            <div>
              <label
                htmlFor="confirm-dialog-reason"
                className="mb-1 block text-xs font-medium text-ink"
              >
                {sanitizeText(reasonLabel)}
              </label>
              <textarea
                id="confirm-dialog-reason"
                rows={3}
                disabled={isSubmitting}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder={reasonPlaceholder}
                className="input-field min-h-[4.5rem] py-2"
              />
            </div>
          ) : null}

          {requireAcknowledgeLabel ? (
            <label className="flex items-start gap-2 rounded-sm border border-warning/40 bg-warning-soft/50 p-2.5 text-xs text-ink">
              <input
                type="checkbox"
                checked={acknowledged}
                disabled={isSubmitting}
                onChange={(e) => setAcknowledged(e.target.checked)}
                className="mt-0.5"
              />
              <span>{sanitizeText(requireAcknowledgeLabel)}</span>
            </label>
          ) : null}

          {displayError ? (
            <div
              role="alert"
              className="rounded-sm border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
            >
              {sanitizeText(displayError)}
            </div>
          ) : null}

          <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
            <button
              type="button"
              disabled={isSubmitting}
              onClick={onCancel}
              className="btn btn-ghost"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isSubmitting}
              className={`btn w-36 ${
                confirmTone === "danger" ? "btn-danger" : "btn-primary"
              }`}
            >
              {showSpinner ? (
                <span
                  aria-hidden="true"
                  className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent"
                />
              ) : null}
              <span>{isSubmitting ? "Applying…" : confirmLabel}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
