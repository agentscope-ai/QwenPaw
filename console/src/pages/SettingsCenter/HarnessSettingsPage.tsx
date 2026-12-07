import { useEffect, useState, useSyncExternalStore } from "react";
import { Button } from "antd";
import { PawPrint, Plus, SquareTerminal } from "lucide-react";
import { useTranslation } from "react-i18next";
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
  type HarnessBackendDescriptor,
} from "@/plugins/harnesses";
import { parseErrorDetail } from "@/utils/error";
import harnessTheme from "../Settings/Agents/components/AgentBackendFields.module.less";
import styles from "./HarnessSettingsPage.module.less";

type Values = Record<string, unknown>;

function RuntimeStatus({
  id,
  saved,
  draft,
}: {
  id: string;
  saved: Values;
  draft: Values;
}) {
  const { t } = useTranslation();
  const [probe, setProbe] = useState(saved);
  const [status, setStatus] =
    useState<Awaited<ReturnType<typeof harnessApi.status>>>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setStatus(undefined);
    setError("");
    harnessApi.status(id, probe, controller.signal).then(
      (result) => {
        if (!controller.signal.aborted) setStatus(result);
      },
      (cause) => {
        if (!controller.signal.aborted) setError(String(cause));
      },
    );
    return () => controller.abort();
  }, [id, probe]);
  return (
    <div className={styles.status}>
      <div role="status">
        <strong>{t("harnessSettings.connection")}</strong>
        <p>
          {error ||
            status?.error ||
            (status
              ? t(
                  status.authenticated
                    ? "harnessSettings.signedIn"
                    : status.installed
                    ? "harnessSettings.cliLogin"
                    : "harnessSettings.missing",
                )
              : t("common.loading"))}
        </p>
        {status?.runtime_path && <code>{status.runtime_path}</code>}
      </div>
      <Button onClick={() => setProbe({ ...draft })}>
        {t("harnessSettings.check")}
      </Button>
    </div>
  );
}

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
    setError("");
    harnessApi.deviceSettings(harness.id, controller.signal).then(
      (result) => {
        if (controller.signal.aborted) return;
        setDevice(result);
        setDraft(result.settings);
      },
      (cause) => {
        if (!controller.signal.aborted) setError(String(cause));
      },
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
        <VendorSettings key={JSON.stringify(device.settings)} {...props} />
      ) : (
        <>
          <RuntimeStatus
            key={JSON.stringify(device.settings)}
            id={harness.id}
            saved={device.settings}
            draft={draft}
          />
          {device.fields.length > 0 && (
            <SchemaSettings
              {...props}
              harnessLabel={harness.label}
              configFields={device.fields}
            />
          )}
        </>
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
  const harnesses = useSyncExternalStore(
    harnessRegistry.subscribe,
    harnessRegistry.getSnapshot,
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setLoading(true);
    setError("");
    refreshHarnessCatalog()
      .catch((cause) => {
        if (current) setError(String(cause));
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [retry]);
  const selected =
    harnesses.find((row) => row.id === params.get("harness")) ??
    harnesses.find(
      (row) => row.id !== "qwenpaw" && row.status === "available",
    ) ??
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
          <HarnessReturnLink candidate={selected?.id} fromConnection />
        )}
      </header>
      {error && (
        <p role="alert">
          {error}{" "}
          <Button onClick={() => setRetry(retry + 1)}>
            {t("common.retry")}
          </Button>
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
                    (previous) => {
                      const next = new URLSearchParams(previous);
                      next.set("harness", row.id);
                      return next;
                    },
                    { replace: true, state },
                  )
                }
              >
                {row.id === "qwenpaw" ? (
                  <PawPrint size={18} aria-hidden="true" />
                ) : (
                  <SquareTerminal size={18} aria-hidden="true" />
                )}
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
              {harnesses
                .filter(
                  (row) => row.id !== "qwenpaw" && row.status === "available",
                )
                .map((row) => (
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
        !error && (
          <p className={styles.empty} role="status">
            {t(loading ? "common.loading" : "harnessSettings.empty")}
          </p>
        )
      )}
    </section>
  );
}
