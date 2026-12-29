import { ConfigAutoSaveContext } from "../configAutoSaveContext";
import { type ComponentProps, type ComponentRef, useEffect } from "react";
import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { Form } from "@agentscope-ai/design";
import type { FormInstance } from "antd";
import type { AgentsRunningConfig, CustomLoopModeConfig } from "@/api/types";
import { renderWithProviders } from "@/test/common_setup";
import { AgentLoopCard } from "./AgentLoopCard";
import { buildCustomLoopMode } from "./agentLoopHelpers";

vi.mock("@agentscope-ai/design", async () => {
  const antd = await vi.importActual<typeof import("antd")>("antd");
  const { forwardRef } = await import("react");
  const { TextArea } = antd.Input;
  // jsdom cannot measure row height. Keep the real fields and skip repeated
  // auto-size measurements when templates mount or duplicate several gates.
  const FixedTextArea = forwardRef<
    ComponentRef<typeof TextArea>,
    ComponentProps<typeof TextArea>
  >(function FixedTextArea(props, ref) {
    return <TextArea {...props} ref={ref} autoSize={false} />;
  });
  return { ...antd, Input: { ...antd.Input, TextArea: FixedTextArea } };
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (_key: string, fallback?: string) => fallback || _key,
  }),
}));

function LoopForm({
  modes = [],
  doomLoop,
  onForm,
  onEdit = () => {},
}: {
  onEdit?: () => void;
  modes?: CustomLoopModeConfig[];
  doomLoop?: AgentsRunningConfig["loop"]["doom_loop"];
  onForm?: (form: FormInstance) => void;
}) {
  const [form] = Form.useForm();
  useEffect(() => {
    onForm?.(form);
  }, [form, onForm]);

  return (
    <Form
      form={form}
      initialValues={{ loop: { custom_modes: modes, doom_loop: doomLoop } }}
      onValuesChange={onEdit}
    >
      <ConfigAutoSaveContext.Provider value={onEdit}>
        <AgentLoopCard />
      </ConfigAutoSaveContext.Provider>
    </Form>
  );
}

// Limit the accessible-name lookup to the active template's actions.
// Inactive tab panels can still contain whole forms, including all gate controls.
function clickTemplateAction(name: "Duplicate" | "Delete") {
  const panel = within(screen.getByRole("tabpanel"));
  const button = panel.getByText(name).closest("button");
  expect(button).toHaveRole("button");
  expect(button).toBeVisible();
  expect(button).toHaveAccessibleName(name);
  fireEvent.click(button!);
}

