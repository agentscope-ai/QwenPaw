import { useRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Form } from "@agentscope-ai/design";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";
import { settingsSearchTarget } from "@/pages/SettingsCenter/settingsSearch";
import { useSettingsSearchTarget } from "@/pages/SettingsCenter/useSettingsSearchTarget";
import { LightContextCard } from "./LightContextCard";

vi.mock("@agentscope-ai/design", async () => {
  const antd = await import("antd");
  return {
    Form: antd.Form,
    Card: antd.Card,
    Switch: antd.Switch,
    Input: antd.Input,
    Collapse: antd.Collapse,
    Select: antd.Select,
  };
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@number-flow/react", () => ({
  default: ({ value }: { value: number }) => <span>{value}</span>,
}));

describe("context settings search", () => {
  beforeEach(() => {
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      value: vi.fn(),
    });
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockImplementation(
      function (this: HTMLElement) {
        return (this.closest(
          ".ant-collapse-content-hidden,.qwenpaw-collapse-content-hidden,[hidden]",
        )
          ? []
          : [{}]) as unknown as DOMRectList;
      },
    );
  });
  afterEach(() => vi.restoreAllMocks());

  it.each([
    [undefined, true],
    [null, true],
    [false, false],
    [true, true],
  ] as const)(
    "uses one effective value for compact enabled=%s without writing on load",
    (enabled, expected) => {
      const changed = vi.fn();
      const { container } = render(
        <Form
          initialValues={{
            light_context_config: { context_compact_config: { enabled } },
          }}
          onValuesChange={changed}
        >
          <LightContextCard maxInputLength={128000} />
        </Form>,
      );
      const toggle = screen.getByRole("switch", {
        name: "agentConfig.contextCompactEnabled",
      });
      const ratio = () =>
        container.querySelector(
          "#light_context_config_context_compact_config_compact_threshold_ratio",
        );
      expect(toggle).toHaveAttribute("aria-checked", String(expected));
      expect(Boolean(ratio())).toBe(expected);
      expect(changed).not.toHaveBeenCalled();
      fireEvent.click(toggle);
      expect(changed.mock.lastCall?.[0]).toEqual({
        light_context_config: {
          context_compact_config: { enabled: !expected },
        },
      });
      expect(Boolean(ratio())).toBe(!expected);
      fireEvent.click(toggle);
      expect(Boolean(ratio())).toBe(expected);
    },
  );

  it("exposes storage and estimation without opening a compression strategy", () => {
    const changed = vi.fn();
    render(
      <Form onValuesChange={changed}>
        <LightContextCard maxInputLength={128000} />
      </Form>,
    );
    expect(screen.getByLabelText("agentConfig.dialogPath")).toBeVisible();
    expect(
      screen.getByRole("spinbutton", {
        name: "agentConfig.tokenCountEstimateDivisor",
      }),
    ).toBeVisible();
    expect(changed).not.toHaveBeenCalled();
  });

  it("selects permanent retention and returns to a custom integer in the same control", async () => {
    const changed = vi.fn();
    render(
      <Form
        initialValues={{
          light_context_config: {
            strategy: "scroll",
            scroll_config: { history_retention_days: 1 },
          },
        }}
        onValuesChange={changed}
      >
        <LightContextCard maxInputLength={128000} />
      </Form>,
    );
    const input = screen.getByRole("combobox", {
      name: "agentConfig.historyRetentionDays",
    });
    fireEvent.mouseDown(input);
    fireEvent.click(
      await screen.findByRole("option", { name: "runtimeDesign.forever" }),
    );
    expect(changed.mock.lastCall?.[0]).toEqual({
      light_context_config: { scroll_config: { history_retention_days: 0 } },
    });
    fireEvent.change(input, { target: { value: "-1" } });
    expect(changed).toHaveBeenCalledTimes(1);
    expect(
      await screen.findByText("agentConfig.historyRetentionDaysForeverWarning"),
    ).toBeVisible();
    fireEvent.change(input, { target: { value: "1" } });
    expect(input).toHaveValue("1");
    fireEvent.change(input, { target: { value: "37" } });
    fireEvent.blur(input);
    expect(changed.mock.lastCall?.[0]).toEqual({
      light_context_config: { scroll_config: { history_retention_days: 37 } },
    });
    expect(
      await screen.findByText("agentConfig.historyRetentionDaysLargeWarning"),
    ).toBeVisible();
  });

  it.each([
    ["agentConfig.toolResultCompactEnabled", "toolResultPruning"],
    ["agentConfig.toolResultCompactRecentThreshold", "toolResultPruning"],
    ["agentConfig.decisionCompactEnabled", "decisionCompact"],
    ["agentConfig.visualCompactEnabled", "visualCompact"],
    ["agentConfig.visualCompactEffort", "visualCompact"],
  ])("expands and highlights %s on its first search", async (key, section) => {
    const changed = vi.fn();
    const target = settingsSearchTarget(
      "agent-config",
      key,
      ((label: string) => label) as TFunction,
    );
    function Fixture() {
      const root = useRef<HTMLDivElement>(null);
      useSettingsSearchTarget(root, target, "agent-config");
      return (
        <div ref={root}>
          <Form onValuesChange={changed}>
            <LightContextCard maxInputLength={128000} />
          </Form>
        </div>
      );
    }
    const { container } = render(<Fixture />);
    await waitFor(() =>
      expect(
        screen.getByText(key).closest(".ant-form-item,.qwenpaw-form-item"),
      ).toHaveAttribute("data-search-highlight", "true"),
    );
    const headers = {
      toolResultPruning: "agentConfig.toolResultPruningCollapseLabel",
      decisionCompact: "agentConfig.decisionCompactLabel",
      visualCompact: "agentConfig.visualCompactCollapseLabel",
    };
    for (const [id, label] of Object.entries(headers)) {
      const disclosure = screen
        .getByText(label)
        .closest(".ant-collapse-item,.qwenpaw-collapse-item");
      expect(
        disclosure?.querySelector(':scope > [role="button"]'),
      ).toHaveAttribute("aria-expanded", String(id === section));
    }
    // Searching must leave only the default compression strategy enabled.
    const checked = container.querySelectorAll(
      '[role="switch"][aria-checked="true"]',
    );
    expect(checked).toHaveLength(1);
    expect(checked[0]).toBe(
      screen.getByRole("switch", { name: "agentConfig.contextCompactEnabled" }),
    );
    expect(changed).not.toHaveBeenCalled();
  });
});

