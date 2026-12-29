// @vitest-environment jsdom
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CommunityConnectionStatus } from "@/api/modules/community";
import CommunitySettings from "./index";

const mocks = vi.hoisted(() => ({
  status: vi.fn(),
  start: vi.fn(),
  connectPassword: vi.fn(),
  clearPassword: vi.fn(),
  cancel: vi.fn(),
  disconnect: vi.fn(),
  setSync: vi.fn(),
  setMessageTypes: vi.fn(),
  sync: vi.fn(),
  notify: vi.fn(),
  external: vi.fn(),
}));
vi.mock("@/api/modules/community", () => ({ communityConnectionApi: mocks }));
vi.mock("@/utils/inboxEvents", () => ({ notifyInboxChanged: mocks.notify }));
vi.mock("@/utils/openExternalLink", () => ({
  isDesktopTauriRuntime: () => false,
  openExternalLinkChecked: mocks.external,
}));
vi.mock("@/utils/pywebview", () => ({ getPyWebViewApi: () => undefined }));
vi.mock("@/components/PageHeader", () => ({ PageHeader: () => null }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, args?: Record<string, string>) =>
      [key, ...Object.values(args ?? {})].join(" "),
  }),
}));

const disconnected: CommunityConnectionStatus = {
  status: "disconnected",
  sync_enabled: false,
  messages_enabled: true,
};
const connected: CommunityConnectionStatus = {
  ...disconnected,
  status: "connected",
  sync_enabled: true,
  account: { id: "alice", display_name: "Alice" },
};
const flow = {
  flow_id: "flow-1",
  authorize_url:
    "https://platform.agentscope.io/cli/login?client_id=agentscope-platform-cli",
  expires_at: 9999999999,
};
let poll: () => void;

beforeEach(() => {
  vi.clearAllMocks();
  mocks.status.mockResolvedValue(disconnected);
  mocks.start.mockResolvedValue(flow);
  mocks.external.mockResolvedValue(undefined);
  mocks.cancel.mockResolvedValue(undefined);
  mocks.disconnect.mockResolvedValue(undefined);
  mocks.setSync.mockResolvedValue(undefined);
  const intervals = vi.spyOn(window, "setInterval");
  poll = () => {
    const callback = intervals.mock.calls.find(
      ([, delay]) => delay === 3000,
    )?.[0];
    if (typeof callback === "function") callback();
  };
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
});
afterEach(() => vi.restoreAllMocks());

