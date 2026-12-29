import { InputNumber, type InputNumberProps } from "antd";
import type { MouseEvent } from "react";
import { Minus, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { motion, useReducedMotion } from "motion/react";
import styles from "./NumberStepper.module.less";

/** A bounded stepper that retains direct numeric entry and Form semantics. */
export function NumberStepper({
  value,
  onChange,
  min,
  max,
  step = 1,
  disabled,
  style,
  rootClassName,
  onAdjust,
  ...props
}: InputNumberProps<number> & {
  /** Commit button adjustments immediately for fields that defer typing until blur. */
  onAdjust?: (next: number) => void;
}) {
  const { t } = useTranslation();
  const reduced = useReducedMotion();
  const keepInputFocus = (event: MouseEvent<HTMLButtonElement>) => {
    // A pointer step must not blur (and commit) the active input first.
    if (
      onAdjust ||
      event.currentTarget.parentElement?.matches(":focus-within")
    ) {
      event.preventDefault();
    }
  };
  const adjust = (direction: number) => {
    const next = Number(
      ((value ?? min ?? 0) + direction * Number(step)).toFixed(8),
    );
    const bounded = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, next));
    onChange?.(bounded);
    onAdjust?.(bounded);
  };
  return (
    <div
      className={`${styles.stepper} ${rootClassName ?? ""}`}
      style={style}
      data-disabled={disabled || props.readOnly || undefined}
      onClick={(event) => {
        // The reserved button slots also activate the input on first click.
        if (
          event.target === event.currentTarget &&
          !disabled &&
          !props.readOnly
        ) {
          event.currentTarget.querySelector("input")?.focus();
        }
      }}
    >
      <motion.button
        type="button"
        aria-label={t("common.decrease")}
        disabled={
          disabled ||
          props.readOnly ||
          (value != null && min != null && value <= min)
        }
        onMouseDown={keepInputFocus}
        onClick={() => adjust(-1)}
        whileTap={reduced ? undefined : { scale: 0.96 }}
      >
        <Minus size={16} />
      </motion.button>
      <InputNumber
        {...props}
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={onChange}
        disabled={disabled}
        controls={false}
        variant="borderless"
      />
      <motion.button
        type="button"
        aria-label={t("common.increase")}
        disabled={
          disabled ||
          props.readOnly ||
          (value != null && max != null && value >= max)
        }
        onMouseDown={keepInputFocus}
        onClick={() => adjust(1)}
        whileTap={reduced ? undefined : { scale: 0.96 }}
      >
        <Plus size={16} />
      </motion.button>
    </div>
  );
}
