import { SettingsField } from "@/components/interaction/SettingsField";
import { useEffect } from "react";
import { Modal, Form, Input, Select } from "@agentscope-ai/design";
import type { FormInstance } from "antd";
import { useTranslation } from "react-i18next";
import type { ToolGuardRule } from "../../../../api/modules/security";

const SEVERITY_OPTIONS = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"];
const CATEGORY_OPTIONS = [
  "command_injection",
  "code_execution",
  "data_exfiltration",
  "path_traversal",
  "sensitive_file_access",
  "network_abuse",
  "credential_exposure",
  "resource_abuse",
  "privilege_escalation",
  "prompt_injection",
];
const BUILTIN_TOOLS = [
  "execute_shell_command",
  "execute_python_code",
  "browser",
  "desktop_screenshot",
  "view_image",
  "read_file",
  "write_file",
  "edit_file",
  "append_file",
  "view_text_file",
  "write_text_file",
  "send_file_to_user",
];

interface RuleModalProps {
  open: boolean;
  editingRule: ToolGuardRule | null;
  existingRuleIds: string[];
  saving?: boolean;
  onOk: () => void;
  onCancel: () => void;
  form: FormInstance;
}

export function RuleModal({
  open,
  editingRule,
  existingRuleIds,
  saving = false,
  onOk,
  onCancel,
  form,
}: RuleModalProps) {
  const { t } = useTranslation();

  useEffect(() => {
    if (open) {
      if (editingRule) {
        form.setFieldsValue({
          ...editingRule,
          patterns: editingRule.patterns.join("\n"),
          exclude_patterns: editingRule.exclude_patterns.join("\n"),
        });
      } else {
        form.resetFields();
        form.setFieldsValue({
          severity: "HIGH",
          category: "command_injection",
          tools: [],
          params: [],
          patterns: "",
          exclude_patterns: "",
        });
      }
    }
  }, [open, editingRule, form]);

  const toolOptions = BUILTIN_TOOLS.map((name) => ({
    label: name,
    value: name,
  }));

  return (
    <Modal
      title={
        editingRule
          ? t("security.rules.editTitle")
          : t("security.rules.addTitle")
      }
      open={open}
      onOk={onOk}
      onCancel={saving ? undefined : onCancel}
      okText={t(
        editingRule
          ? "confirmation.saveSecurityRule"
          : "confirmation.addSecurityRule",
      )}
      cancelText={t("common.cancel")}
      confirmLoading={saving}
      okButtonProps={{ disabled: saving }}
      cancelButtonProps={{ disabled: saving }}
      width={640}
      centered
      styles={{
        body: {
          maxHeight: "min(65dvh, calc(100dvh - 180px))",
          overflowY: "auto",
          paddingInline: 20,
        },
      }}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" style={{ marginTop: 16 }}>
        <SettingsField
          label={t("security.rules.ruleId")}
          name="id"
          rules={[
            { required: true, message: t("security.rules.ruleIdRequired") },
            {
              validator: (_, value) => {
                if (!value || editingRule) return Promise.resolve();
                if (existingRuleIds.includes(value)) {
                  return Promise.reject(
                    new Error(t("security.rules.duplicateId")),
                  );
                }
                return Promise.resolve();
              },
            },
          ]}
        >
          <Input placeholder="TOOL_CMD_CUSTOM_RULE" disabled={!!editingRule} />
        </SettingsField>
        <SettingsField label={t("security.rules.tools")} name="tools">
          <Select
            mode="tags"
            options={toolOptions}
            placeholder={t("security.rules.toolsPlaceholder")}
            allowClear
            style={{ width: "100%" }}
          />
        </SettingsField>
        <SettingsField label={t("security.rules.params")} name="params">
          <Select
            mode="tags"
            placeholder={t("security.rules.paramsPlaceholder")}
            allowClear
            style={{ width: "100%" }}
          />
        </SettingsField>
        <SettingsField
          label={t("security.rules.severityLabel")}
          name="severity"
        >
          <Select
            options={SEVERITY_OPTIONS.map((s) => ({ label: s, value: s }))}
            style={{ width: "100%" }}
          />
        </SettingsField>
        <SettingsField
          label={t("security.rules.categoryLabel")}
          name="category"
        >
          <Select
            options={CATEGORY_OPTIONS.map((c) => ({
              label: t(`security.rules.categories.${c}`, { defaultValue: c }),
              value: c,
            }))}
            style={{ width: "100%" }}
          />
        </SettingsField>
        <SettingsField
          label={t("security.rules.patterns")}
          name="patterns"
          rules={[
            { required: true, message: t("security.rules.patternsRequired") },
          ]}
          tooltip={t("security.rules.patternsTooltip")}
        >
          <Input.TextArea
            rows={3}
            placeholder={"\\brm\\b\\n\\bmv\\b"}
            style={{ fontFamily: "monospace" }}
          />
        </SettingsField>
        <SettingsField
          label={t("security.rules.excludePatterns")}
          name="exclude_patterns"
          tooltip={t("security.rules.excludePatternsTooltip")}
        >
          <Input.TextArea
            rows={2}
            placeholder={"^#"}
            style={{ fontFamily: "monospace" }}
          />
        </SettingsField>
        <SettingsField
          label={t("security.rules.descriptionLabel")}
          name="description"
        >
          <Input placeholder={t("security.rules.descriptionPlaceholder")} />
        </SettingsField>
        <SettingsField
          label={t("security.rules.remediationLabel")}
          name="remediation"
        >
          <Input placeholder={t("security.rules.remediationPlaceholder")} />
        </SettingsField>
      </Form>
    </Modal>
  );
}
