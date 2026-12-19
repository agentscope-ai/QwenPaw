import * as modelChoices from "../ModelConfigModal";
import { message } from "antd";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ModelConfigModal, {
  ASR_PROTOCOLS,
  EMBEDDING_PROTOCOLS,
  IMAGE_PROTOCOLS,
  LLM_PROTOCOLS,
  OPENCODE_BASE_URL_OPTIONS,
  OPENCODE_MODELS,
  PRESETS_BY_TYPE,
  PROTOCOL_LABEL_KEYS,
  S2V_PROTOCOLS,
  TTS_PROTOCOLS,
  VIDEO_PROTOCOLS,
  VLM_PROTOCOLS,
  modelSupportsImage,
} from "../ModelConfigModal";
import type { HostProviderInfo, SkillItem } from "@/api/creator";
import i18n from "@/i18n";
import { installMockFetch } from "@/test/mockFetch";
import en from "@/locales/en.json";
import zh from "@/locales/zh.json";
import type { ModelConfigData } from "@/contracts/creator";

const DASH = "https://dashscope.aliyuncs.com/api/v1";

/** Minimal model-section builder shared by every config fixture. */
function section<T extends Record<string, unknown>>(over: T) {
  return {
    enabled: false,
    model_name: "",
    api_key: "",
    base_url: "",
    protocol: "OpenAI 协议",
    custom_protocol: "",
    ...over,
  };
}

const groundingDefaults = section({
  enabled: true,
  reuse_llm: true,
  validation_source: "llm" as const,
  tavily_api_key: "",
  serper_api_key: "",
  native_search_enabled: true,
  search_provider: "dashscope_qwen" as const,
  search_reuse_llm: true,
  search_model_name: "",
  search_api_key: "",
  search_base_url: "",
  search_protocol: "DashScope（百炼）",
});

const ossDefaults = {
  enabled: false,
  access_key_id: "",
  access_key_secret: "",
  endpoint: "",
  bucket: "",
  public_base_url: "",
  policy_api_key: "",
};

const emptyConfig = {
  llm: section({ enabled: true, multimodal: false }),
  vlm: section({ use_llm: false, multimodal: false }),
  grounding: groundingDefaults,
  image: section({}),
  video: section({
    protocol: "Volcano Engine（火山引擎）",
    reuse_llm_key: true,
  }),
  oss: ossDefaults,
  executionAuthorization: { mode: "required" as const },
};

/** Full schema fixture used by the presets/speech suites. */
const speechBaseConfig: ModelConfigData = {
  llm: section({
    enabled: true,
    model_name: "qwen3.7-plus",
    api_key: "saved-secret",
    base_url: "https://example.test/v1",
    multimodal: true,
  }),
  vlm: section({
    enabled: true,
    model_name: "qwen3.7-plus",
    api_key: "saved-secret",
    base_url: "https://example.test/v1",
    use_llm: true,
    multimodal: true,
  }),
  grounding: { ...groundingDefaults, enabled: false },
  asr: section({
    model_name: "fun-asr",
    base_url: DASH,
    protocol: "DashScope Fun-ASR",
    provider: "fun-asr",
    language: "",
    reuse_llm_key: true,
  }),
  tts: section({
    enabled: true,
    model_name: "qwen3-tts-flash",
    base_url: DASH,
    protocol: "DashScope（百炼）",
    voice: "Cherry",
    vc_model_name: "",
    reuse_llm_key: true,
  }),
  s2v: section({
    protocol: "DashScope（百炼）",
    detect_model_name: "",
    reuse_llm_key: true,
  }),
  image: section({ translate_model: "", reuse_llm_key: true }),
  video: section({ protocol: "DashScope（百炼）", reuse_llm_key: true }),
  oss: ossDefaults,
  embedding: section({
    model_name: "qwen3-vl-embedding",
    base_url: DASH,
    protocol: "DashScope（百炼）",
    reuse_vlm_key: true,
  }),
  executionAuthorization: { mode: "allow_all" },
  creationCheckpoints: { mode: "skip" },
  mediaReview: { mode: "required" },
  selfReview: {
    sync_enabled: false,
    media_enabled: false,
    render_enabled: false,
  },
};

const presetsBaseConfig: ModelConfigData = {
  ...speechBaseConfig,
  tts: { ...speechBaseConfig.tts, enabled: false },
  video: {
    ...speechBaseConfig.video,
    model_name: "wan2.7-r2v",
    base_url: DASH,
  },
};

