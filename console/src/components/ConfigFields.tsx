import {
  Form,
  Input,
  InputNumber,
  Select,
  Switch,
} from "@agentscope-ai/design";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { ToolConfigField } from "../api/modules/tools";

/** The shared config_fields renderer used by core and plugin settings. */
export function ConfigFields({
  fields,
  group,
  configured = [],
  renderHelp,
}: {
  fields: ToolConfigField[];
  group?: string;
  configured?: string[];
  renderHelp?: (help: string) => ReactNode;
}) {
  const form = Form.useFormInstance();
  const { t } = useTranslation();
  return fields.map((field) => {
    const name = group ? [group, field.name] : field.name;
    const label = field.label || field.name;
    const saved = configured.includes(field.name);
    const masked = saved && field.type === "password" && !field.required;
    // A typed value can itself start with stars. Only select the synthetic mask.
    const selectMask = (event: { currentTarget: HTMLInputElement }) => {
      if (form.getFieldValue(name) === undefined) event.currentTarget.select();
    };
    const renderInput = () => {
      switch (field.type) {
        case "password":
          return (
            <Input.Password
              onFocus={masked ? selectMask : undefined}
              onClick={masked ? selectMask : undefined}
              onKeyDown={masked ? selectMask : undefined}
              onPaste={masked ? selectMask : undefined}
              placeholder={field.placeholder}
              autoComplete="off"
            />
          );
        case "number":
          return (
            <InputNumber
              placeholder={field.placeholder}
              min={field.min}
              max={field.max}
              style={{ width: "100%" }}
            />
          );
        case "boolean":
          return <Switch />;
        case "select":
          return (
            <Select placeholder={field.placeholder}>
              {field.options?.map((option) => (
                <Select.Option key={option} value={option}>
                  {option}
                </Select.Option>
              ))}
            </Select>
          );
        case "textarea":
          return (
            <Input.TextArea
              placeholder={field.placeholder}
              rows={4}
              autoSize={{ minRows: 2, maxRows: 8 }}
            />
          );
        default:
          return <Input placeholder={field.placeholder} />;
      }
    };
    return (
      <Form.Item
        key={field.name}
        name={name}
        label={label}
        getValueProps={
          masked ? (value) => ({ value: value ?? "***" }) : undefined
        }
        rules={[
          {
            required: field.required && !saved,
            message: group
              ? t("channels.requiredField", { field: label })
              : `${field.label} is required`,
          },
        ]}
        help={group ? undefined : field.help}
        extra={
          group && field.help
            ? renderHelp?.(field.help) ?? field.help
            : undefined
        }
        valuePropName={field.type === "boolean" ? "checked" : "value"}
      >
        {renderInput()}
      </Form.Item>
    );
  });
}
