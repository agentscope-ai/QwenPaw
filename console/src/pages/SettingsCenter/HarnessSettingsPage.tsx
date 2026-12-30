import { useEffect, useState } from "react";
import { useRequest } from "ahooks";
import { Button } from "antd";
import { Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { HarnessIcon } from "@/features/harness/HarnessIcon";
import {
  HarnessReturnLink,
  harnessMarketPath,
} from "@/features/harness/navigation";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { harnessApi, type HarnessDeviceSettings } from "@/api/modules/harness";
import {
  harnessRegistry,
  refreshHarnessCatalog,
  SchemaSettings,
  useHarnessCatalog,
  type HarnessBackendDescriptor,
} from "@/plugins/harnesses";
import { notifyPluginChange } from "@/utils/pluginChangeEvents";
import { parseErrorDetail } from "@/utils/error";
import harnessTheme from "../Settings/Agents/components/AgentBackendFields.module.less";
import styles from "./HarnessSettingsPage.module.less";

type Values = Record<string, unknown>;

function DeviceDetails({
  harness,
  active,
}: {
  harness: HarnessBackendDescriptor;
  active: boolean;
}) {
  const { t } = useTranslation();
  const [device, setDevice] = useState<HarnessDeviceSettings>();
  const [draft, setDraft] = useState<Values>({});
  const [retry, setRetry] = useState(0);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!active || device) return;
    const controller = new AbortController();
    const { signal } = controller;
    setError("");
    harnessApi.deviceSettings(harness.id, signal).then(
      (result) => {
        if (signal.aborted) return;
        setDevice(result);
        setDraft(result.settings);
      },
      (cause) => !signal.aborted && setError(String(cause)),
    );
    return () => controller.abort();
  }, [active, device, harness.id, retry]);

  if (!active) return null;
  if (!device)
    return error ? (
      <div role="alert">
        {error}{" "}
        <Button onClick={() => setRetry(retry + 1)}>{t("common.retry")}</Button>
      </div>
    ) : (
      <p role="status">{t("common.loading")}</p>
    );

  if (harness.settings_only) {
    const Panel = harnessRegistry.getSettings(harness.id)?.SettingsComponent;
    if (!Panel)
      return <p role="alert">{t("harnessSettings.panelUnavailable")}</p>;
    const saveInstances = async (instances: Values[]) => {
      try {
        await harnessApi.saveDeviceSettings(
          harness.id,
          { instances },
          device.settings.instances,
        );
      } catch (cause) {
        const detail = parseErrorDetail(cause);
        if (detail?.code === "plugin_busy")
          throw new Error(t("harnessSettings.busy"));
        if (detail?.code === "harness_instances_changed")
          throw new Error(t("harnessSettings.instancesChanged"));
        throw cause;
      }
      setDevice({ ...device, settings: { instances } });
      notifyPluginChange();
    };
    return (
      <Panel
        backendId={harness.id}
        value={device.settings}
        onChange={setDraft}
        saveInstances={saveInstances}
        open={active}
      />
    );
  }

  const changes: Values = {};
  for (const { name } of device.fields) {
    const next = draft[name] === "" ? null : draft[name] ?? null;
    if (next !== (device.settings[name] ?? null)) changes[name] = next;
  }
  const dirty = Object.keys(changes).length > 0;
  const fields = new Set(device.fields.map((field) => field.name));
  const VendorSettings =
    device.fields.length > 0 &&
    harness.config_fields.every((field) => fields.has(field.name))
      ? harnessRegistry.getSettings(harness.id)?.SettingsComponent
      : undefined;

  const onChange = (value: Values) => {
    setDraft(value);
    setSaved(false);
    setError("");
  };
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      await harnessApi.saveDeviceSettings(harness.id, changes);
      const settings = { ...device.settings };
      for (const [key, value] of Object.entries(changes)) {
        if (value === null) delete settings[key];
        else settings[key] = value;
      }
      setDevice({ ...device, settings });
      setDraft(settings);
      setSaved(true);
    } catch (cause) {
      const detail = parseErrorDetail(cause);
      setError(
        detail?.code === "plugin_busy"
          ? t("harnessSettings.busy")
          : typeof detail === "string"
          ? detail
          : cause instanceof Error
          ? cause.message
          : String(cause),
      );
    } finally {
      setSaving(false);
    }
  };
  const props = { backendId: harness.id, value: draft, onChange, open: true };
  return (
    <fieldset className={styles.fields} disabled={saving}>
      {dirty && <p role="status">{t("harnessSettings.unsavedProbe")}</p>}
      {VendorSettings ? (
        <VendorSettings
          key={JSON.stringify(device.settings)}
          {...props}
          value={{ ...draft, ...changes }}
          devicePreview
        />
      ) : (
        device.fields.length > 0 && (
          <SchemaSettings {...props} configFields={device.fields} />
        )
      )}
      {error && <p role="alert">{error}</p>}
      {device.fields.length > 0 && (
        <div className={styles.actions}>
          {saved && <span role="status">{t("harnessSettings.saved")}</span>}
          <Button
            type="primary"
            disabled={!dirty}
            loading={saving}
            onClick={save}
          >
            {t("common.save")}
          </Button>
        </div>
      )}
    </fieldset>
  );
}

