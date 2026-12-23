// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Form } from "antd";
import type { FormInstance } from "antd";
import { describe, expect, it, vi } from "vitest";
import type { ToolGuardRule } from "@/api/modules/security";

vi.mock("@agentscope-ai/design", async () =>
  vi.importActual<typeof import("antd")>("antd"),
);

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

import { RuleModal } from "./RuleModal";

const customRule: ToolGuardRule = {
  id: "custom-rule",
  tools: [],
  params: [],
  category: "command_injection",
  severity: "HIGH",
  patterns: ["example"],
  exclude_patterns: [],
  description: "",
  remediation: "",
};

describe("RuleModal submit actions", () => {
  it.each([
    { mode: "add", rule: null, label: "confirmation.addSecurityRule" },
    { mode: "edit", rule: customRule, label: "confirmation.saveSecurityRule" },
  ])("names the $mode action on the submit button", ({ rule, label }) => {
    const onOk = vi.fn();
    function Harness() {
      const [form] = Form.useForm();
      return (
        <RuleModal
          open
          editingRule={rule}
          existingRuleIds={[]}
          onOk={onOk}
          onCancel={vi.fn()}
          form={form}
        />
      );
    }

    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(onOk).toHaveBeenCalledOnce();
  });
});

describe("RuleModal Ant Select integration", () => {
  it("keeps selectors full-width and links mouse choices to the form", async () => {
    let form!: FormInstance;
    function Harness() {
      const [instance] = Form.useForm();
      form = instance;
      return (
        <RuleModal
          open
          editingRule={null}
          existingRuleIds={[]}
          onOk={vi.fn()}
          onCancel={vi.fn()}
          form={instance}
        />
      );
    }

    const { container } = render(<Harness />);
    const selectors = Array.from(
      container.ownerDocument.querySelectorAll<HTMLElement>(".ant-select"),
    );
    expect(selectors).toHaveLength(4);
    expect(selectors.every((selector) => selector.style.width === "100%")).toBe(
      true,
    );

    const comboboxes = screen.getAllByRole("combobox");
    fireEvent.mouseDown(comboboxes[0]);
    const toolOption = await waitFor(() => {
      const option = container.ownerDocument.querySelector<HTMLElement>(
        '.ant-select-item-option[title="execute_shell_command"]',
      );
      expect(option).toBeTruthy();
      return option!;
    });
    fireEvent.click(toolOption);
    expect(form.getFieldValue("tools")).toEqual(["execute_shell_command"]);

    fireEvent.keyDown(comboboxes[0], { key: "Escape" });
    fireEvent.mouseDown(comboboxes[2]);
    const severityOption = await waitFor(() => {
      const option = container.ownerDocument.querySelector<HTMLElement>(
        '.ant-select-item-option[title="MEDIUM"]',
      );
      expect(option).toBeTruthy();
      return option!;
    });
    fireEvent.click(severityOption);
    expect(form.getFieldValue("severity")).toBe("MEDIUM");
  });
});
