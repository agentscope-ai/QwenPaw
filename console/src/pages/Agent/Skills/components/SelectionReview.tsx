import { useTranslation } from "react-i18next";
import css from "./CollectionControls.module.less";

export function SelectionReview({
  names,
  hidden,
  owner,
  selected = names.length,
  verb,
}: {
  names: string[];
  hidden: string[];
  owner?: string;
  selected?: number;
  verb?: string;
}) {
  const { t } = useTranslation();
  const excluded = new Set(hidden);
  const shown = names.filter((n) => !excluded.has(n));
  const warning = t("skills.outside", { count: hidden.length });
  const list = (items: string[]) => (
    <ul>
      {items.map((n) => (
        <li key={n}>{n}</li>
      ))}
    </ul>
  );
  return (
    <div>
      {owner && <p>{owner}</p>}
      {selected !== names.length && (
        <p>
          {t("skills.selectedCount", { count: selected })} · {verb}{" "}
          {names.length} ·{" "}
          {t("skills.unchangedCount", { count: selected - names.length })}
        </p>
      )}
      {hidden.length > 0 && <strong>{warning}</strong>}
      {names.length === 1 ? (
        <strong style={{ display: "block", overflowWrap: "anywhere" }}>
          {names[0]}
        </strong>
      ) : (
        <details>
          <summary>
            {verb
              ? verb + " (" + names.length + ")"
              : t("skills.selectedCount", { count: names.length })}
          </summary>
          <div className={css.names} tabIndex={0}>
            {shown.length > 0 && (
              <>
                {!!hidden.length && (
                  <strong>
                    {t("tools.matchCount", { count: shown.length })}
                  </strong>
                )}
                {list(shown)}
              </>
            )}
            {hidden.length > 0 && (
              <>
                <strong>{warning}</strong>
                {list(hidden)}
              </>
            )}
          </div>
        </details>
      )}
    </div>
  );
}