export default function HarnessSettingsPage() {
  const { t } = useTranslation();
  const { state } = useLocation();
  const [params, setParams] = useSearchParams();
  const catalog = useHarnessCatalog();
  const { loading, error, refresh } = useRequest(refreshHarnessCatalog);
  const harnesses = catalog.filter((row) => !row.instance_of);
  const requested = catalog.find((row) => row.id === params.get("harness"));
  const installed = harnesses.filter(
    (row) => row.id !== "qwenpaw" && row.status === "available",
  );
  const selected =
    harnesses.find(
      (row) => row.id === (requested?.instance_of ?? requested?.id),
    ) ??
    installed[0] ??
    harnesses[0];
  return (
    <section className={styles.page}>
      <header className={styles.header}>
        <div>
          <h2>{t("harnessSettings.title")}</h2>
          <p>{t("harnessSettings.scope")}</p>
        </div>
        <Link
          className={styles.add}
          to={harnessMarketPath}
          state={state?.fromChat ? state : { fromHarnessSettings: true }}
        >
          <Plus size={16} />
          {t("harnessSettings.add")}
        </Link>
        {state?.fromChat && (
          <HarnessReturnLink
            setupHarness={selected?.settings_only ? undefined : selected?.id}
          />
        )}
      </header>
      {!loading && error && (
        <p role="alert">
          {String(error)} <Button onClick={refresh}>{t("common.retry")}</Button>
        </p>
      )}
      {selected ? (
        <div className={styles.layout}>
          <nav className={styles.list} aria-label={t("harnessSettings.title")}>
            {harnesses.map((row) => (
              <button
                type="button"
                key={row.id}
                aria-pressed={row.id === selected.id}
                onClick={() =>
                  setParams(
                    { ...Object.fromEntries(params), harness: row.id },
                    { replace: true, state },
                  )
                }
              >
                <HarnessIcon id={row.id} size={18} />
                <span>
                  <strong>{row.label}</strong>
                  <small>
                    {t(
                      row.id === "qwenpaw"
                        ? "skills.builtin"
                        : row.status === "available"
                        ? "common.enabled"
                        : `agent.backend.states.${row.status}`,
                    )}
                  </small>
                </span>
              </button>
            ))}
          </nav>
          <section className={styles.detail} aria-label={selected.label}>
            <h3>{selected.label}</h3>
            <div className={harnessTheme.section}>
              {selected.id === "qwenpaw" && (
                <div>
                  <p>{t("harnessSettings.native")}</p>
                  <Link to="/settings/models">{t("nav.models")}</Link>
                </div>
              )}
              {installed.map((row) => (
                <DeviceDetails
                  key={row.id}
                  harness={row}
                  active={row.id === selected.id}
                />
              ))}
              {selected.status !== "available" && (
                <p role="status">
                  {t(`agent.backend.states.${selected.status}`)} ·{" "}
                  <Link to="/market?tab=plugins">{t("nav.marketplace")}</Link>
                </p>
              )}
            </div>
          </section>
        </div>
      ) : (
        (loading || !error) && (
          <p className={styles.empty} role="status">
            {t(loading ? "common.loading" : "harnessSettings.empty")}
          </p>
        )
      )}
    </section>
  );
}
