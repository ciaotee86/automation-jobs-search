"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import React, { useCallback, useEffect, useState } from "react";
import {
  apiClient,
  ApiClientError,
  registerUnauthorizedHandler,
  subscribeSettingsChanged,
} from "@/lib/api-client";
import {
  clearAuthSession,
  getStoredOperator,
  getStoredToken,
  subscribeAuthSession,
} from "@/lib/auth-storage";
import { DEFAULT_TIMEZONE } from "@/lib/datetime";
import { sanitizeText } from "@/lib/sanitize";
import { OperatorTimezoneContext } from "@/lib/timezone-context";
import type {
  OperatorProfile,
  PauseSwitches,
  SendingMode,
  SystemSettingsSnapshot,
} from "@/lib/types";
import {
  IconAlertTriangle,
  IconAnalytics,
  IconAudit,
  IconBriefcase,
  IconCapabilities,
  IconCheckCircle,
  IconClose,
  IconLogOut,
  IconMail,
  IconMenu,
  IconOverview,
  IconPauseCircle,
  IconPlayCircle,
  IconQueue,
  IconRefresh,
  IconSettings,
  IconShieldLock,
  IconSources,
} from "@/components/ui/Icons";
import { StatusBadge, type BadgeTone } from "@/components/ui/StatusBadge";

interface NavItem {
  href: string;
  label: string;
  icon: React.ComponentType<{ size?: number; className?: string }>;
}

const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Overview", icon: IconOverview },
  { href: "/jobs", label: "Jobs", icon: IconBriefcase },
  { href: "/priority-queue", label: "Priority Queue", icon: IconQueue },
  { href: "/outreach", label: "Outreach", icon: IconMail },
  { href: "/sources", label: "Sources", icon: IconSources },
  { href: "/analytics", label: "Analytics", icon: IconAnalytics },
  { href: "/capabilities", label: "Capability Matrix", icon: IconCapabilities },
  { href: "/settings", label: "Settings & Ops", icon: IconSettings },
  { href: "/audit", label: "Audit Log", icon: IconAudit },
];

function getModeBadgeMeta(
  mode: SendingMode | null,
  settingsError: string | null
): { label: string; tone: BadgeTone; icon: React.ReactNode } {
  if (settingsError || !mode) {
    return {
      label: "MODE UNVERIFIED (FAIL-CLOSED)",
      tone: "warning",
      icon: <IconAlertTriangle size={13} />,
    };
  }
  switch (mode) {
    case "SHADOW":
      return {
        label: "SHADOW — SEND DISABLED",
        tone: "info",
        icon: <IconShieldLock size={13} />,
      };
    case "APPROVAL":
      return {
        label: "APPROVAL — MANUAL GATE",
        tone: "warning",
        icon: <IconCheckCircle size={13} />,
      };
    case "CONTROLLED_AUTO":
      return {
        label: "CONTROLLED_AUTO — CAPPED",
        tone: "success",
        icon: <IconPlayCircle size={13} />,
      };
  }
}

