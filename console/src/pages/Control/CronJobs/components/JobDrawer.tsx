import { Form, Input, Button, Switch } from "@agentscope-ai/design";
import { Alert, Modal, Segmented, type FormInstance } from "antd";
import {
  Bot,
  CalendarClock,
  Send,
  SlidersHorizontal,
  ChevronDown,
  Maximize2,
  Minimize2,
} from "lucide-react";
import { SettingsDrawer } from "@/components/interaction/SettingsDrawer";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import {
  requiresCronImportReview,
  requiresCronLocalProjectMapping,
  type CronDispatchTargetItem,
  type CronJobSpecOutput as CronJob,
} from "../../../../api/types";
import { useSettingsSearchSurface } from "@/pages/SettingsCenter/SettingsSearchRequest";
import { DEFAULT_FORM_VALUES } from "./constants";
import { ExecutionModelSelect } from "./ExecutionModelSelect";
import { RequestInput, type RequestDraft } from "./RequestInput";
import {
  conversationOptions,
  deliveryRoutes,
  type Conversation,
} from "./conversations";
import { JobDelivery } from "./JobDelivery";
import { JobSchedule } from "./JobSchedule";
import { editorSummary, type EditorValues } from "./editorSummary";
import styles from "./Editor.module.less";

interface JobDrawerProps {
  open: boolean;
  fromTemplate?: boolean;
  editingJob: CronJob | null;
  form: FormInstance<CronJob>;
  saving: boolean;
  targetItems: CronDispatchTargetItem[];
  conversations?: Conversation[];
  targetChannels: string[];
  targetsFailed?: boolean;
  targetsLoading: boolean;
  onReloadTargets: () => Promise<void>;
  onClose: () => void;
  onSubmit: (values: CronJob) => void | boolean | Promise<void | boolean>;
}

function Fold({
  target,
  title,
  summary,
  open,
  toggle,
  children,
}: {
  target: string;
  title: ReactNode;
  summary?: string;
  open: boolean;
  toggle: () => void;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section className={styles.fold}>
      <button
        type="button"
        data-settings-target={target}
        aria-expanded={open}
        aria-controls={id}
        onClick={toggle}
      >
        <span>
          <strong>{title}</strong>
          {summary && !open && <small>{summary}</small>}
        </span>
        <ChevronDown size={15} />
      </button>
      <div id={id} hidden={!open}>
        {children}
      </div>
    </section>
  );
}

