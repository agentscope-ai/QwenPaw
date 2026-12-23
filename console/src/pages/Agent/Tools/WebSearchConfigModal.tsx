import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { parseErrorDetail } from "@/utils/error";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAutoSave } from "@/hooks/useAutoSave";
import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { X, ChevronDown, CircleAlert } from "lucide-react";
import { Alert, Button, Spin, Typography } from "antd";
import { Form, Input, Select } from "@agentscope-ai/design";
import api from "../../../api";
import { useTranslation } from "react-i18next";
import type { ToolInfo } from "../../../api/modules/tools";

import { ConfigFields } from "@/components/ConfigFields";
import { Link } from "react-router-dom";
import type {
  ToolConfigField,
  WebSearchBackendDescriptor as Backend,
} from "../../../api/modules/tools";

import styles from "./index.module.less";

function renderSearchHelp(help: string) {
  return (
    <span className={styles.providerDescription}>
      {help.split(/(\s+)/).map((part, index) => {
        if (!part.startsWith("https://")) return part;
        try {
          const url = new URL(part);
          if (url.username || url.password || url.protocol !== "https:")
            return part;
          return (
            <Typography.Link
              key={index}
              href={url.href}
              target="_blank"
              rel="noopener noreferrer"
            >
              {url.host}
              {url.pathname === "/" ? "" : url.pathname}
              {url.search}
              {url.hash}
            </Typography.Link>
          );
        } catch {
          return part;
        }
      })}
    </span>
  );
}

function providerName(item: Backend) {
  return item.plugin_id
    ? item.label.replace(/\s+\(plugin\)$/i, "")
    : item.label;
}

function providerId(item: Backend) {
  return item.plugin_id && item.plugin_id !== item.id
    ? item.plugin_id + " / " + item.id
    : item.id;
}

function ProviderLabel({
  item,
  disambiguate,
}: {
  item: Backend;
  disambiguate?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <span className={styles.providerLabel}>
      <span>
        {providerName(item)}
        {disambiguate && " · " + providerId(item)}
      </span>
      {item.plugin_id && (
        <span className={styles.pluginBadge}>{t("tools.searchPlugin")}</span>
      )}
    </span>
  );
}

export function SearchSummary({ item }: { item: Backend }) {
  const { t } = useTranslation();
  return (
    <div style={{ overflowWrap: "anywhere", fontSize: 13 }}>
      <ProviderLabel item={item} disambiguate={item.status !== "available"} />
      {item.status !== "available" && (
        <>
          {" "}
          · {t("tools.searchStatus." + item.status)}{" "}
          <Link
            to={
              "/market?tab=plugins&view=installed&plugin=" +
              encodeURIComponent(item.plugin_id ?? "")
            }
          >
            {t("nav.pluginManager")}
          </Link>
        </>
      )}
    </div>
  );
}

function keyOf(id: string, owner?: string | null) {
  return owner ? owner + ":" + id : id;
}
function paramsFor(key: string): Record<string, string> {
  const [first, second] = key.split(":");
  return second
    ? { provider: second, provider_plugin_id: first }
    : { provider: first };
}

type Detail = {
  provider?: string;
  provider_plugin_id?: string;
  status?: Backend["status"];
  label?: string;
  api_key?: string;
  config_fields?: ToolConfigField[];
  configured_secrets?: string[];
  reset_fields?: string[];
  values?: Record<string, unknown>;
};