const capabilities = {
  default: "qwen3-tts-flash",
  models: [
    {
      model: "qwen3-tts-flash",
      label: "Qwen3 TTS Flash（系统音色，快速）",
      family: "qwen-tts",
      transport: "http",
      systemVoices: ["Cherry", "Ethan"],
      supportsDesign: true,
      providers: ["bailian"],
    },
  ],
};

function mountModal(
  config: ModelConfigData,
  caps: unknown = { default: "qwen3-tts-flash", models: [] },
  videoCaps: unknown = {
    provider: "wan",
    model: "wan2.7-r2v",
    known: true,
    supportedModes: ["r2v", "t2v", "i2v"],
    effectiveModels: {
      r2v: "wan2.7-r2v",
      t2v: "wan2.7-t2v",
      i2v: "wan2.7-i2v",
    },
    derivesModeModel: true,
    documentationUrl: "https://example.test/docs",
  },
) {
  installMockFetch([
    {
      match: "/models/tts-capabilities",
      method: "GET",
      response: { json: caps },
    },
    { match: "/models/config", method: "GET", response: { json: config } },
    {
      match: "/models/video-capabilities",
      method: "GET",
      response: { json: videoCaps },
    },
    {
      match: "/host-providers",
      method: "GET",
      response: { json: { providers: [] } },
    },
  ]);
  render(<ModelConfigModal open onClose={() => {}} />);
}

async function openSpeechCard() {
  // Navigate to the media pane, then expand the collapsed TTS card.
  fireEvent.click(await screen.findByRole("button", { name: /媒体生成/ }));
  const headers = await screen.findAllByText(/TTS 语音合成/);
  fireEvent.click(headers[0]);
}

/** GET/POST /models/config routes plus an optional /models/test probe. */
function configRoutes(json: unknown, testJson?: Record<string, unknown>) {
  const routes = [
    {
      match: "/models/config",
      method: "POST",
      response: { json: { ok: true } },
    },
    { match: "/models/config", method: "GET", response: { json } },
  ];
  if (testJson) {
    routes.push({
      match: "/models/test",
      method: "POST",
      response: { json: testJson },
    });
  }
  return routes;
}

