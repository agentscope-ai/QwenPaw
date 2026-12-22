// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CommunitySettings from "./index";

const mocks = vi.hoisted(() => ({
  status: vi.fn(),
  sync: vi.fn(),
  refreshPlatform: vi.fn(async () => connection),
  bridge: {
    status: "error" as "idle" | "syncing" | "ready" | "error",
    accountId: "alice",
    platformUrl: "https://platform.agentscope.io",
    error: "platform_unavailable",
  },
}));

const connection = {
  status: "connected" as const,
  platform_url: "https://platform.agentscope.io",
  node_id: null,
  deployment_id: "dep-1",
  account_id: "alice",
  account_name: "Alice",
  authorization_url: null,
  logged_in: true,
  transport_status: "stopped" as const,
  transport_error: null,
};

vi.mock("@/api/modules/community", () => ({
  communityConnectionApi: {
    status: mocks.status,
    start: vi.fn(),
    connectPassword: vi.fn(),
    clearPassword: vi.fn(),
    cancel: vi.fn(),
    disconnect: vi.fn(),
    setSync: vi.fn(),
    setMessageTypes: vi.fn(),
    sync: vi.fn(),
  },
}));
vi.mock("@/features/platform-access/api", () => ({
  isHostedConsole: true,
}));
vi.mock("@/features/platform-access/store", () => ({
  usePlatformAccess: (selector: (state: unknown) => unknown) =>
    selector({
      connection,
      localAccount: null,
      panel: null,
      refresh: mocks.refreshPlatform,
      open: vi.fn(),
    }),
}));
vi.mock("@/features/platform-access/unifyCommunity", () => ({
  useCommunityBridge: () => mocks.bridge,
  syncHostedCommunityAccount: mocks.sync,
}));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { error: vi.fn() },
    modal: { confirm: vi.fn() },
  }),
}));
vi.mock("@/utils/inboxEvents", () => ({ notifyInboxChanged: vi.fn() }));
vi.mock("@/utils/openExternalLink", () => ({
  isDesktopTauriRuntime: () => false,
  openExternalLinkChecked: vi.fn(),
  openExternalLink: vi.fn(),
}));
vi.mock("@/utils/pywebview", () => ({ getPyWebViewApi: () => undefined }));
vi.mock("@/components/PageHeader", () => ({ PageHeader: () => null }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

beforeEach(() => {
  vi.clearAllMocks();
  mocks.status.mockResolvedValue({
    status: "disconnected",
    sync_enabled: false,
    messages_enabled: true,
  });
  mocks.sync.mockResolvedValue(undefined);
});

describe("hosted community settings bridge", () => {
  it("shows the shared bridge error and retries the bridge", async () => {
    render(<CommunitySettings />);
    expect(
      await screen.findByText("community.platformBridgeFailed"),
    ).toBeInTheDocument();
    expect(screen.getByText("communityErrors.service")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "community.retry" }));
    await waitFor(() => expect(mocks.sync).toHaveBeenCalledWith(connection));
  });
});
