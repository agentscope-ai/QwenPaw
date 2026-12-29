import { act, fireEvent, render, screen } from "@testing-library/react";
import { Form } from "antd";
import { expect, it, vi } from "vitest";
import { ReactAgentCard } from "./ReactAgentCard";

const copyText = vi.hoisted(() => vi.fn().mockResolvedValue(undefined));
vi.mock("@/utils/clipboard", () => ({ copyText }));
const getDirs = vi.hoisted(() => vi.fn());
vi.mock("@/api/modules/projectDirectory", () => ({
  projectDirectoryApi: { getDirs },
}));
vi.mock("@/api/modules/codingMode", () => ({
  codingModeApi: { get: async () => ({ enabled: false }) },
}));
vi.mock("@/components/ProjectSelectModal", () => ({ default: () => null }));
vi.mock("@/plugins/memoryBackends", () => ({ useMemoryBackends: () => [] }));
vi.mock("./AgentModelCard", () => ({ AgentModelCard: () => null }));
vi.mock("./TimezoneAtlas", () => ({ default: () => null }));
vi.mock("@agentscope-ai/design", async () => {
  const { Button, Form, Input, Select, Card, Alert, Switch } = await import(
    "antd"
  );
  return { Button, Form, Input, Select, Card, Alert, Switch };
});
vi.mock("react-i18next", () => {
  const t = (key: string) => key;
  return { useTranslation: () => ({ t }) };
});

it("keeps workspace management available and retries a failed directory read without editing", async () => {
  getDirs.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
    project_dirs: [],
    workspace_dir: "/demo/atlas",
    source: "workspace_fallback",
  });
  const changed = vi.fn();
  render(
    <Form onValuesChange={changed}>
      <ReactAgentCard
        language="en"
        timezone="UTC"
        savingLang={false}
        savingTimezone={false}
        onLanguageChange={changed}
        onTimezoneChange={changed}
      />
    </Form>,
  );
  const retry = await screen.findByText("common.retry");
  expect(screen.getByText("agentConfig.changeProjectDirectory")).toBeVisible();
  fireEvent.click(retry);
  expect(await screen.findByText("atlas")).toBeVisible();
  expect(screen.queryByText("/demo/atlas")).toBeNull();
  expect(screen.getByTitle("/demo/atlas")).toHaveAccessibleName(
    "agentConfig.changeProjectDirectory",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "common.copy · agent.workspace" }),
  );
  expect(await screen.findByText("common.copied")).toBeInTheDocument();
  expect(copyText).toHaveBeenCalledWith("/demo/atlas");
  expect(getDirs).toHaveBeenCalledTimes(2);
  expect(changed).not.toHaveBeenCalled();
});

it("realigns only the current search row after advanced settings finish opening", async () => {
  getDirs.mockResolvedValue({
    project_dirs: [],
    workspace_dir: "/demo/atlas",
    source: "workspace_fallback",
  });
  const changed = vi.fn();
  const { container } = render(
    <Form onValuesChange={changed}>
      <ReactAgentCard
        language="en"
        timezone="UTC"
        savingLang={false}
        savingTimezone={false}
        onLanguageChange={changed}
        onTimezoneChange={changed}
      />
    </Form>,
  );
  await screen.findByTitle("/demo/atlas");
  const toggle = screen.getByText("agentConfig.advancedRuntime");
  fireEvent.click(toggle);
  const input = container.querySelector<HTMLInputElement>(
    "#shell_command_executable",
  )!;
  const panel = input.closest<HTMLElement>(".ant-collapse-content")!;
  const row = input.closest<HTMLElement>(".ant-form-item")!;
  const align = vi.fn();
  row.scrollIntoView = align;
  const finish = (propertyName = "height") => {
    const event = new Event("transitionend", { bubbles: true });
    Object.defineProperty(event, "propertyName", { value: propertyName });
    fireEvent(panel, event);
  };
  const frame = () =>
    act(async () => {
      await new Promise<void>((done) => requestAnimationFrame(() => done()));
    });
  act(() => input.focus());
  finish();
  await frame();
  expect(align).not.toHaveBeenCalled();
  row.dataset.searchHighlight = "true";
  finish("opacity");
  await frame();
  expect(align).not.toHaveBeenCalled();
  finish();
  await frame();
  expect(align).toHaveBeenCalledExactlyOnceWith({
    block: "center",
    behavior: "instant",
  });
  expect(input).toHaveFocus();
  finish();
  act(() => input.blur());
  await frame();
  expect(align).toHaveBeenCalledTimes(1);
  act(() => input.focus());
  finish();
  delete row.dataset.searchHighlight;
  await frame();
  expect(align).toHaveBeenCalledTimes(1);
  expect(changed).not.toHaveBeenCalled();
});

it("accepts a command timeout beyond the slider range without clamping on blur", async () => {
  getDirs.mockResolvedValue({
    project_dirs: [],
    workspace_dir: "/demo/atlas",
    source: "workspace_fallback",
  });
  const changed = vi.fn();
  const { container } = render(
    <Form
      initialValues={{ shell_command_timeout: 900 }}
      onValuesChange={changed}
    >
      <ReactAgentCard
        language="en"
        timezone="UTC"
        savingLang={false}
        savingTimezone={false}
        onLanguageChange={changed}
        onTimezoneChange={changed}
      />
    </Form>,
  );
  await screen.findByTitle("/demo/atlas");
  fireEvent.click(screen.getByText("agentConfig.advancedRuntime"));
  const field = container.querySelector<HTMLInputElement>(
    "input#shell_command_timeout",
  )!;
  expect(field.value).toBe("900");
  fireEvent.focus(field);
  fireEvent.change(field, { target: { value: "1200" } });
  fireEvent.blur(field);
  expect(field.value).toBe("1200");
  expect(changed).toHaveBeenLastCalledWith(
    { shell_command_timeout: 1200 },
    expect.objectContaining({ shell_command_timeout: 1200 }),
  );
});
