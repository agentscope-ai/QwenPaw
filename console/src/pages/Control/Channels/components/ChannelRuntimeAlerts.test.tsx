// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { createInstance } from "i18next";
import { I18nextProvider } from "react-i18next";
import { channelApi, type ChannelSchema } from "@/api/modules/channel";
import { PluginApiError, type InstallPluginResult } from "@/api/modules/plugin";
import en from "@/locales/en.json";
import zh from "@/locales/zh.json";
import { ChannelRuntimeAlerts } from "./ChannelRuntimeAlerts";

const message = vi.hoisted(() => ({
  success: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
}));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message }),
}));
vi.mock("@agentscope-ai/design", async () => vi.importActual("antd"));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

const update = {
  installed_version: "0.1.3",
  version: "0.1.4",
  source: "bundled:telegram",
};

function show(fields: Partial<ChannelSchema>, lang = "en") {
  const i18n = createInstance();
  void i18n.init({
    lng: lang,
    resources: { en: { translation: en }, zh: { translation: zh } },
  });
  const refresh = vi.fn();
  const schema = {
    label: "Telegram",
    description: "",
    plugin_id: "telegram",
    config_fields: [],
    ...fields,
  };
  render(
    <I18nextProvider i18n={i18n}>
      <ChannelRuntimeAlerts
        agentId="agent-a"
        schema={schema}
        onRuntimeChange={refresh}
      />
    </I18nextProvider>,
  );
  return refresh;
}

it.each([
  [
    { effective_version: "0.1.3", diagnostics: ["candidate rejected"] },
    "error",
    /0\.1\.4.*0\.1\.3.*candidate rejected/,
  ],
  [{ effective_version: undefined, version: undefined }, "error", /0\.1\.4/],
  [
    { committed: false, diagnostics: ["driver prepare failed"] },
    "error",
    /driver prepare failed/,
  ],
  [
    {
      needs_restart: true,
      diagnostics: [
        "channel_validation_passed",
        "channel_validation_pending",
        "residual worker",
      ],
    },
    "warning",
    /Restart.*residual worker/,
  ],
  [
    { committed: false, effective_version: undefined, rolled_back: true },
    "error",
    /previous version was restored/i,
  ],
  [
    { activation_failed: true, diagnostics: ["ACTIVATE_TIMEOUT"] },
    "warning",
    /0\.1\.4.*failed to start.*ACTIVATE_TIMEOUT/i,
  ],
  [
    { activation_failed: true, needs_restart: true },
    "warning",
    /0\.1\.4.*failed to start.*Restart/i,
  ],
  [
    { diagnostics: ["channel_validation_passed"] },
    "success",
    /Updated to 0\.1\.4/,
  ],
  [{ loaded: false }, "warning", /pending confirmation/],
  [{ enabled: false }, "warning", /0\.1\.4.*disabled/],
  [{}, "success", /Updated to 0\.1\.4/],
] as const)(
  "checks the installed version and outcome %j",
  async (changes, severity, expected) => {
    vi.spyOn(channelApi, "updateChannelPlugin").mockResolvedValue({
      id: "telegram",
      name: "Telegram",
      description: "",
      version: "0.1.4",
      effective_version: "0.1.4",
      committed: true,
      loaded: true,
      status: "active",
      diagnostics: [],
      message: "",
      ...changes,
    } as InstallPluginResult);
    const refresh = show({
      update: { ...update, installed_version: "0.1.4" },
      availability: "validated",
      runtime_state: "connecting",
    });
    expect(screen.getByText("Connecting to the platform")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Update" }));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(message[severity]).toHaveBeenCalledWith(
      expect.stringMatching(expected),
    );
    expect(message[severity].mock.calls[0][0]).not.toMatch(
      /channel_validation_/,
    );
    if (severity !== "success") expect(message.success).not.toHaveBeenCalled();
  },
);

it("shows the restored version and refreshes after rollback", async () => {
  vi.spyOn(channelApi, "updateChannelPlugin").mockRejectedValue(
    new PluginApiError("Reload failed", 400, {
      code: "PLUGIN_RELOAD_FAILED",
      effective_version: "0.1.3",
      rolled_back: true,
      committed: false,
      diagnostics: ["invalid schema"],
    }),
  );
  const refresh = show({ update });
  fireEvent.click(screen.getByRole("button", { name: "Update" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(message.error).toHaveBeenCalledWith(
    expect.stringMatching(/0\.1\.3.*invalid schema/),
  );
});

it("keeps the effective version and restart requirement on failure", async () => {
  vi.spyOn(channelApi, "updateChannelPlugin").mockRejectedValue(
    new PluginApiError("Reload failed", 400, {
      code: "PLUGIN_RELOAD_FAILED",
      status: "failed",
      effective_version: "0.1.3",
      committed: false,
      rolled_back: false,
      needs_restart: true,
      diagnostics: ["activation rejected"],
    }),
  );
  show({ update });
  fireEvent.click(screen.getByRole("button", { name: "Update" }));
  await waitFor(() => expect(message.error).toHaveBeenCalled());
  const text = message.error.mock.calls[0][0];
  expect(text).toContain("0.1.3");
  expect(text).toContain("Restart");
  expect(text).toContain("activation rejected");
  expect(text).not.toMatch(/rolled back/i);
});

it("localizes startup stage and elapsed time without inventing a stage", () => {
  show(
    {
      availability: "starting",
      stage: "await_driver_prepare",
      startup_elapsed_ms: 4200,
    },
    "zh",
  );
  expect(screen.getByText(/等待驱动就绪.*已用 4 秒/)).toBeInTheDocument();
});

it("shows QR sign-in guidance instead of process status", () => {
  show(
    {
      availability: "starting",
      stage: "process_ready",
      reason_code: "AUTH_REQUIRED",
    },
    "zh",
  );
  expect(screen.getByText(/停用渠道.*扫码登录/)).toBeInTheDocument();
  expect(screen.queryByText(/进程已就绪/)).not.toBeInTheDocument();
});

it("keeps the error code and restarts only the selected workspace", async () => {
  const restart = vi.spyOn(channelApi, "restartChannel").mockResolvedValue({
    channel: "telegram",
    status: "restarted",
    detail: "",
  });
  const refresh = show({
    availability: "failed",
    failure_stage: "platform",
    reason_code: "AUTH_FAILED",
    diagnostic: "invalid bot token",
    repair: {
      action: "restart",
      plugin_id: "telegram",
      channel_key: "telegram",
    },
  });
  expect(
    screen.getByText(/invalid bot token.*Platform connection.*AUTH_FAILED/),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Restart" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(restart).toHaveBeenCalledWith("telegram", { agentId: "agent-a" });
});
