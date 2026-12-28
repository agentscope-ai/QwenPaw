import { useMemo, useState, useRef, useEffect } from "react";
import { Select } from "@agentscope-ai/design";
import { Segmented } from "antd";
import {
  X,
  Globe2,
  Bot,
  Send,
  ChevronRight,
  Newspaper,
  Sun,
  Coffee,
  PawPrint,
  Cake,
  Plane,
  Pill,
  Salad,
  Users,
  NotebookPen,
} from "lucide-react";
import { SharedModal } from "@/components/interaction/SharedModal";
import { useTimezoneOptions } from "../../../../hooks/useTimezoneOptions";
import { useTranslation } from "react-i18next";
import type { CronTemplateCategory, CronTemplateDefinition } from "./templates";
import { CRON_TEMPLATES } from "./templates";
import styles from "../index.module.less";

const shortNames = new Map([
  ["repeat_count_text_medicine_reminder", "cronJobs.surfaces.medicine"],
  ["repeat_count_agent_diet_plan", "cronJobs.surfaces.diet"],
  ["repeat_until_text_weekly_meeting", "cronJobs.surfaces.meeting"],
]);
const icons = {
  daily_tech_news_brief: Newspaper,
  weekend_relaxation_reminder: Sun,
  pomodoro_break_reminder: Coffee,
  pet_care_reminder: PawPrint,
  once_text_birthday_reminder: Cake,
  once_agent_business_trip_prep: Plane,
  repeat_count_text_medicine_reminder: Pill,
  repeat_count_agent_diet_plan: Salad,
  repeat_until_text_weekly_meeting: Users,
  repeat_until_agent_weekly_summary: NotebookPen,
};
interface TemplatePickerModalProps {
  open: boolean;
  surfaceId?: string;
  editingTemplate?: boolean;
  timezone: string;
  onCancel: () => void;
  onUseTemplate: (templateValues: Record<string, unknown>) => void;
}

export function TemplatePickerModal({
  open,
  surfaceId,
  editingTemplate,
  timezone,
  onCancel,
  onUseTemplate,
}: TemplatePickerModalProps) {
  const { t } = useTranslation();
  const [category, setCategory] = useState<CronTemplateCategory>("cron");

  const zones = useTimezoneOptions();
  const [override, setOverride] = useState<string>();
  const zone = override ?? timezone;
  const last = useRef<string>();
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open && !editingTemplate) {
      last.current = undefined;
      setOverride(undefined);
    }
  }, [open, editingTemplate]);
  const filteredTemplates = useMemo(
    () => CRON_TEMPLATES.filter((template) => template.category === category),
    [category],
  );

  const categoryOptions = [
    {
      label: (
        <>
          {t("cronJobs.editor.recurring")}{" "}
          <small>
            {CRON_TEMPLATES.filter((item) => item.category === "cron").length}
          </small>
        </>
      ),
      value: "cron" as const,
    },
    {
      label: (
        <>
          {t("cronJobs.editor.date")}{" "}
          <small>
            {CRON_TEMPLATES.filter((item) => item.category === "once").length}
          </small>
        </>
      ),
      value: "once" as const,
    },
  ];

  const handleUseTemplate = (template: CronTemplateDefinition) => {
    last.current = template.id;
    const templateValues = template.toFormValues(zone);
    onUseTemplate({
      ...templateValues,
      name: t(template.titleKey),
      text:
        templateValues.task_type === "agent"
          ? ""
          : (templateValues.text as string) ||
            (t(template.descriptionKey) as string),
    });
  };

  return (
    <SharedModal
      open={open}
      surfaceId={surfaceId}
      closeIcon={<X size={18} />}
      title={t("cronJobs.createFromTemplate")}
      footer={null}
      width={620}
      afterOpenChange={(visible) => {
        if (visible && last.current)
          list.current
            ?.querySelector<HTMLButtonElement>(
              '[data-template="' + last.current + '"]',
            )
            ?.focus();
      }}
      onCancel={onCancel}
    >
      <div className={styles.templateModalHeader}>
        <Segmented<CronTemplateCategory>
          aria-label={t("cronJobs.scheduleType")}
          value={category}
          options={categoryOptions}
          onChange={(value) => {
            setCategory(value);
            list.current?.scrollTo?.(0, 0);
          }}
        />
        <div className={styles.templateZone} data-long={zone.length > 14}>
          <Globe2 size={15} />
          <Select
            value={zone}
            labelRender={() => <span title={zone}>{zone}</span>}
            onChange={setOverride}
            options={zones}
            showSearch
            optionFilterProp="label"
            optionLabelProp="value"
            variant="borderless"
            popupMatchSelectWidth={300}
            aria-label={t("cronJobs.scheduleTimezone")}
            optionRender={(o) => (
              <span style={{ whiteSpace: "normal", overflowWrap: "anywhere" }}>
                {o.label}
              </span>
            )}
          />
        </div>
      </div>
      <div ref={list} className={styles.templateList}>
        {filteredTemplates.map((template) => {
          const Icon = icons[template.id as keyof typeof icons] ?? NotebookPen;
          const agent = template.taskType === "agent";
          return (
            <button
              type="button"
              data-template={template.id}
              key={template.id}
              data-press
              className={styles.templateRow}
              onClick={() => handleUseTemplate(template)}
            >
              <Icon size={19} />
              <span>
                <strong>
                  {t(shortNames.get(template.id) ?? template.titleKey)}
                </strong>
                <small>{t(template.frequencyKey)}</small>
              </span>
              <span className={styles.templateTask}>
                {agent ? <Bot size={15} /> : <Send size={14} />}
                {t(agent ? "cronJobs.editor.agent" : "cronJobs.editor.message")}
              </span>
              <ChevronRight size={16} />
            </button>
          );
        })}
      </div>
    </SharedModal>
  );
}
