import { useAutoSave } from "@/hooks/useAutoSave";
import {
  App,
  Button,
  ColorPicker,
  Grid,
  Segmented,
  Select,
  Switch,
} from "antd";
import {
  ALargeSmall,
  BrainCircuit,
  Expand,
  Languages,
  MessageSquareText,
  Monitor,
  Palette,
  Wrench,
  Sun,
  Moon,
  Check,
  SunMoon,
  Pencil,
} from "lucide-react";
import {
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";

import { LANGUAGE_LIST } from "@/constants/languageList";
import { useTheme, type ThemeMode } from "@/contexts/ThemeContext";
import { useIsMobile } from "@/hooks/useIsMobile";
import type { ThemeConfig } from "@/api/modules/theme";
import { isTauriRuntime } from "@/tauri/backendRuntime";
import {
  clearRememberedCloseAction,
  getRememberedCloseAction,
  setRememberedCloseAction,
  type CloseAction,
} from "@/tauri/closeWindowPreference";
import { applyLanguagePreference } from "@/utils/languagePreference";
import { getOsRootHref } from "@/utils/navigationMode";
import {
  getChatWideModePreference,
  setChatWideModePreference,
} from "@/utils/chatLayoutPreference";
import {
  getUiFontSize,
  setUiFontSize,
  subscribeUiFontSize,
  UI_FONT_SIZE_MAX,
  UI_FONT_SIZE_MIN,
} from "@/utils/uiFontSizePreference";
import {
  getAssistantMessageDisplayPreference,
  getShowThinkingPreference,
  getToolDisplayPreference,
  setAssistantMessageDisplayPreference,
  setShowThinkingPreference,
  setToolDisplayPreference,
  type AssistantMessageDisplayPreference,
  type ToolDisplayPreference,
} from "@/utils/chatDisplayPreference";
import {
  applyThemePreset,
  DEFAULT_THEME_PRESET,
  getThemePresetId,
  THEME_PRESETS,
  type ThemePreset,
} from "./themePresets";
import { SettingsField } from "@/components/interaction/SettingsField";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import NavigationSettings from "./NavigationSettings";
import baseStyles from "./index.module.less";
import polish from "./GeneralSettings.module.less";
import { LayoutGroup, motion, useReducedMotion } from "motion/react";
import { InteractiveCard } from "@/components/interaction/InteractiveCard";
import { RunningGlow } from "@/components/interaction/RunningGlow";
import { Cascade } from "@/components/interaction/Cascade";
import { SharedModal } from "@/components/interaction/SharedModal";
import BottomSheet from "@/components/interaction/BottomSheet";
import NotificationSettings from "@/notifications/NotificationSettings";

const styles = { ...baseStyles, ...polish };

type CloseBehavior = "ask" | CloseAction;
type ContentWidth = "standard" | "wide";

const LANGUAGES = LANGUAGE_LIST.map(({ key, label }) => ({
  value: key,
  label,
}));

function ThemePresetLabel({ preset }: { preset: ThemePreset }) {
  const { isDark } = useTheme();

  return (
    <span className={styles.themePresetOption}>
      <span
        aria-hidden="true"
        className={styles.themePresetSwatch}
        style={{
          background: isDark
            ? preset.theme.dark?.surface ?? "#1f1f1f"
            : "#ffffff",
          color: isDark
            ? preset.theme.dark?.accent ?? preset.theme.accent
            : preset.theme.accent,
        }}
      >
        Aa
      </span>
      <span>{preset.name}</span>
    </span>
  );
}

export default function GeneralSettings() {
  const { t, i18n } = useTranslation();
  const location = useLocation();
  useEffect(() => {
    if (new URLSearchParams(location.search).get("section") === "notifications")
      document
        .getElementById("notifications")
        ?.scrollIntoView?.({ block: "start" });
  }, [location.search]);
  const {
    themeMode,
    setThemeMode,
    userTheme,
    previewTheme,
    setThemePreview,
    saveUserTheme,
    resetUserTheme,
  } = useTheme();
  const { message } = App.useApp();
  const [editorOpen, setEditorOpen] = useState(false);
  const screens = Grid.useBreakpoint();
  const viewportIsMobile = useIsMobile();
  const mobile =
    screens.md === false || (screens.md === undefined && viewportIsMobile);
  const surfaceId = useId();
  const themeButtonId = useId();
  const languageLabelId = useId();
  const reduced = useReducedMotion();
  const closeEditor = () => {
    void flushTheme();
    setEditorOpen(false);
  };
  const [draftTheme, setDraftTheme] = useState<ThemeConfig>(previewTheme);
  const [savingTheme, setSavingTheme] = useState(false);
  const [wideMode, setWideMode] = useState(getChatWideModePreference);
  const [toolDisplayMode, setToolDisplayMode] = useState(
    getToolDisplayPreference,
  );
  const [assistantDisplayMode, setAssistantDisplayMode] = useState(
    getAssistantMessageDisplayPreference,
  );
  const [showThinking, setShowThinking] = useState(getShowThinkingPreference);
  const uiFontSize = useSyncExternalStore(subscribeUiFontSize, getUiFontSize);
  const rawLanguage = i18n.resolvedLanguage || i18n.language || "en";
  const currentLanguage = LANGUAGES.some(
    (language) => language.value === rawLanguage,
  )
    ? rawLanguage
    : rawLanguage.split("-")[0];
  const [closeBehavior, setCloseBehavior] = useState<CloseBehavior>("ask");
  useEffect(() => {
    if (!isTauriRuntime()) return;
    let disposed = false;
    void getRememberedCloseAction()
      .then((action) => {
        if (!disposed) setCloseBehavior(action ?? "ask");
      })
      .catch(() => undefined);
    return () => {
      disposed = true;
    };
  }, []);

  useEffect(() => {
    setDraftTheme(previewTheme);
  }, [previewTheme]);

  const [themeStatus, setThemeStatus] = useState<
    "idle" | "saving" | "saved" | "failed"
  >("idle");
  const currentEdit = useRef<ThemeConfig>();
  const { schedule: scheduleTheme, flush: flushTheme } = useAutoSave(
    async () => {
      const current = () => currentEdit.current === draftTheme;
      if (current()) setThemeStatus("saving");
      try {
        await saveUserTheme(draftTheme);
        if (current()) setThemeStatus("saved");
      } catch (error) {
        if (current()) setThemeStatus("failed");
        throw error;
      }
    },
  );

  const previewAndSave = (next: ThemeConfig) => {
    currentEdit.current = next;
    setThemeStatus("saving");
    setDraftTheme(next);
    setThemePreview(next);
    scheduleTheme();
  };

  const updateDraftTheme = (patch: Partial<ThemeConfig>) =>
    previewAndSave({ ...draftTheme, ...patch });

  const updateDarkTheme = (patch: NonNullable<ThemeConfig["dark"]>) => {
    updateDraftTheme({ dark: { ...draftTheme.dark, ...patch } });
  };

  const selectThemePreset = (presetId: string) =>
    previewAndSave(applyThemePreset(draftTheme, presetId));

  const resetTheme = async () => {
    if (!(await flushTheme())) return;
    setSavingTheme(true);
    try {
      await resetUserTheme();
      setDraftTheme({});
      setThemeStatus("idle");
      message.success(t("settingsCenter.themeReset", "Theme reset"));
    } catch {
      setThemePreview(userTheme);
      setDraftTheme(userTheme);
      message.error(
        t("settingsCenter.themeSaveFailed", "Failed to save theme"),
      );
    } finally {
      setSavingTheme(false);
    }
  };

  const changeLanguage = (language: string) => {
    applyLanguagePreference(i18n, language, {
      onPersistError: () => message.error(t("agentConfig.languageSaveFailed")),
    });
  };

  const changeCloseBehavior = async (value: CloseBehavior) => {
    try {
      if (value === "ask") await clearRememberedCloseAction();
      else await setRememberedCloseAction(value);
      setCloseBehavior(value);
    } catch (error) {
      message.error(String(error));
    }
  };

  const changeContentWidth = (width: ContentWidth) => {
    const enabled = width === "wide";
    setChatWideModePreference(enabled);
    setWideMode(enabled);
  };

  const changeToolDisplayMode = (mode: ToolDisplayPreference) => {
    setToolDisplayPreference(mode);
    setToolDisplayMode(mode);
  };

  const changeAssistantDisplayMode = (
    mode: AssistantMessageDisplayPreference,
  ) => {
    setAssistantMessageDisplayPreference(mode);
    setAssistantDisplayMode(mode);
  };

  const changeShowThinking = (show: boolean) => {
    setShowThinkingPreference(show);
    setShowThinking(show);
  };

  const changeUiFontSize = (value: number | null) => {
    if (value === null) return;
    setUiFontSize(value);
  };

  const presetId = getThemePresetId(draftTheme);
  const currentPreset = THEME_PRESETS.find((preset) => preset.id === presetId);
  const themeEditor = (
    <div className={styles.themeEditor}>
      <div className={styles.themeStatus} role="status">
        {themeStatus === "saving"
          ? t("common.saving")
          : themeStatus === "saved"
          ? t("settingsCenter.themeSaved")
          : themeStatus === "failed"
          ? t("settingsCenter.themeSaveFailed")
          : t("settingsCenter.themeLiveHint")}
      </div>
      <div className={styles.themeFields}>
        <label
          data-settings-target="settingsCenter.themePalette"
          className={`${styles.themeField} ${styles.themePresetField}`}
        >
          <span>{t("settingsCenter.themePalette", "Theme palette")}</span>
          <Select
            aria-label={t("settingsCenter.themePalette", "Theme palette")}
            getPopupContainer={(trigger) => trigger.parentElement!}
            value={presetId}
            placeholder={t("settingsCenter.customTheme", "Custom theme")}
            options={THEME_PRESETS.map((preset) => ({
              value: preset.id,
              label: <ThemePresetLabel preset={preset} />,
            }))}
            onChange={selectThemePreset}
          />
        </label>
        <Button
          className={styles.themeReset}
          onClick={() => void resetTheme()}
          disabled={savingTheme}
        >
          {t("common.reset", "Reset")}
        </Button>
        <label
          data-settings-target="settingsCenter.accentColor"
          className={styles.themeField}
        >
          <span>{t("settingsCenter.accentColor", "Accent color")}</span>
          <ColorPicker
            getPopupContainer={(trigger) => trigger.parentElement!}
            value={draftTheme.accent ?? DEFAULT_THEME_PRESET.theme.accent}
            showText
            onChange={(_, hex) => updateDraftTheme({ accent: hex })}
          />
        </label>
        <label
          data-settings-target="settingsCenter.accentHover"
          className={styles.themeField}
        >
          <span>{t("settingsCenter.accentHover", "Accent hover")}</span>
          <ColorPicker
            getPopupContainer={(trigger) => trigger.parentElement!}
            value={
              draftTheme.accent_hover ?? DEFAULT_THEME_PRESET.theme.accent_hover
            }
            showText
            onChange={(_, hex) => updateDraftTheme({ accent_hover: hex })}
          />
        </label>
        <label
          data-settings-target="settingsCenter.accentBackground"
          className={styles.themeField}
        >
          <span>
            {t("settingsCenter.accentBackground", "Accent background")}
          </span>
          <ColorPicker
            getPopupContainer={(trigger) => trigger.parentElement!}
            value={draftTheme.accent_bg ?? DEFAULT_THEME_PRESET.theme.accent_bg}
            showText={(color) => {
              const { r, g, b, a } = color.toRgb();
              const hex = [r, g, b]
                .map((channel) => channel.toString(16).padStart(2, "0"))
                .join("")
                .toUpperCase();
              return `#${hex} · ${Math.round(a * 100)}%`;
            }}
            allowClear
            onClear={() => updateDraftTheme({ accent_bg: undefined })}
            onChange={(color) => {
              if (!color.cleared)
                updateDraftTheme({ accent_bg: color.toRgbString() });
            }}
          />
        </label>
        <label
          data-settings-target="settingsCenter.cornerRadius"
          className={styles.themeField}
        >
          <span>{t("settingsCenter.cornerRadius", "Corner radius")}</span>
          <NumberStepper
            rootClassName={styles.fontSizeInput}
            aria-label={t("settingsCenter.cornerRadius", "Corner radius")}
            min={0}
            max={20}
            step={1}
            precision={0}
            suffix="px"
            value={Number.parseFloat(draftTheme.radius ?? "8")}
            onChange={(value) => {
              if (typeof value === "number") {
                updateDraftTheme({ radius: `${value}px` });
              }
            }}
            style={{ width: "100%" }}
          />
        </label>
        <label
          data-settings-target="settingsCenter.darkAccentColor"
          className={styles.themeField}
        >
          <span>{t("settingsCenter.darkAccentColor", "Dark accent")}</span>
          <ColorPicker
            getPopupContainer={(trigger) => trigger.parentElement!}
            value={
              draftTheme.dark?.accent ?? DEFAULT_THEME_PRESET.theme.dark?.accent
            }
            showText
            onChange={(_, hex) => updateDarkTheme({ accent: hex })}
          />
        </label>
        <label
          data-settings-target="settingsCenter.darkSurface"
          className={styles.themeField}
        >
          <span>{t("settingsCenter.darkSurface", "Dark surface")}</span>
          <ColorPicker
            getPopupContainer={(trigger) => trigger.parentElement!}
            value={
              draftTheme.dark?.surface ??
              DEFAULT_THEME_PRESET.theme.dark?.surface
            }
            showText
            allowClear
            onClear={() => updateDarkTheme({ surface: undefined })}
            onChange={(color) => {
              if (!color.cleared)
                updateDarkTheme({ surface: color.toHexString() });
            }}
          />
        </label>
      </div>
    </div>
  );

  return (
    <LayoutGroup id={surfaceId}>
      <div data-settings-frame="" className={styles.preferencePage}>
        <div className={styles.pageTitle}>
          <h2>{t("settingsCenter.pages.general", "General")}</h2>
        </div>

        <section className={styles.settingsSection}>
          <Cascade>
            <h3 className={styles.sectionTitle}>
              {t(
                "settingsCenter.appearanceAndLanguage",
                "Appearance & language",
              )}
            </h3>
            <div className={styles.settingsCard}>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <Languages size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong id={languageLabelId}>
                    {t("sidebar.settings.language")}
                  </strong>
                  <small>
                    {t(
                      "settingsCenter.languageHint",
                      "Changes the interface language on this device.",
                    )}
                  </small>
                </span>
                <Select
                  className={styles.settingControl}
                  aria-labelledby={languageLabelId}
                  popupMatchSelectWidth={false}
                  placement="bottomRight"
                  value={currentLanguage}
                  options={LANGUAGES}
                  onChange={changeLanguage}
                />
              </div>

              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <SunMoon size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong>{t("sidebar.settings.theme")}</strong>
                </span>
                <div className={styles.themeOptions}>
                  <div
                    className={styles.appearanceChoices}
                    role="group"
                    aria-label={t("sidebar.settings.theme")}
                  >
                    {(["light", "dark", "system"] as ThemeMode[]).map(
                      (mode) => {
                        const Icon =
                          mode === "light"
                            ? Sun
                            : mode === "dark"
                            ? Moon
                            : Monitor;
                        return (
                          <InteractiveCard key={mode} tilt={0}>
                            <button
                              className={styles.appearanceChoice}
                              data-mode={mode}
                              data-press
                              aria-pressed={themeMode === mode}
                              onClick={() => setThemeMode(mode)}
                            >
                              <span
                                className={styles.miniWindow}
                                aria-hidden="true"
                              >
                                <span className={styles.miniSidebar}>
                                  <i />
                                  <i />
                                  <i />
                                </span>
                                <span className={styles.miniChat}>
                                  <i />
                                  <i />
                                  <i />
                                </span>
                              </span>
                              <span className={styles.modeLabel}>
                                <Icon size={16} />
                                {t(`theme.${mode}`)}
                                {themeMode === mode && <Check size={14} />}
                              </span>
                              <RunningGlow active={themeMode === mode} />
                            </button>
                          </InteractiveCard>
                        );
                      },
                    )}
                  </div>
                </div>
              </div>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <Palette size={18} />
                </span>
                <SettingsField
                  className={styles.customField}
                  htmlFor={themeButtonId}
                  label={
                    <span className={styles.settingCopy}>
                      <strong>{t("settingsCenter.customTheme")}</strong>
                      <small>{t("settingsCenter.customThemeHint")}</small>
                    </span>
                  }
                >
                  <motion.button
                    id={themeButtonId}
                    type="button"
                    data-settings-open="theme"
                    aria-label={`${t("common.edit")} ${t(
                      "settingsCenter.customTheme",
                    )}`}
                    aria-description={currentPreset?.name}
                    className={styles.customButton}
                    whileTap={reduced ? undefined : { scale: 0.96 }}
                    transition={{
                      type: "spring",
                      stiffness: 420,
                      damping: 28,
                    }}
                    layoutId={reduced || mobile ? undefined : surfaceId}
                    onClick={() => setEditorOpen(true)}
                    aria-haspopup="dialog"
                    aria-expanded={editorOpen}
                  >
                    <span aria-hidden="true" className={styles.activeColor} />
                    {currentPreset && <span>{currentPreset.name}</span>}
                    <Pencil size={14} aria-hidden="true" />
                    {t("common.edit")}
                  </motion.button>
                </SettingsField>
              </div>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <ALargeSmall size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong id="settingsUiFontSizeLabel">
                    {t("settingsCenter.uiFontSize", "Console font size")}
                  </strong>
                  <small>
                    {t(
                      "settingsCenter.uiFontSizeHint",
                      "Set the base font size for the console and login pages.",
                    )}
                  </small>
                </span>
                <div className={styles.fontSizeControl}>
                  <NumberStepper
                    rootClassName={styles.fontSizeInput}
                    min={UI_FONT_SIZE_MIN}
                    max={UI_FONT_SIZE_MAX}
                    step={1}
                    suffix="px"
                    value={uiFontSize}
                    onChange={changeUiFontSize}
                    aria-labelledby="settingsUiFontSizeLabel"
                  />
                </div>
              </div>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <Monitor size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong>{t("sidebar.settings.desktopMode")}</strong>
                  <small>
                    {t(
                      "settingsCenter.desktopModeHint",
                      "Open the multi-window desktop workspace.",
                    )}
                  </small>
                </span>
                <Button
                  onClick={() =>
                    window.location.assign(
                      getOsRootHref(window.location.pathname),
                    )
                  }
                >
                  {t("settingsCenter.open", "Open")}
                </Button>
              </div>
            </div>
          </Cascade>
        </section>

        <NotificationSettings />

        <section className={styles.settingsSection} data-setting-block>
          <NavigationSettings />
        </section>

        <section className={styles.settingsSection}>
          <Cascade index={1}>
            <h3 className={styles.sectionTitle}>
              {t("settingsCenter.chatDisplay", "Message display")}
            </h3>
            <div className={styles.settingsCard}>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <Expand size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong>
                    {t("settingsCenter.contentWidth", "Message width")}
                  </strong>
                  <small>
                    {t(
                      "settingsCenter.contentWidthHint",
                      "Choose the standard or wide conversation width.",
                    )}
                  </small>
                </span>
                <Segmented<ContentWidth>
                  className={styles.segmentedControl}
                  vertical={mobile}
                  aria-label={t("settingsCenter.contentWidth", "Message width")}
                  value={wideMode ? "wide" : "standard"}
                  options={[
                    {
                      value: "standard",
                      label: t(
                        "settingsCenter.contentWidthStandard",
                        "Standard",
                      ),
                    },
                    {
                      value: "wide",
                      label: t("settingsCenter.contentWidthWide", "Wide"),
                    },
                  ]}
                  onChange={changeContentWidth}
                />
              </div>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <MessageSquareText size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong>
                    {t(
                      "settingsCenter.assistantDisplay",
                      "Assistant message collapse",
                    )}
                  </strong>
                  <small>
                    {t(
                      "settingsCenter.assistantDisplayHint",
                      "Control how intermediate text, reasoning and tools collapse.",
                    )}
                  </small>
                </span>
                <Segmented<AssistantMessageDisplayPreference>
                  aria-label={t("settingsCenter.assistantDisplay")}
                  className={styles.messageDisplayControl}
                  vertical={mobile}
                  value={assistantDisplayMode}
                  options={[
                    {
                      value: "expanded",
                      label: t("settingsCenter.displayExpanded", "Expanded"),
                    },
                    {
                      value: "process-collapsed",
                      label: t(
                        "settingsCenter.displayProcessCollapsed",
                        "Collapse process",
                      ),
                    },
                    {
                      value: "result-collapsed",
                      label: t(
                        "settingsCenter.displayResultCollapsed",
                        "Collapse results",
                      ),
                    },
                  ]}
                  onChange={changeAssistantDisplayMode}
                />
              </div>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <BrainCircuit size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong>
                    {t("settingsCenter.thinkingDisplay", "Show thinking")}
                  </strong>
                  <small>
                    {t(
                      "settingsCenter.thinkingDisplayHint",
                      "Show model reasoning in conversations without changing model behavior.",
                    )}
                  </small>
                </span>
                <Switch
                  aria-label={t(
                    "settingsCenter.thinkingDisplay",
                    "Show thinking",
                  )}
                  checked={showThinking}
                  onChange={changeShowThinking}
                />
              </div>
              <div className={styles.settingRow} data-setting-block>
                <span className={styles.settingIcon}>
                  <Wrench size={18} />
                </span>
                <span className={styles.settingCopy}>
                  <strong>
                    {t("settingsCenter.toolDisplay", "Tool display")}
                  </strong>
                  <small>
                    {t(
                      "settingsCenter.toolDisplayHint",
                      "Choose what appears after opening a tool card.",
                    )}
                  </small>
                </span>
                <Segmented<ToolDisplayPreference>
                  aria-label={t("settingsCenter.toolDisplay")}
                  className={styles.segmentedControl}
                  vertical={mobile}
                  value={toolDisplayMode}
                  options={[
                    {
                      value: "current",
                      label: t(
                        "settingsCenter.toolDisplayCurrent",
                        "Card view",
                      ),
                    },
                    {
                      value: "raw-input-output",
                      label: t(
                        "settingsCenter.toolDisplayRaw",
                        "Raw parameters",
                      ),
                    },
                  ]}
                  onChange={changeToolDisplayMode}
                />
              </div>
            </div>
          </Cascade>
        </section>

        {isTauriRuntime() && (
          <section className={styles.settingsSection}>
            <Cascade index={2}>
              <h3 className={styles.sectionTitle}>
                {t("settingsCenter.desktopApplication", "Desktop app")}
              </h3>
              <div className={styles.settingsCard}>
                <div className={styles.settingRow} data-setting-block>
                  <span className={styles.settingIcon}>
                    <Monitor size={18} />
                  </span>
                  <span className={styles.settingCopy}>
                    <strong>{t("desktop.closeWindow.preference")}</strong>
                    <small>
                      {t(
                        "settingsCenter.closeBehaviorHint",
                        "Choose what happens when the desktop window closes.",
                      )}
                    </small>
                  </span>
                  <Select<CloseBehavior>
                    aria-label={t("desktop.closeWindow.preference")}
                    className={styles.settingControl}
                    value={closeBehavior}
                    onChange={changeCloseBehavior}
                    options={[
                      {
                        value: "ask",
                        label: t("desktop.closeWindow.askEveryTime"),
                      },
                      {
                        value: "minimize-to-tray",
                        label: t("desktop.closeWindow.keepRunning"),
                      },
                      {
                        value: "stop-service",
                        label: t("desktop.closeWindow.stopService"),
                      },
                    ]}
                  />
                </div>
              </div>
            </Cascade>
          </section>
        )}
      </div>
      {mobile ? (
        <BottomSheet
          open={editorOpen}
          onOpenChange={(open) => {
            if (!open) closeEditor();
          }}
          title={t("settingsCenter.customTheme", "Custom theme")}
          tall
        >
          {themeEditor}
        </BottomSheet>
      ) : (
        <SharedModal
          open={editorOpen}
          onCancel={closeEditor}
          surfaceId={surfaceId}
          title={t("settingsCenter.customTheme", "Custom theme")}
          footer={null}
          width={640}
          centered
          maskClosable={!savingTheme}
          closable={!savingTheme}
        >
          {themeEditor}
        </SharedModal>
      )}
    </LayoutGroup>
  );
}
