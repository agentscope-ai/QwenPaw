import React, { useEffect } from "react";
import { Form } from "@agentscope-ai/design";
import { ConfigFields } from "../components/ConfigFields";
import type { ToolConfigField } from "../api/modules/tools";
import type { HarnessSettingsProps } from "./types/qwenpaw";

export default function SchemaSettings({
  value,
  onChange,
  configFields,
}: HarnessSettingsProps & { configFields: ToolConfigField[] }) {
  const [form] = Form.useForm();
  useEffect(() => form.setFieldsValue(value), [form, value]);
  return React.createElement(
    Form,
    {
      form,
      layout: "vertical",
      initialValues: value,
      onValuesChange: (changed: Record<string, unknown>) =>
        onChange({ ...value, ...changed }),
    },
    React.createElement(ConfigFields, { fields: configFields }),
  );
}