describe("ModelConfigModal configuration lifecycle", () => {
  it("loads the config on each open, but not while closed", async () => {
    const configResponse = { json: speechBaseConfig };
    const { calls } = installMockFetch([
      { match: "/models/config", method: "GET", response: configResponse },
      { match: "/api/models", method: "GET", response: { json: [] } },
    ]);
    const onClose = vi.fn();
    const { rerender } = render(
      <ModelConfigModal open={false} onClose={onClose} />,
    );
    expect(
      calls.filter((call) => call.url.endsWith("/models/config")),
    ).toHaveLength(0);

    rerender(<ModelConfigModal open onClose={onClose} />);
    expect(await screen.findByDisplayValue("qwen3.7-plus")).toBeInTheDocument();
    expect(
      calls.filter((call) => call.url.endsWith("/models/config")),
    ).toHaveLength(1);

    rerender(<ModelConfigModal open={false} onClose={onClose} />);
    configResponse.json = {
      ...speechBaseConfig,
      llm: { ...speechBaseConfig.llm, model_name: "updated-model" },
    };
    rerender(<ModelConfigModal open onClose={onClose} />);
    expect(
      await screen.findByDisplayValue("updated-model"),
    ).toBeInTheDocument();
    expect(
      calls.filter((call) => call.url.endsWith("/models/config")),
    ).toHaveLength(2);
  });

  it("changes the UI language without refetching config or losing unsaved model edits", async () => {
    const { calls } = installMockFetch([
      ...configRoutes(speechBaseConfig),
      { match: "/api/models", method: "GET", response: { json: [] } },
    ]);
    const { unmount } = render(<ModelConfigModal open onClose={vi.fn()} />);
    try {
      const modelInput = await screen.findByDisplayValue("qwen3.7-plus");
      expect(
        screen.getByRole("button", { name: /保存配置/ }),
      ).toBeInTheDocument();
      fireEvent.change(modelInput, { target: { value: "unsaved-model" } });
      expect(modelInput).toHaveValue("unsaved-model");
      expect(
        calls.filter((call) => call.url.endsWith("/models/config")),
      ).toHaveLength(1);

      await act(async () => {
        await i18n.changeLanguage("en");
      });

      expect(
        screen.getByRole("button", { name: /Save Config/ }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /保存配置/ }),
      ).not.toBeInTheDocument();
      expect(screen.getByDisplayValue("unsaved-model")).toBe(modelInput);
      expect(
        calls.filter((call) => call.url.endsWith("/models/config")),
      ).toHaveLength(1);
      expect(
        calls.filter((call) => call.url.endsWith("/api/models")),
      ).toHaveLength(1);
      expect(calls.some((call) => call.method === "POST")).toBe(false);
    } finally {
      unmount();
      await act(async () => {
        await i18n.changeLanguage("zh");
      });
    }
  });

  it("manually reloads config and refreshes the open Skills pane", async () => {
    const passed = vi
      .spyOn(message, "success")
      .mockImplementation(() => undefined);
    const skillsResponse = { items: [] as SkillItem[] };
    const { calls } = installMockFetch([
      ...configRoutes(speechBaseConfig),
      { match: "/api/models", method: "GET", response: { json: [] } },
      { match: "/skills", method: "GET", response: { json: skillsResponse } },
    ]);
    render(<ModelConfigModal open onClose={vi.fn()} />);
    await screen.findByDisplayValue("qwen3.7-plus");
    fireEvent.click(screen.getByRole("button", { name: /技能/ }));
    await waitFor(() =>
      expect(calls.filter((call) => call.url.endsWith("/skills"))).toHaveLength(
        1,
      ),
    );
    skillsResponse.items = [
      {
        name: "refreshed-skill",
        description: "Loaded by manual reload",
        enabled: true,
        status: "available",
        reason: null,
        builtin: false,
      },
    ];

    fireEvent.click(screen.getByRole("button", { name: /重新加载配置/ }));

    expect(await screen.findByText("refreshed-skill")).toBeInTheDocument();
    await waitFor(() =>
      expect(passed).toHaveBeenCalledWith(zh.modelConfig.configReloaded),
    );
    expect(
      calls.filter((call) => call.url.endsWith("/models/config")),
    ).toHaveLength(2);
    expect(calls.filter((call) => call.url.endsWith("/skills"))).toHaveLength(
      2,
    );
  });

  it.each(["config", "providers"] as const)(
    "does not report a successful reload when the %s lookup fails",
    async (lookup) => {
      const passed = vi
        .spyOn(message, "success")
        .mockImplementation(() => undefined);
      const failed = vi
        .spyOn(message, "error")
        .mockImplementation(() => undefined);
      const configResponse = { ok: true, status: 200, json: speechBaseConfig };
      const providerResponse = { ok: true, status: 200, json: [] };
      const { calls } = installMockFetch([
        { match: "/models/config", method: "GET", response: configResponse },
        { match: "/api/models", method: "GET", response: providerResponse },
      ]);
      render(<ModelConfigModal open onClose={vi.fn()} />);
      await screen.findByDisplayValue("qwen3.7-plus");
      const response = lookup === "config" ? configResponse : providerResponse;
      response.ok = false;
      response.status = 500;

      fireEvent.click(screen.getByRole("button", { name: /重新加载配置/ }));

      await waitFor(() =>
        expect(
          screen.getByRole("button", { name: /重新加载配置/ }),
        ).not.toHaveClass("ant-btn-loading"),
      );
      expect(
        calls.filter((call) => call.url.endsWith("/models/config")),
      ).toHaveLength(2);
      expect(
        calls.filter((call) => call.url.endsWith("/api/models")),
      ).toHaveLength(2);
      expect(passed).not.toHaveBeenCalled();
      if (lookup === "providers") {
        expect(failed).toHaveBeenCalledWith(
          zh.modelConfig.hostProvidersUnavailable,
        );
      }
    },
  );

  it("preserves the saved governance mode when returning to full confirmation", async () => {
    const { calls } = installMockFetch(
      configRoutes({
        ...speechBaseConfig,
        creationCheckpoints: { mode: "skip", executionMode: "delegated" },
      }),
    );
    render(<ModelConfigModal open onClose={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: /执行模式/ }));
    fireEvent.click(screen.getByRole("radio", { name: /^全程确认/ }));

    await waitFor(() =>
      expect(
        calls.some((call) =>
          call.url.endsWith("/models/config/permission-mode"),
        ),
      ).toBe(true),
    );
    expect(screen.getByRole("radio", { name: /^委派/ })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(screen.getByRole("radio", { name: /^共创/ })).toHaveAttribute(
      "aria-checked",
      "false",
    );

    fireEvent.click(screen.getByRole("radio", { name: /^共创/ }));
    await waitFor(() =>
      expect(
        calls.find((call) =>
          call.url.endsWith("/models/config/creation-checkpoints"),
        )?.body,
      ).toEqual({ mode: "required", execution_mode: "co_creation" }),
    );
  });

  it("keeps a VLM that reuses the LLM enabled after an LLM connectivity test", async () => {
    // A successful test flips llm.enabled via updateItem; that update must
    // not cascade into vlm.use_llm/enabled=false before a save.
    const onClose = vi.fn();
    const { calls } = installMockFetch([
      ...configRoutes(
        {
          ...emptyConfig,
          llm: {
            ...emptyConfig.llm,
            model_name: "qwen3.7-plus",
            api_key: "saved-secret",
            base_url: "https://provider.test/v1",
          },
          vlm: {
            ...emptyConfig.vlm,
            enabled: true,
            use_llm: true,
            model_name: "qwen-vl-max",
          },
        },
        { ok: true, ms: 8 },
      ),
      {
        match: "/models/real-api-key/llm",
        method: "GET",
        response: { json: { apiKey: "saved-secret" } },
      },
    ]);
    render(<ModelConfigModal open onClose={onClose} />);

    await waitFor(() =>
      expect(screen.getAllByText("qwen3.7-plus").length).toBeGreaterThan(0),
    );
    fireEvent.click(screen.getByRole("button", { name: /测试连通性/ }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.endsWith("/models/test"))).toBe(
        true,
      ),
    );

    // The VLM badge keeps reflecting the reused LLM model.
    expect(screen.queryByText("qwen-vl-max（已停用）")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("VLM 模型"));
    await waitFor(() =>
      expect(
        screen.getByRole("checkbox", { name: /复用 LLM 配置/ }),
      ).toBeChecked(),
    );
  });

  /** Opens the LLM card and answers its connectivity test with *probe*. */
  async function testLlmCardProbe(probe: Record<string, unknown>) {
    installMockFetch([
      ...configRoutes(
        {
          ...emptyConfig,
          llm: {
            ...emptyConfig.llm,
            model_name: "qwen3.7-plus",
            api_key: "saved-secret",
            base_url: "https://provider.test/v1",
          },
        },
        probe,
      ),
      {
        match: "/models/real-api-key/llm",
        method: "GET",
        response: { json: { apiKey: "saved-secret" } },
      },
    ]);
    render(<ModelConfigModal open onClose={() => {}} />);
    await waitFor(() =>
      expect(screen.getAllByText("qwen3.7-plus").length).toBeGreaterThan(0),
    );
    fireEvent.click(screen.getByRole("button", { name: /测试连通性/ }));
  }

  it("downgrades a credential-only probe to a separate verdict", async () => {
    // A free read-only request proves the key and nothing about the
    // modality, so a green light must not be worded as a verified model.
    // The toast itself is spied rather than queried: antd keeps an earlier
    // test's message mounted, which would satisfy a DOM absence check by
    // accident and hide the branch this is meant to pin down.
    const warned = vi
      .spyOn(message, "warning")
      .mockImplementation(() => undefined);
    const passed = vi
      .spyOn(message, "success")
      .mockImplementation(() => undefined);

    await testLlmCardProbe({ ok: true, ms: 8, capability_verified: false });

    await waitFor(() =>
      expect(warned).toHaveBeenCalledWith(
        zh.modelConfig.connectionTestCredentialOnly,
      ),
    );
    expect(passed).not.toHaveBeenCalledWith(
      zh.modelConfig.connectionTestSuccess,
    );
    warned.mockRestore();
    passed.mockRestore();
  });

  it("keeps reporting a real request as a verified capability", async () => {
    const passed = vi
      .spyOn(message, "success")
      .mockImplementation(() => undefined);

    await testLlmCardProbe({ ok: true, ms: 8, capability_verified: true });

    await waitFor(() =>
      expect(passed).toHaveBeenCalledWith(zh.modelConfig.connectionTestSuccess),
    );
    passed.mockRestore();
  });

  it("stays unconfigured until the user tests and saves entered model data", async () => {
    const onClose = vi.fn();
    const { calls } = installMockFetch(
      configRoutes(
        {
          ...emptyConfig,
          grounding: {
            ...emptyConfig.grounding,
            tavily_api_key: "tvly-test",
          },
        },
        { ok: true, ms: 8 },
      ),
    );
    render(<ModelConfigModal open onClose={onClose} />);

    const keyInput = await screen.findByPlaceholderText("sk-...");
    expect(keyInput).toHaveAttribute("type", "password");
    expect(
      screen.queryByRole("button", { name: "显示" }),
    ).not.toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("model"), {
      target: { value: "saved-model" },
    });
    fireEvent.change(keyInput, { target: { value: "saved-secret" } });
    fireEvent.change(screen.getByPlaceholderText("https://api.example.com"), {
      target: { value: "https://provider.test/v1" },
    });
    fireEvent.click(screen.getByRole("button", { name: /测试连通性/ }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.endsWith("/models/test"))).toBe(
        true,
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: /保存配置/ }));
    // One atomic POST of the full config; the modal closes on success.
    await waitFor(() => {
      const save = calls.find(
        (call) => call.method === "POST" && call.url.endsWith("/models/config"),
      );
      expect(save?.body).toMatchObject({
        llm: {
          model_name: "saved-model",
          api_key: "saved-secret",
          base_url: "https://provider.test/v1",
        },
      });
    });
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  });

  const llmConfiguredVideoOff = {
    ...emptyConfig,
    llm: {
      ...emptyConfig.llm,
      model_name: "qwen3.7-plus",
      api_key: "saved-secret",
      base_url: "https://provider.test/v1",
    },
    video: { ...emptyConfig.video, api_key: "video-key", reuse_llm_key: false },
  };

  it.each<[string, Record<string, unknown>, boolean]>([
    ["enables it on success", { ok: true, ms: 8 }, true],
    ["keeps it off on failure", { ok: false, error: "bad gateway" }, false],
  ])(
    "runs the connectivity test when a model is switched on and %s",
    async (_name, testJson, expectedChecked) => {
      const { calls } = installMockFetch(
        configRoutes(llmConfiguredVideoOff, testJson),
      );
      render(<ModelConfigModal open onClose={vi.fn()} />);

      fireEvent.click(await screen.findByRole("button", { name: /媒体生成/ }));
      fireEvent.click(await screen.findByText("视频生成模型"));
      const toggle = (await screen.findByRole("checkbox", {
        name: "视频生成模型",
      })) as HTMLInputElement;
      expect(toggle.checked).toBe(false);

      fireEvent.click(toggle);
      await waitFor(() =>
        expect(calls.some((call) => call.url.endsWith("/models/test"))).toBe(
          true,
        ),
      );
      await waitFor(() => expect(toggle.disabled).toBe(false));
      // A passing probe switches the card on; a failing probe keeps it off.
      await waitFor(() => expect(toggle.checked).toBe(expectedChecked));
      if (expectedChecked) {
        expect(screen.queryByText(/（未测试）/)).not.toBeInTheDocument();
      }
    },
  );

  async function openVideoCard(): Promise<HTMLInputElement> {
    fireEvent.click(await screen.findByRole("button", { name: /媒体生成/ }));
    fireEvent.click(await screen.findByText("视频生成模型"));
    return (await screen.findByRole("checkbox", {
      name: "视频生成模型",
    })) as HTMLInputElement;
  }

  it("saves a disable without probing an unavailable provider", async () => {
    const { calls } = installMockFetch(
      configRoutes(
        {
          ...llmConfiguredVideoOff,
          video: { ...llmConfiguredVideoOff.video, enabled: true },
        },
        { ok: false, error: "expired key" },
      ),
    );
    render(<ModelConfigModal open onClose={vi.fn()} />);
    const toggle = await openVideoCard();
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: /保存配置/ }));

    await waitFor(() =>
      expect(
        calls.find(
          (call) =>
            call.method === "POST" && call.url.endsWith("/models/config"),
        )?.body,
      ).toMatchObject({ video: { enabled: false } }),
    );
    expect(calls.some((call) => call.url.endsWith("/models/test"))).toBe(false);
  });

  it("discards an enable probe if the model changes while it is pending", async () => {
    const config = {
      ...llmConfiguredVideoOff,
      video: { ...llmConfiguredVideoOff.video, model_name: "original-model" },
    };
    const { calls, fetchMock } = installMockFetch(
      configRoutes(config, { ok: true }),
    );
    const fetchResponse = fetchMock.getMockImplementation()!;
    let releaseProbe!: () => void;
    const pendingProbe = new Promise<void>((resolve) => {
      releaseProbe = resolve;
    });
    fetchMock.mockImplementation(async (input, init) => {
      const response = await fetchResponse(input, init);
      if (String(input).endsWith("/models/test")) await pendingProbe;
      return response;
    });
    render(<ModelConfigModal open onClose={vi.fn()} />);
    const toggle = await openVideoCard();
    fireEvent.click(toggle);
    await waitFor(() =>
      expect(calls.some((call) => call.url.endsWith("/models/test"))).toBe(
        true,
      ),
    );
    fireEvent.change(screen.getByDisplayValue("original-model"), {
      target: { value: "new-model" },
    });
    releaseProbe();
    await waitFor(() => expect(toggle).not.toBeDisabled());
    expect(toggle).not.toBeChecked();
  });

  it("keeps the reuse switch visible off-Bailian and still tests its own key", async () => {
    // A saved reuse flag cannot take effect outside the wan channel, so the
    // switch stays on screen and its credential field stays typeable instead
    // of locking the section behind a control the user never sees.
    const { calls } = installMockFetch(
      configRoutes(
        {
          ...llmConfiguredVideoOff,
          video: { ...llmConfiguredVideoOff.video, reuse_llm_key: true },
        },
        { ok: true },
      ),
    );
    render(<ModelConfigModal open onClose={vi.fn()} />);
    await openVideoCard();
    const reuse = (await screen.findByRole("checkbox", {
      name: /复用.*API Key/,
    })) as HTMLInputElement;
    expect(reuse).toBeChecked();
    expect(screen.getByDisplayValue("video-key")).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /测试连通性/ }));
    await waitFor(() =>
      expect(
        calls.find((call) => call.url.endsWith("/models/test"))?.body,
      ).toMatchObject({ type: "video", api_key: "video-key" }),
    );
  });

  it("maps every protocol option to a label key present in both locales", () => {
    // Guards the display-label map against drift into raw Chinese values.
    const protocols = new Set([
      ...LLM_PROTOCOLS,
      ...VLM_PROTOCOLS,
      ...ASR_PROTOCOLS,
      ...TTS_PROTOCOLS,
      ...S2V_PROTOCOLS,
      ...EMBEDDING_PROTOCOLS,
      ...IMAGE_PROTOCOLS,
      ...VIDEO_PROTOCOLS,
    ]);
    const zhProtocols = zh.modelConfig.protocols as Record<string, string>;
    const enProtocols = en.modelConfig.protocols as Record<string, string>;
    for (const protocol of protocols) {
      const key = PROTOCOL_LABEL_KEYS[protocol];
      expect(key, `missing label key for protocol "${protocol}"`).toBeTruthy();
      const leaf = key.split(".").pop()!;
      expect(
        zhProtocols[leaf],
        `missing zh translation for "${protocol}"`,
      ).toBeTruthy();
      expect(
        enProtocols[leaf],
        `missing en translation for "${protocol}"`,
      ).toBeTruthy();
    }
  });
});

