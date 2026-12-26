import type { ReactNode } from "react";
import styles from "./index.module.less";

export function SourceFrame({
  language,
  actions,
  children,
}: {
  language: string;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      className={`${styles.block} qwenpaw-code-block`}
      data-language={language || "text"}
    >
      <header className={styles.sourceHeader}>
        <span className={styles.language}>{language || "text"}</span>
        {actions}
      </header>
      <div className={styles.panel}>{children}</div>
    </section>
  );
}
