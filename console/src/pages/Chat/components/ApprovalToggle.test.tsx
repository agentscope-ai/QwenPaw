import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { request } from "@/api/request";
import { notifyProjectDirectoryChanged } from "@/features/project-directory/projectDirectoryChangeEvent";
import { migrateChatSessionPreferences } from "../chatSessionPreferences";
import { renderWithProviders } from "@/test/common_setup";
import ApprovalLevelToggle from "./ApprovalLevelToggle";
import BackendApprovalToggle from "./BackendApprovalToggle";

const { mockUseIsMobile } = vi.hoisted(() => ({
  mockUseIsMobile: vi.fn(() => false),
}));

vi.mock("@/api/request", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/request")>()),
  request: vi.fn(),
}));

vi.mock("../../../hooks/useIsMobile", () => ({
  useIsMobile: mockUseIsMobile,
}));

describe("compact approval controls", () => {
  beforeEach(() => {
    localStorage.clear();
    mockUseIsMobile.mockReturnValue(false);
  });

  it("keeps draft preferences isolated when navigating to another Agent or existing Chat", () => {
    const changed = vi.fn();
    localStorage.setItem("approval_level-draft:a", "OFF");
    localStorage.setItem(
      "approval_level-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
      "STRICT",
    );
    const props = {
      runningConfigApprovalLevel: "AUTO" as const,
      onChange: changed,
    };
    const view = renderWithProviders(
      <ApprovalLevelToggle {...props} sessionId="draft:a" />,
    );
    expect(changed).toHaveBeenLastCalledWith("OFF");
    view.rerender(
      <ApprovalLevelToggle
        {...props}
        sessionId="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
      />,
    );
    expect(changed).toHaveBeenLastCalledWith("STRICT");
    expect(localStorage.getItem("approval_level-draft:a")).toBe("OFF");
    view.rerender(<ApprovalLevelToggle {...props} sessionId="draft:b" />);
    expect(changed).toHaveBeenLastCalledWith(null);
  });

  it("moves both approval settings only on confirmed creation and preserves destination overrides", () => {
    localStorage.setItem("approval_level-draft:a", "SMART");
    localStorage.setItem("approval_level-draft:b", "STRICT");
    localStorage.setItem("harness-approval-codex-draft:a", "manual");
    migrateChatSessionPreferences("draft:a", "created-chat", "codex");
    expect(localStorage.getItem("approval_level-created-chat")).toBe("SMART");
    expect(localStorage.getItem("harness-approval-codex-created-chat")).toBe(
      "manual",
    );
    expect(localStorage.getItem("approval_level-draft:a")).toBeNull();
    expect(localStorage.getItem("approval_level-draft:b")).toBe("STRICT");
    localStorage.setItem("approval_level-draft:a", "OFF");
    migrateChatSessionPreferences("draft:a", "created-chat", "codex");
    expect(localStorage.getItem("approval_level-created-chat")).toBe("SMART");
  });

  it.each([
    [false, "AUTO", "STRICT"],
    [true, "AUTO", "STRICT"],
    [false, undefined, "AUTO"],
  ] as const)(
    "distinguishes the selected permission from the Agent default (mobile=%s, %s)",
    async (mobile, selected, defaultLevel) => {
      mockUseIsMobile.mockReturnValue(mobile);
      if (selected) localStorage.setItem("approval_level-existing", "OFF");
      const user = userEvent.setup();
      const save = vi.fn();
      const changed = vi.fn();
      renderWithProviders(
        <ApprovalLevelToggle
          sessionId="existing"
          runningConfigApprovalLevel={defaultLevel}
          sessionControl={{ selected, save, disabled: false }}
          onChange={changed}
        />,
      );
      await user.click(screen.getByText(selected ?? defaultLevel));
      const badge = await screen.findByText("agent.backend.defaultBadge");
      expect(badge.parentElement).toHaveTextContent(defaultLevel);
      await user.click(screen.getByText("SMART"));
      expect(save).toHaveBeenCalledWith("SMART");
      expect(changed).toHaveBeenLastCalledWith(selected ?? null);
    },
  );

  it("renders only the QwenPaw approval icon", () => {
    const { container } = renderWithProviders(
      <ApprovalLevelToggle
        compact
        onChange={vi.fn()}
        runningConfigApprovalLevel="AUTO"
        sessionId="compact-test"
      />,
    );

    const trigger = container.querySelector<HTMLElement>("[aria-label]");
    expect(trigger).not.toBeNull();
    expect(trigger?.textContent).toBe("");
    expect(trigger?.querySelectorAll("svg")).toHaveLength(1);
  });

  it.each([false, true])(
    "explains chat scope before choosing a permission (mobile=%s)",
    async (mobile) => {
      mockUseIsMobile.mockReturnValue(mobile);
      const user = userEvent.setup();
      const save = vi.fn();
      renderWithProviders(
        <BackendApprovalToggle
          backend="codex"
          sessionId="test"
          onChange={vi.fn()}
          sessionControl={{ selected: "unavailable", save }}
          presets={["Read", "Write"].map((name) => ({
            id: name,
            name,
            description: `${name} files`,
            settings: {},
          }))}
        />,
      );
      await user.click(screen.getByText("harnessSettings.choosePermission"));
      // jsdom does not position Ant's animated portal. Check the menu
      // content and exercise the selection in both the menu and drawer.
      expect(
        await screen.findByText("harnessSettings.permissionScope"),
      ).toBeInTheDocument();
      expect(save).not.toHaveBeenCalled();
      await user.click(screen.getByText("Write"));
      expect(save).toHaveBeenCalledWith("Write");
    },
  );

  it("shows the runtime permission without setting it or reusing a previous project's reply", async () => {
    const save = vi.fn();
    const scope = {
      kind: "session",
      sessionId: "draft",
      agentId: "agent",
    } as const;
    const props = {
      backend: "codex",
      sessionId: "draft",
      onChange: vi.fn(),
      presets: [
        {
          id: "ask",
          mode: "workspace-ask",
          name: "Ask",
          description: "Ask",
          settings: {},
        },
      ],
    };
    let late!: (data: { mode: string }) => void;
    vi.mocked(request)
      .mockResolvedValueOnce({ mode: "read-only" })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            late = resolve;
          }),
      )
      .mockResolvedValueOnce({ mode: "workspace-ask" });
    const control = { selected: "inherited", inherited: true, scope, save };
    const view = renderWithProviders(
      <BackendApprovalToggle {...props} sessionControl={control} />,
    );
    expect(
      await screen.findByRole("button", { name: "harnessSettings.readOnly" }),
    ).toHaveTextContent("harnessSettings.readOnly");
    act(() => notifyProjectDirectoryChanged(scope));
    act(() => notifyProjectDirectoryChanged(scope));
    await screen.findByText("Ask");
    await act(async () => late({ mode: "read-only" }));
    expect(screen.getByText("Ask")).toBeInTheDocument();
    expect(save).not.toHaveBeenCalled();
    expect(props.onChange).not.toHaveBeenCalled();
    view.rerender(
      <BackendApprovalToggle
        {...props}
        sessionControl={{ ...control, selected: "ask", inherited: false }}
      />,
    );
    expect(request).toHaveBeenCalledTimes(3);
  });

  it("renders only the harness approval icon", () => {
    const { container } = renderWithProviders(
      <BackendApprovalToggle
        backend="third-party"
        compact
        onChange={vi.fn()}
        presets={[
          {
            id: "auto",
            name: "Automatic",
            description: "Automatic approval",
            settings: {},
          },
        ]}
        sessionId="compact-test"
      />,
    );

    const trigger = container.querySelector<HTMLElement>("[aria-label]");
    expect(trigger).not.toBeNull();
    expect(trigger?.textContent).toBe("");
    expect(trigger?.querySelectorAll("svg")).toHaveLength(1);
  });

  it("uses a bottom drawer for QwenPaw approval on mobile", async () => {
    mockUseIsMobile.mockReturnValue(true);
    const user = userEvent.setup();
    renderWithProviders(
      <ApprovalLevelToggle
        compact
        onChange={vi.fn()}
        runningConfigApprovalLevel="AUTO"
        sessionId="mobile-test"
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "agentConfig.toolExecutionLevelTitle",
    });
    await user.click(trigger);

    expect(
      await screen.findByRole("dialog", {
        name: "agentConfig.toolExecutionLevelTitle",
      }),
    ).toBeInTheDocument();
    expect(document.querySelector(".ant-dropdown")).not.toBeInTheDocument();

    const offOption = document.querySelector<HTMLElement>('[data-level="OFF"]');
    expect(offOption).not.toBeNull();
    await user.click(offOption!);

    expect(localStorage.getItem("approval_level-mobile-test")).toBe("OFF");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  it("shows only the approval mode title in the tooltip", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <ApprovalLevelToggle
        onChange={vi.fn()}
        runningConfigApprovalLevel="AUTO"
        sessionId="tooltip-test"
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "agentConfig.toolExecutionLevelTitle",
    });
    await user.hover(trigger);

    expect(
      await screen.findByText("agentConfig.toolExecutionLevelTooltip"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("agentConfig.toolExecutionLevelTitle"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("agentConfig.toolExecutionLevel.autoDesc"),
    ).not.toBeInTheDocument();
  });

  it("offers decision mode when configured without requiring the former session switch", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    const view = renderWithProviders(
      <ApprovalLevelToggle
        decisionModelConfigured={false}
        onChange={changed}
        runningConfigApprovalLevel="AUTO"
        sessionId="decision-gate"
      />,
    );
    await user.click(
      screen.getByRole("button", {
        name: "agentConfig.toolExecutionLevelTitle",
      }),
    );
    const mode = await screen.findByText("JEV");
    await user.hover(mode);
    expect(
      await screen.findByText(
        "agentConfig.toolExecutionLevel.jevRequiresDecision",
      ),
    ).toBeInTheDocument();
    await user.click(mode);
    expect(localStorage.getItem("approval_level-decision-gate")).toBeNull();
    expect(changed).not.toHaveBeenCalledWith("JEV");

    view.rerender(
      <ApprovalLevelToggle
        decisionModelConfigured
        onChange={changed}
        runningConfigApprovalLevel="AUTO"
        sessionId="decision-gate"
      />,
    );
    await user.click(
      screen.getByRole("button", {
        name: "agentConfig.toolExecutionLevelTitle",
      }),
    );
    await user.click(await screen.findByText("JEV"));
    expect(localStorage.getItem("approval_level-decision-gate")).toBe("JEV");
    expect(changed).toHaveBeenCalledWith("JEV");
  });

  it("uses manual approval when the configured decision model is unavailable", () => {
    const changed = vi.fn();
    localStorage.setItem("approval_level-unavailable-decision", "JEV");
    renderWithProviders(
      <ApprovalLevelToggle
        decisionModelConfigured={false}
        onChange={changed}
        runningConfigApprovalLevel="AUTO"
        sessionId="unavailable-decision"
      />,
    );
    expect(localStorage.getItem("approval_level-unavailable-decision")).toBe(
      "JEV",
    );
    expect(changed).toHaveBeenLastCalledWith("STRICT");
  });

  it("preserves a saved decision mode while its setting is unknown", () => {
    const changed = vi.fn();
    localStorage.setItem("approval_level-pending-decision", "JEV");
    renderWithProviders(
      <ApprovalLevelToggle
        onChange={changed}
        runningConfigApprovalLevel="AUTO"
        sessionId="pending-decision"
      />,
    );
    expect(localStorage.getItem("approval_level-pending-decision")).toBe("JEV");
    expect(changed).toHaveBeenLastCalledWith("JEV");
  });

  it("uses a bottom drawer for harness approval on mobile", async () => {
    mockUseIsMobile.mockReturnValue(true);
    const user = userEvent.setup();
    renderWithProviders(
      <BackendApprovalToggle
        backend="third-party"
        compact
        onChange={vi.fn()}
        presets={[
          {
            id: "auto",
            name: "Automatic",
            description: "Automatic approval",
            settings: {},
          },
          {
            id: "manual",
            name: "Manual",
            description: "Ask before running tools",
            settings: { ask: true },
          },
        ]}
        sessionId="mobile-test"
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "agent.backend.approvalMode · Automatic approval",
    });
    await user.click(trigger);

    expect(
      await screen.findByRole("dialog", {
        name: "agent.backend.approvalMode",
      }),
    ).toBeInTheDocument();
    expect(document.querySelector(".ant-dropdown")).not.toBeInTheDocument();

    const manualOption = document.querySelector<HTMLElement>(
      '[data-preset-id="manual"]',
    );
    expect(manualOption).not.toBeNull();
    await user.click(manualOption!);

    expect(
      localStorage.getItem("harness-approval-third-party-mobile-test"),
    ).toBe("manual");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });
});