describe("ModelConfigModal model presets", () => {
  it("offers Wan3.0 while keeping the legacy Bailian URL as default", () => {
    const bailian = PRESETS_BY_TYPE.video["DashScope（百炼）"];
    expect(bailian.models).toContain("wan3.0-video");
    expect(bailian.models).toContain("wan3.0-video-prime");
    expect(bailian.base_url).toBe("https://dashscope.aliyuncs.com/api/v1");
  });

  it("offers every preset protocol in its dropdown", () => {
    // A preset the dropdown does not list is unreachable, and a saved
    // protocol outside the list is silently reset on load — which would
    // strand the media channels that are selected by protocol.
    const listed: Record<string, readonly string[]> = {
      asr: ASR_PROTOCOLS,
      tts: TTS_PROTOCOLS,
      s2v: S2V_PROTOCOLS,
      embedding: EMBEDDING_PROTOCOLS,
      image: IMAGE_PROTOCOLS,
      video: VIDEO_PROTOCOLS,
    };
    for (const [type, presets] of Object.entries(PRESETS_BY_TYPE)) {
      for (const protocol of Object.keys(presets)) {
        expect(
          listed[type],
          `no protocol list for section "${type}"`,
        ).toBeTruthy();
        expect(
          listed[type],
          `preset "${protocol}" is missing from ${type} protocols`,
        ).toContain(protocol);
      }
    }
  });

  it("does NOT change protocol or base_url when model_name is changed", async () => {
    // Users must explicitly select the protocol they want.
    mountModal(presetsBaseConfig);
    fireEvent.click(await screen.findByRole("button", { name: /媒体生成/ }));
    fireEvent.click(await screen.findByText("视频生成模型"));
    const modelInput = await waitFor(() => {
      const label = screen
        .getAllByText("模型名称")
        .map((node) => node.parentElement?.querySelector("input"))
        .find(
          (input): input is HTMLInputElement =>
            input instanceof HTMLInputElement && input.value === "wan2.7-r2v",
        );
      expect(label).toBeTruthy();
      return label as HTMLInputElement;
    });
    fireEvent.change(modelInput, {
      target: { value: "doubao-seedance-2-0-260128" },
    });
    await waitFor(() => {
      const urlInput = screen
        .getAllByPlaceholderText("https://api.example.com")
        .find(
          (input): input is HTMLInputElement =>
            input instanceof HTMLInputElement && input.value === DASH,
        );
      expect(urlInput).toBeTruthy();
    });
  });

  it("renders exact backend capabilities for a single Vidu model", async () => {
    const viduConfig: ModelConfigData = {
      ...presetsBaseConfig,
      video: {
        ...presetsBaseConfig.video,
        protocol: "Vidu（官方）",
        model_name: "viduq2-pro",
        base_url: "https://api.vidu.com",
      },
    };
    mountModal(viduConfig, undefined, {
      provider: "vidu",
      model: "viduq2-pro",
      known: true,
      supportedModes: ["r2v", "i2v"],
      effectiveModels: { r2v: "viduq2-pro", i2v: "viduq2-pro" },
      derivesModeModel: false,
      documentationUrl: "https://platform.vidu.com/docs",
    });

    fireEvent.click(await screen.findByRole("button", { name: /媒体生成/ }));
    fireEvent.click(await screen.findByText("视频生成模型"));

    expect(await screen.findByText("r2v 参考生视频")).toBeInTheDocument();
    expect(screen.getByText("i2v 图生视频")).toBeInTheDocument();
    expect(screen.queryByText("t2v 文生视频")).not.toBeInTheDocument();
    expect(screen.getByText(/单模型能力声明/)).toBeInTheDocument();
  });
});

