import { syncModels } from "../../syncModels";
import { SharedModal } from "@/components/interaction/SharedModal";
import { formatCompact } from "@/utils/formatNumber";
import { InteractiveCard } from "@/components/interaction/InteractiveCard";
import { useState, useEffect, useMemo, useDeferredValue, useRef } from "react";
import { Button, Form, Modal, Tag, Tooltip } from "@agentscope-ai/design";
import { Dropdown, Pagination, Select, Spin, Switch } from "antd";
import {
  Ellipsis,
  ArrowLeft,
  FlaskConical,
  PlugZap,
  Plus,
  RefreshCw,
  Settings,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type {
  ModelInfo,
  ProviderInfo,
  ModelPoolPage,
} from "../../../../../api/types";
import api from "../../../../../api";
import { useAppMessage } from "../../../../../hooks/useAppMessage";
import { ModelIdentityFields } from "./ModelIdentityFields";
import { ModelInfoPreview } from "./ModelInfoPreview";
import { ModelConfigEditor } from "./ModelConfigEditor";
import { BillingTag, CapabilityTags } from "./ModelCapabilityTags";
import { ModelPoolFilters } from "./ModelPoolFilters";
import { emptyPoolFilters } from "./modelPool";
import { getLocalizedTestConnectionMessage } from "./testConnectionMessage";
import styles from "./ModelPool.module.less";

function modelDisplayName(model: ModelInfo) {
  return model.name?.trim() || model.id;
}

interface RemoteModelManageModalProps {
  provider: ProviderInfo;
  activeModels?: import("@/api/types").ActiveModelsInfo | null;
  open: boolean;
  onClose: () => void;
  onSaved: () => void | Promise<void>;
  onProviderUpdated?: (provider: ProviderInfo) => void;
}

export function RemoteModelManageModal({
  provider,
  activeModels,
  open,
  onClose,
  onSaved,
  onProviderUpdated,
}: RemoteModelManageModalProps) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [current, setCurrent] = useState(provider);
  const [tab, setTab] = useState("all");
  const [filters, setFilters] = useState(emptyPoolFilters);
  const deferredFilters = useDeferredValue(filters);
  const [page, setPage] = useState<ModelPoolPage | null>(null);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [detailDirty, setDetailDirty] = useState(false);
  const [configId, setConfigId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [batch, setBatch] = useState<boolean | null>(null);
  const [readFailed, setReadFailed] = useState(false);
  const [templateId, setTemplateId] = useState<string>();
  const [form] = Form.useForm();
  const enteredModelId = Form.useWatch("id", form);
  const enteredModelType = Form.useWatch("model_type", form) ?? "chat";
  const seen = useRef(new Set(provider.seen_model_ids ?? []));
  const [seenIds, setSeenIds] = useState(seen.current);
  const hoverTimers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const managed = provider.id === "hub-managed";
  const subscription = provider.id === "openai-chatgpt";

  useEffect(() => {
    setCurrent(provider);
    seen.current = new Set([
      ...seen.current,
      ...(provider.seen_model_ids ?? []),
    ]);
    setSeenIds(new Set(seen.current));
  }, [provider]);
  useEffect(() => {
    if (!open || configId) return;
    let active = true;
    setLoading(true);
    setReadFailed(false);
    setBatch(null);
    const timer = setTimeout(() => {
      api
        .getModelPool(provider.id, {
          ...deferredFilters,
          tab,
          offset,
          limit: 30,
        })
        .then((result) => {
          if (active) setPage(result);
        })
        .catch(() => {
          if (active) {
            setReadFailed(true);
            setPage(null);
            setConfigId(null);
          }
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    }, 150);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [open, configId, provider, deferredFilters, tab, offset, revision]);
  useEffect(() => {
    const timers = hoverTimers.current;
    return () => {
      timers.forEach(clearTimeout);
      timers.clear();
    };
  }, [open, configId, offset, tab, deferredFilters]);

  const selectedIds = useMemo(
    () =>
      new Set(
        [...(current.models ?? []), ...(current.extra_models ?? [])].map(
          (model) => model.id,
        ),
      ),
    [current.models, current.extra_models],
  );
  const references = new Set(
    Object.values(activeModels?.default_models ?? {})
      .filter((slot) => slot?.provider_id === provider.id)
      .map((slot) => slot?.model),
  );
  const rows = page?.models ?? [];
  const families = page?.families ?? [];
  const refresh = () => setRevision((value) => value + 1);

  const apply = async (updated: ProviderInfo) => {
    setCurrent(updated);
    refresh();
    onProviderUpdated?.(updated);
    await onSaved();
  };
  const failure = (error: unknown) =>
    message.error(
      error instanceof Error
        ? error.message
        : t("models.modelConfigSaveFailed"),
    );
  const markSeen = (id: string) => {
    if (seen.current.has(id) || loading) return;
    seen.current.add(id);
    setSeenIds(new Set(seen.current));
    void api.updateModelPool(provider.id, id, { seen: true }).catch(() => {
      seen.current.delete(id);
      setSeenIds(new Set(seen.current));
    });
  };
  const startHover = (id: string) => {
    if (!hoverTimers.current.has(id))
      hoverTimers.current.set(
        id,
        setTimeout(() => {
          hoverTimers.current.delete(id);
          markSeen(id);
        }, 600),
      );
  };
  const endHover = (id: string) => {
    clearTimeout(hoverTimers.current.get(id));
    hoverTimers.current.delete(id);
  };
  const select = async (model: ModelInfo, selected: boolean) => {
    setBusy(model.id);
    try {
      await apply(
        await api.updateModelPool(provider.id, model.id, {
          selected,
          seen: true,
        }),
      );
      seen.current.add(model.id);
      setSeenIds(new Set(seen.current));
    } catch (error) {
      failure(error);
    } finally {
      setBusy(null);
    }
  };
  const selectAll = async (selected: boolean) => {
    setBusy("bulk");
    try {
      await apply(await api.selectAllModels(provider.id, selected));
      setOffset(0);
      window.dispatchEvent(new Event("session-model-changed"));
    } catch (error) {
      failure(error);
    } finally {
      setBusy(null);
    }
  };
  const discover = async () => {
    setSyncing(true);
    try {
      const result = await syncModels(provider.id);
      if (result.success) {
        setCurrent((value) => ({
          ...value,
          models_last_sync_error: null,
          models_last_synced_at: result.last_synced_at,
        }));
        setOffset(0);
        refresh();
        await onSaved();
        setTab("all");
        message.success(
          t("models.pool.discovered", { count: result.discovered_count }),
        );
      } else
        message.error(
          result.error_kind === "unsupported"
            ? t("models.pool.unsupported")
            : result.message || t("models.autoDiscoverModelsFailed"),
        );
    } catch (error) {
      failure(error);
    } finally {
      setSyncing(false);
    }
  };
  const test = async (model: ModelInfo, probe = false) => {
    setBusy(model.id);
    try {
      if (probe) {
        const result = await api.probeMultimodal(provider.id, model.id);
        message.info(
          result.supports_image === true
            ? t("models.probeImage")
            : t("models.pool.probeFinished"),
        );
      } else {
        const result = await api.testModelConnection(provider.id, {
          model_id: model.id,
        });
        message[result.success ? "success" : "warning"](
          getLocalizedTestConnectionMessage(result, t),
        );
      }
      refresh();
      await onSaved();
    } catch (error) {
      failure(error);
    } finally {
      setBusy(null);
    }
  };
  const addManual = async () => {
    try {
      const values = await form.validateFields();
      setBusy("manual");
      const id = values.id.trim();
      if (selectedIds.has(id)) {
        message.warning(t("models.modelAlreadyExists", { id }));
        return;
      }
      await api.addModel(provider.id, {
        id,
        name: values.name?.trim() || id,
        model_type: values.model_type ?? "chat",
        template_id: templateId,
      });
      await onSaved();
      refresh();
      setAdding(false);
      setTab("all");
      form.resetFields();
      setTemplateId(undefined);
    } catch (error) {
      if (!(error && typeof error === "object" && "errorFields" in error))
        failure(error);
    } finally {
      setBusy(null);
    }
  };
  const affected = batch
    ? page?.candidate_count ?? 0
    : page?.selected_count ?? 0;
  const onPage =
    batch === null
      ? []
      : rows.filter((model) => selectedIds.has(model.id) !== batch);
  const outside = Math.max(0, affected - onPage.length);
  const locked =
    !!busy ||
    loading ||
    syncing ||
    current.models_syncing ||
    !page ||
    readFailed;
  const leave = (done: () => void) => {
    if (configId && detailDirty) {
      Modal.confirm({
        centered: true,
        title: t("common.discardChangesTitle"),
        content: t("common.discardChangesContent"),
        okText: t("common.discardAndClose"),
        cancelText: t("models.cancel"),
        autoFocusButton: "cancel",
        onOk: () => {
          setDetailDirty(false);
          done();
        },
      });
    } else done();
  };
  const returnModel = useRef<string | null>(null);
  const detailPage = useRef<HTMLDivElement>(null);
  const poolList = useRef<HTMLDivElement>(null);
  const returnToPool = () => {
    returnModel.current = configId;
    setLoading(true);
    setConfigId(null);
  };
  useEffect(() => {
    if (!open) {
      returnModel.current = null;
      return;
    }
    if (configId) {
      detailPage.current?.focus();
      return;
    }
    if (!returnModel.current || loading) return;
    // The pool reload can replace the row. Restore by identity unless focus moved elsewhere.
    const id = returnModel.current;
    returnModel.current = null;
    if (document.activeElement !== document.body) return;
    const target = Array.from(
      poolList.current?.querySelectorAll<HTMLElement>("[data-edit-model]") ??
        [],
    ).find((node) => node.dataset.editModel === id);
    (target ?? poolList.current)?.focus();
  }, [configId, open, loading]);
  const configuredModel = rows.find((model) => model.id === configId);
  return (
    <SharedModal
      surfaceId={`provider:${provider.id}`}
      title={
        configuredModel ? (
          <div className={styles.detailTitle}>
            {modelDisplayName(configuredModel)}
            <small>
              {current.name}
              {modelDisplayName(configuredModel) !== configuredModel.id
                ? ` · ${configuredModel.id}`
                : ""}
            </small>
          </div>
        ) : (
          t("models.manageModelsTitle", { provider: current.name })
        )
      }
      open={open}
      onCancel={() =>
        leave(() => {
          setConfigId(null);
          onClose();
        })
      }
      footer={null}
      width={configuredModel ? 600 : 880}
      centered
      destroyOnHidden
      className={`${styles.modal} ${configId ? styles.detailModal : ""}`}
    >
      <Modal
        centered
        className={styles.subModal}
        title={
          batch
            ? t("models.pool.enableAllConfirm", { count: affected })
            : t("models.pool.disableAll")
        }
        open={batch !== null}
        onCancel={() => setBatch(null)}
        onOk={async () => {
          if (batch === null || locked) return;
          await selectAll(batch);
          setBatch(null);
        }}
        confirmLoading={busy === "bulk"}
        cancelButtonProps={{ autoFocus: true }}
        okButtonProps={{
          danger: batch === false,
          disabled: !!locked || !affected,
        }}
        okText={t(batch ? "models.pool.enableAll" : "models.pool.disableAll")}
      >
        <p>{t("models.batchScope", { name: current.name, count: affected })}</p>
        {outside > 0 && <p>{t("models.batchOutside", { count: outside })}</p>}
        {!batch && <p>{t("models.disableImpact")}</p>}
        {onPage.length > 0 && (
          <details>
            <summary>
              {t("models.pool.results", { count: onPage.length })}
            </summary>
            <ul
              style={{
                maxHeight: 180,
                overflow: "auto",
                overflowWrap: "anywhere",
              }}
            >
              {onPage.map((m) => (
                <li key={m.id}>{m.name || m.id}</li>
              ))}
            </ul>
          </details>
        )}
      </Modal>
      <div style={{ display: configId ? "none" : "contents" }}>
        {!current.support_model_discovery &&
          current.discovery_support_reason && (
            <p className={styles.hint}>{current.discovery_support_reason}</p>
          )}
        <ModelPoolFilters
          selection={
            <div className={styles.selectionSummary}>
              <label className={styles.selectedFilter}>
                <Switch
                  size="small"
                  aria-label={t("models.pool.onlyEnabled")}
                  checked={tab === "selected"}
                  onChange={(checked) => {
                    setTab(checked ? "selected" : "all");
                    setOffset(0);
                    setConfigId(null);
                  }}
                />
                {t("models.pool.onlyEnabled")}
              </label>
            </div>
          }
          actions={
            <>
              <div className={styles.toolbar}>
                {!managed && current.support_model_discovery && (
                  <Tooltip
                    title={`${t("models.autoDiscoverModels")}${
                      current.models_last_synced_at
                        ? ` · ${new Date(
                            current.models_last_synced_at,
                          ).toLocaleString()}`
                        : ""
                    }`}
                  >
                    <Button
                      aria-label={t("models.autoDiscoverModels")}
                      icon={<RefreshCw size={16} />}
                      loading={syncing || current.models_syncing}
                      onClick={discover}
                      disabled={!!busy || loading}
                    >
                      <span className={styles.actionText}>
                        {t("models.autoDiscoverModels")}
                      </span>
                    </Button>
                  </Tooltip>
                )}
                {page &&
                  (page.selected_count > 0 || page.candidate_count > 0) && (
                    <Dropdown
                      disabled={!!locked}
                      destroyOnHidden
                      trigger={["click"]}
                      menu={{
                        items: [true, false].map((selected) => ({
                          key: String(selected),
                          label: t(
                            selected
                              ? "models.pool.enableAll"
                              : "models.pool.disableAll",
                          ),
                          danger: !selected,
                          disabled: !(selected
                            ? page?.candidate_count
                            : page?.selected_count),
                          onClick: () => setBatch(selected),
                        })),
                      }}
                    >
                      <Button
                        aria-label={t("models.moreActions")}
                        icon={<Ellipsis size={17} />}
                        disabled={!!locked}
                      />
                    </Dropdown>
                  )}
              </div>
            </>
          }
          value={filters}
          onChange={(value) => {
            setFilters(value);
            setOffset(0);
            setConfigId(null);
          }}
          families={families}
        />
        {page && (
          <div className={styles.summary}>
            {t("models.batchSummary", {
              count: page.selected_count,
              total: page.selected_count + page.candidate_count,
            })}
            {subscription && (
              <Tooltip
                title={t("models.chatgpt.modelHelp")}
                trigger={["hover", "focus"]}
              >
                <Tag
                  tabIndex={0}
                  onClick={(event) => event.currentTarget.focus()}
                >
                  {t("models.providerVariants.chatgpt")}
                </Tag>
              </Tooltip>
            )}
          </div>
        )}
        {current.models_last_sync_error && (
          <div role="alert" className={styles.error}>
            {current.models_last_sync_error}
          </div>
        )}
        <div
          ref={poolList}
          tabIndex={-1}
          className={styles.list}
          aria-busy={loading}
        >
          <Spin spinning={loading} delay={150}>
            {loading && !page && (
              <div role="status" className={styles.empty}>
                {t("common.loading")}
              </div>
            )}
            {readFailed && (
              <div className={styles.empty} role="alert">
                {t("models.poolReadError")}
                <Button onClick={refresh}>{t("common.retry")}</Button>
              </div>
            )}
            {!readFailed && !loading && rows.length === 0 && (
              <div className={styles.empty}>
                <strong>{t("models.pool.empty")}</strong>
                {!managed && current.support_model_discovery && (
                  <span>{t("models.pool.emptyHint")}</span>
                )}
              </div>
            )}
            {rows.map((model) => {
              const displayName = modelDisplayName(model);
              const context = subscription
                ? model.max_input_length_auto_detected
                : model.effective_max_input_length ?? model.max_input_length;
              const priceDetails =
                (provider.id === "openai" ||
                  provider.id === "openai-response") &&
                Boolean(model.pricing?.prompt);
              const billing =
                model.billing ?? (model.is_free ? "free" : "unknown");
              const isSelected = selectedIds.has(model.id);
              const isNew = !isSelected && !seenIds.has(model.id);

              return (
                <InteractiveCard
                  tilt={0}
                  key={model.id}
                  className={styles.entry}
                  data-model-id={model.id}
                  onMouseEnter={() => startHover(model.id)}
                  onMouseLeave={() => endHover(model.id)}
                  onFocus={() => markSeen(model.id)}
                  onClick={() => markSeen(model.id)}
                >
                  <div className={styles.row}>
                    <div className={styles.identity}>
                      <div className={styles.name}>
                        <strong>{displayName}</strong>
                        {references.has(model.id) && (
                          <small className={styles.reference}>
                            {t("models.currentDefault")}
                          </small>
                        )}
                        {isNew && <span className={styles.newBadge}>New</span>}
                      </div>
                      <span className={styles.id} title={model.id}>
                        {model.id}
                      </span>
                    </div>
                    <div className={styles.facts}>
                      <div className={styles.badges}>
                        <CapabilityTags model={model} />
                        {!subscription &&
                          (billing !== "unknown" || priceDetails) && (
                            <BillingTag
                              model={model}
                              priceDetails={priceDetails}
                            />
                          )}
                      </div>
                      <div className={styles.limits}>
                        {context != null && (
                          <Tooltip
                            title={
                              subscription &&
                              model.max_input_length_auto_detected
                                ? t("models.chatgpt.contextHelp", {
                                    maximum:
                                      model.max_input_length_auto_detected.toLocaleString(),
                                    default:
                                      model.max_input_length.toLocaleString(),
                                  })
                                : undefined
                            }
                          >
                            <span tabIndex={subscription ? 0 : undefined}>
                              {t("models.pool.context")}:{" "}
                              {formatCompact(context)}
                            </span>
                          </Tooltip>
                        )}
                        {!subscription && model.max_output_length != null && (
                          <span>
                            {t("models.pool.output")}:{" "}
                            {formatCompact(model.max_output_length)}
                          </span>
                        )}
                      </div>
                      {model.remote_missing && (
                        <Tag color="warning" className={styles.missing}>
                          {t("models.remoteMissing")}
                        </Tag>
                      )}
                      {!managed &&
                        model.requires_paid_confirmation &&
                        isSelected && (
                          <Button
                            className={styles.paidAction}
                            onClick={async () => {
                              try {
                                await apply(
                                  await api.configureModel(
                                    provider.id,
                                    model.id,
                                    { confirm_paid: true },
                                  ),
                                );
                              } catch (error) {
                                failure(error);
                              }
                            }}
                          >
                            {t("models.enablePaidModel")}
                          </Button>
                        )}
                    </div>
                    <div className={styles.actions}>
                      {!managed && (
                        <>
                          <Tooltip title={t("models.testConnection")}>
                            <Button
                              type="text"
                              icon={<PlugZap size={17} />}
                              aria-label={t("models.testConnection")}
                              disabled={loading || busy !== null}
                              onClick={() => test(model)}
                            >
                              <span className={styles.testLabel}>
                                {t("models.testShort")}
                              </span>
                            </Button>
                          </Tooltip>
                          {!subscription && (
                            <Tooltip title={t("models.modelConfigLabel")}>
                              <Button
                                disabled={loading}
                                type="text"
                                icon={<Settings size={17} />}
                                aria-label={t("models.modelConfigLabel")}
                                data-edit-model={model.id}
                                onClick={() => setConfigId(model.id)}
                              />
                            </Tooltip>
                          )}
                        </>
                      )}
                      <label className={styles.selectionToggle}>
                        <Switch
                          checked={isSelected}
                          aria-label={`${t(
                            "models.pool.selectorToggle",
                          )} ${displayName}`}
                          loading={busy === model.id}
                          disabled={
                            loading ||
                            syncing ||
                            current.models_syncing ||
                            (busy !== null && busy !== model.id)
                          }
                          onChange={(checked) => {
                            if (!checked && references.has(model.id)) {
                              Modal.confirm({
                                title:
                                  t("models.disableBtn") + " · " + model.id,
                                content: t("models.disableImpact"),
                                cancelText: t("models.cancel"),
                                okText: t("models.disableBtn"),
                                autoFocusButton: "cancel",
                                okButtonProps: { danger: true },
                                onOk: () => select(model, false),
                              });
                              return;
                            }
                            void select(model, checked);
                          }}
                        />
                      </label>
                    </div>
                  </div>
                </InteractiveCard>
              );
            })}
          </Spin>
        </div>
        <div className={styles.pagination}>
          {(page?.total ?? 0) > 30 && (
            <Pagination
              size="small"
              current={Math.floor((page?.offset ?? offset) / 30) + 1}
              pageSize={30}
              total={page?.total ?? 0}
              showSizeChanger={false}
              disabled={loading}
              onChange={(number) => {
                setOffset((number - 1) * 30);
                setConfigId(null);
              }}
            />
          )}
        </div>
        <div className={styles.footer}>
          {!managed && !subscription && (
            <Button icon={<Plus size={16} />} onClick={() => setAdding(true)}>
              {t("models.addModel")}
            </Button>
          )}
          <Button
            type="primary"
            style={{ marginInlineStart: "auto" }}
            onClick={onClose}
          >
            {t("common.done")}
          </Button>
        </div>
      </div>
      {configuredModel && (
        <div
          className={styles.detailPage}
          ref={detailPage}
          tabIndex={-1}
          role="group"
          aria-label={modelDisplayName(configuredModel)}
        >
          <div className={styles.detailScroll}>
            <ModelConfigEditor
              backAction={
                <Button
                  icon={<ArrowLeft size={16} />}
                  onClick={() => leave(returnToPool)}
                >
                  {t("common.back")}
                </Button>
              }
              probeAction={
                configuredModel.model_type !== "decision" && (
                  <Tooltip title={t("models.probeMultimodal")}>
                    <Button
                      type="text"
                      aria-label={t("models.probeMultimodal")}
                      icon={<FlaskConical size={16} />}
                      disabled={busy !== null}
                      onClick={() => test(configuredModel, true)}
                    />
                  </Tooltip>
                )
              }
              onDirty={setDetailDirty}
              providerId={current.id}
              model={configuredModel}
              onSaved={onSaved}
              onProviderUpdated={(updated) => {
                setCurrent(updated);
                refresh();
                onProviderUpdated?.(updated);
              }}
              onClose={returnToPool}
              chatModel={current.chat_model}
              thinkingParamStyle={
                configuredModel.thinking_param_style ??
                current.thinking_param_style
              }
              reasoningEffortOptions={
                configuredModel.reasoning_effort_options ??
                current.reasoning_effort_options
              }
              thinkingBudgetRange={
                (configuredModel.thinking_budget_range ??
                  current.thinking_budget_range) as [number, number] | undefined
              }
            />
          </div>
        </div>
      )}
      <Modal
        centered
        className={styles.subModal}
        title={t("models.addModel")}
        open={adding}
        onCancel={() => setAdding(false)}
        onOk={addManual}
        confirmLoading={busy === "manual"}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            model_type: current.chat_model ? "chat" : "decision",
          }}
        >
          <ModelIdentityFields
            options={rows
              .filter((model) => !selectedIds.has(model.id))
              .map((model) => ({ value: model.id, label: model.name }))}
            loading={false}
            onSelect={(id) => {
              const model = rows.find((row) => row.id === id);
              if (model)
                form.setFieldsValue({
                  model_type: model.model_type ?? "chat",
                });
            }}
          />
          <Form.Item name="model_type" label={t("models.modelType")}>
            <Select
              options={[
                { value: "chat", label: t("models.modelTypeChat") },
                { value: "decision", label: t("models.modelTypeDecision") },
              ]}
            />
          </Form.Item>
          {enteredModelType === "decision" ? (
            <p>{t("models.decisionModelHint")}</p>
          ) : (
            <ModelInfoPreview
              providerId={current.id}
              modelId={enteredModelId}
              templateId={templateId}
              onTemplateChange={setTemplateId}
            />
          )}
        </Form>
      </Modal>
    </SharedModal>
  );
}
