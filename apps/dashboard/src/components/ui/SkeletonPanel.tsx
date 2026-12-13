import React from "react";
import { StatusBadge } from "@/components/ui/StatusBadge";

interface SkeletonSectionProps {
  screenCode: string;
  endpointHint: string;
  plannedCapabilities: string[];
}

/**
 * Operate-mode skeleton frame used by Phase 7 route placeholders prior to
 * data-binding tasks T032–T035. Keeps structure clean without fake metrics.
 */
export function SkeletonSection({
  screenCode,
  endpointHint,
  plannedCapabilities,
}: SkeletonSectionProps) {
  return (
    <section
      aria-label={`${screenCode} workspace`}
      className="space-y-4"
    >
      <div className="panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
          <div className="flex items-center gap-2">
            <StatusBadge tone="info" mono>
              {screenCode}
            </StatusBadge>
            <span className="t-small font-medium text-ink">
              Console Route Ready
            </span>
          </div>
          <code className="t-mono rounded-sm bg-surface-alt px-2 py-0.5 text-xs text-muted">
            {endpointHint}
          </code>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {plannedCapabilities.map((item) => (
            <div
              key={item}
              className="rounded-sm border border-border bg-bg p-3"
            >
              <p className="t-small text-ink">{item}</p>
              <div
                aria-hidden="true"
                className="mt-2.5 h-2 w-2/3 rounded-sm bg-surface-alt"
              />
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
