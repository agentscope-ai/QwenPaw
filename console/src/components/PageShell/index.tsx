import { createContext, useContext, type ReactNode, type Ref } from "react";
import { PageHeader } from "../PageHeader";
import styles from "./index.module.less";

type PageShellMode = "standard" | "compat";

export interface PageShellProps {
  title: ReactNode;
  description?: ReactNode;
  center?: ReactNode;
  extra?: ReactNode;
  subRow?: ReactNode;
  children: ReactNode;
  className?: string;
  contentClassName?: string;
  mode?: PageShellMode;
}

const PageShellContext = createContext(false);

type CollectionPageShellProps = Pick<
  PageShellProps,
  "title" | "extra" | "children" | "className"
> & { busy?: boolean; rootRef?: Ref<HTMLDivElement> };

export function CollectionPageShell({
  title,
  extra,
  children,
  className,
  rootRef,
  busy,
}: CollectionPageShellProps) {
  const nested = useContext(PageShellContext);

  return (
    <PageShellContext.Provider value>
      <div
        ref={rootRef}
        data-page-shell="collection"
        className={`${styles.collection} ${className ?? ""}`.trim()}
        {...(busy ? { inert: "", "aria-busy": true } : {})}
      >
        {!nested && (
          <h1 className={styles.srOnly} data-page-title="sr-only">
            {title}
          </h1>
        )}
        <PageHeader current={title} extra={extra} />
        {children}
      </div>
    </PageShellContext.Provider>
  );
}

export function PageShell({
  title,
  description,
  center,
  extra,
  subRow,
  children,
  className,
  contentClassName,
  mode = "standard",
}: PageShellProps) {
  const nested = useContext(PageShellContext);
  const compatibilityMode = mode === "compat";

  return (
    <PageShellContext.Provider value>
      <div
        className={`${compatibilityMode ? styles.compat : styles.shell} ${
          className ?? ""
        }`.trim()}
        data-page-shell={mode}
      >
        {!nested && compatibilityMode && (
          <h1 className={styles.srOnly} data-page-title="sr-only">
            {title}
          </h1>
        )}
        {!compatibilityMode && (
          <header className={styles.header}>
            <div className={styles.leading}>
              {nested ? (
                <div className={styles.title}>{title}</div>
              ) : (
                <h1 className={styles.title} data-page-title="visible">
                  {title}
                </h1>
              )}
              {description && (
                <p className={styles.description}>{description}</p>
              )}
              {subRow && <div className={styles.subRow}>{subRow}</div>}
            </div>
            {center && <div className={styles.center}>{center}</div>}
            {extra && <div className={styles.extra}>{extra}</div>}
          </header>
        )}
        <div
          className={`${
            compatibilityMode ? styles.compatContent : styles.content
          } ${contentClassName ?? ""}`.trim()}
        >
          {children}
        </div>
      </div>
    </PageShellContext.Provider>
  );
}