describe("community account settings", () => {
  it("offers browser authorization first and discards a collapsed password draft", async () => {
    mocks.status.mockResolvedValue({
      ...disconnected,
      password_login_supported: true,
      local_login_supported: true,
    });
    render(<CommunitySettings />);
    expect(await screen.findByText("community.browserConnect")).toBeVisible();
    const toggle = screen.getByText("community.passwordTitle");
    expect(screen.queryByLabelText("community.loginPassword")).toBeNull();
    for (const control of screen.getAllByRole("switch")) {
      expect(control).toBeDisabled();
    }
    fireEvent.click(toggle);
    fireEvent.change(screen.getByLabelText("community.loginPassword"), {
      target: { value: "temporary" },
    });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(screen.getByLabelText("community.loginPassword")).toHaveValue("");
    expect(mocks.connectPassword).not.toHaveBeenCalled();
  });

  it.each(["rejected", "unreadable"] as const)(
    "opens credential recovery for %s",
    async (state) => {
      mocks.status.mockResolvedValue({
        ...disconnected,
        password_login_supported: true,
        local_login_supported: true,
        credential_state: state,
      });
      render(<CommunitySettings />);
      expect(
        await screen.findByLabelText("community.loginPassword"),
      ).toBeVisible();
    },
  );

  it("shows password login without local browser authorization and clears the password input", async () => {
    mocks.status.mockResolvedValue({
      ...disconnected,
      password_login_supported: true,
      local_login_supported: false,
    });
    mocks.connectPassword.mockResolvedValue({ connected: true });
    render(<CommunitySettings />);
    const account = await screen.findByLabelText("community.loginAccount");
    expect(screen.queryByText("community.unsupported_remote")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "community.connect" }),
    ).toBeNull();
    const password = screen.getByLabelText("community.loginPassword");
    const submit = screen.getByRole("button", {
      name: "community.saveAndConnect",
    });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(account, { target: { value: "alice@example.com" } });
    fireEvent.change(password, { target: { value: "test-password" } });
    fireEvent.click(submit);
    await waitFor(() =>
      expect(mocks.connectPassword).toHaveBeenCalledWith(
        "alice@example.com",
        "test-password",
      ),
    );
    await waitFor(() => expect((password as HTMLInputElement).value).toBe(""));
    expect(mocks.start).not.toHaveBeenCalled();
  });

  it("keeps saved passwords private and requires a new password when switching accounts", async () => {
    mocks.status.mockResolvedValue({
      ...connected,
      password_login_supported: true,
      saved_account: "alice@example.com",
      password_saved: true,
    });
    render(<CommunitySettings />);
    fireEvent.click(await screen.findByText("community.passwordTitle"));
    const account = await screen.findByLabelText("community.loginAccount");
    const password = screen.getByLabelText("community.loginPassword");
    const submit = screen.getByRole("button", {
      name: "community.saveAndConnect",
    });
    expect((password as HTMLInputElement).value).toBe("");
    expect((submit as HTMLButtonElement).disabled).toBe(false);
    fireEvent.change(account, { target: { value: "bob@example.com" } });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(password, { target: { value: "replacement" } });
    expect((submit as HTMLButtonElement).disabled).toBe(false);
    await act(async () => {
      poll();
    });
    expect((account as HTMLInputElement).value).toBe("bob@example.com");
  });

  it("retains the existing account after a rejected replacement", async () => {
    mocks.status.mockResolvedValue({
      ...connected,
      password_login_supported: true,
      saved_account: "alice@example.com",
      password_saved: true,
    });
    mocks.connectPassword.mockRejectedValue(new Error("credentials_rejected"));
    render(<CommunitySettings />);
    fireEvent.click(await screen.findByText("community.passwordTitle"));
    await screen.findByLabelText("community.loginAccount");
    const password = screen.getByLabelText("community.loginPassword");
    fireEvent.change(password, { target: { value: "wrong" } });
    fireEvent.click(
      screen.getByRole("button", { name: "community.saveAndConnect" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "communityErrors.credentialsRejected",
    );
    expect(screen.getByText("Alice")).toBeTruthy();
    expect((password as HTMLInputElement).value).toBe("");
    expect(mocks.disconnect).not.toHaveBeenCalled();
    expect(password).toHaveFocus();
    fireEvent.change(password, { target: { value: "retry" } });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("disables login until a supported connection is configured", async () => {
    mocks.status.mockResolvedValue({
      ...disconnected,
      status: "not_configured",
    });
    render(<CommunitySettings />);
    await screen.findByText("community.not_configured");
    expect(
      screen.getByRole("button", { name: "community.connect" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("switch", { name: "community.syncTitle" }),
    ).toBeDisabled();
  });

  it("pauses sync while retaining the connected account", async () => {
    mocks.status
      .mockResolvedValueOnce(connected)
      .mockResolvedValue({ ...connected, sync_enabled: false });
    render(<CommunitySettings />);
    await screen.findByText("Alice");
    fireEvent.click(
      screen.getByRole("switch", { name: "community.syncTitle" }),
    );
    await waitFor(() => expect(mocks.setSync).toHaveBeenCalledWith(false));
    await waitFor(() =>
      expect(
        screen.getByRole("switch", { name: "community.syncTitle" }),
      ).not.toBeChecked(),
    );
    expect(screen.getByText("Alice")).toBeInTheDocument();
  });

  it("ignores a stale polling response after disconnect and clears old notices", async () => {
    mocks.status.mockResolvedValue(connected);
    render(<CommunitySettings />);
    await screen.findByText("Alice");
    let finish!: (status: CommunityConnectionStatus) => void;
    mocks.status.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    act(() => poll());
    const staleSignal = mocks.status.mock.calls[
      mocks.status.mock.calls.length - 1
    ]?.[0] as AbortSignal;
    mocks.status.mockResolvedValue(disconnected);
    fireEvent.click(
      screen.getByRole("button", { name: "community.disconnect" }),
    );
    expect(mocks.disconnect).not.toHaveBeenCalled();
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("Alice")).toBeVisible();
    await waitFor(() =>
      expect(
        dialog.getByRole("button", { name: "common.cancel" }),
      ).toHaveFocus(),
    );
    const confirm = dialog.getByRole("button", {
      name: "community.disconnect",
    });
    expect(confirm.className).toContain("danger");
    fireEvent.click(confirm);
    await waitFor(() => expect(mocks.disconnect).toHaveBeenCalledTimes(1));
    expect(staleSignal.aborted).toBe(true);
    expect(mocks.notify).toHaveBeenCalledWith({ clearSources: ["community"] });
    await act(async () => finish(connected));
    expect(screen.queryByText("Alice")).not.toBeInTheDocument();
    expect(screen.getByText("community.disconnected")).toBeInTheDocument();
  });

  it("clears account-scoped notices when authorization switches accounts", async () => {
    mocks.status.mockResolvedValueOnce(connected).mockResolvedValue({
      ...connected,
      account: { id: "bob", display_name: "Bob" },
    });
    render(<CommunitySettings />);
    await screen.findByText("Alice");
    act(() => poll());
    await screen.findByText("Bob");
    expect(mocks.notify).toHaveBeenCalledWith({ clearSources: ["community"] });
  });

  it("rejects an untrusted authorization URL when reopening a flow", async () => {
    mocks.status.mockResolvedValue({
      ...disconnected,
      status: "authorizing",
      authorization: {
        ...flow,
        authorize_url: "https://user:secret@platform.agentscope.io/cli/login",
      },
    });
    render(<CommunitySettings />);
    fireEvent.click(
      await screen.findByRole("button", { name: "community.reopen" }),
    );
    expect(mocks.external).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "communityErrors.invalidAuthorization",
    );
  });

  it("does not start authorization when a popup is blocked", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    render(<CommunitySettings />);
    fireEvent.click(
      await screen.findByRole("button", { name: "community.connect" }),
    );
    expect(mocks.start).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "communityErrors.popupBlocked",
    );
  });

  it("retains the authorization popup so explicit cancellation closes it", async () => {
    const popup = {
      opener: null,
      document: document.implementation.createHTMLDocument(),
      location: { replace: vi.fn() },
      close: vi.fn(),
    };
    vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);
    mocks.status.mockResolvedValueOnce(disconnected).mockResolvedValue({
      ...disconnected,
      status: "authorizing",
      authorization: flow,
    });
    render(<CommunitySettings />);
    fireEvent.click(
      await screen.findByRole("button", { name: "community.connect" }),
    );
    await waitFor(() =>
      expect(popup.location.replace).toHaveBeenCalledWith(flow.authorize_url),
    );
    const cancel = await screen.findByRole("button", { name: /common.cancel/ });
    mocks.status.mockResolvedValue(disconnected);
    fireEvent.click(cancel);
    await waitFor(() => expect(mocks.cancel).toHaveBeenCalledWith("flow-1"));
    expect(popup.close).toHaveBeenCalled();
  });
});

