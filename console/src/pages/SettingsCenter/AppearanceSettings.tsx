import { useEffect, useId, useState } from "react";
import { Alert, App, Button, Checkbox, Input, Select } from "antd";
import { useTranslation } from "react-i18next";

import {
  DEFAULT_WELCOME_APPEARANCE,
  DEFAULT_WELCOME_LAYOUT,
  DEFAULT_WELCOME_BACKGROUND,
  WELCOME_BACKGROUND_STYLES,
  isWelcomeBackgroundColor,
  welcomeAppearanceApi,
  type WelcomeAppearance,
  type WelcomeBackground,
  type WelcomeBackgroundStyle,
  type WelcomeBackgroundValue,
  type WelcomeLayout,
} from "@/api/modules/welcomeAppearance";
import LocalAvatarPicker from "@/layouts/LocalAvatarPicker";
import { selectAvatarImage, useWelcomeAvatar } from "@/stores/localAvatarStore";
import { ChatWelcome } from "../Chat/components/ChatWelcome";
import { configProvider } from "../Chat/OptionsPanel/defaultConfig";
import {
  DEFAULT_WELCOME_AVATAR,
  resolveWelcomeText,
} from "../Chat/welcomeText";
import styles from "./appearanceSettings.module.less";

const defaultCustomColors = { light: "#f5ede7", dark: "#292326" } as const;
const backgroundOptions = [...WELCOME_BACKGROUND_STYLES, "custom"] as const;
const sizes = ["small", "medium", "large"] as const;
const layoutOptions = [
  { field: "avatar_size", values: sizes },
  { field: "greeting_size", values: sizes },
  { field: "alignment", values: ["center", "left"] },
  { field: "stacking", values: ["above", "beside"] },
  { field: "spacing", values: ["compact", "comfortable", "spacious"] },
] as const;

