import { SettingsField } from "@/components/interaction/SettingsField";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import { useEffect, useRef, useState } from "react";
import { useAutoSave } from "@/hooks/useAutoSave";
import { SettingsDrawer as Drawer } from "@/components/interaction/SettingsDrawer";
import {
  Collapse,
  Form,
  Input,
  Switch,
  Button,
  Select,
} from "@agentscope-ai/design";
import {
  Check,
  CircleAlert,
  ChevronRight,
  Link as LinkOutlined,
} from "lucide-react";
import type { FormInstance } from "antd";
import { useTranslation } from "react-i18next";
import {
  ACP_DEFAULT_STDIO_BUFFER_LIMIT_BYTES,
  type ACPAgentConfig,
  type ACPToolParseMode,
} from "../../../../api/types";
import { getWebsiteLang } from "../../../../layouts/constants";
import styles from "./ACPDrawer.module.less";
import { openExternalLink } from "../../../../utils/openExternalLink";

interface ACPDrawerProps {
  surfaceId?: string;
  open: boolean;
  activeKey: string | null;
  isCreateMode?: boolean;
  form: FormInstance<Record<string, unknown>>;
  saving: boolean;
  initialValues?: ACPAgentConfig;
  canEditKey?: boolean;
  canDelete?: boolean;
  onClose: () => void;
  onSubmit: (
    values: Record<string, unknown>,
  ) => boolean | void | Promise<boolean | void>;
  onDelete?: (container?: HTMLElement) => void;
}

const TOOL_PARSE_MODE_OPTIONS: { value: ACPToolParseMode; label: string }[] = [
  { value: "call_title", label: "call_title" },
  { value: "update_detail", label: "update_detail" },
  { value: "call_detail", label: "call_detail" },
];

const ACP_DOC_SECTION_HASH = {
  zh: "如何配置外部-runner",
  en: "How-to-configure-external-runners",
} as const;

function getACPDocsUrl(lang: string): string {
  const websiteLang = getWebsiteLang(lang);
  const hash =
    websiteLang === "zh" ? ACP_DOC_SECTION_HASH.zh : ACP_DOC_SECTION_HASH.en;
  return `https://qwenpaw.agentscope.io/docs/acp-integration?lang=${websiteLang}#${hash}`;
}

function findInvalidEnvLine(value: unknown): string | null {
  const lines = String(value || "")
    .split("\n")
    .map((item) => item.trim())
    .filter(Boolean);

  for (const line of lines) {
    const index = line.indexOf("=");
    if (index <= 0 || !line.slice(0, index).trim()) {
      return line;
    }
  }
  return null;
}

