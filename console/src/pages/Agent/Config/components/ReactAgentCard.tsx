import { CopyableValue } from "@/components/interaction/CopyableValue";
import { RuntimeSettingRow } from "./RuntimeSettingRow";
import { SettingsField } from "@/components/interaction/SettingsField";
import { NumberSlider } from "@/components/interaction/NumberSlider";
import { Collapse } from "antd";
import { Button, Form, Input, Select, Switch } from "@agentscope-ai/design";
import { ChevronRight, FolderOpen, LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useState, type TransitionEvent } from "react";
import { useTranslation } from "react-i18next";
import { codingModeApi } from "../../../../api/modules/codingMode";
import { projectDirectoryApi } from "../../../../api/modules/projectDirectory";
import ProjectSelectModal from "../../../../components/ProjectSelectModal";
import TimezoneAtlas from "./TimezoneAtlas";
import { AgentModelCard } from "./AgentModelCard";
import { useMemoryBackends } from "../../../../plugins/memoryBackends";
import { useAgentStore } from "../../../../stores/agentStore";
import {
  useCodingMode,
  useCodingModeStore,
} from "../../../../stores/codingModeStore";
import { useProjectDirectoryStore } from "../../../../stores/projectDirectoryStore";
import styles from "../index.module.less";

const LANGUAGE_OPTIONS = [
  { value: "zh", label: "中文" },
  { value: "en", label: "English" },
  { value: "id", label: "Bahasa Indonesia" },
  { value: "ru", label: "Русский" },
];

interface ReactAgentCardProps {
  language: string;
  savingLang: boolean;
  onLanguageChange: (value: string) => void;
  timezone: string;
  savingTimezone: boolean;
  onTimezoneChange: (value: string) => void;
}