export default function AppearanceSettings() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const welcomeAvatar = useWelcomeAvatar(selectAvatarImage);
  const fieldId = useId();
  const [stored, setStored] = useState<WelcomeAppearance | null>(null);
  const [draft, setDraft] = useState(DEFAULT_WELCOME_APPEARANCE);
  const [promptLines, setPromptLines] = useState("");
  const [loadError, setLoadError] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    welcomeAppearanceApi.get(controller.signal).then(
      (appearance) => {
        if (controller.signal.aborted) return;
        setStored(appearance);
        setDraft(appearance);
        setPromptLines(appearance.prompts?.join("\n") ?? "");
      },
      () => {
        if (!controller.signal.aborted) setLoadError(true);
      },
    );
    return () => controller.abort();
  }, [loadAttempt]);

  const defaults = {
    greeting: configProvider.getGreeting(t),
    description: configProvider.getDescription(t),
  };
  const defaultPrompts = configProvider.getPrompts(t);
  const prompts = [
    ...new Set(
      promptLines
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean),
    ),
  ];
  const promptsInvalid =
    prompts.length > 6 ||
    prompts.some((prompt) => Array.from(prompt).length > 160);
  const layout = draft.layout ?? DEFAULT_WELCOME_LAYOUT;
  const customLayout = Object.keys(DEFAULT_WELCOME_LAYOUT).some((field) => {
    const key = field as keyof WelcomeLayout;
    return layout[key] !== DEFAULT_WELCOME_LAYOUT[key];
  });
  const background = draft.background ?? DEFAULT_WELCOME_BACKGROUND;
  const storedBackground = stored?.background ?? DEFAULT_WELCOME_BACKGROUND;
  const customBackground =
    background.light !== DEFAULT_WELCOME_BACKGROUND.light ||
    background.dark !== DEFAULT_WELCOME_BACKGROUND.dark;
  const draftAppearance: WelcomeAppearance = {
    greeting: draft.greeting?.trim() || null,
    description: draft.description?.trim() || null,
    prompts: prompts.length ? prompts : null,
    layout: customLayout ? layout : null,
    background: customBackground ? background : null,
  };
  const changed =
    background.light !== storedBackground.light ||
    background.dark !== storedBackground.dark ||
    draftAppearance.greeting !== stored?.greeting ||
    draftAppearance.description !== stored?.description ||
    JSON.stringify(draftAppearance.prompts) !==
      JSON.stringify(stored?.prompts ?? null) ||
    Object.keys(DEFAULT_WELCOME_LAYOUT).some((field) => {
      const key = field as keyof WelcomeLayout;
      return layout[key] !== (stored?.layout ?? DEFAULT_WELCOME_LAYOUT)[key];
    });
  const canReset =
    draft.greeting ||
    draft.description ||
    promptLines ||
    customLayout ||
    customBackground ||
    stored?.background ||
    stored?.layout ||
    stored?.greeting ||
    stored?.description ||
    stored?.prompts;

  function updateLayout<K extends keyof WelcomeLayout>(
    field: K,
    value: WelcomeLayout[K],
  ) {
    setDraft((current) => ({
      ...current,
      layout: {
        ...(current.layout ?? DEFAULT_WELCOME_LAYOUT),
        [field]: value,
      },
    }));
  }

  function updateBackground(
    mode: keyof WelcomeBackground,
    value: WelcomeBackgroundValue,
  ) {
    setDraft((current) => ({
      ...current,
      background: {
        ...(current.background ?? DEFAULT_WELCOME_BACKGROUND),
        [mode]: value,
      },
    }));
  }

  async function save(appearance: WelcomeAppearance) {
    if (saving || !stored) return;
    setSaving(true);
    try {
      const result = await welcomeAppearanceApi.put(appearance);
      setStored(result);
      setDraft(result);
      setPromptLines(result.prompts?.join("\n") ?? "");
      void message.success(t("settingsCenter.appearance.saved"));
    } catch {
      void message.error(t("settingsCenter.appearance.saveFailed"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className={styles.root}>
      <h2>{t("settingsCenter.appearance.welcomeTitle")}</h2>
      <p className={styles.hint} id={`${fieldId}-hint`}>
        {t("settingsCenter.appearance.welcomeHint")}
      </p>
      {loadError ? (
        <Alert
          type="error"
          message={t("settingsCenter.appearance.loadFailed")}
          action={
            <Button
              size="small"
              onClick={() => {
                setLoadError(false);
                setLoadAttempt((attempt) => attempt + 1);
              }}
            >
              {t("common.retry")}
            </Button>
          }
        />
      ) : !stored ? (
        <div role="status">{t("common.loading")}</div>
      ) : (
        <div className={styles.columns}>
          <form
            className={styles.form}
            aria-describedby={`${fieldId}-hint`}
            onSubmit={(event) => {
              event.preventDefault();
              if (changed && !promptsInvalid) void save(draftAppearance);
            }}
          >
            <div>
              <label htmlFor={`${fieldId}-greeting`}>
                {t("settingsCenter.appearance.greeting")}
              </label>
              <Input
                id={`${fieldId}-greeting`}
                value={draft.greeting ?? ""}
                placeholder={defaults.greeting}
                maxLength={120}
                disabled={saving}
                onChange={({ target: { value } }) =>
                  setDraft((current) => ({ ...current, greeting: value }))
                }
              />
            </div>
            <div>
              <label htmlFor={`${fieldId}-description`}>
                {t("settingsCenter.appearance.description")}
              </label>
              <Input.TextArea
                id={`${fieldId}-description`}
                value={draft.description ?? ""}
                placeholder={defaults.description}
                maxLength={400}
                rows={4}
                disabled={saving}
                onChange={({ target: { value } }) =>
                  setDraft((current) => ({ ...current, description: value }))
                }
              />
            </div>
            <div>
              <label htmlFor={`${fieldId}-prompts`}>
                {t("settingsCenter.appearance.prompts")}
              </label>
              <Input.TextArea
                id={`${fieldId}-prompts`}
                aria-describedby={`${fieldId}-prompt-limit`}
                aria-invalid={promptsInvalid}
                value={promptLines}
                placeholder={defaultPrompts
                  .map(({ value }) => value)
                  .join("\n")}
                rows={4}
                disabled={saving}
                status={promptsInvalid ? "error" : undefined}
                onChange={({ target: { value } }) => setPromptLines(value)}
              />
              <div id={`${fieldId}-prompt-limit`}>
                {t("settingsCenter.appearance.promptLimit")}
              </div>
            </div>
            <fieldset className={styles.layoutFields}>
              <legend>{t("settingsCenter.appearance.layoutTitle")}</legend>
              <Checkbox
                checked={layout.show_avatar}
                disabled={saving}
                onChange={({ target }) =>
                  updateLayout("show_avatar", target.checked)
                }
              >
                {t("settingsCenter.appearance.showAvatar")}
              </Checkbox>
              <LocalAvatarPicker
                welcome
                disabled={saving || !layout.show_avatar}
              />
              {layoutOptions.map(({ field, values }) => (
                <div key={field}>
                  <label htmlFor={`${fieldId}-${field}`}>
                    {t(`settingsCenter.appearance.layoutFields.${field}`)}
                  </label>
                  <Select
                    id={`${fieldId}-${field}`}
                    value={layout[field]}
                    disabled={
                      saving ||
                      (!layout.show_avatar &&
                        (field === "avatar_size" || field === "stacking"))
                    }
                    options={values.map((value) => ({
                      value,
                      label: t(
                        `settingsCenter.appearance.layoutOptions.${value}`,
                      ),
                    }))}
                    onChange={(value) => updateLayout(field, value)}
                  />
                </div>
              ))}
            </fieldset>
            <fieldset className={styles.layoutFields}>
              <legend>{t("settingsCenter.appearance.backgroundTitle")}</legend>
              {(["light", "dark"] as const).map((mode) => {
                const selected = background[mode];
                const custom = isWelcomeBackgroundColor(selected);
                const inputId = `${fieldId}-background-${mode}`;
                return (
                  <div key={mode}>
                    <label htmlFor={inputId}>
                      {t(`settingsCenter.appearance.backgroundModes.${mode}`)}
                    </label>
                    <Select<WelcomeBackgroundStyle | "custom">
                      id={inputId}
                      value={custom ? "custom" : selected}
                      disabled={saving}
                      options={backgroundOptions.map((value) => ({
                        value,
                        label: t(
                          `settingsCenter.appearance.backgroundStyles.${value}`,
                        ),
                      }))}
                      onChange={(value) =>
                        updateBackground(
                          mode,
                          value === "custom"
                            ? defaultCustomColors[mode]
                            : value,
                        )
                      }
                    />
                    {custom && (
                      <div className={styles.backgroundColor}>
                        <label htmlFor={`${inputId}-color`}>
                          {t(
                            `settingsCenter.appearance.backgroundColors.${mode}`,
                          )}
                        </label>
                        <input
                          id={`${inputId}-color`}
                          type="color"
                          disabled={saving}
                          value={selected}
                          onChange={(event) => {
                            const color = event.currentTarget.value;
                            if (isWelcomeBackgroundColor(color)) {
                              updateBackground(mode, color);
                            }
                          }}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </fieldset>
            <div className={styles.actions}>
              <Button
                type="primary"
                htmlType="submit"
                disabled={!changed || promptsInvalid}
                loading={saving}
              >
                {t("common.save")}
              </Button>
              <Button
                disabled={saving || !canReset}
                onClick={() => void save(DEFAULT_WELCOME_APPEARANCE)}
              >
                {t("settingsCenter.appearance.reset")}
              </Button>
            </div>
          </form>
          <div>
            <div className={styles.previewLabel}>
              {t("settingsCenter.appearance.preview")}
            </div>
            <div className={styles.preview}>
              <ChatWelcome
                {...resolveWelcomeText(defaults, draftAppearance)}
                avatar={welcomeAvatar ?? DEFAULT_WELCOME_AVATAR}
                prompts={draftAppearance.prompts ?? defaultPrompts}
                layout={layout}
                background={draftAppearance.background}
              />
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
