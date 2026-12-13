"use client";

import { useRouter, useSearchParams } from "next/navigation";
import React, { Suspense, useEffect, useState } from "react";
import { apiClient, ApiClientError, getApiBaseUrl } from "@/lib/api-client";
import {
  getStoredToken,
  setStoredOperator,
  setStoredToken,
} from "@/lib/auth-storage";
import { sanitizeInternalRedirectPath, sanitizeText } from "@/lib/sanitize";
import {
  IconAlertTriangle,
  IconCheckCircle,
  IconShieldLock,
} from "@/components/ui/Icons";
import { StatusBadge } from "@/components/ui/StatusBadge";

type ApiReachability = "checking" | "online" | "offline";

function LoginFormPanel() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [showSpinner, setShowSpinner] = useState(false);

  const [apiStatus, setApiStatus] = useState<ApiReachability>("checking");
  const [apiDetail, setApiDetail] = useState<string>("Checking VPS API…");

  useEffect(() => {
    if (getStoredToken()) {
      const target = sanitizeInternalRedirectPath(searchParams.get("next"));
      router.replace(target);
      return;
    }

    let cancelled = false;
    async function probeApi() {
      try {
        const res = await apiClient.health.live();
        if (cancelled) return;
        const isLive = res.data.status === "ok" || res.data.status === "live";
        setApiStatus(isLive ? "online" : "offline");
        setApiDetail(
          isLive
            ? "VPS API Ready"
            : `API Status: ${sanitizeText(res.data.status)}`
        );
      } catch {
        if (cancelled) return;
        setApiStatus("offline");
        setApiDetail("VPS API Unreachable");
      }
    }
    void probeApi();
    return () => {
      cancelled = true;
    };
  }, [router, searchParams]);

  useEffect(() => {
    if (!isSubmitting) {
      setShowSpinner(false);
      return;
    }
    const timer = setTimeout(() => setShowSpinner(true), 200);
    return () => clearTimeout(timer);
  }, [isSubmitting]);

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFieldError(null);
    setSubmitError(null);

    const trimmedUser = username.trim();
    if (!trimmedUser || !password) {
      setFieldError("Enter both operator username and password.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiClient.auth.login(trimmedUser, password);
      setStoredToken(res.data.access_token);
      setStoredOperator(res.data.operator);
      const target = sanitizeInternalRedirectPath(searchParams.get("next"));
      router.replace(target);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setSubmitError(
          sanitizeText(err.message) || "Authentication failed. Check credentials."
        );
      } else {
        setSubmitError("Authentication failed due to an unexpected error.");
      }
      setIsSubmitting(false);
    }
  }

  const errorMessage = fieldError || submitError;
  const errorId = errorMessage ? "login-error-message" : undefined;

  return (
    <div className="panel w-full max-w-md p-6 sm:p-7">
      <div className="flex items-start justify-between gap-3 border-b border-border pb-4">
        <div className="flex items-center gap-2.5">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-sm bg-primary text-white">
            <IconShieldLock size={18} />
          </span>
          <div>
            <h1 className="t-h2">IT Freelance Job Hunter</h1>
            <p className="t-small">Signal Desk — Operator Console</p>
          </div>
        </div>
        <StatusBadge tone="info" mono>
          S01
        </StatusBadge>
      </div>

      <form onSubmit={(e) => void handleSubmit(e)} noValidate className="mt-5 space-y-4">
        <div>
          <label
            htmlFor="login-username"
            className="mb-1.5 block text-sm font-medium text-ink"
          >
            Email or Username
          </label>
          <input
            id="login-username"
            name="username"
            type="text"
            autoComplete="username"
            required
            disabled={isSubmitting}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            aria-invalid={Boolean(errorMessage)}
            aria-describedby={errorId}
            placeholder="operator@domain.example"
            className="input-field"
          />
        </div>

        <div>
          <label
            htmlFor="login-password"
            className="mb-1.5 block text-sm font-medium text-ink"
          >
            Password
          </label>
          <input
            id="login-password"
            name="password"
            type="password"
            autoComplete="current-password"
            required
            disabled={isSubmitting}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            aria-invalid={Boolean(errorMessage)}
            aria-describedby={errorId}
            placeholder="••••••••••••"
            className="input-field"
          />
        </div>

        {errorMessage ? (
          <div
            id="login-error-message"
            role="alert"
            className="flex items-start gap-2 rounded-sm border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger"
          >
            <IconAlertTriangle size={16} className="mt-0.5 shrink-0" />
            <span>{errorMessage}</span>
          </div>
        ) : null}

        <button
          type="submit"
          disabled={isSubmitting}
          className="btn btn-primary w-full"
        >
          {showSpinner ? (
            <span
              aria-hidden="true"
              className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent"
            />
          ) : null}
          <span>{isSubmitting ? "Signing in…" : "Sign In"}</span>
        </button>
      </form>

      <div className="mt-5 space-y-2 border-t border-border pt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <StatusBadge
            tone={
              apiStatus === "online"
                ? "success"
                : apiStatus === "offline"
                ? "danger"
                : "neutral"
            }
            icon={
              apiStatus === "online" ? (
                <IconCheckCircle size={12} />
              ) : apiStatus === "offline" ? (
                <IconAlertTriangle size={12} />
              ) : undefined
            }
            mono
          >
            {apiDetail}
          </StatusBadge>
          <span className="font-mono text-xs text-muted">
            {getApiBaseUrl()}
          </span>
        </div>
        <p className="text-xs text-muted">
          Fail-closed posture: outreach starts in{" "}
          <span className="font-mono font-medium text-ink">SHADOW</span> mode
          with outbound Gmail sending disabled until server policy gates pass.
        </p>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-bg px-4 py-10">
      <Suspense
        fallback={
          <div className="panel w-full max-w-md p-6">
            <p className="t-small">Loading authentication console…</p>
          </div>
        }
      >
        <LoginFormPanel />
      </Suspense>
    </div>
  );
}
