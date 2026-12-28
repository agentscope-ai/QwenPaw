import { LayoutGrid, List } from "lucide-react";
import { useTranslation } from "react-i18next";
import styles from "./ViewToggle.module.less";

export type CollectionView = "card" | "list";

interface Props {
  value: CollectionView;
  onChange: (value: CollectionView) => void;
  className: string;
  buttonClassName?: string;
}

/** The host owns geometry, filtering and persistence. */
export function ViewToggle({
  value,
  onChange,
  className,
  buttonClassName,
}: Props) {
  const { t } = useTranslation();
  return (
    <div
      className={`${styles.views} ${className}`}
      role="group"
      aria-label={t("common.view")}
    >
      {(["card", "list"] as const).map((mode) => {
        const Icon = mode === "card" ? LayoutGrid : List;
        const label = t(
          mode === "card" ? "skills.gridView" : "skills.listView",
        );
        return (
          <button
            key={mode}
            type="button"
            className={buttonClassName}
            data-press
            title={label}
            aria-label={label}
            aria-pressed={value === mode}
            onClick={(e) => {
              const button = e.currentTarget;
              onChange(mode);
              // A narrow toolbar only exposes the other mode. Do not steal focus
              // if another control was selected before the next frame.
              requestAnimationFrame(() => {
                if (
                  !button.isConnected ||
                  getComputedStyle(button).display !== "none"
                )
                  return;
                if (
                  document.activeElement === document.body ||
                  document.activeElement === button
                )
                  button.parentElement
                    ?.querySelector<HTMLButtonElement>(
                      'button[aria-pressed="false"]',
                    )
                    ?.focus({ preventScroll: true });
              });
            }}
          >
            <Icon size={17} aria-hidden />
          </button>
        );
      })}
    </div>
  );
}
