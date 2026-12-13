import React from "react";

export type BadgeTone =
  | "neutral"
  | "primary"
  | "info"
  | "success"
  | "warning"
  | "danger";

interface StatusBadgeProps {
  tone?: BadgeTone;
  icon?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  mono?: boolean;
}

const TONE_CLASSES: Record<BadgeTone, string> = {
  neutral: "bg-surface-alt text-muted border-border-strong",
  primary: "bg-primary-soft text-primary border-primary/30",
  info: "bg-info-soft text-info border-info/30",
  success: "bg-success-soft text-success border-success/30",
  warning: "bg-warning-soft text-warning border-warning/30",
  danger: "bg-danger-soft text-danger border-danger/30",
};

/**
 * Accessible Operate-mode badge: always pairs color surface + border + label
 * and optional icon so status is never conveyed by color alone.
 */
export function StatusBadge({
  tone = "neutral",
  icon,
  children,
  className = "",
  mono = false,
}: StatusBadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-sm border px-2 py-0.5 text-xs font-medium leading-4 ${
        mono ? "font-mono" : "font-sans"
      } ${TONE_CLASSES[tone]} ${className}`}
    >
      {icon ? <span className="inline-flex shrink-0">{icon}</span> : null}
      <span>{children}</span>
    </span>
  );
}