describe("ModelConfigModal speech section", () => {
  it("keeps clone companions automatic and offers only real system voices", async () => {
    mountModal(speechBaseConfig, capabilities);
    await openSpeechCard();
    await waitFor(() => {
      expect(screen.getByText("默认旁白音色")).toBeInTheDocument();
    });
    expect(screen.queryByText(/声音复刻模型/)).not.toBeInTheDocument();
    expect(
      screen.getByText(/复刻\/设计所用的配套模型由后端自动选择/),
    ).toBeInTheDocument();
    const voiceInput = screen
      .getByText("默认旁白音色")
      .parentElement?.querySelector("input");
    expect(voiceInput).toHaveValue("Cherry");
  });

  it("seeds the frozen preset endpoint for a never-configured s2v section", async () => {
    // The digital-human section has a single protocol, so no protocol switch
    // ever applies a preset; without seeding it could never be saved.
    mountModal(speechBaseConfig, capabilities);
    fireEvent.click(await screen.findByRole("button", { name: /媒体生成/ }));
    const headers = await screen.findAllByText(/数字人模型/);
    fireEvent.click(headers[0]);
    await waitFor(() => {
      expect(screen.getByText("人像检测模型（可选）")).toBeInTheDocument();
    });
    const values = Array.from(document.querySelectorAll("input")).map(
      (node) => (node as HTMLInputElement).value,
    );
    expect(values).toContain(DASH);
    expect(values).toContain("wan2.2-s2v");
  });
});

