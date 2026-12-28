import { PluginNotice } from "@/components/PluginNotice";
import { Button, Descriptions, Space } from "antd";
import { CircleAlert } from "lucide-react";
import styles from "../index.module.less";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import type { LocalWhisperStatus } from "../../../../api/modules/agent";
import { whisperError } from "../whisperError";

export function LocalWhisperCard({
  status,
  onInstall,
  onEnable,
}: {
  status: LocalWhisperStatus;
  onInstall?: () => void;
  onEnable?: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const review = Boolean(status.dependency_upgrade);
  const preparing = status.state === "installing" && !review;
  const installFailed = status.state === "missing" && Boolean(status.error);
  const repair =
    status.plugin_installed &&
    (!status.whisper_installed ||
      status.state === "failed" ||
      status.state === "inactive");
  const canInstall = !status.plugin_installed || repair || preparing || review;
  const installedText = (installed: boolean) =>
    installed ? (
      t("voiceTranscription.localWhisperDependency_installed")
    ) : (
      <span className={styles.missingDependency}>
        <CircleAlert size={14} aria-hidden />
        {t("voiceTranscription.localWhisperDependency_missing")}
      </span>
    );

  return (
    <section style={{ marginTop: 16 }} aria-label="Local Whisper">
      <PluginNotice
        action={
          canInstall || !status.plugin_enabled ? (
            <Space wrap>
              {" "}
              {canInstall && (
                <Button loading={preparing} onClick={onInstall}>
                  {t(
                    review
                      ? "voiceTranscription.localWhisperReview"
                      : repair || status.error
                      ? "common.retry"
                      : "voiceTranscription.localWhisperInstall",
                  )}
                </Button>
              )}
              {status.plugin_installed &&
                !status.plugin_enabled &&
                !preparing && (
                  <Button onClick={onEnable}>
                    {t("voiceTranscription.localWhisperEnable")}
                  </Button>
                )}
            </Space>
          ) : undefined
        }
        type={
          preparing || (status.state === "missing" && !status.error)
            ? "info"
            : status.available
            ? "success"
            : status.error
            ? "error"
            : "warning"
        }
        message={t(
          installFailed
            ? "voiceTranscription.localWhisperInstallFailed"
            : status.state === "ready" && !status.available
            ? "voiceTranscription.localWhisperImportFailed"
            : `voiceTranscription.localWhisperState_${status.state}`,
        )}
        description={
          (status.error &&
            whisperError(status.error, t("pluginManager.installFailed"), t)) ||
          (status.available
            ? t("voiceTranscription.localWhisperModelHint")
            : status.state === "missing" && status.whisper_installed
            ? t("voiceTranscription.localWhisperDependenciesKept")
            : undefined)
        }
      />
      <Descriptions column={1} size="small" style={{ marginTop: 16 }}>
        {status.state !== "missing" && status.state !== "disabled" && (
          <Descriptions.Item label={t("voiceTranscription.localWhisperPlugin")}>
            {t(
              `voiceTranscription.localWhisperPlugin_${
                !status.plugin_installed
                  ? "missing"
                  : !status.plugin_enabled
                  ? "disabled"
                  : status.plugin_status
              }`,
            )}
          </Descriptions.Item>
        )}
        <Descriptions.Item label="openai-whisper">
          {installedText(status.whisper_installed)}
        </Descriptions.Item>
        <Descriptions.Item label="ffmpeg">
          {installedText(status.ffmpeg_installed)}
        </Descriptions.Item>
      </Descriptions>
      {(!status.ffmpeg_installed || status.plugin_installed) && (
        <Space wrap style={{ marginTop: 12 }}>
          {!status.ffmpeg_installed && (
            <a
              className={styles.installGuide}
              href="https://ffmpeg.org/download.html"
              target="_blank"
              rel="noopener noreferrer"
            >
              {t("voiceTranscription.localWhisperFfmpegHelp")}
            </a>
          )}
          {status.plugin_installed && (
            <Button onClick={() => navigate("/market?tab=plugins")}>
              {t("voiceTranscription.localWhisperManage")}
            </Button>
          )}
        </Space>
      )}
    </section>
  );
}