it("saves message type selections independently of the master switch", async () => {
  mocks.status.mockResolvedValue(connected);
  mocks.setMessageTypes.mockResolvedValue(undefined);
  render(<CommunitySettings />);
  fireEvent.click(
    await screen.findByRole("switch", {
      name: "community.messageTypes.interactions",
    }),
  );
  await waitFor(() =>
    expect(mocks.setMessageTypes).toHaveBeenCalledWith([
      "comments",
      "mentions",
      "feedback",
      "notifications",
    ]),
  );
  expect(mocks.setSync).not.toHaveBeenCalled();
});

it("shows network failures without exposing backend responses or losing the account", async () => {
  mocks.status.mockResolvedValue({
    ...connected,
    last_error: "network_unavailable",
  });
  render(<CommunitySettings />);
  expect(
    await screen.findByText("communityErrors.network"),
  ).toBeInTheDocument();
  expect(screen.getByText("Alice")).toBeInTheDocument();
  expect(screen.queryByText("community.messagesUnavailable")).toBeNull();
  expect(
    screen.getByRole("switch", { name: "community.syncTitle" }),
  ).toBeEnabled();
});

it("keeps the last type focused, reports one failure and retries the original change", async () => {
  mocks.status.mockResolvedValue(connected);
  mocks.setMessageTypes.mockRejectedValueOnce(new Error("network_unavailable"));
  render(<CommunitySettings />);
  const last = await screen.findByRole("switch", {
    name: "community.messageTypes.notifications",
  });
  last.focus();
  fireEvent.click(last);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "community.unsaved",
  );
  expect(last).toBeChecked();
  expect(last).toHaveFocus();
  const remaining = ["comments", "mentions", "interactions", "feedback"];
  mocks.status.mockResolvedValue({ ...connected, message_types: remaining });
  fireEvent.click(last);
  await waitFor(() => expect(last).not.toBeChecked());
  expect(mocks.setMessageTypes.mock.calls).toEqual([[remaining], [remaining]]);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(last).toHaveFocus();
});

