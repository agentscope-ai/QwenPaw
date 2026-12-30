// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PlatformMobileButton } from "./PlatformAccess";
import { usePlatformAccess } from "./store";

const api = vi.hoisted(() => ({
  status: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  reconnect: vi.fn(),
  bind: vi.fn(),
  nodes: vi.fn(),
  nodeStatus: vi.fn(),
  disconnect: vi.fn(),
  mobile: vi.fn(),
  mobileStatus: vi.fn(),
  approve: vi.fn(),
  cancel: vi.fn(),
}));

const mode = vi.hoisted(() => ({ accessMode: "hosted" }));
vi.mock("./mode", () => mode);
vi.mock("./api", () => ({
  platformAccessApi: api,
}));
vi.mock("../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { warning: vi.fn() },
  }),
}));
vi.mock("../../components/interaction/SharedModal", () => ({
  SharedModal: ({
    open,
    children,
  }: {
    open: boolean;
    children: React.ReactNode;
  }) => (open ? <div>{children}</div> : null),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));

beforeEach(() => {
  vi.clearAllMocks();
  mode.accessMode = "hosted";
  usePlatformAccess.setState({ connection: null, panel: null });
  api.status.mockRejectedValue(new Error("Invalid Platform session"));
});

describe("hosted platform access", () => {
  it("opens mobile access without local account actions or Relay", async () => {
    api.status.mockResolvedValue({
      status: "connected",
      logged_in: true,
      node_id: null,
      deployment_id: "cloud",
      account_name: "Cloud user",
      transport_status: "stopped",
    });
    api.mobile.mockResolvedValue({
      request_id: "scan",
      url: "https://platform.test/m/#ticket=scan",
      expires_at: Date.now() / 1000 + 60,
    });
    api.cancel.mockResolvedValue(undefined);
    usePlatformAccess.getState().open("account");
    const view = render(<PlatformMobileButton />);
    await waitFor(() => expect(api.mobile).toHaveBeenCalledOnce());
    expect(screen.queryByText("platformAccess.nodeOffline")).toBeNull();
    expect(screen.queryByLabelText("platformAccess.signOut")).toBeNull();
    expect(api.nodes).not.toHaveBeenCalled();
    expect(api.bind).not.toHaveBeenCalled();
    view.unmount();
    expect(api.cancel).toHaveBeenCalledWith("scan");
  });

  it("offers a session recheck instead of local login when hosted session fails", async () => {
    render(<PlatformMobileButton />);
    fireEvent.click(
      screen.getByRole("button", { name: "platformAccess.addToPhone" }),
    );
    expect(
      await screen.findByText("platformAccess.reopenHosted"),
    ).toBeInTheDocument();
    const recheck = screen.getByRole("button", {
      name: "platformAccess.recheck",
    });
    expect(
      screen.queryByRole("button", { name: "platformAccess.signIn" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "platformAccess.signInAgain" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "platformAccess.signOut" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "platformAccess.disconnectThis" }),
    ).toBeNull();
    await waitFor(() => expect(api.status).toHaveBeenCalled());
    const initialCalls = api.status.mock.calls.length;
    fireEvent.click(recheck);
    await waitFor(() =>
      expect(api.status.mock.calls.length).toBeGreaterThan(initialCalls),
    );
    expect(api.login).not.toHaveBeenCalled();
    expect(api.mobile).not.toHaveBeenCalled();
  });
});

it("retries saving this device even when it occupies the last slot", async () => {
  mode.accessMode = "local";
  api.status.mockResolvedValue({
    status: "not_connected",
    logged_in: true,
    node_id: null,
    pending_node_id: "pending",
  });
  api.nodes.mockResolvedValue({
    quota: { used: 1, limit: 1, can_bind: false },
    nodes: [{ id: "pending", name: "Office", created_at: "2026-01-02" }],
  });
  api.nodeStatus.mockResolvedValue({});
  usePlatformAccess.getState().open("account");
  render(<PlatformMobileButton />);
  await screen.findByText("Office");
  expect(screen.queryByText("platformAccess.freeSlot")).toBeNull();
  expect(screen.getByText("platformAccess.thisDevice")).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: /platformAccess\.retryBind/ }),
  );
  await waitFor(() => expect(api.bind).toHaveBeenCalledOnce());
  expect(api.mobile).not.toHaveBeenCalled();
});
