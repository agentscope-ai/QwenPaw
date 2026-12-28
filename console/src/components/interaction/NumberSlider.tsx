import { InputNumber } from "@/components/interaction/LocalizedInputNumber";
import { NumberStepper } from "./NumberStepper";
import { Slider } from "antd";
import { useState } from "react";
import NumberFlow from "@number-flow/react";
import styles from "./NumberSlider.module.less";

/** A direct control with a precise value for keyboard users. */
export function NumberSlider({
  value,
  onChange,
  min = 0,
  max = 1000,
  step = 1,
  label,
  marks,
  stepper,
  disabled = false,
}: {
  value?: number;
  onChange?: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
  label?: string;
  marks?: Record<number, string>;
  disabled?: boolean;
  /** Set sliderOnlyMax when max describes a suggested range, not a field limit. */
  stepper?: { id?: string; suffix?: string; sliderOnlyMax?: boolean };
}) {
  const [editing, setEditing] = useState(false);
  const limit = stepper?.sliderOnlyMax ? undefined : max;
  return (
    <div
      className={`${styles.control} ${stepper ? styles.adjustable : ""} ${
        marks ? styles.withMarks : ""
      }`}
    >
      <Slider
        disabled={disabled}
        marks={marks}
        ariaLabelForHandle={label}
        tooltip={{ open: false }}
        ariaValueTextFormatterForHandle={
          stepper?.suffix ? (n) => String(n) + stepper.suffix : undefined
        }
        style={{ flex: 1, minWidth: 70 }}
        min={min}
        max={
          stepper && !stepper.sliderOnlyMax ? max : Math.max(max, value ?? min)
        }
        step={step}
        value={value}
        onChange={onChange}
      />
      {stepper ? (
        <NumberStepper
          id={stepper.id}
          aria-label={label}
          suffix={stepper.suffix}
          value={value}
          style={{ width: "var(--number-stepper-width, 144px)", flexShrink: 0 }}
          min={min}
          max={limit}
          step={step}
          disabled={disabled}
          onChange={(n) => {
            if (n != null && n >= min && (limit == null || n <= limit))
              onChange?.(n);
          }}
        />
      ) : editing ? (
        <InputNumber
          disabled={disabled}
          autoFocus
          onBlur={() => setEditing(false)}
          onPressEnter={() => setEditing(false)}
          aria-label={label}
          style={{ width: 84, flexShrink: 0 }}
          min={min}
          step={step}
          value={value}
          onChange={(next) => {
            if (typeof next === "number") onChange?.(next);
          }}
        />
      ) : (
        <button
          disabled={disabled}
          type="button"
          className={styles.value}
          aria-label={label}
          onClick={() => setEditing(true)}
        >
          <NumberFlow
            value={value ?? min}
            respectMotionPreference
            transformTiming={{ duration: 180, easing: "ease-out" }}
            format={{ maximumFractionDigits: 6, useGrouping: false }}
          />
        </button>
      )}
    </div>
  );
}
