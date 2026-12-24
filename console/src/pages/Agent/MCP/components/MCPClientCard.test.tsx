import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type React from "react";
import type { MCPClientInfo } from "@/api/types";
import { MCPClientCard } from "./MCPClientCard";

const confirm = vi.hoisted(() => vi.fn());
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@agentscope-ai/design", async () => vi.importActual("antd"));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { destroy: vi.fn(), error: vi.fn() },
    modal: { confirm },
  }),
}));
vi.mock("@/components/interaction/ServiceCard", () => ({
  ServiceCard: ({
    onConfigure,
    disabled,
    actions,
  }: {
    onConfigure: () => void;
    disabled?: boolean;
    actions?: React.ReactNode;
  }) => (
    <div>
      <button disabled={disabled} onClick={onConfigure}>
        Configure connection
      </button>
      {actions}
    </div>
  ),
}));
vi.mock("./MCPAccessModal", () => ({ MCPAccessModal: () => null }));
vi.mock("./MCPOAuthSection", () => ({ MCPOAuthSection: () => null }));

const client: MCPClientInfo = {
  key: "filesystem",
  name: "Filesystem",
  description: "",
  enabled: false,
  transport: "stdio",
  url: "",
  headers: {},
  command: "node",
  args: [],
  env: {},
  cwd: "",
  http_timeout: null,
  tools: null,
  oauth_status: null,
  access_summary: { default_effect: "deny", overrides_count: 0 },
};

describe("MCP connection draft dismissal", () => {
  it("can discard invalid JSON and reopen the saved connection", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    render(
      <MCPClientCard
        client={client}
        onToggle={vi.fn()}
        onDelete={vi.fn()}
        onUpdate={onUpdate}
        onUpdatePolicy={vi.fn().mockResolvedValue(true)}
      />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    fireEvent.change(screen.getByRole("textbox", { name: "JSON" }), {
      target: { value: "{" },
    });
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
    expect(onUpdate).not.toHaveBeenCalled();
    await act(async () => confirm.mock.calls[0][0].onCancel());
    expect(screen.getByRole("textbox", { name: "JSON" })).toHaveValue("{");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    await act(async () => confirm.mock.calls[1][0].onOk());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(client.name);
    expect(screen.getByLabelText("mcp.form.command")).toHaveValue(
      client.command,
    );
    expect(onUpdate).not.toHaveBeenCalled();
  });
});

const legacyClient = {
  ...client,
  transport: "streamable_http" as const,
  url: "https://old.example/mcp",
  protocol_mode: "legacy" as const,
};

describe("MCP protocol mode autosave", () => {
  it.each([
    ["name", "Renamed"],
    ["url", "https://old.example:443/other"],
    ["url", "https://other.example/mcp"],
  ])(
    "does not reselect legacy on ordinary %s edit to %s",
    async (field, value) => {
      const onUpdate = vi.fn().mockResolvedValue(true);
      render(
        <MCPClientCard
          client={legacyClient}
          onToggle={vi.fn()}
          onDelete={vi.fn()}
          onUpdate={onUpdate}
          onUpdatePolicy={vi.fn().mockResolvedValue(true)}
        />,
      );
      fireEvent.click(
        screen.getByRole("button", { name: "Configure connection" }),
      );
      fireEvent.change(screen.getByLabelText(`mcp.form.${field}`), {
        target: { value },
      });
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await waitFor(() => expect(onUpdate).toHaveBeenCalled());
      expect(onUpdate.mock.calls[0][1]).toMatchObject({ [field]: value });
      expect(onUpdate.mock.calls[0][1]).not.toHaveProperty("protocol_mode");
    },
  );

  it("does not send legacy when the ordinary editor changes transport", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    render(
      <MCPClientCard
        client={legacyClient}
        onToggle={vi.fn()}
        onDelete={vi.fn()}
        onUpdate={onUpdate}
        onUpdatePolicy={vi.fn().mockResolvedValue(true)}
      />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    fireEvent.click(screen.getByText("SSE"));
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(onUpdate).toHaveBeenCalled());
    expect(onUpdate.mock.calls[0][1]).toMatchObject({ transport: "sse" });
    expect(onUpdate.mock.calls[0][1]).not.toHaveProperty("protocol_mode");
  });

  it("drops a stale JSON mode when the form changes the endpoint", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    render(
      <MCPClientCard
        client={legacyClient}
        onToggle={vi.fn()}
        onDelete={vi.fn()}
        onUpdate={onUpdate}
        onUpdatePolicy={vi.fn().mockResolvedValue(true)}
      />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    fireEvent.change(screen.getByRole("textbox", { name: "JSON" }), {
      target: { value: JSON.stringify(legacyClient) },
    });
    fireEvent.click(screen.getByRole("button", { name: "common.configure" }));
    const url = "https://new.example/mcp";
    fireEvent.change(screen.getByLabelText("mcp.form.url"), {
      target: { value: url },
    });
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(onUpdate).toHaveBeenCalled());
    const updated = onUpdate.mock.calls[onUpdate.mock.calls.length - 1][1];
    expect(updated).toMatchObject({ url });
    expect(updated).not.toHaveProperty("protocol_mode");
  });

  it("permits an explicit protocol selection in the JSON editor", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    render(
      <MCPClientCard
        client={legacyClient}
        onToggle={vi.fn()}
        onDelete={vi.fn()}
        onUpdate={onUpdate}
        onUpdatePolicy={vi.fn().mockResolvedValue(true)}
      />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    const json = screen.getByRole("textbox", { name: "JSON" });
    expect(JSON.parse((json as HTMLTextAreaElement).value)).not.toHaveProperty(
      "protocol_mode",
    );
    fireEvent.change(json, {
      target: {
        value: JSON.stringify({
          ...legacyClient,
          url: "https://other.example/mcp",
          protocol_mode: "legacy",
        }),
      },
    });
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(onUpdate).toHaveBeenCalled());
    expect(onUpdate.mock.calls[0][1]).toMatchObject({
      url: "https://other.example/mcp",
      protocol_mode: "legacy",
    });
  });
});
