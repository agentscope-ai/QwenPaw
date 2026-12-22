import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  status: vi.fn(),
  connectPlatform: vi.fn(),
  communitySession: vi.fn(),
}));

vi.mock("../../api/modules/community", () => ({
  communityConnectionApi: {
    status: mocks.status,
    connectPlatform: mocks.connectPlatform,
  },
}));
vi.mock("./api", () => ({
  isHostedConsole: true,
  hostedPlatformBaseUrl: () => "https://platform.agentscope.io",
  platformAccessApi: { communitySession: mocks.communitySession },
}));

import {
  COMMUNITY_ACCOUNT_CHANGED_EVENT,
  resetCommunityBridge,
  syncHostedCommunityAccount,
  useCommunityBridge,
} from "./unifyCommunity";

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

beforeEach(() => {
  vi.clearAllMocks();
  resetCommunityBridge();
  mocks.communitySession.mockResolvedValue({
    access_token: "access",
    refresh_token: "refresh",
    expires_in: 3600,
    token_type: "Bearer",
  });
  mocks.connectPlatform.mockResolvedValue({ connected: true });
});

describe("syncHostedCommunityAccount", () => {
  it("links community and notifies community surfaces once", async () => {
    const changed = vi.fn();
    window.addEventListener(COMMUNITY_ACCOUNT_CHANGED_EVENT, changed);
    try {
      mocks.status.mockResolvedValue({
        status: "disconnected",
        sync_enabled: false,
        messages_enabled: true,
      });
      await syncHostedCommunityAccount(connection);
      expect(mocks.connectPlatform).toHaveBeenCalledWith({
        access_token: "access",
        refresh_token: "refresh",
        expires_in: 3600,
        token_type: "Bearer",
        platform_url: "https://platform.agentscope.io",
      });
      expect(useCommunityBridge.getState()).toMatchObject({
        status: "ready",
        accountId: "alice",
        platformUrl: "https://platform.agentscope.io",
        error: null,
      });
      expect(changed).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(COMMUNITY_ACCOUNT_CHANGED_EVENT, changed);
    }
  });

  it("does not mint another token when the same Platform account is linked", async () => {
    mocks.status.mockResolvedValue({
      status: "connected",
      sync_enabled: true,
      messages_enabled: true,
      managed_by_platform: true,
      platform_url: "https://platform.agentscope.io",
      account: { id: "alice", display_name: "Alice" },
    });
    await syncHostedCommunityAccount(connection);
    expect(mocks.communitySession).not.toHaveBeenCalled();
    expect(mocks.connectPlatform).not.toHaveBeenCalled();
    expect(useCommunityBridge.getState().status).toBe("ready");
  });

  it("records a failed bridge and allows a retry to succeed", async () => {
    mocks.status.mockRejectedValueOnce(new Error("bridge offline"));
    await expect(syncHostedCommunityAccount(connection)).rejects.toThrow(
      "bridge offline",
    );
    expect(useCommunityBridge.getState()).toMatchObject({
      status: "error",
      accountId: "alice",
      error: "bridge offline",
    });
    mocks.status.mockResolvedValue({
      status: "disconnected",
      sync_enabled: false,
      messages_enabled: true,
    });
    await syncHostedCommunityAccount(connection);
    expect(mocks.connectPlatform).toHaveBeenCalledTimes(1);
    expect(useCommunityBridge.getState()).toMatchObject({
      status: "ready",
      error: null,
    });
  });

  it("does nothing without a signed-in hosted Platform account", async () => {
    await syncHostedCommunityAccount({ ...connection, logged_in: false });
    expect(mocks.status).not.toHaveBeenCalled();
  });
});