it("separates a paused saved identifier from the current name and rejects a stale clear", async () => {
  const saved = {
    ...connected,
    password_login_supported: true,
    saved_account: "demo@example.invalid",
    password_saved: true,
    credential_state: "active",
  };
  mocks.status.mockResolvedValue(saved);
  render(<CommunitySettings />);
  expect(await screen.findByText("community.passwordSaved")).toBeVisible();
  expect(screen.queryByText(/demo@example/)).toBeNull();
  mocks.status.mockResolvedValue({
    ...saved,
    account: { id: "b", display_name: "Bee" },
    credential_state: "paused",
  });
  act(() => poll());
  expect(
    await screen.findByText("community.savedFor demo@example.invalid"),
  ).toBeVisible();
  fireEvent.click(screen.getByText("community.passwordTitle"));
  expect(screen.getByText(/community.replaceImpact/)).toHaveTextContent(
    "Bee demo@example.invalid",
  );
  const clear = screen.getByRole("button", { name: "community.clearPassword" });
  fireEvent.click(clear);
  let dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("demo@example.invalid")).toBeVisible();
  expect(dialog.getByText("community.connectedAs Bee")).toBeVisible();
  fireEvent.click(dialog.getByText("common.cancel"));
  expect(clear).toHaveFocus();
  fireEvent.click(clear);
  dialog = within(await screen.findByRole("dialog"));
  mocks.status.mockResolvedValue({
    ...saved,
    saved_account: "new@example.invalid",
  });
  await act(async () => poll());
  fireEvent.click(
    dialog.getByRole("button", { name: "community.clearPassword" }),
  );
  expect(mocks.clearPassword).not.toHaveBeenCalled();
  expect(
    await screen.findByText("communityErrors.connectionChanged"),
  ).toBeVisible();
});

it("blocks disconnect after a polled account replacement", async () => {
  mocks.status.mockResolvedValue(connected);
  render(<CommunitySettings />);
  fireEvent.click(
    await screen.findByRole("button", { name: "community.disconnect" }),
  );
  const dialog = within(await screen.findByRole("dialog"));
  mocks.status.mockResolvedValue({
    ...connected,
    account: { id: "other", display_name: "Other" },
  });
  await act(async () => poll());
  fireEvent.click(dialog.getByRole("button", { name: "community.disconnect" }));
  expect(mocks.disconnect).not.toHaveBeenCalled();
  expect(await screen.findByText("Other")).toBeVisible();
});

it("does not reclaim focus after leaving a pending password submission", async () => {
  let reject!: (reason: Error) => void;
  mocks.status.mockResolvedValue({
    ...disconnected,
    password_login_supported: true,
  });
  mocks.connectPassword.mockImplementationOnce(
    () =>
      new Promise((_, fail) => {
        reject = fail;
      }),
  );
  render(
    <>
      <button>Elsewhere</button>
      <CommunitySettings />
    </>,
  );
  fireEvent.change(await screen.findByLabelText("community.loginAccount"), {
    target: { value: "test@example.invalid" },
  });
  fireEvent.change(screen.getByLabelText("community.loginPassword"), {
    target: { value: "synthetic" },
  });
  fireEvent.click(screen.getByText("community.saveAndConnect"));
  const outside = screen.getByText("Elsewhere");
  outside.focus();
  await act(async () => reject(new Error("network_unavailable")));
  expect(outside).toHaveFocus();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "communityErrors.network",
  );
});

it("dismisses an in-flight disconnect without issuing it twice or cancelling its readback", async () => {
  let finish!: () => void;
  mocks.status.mockResolvedValue(connected);
  mocks.disconnect.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
  );
  render(<CommunitySettings />);
  const trigger = await screen.findByRole("button", {
    name: "community.disconnect",
  });
  fireEvent.click(trigger);
  const dialog = within(await screen.findByRole("dialog"));
  const confirm = dialog.getByRole("button", { name: "community.disconnect" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  fireEvent.click(dialog.getByRole("button", { name: "common.close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(trigger).toBeDisabled();
  expect(mocks.disconnect).toHaveBeenCalledTimes(1);
  mocks.status.mockResolvedValue(disconnected);
  await act(async () => finish());
  expect(await screen.findByText("community.disconnected")).toBeVisible();
  expect(mocks.notify).toHaveBeenCalledWith({ clearSources: ["community"] });
});

it("keeps a readback error separate from a failed preference write", async () => {
  mocks.status
    .mockResolvedValueOnce(connected)
    .mockRejectedValueOnce(new Error("network_unavailable"))
    .mockResolvedValue({ ...connected, message_types: [] });
  render(<CommunitySettings />);
  const last = await screen.findByRole("switch", {
    name: "community.messageTypes.notifications",
  });
  fireEvent.click(last);
  expect(await screen.findByText("communityErrors.network")).toBeVisible();
  expect(screen.queryByText("community.unsaved")).toBeNull();
  fireEvent.click(screen.getByText("community.retry"));
  await waitFor(() => expect(last).not.toBeChecked());
  expect(mocks.setMessageTypes).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("communityErrors.network")).toBeNull();
});
