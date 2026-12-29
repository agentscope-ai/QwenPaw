import { AutoComplete, Input } from "antd";
import styles from "../index.module.less";
import { useState } from "react";
import { useTranslation } from "react-i18next";

const choices = {
  files: [1, 7, 14, 30, 90, 180, 365],
  days: [7, 30, 90, 180, 365, 0],
  qpm: [30, 60, 120, 300, 600, 0],
  tokens: [8000, 16000, 32000, 64000, 120000, -1],
};

type Props = {
  kind: keyof typeof choices;
  value?: number;
  id?: string;
  label: string;
  onChange?: (value: number | null) => void;
};

/** Presets and arbitrary integer limits share a single numeric form field. */
export function LimitInput({
  kind,
  value,
  onChange,
  label,
  ...inputProps
}: Props) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const special = t(
    kind === "days" ? "runtimeDesign.forever" : "runtimeDesign.unlimited",
  );
  const unit =
    kind === "days" || kind === "files"
      ? t("runtimeDesign.days")
      : kind === "qpm"
      ? t("runtimeDesign.requests")
      : "";
  const raw = value == null ? "" : String(value);
  const display =
    kind !== "files" && value != null && value <= 0
      ? special
      : value == null
      ? ""
      : value.toLocaleString("en-US");
  return (
    <AutoComplete
      {...inputProps}
      className={styles.limitInput}
      allowClear={false}
      value={editing ? raw : display}
      options={choices[kind].map((n) => ({
        value: String(n),
        label: n <= 0 ? special : [n, unit].join(" "),
      }))}
      filterOption={false}
      virtual={false}
      onFocus={(event) => {
        setEditing(true);
        const field = event.target;
        if (field instanceof HTMLInputElement)
          requestAnimationFrame(() => {
            if (document.activeElement === field) field.select();
          });
      }}
      onBlur={() => setEditing(false)}
      onChange={(text: string) => {
        const number = text
          .trim()
          .replace(/^(\d{1,3})(,\d{3})+$/, (x) => x.replace(/,/g, ""));
        if (number === "") {
          onChange?.(null);
          return;
        }
        if (
          (/^\d+$/.test(number) || (kind === "tokens" && number === "-1")) &&
          Number.isSafeInteger(Number(number)) &&
          (kind !== "files" || (Number(number) >= 1 && Number(number) <= 365))
        )
          onChange?.(Number(number));
      }}
    >
      <Input
        aria-label={label}
        inputMode="numeric"
        autoComplete="off"
        suffix={<span>{value != null && value > 0 ? unit : ""}</span>}
      />
    </AutoComplete>
  );
}
