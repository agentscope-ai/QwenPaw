import { useId } from "react";
import { Select, Alert } from "antd";
import { useTranslation } from "react-i18next";
import type { TranscriptionProvider } from "../useVoiceTranscription";

interface ProviderSelectCardProps {
  availableProviders: TranscriptionProvider[];
  selectedProviderId: string;
  onProviderChange: (id: string) => void;
}

export function ProviderSelectCard({
  availableProviders,
  selectedProviderId,
  onProviderChange,
}: ProviderSelectCardProps) {
  const { t } = useTranslation();

  const id = useId();
  if (!availableProviders.length)
    return (
      <Alert
        type="warning"
        showIcon
        message={t(
          selectedProviderId
            ? "voiceTranscription.noProvidersConfigured"
            : "voiceTranscription.noProvidersWarning",
        )}
      />
    );
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const provider of availableProviders) {
    if (seen.has(provider.name)) duplicates.add(provider.name);
    seen.add(provider.name);
  }
  return (
    <div data-voice-field="provider">
      <label htmlFor={id}>{t("voiceTranscription.providerLabel")}</label>
      <Select
        id={id}
        value={selectedProviderId || undefined}
        onChange={onProviderChange}
        placeholder={t("voiceTranscription.providerPlaceholder")}
        style={{ width: "100%", maxWidth: 400 }}
      >
        {availableProviders.map((p) => (
          <Select.Option key={p.id} value={p.id}>
            {duplicates.has(p.name) ? `${p.name} · ${p.id}` : p.name}
          </Select.Option>
        ))}
      </Select>
    </div>
  );
}