function PauseIndicatorPill({
  label,
  paused,
}: {
  label: string;
  paused: boolean | null;
}) {
  if (paused === null) {
    return (
      <StatusBadge tone="neutral" mono>
        {label}: --
      </StatusBadge>
    );
  }
  return (
    <StatusBadge
      tone={paused ? "warning" : "success"}
      icon={paused ? <IconPauseCircle size={12} /> : <IconPlayCircle size={12} />}
      mono
    >
      {label}: {paused ? "PAUSED" : "ACTIVE"}
    </StatusBadge>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || "/";
  const router = useRouter();
  const isLoginRoute = pathname === "/login";

  const [mounted, setMounted] = useState(false);
  const [hasToken, setHasToken] = useState(false);
  const [operator, setOperator] = useState<OperatorProfile | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const [settings, setSettings] = useState<SystemSettingsSnapshot | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [settingsLoading, setSettingsLoading] = useState(false);

  const syncAuthFromStorage = useCallback(() => {
    const token = getStoredToken();
    setHasToken(Boolean(token));
    setOperator(getStoredOperator());
  }, []);

  const loadRuntimeSettings = useCallback(async () => {
    if (!getStoredToken()) {
      return;
    }
    setSettingsLoading(true);
    try {
      const res = await apiClient.settings.get();
      setSettings(res.data);
      setSettingsError(null);
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 401) {
        return;
      }
      setSettings(null);
      setSettingsError(
        err instanceof ApiClientError ? err.message : "Telemetry unavailable"
      );
    } finally {
      setSettingsLoading(false);
    }
  }, []);

  useEffect(() => {
    setMounted(true);
    syncAuthFromStorage();
    const unsubAuth = subscribeAuthSession(syncAuthFromStorage);
    const unsubSettings = subscribeSettingsChanged(() => {
      void loadRuntimeSettings();
    });
    return () => {
      unsubAuth();
      unsubSettings();
    };
  }, [syncAuthFromStorage, loadRuntimeSettings]);

  useEffect(() => {
    registerUnauthorizedHandler(() => {
      if (pathname !== "/login") {
        router.replace(`/login?next=${encodeURIComponent(pathname)}`);
      }
    });
    return () => registerUnauthorizedHandler(null);
  }, [pathname, router]);

  useEffect(() => {
    if (!mounted || isLoginRoute) {
      return;
    }
    if (!hasToken) {
      router.replace(`/login?next=${encodeURIComponent(pathname)}`);
      return;
    }
    void loadRuntimeSettings();
  }, [mounted, isLoginRoute, hasToken, pathname, router, loadRuntimeSettings]);

  useEffect(() => {
    setMobileNavOpen(false);
  }, [pathname]);

  async function handleSignOut() {
    try {
      await apiClient.auth.logout();
    } catch {
      // Clear local session regardless of backend availability
    } finally {
      clearAuthSession();
      router.replace("/login");
    }
  }

  if (isLoginRoute) {
    return (
      <>
        <a href="#main-content" className="skip-link">
          Skip to main content
        </a>
        <main id="main-content" className="min-h-screen bg-bg">
          {children}
        </main>
      </>
    );
  }

  if (!mounted || !hasToken) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-bg px-4">
        <div className="panel w-full max-w-md p-6">
          <div className="flex items-center gap-2">
            <IconShieldLock size={18} className="text-primary" />
            <span className="t-h3">Verifying operator session…</span>
          </div>
          <p className="t-small mt-2">
            Checking local bearer credentials before mounting Signal Desk.
          </p>
          <div
            aria-hidden="true"
            className="mt-4 h-2 w-1/2 rounded-sm bg-surface-alt"
          />
        </div>
      </div>
    );
  }

  const modeMeta = getModeBadgeMeta(
    settings?.sending_mode ?? null,
    settingsError
  );
  const pauses: PauseSwitches | null = settings?.pauses ?? null;
  const outreachPaused =
    pauses === null
      ? null
      : pauses.outreach_paused || pauses.global_send_pause;
  const activeTimezone = sanitizeText(
    settings?.timezone || DEFAULT_TIMEZONE
  );

  return (
    <div className="flex min-h-screen flex-col bg-bg text-ink">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>

      {/* Top Live Operational Status Banner */}
      <header className="sticky top-0 z-30 border-b border-border bg-surface">
        <div className="flex min-h-[3.25rem] flex-wrap items-center justify-between gap-2 px-3 py-2 lg:px-5">
          <div className="flex items-center gap-3">
            <button
              type="button"
              className="btn btn-ghost btn-sm lg:hidden"
              onClick={() => setMobileNavOpen((prev) => !prev)}
              aria-expanded={mobileNavOpen}
              aria-controls="signal-desk-nav"
              aria-label={mobileNavOpen ? "Close navigation" : "Open navigation"}
            >
              {mobileNavOpen ? <IconClose size={16} /> : <IconMenu size={16} />}
            </button>

            <Link
              href="/"
              className="flex items-center gap-2 text-ink no-underline"
            >
              <span className="flex h-7 w-7 items-center justify-center rounded-sm bg-primary text-white">
                <IconShieldLock size={15} />
              </span>
              <span className="flex flex-col leading-tight">
                <span className="text-sm font-semibold tracking-tight text-ink">
                  Signal Desk
                </span>
                <span className="text-[11px] font-medium text-muted">
                  Job Hunter Ops
                </span>
              </span>
            </Link>

            <span className="hidden h-5 w-px bg-border sm:inline-block" />

            <div className="flex flex-wrap items-center gap-1.5">
              <StatusBadge tone={modeMeta.tone} icon={modeMeta.icon} mono>
                {modeMeta.label}
              </StatusBadge>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div
              className="hidden flex-wrap items-center gap-1.5 md:flex"
              aria-label="Subsystem pause switches"
            >
              <PauseIndicatorPill
                label="Discovery"
                paused={pauses ? pauses.discovery_paused : null}
              />
              <PauseIndicatorPill
                label="AI"
                paused={pauses ? pauses.ai_paused : null}
              />
              <PauseIndicatorPill label="Outreach" paused={outreachPaused} />
            </div>

            <button
              type="button"
              onClick={() => void loadRuntimeSettings()}
              disabled={settingsLoading}
              className="btn btn-ghost btn-sm"
              title="Refresh runtime mode and pause switches"
              aria-label="Refresh runtime mode and pause switches"
            >
              <IconRefresh
                size={14}
                className={settingsLoading ? "animate-spin" : ""}
              />
            </button>

            <span className="hidden rounded-sm border border-border bg-surface-alt px-2 py-0.5 font-mono text-xs text-muted xl:inline-block">
              {activeTimezone}
            </span>

            {operator ? (
              <span className="hidden font-mono text-xs text-muted sm:inline-block">
                {sanitizeText(operator.username)}
              </span>
            ) : null}

            <button
              type="button"
              onClick={() => void handleSignOut()}
              className="btn btn-ghost btn-sm"
            >
              <IconLogOut size={14} />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      </header>

      <div className="flex flex-1">
        {/* Left Navigation Rail */}
        <aside
          id="signal-desk-nav"
          aria-label="Primary sections"
          className={`${
            mobileNavOpen ? "fixed inset-y-[3.25rem] left-0 z-20 block" : "hidden"
          } w-56 shrink-0 border-r border-border bg-surface lg:static lg:block`}
        >
          <nav className="flex h-full flex-col justify-between p-3">
            <ul className="space-y-1">
              {NAV_ITEMS.map((item) => {
                const isActive =
                  item.href === "/"
                    ? pathname === "/"
                    : pathname === item.href ||
                      pathname.startsWith(`${item.href}/`);
                const Icon = item.icon;
                return (
                  <li key={item.href}>
                    <Link
                      href={item.href}
                      aria-current={isActive ? "page" : undefined}
                      className={`flex items-center gap-2.5 rounded-sm border-l-2 px-2.5 py-2 text-sm no-underline transition-colors ${
                        isActive
                          ? "border-primary bg-primary-soft font-semibold text-primary"
                          : "border-transparent font-medium text-muted hover:bg-surface-alt hover:text-ink"
                      }`}
                    >
                      <Icon size={16} className="shrink-0" />
                      <span>{item.label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>

            <div className="mt-6 rounded-sm border border-border bg-surface-alt p-2.5">
              <p className="t-caption">Fail-Closed Posture</p>
              <p className="mt-1 text-xs leading-4 text-muted">
                Browser closing never interrupts VPS workers. Outbound Gmail
                sends are gated server-side.
              </p>
            </div>
          </nav>
        </aside>

        {/* Active Workspace */}
        <main
          id="main-content"
          className="min-w-0 flex-1 px-4 py-5 lg:px-6 lg:py-6"
        >
          <OperatorTimezoneContext.Provider value={activeTimezone}>
            <div className="mx-auto max-w-[1400px]">{children}</div>
          </OperatorTimezoneContext.Provider>
        </main>
      </div>
    </div>
  );
}
