import { useEffect, useId, useState, useSyncExternalStore } from "react";
import { Form, Input, Select } from "antd";
import { harnessApi, type HarnessModel } from "@/api/modules/harness";
import { Blocks, Check, PawPrint, SquareTerminal } from "lucide-react";
import { useTranslation } from "react-i18next";
import { harnessMarketPath } from "@/features/harness/navigation";
import { harnessModelCatalog } from "@/features/harness/modelCatalog";
import { Link } from "react-router-dom";

import {
  HarnessSettings,
  SchemaSettings,
  harnessRegistry,
  refreshHarnessCatalog,
} from "@/plugins/harnesses";
import styles from "./AgentBackendFields.module.less";

interface AgentBackendFieldsProps {
  form: ReturnType<typeof Form.useForm>[0];
  open: boolean;
}

function StoredSettings() {
  return null;
}

function AgentModelFields({
  id,
  value,
  onChange,
  effort,
}: {
  id: string;
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  effort: boolean;
}) {
  const { t } = useTranslation();
  const [models, setModels] = useState<HarnessModel[]>([]);
  const [error, setError] = useState("");
  const model = typeof value.model === "string" ? value.model : undefined;
  const catalog = harnessModelCatalog(models);
  const selected = catalog.selected(model);
  const load = async () => {
    setError("");
    try {
      setModels((await harnessApi.listModels(id, value)).models);
    } catch (cause) {
      setError(String(cause));
    }
  };
  const fieldId = useId();
  return (
    <div className={styles.modelFields}>
      <Form.Item label={t("agent.backend.model")} htmlFor={fieldId + "-model"}>
        <Select
          id={fieldId + "-model"}
          allowClear
          value={model ? selected?.id ?? model : undefined}
          placeholder={t("agent.backend.reasoningModelDefault")}
          onOpenChange={(visible) => {
            if (visible) void load();
          }}
          options={catalog.choices.map((row) => ({
            value: row.id,
            label:
              row === catalog.recommended
                ? row.name + " · " + t("agent.backend.defaultBadge")
                : row.name,
          }))}
          onChange={(model) =>
            onChange({ ...value, model, reasoning_effort: undefined })
          }
        />
      </Form.Item>
      {effort && (
        <Form.Item
          label={t("agent.backend.reasoningEffort")}
          htmlFor={fieldId + "-effort"}
        >
          <Select
            id={fieldId + "-effort"}
            allowClear
            placeholder={t("agent.backend.reasoningDefault")}
            value={value.reasoning_effort as string | undefined}
            onOpenChange={(visible) => {
              if (visible) void load();
            }}
            options={(selected?.reasoning_efforts ?? []).map((value) => ({
              value,
              label: value,
            }))}
            onChange={(reasoning_effort) =>
              onChange({ ...value, reasoning_effort })
            }
          />
        </Form.Item>
      )}
      {error && <small role="alert">{error}</small>}
    </div>
  );
}

