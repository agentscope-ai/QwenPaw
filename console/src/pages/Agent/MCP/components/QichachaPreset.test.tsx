import type { ReactNode, ButtonHTMLAttributes } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MCPClientInfo } from "@/api/types";
import { QichachaPreset, QICHACHA_URL } from "./QichachaPreset";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@agentscope-ai/design", () => ({
  Button: ({
    children,
    onClick,
    disabled,
    loading,
  }: ButtonHTMLAttributes<HTMLButtonElement> & { loading?: boolean }) => (
    <button disabled={disabled || loading} onClick={onClick}>
      {children}
    </button>
  ),
}));
vi.mock("antd", () => ({
  Alert: ({
    message,
    description,
    action,
  }: {
    message: ReactNode;
    description?: ReactNode;
    action?: ReactNode;
  }) => (
    <div>
      {message}
      {description}
      {action}
    </div>
  ),
}));
vi.mock("@/components/interaction/SharedModal", () => ({
  SharedModal: ({ open, children }: { open: boolean; children: ReactNode }) =>
    open ? <div>{children}</div> : null,
}));
vi.mock("./MCPOAuthSection", () => ({
  MCPOAuthSection: ({
    clientKey,
    url,
    oauthEnabled,
  }: {
    clientKey: string;
    url: string;
    oauthEnabled: boolean;
  }) => (
    <div data-testid="oauth">
      {JSON.stringify({ clientKey, url, oauthEnabled })}
    </div>
  ),
}));

const client = (
  key: string,
  url = QICHACHA_URL,
  transport = "streamable_http",
) => ({ key, url, transport }) as MCPClientInfo;

describe("Qichacha preset", () => {
  const createClient = vi.fn();
  const onRefresh = vi.fn();
  const show = (clients: MCPClientInfo[] = [], readOnly = false) =>
    render(
      <QichachaPreset
        clients={clients}
        readOnly={readOnly}
        createClient={createClient}
        onRefresh={onRefresh}
      />,
    );
  beforeEach(() => {
    vi.resetAllMocks();
    createClient.mockResolvedValue(true);
  });

  it("creates one credential-free unified connection and opens native OAuth", async () => {
    show();
    fireEvent.click(screen.getByText("mcp.qichacha.add"));
    await screen.findByTestId("oauth");
    expect(createClient).toHaveBeenCalledTimes(1);
    expect(createClient).toHaveBeenCalledWith("qcc-company", {
      name: "mcp.qichacha.name",
      description: "mcp.qichacha.description",
      transport: "streamable_http",
      url: QICHACHA_URL,
      command: "",
      headers: {},
      enabled: true,
    });
    expect(screen.getByTestId("oauth").textContent).toContain(
      '"oauthEnabled":true',
    );
  });
  it("reuses a matching resource under a custom name without changing its settings", async () => {
    show([client("my-company")]);
    fireEvent.click(screen.getByText("mcp.qichacha.manage"));
    expect(screen.getByTestId("oauth").textContent).toContain("my-company");
    expect(createClient).not.toHaveBeenCalled();
  });
  it("does not overwrite a same-name different endpoint or reuse a different transport", async () => {
    show([
      client("qcc-company", "https://example.org/mcp"),
      client("qcc-company-2", QICHACHA_URL, "sse"),
    ]);
    fireEvent.click(screen.getByText("mcp.qichacha.add"));
    await screen.findByTestId("oauth");
    expect(createClient.mock.calls[0][0]).toBe("qcc-company-3");
  });
  it("blocks mutations when management is unavailable", () => {
    show([], true);
    fireEvent.click(screen.getByText("mcp.qichacha.add"));
    expect(createClient).not.toHaveBeenCalled();
  });
  it("shows failure without opening authorization for an unsaved connection", async () => {
    createClient.mockResolvedValue(false);
    show();
    fireEvent.click(screen.getByText("mcp.qichacha.add"));
    await screen.findByText("mcp.createError");
    expect(screen.queryByTestId("oauth")).toBeNull();
  });
  it("prevents duplicate requests and ignores completion after an agent unmount", async () => {
    let resolve!: (value: boolean) => void;
    createClient.mockReturnValue(
      new Promise<boolean>((r) => {
        resolve = r;
      }),
    );
    const view = show();
    const button = screen.getByText("mcp.qichacha.add");
    fireEvent.click(button);
    fireEvent.click(button);
    expect(createClient).toHaveBeenCalledTimes(1);
    view.unmount();
    resolve(true);
    await waitFor(() => expect(screen.queryByTestId("oauth")).toBeNull());
  });
});
