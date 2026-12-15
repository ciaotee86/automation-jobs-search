import type { OperatorProfile } from "@/lib/types";

const TOKEN_STORAGE_KEY = "signal_desk.access_token";
const OPERATOR_STORAGE_KEY = "signal_desk.operator";

type SessionListener = () => void;
const listeners = new Set<SessionListener>();

function notifySessionChange(): void {
  for (const listener of listeners) {
    listener();
  }
}

export function subscribeAuthSession(listener: SessionListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getStoredToken(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    notifySessionChange();
  } catch {
    // Ignore storage quota / privacy mode errors cleanly
  }
}

export function getStoredOperator(): OperatorProfile | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.sessionStorage.getItem(OPERATOR_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as OperatorProfile;
    if (!parsed || typeof parsed.username !== "string") {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function setStoredOperator(operator: OperatorProfile): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.setItem(OPERATOR_STORAGE_KEY, JSON.stringify(operator));
    notifySessionChange();
  } catch {
    // Ignore storage errors cleanly
  }
}

export function clearAuthSession(): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    window.sessionStorage.removeItem(OPERATOR_STORAGE_KEY);
    notifySessionChange();
  } catch {
    // Ignore storage errors cleanly
  }
}
