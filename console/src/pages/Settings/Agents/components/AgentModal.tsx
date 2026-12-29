import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { MCPFeatureStatus } from "@/components/MCPFeatureStatus";
import { useEffect, useState, useMemo, useRef } from "react";
import {
  Form,
  Input,
  Button,
  Select,
  Radio,
  Space,
  Switch,
  Typography,
  Empty,
  Spin,
} from "antd";
import { Check as CheckOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { AgentSummary } from "@/api/types/agents";
import { getAgentDisplayName } from "@/utils/agentDisplayName";
import type { PoolSkillSpec } from "@/api/types/skill";
import { skillApi } from "@/api/modules/skill";
import styles from "../index.module.less";
import { AgentBackendFields } from "./AgentBackendFields";
import {
  MAIL_DOMAIN_PICKER_DOMAINS,
  MAIL_DOMAIN_WHITELIST,
  MAIL_ENTERPRISE_SERVICE_DOMAINS,
} from "./mailDomains";

const { Text } = Typography;

const MAIL_DOMAIN_OPTIONS = MAIL_DOMAIN_PICKER_DOMAINS.map((domain) => ({
  value: domain,
  label: domain,
}));

// Domains whose credential is a 16-char authorization code.
const MAIL_AUTH_CODE_DOMAINS = [
  "163.com",
  "126.com",
  "yeah.net",
  "qq.com",
  "foxmail.com",
  "sina.com",
  "sina.cn",
  "gmail.com",
];

const MAIL_PROVIDER_OPTIONS: Array<{ value: string; labelKey: string }> = [
  { value: "tencent_exmail", labelKey: "agent.mailProviderTencentExmail" },
  { value: "aliyun_qiye", labelKey: "agent.mailProviderAliyunQiye" },
  { value: "netease_qiye", labelKey: "agent.mailProviderNeteaseQiye" },
];

const MAIL_DOMAIN_PATTERN =
  /^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)+$/;

const MAIL_PUSH_MODE_DESC_KEYS: Record<string, string> = {
  off: "agent.mailPushModeOffDesc",
  rules_only: "agent.mailPushModeRulesOnlyDesc",
  rules_then_agent: "agent.mailPushModeRulesThenAgentDesc",
  agent_all: "agent.mailPushModeAgentAllDesc",
};

// 0.2.0: rule-based modes are hidden from the UI but kept on the backend.
// A legacy value is only shown (read-only choice) while it is the current one.
const LEGACY_MAIL_PUSH_MODE_LABEL_KEYS: Record<string, string> = {
  rules_only: "agent.mailPushModeRulesOnly",
  rules_then_agent: "agent.mailPushModeRulesThenAgent",
};

interface AgentModalProps {
  open: boolean;
  editingAgent: AgentSummary | null;
  form: ReturnType<typeof Form.useForm>[0];
  selectedSkills: string[];
  onSelectedSkillsChange: (skills: string[]) => void;
  onSave: () => Promise<void>;
  onCancel: () => void;
}