export function AgentBackendFields({ form, open }: AgentBackendFieldsProps) {
  const { t } = useTranslation();
  const backend =
    (Form.useWatch("backend", form) as string | undefined) ??
    form.getFieldValue("backend") ??
    "qwenpaw";
  const settings =
    Form.useWatch("backend_settings", form) ??
    form.getFieldValue("backend_settings") ??
    {};
  const [showPlugins, setShowPlugins] = useState(false);
  const otherSettings = Form.useWatch("other_backend_settings", form) ?? {};
  const panelId = useId();
  const rows = useSyncExternalStore(
    harnessRegistry.subscribe,
    harnessRegistry.getSnapshot,
    harnessRegistry.getSnapshot,
  );
  useEffect(() => {
    if (open) void refreshHarnessCatalog().catch(() => {});
    else setShowPlugins(false);
  }, [open]);
  const selected = rows.find((row) => row.id === backend);
  const changeSettings = (next: Record<string, unknown>) => {
    form.setFieldValue("backend_settings", next);
  };
  const select = (id: string) => {
    setShowPlugins(id !== "qwenpaw");
    if (id === backend) return;
    const others = { ...otherSettings, [backend]: settings };
    const next = others[id] ?? {};
    delete others[id];
    form.setFieldValue("backend", id);
    form.setFieldValue("other_backend_settings", others);
    form.setFieldValue("backend_settings", next);
  };
  return (
    <section className={styles.section}>
      <Form.Item name="backend" hidden>
        <Input />
      </Form.Item>
      <Form.Item name="backend_settings" hidden>
        <StoredSettings />
      </Form.Item>
      <Form.Item name="other_backend_settings" hidden>
        <StoredSettings />
      </Form.Item>
      <div className={styles.sectionHeading}>
        <span className={styles.eyebrow}>{t("agent.backend.eyebrow")}</span>
        <h3>{t("harnessSettings.defaultHarness")}</h3>
        <p>{t("agent.backend.typeDescription")}</p>
      </div>
      <div className={styles.typeGrid}>
        <button
          type="button"
          className={`${styles.typeCard} ${
            backend === "qwenpaw" ? styles.selected : ""
          }`}
          aria-pressed={backend === "qwenpaw"}
          onClick={() => select("qwenpaw")}
        >
          <span className={styles.typeIcon}>
            <PawPrint size={20} />
          </span>
          <span className={styles.typeCopy}>
            <strong>{t("agent.backend.nativeTitle")}</strong>
            <small>{t("agent.backend.nativeDescription")}</small>
          </span>
          <span className={styles.radioMark} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`${styles.typeCard} ${
            backend !== "qwenpaw" ? styles.selected : ""
          }`}
          aria-pressed={backend !== "qwenpaw"}
          aria-expanded={showPlugins || backend !== "qwenpaw"}
          aria-controls={panelId}
          onClick={() => setShowPlugins(true)}
        >
          <span className={styles.typeIcon}>
            <Blocks size={20} />
          </span>
          <span className={styles.typeCopy}>
            <strong>{t("harnessSettings.installedHarness")}</strong>
            <small>{t("agent.backend.thirdPartyDescription")}</small>
          </span>
          <span className={styles.radioMark} aria-hidden="true" />
        </button>
      </div>
      {(showPlugins || backend !== "qwenpaw") && (
        <div className={styles.thirdPartyPanel} id={panelId}>
          <div className={styles.panelHeading}>
            <h4>{t("harnessSettings.installedHarness")}</h4>
            <p>{t("agent.backend.providerDescription")}</p>
          </div>
          <div className={styles.providerGrid}>
            {rows
              .filter((row) => row.id !== "qwenpaw")
              .map((row) => (
                <button
                  key={row.id}
                  type="button"
                  disabled={row.status !== "available"}
                  aria-pressed={backend === row.id}
                  className={
                    row.status !== "available"
                      ? styles.providerCardDisabled
                      : backend === row.id
                      ? styles.providerCardSelected
                      : styles.providerCard
                  }
                  onClick={() => select(row.id)}
                >
                  <span className={styles.providerIcon}>
                    <SquareTerminal size={18} />
                  </span>
                  <span className={styles.providerCopy}>
                    <strong>{row.label}</strong>
                    {row.status !== "available" && (
                      <small>{t(`agent.backend.states.${row.status}`)}</small>
                    )}
                  </span>
                  {backend === row.id && (
                    <Check
                      size={15}
                      className={styles.providerCheck}
                      aria-hidden="true"
                    />
                  )}
                </button>
              ))}
          </div>
          <Link
            to={harnessMarketPath}
            target="_blank"
            rel="noopener noreferrer"
          >
            {t("harnessSettings.add")}
          </Link>
          {" · "}
          <Link
            to={`/settings/harness${
              backend !== "qwenpaw"
                ? "?harness=" + encodeURIComponent(backend)
                : ""
            }`}
            target="_blank"
            rel="noopener noreferrer"
          >
            {t("harnessSettings.title")}
          </Link>
          {backend !== "qwenpaw" && selected?.status !== "available" && (
            <p role="status">
              {backend} ·{" "}
              {t(`agent.backend.states.${selected?.status ?? "missing"}`)}
            </p>
          )}
          {backend !== "qwenpaw" && selected?.status === "available" && (
            <div key={selected.id}>
              <p className={styles.inspectionNote}>
                {t("harnessSettings.override")}
              </p>
              {selected.config_fields.length > 0 ? (
                <SchemaSettings
                  harnessLabel={selected.label}
                  backendId={selected.id}
                  value={settings}
                  open={open}
                  onChange={changeSettings}
                  configFields={selected.config_fields}
                />
              ) : (
                <HarnessSettings
                  backendId={selected.id}
                  value={settings}
                  open={open}
                  onChange={changeSettings}
                />
              )}
              {selected.capabilities.model_selection === true && (
                <AgentModelFields
                  id={selected.id}
                  value={settings}
                  onChange={changeSettings}
                  effort={selected.capabilities.reasoning_effort === true}
                />
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
