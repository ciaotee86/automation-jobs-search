/**
 * UTC -> Operator Timezone (Asia/Ho_Chi_Minh) formatting helpers.
 * Backend timestamps are stored and returned in UTC ISO-8601.
 */

export const DEFAULT_TIMEZONE =
  process.env.NEXT_PUBLIC_DEFAULT_TIMEZONE || "Asia/Ho_Chi_Minh";

export function getTimezoneAbbreviation(
  timeZone: string = DEFAULT_TIMEZONE
): string {
  const tz = (timeZone || DEFAULT_TIMEZONE).trim() || DEFAULT_TIMEZONE;
  return tz === "Asia/Ho_Chi_Minh" ? "ICT" : tz;
}

function buildDateTimeParts(
  date: Date,
  timeZone: string,
  includeSeconds: boolean
): Intl.DateTimeFormatPart[] {
  const options: Intl.DateTimeFormatOptions = {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    ...(includeSeconds ? { second: "2-digit" } : {}),
  };
  try {
    return new Intl.DateTimeFormat("en-CA", options).formatToParts(date);
  } catch {
    return new Intl.DateTimeFormat("en-CA", {
      ...options,
      timeZone: DEFAULT_TIMEZONE,
    }).formatToParts(date);
  }
}

function parseUtcDate(value: string | Date | null | undefined): Date | null {
  if (!value) {
    return null;
  }
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) {
    return null;
  }
  return date;
}

/**
 * Formats a UTC ISO timestamp to `YYYY-MM-DD HH:mm:ss ICT` in operator timezone (default Asia/Ho_Chi_Minh).
 */
export function formatUtcToLocal(
  isoUtc: string | Date | null | undefined,
  timeZone: string = DEFAULT_TIMEZONE
): string {
  const date = parseUtcDate(isoUtc);
  if (!date) {
    return "—";
  }
  const activeTz = (timeZone || DEFAULT_TIMEZONE).trim() || DEFAULT_TIMEZONE;
  const parts = buildDateTimeParts(date, activeTz, true);

  const map = new Map(parts.map((p) => [p.type, p.value]));
  const yyyy = map.get("year") ?? "0000";
  const mm = map.get("month") ?? "00";
  const dd = map.get("day") ?? "00";
  const hh = map.get("hour") ?? "00";
  const min = map.get("minute") ?? "00";
  const ss = map.get("second") ?? "00";
  const suffix = ` ${getTimezoneAbbreviation(activeTz)}`;
  return `${yyyy}-${mm}-${dd} ${hh}:${min}:${ss}${suffix}`;
}

/**
 * Formats a UTC ISO timestamp to compact `YYYY-MM-DD HH:mm` in operator timezone.
 */
export function formatUtcDateShort(
  isoUtc: string | Date | null | undefined,
  timeZone: string = DEFAULT_TIMEZONE
): string {
  const date = parseUtcDate(isoUtc);
  if (!date) {
    return "—";
  }
  const activeTz = (timeZone || DEFAULT_TIMEZONE).trim() || DEFAULT_TIMEZONE;
  const parts = buildDateTimeParts(date, activeTz, false);

  const map = new Map(parts.map((p) => [p.type, p.value]));
  return `${map.get("year") ?? "0000"}-${map.get("month") ?? "00"}-${map.get("day") ?? "00"} ${map.get("hour") ?? "00"}:${map.get("minute") ?? "00"}`;
}

/**
 * Formats relative elapsed time against a reference timestamp (defaults to now).
 */
export function formatRelativeAge(
  isoUtc: string | Date | null | undefined,
  nowMs: number = Date.now()
): string {
  const date = parseUtcDate(isoUtc);
  if (!date) {
    return "—";
  }
  const diffSeconds = Math.round((nowMs - date.getTime()) / 1000);
  if (diffSeconds < 0) {
    const abs = Math.abs(diffSeconds);
    if (abs < 60) return `in ${abs}s`;
    if (abs < 3600) return `in ${Math.floor(abs / 60)}m`;
    if (abs < 86400) return `in ${Math.floor(abs / 3600)}h`;
    return `in ${Math.floor(abs / 86400)}d`;
  }
  if (diffSeconds < 60) return `${diffSeconds}s ago`;
  if (diffSeconds < 3600) return `${Math.floor(diffSeconds / 60)}m ago`;
  if (diffSeconds < 86400) return `${Math.floor(diffSeconds / 3600)}h ago`;
  return `${Math.floor(diffSeconds / 86400)}d ago`;
}
