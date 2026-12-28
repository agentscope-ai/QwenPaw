import actionPaint from "@/styles/primaryAction.module.less";
import { DeleteAction } from "@/components/interaction/DeleteAction";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button, Input, Modal } from "@agentscope-ai/design";
import { Tooltip } from "antd";
import InlineHelp from "@/components/InlineHelp";
import {
  Eye,
  EyeOff,
  LockKeyhole,
  Pencil,
  Plus,
  RotateCcw,
  Search,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import type { EnvSpec, EnvVar } from "../../../api/types";
import api from "../../../api";
import { PageHeader } from "@/components/PageHeader";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { useEnvVars } from "./useEnvVars";
import styles from "./index.module.less";
import { SettingsDrawer } from "@/components/interaction/SettingsDrawer";
import { useAutoSave } from "@/hooks/useAutoSave";

type EditorState = {
  key: string;
  value: string;
  isNew: boolean;
};

function VariableKey({ name }: { name: string }) {
  const ref = useRef<HTMLElement>(null);
  const [overflow, setOverflow] = useState(false);
  const [expanded, setExpanded] = useState(false);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const measure = () => {
      const compact = getComputedStyle(node).textOverflow === "ellipsis";
      if (!compact) setExpanded(false);
      if (!expanded || !compact)
        setOverflow(compact && node.scrollWidth > node.clientWidth);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [name, expanded]);

  return (
    <code
      ref={ref}
      className={styles.variableKey}
      role={overflow ? "button" : undefined}
      tabIndex={overflow ? 0 : undefined}
      aria-expanded={overflow ? expanded : undefined}
      onClick={overflow ? () => setExpanded(!expanded) : undefined}
      onKeyDown={
        overflow
          ? (event) => {
              if (event.key === "Escape" && expanded) {
                event.stopPropagation();
                setExpanded(false);
              } else if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                setExpanded(!expanded);
              }
            }
          : undefined
      }
    >
      {expanded
        ? name.split(/(?<=_)/).map((part, index) => (
            <span key={index}>
              {index > 0 && <wbr />}
              {part}
            </span>
          ))
        : name}
    </code>
  );
}

function SourceBadge({ source }: { source: EnvSpec["source"] }) {
  const { t } = useTranslation();
  return (
    <span className={`${styles.badge} ${styles[source]}`}>
      {t(`environments.source.${source}`)}
    </span>
  );
}

function VariableAction({
  variable,
  label,
  ...props
}: React.ComponentPropsWithoutRef<"button"> & {
  variable: string;
  label: string;
}) {
  return (
    <Tooltip title={label} trigger={["hover", "focus"]}>
      <button
        {...props}
        type="button"
        className={styles.iconButton}
        aria-label={`${label} · ${variable}`}
      />
    </Tooltip>
  );
}

function ValueText({
  name,
  value,
  secret = false,
}: {
  name: string;
  value: string;
  secret?: boolean;
}) {
  const { t } = useTranslation();
  const [visible, setVisible] = useState(false);
  return (
    <div className={styles.valueText}>
      <code className={secret && value && !visible ? styles.mask : undefined}>
        {value === ""
          ? t("environments.emptyValue")
          : secret && !visible
          ? "••••••••"
          : value}
      </code>
      {secret && value !== "" && (
        <VariableAction
          onClick={() => setVisible((current) => !current)}
          label={
            visible ? t("environments.hideValue") : t("environments.showValue")
          }
          variable={name}
        >
          {visible ? <EyeOff size={16} /> : <Eye size={16} />}
        </VariableAction>
      )}
    </div>
  );
}

