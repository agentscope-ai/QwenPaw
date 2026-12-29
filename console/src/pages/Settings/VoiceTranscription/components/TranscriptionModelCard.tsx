import { useId } from "react";
import { Input } from "antd";
import { useTranslation } from "react-i18next";

interface TranscriptionModelCardProps {
  transcriptionModel: string;
  onTranscriptionModelChange: (value: string) => void;
}

export function TranscriptionModelCard({
  transcriptionModel,
  onTranscriptionModelChange,
}: TranscriptionModelCardProps) {
  const { t } = useTranslation();

  const id = useId();
  return (
    <div data-voice-field="model">
      <label htmlFor={id}>{t("voiceTranscription.modelLabel")}</label>
      <Input
        id={id}
        aria-describedby={id + "-help"}
        value={transcriptionModel}
        onChange={(e) => onTranscriptionModelChange(e.target.value)}
        placeholder={t("voiceTranscription.modelPlaceholder")}
        style={{ width: "100%", maxWidth: 400 }}
        allowClear
      />
      <small id={id + "-help"}>
        {t("voiceTranscription.modelDescription")}
      </small>
    </div>
  );
}
