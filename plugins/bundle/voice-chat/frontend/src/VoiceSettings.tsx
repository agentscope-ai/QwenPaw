import React, { useEffect, useState } from "react";
import { Alert, App, Button, Select, Space, Spin, Typography } from "antd";
import { voiceApi, type VoiceModel } from "./api";
import { useTranslation } from "./locale";

export default function VoiceSettings() {
  const { t } = useTranslation();
  const { Link } = window.QwenPaw.host;
  const { message } = App.useApp();
  const [options, setOptions] = useState<VoiceModel[]>();
  const [selected, setSelected] = useState<number>();
  const [saved, setSaved] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    voiceApi
      .capabilities()
      .then(({ models, provider_id, model }) => {
        if (!active) return;
        setOptions(models);
        const index = models.findIndex(
          (m) => m.provider_id === provider_id && m.model === model,
        );
        if (index >= 0) {
          setSaved(index);
          setSelected(index);
        } else if (model && models.length) setError("unavailable");
      })
      .catch(() => {
        if (active) setError("loadError");
      });
    return () => {
      active = false;
    };
  }, []);

  async function save() {
    if (selected === undefined || !options?.[selected] || saving) return;
    setError("");
    setSaving(true);
    try {
      const result = await voiceApi.saveModel(options[selected]);
      if (!result.ok) {
        setError(result.status === 409 ? "busy" : "error");
        return;
      }
      setSaved(selected);
      void message.success(t("settings.saved"));
    } catch {
      setError("error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section style={{ maxWidth: 640 }}>
      <Typography.Title level={4}>{t("settings.title")}</Typography.Title>
      <Typography.Paragraph type="secondary">
        {t("settings.summary")} <Link to="/models">{t("settings.manage")}</Link>
      </Typography.Paragraph>
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        {options?.length ? (
          <>
            <Select
              aria-label={t("settings.title")}
              placeholder={t("settings.choose")}
              style={{ width: "100%" }}
              value={selected}
              onChange={setSelected}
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
          <Alert type="info" showIcon message={t("settings.empty")} />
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
