import { useRef } from "react";
import { Button, Input, type InputRef } from "antd";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SearchGlyph } from "@/components/extensions/ExtensionFilters";
import styles from "./SearchField.module.less";

type Props = {
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
  label?: string;
  className?: string;
} & (
  | { mode: "instant"; onSubmit?: never }
  | { mode: "submit"; onSubmit: (value: string) => void; enterOnly?: boolean }
);

/** Only the host knows how to debounce, persist or fetch a query. */
export function SearchField(props: Props) {
  const {
    value,
    placeholder,
    label = placeholder,
    className,
    mode,
    onChange,
    onSubmit,
  } = props;
  const { t } = useTranslation();
  const input = useRef<InputRef>(null);
  const composing = useRef(false);
  const clear = () => {
    onChange("");
    onSubmit?.("");
    input.current?.focus({ preventScroll: true });
  };
  const common = {
    value,
    placeholder,
    "aria-label": label,
    className,
    ref: input,
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
      const next = e.target.value;
      onChange(next);
      if (!next && !composing.current) onSubmit?.("");
    },
    onCompositionStart: () => {
      composing.current = true;
    },
    onCompositionEnd: () => {
      composing.current = false;
    },
    onKeyDown: (e: React.KeyboardEvent<HTMLInputElement>) => {
      if (
        e.defaultPrevented ||
        composing.current ||
        e.nativeEvent.isComposing ||
        e.keyCode === 229
      )
        return;
      if (e.key === "Escape" && value) {
        e.preventDefault();
        e.stopPropagation();
        clear();
      }
    },
    // Keep the affix wrapper mounted when the clear action appears.
    suffix: (
      <>
        {value && (
          <button
            type="button"
            className={styles.clear}
            data-search-clear
            aria-label={t("tools.clearQuery")}
            onClick={clear}
          >
            <X size={15} aria-hidden />
          </button>
        )}
      </>
    ),
  };
  if (mode === "submit" && !props.enterOnly) {
    return (
      <Input.Search
        {...common}
        enterKeyHint="search"
        enterButton={
          <Button
            type="default"
            aria-label={t("common.search")}
            icon={<SearchGlyph />}
          />
        }
        onSearch={(text, e) => {
          if (
            composing.current ||
            (e &&
              "keyCode" in e &&
              (e.keyCode === 229 || e.nativeEvent.isComposing))
          )
            return;
          onSubmit(text);
        }}
      />
    );
  }
  return (
    <Input
      {...common}
      prefix={<SearchGlyph />}
      enterKeyHint={mode === "submit" ? "search" : undefined}
      onPressEnter={(e) => {
        if (
          !composing.current &&
          !e.nativeEvent.isComposing &&
          e.keyCode !== 229
        )
          onSubmit?.(e.currentTarget.value);
      }}
    />
  );
}
