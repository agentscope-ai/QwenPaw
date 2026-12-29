import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test/common_setup";
import { AgentGallery } from "./AgentGallery";
import type { AgentSummary } from "@/api/types/agents";
vi.mock("ahooks", async (importOriginal) => ({
  ...(await importOriginal<typeof import("ahooks")>()),
  useSize: () => ({ width: 390, height: 844 }),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
async function menuAction(name: string, action: string) {
  fireEvent.click(
    screen.getByRole("button", { name: "agent.directory.more " + name }),
  );
  return screen.findByRole("menuitem", { name: action });
}
describe("AgentGallery", () => {
  it("keeps default-agent protections while allowing copying from the row", async () => {
    const copy = vi.fn();
    renderWithProviders(
      <AgentGallery
        agents={[
          {
            id: "default",
            name: "Default",
            description: "Description",
            workspace_dir: "/workspace",
            enabled: true,
            backend: "qwenpaw",
            startup_status: "running",
          } as AgentSummary,
        ]}
        loading={false}
        reordering={false}
        onEdit={vi.fn()}
        onCopy={copy}
        onDelete={vi.fn()}
        onToggle={vi.fn()}
        onPin={vi.fn()}
        onReorder={vi.fn()}
      />,
    );
    for (const key of [
      "common.edit",
      "common.disable",
      "common.delete",
      "agent.pinAgent",
      "agent.dragHandleTooltip",
      "agent.directory.more",
    ])
      expect(
        screen.queryByRole("button", { name: new RegExp(key) }),
      ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Default" }));
    await waitFor(() => expect(screen.getByText("Description")).toBeVisible());
    fireEvent.keyDown(screen.getByRole("dialog"), {
      key: "Escape",
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(
      screen.getByRole("button", { name: "common.copy Default" }),
    );
    expect(copy).toHaveBeenCalledWith(
      expect.objectContaining({ id: "default" }),
    );
  });
  it("keeps pin actions and backend identities in the active gallery", async () => {
    const onPin = vi.fn();
    renderWithProviders(
      <AgentGallery
        agents={[
          { id: "native", name: "Native", backend: "qwenpaw", pinned: false },
          { id: "external", name: "External", backend: "codex", pinned: true },
        ].map(
          (agent) =>
            ({
              ...agent,
              description: "",
              workspace_dir: "",
              enabled: true,
            }) as AgentSummary,
        )}
        loading={false}
        reordering={false}
        onEdit={vi.fn()}
        onCopy={vi.fn()}
        onDelete={vi.fn()}
        onToggle={vi.fn()}
        onPin={onPin}
        onReorder={vi.fn()}
      />,
    );
    expect(screen.getByText("QwenPaw")).toBeVisible();
    expect(screen.getByText("agent.pinned")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "common.copy Native" }),
    ).toBeNull();
    expect(screen.getAllByText("codex").length).toBeGreaterThan(0);
    fireEvent.click(await menuAction("Native", "agent.pinAgent"));
    expect(onPin).toHaveBeenLastCalledWith("native", false);
    fireEvent.click(await menuAction("External", "agent.unpinAgent"));
    expect(onPin).toHaveBeenLastCalledWith("external", true);
  });

  it("uses the latest action callback after a parent rerender", async () => {
    const firstCopy = vi.fn();
    const nextCopy = vi.fn();
    const agent = {
      id: "sample",
      name: "Sample",
      description: "",
      workspace_dir: "/sample",
      enabled: true,
      backend: "qwenpaw",
    } as AgentSummary;
    const props = {
      agents: [agent],
      loading: false,
      reordering: false,
      onEdit: vi.fn(),
      onDelete: vi.fn(),
      onToggle: vi.fn(),
      onPin: vi.fn(),
      onReorder: vi.fn(),
    };
    const view = renderWithProviders(
      <AgentGallery {...props} onCopy={firstCopy} />,
    );
    view.rerender(<AgentGallery {...props} onCopy={nextCopy} />);
    fireEvent.click(await menuAction("Sample", "common.copy"));
    expect(firstCopy).not.toHaveBeenCalled();
    expect(nextCopy).toHaveBeenCalledWith(agent);
  });

  it("distinguishes enabled and disabled cards and actions", () => {
    const agents = [
      {
        id: "enabled",
        name: "Enabled",
        enabled: true,
        startup_status: "running",
      },
      {
        id: "disabled",
        name: "Disabled",
        enabled: false,
        startup_status: "starting",
      },
    ].map(
      (agent) =>
        ({
          ...agent,
          description: "",
          workspace_dir: "",
          backend: "qwenpaw",
        }) as AgentSummary,
    );

    renderWithProviders(
      <AgentGallery
        agents={agents}
        loading={false}
        reordering={false}
        onEdit={vi.fn()}
        onCopy={vi.fn()}
        onDelete={vi.fn()}
        onToggle={vi.fn()}
        onPin={vi.fn()}
        onReorder={vi.fn()}
      />,
    );

    expect(
      document.querySelector('[data-agent-status="running"]'),
    ).not.toBeNull();
    expect(
      document.querySelector('[data-agent-status="disabled"]'),
    ).not.toBeNull();
    expect(
      screen.getByRole("button", { name: "common.disable Enabled" }),
    ).toHaveTextContent("common.disable");
    expect(
      screen.getByRole("button", { name: "common.enable Disabled" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "common.enable Disabled" }),
    ).toHaveTextContent("common.enable");
  });
  it("retains duplicate identity through filtering and retries only the original target", async () => {
    const agents = ["one", "two"].map(
      (id) =>
        ({
          id,
          name: "Same",
          enabled: true,
          backend: "qwenpaw",
          startup_status: "running",
        }) as AgentSummary,
    );
    const toggle = vi
      .fn()
      .mockRejectedValueOnce(new Error('Offline - {"detail":"Offline"}'))
      .mockResolvedValue(undefined);
    renderWithProviders(
      <AgentGallery
        agents={agents}
        loading={false}
        reordering={false}
        onEdit={vi.fn()}
        onCopy={vi.fn()}
        onDelete={vi.fn()}
        onToggle={toggle}
        onPin={vi.fn()}
        onReorder={vi.fn()}
      />,
    );
    const search = screen.getByPlaceholderText("agent.directory.search");
    fireEvent.change(search, { target: { value: "two" } });
    expect(
      screen.getByRole("button", { name: /^Same\s*· two$/ }),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Same\s*· one$/ })).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "common.disable Same · two" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "common.disable" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(/^Offline$/);
    fireEvent.click(
      await screen.findByRole("button", {
        name: /^(loading )?agent\.directory\.retry$/,
      }),
    );
    await waitFor(() =>
      expect(toggle.mock.calls).toEqual([
        ["two", true],
        ["two", true],
      ]),
    );
  });
  it.each(["pending", "starting"])(
    "locks %s controls but leaves editing and copying available",
    async (startup_status) => {
      const onCopy = vi.fn();
      const agent = {
        id: startup_status,
        name: startup_status,
        enabled: true,
        backend: "qwenpaw",
        startup_status,
      } as AgentSummary;
      renderWithProviders(
        <AgentGallery
          agents={[agent]}
          loading={false}
          reordering={false}
          onEdit={vi.fn()}
          onCopy={onCopy}
          onDelete={vi.fn()}
          onToggle={vi.fn()}
          onPin={vi.fn()}
          onReorder={vi.fn()}
        />,
      );

      expect(
        screen.getByRole("button", { name: "common.disable " + agent.name }),
      ).toBeDisabled();
      expect(
        screen.getByRole("button", { name: "common.edit " + agent.name }),
      ).toBeEnabled();
      const copy = await menuAction(agent.name, "common.copy");
      expect(copy).not.toHaveAttribute("aria-disabled", "true");
      fireEvent.click(copy);
      expect(onCopy).toHaveBeenCalledWith(agent);
    },
  );
});
