import React, { useEffect, useState } from "react";
import {
  Alert,
  App,
  Button,
  Checkbox,
  Select,
  Space,
  Spin,
  Typography,
} from "antd";
import {
  refreshModel,
  voiceApi,
  type VoiceCapabilities,
  type VoiceModel,
} from "./api";
import { useTranslation } from "./locale";

export default function VoiceSettings({
  firstSetup = false,
  onClose,
}: {
  firstSetup?: boolean;
  onClose?: () => void;
}) {
  const { t } = useTranslation();
  const { Link } = window.QwenPaw.host;
  const { message } = App.useApp();
  const [capabilities, setCapabilities] = useState<VoiceCapabilities>();
  const [useAlias, setUseAlias] = useState(false);
  const aliases = capabilities?.gateway_aliases;
  const options = useAlias ? aliases : capabilities?.models;
  const suggestions = capabilities?.suggested_models;
  const [selected, setSelected] = useState<VoiceModel>();
  const [saved, setSaved] = useState<VoiceModel>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    voiceApi
      .capabilities()
      .then((result) => {
        if (!active) return;
        const { configured, models, provider_id, model } = result;
        if (firstSetup && configured) {
          // Another tab already chose one. Show it before the next click.
          refreshModel();
          onClose?.();
          return;
        }
        setCapabilities(result);
        const gatewayModels = result.gateway_aliases ?? [];
        const current = [...models, ...gatewayModels].find(
          (m) => m.provider_id === provider_id && m.model === model,
        );
        const defaultModel =
          !model && models.length === 1 ? models[0] : undefined;
        setUseAlias(!!current && gatewayModels.includes(current));
        setSaved(current);
        setSelected(current ?? defaultModel);
        if (model && !current && (models.length || gatewayModels.length)) {
          setError("unavailable");
        }
      })
      .catch(() => {
        if (active) setError("loadError");
      });
    return () => {
      active = false;
    };
  }, [firstSetup, onClose]);

  async function save() {
    if (!selected || saving) return;
    setError("");
    setSaving(true);
    try {
      const result = await voiceApi.saveModel(selected);
      if (!result.ok) {
        setError(result.status === 409 ? "busy" : "error");
        return;
      }
      setSaved(selected);
      void message.success(t("settings.saved"));
      onClose?.();
    } catch {
      setError("error");
    } finally {
      setSaving(false);
    }
  }

  const manage = (
    <span onClick={onClose}>
      <Link to="/models">{t("settings.manage")}</Link>
    </span>
  );
  return (
    <section style={{ maxWidth: 640 }}>
      {!onClose && (
        <Typography.Title level={4}>{t("settings.title")}</Typography.Title>
      )}
      <Typography.Paragraph type="secondary">
        {t("settings.summary")} {options?.length !== 0 && manage}
      </Typography.Paragraph>
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        {!!aliases?.length && (
          <Checkbox
            checked={useAlias}
            disabled={saving}
            onChange={({ target }) => {
              const choices = target.checked ? aliases : capabilities?.models;
              setUseAlias(target.checked);
              setSelected(
                saved && choices?.includes(saved) ? saved : undefined,
              );
            }}
          >
            {t("settings.useAlias")}
          </Checkbox>
        )}
        {useAlias && (
          <Typography.Text type="secondary">
            {t("settings.aliasHint")}
          </Typography.Text>
        )}
        {options?.length ? (
          <>
            <Select
              aria-label={t("settings.title")}
              placeholder={t("settings.choose")}
              style={{ width: "100%" }}
              value={selected && options.indexOf(selected)}
              onChange={(index: number) => setSelected(options[index])}
              disabled={saving}
              showSearch
              optionFilterProp="label"
              options={options.map((item, value) => ({
                value,
                label:
                  item.provider_name +
                  " · " +
                  (item.name && item.name !== item.model
                    ? item.name + " (" + item.model + ")"
                    : item.model),
              }))}
            />
            <Typography.Text type="secondary">
              {t("settings.disclosure")}
            </Typography.Text>
            <Button
              type="primary"
              disabled={selected === undefined || selected === saved}
              loading={saving}
              onClick={save}
            >
              {t("settings.save")}
            </Button>
          </>
        ) : options ? (
          <Alert
            type="info"
            showIcon
            message={t(
              aliases?.length ? "settings.aliasAvailable" : "settings.empty",
            )}
            description={
              <>
                {t("settings.setup")}
                <ul style={{ marginBlock: 8, paddingInlineStart: 20 }}>
                  {["dashscope", "openai"].map((id) => (
                    <li key={id}>
                      {t("settings." + id)}{" "}
                      {suggestions?.[id] && <code>{suggestions[id]}</code>}
                    </li>
                  ))}
                </ul>
                <Typography.Paragraph>
                  {t("settings.gateway")}
                </Typography.Paragraph>
                {manage}
              </>
            }
          />
        ) : (
          !error && <Spin />
        )}
        {error && (
          <Alert type="warning" showIcon message={t("settings." + error)} />
        )}
      </Space>
    </section>
  );
}
