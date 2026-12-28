import type { ReactNode } from "react";

/** The owner keeps the switch and field state. Only dependent content is exchanged. */
export function ConditionalSetting({
  enabled,
  className,
  header,
  summary,
  children,
}: {
  enabled: boolean;
  className?: string;
  header: ReactNode;
  summary?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className={className} data-disabled={!enabled}>
      {header}
      {enabled ? children : summary}
    </section>
  );
}
