import type { ReactNode } from "react";
import styles from "../index.module.less";

export function RuntimeSettingRow({
  title,
  description,
  children,
  help,
}: {
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  help?: string;
}) {
  return (
    <div className={styles.workspaceRow} data-setting-block="">
      <div className={styles.workspaceLabel}>
        <span title={help}>{title}</span>
        {description && <small>{description}</small>}
      </div>
      {children}
    </div>
  );
}