describe("ModelConfigModal OpenCode support", () => {
  it("keeps the OpenCode catalog usable on both Zen and Go endpoints", () => {
    // Guards the reported bug where only Zen-only *-free IDs were offered,
    // so no listed model worked after switching to the Go endpoint.
    expect(LLM_PROTOCOLS).toContain("OpenCode");
    expect(VLM_PROTOCOLS).toContain("OpenCode");
    expect(OPENCODE_BASE_URL_OPTIONS.map((o) => o.value)).toEqual([
      "https://opencode.ai/zen/v1",
      "https://opencode.ai/zen/go/v1",
    ]);

    const ids = OPENCODE_MODELS.map((m) => m.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const model of OPENCODE_MODELS) {
      expect(model.free === true).toBe(model.id.endsWith("-free"));
    }
    expect(ids).toEqual(
      expect.arrayContaining([
        "grok-4.6",
        "kimi-k3",
        "glm-5.3",
        "deepseek-v4-pro",
        "qwen3.6-plus",
        "minimax-m3",
        "gpt-5.6-luna",
      ]),
    );
    // Vision flags mirror the host model catalog so the VLM picker can
    // filter to image-capable routes only.
    const vision = OPENCODE_MODELS.filter((m) => m.vision).map((m) => m.id);
    expect(vision.sort()).toEqual(
      [
        "mimo-v2.5-free",
        "kimi-k3",
        "kimi-k2.7-code",
        "kimi-k2.6",
        "kimi-k2.5",
        "deepseek-v4-flash-vision-exp",
        "qwen3.6-plus",
        "qwen3.5-plus",
        "minimax-m3",
        "gpt-5.6-luna",
      ].sort(),
    );
  });

  it("resolves image support from host metadata first, then the catalog", () => {
    const hostProviders: HostProviderInfo[] = [
      {
        id: "opencode",
        name: "OpenCode",
        base_url: "https://opencode.ai/zen/v1",
        freeze_url: false,
        // A host probe verdict (kimi-k3 → false) outranks the plugin
        // catalog flag; a null verdict falls through to the catalog.
        models: [
          { id: "kimi-k3", name: "Kimi K3", supports_image: false },
          { id: "glm-5.3", name: "GLM-5.3", supports_image: null },
        ],
        extra_models: [],
      },
    ];
    expect(modelSupportsImage("opencode", "kimi-k3", hostProviders)).toBe(
      false,
    );
    expect(modelSupportsImage("opencode", "glm-5.3", hostProviders)).toBe(
      false,
    );
    expect(modelSupportsImage("opencode", "qwen3.6-plus", hostProviders)).toBe(
      true,
    );
    expect(
      modelSupportsImage("deepseek", "deepseek-chat", hostProviders),
    ).toBeUndefined();
  });
});