export function AgentModal({
  open,
  editingAgent,
  form,
  selectedSkills,
  onSelectedSkillsChange,
  onSave,
  onCancel,
}: AgentModalProps) {
  const { t } = useTranslation();
  const [poolSkills, setPoolSkills] = useState<PoolSkillSpec[]>([]);
  const [catalog, setCatalog] = useState<"loading" | "ready" | "error">(
    "loading",
  );
  const catalogRegion = useRef<HTMLDivElement>(null);
  const [attempt, setAttempt] = useState(0);

  const mailMode = Form.useWatch("mail_mode", form);
  const mailPushMode = Form.useWatch(["mail_push", "mode"], form);
  const mailDomain = Form.useWatch(["mail_credential", "domain"], form);
  const mailCredential = Form.useWatch(["mail_credential", "auth_code"], form);
  const selectedBackend = Form.useWatch("backend", form) ?? "qwenpaw";

  const isCustomMailDomain =
    !!mailDomain && !MAIL_DOMAIN_WHITELIST.includes(mailDomain);

  // Whitelisted domains must submit an empty provider.
  useEffect(() => {
    if (
      !isCustomMailDomain &&
      form.getFieldValue(["mail_credential", "provider"])
    ) {
      form.setFieldValue(["mail_credential", "provider"], "");
    }
  }, [isCustomMailDomain, form]);

  const isAuthCodeDomain = MAIL_AUTH_CODE_DOMAINS.includes(mailDomain ?? "");
  const mailCredentialHintKey = useMemo(() => {
    if (
      isCustomMailDomain ||
      MAIL_ENTERPRISE_SERVICE_DOMAINS.includes(mailDomain ?? "")
    ) {
      return "agent.mailCredentialHintEnterprise";
    }
    if (mailDomain === "gmail.com") return "agent.mailCredentialHintGmail";
    if (mailDomain === "aliyun.com") return "agent.mailCredentialHintAliyun";
    return "agent.mailCredentialHintAuthCode";
  }, [mailDomain, isCustomMailDomain]);

  useEffect(() => {
    if (!open || editingAgent || selectedBackend !== "qwenpaw") return;

    let active = true;
    setCatalog("loading");
    setPoolSkills([]);
    onSelectedSkillsChange([]);

    skillApi
      .listSkillPoolSkills()
      .then((pool) => {
        if (!active) return;
        setPoolSkills(pool);
        setCatalog("ready");
      })
      .catch(() => {
        if (active) setCatalog("error");
      });

    return () => {
      active = false;
    };
  }, [editingAgent, onSelectedSkillsChange, open, selectedBackend, attempt]);

  const toggleSkill = (name: string) => {
    if (selectedSkills.includes(name)) {
      onSelectedSkillsChange(selectedSkills.filter((s) => s !== name));
    } else {
      onSelectedSkillsChange([...selectedSkills, name]);
    }
  };

  const handleSelectAll = () => {
    const allNames = poolSkills.map((s) => s.name);
    onSelectedSkillsChange(allNames);
  };

  const handleSelectBuiltin = () => {
    const builtinNames = poolSkills
      .filter((s) => s.source === "builtin")
      .map((s) => s.name);
    onSelectedSkillsChange(builtinNames);
  };

  const handleSelectNone = () => {
    onSelectedSkillsChange([]);
  };

  return (
    <Modal
      centered
      title={
        editingAgent
          ? t("agent.editTitle", {
              name: getAgentDisplayName(editingAgent, t),
            })
          : t("agent.createTitle")
      }
      open={open}
      onOk={onSave}
      onCancel={onCancel}
      width={760}
      styles={{ body: { maxHeight: "72vh", overflowY: "auto" } }}
      okText={t("common.save")}
      cancelText={t("common.cancel")}
    >
      {editingAgent && (
        <MCPFeatureStatus
          agentId={editingAgent.id}
          active={open && !!mailMode && mailMode !== "none"}
        />
      )}
      <Form form={form} layout="vertical" autoComplete="off">
        <AgentBackendFields form={form} open={open} />

        {editingAgent && (
          <Form.Item name="id" label={t("agent.id")}>
            <Input disabled />
          </Form.Item>
        )}
        {!editingAgent && (
          <Form.Item
            name="id"
            label={t("agent.idLabel")}
            help={t("agent.idHelp")}
            rules={[
              {
                pattern: /^[a-zA-Z0-9][a-zA-Z0-9_-]*[a-zA-Z0-9]$/,
                message: t("agent.idPattern"),
              },
            ]}
          >
            <Input placeholder={t("agent.idPlaceholder")} />
          </Form.Item>
        )}
        <Form.Item
          name="name"
          label={t("agent.name")}
          rules={[{ required: true, message: t("agent.nameRequired") }]}
        >
          <Input placeholder={t("agent.namePlaceholder")} />
        </Form.Item>
        <Form.Item name="description" label={t("agent.description")}>
          <Input.TextArea
            placeholder={t("agent.descriptionPlaceholder")}
            rows={3}
          />
        </Form.Item>
        <Form.Item
          name="workspace_dir"
          label={t("agent.workspace")}
          help={!editingAgent ? t("agent.workspaceHelp") : undefined}
        >
          <Input
            placeholder="~/.qwenpaw/workspaces/my-agent"
            disabled={!!editingAgent}
          />
        </Form.Item>
        <Form.Item
          name="mail_mode"
          label={t("agent.mailManagement")}
          initialValue="none"
          hidden={selectedBackend !== "qwenpaw"}
        >
          <Radio.Group>
            <Radio value="none">{t("agent.mailModeNone")}</Radio>
            <Radio value="personal">{t("agent.mailModePersonal")}</Radio>
            <Radio value="dedicated">{t("agent.mailModeDedicated")}</Radio>
          </Radio.Group>
        </Form.Item>
        {selectedBackend === "qwenpaw" && mailMode === "personal" && (
          <>
            <Form.Item
              name={["mail_credential", "name"]}
              label={t("agent.mailName")}
              rules={[{ required: true, message: t("agent.mailNameRequired") }]}
            >
              <Input />
            </Form.Item>
            <Form.Item
              name={["mail_credential", "domain"]}
              label={t("agent.mailDomain")}
              initialValue="163.com"
              rules={[
                { required: true, message: t("agent.mailDomainRequired") },
                {
                  pattern: MAIL_DOMAIN_PATTERN,
                  message: t("agent.mailDomainInvalid"),
                },
              ]}
            >
              <Select
                options={MAIL_DOMAIN_OPTIONS}
                placeholder={t("agent.mailDomainPlaceholder")}
              />
            </Form.Item>
            {isCustomMailDomain && (
              <Form.Item
                name={["mail_credential", "provider"]}
                label={t("agent.mailProvider")}
                rules={[
                  { required: true, message: t("agent.mailProviderRequired") },
                ]}
              >
                <Select
                  placeholder={t("agent.mailProviderPlaceholder")}
                  options={MAIL_PROVIDER_OPTIONS.map(({ value, labelKey }) => ({
                    value,
                    label: t(labelKey),
                  }))}
                />
              </Form.Item>
            )}
            <Form.Item
              name={["mail_credential", "auth_code"]}
              label={
                isAuthCodeDomain
                  ? t("agent.mailAuthCode")
                  : t("agent.mailCredentialLabel")
              }
              extra={t(mailCredentialHintKey)}
              rules={[
                {
                  required: !editingAgent,
                  message: isAuthCodeDomain
                    ? t("agent.mailAuthCodeRequired")
                    : t("agent.mailCredentialRequired"),
                },
                ...(isAuthCodeDomain
                  ? [{ len: 16, message: t("agent.mailAuthCodeLength") }]
                  : []),
              ]}
            >
              <Input.Password placeholder={t(mailCredentialHintKey)} />
            </Form.Item>
          </>
        )}
        {selectedBackend === "qwenpaw" && mailMode === "dedicated" && (
          <>
            <Form.Item
              name={["mail_credential", "name"]}
              label={t("agent.mailNameDedicated")}
              rules={[
                {
                  required: !!mailCredential,
                  message: t("agent.mailNameRequired"),
                },
              ]}
            >
              <Input />
            </Form.Item>
            <Form.Item
              name={["mail_credential", "domain"]}
              label={t("agent.mailDomain")}
              initialValue="163.com"
              rules={[
                { required: true, message: t("agent.mailDomainRequired") },
                {
                  pattern: MAIL_DOMAIN_PATTERN,
                  message: t("agent.mailDomainInvalid"),
                },
              ]}
            >
              <Select
                options={MAIL_DOMAIN_OPTIONS}
                placeholder={t("agent.mailDomainPlaceholder")}
              />
            </Form.Item>
            {isCustomMailDomain && (
              <Form.Item
                name={["mail_credential", "provider"]}
                label={t("agent.mailProvider")}
                rules={[
                  { required: true, message: t("agent.mailProviderRequired") },
                ]}
              >
                <Select
                  placeholder={t("agent.mailProviderPlaceholder")}
                  options={MAIL_PROVIDER_OPTIONS.map(({ value, labelKey }) => ({
                    value,
                    label: t(labelKey),
                  }))}
                />
              </Form.Item>
            )}
            <Form.Item
              name={["mail_credential", "auth_code"]}
              label={
                isAuthCodeDomain
                  ? t("agent.mailAuthCodeOptional")
                  : t("agent.mailCredentialOptional")
              }
              extra={t("agent.mailDedicatedCredentialHint", {
                credentialHint: t(mailCredentialHintKey),
              })}
              rules={[
                ...(isAuthCodeDomain
                  ? [{ len: 16, message: t("agent.mailAuthCodeLength") }]
                  : []),
              ]}
            >
              <Input.Password placeholder={t(mailCredentialHintKey)} />
            </Form.Item>
          </>
        )}
        {selectedBackend === "qwenpaw" && mailMode && mailMode !== "none" && (
          <Form.Item
            name={["mail_push", "mode"]}
            label={t("agent.mailPushTitle")}
            initialValue="off"
            extra={t(MAIL_PUSH_MODE_DESC_KEYS[mailPushMode || "off"])}
          >
            <Select
              options={[
                { value: "off", label: t("agent.mailPushModeOff") },
                {
                  value: "agent_all",
                  label: t("agent.mailPushModeAgentAll"),
                },
                // Keep the legacy value selectable only while it is the
                // current one, so old configs don't show a bare value.
                // Once the user switches away it can't be selected back.
                ...(mailPushMode &&
                LEGACY_MAIL_PUSH_MODE_LABEL_KEYS[mailPushMode]
                  ? [
                      {
                        value: mailPushMode,
                        label: `${t(
                          LEGACY_MAIL_PUSH_MODE_LABEL_KEYS[mailPushMode],
                        )}${t("agent.mailPushModeLegacySuffix")}`,
                      },
                    ]
                  : []),
              ]}
            />
          </Form.Item>
        )}
        {selectedBackend === "qwenpaw" &&
          mailMode &&
          mailMode !== "none" &&
          mailPushMode &&
          mailPushMode !== "off" && (
            <Form.Item
              label={t("agent.mailAccessControl")}
              name={["mail_push", "access_control_enabled"]}
              valuePropName="checked"
              initialValue={false}
              extra={t("agent.mailAccessControlTip")}
            >
              <Switch />
            </Form.Item>
          )}
      </Form>

      {!editingAgent && selectedBackend === "qwenpaw" && (
        <div
          ref={catalogRegion}
          tabIndex={-1}
          role="group"
          aria-label={t("agent.initialSkills")}
          style={{ marginTop: 4 }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginBottom: 8,
            }}
          >
            <Text type="secondary" style={{ fontSize: 13 }}>
              {t("agent.initialSkills")}
            </Text>
            {catalog === "ready" && poolSkills.length > 0 && (
              <Space size={4} wrap>
                <Button size="small" type="primary" onClick={handleSelectAll}>
                  {t("agent.selectAll")}
                </Button>
                <Button
                  size="small"
                  type="default"
                  onClick={handleSelectBuiltin}
                >
                  {t("agent.selectBuiltin")}
                </Button>
                <Button size="small" type="default" onClick={handleSelectNone}>
                  {t("agent.selectNone")}
                </Button>
              </Space>
            )}
          </div>

          {catalog === "error" ? (
            <Space role="alert" wrap>
              {t("skills.loadFailed")}
              <Button
                size="small"
                onClick={() => {
                  catalogRegion.current?.focus();
                  setAttempt((n) => n + 1);
                }}
              >
                {t("common.retry")}
              </Button>
            </Space>
          ) : catalog === "loading" ? (
            <div style={{ textAlign: "center", padding: "16px 0" }}>
              <Spin size="small" />
            </div>
          ) : poolSkills.length === 0 ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={t("agent.noPoolSkills")}
            />
          ) : (
            <div className={styles.pickerGrid}>
              {poolSkills.map((skill) => {
                const selected = selectedSkills.includes(skill.name);
                return (
                  <button
                    type="button"
                    aria-pressed={selected}
                    key={skill.name}
                    className={`${styles.pickerCard} ${
                      selected ? styles.pickerCardSelected : ""
                    }`}
                    onClick={() => toggleSkill(skill.name)}
                  >
                    {selected && (
                      <span className={styles.pickerCheck}>
                        <CheckOutlined size="1em" />
                      </span>
                    )}
                    <span className={styles.pickerCardTitle}>{skill.name}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
