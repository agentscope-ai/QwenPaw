import { useState, type ReactNode } from "react";
import styles from "../index.module.less";
import { ChevronDown, ChevronRight } from "lucide-react";

import loopStyles from "./AgentLoopCard.module.less";

/**
 * Reserve disclosure for editable parameters. Keep fixed rules in BuiltInIntro. `extra`
 * renders a control (typically a Switch) at the right edge of the header,
 * outside the expand button so it stays a valid, focusable control.
 */
export function LockedGateCard({
  title,
  description,
  searchLabels,
  extra,
  children,
}: {
  title: string;
  description?: string;
  searchLabels?: string[];
  extra?: ReactNode;
  children: ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const summary = (
    <button
      type="button"
      className={`${loopStyles.gateSummary} ${loopStyles.builtInGateSummary}`}
      data-settings-labels={searchLabels?.join("\u001f")}
      aria-expanded={expanded}
      onClick={() => setExpanded((value) => !value)}
    >
      {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
      <span className={loopStyles.gateCopy}>
        <strong>{title}</strong>
        {description && <small>{description}</small>}
      </span>
    </button>
  );
  return (
    <div className={loopStyles.gateCard}>
      {extra ? (
        <div className={loopStyles.gateSummaryRow}>
          {summary}
          <span className={loopStyles.gateExtra}>{extra}</span>
        </div>
      ) : (
        summary
      )}
      {expanded ? (
        <div className={loopStyles.gateDetails}>
          <div className={styles.templateRows}>{children}</div>
        </div>
      ) : null}
    </div>
  );
}

export function BuiltInIntro({ description }: { description: string }) {
  return <div className={loopStyles.builtInIntro}>{description}</div>;
}
