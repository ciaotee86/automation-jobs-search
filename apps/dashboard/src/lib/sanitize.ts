/**
 * Strict XSS and open-redirect sanitization boundaries for untrusted scraped
 * job fields, AI outputs, external links, and login redirect targets.
 */

const CONTROL_CHARS_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;

/**
 * Normalizes untrusted text by stripping dangerous control/null bytes while
 * preserving readable newlines, tabs, and Vietnamese diacritics.
 */
export function sanitizeText(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  return String(value).replace(CONTROL_CHARS_RE, "");
}

/**
 * Validates that an external URL uses strictly http: or https: schemes.
 * Blocks javascript:, data:, vbscript:, file:, and malformed URLs.
 */
export function sanitizeExternalUrl(rawUrl: string | null | undefined): string | null {
  if (!rawUrl) {
    return null;
  }
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    return null;
  }
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return null;
    }
    return parsed.toString();
  } catch {
    return null;
  }
}

/**
 * Validates post-login redirect paths so only relative in-app paths are used.
 * Rejects protocol-relative URLs (//evil.com), backslashes, and absolute URLs.
 */
export function sanitizeInternalRedirectPath(
  candidate: string | null | undefined,
  fallback = "/"
): string {
  if (!candidate) {
    return fallback;
  }
  const trimmed = candidate.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || trimmed.includes("\\")) {
    return fallback;
  }
  if (trimmed === "/login" || trimmed.startsWith("/login?")) {
    return fallback;
  }
  return trimmed;
}
