import { retryDelays } from "./retryTiming";
import { motion, useReducedMotion } from "motion/react";
import NumberFlow from "@number-flow/react";
import { Form } from "antd";
import { NumberSlider } from "@/components/interaction/NumberSlider";
import { useTranslation } from "react-i18next";
import styles from "./RuntimeVisuals.module.less";

export function RatioControl({
  value,
  onChange,
  step = 1,
  min,
  max,
  label,
  id,
}: {
  value?: number;
  onChange?: (value: number) => void;
  step?: number;
  min: number;
  max: number;
  label: string;
  id?: string;
}) {
  const percent = value == null ? undefined : Number((value * 100).toFixed(8));
  return (
    <NumberSlider
      label={label}
      value={percent}
      step={step}
      min={min}
      max={max}
      stepper={{ id, suffix: "%" }}
      onChange={(next) => onChange?.(next / 100)}
    />
  );
}
export function ContextBudgetOverview({
  capacity,
  trigger,
  retained,
}: {
  capacity: number;
  trigger: number;
  retained: number;
}) {
  const { t } = useTranslation();
  const reduced = useReducedMotion();
  const triggerRatio = capacity > 0 ? Math.min(1, trigger / capacity) : 0;
  return (
    <div className={styles.budget}>
      <div className={styles.legend}>
        {(
          [
            ["capacity", capacity],
            ["retained", retained],
            ["trigger", trigger],
          ] as const
        ).map(([key, value]) => (
          <div key={key}>
            <span>{t("runtimeDesign." + key)}</span>
            <strong>
              <NumberFlow value={value} respectMotionPreference />
            </strong>
          </div>
        ))}
      </div>
      <p>tokens · {t("runtimeDesign.budgetHint")}</p>
      <div className={styles.budgetRail} aria-hidden="true">
        <motion.div
          initial={false}
          animate={{ width: triggerRatio * 100 + "%" }}
          transition={{ duration: reduced ? 0 : 0.2 }}
        />
      </div>
    </div>
  );
}

export function RetryTimeline() {
  const { t } = useTranslation();
  const retries = Form.useWatch("llm_max_retries") ?? 3;
  const base = Form.useWatch("llm_backoff_base") ?? 1;
  const cap = Form.useWatch("llm_backoff_cap") ?? 30;
  const delays = retryDelays(retries, base, cap);

  return (
    <div className={styles.timeline}>
      <div className={styles.timelineHeader}>
        <span>{t("runtimeDesign.retryPreview")}</span>
        <span>{t("runtimeDesign.seconds")}</span>
      </div>
      <div className={styles.attempts}>
        {delays.map((delay, index) => (
          <div
            key={index}
            className={styles.attempt}
            title={t("runtimeDesign.retryAttempt", { count: index + 1 })}
          >
            <span>
              <NumberFlow
                value={delay}
                format={{ maximumFractionDigits: 2 }}
                respectMotionPreference
              />
            </span>
          </div>
        ))}
        {retries > 8 && (
          <span className={styles.remaining}>+{retries - 8}</span>
        )}
      </div>
    </div>
  );
}
