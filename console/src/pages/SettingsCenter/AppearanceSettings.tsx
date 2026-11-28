import { useEffect, useId, useState } from "react";
import { Alert, App, Button, Input } from "antd";
import { useTranslation } from "react-i18next";

import {
  DEFAULT_WELCOME_APPEARANCE,
  welcomeAppearanceApi,
  type WelcomeAppearance,
} from "@/api/modules/welcomeAppearance";
import { ChatWelcome } from "../Chat/components/ChatWelcome";
import { configProvider } from "../Chat/OptionsPanel/defaultConfig";
import {
  DEFAULT_WELCOME_AVATAR,
  resolveWelcomeText,
} from "../Chat/welcomeText";
import styles from "./appearanceSettings.module.less";

export default function AppearanceSettings() {
  const { t } = useTranslation();
  const { message } = App.useApp();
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
  const draftText: WelcomeAppearance = {
    greeting: draft.greeting?.trim() || null,
    description: draft.description?.trim() || null,
    prompts: prompts.length ? prompts : null,
  };
  const changed =
    draftText.greeting !== stored?.greeting ||
    draftText.description !== stored?.description ||
    JSON.stringify(draftText.prompts) !==
      JSON.stringify(stored?.prompts ?? null);
  const canReset =
    draft.greeting ||
    draft.description ||
    promptLines ||
    stored?.greeting ||
    stored?.description ||
    stored?.prompts;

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
              if (changed && !promptsInvalid) void save(draftText);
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
                {...resolveWelcomeText(defaults, draftText)}
                avatar={DEFAULT_WELCOME_AVATAR}
                prompts={draftText.prompts ?? defaultPrompts}
              />
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
