import { useLayoutEffect, useRef } from "react";
import InlineHelp from "@/components/InlineHelp";
import { Alert, Button, Spin } from "antd";
import { useTranslation } from "react-i18next";
import { PageHeader } from "@/components/PageHeader";
import { useAgentStore } from "@/stores/agentStore";
import { useVoiceSave } from "./useVoiceSave";
import {
  AudioModeCard,
  ProviderTypeCard,
  ProviderSelectCard,
  TranscriptionModelCard,
} from "./components";
import styles from "./index.module.less";

export default function VoiceTranscriptionPage() {
  const { selectedAgent } = useAgentStore();
  return <VoiceSettings key={selectedAgent} owner={selectedAgent} />;
}

function VoiceSettings({ owner }: { owner: string }) {
  const { t } = useTranslation();
  const save = useVoiceSave(owner);
  const { settings: s, blocked } = save;
  const restoring = useRef(false);
  const retryLoad = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const cancel = () => {
      restoring.current = false;
    };
    document.addEventListener("focusin", cancel);
    document.addEventListener("pointerdown", cancel);
    return () => {
      document.removeEventListener("focusin", cancel);
      document.removeEventListener("pointerdown", cancel);
    };
  }, []);
  useLayoutEffect(() => {
    if (!s.loading && restoring.current) {
      restoring.current = false;
      if (s.ready)
        save.scope.current
          ?.querySelector<HTMLInputElement>("input:checked")
          ?.focus();
      else retryLoad.current?.focus();
    }
  }, [s.ready, s.loading, s.error, save.scope]);

  if (s.loading || (!s.ready && !s.error))
    return (
      <div className={styles.centerState}>
        <Spin />
      </div>
    );
  const retrying = save.phase === "retrying";
  const issue = (save.phase === "error" || retrying) && (
    <div className={styles.issue} ref={save.issue}>
      <span role="alert">
        {t(
          retrying
            ? "common.saving"
            : save.reload
            ? "common.autoSaveFailed"
            : save.inactive
            ? "voiceTranscription.retryWhisperApi"
            : "voiceTranscription.unsaved",
        )}
      </span>
      {save.canRetry && (
        <Button
          aria-disabled={retrying || save.refreshingBlocked}
          onClick={() => {
            if (save.reload && !save.refreshingBlocked)
              restoring.current = true;
            void save.retry();
          }}
        >
          {t(save.reload ? "common.refresh" : "common.retry")}
        </Button>
      )}
    </div>
  );
  const help =
    s.showProviderSection && s.isLocalWhisper
      ? "voiceTranscription.transcriptionInfoDescLocal"
      : s.showProviderSection && s.isWhisperApi
      ? "voiceTranscription.transcriptionInfoDesc"
      : "voiceTranscription.channelHelp";
  const empty = !s.availableProviders.length;
  return (
    <div className={styles.page} data-settings-frame="">
      <PageHeader
        current={
          <span className={styles.pageTitle}>
            {t("voiceTranscription.title")}
          </span>
        }
        extra={
          s.ready && (
            <>
              {!blocked && !issue && (
                <small aria-live="polite">
                  {t(
                    save.phase === "pending"
                      ? "voiceTranscription.pending"
                      : save.phase === "saving"
                      ? "common.saving"
                      : save.phase === "saved"
                      ? "voiceTranscription.saved"
                      : "voiceTranscription.automatic",
                  )}
                </small>
              )}
              <InlineHelp subject={t("voiceTranscription.title")}>
                {t(help)}
              </InlineHelp>
            </>
          )
        }
      />
      <div className={styles.content} ref={save.scope}>
        {s.error ? (
          <Alert
            type="error"
            showIcon
            message={t("voiceTranscription.loadFailed")}
            action={
              <Button
                ref={retryLoad}
                type="primary"
                onClick={() => {
                  restoring.current = true;
                  void s.fetchSettings();
                }}
              >
                {t("common.retry")}
              </Button>
            }
          />
        ) : (
          <article>
            <section className={styles.group} data-voice-field="mode">
              <AudioModeCard
                audioMode={s.audioMode}
                onAudioModeChange={save.change("mode")}
                localWhisperStatus={s.localWhisperStatus}
              />
              {blocked && !s.showProviderSection && (
                <Alert
                  showIcon
                  type="warning"
                  message={t(
                    empty
                      ? "voiceTranscription.nativeEmpty"
                      : "voiceTranscription.nativeUnselected",
                  )}
                />
              )}
              {save.atMode && issue}
            </section>
            {s.showProviderSection && (
              <section className={styles.group}>
                <div data-voice-field="type">
                  <ProviderTypeCard
                    providerType={s.providerType}
                    onProviderTypeChange={save.change("type")}
                    isLocalWhisper={s.isLocalWhisper}
                    onInstall={() => void s.installLocalWhisper()}
                    onEnable={() => void s.enableLocalWhisper()}
                    localWhisperStatus={s.localWhisperStatus}
                  />
                </div>
                {s.isWhisperApi && (
                  <>
                    {blocked && !empty && (
                      <Alert
                        showIcon
                        type="warning"
                        message={t("voiceTranscription.unselected")}
                      />
                    )}
                    <div className={styles.fields}>
                      <ProviderSelectCard
                        availableProviders={s.availableProviders}
                        selectedProviderId={s.selectedProviderId}
                        onProviderChange={save.change("provider")}
                      />
                      <TranscriptionModelCard
                        transcriptionModel={s.transcriptionModel}
                        onTranscriptionModelChange={save.change("model")}
                      />
                    </div>
                  </>
                )}
                {!save.atMode && issue}
              </section>
            )}
          </article>
        )}
      </div>
    </div>
  );
}