export function ACPDrawer({
  open,
  surfaceId,
  activeKey,
  isCreateMode = false,
  form,
  saving,
  initialValues,
  canEditKey = false,
  canDelete = false,
  onClose,
  onSubmit,
  onDelete,
}: ACPDrawerProps) {
  const { t, i18n } = useTranslation();
  const [advanced, setAdvanced] = useState<string[]>([]);
  useEffect(() => {
    setAdvanced([]);
  }, [open, activeKey]);
  const revealInvalidFields = () => {
    if (
      ["envText", "tool_parse_mode", "stdio_buffer_limit_bytes"].some(
        (field) => form.getFieldError(field).length > 0,
      )
    )
      setAdvanced(["advanced"]);
  };
  const [saveState, setSaveState] = useState<
    "idle" | "pending" | "saved" | "invalid" | "failed"
  >("idle");
  const statusRef = useRef<HTMLSpanElement>(null);
  const revision = useRef(0);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const { schedule, flush, discard, requestClose } = useAutoSave(async () => {
    if (isCreateMode) return;
    const attempt = revision.current;
    const current = () => mounted.current && attempt === revision.current;
    const values = form.getFieldsValue(true);
    if (current()) setSaveState("pending");
    try {
      await form.validateFields();
    } catch {
      if (current()) {
        revealInvalidFields();
        setSaveState("invalid");
      }
      return false;
    }
    try {
      const saved = (await onSubmit(values)) !== false;
      if (current()) setSaveState(saved ? "saved" : "failed");
      return saved;
    } catch (error) {
      // Keep the shared hook's recovery path if the editor has unmounted.
      if (!mounted.current) throw error;
      if (current()) setSaveState("failed");
      return false;
    }
  });

  useEffect(() => {
    if (!open) {
      revision.current += 1;
      discard();
      setSaveState("idle");
    }
  }, [open, discard]);

  const statusText = {
    idle: t("acp.autoSaveHint"),
    pending: t("common.saving"),
    invalid: t("common.autoSaveFailed"),
    failed: t("common.autoSaveFailed"),
    saved: t("acp.configSaved"),
  }[saveState];

  return (
    <Drawer
      surfaceId={surfaceId}
      title={
        <div className={styles.drawerTitle}>
          <span>
            {isCreateMode
              ? t("acp.createTitle")
              : activeKey
              ? `${t("acp.editTitle")}: ${activeKey}`
              : t("acp.editTitle")}
          </span>
          <Button
            type="text"
            size="small"
            icon={<LinkOutlined size="1em" />}
            onClick={() => openExternalLink(getACPDocsUrl(i18n.language))}
            title={t("acp.docsHelp")}
            className={styles.docs}
          >
            {t("acp.docs")}
          </Button>
        </div>
      }
      open={open}
      onClose={() => void requestClose(onClose)}
      width={640}
      footer={
        <div className={styles.footer}>
          {canDelete && !isCreateMode && (
            <Button
              danger
              onClick={(event) =>
                onDelete?.(
                  event.currentTarget.closest<HTMLElement>(
                    "[data-vaul-drawer]",
                  ) ?? undefined,
                )
              }
            >
              {t("common.delete")}
            </Button>
          )}
          {isCreateMode ? (
            <div
              style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}
            >
              <Button onClick={onClose}>{t("common.cancel")}</Button>
              <Button
                type="primary"
                loading={saving}
                onClick={() => form.submit()}
              >
                {t("common.create")}
              </Button>
            </div>
          ) : (
            <div
              className={styles.saveStatus}
              data-failed={saveState === "failed" || saveState === "invalid"}
            >
              <span
                ref={statusRef}
                role="status"
                aria-atomic="true"
                tabIndex={-1}
              >
                {saveState === "saved" && <Check size={15} aria-hidden />}
                {(saveState === "invalid" || saveState === "failed") && (
                  <CircleAlert size={15} aria-hidden />
                )}
                {statusText}
              </span>
              {saveState === "failed" && (
                <Button
                  htmlType="button"
                  onClick={() => {
                    statusRef.current?.focus({ preventScroll: true });
                    void flush();
                  }}
                >
                  {t("common.retry")}
                </Button>
              )}
            </div>
          )}
        </div>
      }
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        className={styles.form}
        initialValues={initialValues}
        onValuesChange={
          isCreateMode
            ? undefined
            : () => {
                revision.current += 1;
                setSaveState("pending");
                schedule();
              }
        }
        onFinish={isCreateMode ? onSubmit : () => void flush()}
        onFinishFailed={revealInvalidFields}
      >
        <Form.Item
          name="agentKey"
          hidden={!canEditKey}
          label={t("acp.agentKey")}
          rules={[
            { required: true, message: t("acp.agentKeyRequired") },
            {
              pattern: /^[A-Za-z0-9_-]+$/,
              message: t("acp.agentKeyInvalid"),
            },
          ]}
        >
          <Input placeholder="my_custom_runner" disabled={!canEditKey} />
        </Form.Item>

        <div className={styles.switchRow}>
          <span>{t("acp.enabled")}</span>
          <Form.Item name="enabled" valuePropName="checked" noStyle>
            <Switch aria-label={t("acp.enabled")} />
          </Form.Item>
        </div>

        <Form.Item
          name="command"
          label={t("acp.command")}
          rules={[{ required: true, message: t("acp.commandRequired") }]}
        >
          <Input placeholder="qwen" />
        </Form.Item>

        <SettingsField
          name="argsText"
          label={t("acp.args")}
          tooltip={t("acp.argsHelp")}
        >
          <Input.TextArea autoSize={{ minRows: 2, maxRows: 6 }} />
        </SettingsField>

        <div className={styles.switchRow}>
          <div>
            {t("acp.trusted")}
            <p className={styles.trustHint}>{t("acp.trustedHelp")}</p>
          </div>
          <Form.Item name="trusted" valuePropName="checked" noStyle>
            <Switch aria-label={t("acp.trusted")} />
          </Form.Item>
        </div>

        <Collapse
          ghost
          activeKey={advanced}
          onChange={(keys) => setAdvanced(Array.isArray(keys) ? keys : [keys])}
          className={styles.advanced}
          expandIcon={({ isActive }) => (
            <ChevronRight
              size={16}
              style={{ transform: isActive ? "rotate(90deg)" : undefined }}
            />
          )}
          items={[
            {
              key: "advanced",
              label: t("common.advancedSettings"),
              forceRender: true,
              children: (
                <>
                  <SettingsField
                    name="envText"
                    label={t("acp.env")}
                    tooltip={t("acp.envHelp")}
                    rules={[
                      {
                        validator: async (_, value) => {
                          const invalidLine = findInvalidEnvLine(value);
                          if (invalidLine) {
                            throw new Error(
                              t("acp.envInvalidLine", { line: invalidLine }),
                            );
                          }
                        },
                      },
                    ]}
                  >
                    <Input.TextArea autoSize={{ minRows: 2, maxRows: 6 }} />
                  </SettingsField>

                  <Form.Item
                    name="tool_parse_mode"
                    label={t("acp.toolParseMode")}
                    rules={[
                      {
                        required: true,
                        message: t("acp.toolParseModeRequired"),
                      },
                    ]}
                  >
                    <Select
                      options={TOOL_PARSE_MODE_OPTIONS.map((option) => ({
                        ...option,
                        label: t(`acp.toolParseModes.${option.value}`),
                      }))}
                    />
                  </Form.Item>

                  <SettingsField
                    name="stdio_buffer_limit_bytes"
                    label={t("acp.stdioBufferLimit")}
                    tooltip={t("acp.stdioBufferLimitHelp")}
                    rules={[
                      {
                        required: true,
                        message: t("acp.stdioBufferLimitRequired"),
                      },
                      {
                        type: "number",
                        min: 1,
                        message: t("acp.stdioBufferLimitMin"),
                      },
                    ]}
                  >
                    <NumberStepper
                      suffix="B"
                      style={{ width: "100%" }}
                      min={1}
                      step={1024}
                      placeholder={String(ACP_DEFAULT_STDIO_BUFFER_LIMIT_BYTES)}
                    />
                  </SettingsField>
                </>
              ),
            },
          ]}
        />
      </Form>
    </Drawer>
  );
}