describe("TTS model choices by protocol", () => {
  const models = [
    "qwen-audio-3.0-tts-plus",
    "qwen-audio-3.0-tts-flash",
    "cosyvoice-v3.5-plus",
  ].map((model) => ({
    model,
    label: model,
    family: "cosyvoice",
    transport: "websocket",
    systemVoices: ["longanlingxin"],
    supportsDesign: true,
    providers: ["bailian", "gateway"],
  }));

  function modelNamesFor(protocol: string) {
    const choiceApi = modelChoices as {
      ttsModelChoices?: (
        provider: string,
        candidates: typeof models,
      ) => { model: string }[];
      ttsModelsForProtocol?: (
        candidates: typeof models,
        provider: string,
      ) => { value: string }[];
    };
    return choiceApi.ttsModelChoices
      ? choiceApi.ttsModelChoices(protocol, models).map(({ model }) => model)
      : choiceApi.ttsModelsForProtocol!(models, protocol).map(
          ({ value }) => value,
        );
  }

  it("narrows Token Plan to the plan's documented synthesis model", () => {
    // The plan's model table lists exactly one speech-synthesis model; the
    // others here are Bailian-direct models the plan gateway answers
    // "Model not exist" for.
    expect(modelNamesFor("Aliyun Token Plan")).toEqual([
      "qwen-audio-3.0-tts-plus",
    ]);
  });

  it("keeps the capability table where the protocol has no roster", () => {
    expect(modelNamesFor("DashScope（百炼）")).toEqual([
      "qwen-audio-3.0-tts-plus",
      "qwen-audio-3.0-tts-flash",
      "cosyvoice-v3.5-plus",
    ]);
  });
});
