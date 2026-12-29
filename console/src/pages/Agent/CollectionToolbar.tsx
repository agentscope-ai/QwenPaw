import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import {
  ViewToggle,
  type CollectionView,
} from "@/components/interaction/ViewToggle";
import { Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { overlayOpen } from "./toolbarOverlay";
import css from "./CollectionToolbar.module.less";

type Props = (
  | { view: CollectionView; onView: (view: CollectionView) => void }
  | { view?: never; onView?: never }
) & {
  statusValues?: [string, string, string];
  groupLabel?: string;
  statusLabels?: [string, string, string];
  resetLabel?: string;
  counts: number[];
  status: string;
  onStatus: (value: string) => void;
  searchRef: RefObject<HTMLInputElement>;
  placeholder: string;
  query: string;
  onQuery: (value: string) => void;
  action?: ReactNode;
  matched: number;
  chips?: ReactNode;
  onReset: () => void;
};

export function CollectionViewToggle({
  value,
  onChange,
}: {
  value: CollectionView;
  onChange: (next: CollectionView) => void;
}) {
  return <ViewToggle value={value} onChange={onChange} className={css.views} />;
}
export function CollectionToolbar({
  counts,
  statusValues,
  groupLabel,
  statusLabels,
  resetLabel,
  status,
  onStatus,
  searchRef,
  placeholder,
  query,
  onQuery,
  action,
  view,
  onView,
  matched,
  chips,
  onReset,
}: Props) {
  const { t } = useTranslation();
  const composing = useRef(false);
  useEffect(() => {
    const shortcut = (e: KeyboardEvent) => {
      if (
        e.key !== "/" ||
        e.defaultPrevented ||
        e.isComposing ||
        e.keyCode === 229 ||
        e.ctrlKey ||
        e.altKey ||
        e.metaKey ||
        e.shiftKey ||
        (e.target instanceof HTMLElement &&
          (e.target.isContentEditable ||
            e.target.closest(
              'input, textarea, select, [role="textbox"], [role="combobox"], [contenteditable="true"]',
            ))) ||
        overlayOpen()
      )
        return;
      e.preventDefault();
      searchRef.current?.focus();
    };
    document.addEventListener("keydown", shortcut);
    return () => document.removeEventListener("keydown", shortcut);
  }, [searchRef]);

  const clear = () => {
    onQuery("");
    searchRef.current?.focus();
  };
  const statuses = statusValues ?? ["all", "enabled", "disabled"];
  const labels = statusLabels ?? [
    t("common.all"),
    t("tools.filterEnabled"),
    t("tools.filterDisabled"),
  ];
  return (
    <div className={css.root}>
      <div className={css.toolbar}>
        <div
          className={css.tabs}
          role="group"
          aria-label={groupLabel ?? t("skills.statusLabel")}
        >
          {statuses.map((value, i) => (
            <button
              key={value}
              type="button"
              aria-pressed={status === value}
              onClick={() => onStatus(value)}
              onKeyDown={(event) => {
                if (
                  event.altKey ||
                  event.ctrlKey ||
                  event.metaKey ||
                  event.shiftKey
                )
                  return;
                const forward =
                  event.key === "ArrowRight" || event.key === "ArrowDown";
                if (
                  !forward &&
                  event.key !== "ArrowLeft" &&
                  event.key !== "ArrowUp"
                )
                  return;
                event.preventDefault();
                const next =
                  (i + (forward ? 1 : -1) + statuses.length) % statuses.length;
                const buttons =
                  event.currentTarget.parentElement?.querySelectorAll("button");
                buttons?.[next]?.focus();
                onStatus(statuses[next]);
              }}
            >
              {labels[i]} <span>{counts[i]}</span>
            </button>
          ))}
        </div>
        <div className={css.controls}>
          <div
            className={css.search}
            onClick={() => searchRef.current?.focus()}
          >
            <Search size={16} aria-hidden />
            <input
              ref={searchRef}
              aria-label={placeholder}
              placeholder={placeholder}
              value={query}
              onChange={(e) => onQuery(e.target.value)}
              onCompositionStart={() => {
                composing.current = true;
              }}
              onCompositionEnd={() => {
                composing.current = false;
              }}
              onKeyDown={(e) => {
                if (e.key !== "Escape" || e.defaultPrevented) return;
                if (
                  composing.current ||
                  e.nativeEvent.isComposing ||
                  e.keyCode === 229
                ) {
                  e.stopPropagation();
                  return;
                }
                if (overlayOpen()) return;
                // An empty search must not forward Escape to batch selection.
                e.stopPropagation();
                e.preventDefault();
                if (query) clear();
              }}
            />
            {query ? (
              <button
                type="button"
                aria-label={t("tools.clearQuery")}
                onClick={clear}
              >
                <X size={16} aria-hidden />
              </button>
            ) : (
              <kbd aria-hidden>/</kbd>
            )}
          </div>
          {(action || onView) && (
            <div className={css.trailing}>
              {action}
              {onView && (
                <CollectionViewToggle value={view} onChange={onView} />
              )}
            </div>
          )}
        </div>
      </div>
      {(query.trim() || status !== "all" || chips) && (
        <div className={css.summary}>
          <span aria-live="polite">
            {t("tools.matchSummary", { count: matched, total: counts[0] })}
          </span>
          {chips}
          <button
            type="button"
            onClick={() => {
              onReset();
              searchRef.current?.focus();
            }}
          >
            {resetLabel ?? t("tools.clearFilters")}
          </button>
        </div>
      )}
    </div>
  );
}