export function JobDrawer({
  open,
  fromTemplate,
  editingJob,
  form,
  saving,
  targetItems: routes,
  conversations,
  targetChannels,
  targetsLoading,
  targetsFailed,
  onReloadTargets,
  onClose,
  onSubmit,
}: JobDrawerProps) {
  const { t } = useTranslation();
  const [modal, holder] = Modal.useModal();
  const approvalHintId = useId();
  const search = useSettingsSearchSurface("cron-jobs", open);
  const [zoom, setZoom] = useState(false);
  const [delivery, setDelivery] = useState(true);
  const [plan, setPlan] = useState(true);
  const [advanced, setAdvanced] = useState(false);
  const [targetInvalid, setTargetInvalid] = useState(false);
  const [method, setMethod] = useState<"manual" | "pick">();
  const drafts = useRef(
    new Map<string, { user_id: string; session_id: string }>(),
  );
  const [failed, setFailed] = useState(false);
  const [invalid, setInvalid] = useState<(string | number)[] | null>(null);
  const [requestDraft, setRequestDraft] = useState<RequestDraft>();
  const [dirty, setDirty] = useState(false);
  const [toolbar, setToolbar] = useState<HTMLDivElement | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const inboxTouched = useRef(false);
  const silentDraft = useRef(false);
  const session = useRef(0);
  const draft = (Form.useWatch([], { form, preserve: true }) ??
    DEFAULT_FORM_VALUES) as EditorValues;
  const channel = draft.dispatch?.channel;
  const {
    active,
    available: targetItems,
    retained,
  } = useMemo(
    () =>
      deliveryRoutes(
        targetsLoading || targetsFailed ? [] : routes,
        conversations ?? [],
        editingJob?.dispatch,
      ),
    [routes, conversations, editingJob, targetsLoading, targetsFailed],
  );
  const choices = useMemo(() => {
    const options = conversationOptions(targetItems, active, channel);
    if (
      !retained ||
      retained.channel !== channel ||
      targetsLoading ||
      targetsFailed
    )
      return options;
    const [saved] = conversationOptions(
      [retained],
      conversations ?? [],
      channel,
    );
    return [
      {
        ...saved,
        label: saved.label + " · " + t("sessions.archivedTab"),
        disabled: true,
      },
      ...options,
    ];
  }, [
    channel,
    targetItems,
    active,
    retained,
    conversations,
    t,
    targetsLoading,
    targetsFailed,
  ]);
  const selected = choices.find(
    ({ item }) =>
      item.user_id === draft.dispatch?.target?.user_id &&
      item.session_id === draft.dispatch?.target?.session_id,
  );
  const target = draft.dispatch?.target;
  const unmatched = !selected && !!(target?.user_id || target?.session_id);
  const manual =
    method === "manual" || (!targetsLoading && (!choices.length || unmatched));
  // Only the active route is registered in the form. Drafts live for one edit.
  function switchRoute(nextChannel: string, nextManual?: boolean) {
    const key = (c: string, m: boolean) => JSON.stringify([c, m]);
    const current = form.getFieldValue(["dispatch", "target"]);
    if (channel && current)
      drafts.current.set(key(channel, manual), { ...current });
    const useManual =
      nextManual ??
      (!targetsLoading &&
        retained?.channel !== nextChannel &&
        !targetItems.some((item) => item.channel === nextChannel));
    const restored = drafts.current.get(key(nextChannel, useManual));
    const valid =
      restored &&
      (useManual ||
        (retained ? [...targetItems, retained] : targetItems).some(
          (item) =>
            item.channel === nextChannel &&
            item.user_id === restored.user_id &&
            item.session_id === restored.session_id,
        ));
    const next = valid ? restored : { user_id: "", session_id: "" };
    form.setFieldValue(["dispatch", "target", "user_id"], next.user_id);
    form.setFieldValue(["dispatch", "target", "session_id"], next.session_id);
    setMethod(useManual ? "manual" : "pick");
    if (targetInvalid && useManual && !next.user_id) {
      void form
        .validateFields([
          ["dispatch", "target", "user_id"],
          ["dispatch", "target", "session_id"],
        ])
        .catch(() => {
          /* Form renders both field errors. */
        });
    }
    setTargetInvalid(false);
    setDirty(true);
  }
  const summary = editorSummary(
    draft,
    t,
    manual ? undefined : selected?.label,
    manual,
  );
  const agent = draft.task_type === "agent";
  const importReviewRequired =
    !!editingJob && requiresCronImportReview(editingJob);
  const projectMappingRequired =
    importReviewRequired && requiresCronLocalProjectMapping(editingJob);
  const hasRequest = !!(
    editingJob?.request ||
    draft.request?.input ||
    draft.request?.model_slot_override
  );
  const [short, setShort] = useState(false);
  useEffect(() => {
    if (!open) return;
    inboxTouched.current = false;
    silentDraft.current = false;
    setRequestDraft(undefined);
    setDirty(false);
    setFailed(false);
    setZoom(false);
    setInvalid(null);
    setPlan(true);
    setDelivery(true);
    setAdvanced(false);
    drafts.current.clear();
    setMethod(undefined);
    setTargetInvalid(false);
    setShort(form.getFieldValue("task_type") === "text");
    onReloadTargets().catch((error) =>
      console.error("Failed to reload cron dispatch targets", error),
    );
    const active = session.current;
    return () => {
      session.current = active + 1;
    };
  }, [open, editingJob?.id, form, onReloadTargets]);
  useEffect(() => {
    if (!open || !search) return;
    setZoom(false);
    if (search.tabId === "runtime") setAdvanced(true);
    if (
      search.tabId === "delivery" &&
      search.targetId !== "cronJobs.executionModel"
    )
      setDelivery(true);
    if (search.tabId !== "delivery" && search.tabId !== "runtime")
      setPlan(true);
  }, [open, search]);
  useEffect(() => {
    if (!open) return;
    if (draft.task_type === "text" && draft.dispatch?.silent)
      form.setFieldValue(["dispatch", "silent"], false);
    if (
      !editingJob &&
      !inboxTouched.current &&
      draft.task_type &&
      draft.scheduleType
    ) {
      const inbox = !(
        draft.task_type === "text" && draft.scheduleType === "cron"
      );
      if (form.getFieldValue("save_result_to_inbox") !== inbox)
        form.setFieldValue("save_result_to_inbox", inbox);
    }
  }, [
    open,
    editingJob,
    form,
    draft.task_type,
    draft.scheduleType,
    draft.dispatch?.silent,
  ]);
  useEffect(() => {
    if (!invalid) return;
    const frame = requestAnimationFrame(() => {
      if (invalid[0] === "dispatch" && invalid[1] === "target" && !manual) {
        const input = panel.current?.querySelector<HTMLInputElement>(
          "[data-conversation] input",
        );
        input?.scrollIntoView({ block: "center" });
        input?.focus();
      } else form.scrollToField(invalid, { block: "center", focus: true });
      setInvalid(null);
    });
    return () => cancelAnimationFrame(frame);
  }, [form, invalid, manual]);
  function confirm(removing: boolean, action: () => void) {
    const current = session.current;
    modal.confirm({
      centered: true,
      getContainer:
        panel.current?.closest<HTMLElement>("[data-vaul-drawer]") ?? undefined,
      title: t(
        removing ? "cronJobs.editor.remove" : "common.discardChangesTitle",
      ),
      content: t(
        removing
          ? "cronJobs.editor.removeHint"
          : "common.discardChangesContent",
      ),
      okText: t(removing ? "common.save" : "common.discardAndClose"),
      okButtonProps: { danger: true },
      cancelText: t("common.keepEditing"),
      autoFocusButton: "cancel",
      onOk: () => {
        if (current === session.current) action();
      },
    });
  }
  function close() {
    if (zoom) {
      setZoom(false);
      return;
    }
    if (dirty) confirm(false, onClose);
    else onClose();
  }
  async function submit() {
    const current = session.current;
    setFailed(false);
    try {
      const result = await onSubmit(form.getFieldsValue(true));
      if (current === session.current) setFailed(result === false);
    } catch {
      if (current === session.current) setFailed(true);
    }
  }
  const title = (
    <div className={styles.title}>
      <span>{t(editingJob ? "cronJobs.editJob" : "cronJobs.createJob")}</span>
      <button
        type="button"
        aria-pressed={zoom}
        onClick={() => {
          setZoom(!zoom);
          requestAnimationFrame(
            () =>
              panel.current
                ?.querySelector<HTMLTextAreaElement>(
                  agent ? "#request_input" : "#text",
                )
                ?.focus(),
          );
        }}
      >
        {zoom ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        {t(zoom ? "cronJobs.editor.back" : "cronJobs.editor.zoom")}
      </button>
    </div>
  );
  return (
    <SettingsDrawer
      open={open}
      width="var(--app-overlay-drawer-width)"
      placement="right"
      tall={false}
      destroyOnHidden
      title={title}
      onClose={close}
      footer={
        <div className={styles.footer}>
          <div className={styles.summary} aria-live="polite">
            {failed && <div role="alert">{t("cronJobs.editor.saveError")}</div>}
            <small>
              {t(dirty ? "cronJobs.editor.changed" : "cronJobs.editor.draft")}{" "}
              <span>{summary.warnings}</span>
            </small>
            <div>
              <b>{summary.plan}</b>
              <span>{draft.schedule?.timezone}</span>
              {summary.target && <span>→ {summary.target}</span>}
            </div>
          </div>
          <div className={styles.buttons}>
            <Button
              onClick={() => (dirty ? confirm(false, onClose) : onClose())}
            >
              {t(fromTemplate ? "cronJobs.surfaces.back" : "common.cancel")}
            </Button>
            <Button
              type="primary"
              loading={saving}
              onClick={() => form.submit()}
            >
              {t(
                failed
                  ? "common.retry"
                  : editingJob
                  ? "common.save"
                  : "common.create",
              )}
            </Button>
          </div>
        </div>
      }
    >
      <div
        ref={panel}
        className={styles.host}
        data-short={(short && !zoom) || undefined}
        data-zoom={zoom || undefined}
      >
        {holder}
        <Form
          form={form}
          layout="vertical"
          requiredMark={false}
          className={styles.editor}
          initialValues={DEFAULT_FORM_VALUES}
          onKeyDownCapture={(event) => {
            // Escape closes a suggestion list without clearing a typed search input.
            if (
              event.key === "Escape" &&
              event.target instanceof HTMLInputElement &&
              event.target.type === "search"
            )
              event.preventDefault();
          }}
          onValuesChange={(change) => {
            if (change.task_type === "text")
              silentDraft.current = !!draft.dispatch?.silent;
            if (change.task_type === "agent" && silentDraft.current)
              form.setFieldValue(["dispatch", "silent"], true);
            if (change.dispatch?.target) setMethod("manual");
            if (
              change.dispatch?.channel !== undefined &&
              change.dispatch.channel !== channel
            )
              switchRoute(change.dispatch.channel);
            setDirty(true);
          }}
          onFinish={() => {
            if (!agent && hasRequest) confirm(true, () => void submit());
            else void submit();
          }}
          onFinishFailed={({ errorFields }) => {
            const field = errorFields[0]?.name;
            if (!field) return;
            setZoom(false);
            if (field[0] === "dispatch") {
              setDelivery(true);
              if (field[1] === "target") setTargetInvalid(true);
            }
            if (/^(cron|once|schedule)/.test(String(field[0]))) setPlan(true);
            if (field[0] === "runtime") setAdvanced(true);
            setInvalid(field);
          }}
        >
          <section className={styles.writing}>
            <Form.Item name="id" hidden>
              <Input />
            </Form.Item>
            <Form.Item
              name="name"
              className={styles.name}
              rules={[
                {
                  required: true,
                  whitespace: true,
                  message: t("cronJobs.pleaseInputName"),
                },
              ]}
            >
              <Input
                aria-label={t("cronJobs.name")}
                placeholder={t("cronJobs.jobNamePlaceholder")}
                autoComplete="off"
              />
            </Form.Item>
            <div className={styles.contentBar}>
              <Form.Item
                name="task_type"
                className={styles.task}
                rules={[
                  {
                    required: true,
                    message: t("cronJobs.pleaseSelectTaskType"),
                  },
                ]}
              >
                <Segmented
                  aria-label={t("cronJobs.taskType")}
                  options={[
                    {
                      value: "text",
                      label: (
                        <>
                          <Send size={14} />
                          {t("cronJobs.editor.message")}
                        </>
                      ),
                    },
                    {
                      value: "agent",
                      label: (
                        <>
                          <Bot size={15} />
                          {t("cronJobs.editor.agent")}
                        </>
                      ),
                    },
                  ]}
                />
              </Form.Item>
              {agent && (
                <div className={styles.tools}>
                  <div ref={setToolbar} />
                </div>
              )}
            </div>
            <Form.Item
              name={["request", "input"]}
              hidden={!agent}
              className={agent ? styles.mainInput : undefined}
              rules={
                agent
                  ? [
                      {
                        required: true,
                        message: t("cronJobs.pleaseInputRequest"),
                      },
                      {
                        validator: (_, value) => {
                          if (!value) return Promise.resolve();
                          try {
                            JSON.parse(value);
                            return Promise.resolve();
                          } catch {
                            return Promise.reject(
                              new Error(t("cronJobs.invalidJsonFormat")),
                            );
                          }
                        },
                      },
                    ]
                  : []
              }
            >
              <RequestInput
                draft={requestDraft}
                setDraft={setRequestDraft}
                toolbar={agent ? toolbar : null}
              />
            </Form.Item>
            <Form.Item
              name="text"
              hidden={agent}
              className={agent ? undefined : styles.mainInput}
              rules={
                agent
                  ? []
                  : [
                      {
                        required: true,
                        whitespace: true,
                        message: t("cronJobs.pleaseInputMessageContent"),
                      },
                    ]
              }
            >
              <Input.TextArea
                aria-label={t("cronJobs.text")}
                rows={3}
                placeholder={t("cronJobs.taskDescriptionPlaceholder")}
              />
            </Form.Item>
            {!agent && hasRequest && (
              <p className={styles.hint}>{t("cronJobs.editor.removeHint")}</p>
            )}
          </section>
          <aside className={styles.settings} hidden={zoom}>
            <Form.Item
              name="enabled"
              valuePropName="checked"
              label={t("cronJobs.editor.enabled")}
              tooltip={
                importReviewRequired
                  ? t("cronJobs.importReviewBlocked")
                  : undefined
              }
            >
              <Switch disabled={importReviewRequired} />
            </Form.Item>
            {importReviewRequired && (
              <Form.Item
                name={["request", "request_context", "project_dir"]}
                label={t("cronJobs.importReviewProjectDirLabel")}
                tooltip={t("cronJobs.importReviewProjectDirTooltip")}
                extra={t("cronJobs.importReviewProjectDirExtra")}
                rules={
                  projectMappingRequired
                    ? [
                        {
                          required: true,
                          whitespace: true,
                          message: t("cronJobs.importReviewProjectDirRequired"),
                        },
                      ]
                    : undefined
                }
              >
                <Input
                  placeholder={t("cronJobs.importReviewProjectDirPlaceholder")}
                  autoComplete="off"
                />
              </Form.Item>
            )}

            {agent ? (
              <Form.Item
                name={["request", "model_slot_override"]}
                data-settings-target="cronJobs.executionModel"
                label={t("cronJobs.executionModel")}
                className={styles.model}
              >
                <ExecutionModelSelect />
              </Form.Item>
            ) : (
              search?.targetId === "cronJobs.executionModel" && (
                <Alert
                  type="info"
                  data-settings-target="cronJobs.executionModel"
                  message={t("settingsCenter.searchAgentTaskOnly")}
                />
              )
            )}
            <Fold
              target="cronJobs.editor.plan"
              open={plan}
              toggle={() => setPlan(!plan)}
              title={
                <>
                  <CalendarClock size={16} />
                  {t("cronJobs.editor.plan")}
                </>
              }
              summary={[summary.plan, draft.schedule?.timezone]
                .filter(Boolean)
                .join(" · ")}
            >
              <JobSchedule draft={draft} fromTemplate={fromTemplate} />
            </Fold>
            <Fold
              target="cronJobs.editor.delivery"
              open={delivery}
              toggle={() => setDelivery(!delivery)}
              title={
                <>
                  <Send size={16} />
                  {t("cronJobs.editor.delivery")}
                </>
              }
              summary={summary.delivery}
            >
              <JobDelivery
                form={form}
                draft={draft}
                targetInvalid={targetInvalid && !summary.recipient}
                searchId={search?.targetId}
                conversations={choices}
                selected={selected}
                targetItems={targetItems}
                targetChannels={targetChannels}
                targetsLoading={targetsLoading}
                targetsFailed={targetsFailed}
                onReloadTargets={onReloadTargets}
                manual={manual}
                setManual={(value) => switchRoute(channel ?? "", value)}
                onSelect={() => {
                  setMethod("pick");
                  setTargetInvalid(false);
                  setDirty(true);
                }}
                touchInbox={() => {
                  inboxTouched.current = true;
                }}
              />
            </Fold>
            <Fold
              target="cronJobs.editor.advanced"
              open={advanced}
              toggle={() => setAdvanced(!advanced)}
              title={
                <>
                  <SlidersHorizontal size={16} />
                  {t("cronJobs.editor.advanced")}
                </>
              }
              summary={summary.advanced || t("cronJobs.executionModelDefault")}
            >
              <Form.Item
                name={["runtime", "share_session"]}
                data-settings-target="cronJobs.runtimeShareSession"
                label={t("cronJobs.runtimeShareSession")}
                valuePropName="checked"
                tooltip={t("cronJobs.shareSessionTooltip")}
              >
                <Switch />
              </Form.Item>

              <Form.Item
                name={["runtime", "tool_safety"]}
                data-settings-target="cronJobs.runtimeToolSafety"
                label={t("cronJobs.runtimeToolSafety")}
                valuePropName="checked"
                className={styles.approvalField}
              >
                <Switch aria-describedby={approvalHintId} />
              </Form.Item>
              <p id={approvalHintId} className={styles.hint}>
                {t("cronJobs.toolSafetyTooltip")}
              </p>

              <div className={styles.runtimeLimits}>
                <Form.Item
                  name={["runtime", "timeout_seconds"]}
                  rules={[{ required: true, type: "integer", min: 1 }]}
                  data-settings-target="cronJobs.runtimeTimeoutSeconds"
                  label={t("cronJobs.runtimeTimeoutSeconds")}
                >
                  <NumberStepper
                    min={1}
                    aria-label={`${t("cronJobs.runtimeTimeoutSeconds")} · ${t(
                      "cronJobs.timeoutSecondsTooltip",
                    )}`}
                  />
                </Form.Item>

                <Form.Item
                  name={["runtime", "misfire_grace_seconds"]}
                  rules={[{ required: true, type: "integer", min: 0 }]}
                  data-settings-target="cronJobs.runtimeMisfireGraceSeconds"
                  label={t("cronJobs.runtimeMisfireGraceSeconds")}
                  tooltip={t("cronJobs.misfireGraceSecondsTooltip")}
                >
                  <NumberStepper
                    min={0}
                    aria-label={t("cronJobs.runtimeMisfireGraceSeconds")}
                  />
                </Form.Item>
              </div>
            </Fold>
          </aside>
        </Form>
      </div>
    </SettingsDrawer>
  );
}
