/**
 * Tests for api/modules/channel.ts
 *
 * Contract-guard style.  `channelApi` has several non-trivial transforms:
 *  - URL-encoding channel names that contain special characters
 *  - building an optional query-string for QR-code params
 *  - building a query-string for QR-code status with token + extra params
 * We verify these transforms without pinning the exact path string, per #5438.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

vi.mock("../request", () => ({
  request: vi.fn(),
}));

import { channelApi } from "./channel";
import { request } from "../request";

describe("channelApi", () => {
  beforeEach(() => {
    vi.mocked(request).mockReset();
  });

  afterEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  it("restarts the channel key in the selected workspace", async () => {
    await channelApi.repairChannel(
      { action: "restart", channel_key: "bot + 1", plugin_id: "plugin" },
      { agentId: "agent-a" },
    );
    expect(request).toHaveBeenCalledWith(
      "/config/channels/bot%20%2B%201/restart",
      { method: "POST", headers: { "X-Agent-Id": "agent-a" } },
    );
  });

  it("updates bundled channel code without changing channel settings", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify({ id: "matrix", status: "active" })),
      );
    vi.stubGlobal("fetch", fetch);
    await channelApi.updateChannelPlugin({
      installed_version: "0.1.0.dev0",
      version: "0.1.0",
      source: "bundled:matrix",
    });
    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, init] = fetch.mock.calls[0];
    expect(url).toMatch(/\/plugins\/install$/);
    expect(JSON.parse(init.body)).toEqual({
      source: "bundled:matrix",
      force: true,
    });
    expect(request).not.toHaveBeenCalled();
  });

  // ---- listing & shape ---------------------------------------------------

  it("listChannelTypes resolves to a string[] of channel type names", async () => {
    vi.mocked(request).mockResolvedValue(["dingtalk", "wechat"]);
    await expect(channelApi.listChannelTypes()).resolves.toEqual([
      "dingtalk",
      "wechat",
    ]);
  });

  it("listChannels resolves to the ChannelConfig object", async () => {
    const cfg = { dingtalk: { enabled: true } } as unknown;
    vi.mocked(request).mockResolvedValue(cfg);
    expect(await channelApi.listChannels()).toBe(cfg);
  });

  it("uses an explicit agent identity for the three initial reads", async () => {
    vi.mocked(request).mockResolvedValue({});
    await channelApi.listChannels("agent-a");
    await channelApi.listChannelTypes("agent-a");
    await channelApi.listChannelSchemas("agent-a");

    expect(request).toHaveBeenCalledTimes(3);
    for (const [, options] of vi.mocked(request).mock.calls) {
      expect(options).toEqual({ headers: { "X-Agent-Id": "agent-a" } });
    }
  });

  it("keeps the cancellation signal with the explicit owner of plugin catalogue reads", async () => {
    vi.mocked(request).mockResolvedValue({});
    const controller = new AbortController();
    const scope = { agentId: "agent-a", signal: controller.signal };
    await channelApi.listChannels(scope);
    await channelApi.listChannelTypes(scope);
    await channelApi.listChannelSchemas(scope);

    expect(request).toHaveBeenCalledTimes(3);
    for (const [, options] of vi.mocked(request).mock.calls) {
      expect(options).toEqual({
        headers: { "X-Agent-Id": "agent-a" },
        signal: controller.signal,
      });
    }
  });

  it("updateChannels returns the persisted ChannelConfig", async () => {
    const cfg = { dingtalk: { enabled: false } } as unknown;
    vi.mocked(request).mockResolvedValue(cfg);
    const result = await channelApi.updateChannels(cfg as never);
    expect(result).toBe(cfg);
  });

  // ---- single-channel config --------------------------------------------

  it("getChannelConfig returns a SingleChannelConfig", async () => {
    const single = { enabled: true, webhooks: [] } as unknown;
    vi.mocked(request).mockResolvedValue(single);
    const r = await channelApi.getChannelConfig("dingtalk");
    expect(r).toBe(single);
  });

  it("updateChannelConfig returns the persisted SingleChannelConfig", async () => {
    const single = { enabled: false, webhooks: [] } as unknown;
    vi.mocked(request).mockResolvedValue(single);
    const r = await channelApi.updateChannelConfig("dingtalk", single as never);
    expect(r).toBe(single);
  });

  it("binds a validated QR save to its captured agent and authorization session", async () => {
    vi.mocked(request).mockResolvedValue({ enabled: true });
    const body = { enabled: true, bot_token: "captured-token" };
    await channelApi.updateChannelConfig(
      "telegram",
      body as never,
      "agent-a",
      "auth-a",
    );
    expect(request).toHaveBeenCalledWith(expect.stringContaining("/telegram"), {
      method: "PUT",
      body: JSON.stringify(body),
      headers: {
        "X-Agent-Id": "agent-a",
        "X-Channel-Auth-Session": "auth-a",
      },
    });
  });

  it("checkChannelConflict posts the proposed channel config", async () => {
    const single = { enabled: true, bot_token: "secret" } as unknown;
    const conflict = {
      conflict: true,
      agents: [{ agent_id: "sales", agent_name: "Sales Assistant" }],
    };
    vi.mocked(request).mockResolvedValue(conflict);

    await expect(
      channelApi.checkChannelConflict("telegram/bot", single as never),
    ).resolves.toBe(conflict);
    expect(request).toHaveBeenCalledWith(
      expect.stringContaining("telegram%2Fbot/conflict-check"),
      {
        method: "POST",
        body: JSON.stringify(single),
      },
    );
  });

  // ---- URL-encoding of channel names ------------------------------------

  it("encodes a channel name with a slash when calling getChannelConfig", async () => {
    vi.mocked(request).mockResolvedValue({});
    await channelApi.getChannelConfig("a/b");
    const arg = vi.mocked(request).mock.calls[0][0] as string;
    // slash must be percent-encoded so it isn't treated as a path segment
    expect(arg).toContain("a%2Fb");
    expect(arg).not.toMatch(/\/a\/b\b/);
  });

  // ---- QR-code helpers ---------------------------------------------------

  it("getChannelQrcode returns { qrcode_img, poll_token }", async () => {
    const resp = { qrcode_img: "data:...", poll_token: "tok-1" };
    vi.mocked(request).mockResolvedValue(resp);
    await expect(channelApi.getChannelQrcode("wechat")).resolves.toEqual(resp);
  });

  it("getChannelQrcode forwards optional params (e.g. scene) without dropping them", async () => {
    vi.mocked(request).mockResolvedValue({ qrcode_img: "", poll_token: "t" });
    await channelApi.getChannelQrcode("wechat", { scene: "login" });
    const arg = vi.mocked(request).mock.calls[0][0] as string;
    expect(arg).toContain("scene=login");
  });

  it("getChannelQrcodeStatus returns { status, credentials }", async () => {
    const resp = { status: "confirmed", credentials: { openid: "u1" } };
    vi.mocked(request).mockResolvedValue(resp);
    await expect(
      channelApi.getChannelQrcodeStatus("wechat", "tok-1"),
    ).resolves.toEqual(resp);
  });

  it("getChannelQrcodeStatus includes the encoded token in the path it sends to request", async () => {
    vi.mocked(request).mockResolvedValue({
      status: "pending",
      credentials: {},
    });
    await channelApi.getChannelQrcodeStatus("wechat", "tok with space");
    const arg = vi.mocked(request).mock.calls[0][0] as string;
    // token must appear percent-encoded, not raw with spaces
    expect(arg).toContain("tok%20with%20space");
  });

  // ---- error propagation -------------------------------------------------

  it("propagates request errors for listChannels", async () => {
    vi.mocked(request).mockRejectedValue(new Error("503"));
    await expect(channelApi.listChannels()).rejects.toThrow("503");
  });
});