export function WebSearchConfigModal({
  tool,
  visible,
  onClose,
  onSave,
}: {
  tool: ToolInfo;
  visible: boolean;
  onClose: () => void;
  onSave: (values: Record<string, unknown>) => Promise<void>;
}) {
  const [form] = Form.useForm();
  const { message } = useAppMessage();
  const { t } = useTranslation();
  const providerValue = Form.useWatch("provider", form);
  const [detail, setDetail] = useState<Detail>();
  const [failure, setFailure] = useState(false);
  const [notice, setNotice] = useState("");
  const needsReview =
    notice === "searchChanged" || notice === "searchUnconfirmed";
  const [target, setTarget] = useState<string>();
  const fetchGen = useRef(0);
  const dirty = useRef(new Map<string, unknown>());
  // useAutoSave serializes writes, but a provider switch can start a read.
  const writing = useRef<string>();
  const activeForm = useRef<{ key: string; gen: number }>();
  const unavailable =
    detail?.status === "available" ? undefined : detail?.status;
  const plugin = detail?.provider_plugin_id;
  const fields = detail?.config_fields ?? [];
  const isLoading = !detail && !failure;
  const isError = failure;
  const canSubmit = !!detail && !unavailable && target === providerValue;
  const isAnysearch = providerValue === "anysearch" && canSubmit;
  const isTavily = providerValue === "tavily" && canSubmit;
  const isFirecrawl = providerValue === "firecrawl" && canSubmit;
  const keySite = isFirecrawl ? "firecrawl.dev" : "tavily.com";

  const { schedule, discard, requestClose, flush } = useAutoSave(async () => {
    const source = activeForm.current;
    if (!canSubmit || !source || source.key !== target) return false;
    const snapshot = new Map(dirty.current);
    const key = form.getFieldValue("api_key");
    try {
      await form.validateFields();
    } catch {
      return false;
    }
    // Unmount invalidates reads but still flushes the captured edit.
    if (activeForm.current !== source) return false;
    const persist = async (values: Record<string, unknown>) => {
      writing.current = source.key;
      try {
        await onSave(values);
      } finally {
        writing.current = undefined;
      }
    };
    if (!plugin) {
      await persist({ provider: target, api_key: key });
      return;
    }
    const passwords = new Set(
      fields.filter((f) => f.type === "password").map((f) => f.name),
    );
    const entries = [...snapshot];
    let partial = false;
    try {
      await persist({
        provider: detail.provider,
        provider_plugin_id: plugin,
        values: Object.fromEntries(entries.filter(([k]) => !passwords.has(k))),
        secret_changes: Object.fromEntries(
          entries.filter(([k]) => passwords.has(k)),
        ),
      });
    } catch (error) {
      if (activeForm.current !== source) return false;
      const reason = parseErrorDetail(error);
      const status = (error as { status?: number })?.status;
      partial = reason?.settings_saved === true;
      const changed =
        status === 409 &&
        typeof reason === "string" &&
        [
          "Reload search settings",
          "Search provider changed",
          "Invalid search identity",
        ].includes(reason);
      // A lost response cannot prove whether the password was committed.
      const unknown = !status || status === 502 || status === 504;
      if (!partial && (changed || unknown)) {
        activeForm.current = undefined;
        const warning = changed ? "searchChanged" : "searchUnconfirmed";
        if (source.gen !== fetchGen.current)
          message.error(t("tools." + warning));
        else setNotice(warning);
        return false;
      }
      if (!partial) {
        // Let useAutoSave own retries after navigation. It logs thrown errors.
        if (source.gen !== fetchGen.current)
          throw new Error("Search settings save failed");
        setNotice(status === 422 ? "searchInvalid" : "searchConflict");
        return false;
      }
    }
    if (activeForm.current !== source) return;
    const detached = source.gen !== fetchGen.current;
    const configured = new Set(detail.configured_secrets);
    for (const [name, value] of entries) {
      if (passwords.has(name)) {
        if (value) configured.add(name);
        else configured.delete(name);
      }
      if (dirty.current.get(name) === value) {
        dirty.current.delete(name);
        if (detached) continue;
        if (passwords.has(name))
          form.setFieldValue(["settings", name], undefined);
        else if (value === null) {
          const field = fields.find((item) => item.name === name);
          if (field?.type === "number" && field.default !== undefined)
            form.setFieldValue(["settings", name], field.default);
        }
      }
    }
    if (detached) {
      if (partial) {
        message.warning(t("tools.searchPartial"));
        throw new Error("Search provider selection failed");
      }
      return;
    }
    if (
      entries.some(([name]) => passwords.has(name)) ||
      detail.reset_fields?.length
    ) {
      // The next queued save validates immediately when this promise resolves.
      // Commit the new password rules before it sees the cleared inputs.
      flushSync(() => {
        setDetail({
          ...detail,
          configured_secrets: [...configured],
          reset_fields: [],
        });
      });
    }
    setNotice(partial ? "searchPartial" : "");
    return !partial;
  });

  const load = useCallback(
    async (key?: string, select = true) => {
      discard();
      const gen = ++fetchGen.current;
      activeForm.current = undefined;
      dirty.current.clear();
      setTarget(key);
      setFailure(false);
      setDetail(undefined);
      form.setFieldsValue({
        provider: key,
        api_key: undefined,
        settings: undefined,
      });
      try {
        if (writing.current && (!key || writing.current === key)) {
          // discard() removed queued edits. Wait for the running save only.
          await flush();
          if (gen !== fetchGen.current) return;
        }
        const data: Detail = await (key
          ? api.getToolConfig(tool.name, paramsFor(key))
          : api.getToolConfig(tool.name));
        if (gen !== fetchGen.current) return;
        const selected = keyOf(
          data.provider || key || "anysearch",
          data.provider_plugin_id,
        );
        if (key && key !== selected) throw new Error("Provider changed");
        if (data.provider_plugin_id && !data.status && !data.config_fields)
          throw new Error("Missing form");
        activeForm.current = { key: selected, gen };
        form.setFieldsValue({
          provider: selected,
          api_key: data.api_key ?? "",
          settings: data.values,
        });
        if (!select) setNotice("");
        setDetail(data);
        setTarget(selected);
        if (select && key && (!data.status || data.status === "available"))
          schedule();
      } catch {
        if (gen === fetchGen.current) setFailure(true);
      }
    },
    [discard, flush, form, schedule, tool.name],
  );

  const catalogue = tool.web_search_backends;
  const cancelLoad = useCallback(() => {
    fetchGen.current++;
  }, []);
  useEffect(() => {
    if (visible) {
      setNotice("");
      void load();
    }
    return cancelLoad;
  }, [visible, load, cancelLoad]);

  // Refresh only when the selected plugin disappears or returns.
  const available = catalogue?.some(
    (item) => keyOf(item.id, item.plugin_id) === target,
  );
  const previous = useRef<{ target?: string; available?: boolean }>();
  useEffect(() => {
    const last = previous.current;
    previous.current = { target, available };
    if (
      visible &&
      target?.includes(":") &&
      last?.target === target &&
      last.available !== undefined &&
      available !== undefined &&
      last.available !== available
    )
      void load();
  }, [visible, target, available, load]);

  const options: Backend[] =
    catalogue ??
    ["tavily", "anysearch", "firecrawl"].map((id) => ({
      id,
      label: id,
      plugin_id: null,
      status: "available" as const,
    }));
  const selected = options.find((o) => keyOf(o.id, o.plugin_id) === target);
  // The detail can arrive after a plugin has recovered but before the list refreshes.
  const current = tool.web_search_current;
  const savedLabel =
    current && keyOf(current.id, current.plugin_id) === target
      ? current.label
      : undefined;
  const fallback: Backend | undefined =
    !selected && plugin && detail.provider
      ? {
          id: detail.provider,
          label: detail.label || savedLabel || detail.provider,
          plugin_id: plugin,
          status: unavailable ?? "available",
        }
      : undefined;
  const missing = unavailable ? fallback ?? selected : undefined;
  const configured = detail?.configured_secrets ?? [];
  const plugins = [
    ...options.filter((o) => o.plugin_id),
    ...(fallback ? [fallback] : []),
  ];

  return (
    <Modal
      closeIcon={<X size={18} aria-hidden />}
      title={`${t("tools.configure")} · ${t(
        `tools.catalog.${tool.name}.name`,
        tool.name,
      )}`}
      open={visible}
      onCancel={() => {
        // Unsafe to save while loading/error or when the loaded slot
        // does not match the selected provider — discard and close.
        if (!canSubmit) {
          discard();
          onClose();
          return;
        }
        void requestClose(onClose);
      }}
      footer={null}
    >
      <Spin spinning={isLoading}>
        <Form
          className={styles.searchForm}
          form={form}
          layout="vertical"
          onValuesChange={(changed) => {
            if (changed.provider) {
              setNotice("");
              void load(changed.provider);
            } else {
              for (const [k, v] of Object.entries(changed.settings ?? {}))
                dirty.current.set(k, v);
              schedule();
            }
          }}
        >
          {notice && (
            <Alert
              type="warning"
              message={t("tools." + notice)}
              action={
                needsReview && !isLoading && !failure ? (
                  <Button
                    type="link"
                    size="small"
                    onClick={() =>
                      void load(
                        notice === "searchUnconfirmed" ? undefined : target,
                        false,
                      )
                    }
                  >
                    {t("tools.searchReload")}
                  </Button>
                ) : undefined
              }
            />
          )}
          <Form.Item
            name="provider"
            extra={
              selected?.description && !missing ? (
                <span className={styles.providerDescription}>
                  {selected.description}
                </span>
              ) : undefined
            }
            label={t("tools.webSearchProviderLabel")}
            data-settings-target="tools.webSearchProviderLabel"
          >
            <Select
              suffixIcon={<ChevronDown size={16} aria-hidden />}
              disabled={isLoading && !target}
              options={[
                {
                  label: t("tools.searchBuiltins"),
                  options: options
                    .filter((o) => !o.plugin_id)
                    .map((o) => ({ value: o.id, label: o.label })),
                },
                {
                  label: t("nav.pluginManager"),
                  options: plugins.map((o) => ({
                    value: keyOf(o.id, o.plugin_id),
                    title: providerId(o),
                    label: (
                      <ProviderLabel
                        item={o}
                        disambiguate={plugins.some(
                          (other) =>
                            other !== o &&
                            providerName(other) === providerName(o),
                        )}
                      />
                    ),
                    disabled: o === missing,
                  })),
                },
              ]}
            />
          </Form.Item>
          {missing ? (
            <Alert
              type="warning"
              showIcon
              message={t("tools.searchStatus." + unavailable)}
              action={
                <Link
                  to={
                    "/market?tab=plugins&view=installed&plugin=" +
                    encodeURIComponent(plugin ?? "")
                  }
                >
                  {t("nav.pluginManager")}
                </Link>
              }
            />
          ) : plugin ? (
            <>
              {!!detail.reset_fields?.length && (
                <Alert
                  type="warning"
                  message={
                    t("tools.searchReset") +
                    " " +
                    detail.reset_fields.join(", ")
                  }
                />
              )}
              <ConfigFields
                group="settings"
                configured={configured}
                renderHelp={renderSearchHelp}
                fields={fields.map((field) => {
                  if (field.type !== "password") return field;
                  if (field.name === "api_key" && !field.required)
                    return {
                      ...field,
                      label: t("tools.webSearchApiKeyLabel"),
                    };
                  return field.required && configured.includes(field.name)
                    ? { ...field, placeholder: "***" }
                    : field;
                })}
              />
            </>
          ) : (
            !target?.includes(":") && (
              <Form.Item name="api_key" label={t("tools.webSearchApiKeyLabel")}>
                <Input.Password
                  autoComplete="off"
                  disabled={isLoading || isError}
                />
              </Form.Item>
            )
          )}
          {isError && (
            <Alert
              type="error"
              showIcon
              icon={<CircleAlert size={16} aria-hidden />}
              style={{ marginBottom: 12 }}
              message={t("tools.webSearchConfigLoadError")}
              action={
                <Button
                  size="small"
                  type="link"
                  onClick={() => {
                    void load(target, !needsReview);
                  }}
                >
                  {t("common.retry")}
                </Button>
              }
            />
          )}
          {isAnysearch && !isError && (
            <Typography.Text
              type="secondary"
              style={{ fontSize: 12, lineHeight: "20px", display: "block" }}
            >
              {t("tools.webSearchQuotaHintBefore")}
              <Typography.Link
                href="https://anysearch.com"
                target="_blank"
                rel="noreferrer"
              >
                anysearch.com
              </Typography.Link>
              {t("tools.webSearchQuotaHintAfter")}
            </Typography.Text>
          )}
          {(isTavily || isFirecrawl) && !isError && (
            <Typography.Text
              type="secondary"
              style={{ fontSize: 12, lineHeight: "20px", display: "block" }}
            >
              {isFirecrawl
                ? t("tools.webSearchFirecrawlKeyHintBefore")
                : t("tools.webSearchTavilyKeyHintBefore")}
              <Typography.Link
                href={`https://${keySite}`}
                target="_blank"
                rel="noreferrer"
              >
                {keySite}
              </Typography.Link>
              {isFirecrawl
                ? t("tools.webSearchFirecrawlKeyHintAfter")
                : t("tools.webSearchTavilyKeyHintAfter")}
            </Typography.Text>
          )}
        </Form>
      </Spin>
    </Modal>
  );
}