it("preserves hidden compact settings while keeping history and independent strategies editable", async () => {
  const initial = {
    context_compact_config: {
      enabled: true,
      compact_threshold_ratio: 0.67,
      reserve_threshold_ratio: 0.14,
    },
    decision_compact_config: { enabled: true },
    scroll_config: { history_retention_days: 17 },
    strategy: "scroll",
  };
  const { container } = render(
    <Form initialValues={{ light_context_config: initial }}>
      <LightContextCard maxInputLength={64000} />
    </Form>,
  );
  const auto = screen.getByRole("switch", {
    name: "agentConfig.contextCompactEnabled",
  });
  const ratio = () =>
    container.querySelector<HTMLInputElement>(
      "#light_context_config_context_compact_config_compact_threshold_ratio",
    );
  await waitFor(() => expect(ratio()?.value).toBe("67"));
  fireEvent.click(auto);
  await waitFor(() => expect(ratio()).toBeNull());
  expect(
    screen.queryByRole("switch", {
      name: "agentConfig.decisionCompactEnabled",
    }),
  ).toBeNull();
  expect(
    screen.getByRole("combobox", { name: "agentConfig.historyRetentionDays" }),
  ).toHaveValue("17");
  for (const key of ["toolResultCompactEnabled", "visualCompactEnabled"])
    expect(
      screen.getByRole("switch", { name: "agentConfig." + key }),
    ).toBeVisible();
  fireEvent.click(auto);
  await waitFor(() => expect(ratio()?.value).toBe("67"));
  expect(
    screen.getByRole("switch", { name: "agentConfig.decisionCompactEnabled" }),
  ).toHaveAttribute("aria-checked", "true");
});