function EnvironmentsPage() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { envVars, catalog, loading, error, fetchAll } = useEnvVars();
  const [query, setQuery] = useState("");
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [saving, setSaving] = useState(false);
  const [revealed, setRevealed] = useState(false);
  const [editorOpen, setEditorOpen] = useState(false);
  const [saveState, setSaveState] = useState<"idle" | "saved" | "failed">(
    "idle",
  );
  const valueInput = useRef<React.ElementRef<typeof Input>>(null);
  // Restore focus after both the editor's exit animation and the list reload.
  const [editorNode, setEditorNode] = useState<HTMLDivElement | null>(null);
  const page = useRef<HTMLDivElement>(null);
  const returnTo = useRef<{ key?: string; scroll: number } | null>(null);
  const refresh = (key?: string) => {
    returnTo.current = { key, scroll: page.current?.scrollTop ?? 0 };
    return fetchAll();
  };
  useLayoutEffect(() => {
    const root = page.current;
    const target = returnTo.current;
    if (!root || !target || loading || editorOpen || editorNode) return;
    if (error) {
      root.querySelector<HTMLButtonElement>("[data-retry]")?.focus();
      return;
    }
    returnTo.current = null;
    root.scrollTop = target.scroll;
    const button = Array.from(
      root.querySelectorAll<HTMLButtonElement>("[data-edit-key]"),
    ).find((item) => item.dataset.editKey === target.key);
    const focus = button ?? root.querySelector<HTMLButtonElement>("[data-add]");
    focus?.focus({ preventScroll: true });
    focus?.scrollIntoView?.({ block: "nearest" });
  }, [loading, error, editorOpen, editorNode, envVars, catalog]);

  const openEditor = (next: EditorState) => {
    setSaveState("idle");
    setRevealed(false);
    setEditor(next);
    setEditorOpen(true);
  };

  const configured = useMemo(
    () => new Map(envVars.map((item) => [item.key, item.value])),
    [envVars],
  );
  const catalogKeys = useMemo(
    () => new Set(catalog.map((item) => item.key)),
    [catalog],
  );
  const describeSpec = (item: EnvSpec) =>
    t(item.description_key, {
      defaultValue: t(`environments.mutabilityDescription.${item.mutability}`),
    });
  const normalizedQuery = query.trim().toLowerCase();
  const visibleCatalog = catalog.filter(
    (item) =>
      !normalizedQuery ||
      item.key.toLowerCase().includes(normalizedQuery) ||
      describeSpec(item).toLowerCase().includes(normalizedQuery),
  );
  const editableCatalog = visibleCatalog.filter((item) => item.editable);
  const readonlyCatalog = visibleCatalog.filter((item) => !item.editable);
  const customVariables = envVars.filter(
    (item) =>
      !catalogKeys.has(item.key) &&
      (!normalizedQuery || item.key.toLowerCase().includes(normalizedQuery)),
  );

  const noMatches =
    normalizedQuery && !visibleCatalog.length && !customVariables.length;
  const saveEditor = async (close = true) => {
    if (!editor) return false;
    const key = editor.key.trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      message.error(t("environments.invalidKeyFormat"));
      return false;
    }
    const keyIdentity = key.toUpperCase();
    const duplicate =
      editor.isNew &&
      (envVars.some((item) => item.key.toUpperCase() === keyIdentity) ||
        catalog.some((item) => item.key.toUpperCase() === keyIdentity));
    if (duplicate) {
      message.error(t("environments.duplicateKey", { name: key }));
      return false;
    }
    setSaving(true);
    try {
      await api.patchEnvs({ [key]: editor.value });
      if (close) {
        message.success(
          t(
            key.toLowerCase().includes(normalizedQuery)
              ? "environments.applied"
              : "environments.createdHidden",
          ),
        );
        setEditorOpen(false);
        await refresh();
      } else {
        setSaveState("saved");
      }
      return true;
    } catch {
      if (close) message.error(t("environments.saveFailed"));
      else setSaveState("failed");
      return false;
    } finally {
      setSaving(false);
    }
  };
  const { schedule, flush, requestClose } = useAutoSave(() =>
    saveEditor(false),
  );
  const closeEditor = async () => {
    await requestClose(async () => {
      setEditorOpen(false);
      if (editor && !editor.isNew) await refresh(editor.key);
    });
  };

  const executeRemove = async (key: string, reset = false) => {
    try {
      if (reset) {
        await api.resetEnv(key);
      } else {
        await api.deleteEnv(key);
      }
      message.success(
        reset
          ? t("environments.resetSuccess")
          : t("environments.deleteSuccess", { name: key }),
      );
      const index = customVariables.findIndex((item) => item.key === key);
      const neighbor = customVariables[index + 1] ?? customVariables[index - 1];
      await refresh(reset ? key : neighbor?.key);
    } catch {
      // DeleteAction owns its inline failure and retry feedback.
      const failure = t(
        reset ? "environments.resetFailed" : "environments.deleteFailed",
      );
      if (reset) message.error(failure);
      throw new Error(failure);
    }
  };
  const removeVariable = (key: string) => {
    Modal.confirm({
      title: t("confirmation.resetEnvTitle", { name: key }),
      content: t("confirmation.resetEnvHint"),
      okText: t("confirmation.resetEnv"),
      cancelText: t("common.cancel"),
      onOk: () => executeRemove(key, true),
    });
  };

  const renderKnownRows = (items: EnvSpec[]) =>
    items.map((item) => {
      const value = configured.get(item.key) ?? item.effective_value;
      const readonlyReason = item.readonly_reason_code
        ? t(`environments.readonlyReason.${item.readonly_reason_code}`)
        : "";
      const description = describeSpec(item);
      const showHelp =
        !readonlyReason ||
        (description !== readonlyReason &&
          description !==
            t(`environments.mutabilityDescription.${item.mutability}`));
      return (
        <div
          className={styles.row}
          key={item.key}
          role="group"
          aria-label={item.key}
        >
          <div className={styles.identity}>
            <div className={styles.variableName}>
              <VariableKey name={item.key} />
              {showHelp && (
                <InlineHelp subject={item.key}>{description}</InlineHelp>
              )}
            </div>
          </div>
          <ValueText name={item.key} value={value} />
          <SourceBadge source={item.source} />
          <div className={styles.actions}>
            {item.editable ? (
              <>
                <VariableAction
                  onClick={() =>
                    openEditor({ key: item.key, value, isNew: false })
                  }
                  data-edit-key={item.key}
                  label={t("common.edit")}
                  variable={item.key}
                >
                  <Pencil size={16} />
                </VariableAction>
                {item.configured && (
                  <VariableAction
                    onClick={() => removeVariable(item.key)}
                    label={t("common.reset")}
                    variable={item.key}
                  >
                    <RotateCcw size={16} />
                  </VariableAction>
                )}
              </>
            ) : (
              <span className={styles.locked}>
                <LockKeyhole size={15} /> {t("environments.startupOnly")}
              </span>
            )}
          </div>
          {!item.editable && readonlyReason && (
            <span className={styles.reason}>{readonlyReason}</span>
          )}
        </div>
      );
    });

  const group = (
    title: string,
    count: number,
    empty: string,
    children: React.ReactNode,
  ) =>
    !count && normalizedQuery ? null : (
      <section aria-label={title}>
        <div className={styles.sectionHeading}>
          <h2>{title}</h2>
          <span>{count}</span>
        </div>
        <div className={styles.table}>
          {count ? children : <div className={styles.state}>{empty}</div>}
        </div>
      </section>
    );
  const secret = editor?.isNew || !catalogKeys.has(editor?.key ?? "");
  const hint = editor?.isNew
    ? editor.value === ""
      ? t("environments.createEmpty")
      : null
    : saving
    ? t("common.saving")
    : saveState === "failed"
    ? t("common.autoSaveFailed")
    : saveState === "saved"
    ? t(
        editor?.value === ""
          ? "environments.savedEmpty"
          : "environments.autoSaved",
      )
    : t(
        editor?.value === ""
          ? "environments.clearHint"
          : "environments.autoSaveHint",
      );

  return (
    <div ref={page} className={styles.page} data-settings-frame="">
      <PageHeader
        current={t("environments.environments")}
        className={styles.pageHeader}
        extra={
          <div className={styles.tools}>
            <Input
              className={styles.searchBox}
              prefix={<Search size={16} />}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") setQuery("");
              }}
              placeholder={t("environments.searchPlaceholder")}
              aria-label={t("environments.searchPlaceholder")}
              suffix={
                query ? (
                  <button
                    type="button"
                    className={styles.iconButton}
                    aria-label={t("common.clear")}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => {
                      setQuery("");
                      page.current?.querySelector("input")?.focus();
                    }}
                  >
                    <X size={16} />
                  </button>
                ) : null
              }
            />
            <Button
              data-add
              type="primary"
              className={actionPaint.primary}
              icon={<Plus size={16} />}
              onClick={() => openEditor({ key: "", value: "", isNew: true })}
            >
              {t("environments.addVariable")}
            </Button>
          </div>
        }
      />
      <main className={styles.content}>
        {loading ? (
          <div role="status" className={styles.state}>
            {t("environments.loading")}
          </div>
        ) : error ? (
          <div role="alert" className={styles.state}>
            <span>{t("environments.loadFailed")}</span>
            <Button
              data-retry
              onClick={() => void refresh(returnTo.current?.key)}
            >
              {t("environments.retry")}
            </Button>
          </div>
        ) : noMatches ? (
          <div role="status" className={styles.state}>
            {t("environments.noMatches")}
          </div>
        ) : (
          <>
            {group(
              t("environments.customSettings"),
              customVariables.length,
              t("environments.noCustomVariables"),
              customVariables.map((item: EnvVar) => (
                <div
                  className={styles.row}
                  key={item.key}
                  role="group"
                  aria-label={item.key}
                >
                  <div className={styles.identity}>
                    <VariableKey name={item.key} />
                  </div>
                  <ValueText name={item.key} value={item.value} secret />

                  <div className={styles.actions}>
                    <VariableAction
                      onClick={() =>
                        openEditor({
                          key: item.key,
                          value: item.value,
                          isNew: false,
                        })
                      }
                      data-edit-key={item.key}
                      label={t("common.edit")}
                      variable={item.key}
                    >
                      <Pencil size={16} />
                    </VariableAction>
                    <DeleteAction
                      confirmText={t("confirmation.deleteEnv")}
                      label={t("environments.deleteConfirm", {
                        name: item.key,
                      })}
                      onConfirm={() => executeRemove(item.key)}
                    />
                  </div>
                </div>
              )),
            )}
            {group(
              t("environments.liveSettings"),
              editableCatalog.length,
              t("environments.noLiveVariables"),
              renderKnownRows(editableCatalog),
            )}
            {group(
              t("environments.readonlySettings"),
              readonlyCatalog.length,
              t("environments.noReadonlyVariables"),
              renderKnownRows(readonlyCatalog),
            )}
          </>
        )}
      </main>

      <SettingsDrawer
        destroyOnHidden
        tall={false}
        width={560}
        open={editorOpen}
        title={
          editor?.isNew
            ? t("environments.addVariable")
            : t("environments.editVariable")
        }
        onClose={() => {
          if (!editor?.isNew || !saving) void closeEditor();
        }}
        footer={
          editor?.isNew ? (
            <div className={styles.editorActions}>
              <Button disabled={saving} onClick={() => void closeEditor()}>
                {t("common.cancel")}
              </Button>
              <Button
                type="primary"
                loading={saving}
                onClick={() => void saveEditor()}
              >
                {t("common.create")}
              </Button>
            </div>
          ) : undefined
        }
      >
        <div ref={setEditorNode} className={styles.editor}>
          <label>
            <span>{t("environments.key")}</span>
            <Input
              autoComplete="off"
              name="environment-variable-name"
              value={editor?.key ?? ""}
              disabled={!editor?.isNew || saving}
              onChange={(event) =>
                setEditor(
                  (current) =>
                    current && { ...current, key: event.target.value },
                )
              }
              placeholder="VARIABLE_NAME"
            />
          </label>
          <label>
            <span>{t("environments.value")}</span>
            <Input
              value={editor?.value ?? ""}
              type={!revealed && secret ? "password" : "text"}
              autoComplete="new-password"
              ref={valueInput}
              readOnly={editor?.isNew && saving}
              name="environment-variable-value"
              suffix={
                editor && secret ? (
                  <button
                    type="button"
                    className={styles.revealButton}
                    aria-label={t(
                      revealed
                        ? "environments.hideValue"
                        : "environments.showValue",
                    )}
                    onClick={() => setRevealed((value) => !value)}
                  >
                    {revealed ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                ) : undefined
              }
              onChange={(event) => {
                setEditor(
                  (current) =>
                    current && { ...current, value: event.target.value },
                );
                setSaveState("idle");
                if (editor && !editor.isNew) schedule();
              }}
              placeholder={t("environments.valuePlaceholder")}
            />
          </label>
          <div
            role="status"
            className={styles.feedback}
            data-failed={saveState === "failed"}
          >
            {hint}
            {saveState === "failed" && !saving && (
              <Button
                onClick={() => {
                  valueInput.current?.focus();
                  void flush();
                }}
              >
                {t("environments.retry")}
              </Button>
            )}
          </div>
          <p>{t("environments.applyHint")}</p>
        </div>
      </SettingsDrawer>
    </div>
  );
}

export default EnvironmentsPage;
