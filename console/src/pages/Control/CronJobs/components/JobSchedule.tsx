import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Form, Input, Select, Button } from "@agentscope-ai/design";
import { DatePicker, Popover, Segmented, Switch } from "antd";
import type { Dayjs } from "dayjs";
import dayjs from "dayjs";
import { Clock3 } from "lucide-react";
import InlineHelp from "@/components/InlineHelp";
import { DurationWheel } from "@/components/interaction/DurationWheel";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import { useTimezoneOptions } from "../../../../hooks/useTimezoneOptions";
import { isFutureStart } from "./templates";
import { WeekdaySelector } from "@/components/interaction/WeekdaySelector";
import type { EditorValues } from "./editorSummary";
import styles from "./Editor.module.less";

function ScheduleTime({
  value,
  onChange,
  id,
}: {
  value?: Dayjs;
  onChange?: (value: Dayjs) => void;
  id?: string;
}) {
  const { t } = useTranslation();
  const [minutes, setMinutes] = useState<number | null>(null);
  const open = minutes !== null;
  const button = useRef<HTMLButtonElement>(null);
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const resize = () => setMinutes(null);
    window.addEventListener("resize", resize);
    const frame = requestAnimationFrame(
      () =>
        body.current
          ?.querySelector<HTMLElement>('[role="spinbutton"],input')
          ?.focus({ preventScroll: true }),
    );
    return () => {
      window.removeEventListener("resize", resize);
      cancelAnimationFrame(frame);
    };
  }, [open]);
  function finish(commit: boolean) {
    if (commit && minutes !== null)
      onChange?.(
        (value ?? dayjs())
          .hour(Math.floor(minutes / 60))
          .minute(minutes % 60)
          .second(0),
      );
    setMinutes(null);
    button.current?.focus({ preventScroll: true });
  }
  return (
    <Popover
      trigger="click"
      open={open}
      placement="bottomRight"
      destroyOnHidden
      arrow={false}
      onOpenChange={(next) =>
        setMinutes(
          next ? (value ? value.hour() * 60 + value.minute() : 540) : null,
        )
      }
      content={
        <div
          ref={body}
          role="dialog"
          aria-label={t("cronJobs.cronTime")}
          data-vaul-no-drag=""
          className={styles.timePopup}
          onKeyDown={(e) => {
            if (
              e.key === "Escape" ||
              (e.key === "Enter" &&
                (e.target as HTMLElement).getAttribute("role") === "spinbutton")
            ) {
              e.preventDefault();
              e.stopPropagation();
              finish(e.key === "Enter");
            }
            if (e.key === "Tab") {
              const nodes = Array.from(
                e.currentTarget.querySelectorAll<HTMLElement>(
                  '[role="spinbutton"],input,button',
                ),
              );
              const index = nodes.indexOf(e.target as HTMLElement);
              if (index !== -1) {
                e.preventDefault();
                nodes[
                  (index + nodes.length + (e.shiftKey ? -1 : 1)) % nodes.length
                ].focus();
              }
            }
          }}
        >
          <DurationWheel compact value={minutes ?? 0} onChange={setMinutes} />
          <div className={styles.buttons}>
            <Button htmlType="button" onClick={() => finish(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              htmlType="button"
              type="primary"
              onClick={() => finish(true)}
            >
              {t("common.confirm")}
            </Button>
          </div>
        </div>
      }
    >
      <button
        id={id}
        type="button"
        ref={button}
        className={styles.clock}
        aria-expanded={open}
        aria-haspopup="dialog"
      >
        <Clock3 size={15} />
        {value?.format("HH:mm") ?? "—"}
      </button>
    </Popover>
  );
}

function DateTime({
  defaultHour = 9,
  id,
  value,
  onChange,
}: {
  id?: string;
  value?: Dayjs;
  defaultHour?: number;
  onChange?: (next: Dayjs | null) => void;
}) {
  return (
    <div className={styles.pair}>
      <DatePicker
        id={id}
        value={value}
        format="YYYY-MM-DD"
        onChange={(date) =>
          onChange?.(
            date
              ? date
                  .hour(value?.hour() ?? defaultHour)
                  .minute(value?.minute() ?? 0)
              : null,
          )
        }
      />
      {value && <ScheduleTime value={value} onChange={onChange} />}
    </div>
  );
}

export function JobSchedule({
  draft,
  fromTemplate,
}: {
  draft: EditorValues;
  fromTemplate?: boolean;
}) {
  const { t } = useTranslation();
  const zones = useTimezoneOptions();
  const freq = draft.cronType;
  return (
    <section className={styles.plan}>
      <Form.Item
        className={styles.inline}
        label={t("cronJobs.scheduleTimezone")}
        name={["schedule", "timezone"]}
        data-settings-target="cronJobs.scheduleTimezone"
      >
        <Select
          aria-label={t("cronJobs.scheduleTimezone")}
          showSearch
          placeholder={t("cronJobs.selectTimezone")}
          optionFilterProp="label"
          optionLabelProp="value"
          popupMatchSelectWidth={300}
          optionRender={(option) => (
            <span style={{ whiteSpace: "normal", overflowWrap: "anywhere" }}>
              {option.label}
            </span>
          )}
          options={zones}
        />
      </Form.Item>
      <Form.Item
        className={styles.inline}
        label={t("cronJobs.scheduleType")}
        name="scheduleType"
        data-settings-target="cronJobs.scheduleType"
        rules={[
          { required: true, message: t("cronJobs.pleaseSelectScheduleType") },
        ]}
      >
        <Segmented
          aria-label={t("cronJobs.scheduleType")}
          block
          options={[
            { value: "cron", label: t("cronJobs.editor.recurring") },
            { value: "once", label: t("cronJobs.editor.date") },
          ]}
        />
      </Form.Item>
      {draft.scheduleType === "once" ? (
        <>
          <Form.Item
            name="onceRunAt"
            dependencies={[["schedule", "timezone"]]}
            label={t("cronJobs.onceRunAt")}
            rules={[
              { required: true, message: t("cronJobs.pleaseInputRunAt") },
              ({ getFieldValue }) => ({
                validator: (_, value: Dayjs | null) =>
                  !fromTemplate ||
                  !value ||
                  isFutureStart(
                    value,
                    getFieldValue(["schedule", "timezone"]) || "UTC",
                  )
                    ? Promise.resolve()
                    : Promise.reject(new Error(t("cronJobs.surfaces.future"))),
              }),
            ]}
          >
            <DateTime
              defaultHour={
                fromTemplate &&
                draft.meta?.template_id === "once_agent_business_trip_prep"
                  ? 20
                  : 9
              }
            />
          </Form.Item>
          <Form.Item
            name="onceRepeatEnabled"
            label={t("cronJobs.repeatEnabled")}
            valuePropName="checked"
          >
            <Switch />
          </Form.Item>
          {draft.onceRepeatEnabled && (
            <>
              <Form.Item
                className={styles.inline}
                name="onceRepeatEveryDays"
                label={t("cronJobs.repeatEveryDays")}
                rules={[
                  {
                    required: true,
                    type: "integer",
                    min: 1,
                    message: t("cronJobs.pleaseInputRepeatEveryDays"),
                  },
                ]}
              >
                <NumberStepper min={1} />
              </Form.Item>
              <Form.Item
                className={styles.inline}
                name="onceRepeatEndType"
                label={t("cronJobs.repeatEndType")}
                rules={[
                  {
                    required: true,
                    message: t("cronJobs.pleaseSelectRepeatEndType"),
                  },
                ]}
              >
                <Select
                  options={[
                    { value: "never", label: t("cronJobs.repeatEndNever") },
                    { value: "until", label: t("cronJobs.repeatEndUntil") },
                    { value: "count", label: t("cronJobs.repeatEndCount") },
                  ]}
                />
              </Form.Item>
              {draft.onceRepeatEndType === "until" && (
                <Form.Item
                  name="onceRepeatUntil"
                  label={t("cronJobs.repeatUntil")}
                  dependencies={["onceRunAt"]}
                  rules={[
                    {
                      required: true,
                      message: t("cronJobs.pleaseInputRepeatUntil"),
                    },
                    {
                      validator: (_, value?: Dayjs) =>
                        !value ||
                        !draft.onceRunAt ||
                        value.format("YYYY-MM-DD HH:mm") >
                          draft.onceRunAt.format("YYYY-MM-DD HH:mm")
                          ? Promise.resolve()
                          : Promise.reject(
                              new Error(t("cronJobs.editor.afterStart")),
                            ),
                    },
                  ]}
                >
                  <DateTime />
                </Form.Item>
              )}
              {draft.onceRepeatEndType === "count" && (
                <Form.Item
                  className={styles.inline}
                  name="onceRepeatCount"
                  label={t("cronJobs.repeatCount")}
                  rules={[
                    {
                      required: true,
                      type: "integer",
                      min: 1,
                      message: t("cronJobs.pleaseInputRepeatCount"),
                    },
                  ]}
                >
                  <NumberStepper min={1} />
                </Form.Item>
              )}
            </>
          )}
        </>
      ) : (
        <>
          <Form.Item
            name="cronType"
            label={t("cronJobs.frequency")}
            className={styles.inline}
          >
            <Select
              options={[
                "Minutes",
                "Hourly",
                "Daily",
                "Weekly",
                "Monthly",
                "Custom",
              ].map((key) => ({
                value: key.toLowerCase(),
                label:
                  key === "Hourly"
                    ? t("cronJobs.editor.hourly")
                    : t("cronJobs.cronType" + key),
              }))}
            />
          </Form.Item>
          {freq === "minutes" && (
            <Form.Item
              className={styles.inline}
              name="cronInterval"
              initialValue={5}
              label={t("cronJobs.intervalMinutes")}
            >
              <Select
                options={[1, 2, 3, 5, 10, 15, 20, 30].map((value) => ({
                  value,
                  label: t("cronJobs.everyMinutes", { count: value }),
                }))}
              />
            </Form.Item>
          )}
          {freq === "monthly" && (
            <Form.Item
              className={styles.inline}
              name="cronMonthDay"
              initialValue={1}
              label={t("cronJobs.monthDay")}
              extra={
                (draft.cronMonthDay ?? 1) > 28
                  ? t("cronJobs.shortMonthHint")
                  : null
              }
            >
              <Select
                options={Array.from({ length: 31 }, (_, i) => ({
                  value: i + 1,
                  label: String(i + 1),
                }))}
              />
            </Form.Item>
          )}
          {freq === "weekly" && (
            <Form.Item
              name="cronDaysOfWeek"
              rules={[
                {
                  type: "array",
                  required: true,
                  min: 1,
                  message: t("cronJobs.selectAtLeastOneDay"),
                },
              ]}
            >
              <WeekdaySelector
                variant="grid"
                label={t("cronJobs.cronDaysOfWeek")}
              />
            </Form.Item>
          )}
          {["daily", "weekly", "monthly"].includes(freq ?? "daily") && (
            <Form.Item
              className={styles.inline}
              name="cronTime"
              label={t("cronJobs.cronTime")}
              rules={[{ required: true }]}
            >
              <ScheduleTime />
            </Form.Item>
          )}
          {freq === "custom" && (
            <Form.Item
              name="cronCustom"
              label={
                <span>
                  {t("cronJobs.cronCustomExpression")}{" "}
                  <InlineHelp>{t("cronJobs.cronExample")}</InlineHelp>
                </span>
              }
              rules={[
                {
                  required: true,
                  whitespace: true,
                  message: t("cronJobs.pleaseInputCron"),
                },
              ]}
            >
              <Input placeholder="0 9 * * *" />
            </Form.Item>
          )}
        </>
      )}
      <Form.Item name={["schedule", "cron"]} hidden>
        <Input />
      </Form.Item>
    </section>
  );
}