function ProjectDirectorySetting() {
  const { t } = useTranslation();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const setProjectDir = useProjectDirectoryStore(
    (state) => state.setProjectDir,
  );
  const [projectDirs, setProjectDirs] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const primaryDir = projectDirs[0] ?? "";
  const primaryName =
    primaryDir
      .replace(/[\\/]+$/, "")
      .split(/[\\/]/)
      .pop() || primaryDir;
  const extraDirCount = Math.max(0, projectDirs.length - 1);

  const refresh = useCallback(async () => {
    setLoading(true);
    setFailed(false);
    try {
      const defaults = await projectDirectoryApi.getDirs();
      const dirs = defaults.project_dirs.length
        ? defaults.project_dirs.map((entry) => entry.path)
        : [defaults.workspace_dir];
      setProjectDirs(dirs);
      setProjectDir(
        selectedAgent,
        defaults.source === "workspace_fallback"
          ? null
          : defaults.project_dirs[0]?.path ?? null,
      );
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, [selectedAgent, setProjectDir]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const directoryButton = (
    <button
      title={primaryDir || undefined}
      type="button"
      className={styles.directoryButton}
      data-runtime-primary=""
      aria-label={t("agentConfig.changeProjectDirectory")}
      onClick={() => setModalOpen(true)}
    >
      <FolderOpen size={16} aria-hidden />
      <span>{primaryName || t("agentConfig.changeProjectDirectory")}</span>
      {extraDirCount > 0 && (
        <small title={t("projectDirectory.countTitle")}>+{extraDirCount}</small>
      )}
      <ChevronRight size={15} aria-hidden />
    </button>
  );
  return (
    <>
      <RuntimeSettingRow
        title={t("agentConfig.projectDirectoryTitle")}
        help={t("agentConfig.projectDirectoryDescription")}
        description={
          failed ? (
            <span role="alert">{t("agentConfig.loadFailed")}</span>
          ) : null
        }
      >
        <div className={styles.directoryActions} aria-busy={loading}>
          {loading ? (
            <LoaderCircle className={styles.spin} size={16} />
          ) : (
            <>
              {failed && <Button onClick={refresh}>{t("common.retry")}</Button>}
              {primaryDir && !failed ? (
                <CopyableValue value={primaryDir} label={t("agent.workspace")}>
                  {directoryButton}
                </CopyableValue>
              ) : (
                directoryButton
              )}
            </>
          )}
        </div>
      </RuntimeSettingRow>
      <ProjectSelectModal
        agentId={selectedAgent}
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        onConfirm={() => {
          setModalOpen(false);
          void refresh();
        }}
      />
    </>
  );
}

function CodeModeSetting() {
  const { t } = useTranslation();
  const { codingMode } = useCodingMode();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const setCodingMode = useCodingModeStore((state) => state.setCodingMode);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const mode = await codingModeApi.get();
      setCodingMode(selectedAgent, mode.enabled);
    } catch {
      setError(t("codingMode.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [selectedAgent, setCodingMode, t]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const update = async (enabled: boolean) => {
    setError("");
    setSaving(true);
    try {
      const result = await codingModeApi.toggle(enabled);
      setCodingMode(selectedAgent, result.enabled);
    } catch {
      setError(t("codingMode.updateFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <RuntimeSettingRow
      title={t("codingMode.title")}
      help={t("codingMode.toolPresentationHelp")}
      description={error && <span role="alert">{error}</span>}
    >
      <Switch
        aria-label={t("codingMode.title")}
        disabled={loading || saving}
        loading={loading || saving}
        checked={codingMode}
        onChange={(enabled) => void update(enabled)}
      />
    </RuntimeSettingRow>
  );
}

// Search can center the row before Collapse has its final height. Repeat
// that same alignment after layout, only while the original editor owns focus.
function alignAdvancedSearchResult(event: TransitionEvent<HTMLElement>) {
  const panel = event.target;
  if (
    event.propertyName !== "height" ||
    !(panel instanceof HTMLElement) ||
    !panel.closest("[data-runtime-advanced]") ||
    !panel.matches(
      ".ant-collapse-content-active, .qwenpaw-collapse-content-active",
    )
  )
    return;

  const editor = document.activeElement;
  const row = editor?.closest<HTMLElement>('[data-search-highlight="true"]');
  if (!row || !panel.contains(row)) return;

  requestAnimationFrame(() => {
    if (
      document.activeElement === editor &&
      row.dataset.searchHighlight === "true" &&
      panel.contains(row)
    ) {
      row.scrollIntoView({ block: "center", behavior: "instant" });
    }
  });
}

export function ReactAgentCard({
  language,
  savingLang,
  onLanguageChange,
  timezone,
  onTimezoneChange,
}: ReactAgentCardProps) {
  const memoryBackends = useMemoryBackends();
  const selectedMemoryBackend =
    Form.useWatch("memory_manager_backend") || "remelight";
  const memoryBackendOptions = memoryBackends.map((backend) => ({
    value: backend.id,
    label:
      backend.available === false
        ? `${backend.label} (unavailable)`
        : backend.label,
    disabled: backend.available === false,
  }));
  if (!memoryBackends.some((backend) => backend.id === selectedMemoryBackend)) {
    memoryBackendOptions.push({
      value: selectedMemoryBackend,
      label: `${selectedMemoryBackend} (plugin unavailable)`,
      disabled: true,
    });
  }
  const { t } = useTranslation();

  return (
    <div className={styles.workspace}>
      <section>
        <h2>{t("runtimeDesign.basics")}</h2>
        <div className={styles.workspaceGroup}>
          <RuntimeSettingRow
            title={t("agentConfig.language")}
            description={t("runtimeDesign.languageImpact")}
          >
            <Select
              aria-label={t("agentConfig.language")}
              variant="borderless"
              popupMatchSelectWidth={false}
              value={language}
              options={LANGUAGE_OPTIONS}
              onChange={onLanguageChange}
              loading={savingLang}
              disabled={savingLang}
            />
          </RuntimeSettingRow>
          <RuntimeSettingRow
            title={t("agentConfig.timezone")}
            description={t("runtimeDesign.zoneScope")}
          >
            <TimezoneAtlas value={timezone} onChange={onTimezoneChange} />
          </RuntimeSettingRow>
          <ProjectDirectorySetting />
        </div>
      </section>
      <AgentModelCard />
      <section onTransitionEnd={alignAdvancedSearchResult}>
        <h2>{t("runtimeDesign.sessions")}</h2>
        <div className={`${styles.workspaceGroup} ${styles.runtimeRows}`}>
          <CodeModeSetting />
          <RuntimeSettingRow
            title={t("agentConfig.autoGenerateSessionTitle")}
            help={t("agentConfig.autoGenerateSessionTitleTooltip")}
          >
            <Form.Item
              noStyle
              name={["auto_title_config", "enabled"]}
              valuePropName="checked"
            >
              <Switch aria-label={t("agentConfig.autoGenerateSessionTitle")} />
            </Form.Item>
          </RuntimeSettingRow>
          <Collapse
            data-runtime-advanced=""
            className={styles.workspaceAdvanced}
            expandIconPosition="start"
            ghost
            items={[
              {
                key: "runtime",
                label: t("agentConfig.advancedRuntime", "Advanced runtime"),
                forceRender: true,
                children: (
                  <>
                    <SettingsField
                      label={
                        <span>{t("agentConfig.shellCommandTimeout")}</span>
                      }
                      name="shell_command_timeout"
                      rules={[
                        {
                          required: true,
                          message: t("agentConfig.shellCommandTimeoutRequired"),
                        },
                        {
                          type: "number",
                          min: 1,
                          message: t("agentConfig.shellCommandTimeoutMin"),
                        },
                      ]}
                    >
                      <NumberSlider
                        stepper={{
                          id: "shell_command_timeout",
                          sliderOnlyMax: true,
                          suffix: t("runtimeDesign.shortSeconds"),
                        }}
                        min={1}
                        max={600}
                        step={1}
                        label={t("agentConfig.shellCommandTimeout")}
                      />
                    </SettingsField>
                    <SettingsField
                      label={t("agentConfig.shellCommandExecutable")}
                      name="shell_command_executable"
                      tooltip={t("agentConfig.shellCommandExecutableTooltip")}
                    >
                      <Input
                        className={styles.runtimeTextField}
                        style={{ width: "100%" }}
                        placeholder={t(
                          "agentConfig.shellCommandExecutablePlaceholder",
                        )}
                        allowClear
                      />
                    </SettingsField>

                    <SettingsField
                      label={
                        <span className={styles.editorTitle}>
                          <span>{t("agentConfig.memoryManagerBackend")}</span>
                          <small>
                            {t(
                              "agentConfig.memoryManagerBackendRestartWarning",
                            )}
                          </small>
                        </span>
                      }
                      name="memory_manager_backend"
                    >
                      <Select
                        className={styles.runtimeTextField}
                        options={memoryBackendOptions}
                        style={{ width: "100%" }}
                      />
                    </SettingsField>
                  </>
                ),
              },
            ]}
          />
        </div>
      </section>
    </div>
  );
}