describe("AgentLoopCard custom mode rendering", () => {
  it.each(["built-in", "custom"])(
    "updates %s repetition thresholds and notifies autosave",
    async (kind) => {
      let form: FormInstance | undefined;
      const onEdit = vi.fn();
      const mode = buildCustomLoopMode([], "Safe", "safe", "safe", 1);
      const gateIndex = mode.gates.findIndex(
        (gate) => gate.type === "doom_loop",
      );
      const base =
        kind === "built-in"
          ? ["loop", "doom_loop"]
          : ["loop", "custom_modes", 0, "gates", gateIndex, "params"];
      renderWithProviders(
        <LoopForm
          modes={[mode]}
          doomLoop={{
            enabled: true,
            window_size: 3,
            similarity_threshold: 1,
            stages: [
              { after: 3, action: "modify_prompt", prompt: "Change strategy" },
              { after: 6, action: "stop", prompt: "Ask for help" },
            ],
          }}
          onEdit={onEdit}
          onForm={(next) => (form = next)}
        />,
      );
      if (kind === "custom") {
        fireEvent.click(screen.getByRole("tab", { name: "Safe" }));
      }
      const editor = within(screen.getByRole("tabpanel"));
      fireEvent.click(editor.getByText("Repetition protection"));
      const ratio = editor.getByRole("slider");
      expect(ratio).toHaveAttribute("aria-valuemax", "100");
      const percent = editor.getByRole("spinbutton", {
        name: /doomLoopSimilarity|similarityThreshold/,
      });
      fireEvent.change(percent, { target: { value: "85" } });
      fireEvent.blur(percent);
      expect(form?.getFieldValue([...base, "similarity_threshold"])).toBe(0.85);
      expect(ratio).toHaveAttribute("aria-valuenow", "85");
      const inputs = await editor.findAllByLabelText("After");
      expect(inputs.length).toBe(
        form?.getFieldValue([...base, "stages"]).length,
      );
      const input = inputs[0];
      const stepper = within(
        input.closest("[class*='stepper']")! as HTMLElement,
      );
      expect(input).toHaveValue("3");
      const increase = stepper.getByRole("button", { name: "common.increase" });
      const decrease = stepper.getByRole("button", { name: "common.decrease" });
      fireEvent.click(increase);
      fireEvent.click(increase);
      expect(input).toHaveValue("5");
      expect(form?.getFieldValue([...base, "stages", 0, "after"])).toBe(5);
      fireEvent.click(decrease);
      expect(input).toHaveValue("4");
      fireEvent.change(input, { target: { value: "12" } });
      fireEvent.blur(input);
      expect(form?.getFieldValue([...base, "stages", 0, "after"])).toBe(12);
      expect(onEdit).toHaveBeenCalled();
    },
  );

  it("shows a newly created template and its preset gates immediately", async () => {
    let form: FormInstance | undefined;
    const onEdit = vi.fn();
    renderWithProviders(
      <LoopForm onEdit={onEdit} onForm={(next) => (form = next)} />,
    );

    fireEvent.click(screen.getByLabelText("Create custom loop mode"));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "OK" }));

    expect(
      await screen.findByRole("tab", { name: "New Loop Mode" }),
    ).toHaveAttribute("aria-selected", "true");
    expect(onEdit).toHaveBeenCalled();
    const editor = within(screen.getByRole("tabpanel"));
    expect(editor.getByText("Iteration limit")).toBeInTheDocument();
    expect(editor.getByText("Token budget")).toBeInTheDocument();
    expect(editor.getByText("Repetition protection")).toBeInTheDocument();
    expect(
      editor.getByText("Qualitative completion check"),
    ).toBeInTheDocument();
    expect(
      editor.queryByText("Available to this agent"),
    ).not.toBeInTheDocument();
    expect(form?.getFieldValue(["loop", "custom_modes", 0, "enabled"])).toBe(
      true,
    );
    onEdit.mockClear();
    clickTemplateAction("Duplicate");
    expect(onEdit).toHaveBeenCalledOnce();
    onEdit.mockClear();
    clickTemplateAction("Delete");
    expect(onEdit).toHaveBeenCalledOnce();
  }, 15_000);

  it("opens Gate choices from the plus button and enables a blank mode", async () => {
    let form: FormInstance | undefined;
    const onEdit = vi.fn();
    renderWithProviders(
      <LoopForm onEdit={onEdit} onForm={(next) => (form = next)} />,
    );

    fireEvent.click(screen.getByLabelText("Create custom loop mode"));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.mouseDown(dialog.getByRole("combobox"));
    fireEvent.click(await screen.findByText("Blank pipeline"));
    fireEvent.click(dialog.getByRole("button", { name: "OK" }));

    const editor = within(await screen.findByRole("tabpanel"));
    expect(form?.getFieldValue(["loop", "custom_modes", 0, "enabled"])).toBe(
      false,
    );

    fireEvent.click(editor.getByRole("button", { name: "Add gate" }));
    fireEvent.click(
      await screen.findByRole("menuitem", { name: "Iteration limit" }),
    );

    expect(editor.getByText("Iteration limit")).toBeInTheDocument();
    expect(form?.getFieldValue(["loop", "custom_modes", 0, "enabled"])).toBe(
      true,
    );
    onEdit.mockClear();
    clickTemplateAction("Duplicate");
    expect(onEdit).toHaveBeenCalledOnce();
    onEdit.mockClear();
    clickTemplateAction("Delete");
    expect(onEdit).toHaveBeenCalledOnce();
  }, 15_000);

  it("explains goal completion without a disclosure or a write", () => {
    const onEdit = vi.fn();
    renderWithProviders(<LoopForm onEdit={onEdit} />);
    fireEvent.click(screen.getByRole("tab", { name: "Goal" }));
    const goal = within(screen.getByRole("tabpanel"));
    expect(goal.getByText(/checks goal completion/)).toBeVisible();
    expect(
      goal.queryByRole("button", { name: /Goal completion check/ }),
    ).toBeNull();
    expect(goal.getByRole("spinbutton")).toBeVisible();
    expect(goal.getByRole("combobox")).toBeVisible();
    expect(onEdit).not.toHaveBeenCalled();
  });
  it("keeps mission progress inline and verification settings expandable", async () => {
    renderWithProviders(<LoopForm />);

    fireEvent.click(screen.getByRole("tab", { name: "Mission" }));

    const mission = within(screen.getByRole("tabpanel"));
    for (const [name, min, max] of [
      [/Default maximum execution rounds/, 1, 100],
      [/Maximum retries per Story/, 0, 10],
    ] as const) {
      const input = mission.getByRole("spinbutton", { name });
      expect(input).toHaveAttribute("aria-description");
      expect(input).toHaveAttribute("aria-valuemin", String(min));
      expect(input).toHaveAttribute("aria-valuemax", String(max));
    }
    expect(
      mission.queryByRole("button", {
        name: /Mission iteration limit|Worker attempts/,
      }),
    ).toBeNull();
    expect(mission.getByText(/until all stories pass/)).toBeVisible();
    expect(
      mission.queryByRole("button", { name: /Mission progress check/ }),
    ).toBeNull();
    const verificationGate = mission.getByRole("button", {
      name: /Mission verification policy/,
    });
    expect(verificationGate).toBeInTheDocument();
    expect(
      mission.queryByText("Verification guidance (optional)"),
    ).not.toBeInTheDocument();

    fireEvent.click(verificationGate);

    expect(
      mission.getByText("Verification guidance (optional)"),
    ).toBeInTheDocument();
    expect(
      mission.getByText("Default test command (optional)"),
    ).toBeInTheDocument();
  }, 15_000);

  it("updates a per-tool call limit name", async () => {
    let form: FormInstance | undefined;
    const mode = buildCustomLoopMode([], "Research", "research", "research", 1);
    const budget = mode.gates.find((gate) => gate.type === "tool_call_budget");
    if (!budget) throw new Error("Research mode must include a tool budget");
    budget.params.per_tool = { "tool-name": 3 };

    renderWithProviders(
      <LoopForm modes={[mode]} onForm={(next) => (form = next)} />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Research" }));
    fireEvent.click(await screen.findByText("Tool-call budget"));
    const toolName = screen.getByLabelText("Tool name");
    fireEvent.change(toolName, { target: { value: "search" } });

    expect(toolName).toHaveValue("search");

    fireEvent.blur(toolName);

    expect(
      form?.getFieldValue([
        "loop",
        "custom_modes",
        0,
        "gates",
        2,
        "params",
        "per_tool",
      ]),
    ).toEqual({ search: 3 });
  }, 15_000);
});
