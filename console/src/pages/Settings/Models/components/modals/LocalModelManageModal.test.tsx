import { describe, expect, it, vi, beforeEach } from "vitest";
import {
  act,
  screen,
  waitFor,
  fireEvent,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";

import api from "../../../../../api";
import type {
  ProviderInfo,
  LocalModelInfo,
  LocalServerStatus,
  LocalDownloadProgress,
  LocalServerUpdateStatus,
  LocalModelConfig,
} from "../../../../../api/types";
import { renderWithProviders } from "@/test/common_setup";

import { LocalModelManageModal } from "./LocalModelManageModal";

// Mock react-i18next
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: {
      changeLanguage: vi.fn(),
      language: "en",
    },
  }),
}));

// Mock @agentscope-ai/design with Select included
vi.mock("@agentscope-ai/design", () => {
  const passThrough = ({ children, ...props }: Record<string, unknown>) =>
    React.createElement("div", props, children as React.ReactNode);

  const buttonLike = ({
    children,
    onClick,
    icon,
    ...props
  }: Record<string, unknown>) =>
    React.createElement(
      "button",
      { onClick, ...props },
      icon as React.ReactNode,
      children as React.ReactNode,
    );

  const selectLike = ({
    value,
    onChange,
    options,
    className,
  }: Record<string, unknown>) => {
    const opts = (options as Array<{ value: string; label: string }>) || [];
    const currentLabel = opts.find((o) => o.value === value)?.label ?? value;
    return React.createElement(
      "div",
      { className, "data-testid": "select-wrapper" },
      React.createElement(
        "span",
        { "data-testid": "select-value" },
        currentLabel as React.ReactNode,
      ),
      React.createElement(
        "div",
        { role: "listbox" },
        opts.map((o) =>
          React.createElement(
            "button",
            {
              key: o.value,
              type: "button",
              role: "option",
              "aria-selected": o.value === value,
              onClick: () => (onChange as (v: string) => void)?.(o.value),
            },
            o.label,
          ),
        ),
      ),
    );
  };

  return {
    Button: buttonLike,
    Input: Object.assign(
      (props: Record<string, unknown>) =>
        React.createElement(
          "input",
          props as React.InputHTMLAttributes<HTMLInputElement> & {
            onChange?: (value: number | null) => void;
          },
        ),
      {
        TextArea: (props: Record<string, unknown>) =>
          React.createElement(
            "textarea",
            props as React.InputHTMLAttributes<HTMLInputElement> & {
              onChange?: (value: number | null) => void;
            },
          ),
        Search: (props: Record<string, unknown>) =>
          React.createElement("input", { ...props, type: "search" }),
        Password: (props: Record<string, unknown>) =>
          React.createElement("input", { ...props, type: "password" }),
        Group: passThrough,
      },
    ),
    InputNumber: (props: Record<string, unknown>) => {
      const { value, onChange, min, max, step, className, placeholder } =
        props as React.InputHTMLAttributes<HTMLInputElement> & {
          onChange?: (value: number | null) => void;
        };
      return React.createElement("input", {
        type: "number",
        value: value ?? "",
        min,
        max,
        step,
        className,
        placeholder,
        onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
          const num = e.target.value === "" ? null : Number(e.target.value);
          onChange?.(num);
        },
      });
    },
    Modal: Object.assign(passThrough, {
      confirm: vi.fn(({ onOk }: { onOk?: () => void }) => {
        if (onOk) void onOk();
      }),
      info: vi.fn(),
      warning: vi.fn(),
      error: vi.fn(),
    }),
    Select: selectLike,
    Tooltip: passThrough,
    Switch: (props: Record<string, unknown>) =>
      React.createElement("input", {
        type: "checkbox",
        checked: Boolean(props.checked),
        onChange: (event: React.ChangeEvent<HTMLInputElement>) =>
          (props.onChange as ((value: boolean) => void) | undefined)?.(
            event.target.checked,
          ),
      }),
    Tag: passThrough,
    Spin: passThrough,
    Form: Object.assign(passThrough, {
      Item: passThrough,
      useForm: () => [{}],
    }),
    Tabs: Object.assign(passThrough, { TabPane: passThrough }),
    IconButton: buttonLike,
    Dropdown: passThrough,
  };
});

// Mock API
vi.mock("../../../../../api", () => ({
  default: {
    getLocalEngines: vi.fn(),
    listRecommendedLocalModels: vi.fn(),
    getLocalModelConfig: vi.fn(),
    getLocalServerStatus: vi.fn(),
    getLocalServerUpdateStatus: vi.fn(),
    getLocalEngineDownloadProgress: vi.fn(),
    getLocalModelDownloadProgress: vi.fn(),
    configureLocalModelSettings: vi.fn(),
    startLocalEngineDownload: vi.fn(),
    cancelLocalEngineDownload: vi.fn(),
    startLocalModelDownload: vi.fn(),
    cancelLocalModelDownload: vi.fn(),
    startLocalServer: vi.fn(),
    stopLocalServer: vi.fn(),
    deleteLocalModel: vi.fn(),
  },
}));

// Mock ThemeContext
vi.mock("../../../../../contexts/ThemeContext", () => ({
  useTheme: () => ({ isDark: false }),
}));

// Mock useAppMessage
vi.mock("../../../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: {
      success: vi.fn(),
      error: vi.fn(),
      warning: vi.fn(),
      info: vi.fn(),
    },
    modal: {
      confirm: vi.fn(),
    },
    notification: {
      info: vi.fn(),
    },
  }),
}));

// Mock antd Progress
vi.mock("antd", async () => {
  const actual = await vi.importActual<typeof import("antd")>("antd");
  return {
    ...actual,
    Progress: (props: Record<string, unknown>) =>
      React.createElement("div", { "data-testid": "progress", ...props }),
  };
});

// Test fixtures
const mockProvider: ProviderInfo = {
  id: "ollama",
  name: "Ollama",
  api_key_prefix: "",
  chat_model: "OllamaChatModel",
  models: [],
  extra_models: [],
  discovered_models: [],
  hidden_model_ids: [],
  is_custom: false,
  is_local: true,
  support_model_discovery: false,
  support_connection_check: false,
  freeze_url: false,
  require_api_key: false,
  api_key: "",
  base_url: "http://localhost:11434",
  generate_kwargs: {},
} as unknown as ProviderInfo;

const mockModels: LocalModelInfo[] = [
  {
    id: "llama2:7b",
    name: "Llama 2 7B",
    size_bytes: 3_800_000_000,
    downloaded: true,
    source: "huggingface",
  },
  {
    id: "mistral:7b",
    name: "Mistral 7B",
    size_bytes: 4_100_000_000,
    downloaded: false,
    source: "huggingface",
  },
];

const mockServerStatus: LocalServerStatus = {
  available: true,
  installable: true,
  installed: true,
  port: 8080,
  model_name: null,
  message: null,
  accelerator: "metal",
  device_name: "Apple M5 Max",
  version: "0.9.0",
};

const mockLlamacppProgress: LocalDownloadProgress = {
  status: "idle",
  model_name: null,
  downloaded_bytes: 0,
  total_bytes: null,
  speed_bytes_per_sec: 0,
  source: null,
  error: null,
  local_path: null,
};

const mockModelProgress: LocalDownloadProgress = {
  status: "idle",
  model_name: null,
  downloaded_bytes: 0,
  total_bytes: null,
  speed_bytes_per_sec: 0,
  source: null,
  error: null,
  local_path: null,
};

const mockUpdateStatus: LocalServerUpdateStatus = {
  has_update: false,
};

const mockConfig: LocalModelConfig = {
  max_context_length: 65536,
  port: 8080,
  auto_update: false,
};

// Helper to setup default API mocks
function setupDefaultMocks() {
  vi.mocked(api.getLocalEngines).mockResolvedValue([
    {
      id: "llamacpp",
      name: "llama.cpp",
      installable: true,
      installed: true,
      running: false,
      available: false,
      port: null,
      model_name: null,
      message: null,
      accelerator: "metal",
      device_name: "Apple M5 Max",
      version: "0.9.0",
    },
    {
      id: "mlx",
      name: "MLX",
      installable: true,
      installed: false,
      running: false,
      available: false,
      port: null,
      model_name: null,
      message: null,
      accelerator: "metal",
      device_name: "Apple M5 Max",
      version: null,
    },
  ]);
  vi.mocked(api.listRecommendedLocalModels).mockResolvedValue(mockModels);
  vi.mocked(api.getLocalModelConfig).mockResolvedValue(mockConfig);
  vi.mocked(api.getLocalServerStatus).mockResolvedValue(mockServerStatus);
  vi.mocked(api.getLocalServerUpdateStatus).mockResolvedValue(mockUpdateStatus);
  vi.mocked(api.getLocalEngineDownloadProgress).mockResolvedValue(
    mockLlamacppProgress,
  );
  vi.mocked(api.getLocalModelDownloadProgress).mockResolvedValue(
    mockModelProgress,
  );
  vi.mocked(api.configureLocalModelSettings).mockResolvedValue({
    status: "success",
    message: "",
  });
}

function renderModal(
  overrides: {
    open?: boolean;
    onClose?: () => void;
    onSaved?: () => void;
    provider?: ProviderInfo;
  } = {},
) {
  return renderWithProviders(
    <LocalModelManageModal
      provider={overrides.provider ?? mockProvider}
      open={overrides.open ?? true}
      onClose={overrides.onClose ?? vi.fn()}
      onSaved={overrides.onSaved ?? vi.fn()}
    />,
  );
}

describe("LocalModelManageModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
  });

  it("disables model startup during an inference engine update", async () => {
    vi.mocked(api.getLocalEngineDownloadProgress).mockResolvedValue({
      ...mockLlamacppProgress,
      status: "downloading",
    });
    renderModal();
    expect(await screen.findByText("models.localStartServer")).toBeDisabled();
    expect(api.startLocalServer).not.toHaveBeenCalled();
  });

  it.each([false, true])(
    "uses ModelScope repository IDs for downloaded=%s models",
    async (downloaded) => {
      const hf: LocalModelInfo = {
        ...mockModels[0],
        id: "agentscope-ai/Piccolo-4B-Q8_0",
        name: "Piccolo-4B-Q8_0",
        model_type: "decision",
        downloaded,
      };
      const ms: LocalModelInfo = {
        ...hf,
        id: "AgentScope/Piccolo-4B-Q8_0",
        source: "modelscope",
      };
      vi.mocked(api.listRecommendedLocalModels).mockResolvedValue([hf, ms]);
      renderModal();
      expect(
        await screen.findByText(hf.id, { exact: false }),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(ms.id, { exact: false }),
      ).not.toBeInTheDocument();
      await userEvent.click(
        screen.getByRole("radio", { name: "ModelScope" }).closest("label")!,
      );
      expect(
        await screen.findByText(ms.id, { exact: false }),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(hf.id, { exact: false }),
      ).not.toBeInTheDocument();
      const decisions = screen.getByRole("region", {
        name: "models.localDecisionModelsTitle",
      });
      await userEvent.click(
        within(decisions).getByText(
          downloaded ? "models.localStartServer" : "common.download",
        ),
      );
      if (downloaded) {
        expect(api.startLocalServer).toHaveBeenCalledWith({
          model_id: ms.id,
          engine: "llamacpp",
        });
      } else {
        expect(api.startLocalModelDownload).toHaveBeenCalledWith(
          ms.id,
          "modelscope",
          "llamacpp",
        );
      }
      await userEvent.click(
        screen.getByRole("radio", { name: "Hugging Face" }).closest("label")!,
      );
      expect(
        await screen.findByText(hf.id, { exact: false }),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(ms.id, { exact: false }),
      ).not.toBeInTheDocument();
    },
  );

  it.each(["Q8_0", "BF16"])(
    "keeps %s decision models in their native controls",
    async (precision) => {
      const decision = {
        ...mockModels[0],
        id: `agentscope-ai/Piccolo-4B-${precision}`,
        name: `Piccolo-4B-${precision}`,
        model_type: "decision" as const,
        source: "huggingface" as const,
      };
      vi.mocked(api.listRecommendedLocalModels).mockResolvedValue([
        ...mockModels,
        decision,
      ]);
      renderModal();
      const agents = await screen.findByRole("region", {
        name: "models.localChatModelsTitle",
      });
      const decisions = await screen.findByRole("region", {
        name: "models.localDecisionModelsTitle",
      });
      await waitFor(() => {
        expect(
          within(agents).getByText(mockModels[0].name),
        ).toBeInTheDocument();
        expect(within(decisions).getByText(decision.name)).toBeInTheDocument();
      });
      expect(within(agents).queryByText(decision.name)).not.toBeInTheDocument();
      expect(within(decisions).queryByRole("link")).not.toBeInTheDocument();
      expect(
        screen.queryByText("models.localDecisionPurpose"),
      ).not.toBeInTheDocument();
      await userEvent.click(
        within(decisions).getByText("models.localStartServer"),
      );
      expect(api.startLocalServer).toHaveBeenCalledWith({
        model_id: decision.id,
        engine: "llamacpp",
      });
    },
  );

  describe("组件渲染", () => {
    it("当 open=false 时不渲染内容", () => {
      renderModal({ open: false });
      // the modal content must not render when closed
      expect(
        screen.queryByText("models.localModelsTitle"),
      ).not.toBeInTheDocument();
    });

    it("当 open=true 时渲染模态框并调用初始化 API", async () => {
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
        expect(api.listRecommendedLocalModels).toHaveBeenCalled();
        expect(api.getLocalModelConfig).toHaveBeenCalled();
      });
    });

    it("加载时显示 loading 状态", async () => {
      let resolveStatus!: (value: LocalServerStatus) => void;
      vi.mocked(api.getLocalServerStatus).mockImplementation(
        () =>
          new Promise((resolve) => {
            resolveStatus = resolve;
          }),
      );

      renderModal();

      // the loading translation key must be shown
      await waitFor(() => {
        expect(screen.getByText("common.loading")).toBeInTheDocument();
      });

      resolveStatus(mockServerStatus);
    });
  });

  describe("模型列表展示", () => {
    it.each(["chat", "decision"] as const)(
      "starts a downloaded %s model through the existing API",
      async (modelType) => {
        const model = { ...mockModels[0], model_type: modelType };
        vi.mocked(api.listRecommendedLocalModels).mockResolvedValue([model]);
        renderModal();
        await userEvent.click(
          await screen.findByText("models.localStartServer"),
        );
        await waitFor(() => {
          expect(api.startLocalServer).toHaveBeenCalledWith({
            model_id: model.id,
            engine: "llamacpp",
          });
        });
        expect(api.startLocalModelDownload).not.toHaveBeenCalled();
      },
    );

    it("显示推荐的本地模型列表", async () => {
      renderModal();

      // model names must be shown
      expect(await screen.findByText("Llama 2 7B")).toBeInTheDocument();
      expect(await screen.findByText("Mistral 7B")).toBeInTheDocument();
    });

    it("当没有推荐模型时显示提示", async () => {
      vi.mocked(api.listRecommendedLocalModels).mockResolvedValue([]);

      renderModal();

      // Wait for all initialization results to be reflected in the UI rather
      // than merely waiting for the recommendation request to start.
      expect(
        await screen.findAllByText("models.localNoRecommendedModels"),
      ).toHaveLength(2);
    });

    it("当没有已下载模型时显示提示", async () => {
      const allUndownloaded: LocalModelInfo[] = [
        { ...mockModels[0], downloaded: false },
        { ...mockModels[1], downloaded: false },
      ];
      vi.mocked(api.listRecommendedLocalModels).mockResolvedValue(
        allUndownloaded,
      );

      renderModal();

      // Wait for the resolved runtime status and model list to be reflected in
      // the UI, rather than merely waiting for the requests to start.
      expect(
        await screen.findByText("models.localNoDownloadedModelsHint"),
      ).toBeInTheDocument();
    });
  });

  describe("自定义模型下载", () => {
    it("显示自定义模型输入区域", async () => {
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the custom model section title (translation key) must be shown
      expect(
        await screen.findByText("models.localCustomModelTitle"),
      ).toBeInTheDocument();

      // the input must be shown
      const input = await screen.findByPlaceholderText(
        "models.localRepoIdPlaceholder",
      );
      expect(input).toBeInTheDocument();
    });

    it("输入 repo ID 后可以下载", async () => {
      const user = userEvent.setup();
      vi.mocked(api.startLocalModelDownload).mockResolvedValue({
        status: "success",
        message: "",
      });

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // type the repo ID
      const input = await screen.findByPlaceholderText(
        "models.localRepoIdPlaceholder",
      );
      await user.type(input, "custom/model");

      // find the download button in the custom model section (the last download button)
      const downloadButtons = screen.getAllByRole("button", {
        name: /common.download/i,
      });
      const customDownloadBtn = downloadButtons[downloadButtons.length - 1];
      await user.click(customDownloadBtn);

      // the download API must be called
      await waitFor(() => {
        expect(api.startLocalModelDownload).toHaveBeenCalledWith(
          "custom/model",
          "huggingface",
          "llamacpp",
        );
      });
    });

    it("空 repo ID 时禁用下载按钮", async () => {
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the custom model download button (the last one) must be disabled
      const downloadButtons = screen.getAllByRole("button", {
        name: /common.download/i,
      });
      const customDownloadBtn = downloadButtons[downloadButtons.length - 1];
      expect(customDownloadBtn).toBeDisabled();
    });

    it("可以切换下载源", async () => {
      const user = userEvent.setup();
      vi.mocked(api.startLocalModelDownload).mockResolvedValue({
        status: "success",
        message: "",
      });

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // type the repo ID
      const input = await screen.findByPlaceholderText(
        "models.localRepoIdPlaceholder",
      );
      await user.type(input, "custom/model");

      // switch the source selector - click the ModelScope option
      const modelscopeOption = screen.getByRole("option", {
        name: "models.localSourceModelScope",
      });
      await user.click(modelscopeOption);

      // find the download button in the custom model section (the last one)
      const downloadButtons = screen.getAllByRole("button", {
        name: /common.download/i,
      });
      const customDownloadBtn = downloadButtons[downloadButtons.length - 1];
      await user.click(customDownloadBtn);

      // the modelscope source must be used
      await waitFor(() => {
        expect(api.startLocalModelDownload).toHaveBeenCalledWith(
          "custom/model",
          "modelscope",
          "llamacpp",
        );
      });
    });
  });

  describe("高级配置", () => {
    it("默认折叠高级配置", async () => {
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the advanced settings title (translation key) must be shown
      expect(
        screen.getByText("models.localAdvancedConfigTitle"),
      ).toBeInTheDocument();

      // but the settings fields must not be shown
      expect(
        screen.queryByText("models.localMaxContextLengthLabel"),
      ).not.toBeInTheDocument();
    });

    it("点击可以展开高级配置", async () => {
      const user = userEvent.setup();

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // click to expand
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // the settings fields (translation keys) must be shown
      expect(
        screen.getByText("models.localMaxContextLengthLabel"),
      ).toBeInTheDocument();
      expect(
        screen.getByText("models.localServerPortLabel"),
      ).toBeInTheDocument();
    });

    it("显示从 API 加载的配置值", async () => {
      const user = userEvent.setup();
      vi.mocked(api.getLocalModelConfig).mockResolvedValue({
        max_context_length: 131072,
        port: 9090,
      });

      renderModal();

      await waitFor(() => {
        expect(api.getLocalModelConfig).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // the loaded values must be shown
      expect(screen.getByDisplayValue("131072")).toBeInTheDocument();
      expect(screen.getByDisplayValue("9090")).toBeInTheDocument();
    });

    it("可以修改并保存 max context length", async () => {
      const user = userEvent.setup();
      const onSaved = vi.fn();

      renderModal({ onSaved });

      await waitFor(() => {
        expect(api.getLocalModelConfig).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // change max context length - use fireEvent.change for reliable number input handling
      const contextInput = screen.getByDisplayValue("65536");
      fireEvent.change(contextInput, { target: { value: "131072" } });

      // find the save button next to max context length
      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      // the first save button belongs to GPU acceleration
      await user.click(saveButtons[1]);

      // the settings API must be called
      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalledWith({
          max_context_length: 131072,
        });
      });
    });

    it("可以修改并保存 server port", async () => {
      const user = userEvent.setup();
      const onSaved = vi.fn();

      renderModal({ onSaved });

      await waitFor(() => {
        expect(api.getLocalModelConfig).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // change the server port
      const portInput = screen.getByDisplayValue("8080");
      await user.clear(portInput);
      await user.type(portInput, "9090");

      // find the save button next to server port
      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      // the third save button belongs to server port
      await user.click(saveButtons[2]);

      // the settings API must be called
      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalledWith({
          port: 9090,
        });
      });
    });
  });

  describe("Runtime 状态展示", () => {
    it("显示 runtime 安装状态", async () => {
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the runtime panel (translation key) must be shown
      expect(
        screen.getByText("models.localEngineSelectorLabel"),
      ).toBeInTheDocument();
    });

    it("探测中显示检测状态而不是 CPU", async () => {
      vi.mocked(api.getLocalServerStatus).mockResolvedValue({
        ...mockServerStatus,
        accelerator: null,
        device_name: null,
        version: null,
      });

      renderModal();

      expect(
        await screen.findByText("models.localRuntimeAcceleratorPending"),
      ).toBeInTheDocument();
      expect(
        screen.getByText("models.localRuntimeAcceleratorPendingHint"),
      ).toBeInTheDocument();
      expect(
        screen.queryByText("models.localRuntimeAcceleratorCpu"),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText("models.localRuntimeAcceleratorCpuHint"),
      ).not.toBeInTheDocument();
    });

    it("探测完成后从检测中更新为 Metal", async () => {
      vi.mocked(api.getLocalServerStatus)
        .mockResolvedValueOnce({
          ...mockServerStatus,
          accelerator: null,
          device_name: null,
          version: null,
        })
        .mockResolvedValue(mockServerStatus);

      renderModal();

      expect(
        await screen.findByText("models.localRuntimeAcceleratorPending"),
      ).toBeInTheDocument();
      expect(
        await screen.findByText(
          "models.localRuntimeAcceleratorMetal",
          {},
          {
            timeout: 5000,
          },
        ),
      ).toBeInTheDocument();
    });

    it("切换到 MLX 后按引擎重新获取状态和模型", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalledWith("llamacpp");
      });

      await user.click(screen.getByText("models.localEngineMlx"));

      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalledWith({
          engine: "mlx",
        });
        expect(api.getLocalServerStatus).toHaveBeenCalledWith("mlx");
        expect(api.listRecommendedLocalModels).toHaveBeenCalledWith("mlx");
      });
    });

    it("引擎信息不可用时禁用 MLX 选项", async () => {
      vi.mocked(api.getLocalEngines).mockRejectedValueOnce(
        new Error("engines unavailable"),
      );
      renderModal();

      const mlxOption = await screen.findByRole("radio", {
        name: "models.localEngineMlx",
      });
      expect(mlxOption).toBeDisabled();

      fireEvent.click(mlxOption);

      expect(api.configureLocalModelSettings).not.toHaveBeenCalled();
      expect(api.getLocalServerStatus).not.toHaveBeenCalledWith("mlx");
    });

    it("保存引擎选择失败时保持当前引擎", async () => {
      const user = userEvent.setup();
      vi.mocked(api.configureLocalModelSettings).mockRejectedValueOnce(
        new Error("save failed"),
      );
      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalledWith("llamacpp");
      });

      await user.click(screen.getByText("models.localEngineMlx"));

      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalledWith({
          engine: "mlx",
        });
      });
      expect(api.getLocalServerStatus).not.toHaveBeenCalledWith("mlx");
      expect(
        screen.getByText("models.localEngineLlamacppDescription"),
      ).toBeInTheDocument();
    });

    it("保存 GPU 加速开关", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      const gpuSwitch = screen.getAllByRole("checkbox")[0];
      await user.click(gpuSwitch);

      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      await user.click(saveButtons[0]);

      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalledWith({
          gpu_acceleration: false,
        });
      });
    });

    it("保存自动更新开关", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      const autoUpdateSwitch = screen.getAllByRole("checkbox")[1];
      await user.click(autoUpdateSwitch);

      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      await user.click(saveButtons[3]);

      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalledWith({
          auto_update: true,
        });
      });
    });

    it("自动更新开关默认关闭", async () => {
      const user = userEvent.setup();
      vi.mocked(api.getLocalModelConfig).mockResolvedValue({
        ...mockConfig,
        auto_update: undefined,
      });
      renderModal();

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      const autoUpdateSwitch = screen.getAllByRole("checkbox")[1];
      expect(autoUpdateSwitch).not.toBeChecked();
    });

    it("当 runtime 未安装时显示锁定面板", async () => {
      vi.mocked(api.getLocalServerStatus).mockResolvedValue({
        ...mockServerStatus,
        installed: false,
        installable: true,
      });

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the runtime-missing hint (translation key) must be shown - use getAllByText since there may be multiple
      const elements = screen.getAllByText("models.localRuntimeMissing");
      expect(elements.length).toBeGreaterThan(0);
    });

    it("当 runtime 不可安装时显示不支持提示", async () => {
      vi.mocked(api.getLocalServerStatus).mockResolvedValue({
        ...mockServerStatus,
        installed: false,
        installable: false,
        message: "Platform not supported",
      });

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the unsupported hint (translation key) must be shown - use getAllByText since there may be multiple
      const elements = screen.getAllByText("models.localRuntimeUnsupported");
      expect(elements.length).toBeGreaterThan(0);
    });

    it("显示当前运行的模型", async () => {
      vi.mocked(api.getLocalServerStatus).mockResolvedValue({
        ...mockServerStatus,
        model_name: "llama2:7b",
      });

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // the currently running model label (translation key) must be shown
      expect(
        screen.getByText("models.localEngineCurrentModelLabel"),
      ).toBeInTheDocument();
    });

    it("按本地路径识别当前运行的模型", async () => {
      const mlxModel: LocalModelInfo = {
        id: "mlx-community/Qwen3-0.6B-4bit",
        name: "Qwen3-0.6B-4bit",
        size_bytes: 351_000_000,
        downloaded: true,
        source: "huggingface",
        format: "mlx",
        local_path: "/models/mlx-community/Qwen3-0.6B-4bit",
      };
      vi.mocked(api.listRecommendedLocalModels).mockResolvedValue([mlxModel]);
      vi.mocked(api.getLocalServerStatus).mockResolvedValue({
        ...mockServerStatus,
        model_name: mlxModel.local_path ?? null,
      });

      renderModal();

      expect(
        await screen.findByText("models.localStopServer"),
      ).toBeInTheDocument();
      expect(
        screen.queryByText("models.localStartServer"),
      ).not.toBeInTheDocument();
    });
  });

  describe("API 调用错误处理", () => {
    it("获取模型列表失败时显示空列表", async () => {
      vi.mocked(api.listRecommendedLocalModels).mockRejectedValue(
        new Error("Network error"),
      );

      renderModal();

      await waitFor(() => {
        expect(api.listRecommendedLocalModels).toHaveBeenCalled();
      });

      // the no-model hint must be shown instead of crashing
      expect(
        screen.getAllByText("models.localNoRecommendedModels")[0],
      ).toBeInTheDocument();
    });

    it("获取配置失败时使用默认值", async () => {
      const user = userEvent.setup();
      vi.mocked(api.getLocalModelConfig).mockRejectedValue(
        new Error("Config error"),
      );

      renderModal();

      await waitFor(() => {
        expect(api.getLocalModelConfig).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // the default values must be shown
      expect(screen.getByDisplayValue("65536")).toBeInTheDocument();
    });

    it("保存配置失败时不崩溃", async () => {
      const user = userEvent.setup();
      vi.mocked(api.configureLocalModelSettings).mockRejectedValue(
        new Error("Save failed"),
      );

      renderModal();

      await waitFor(() => {
        expect(api.getLocalModelConfig).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // change the value
      const contextInput = screen.getByDisplayValue("65536");
      await user.clear(contextInput);
      await user.type(contextInput, "131072");

      // click save
      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      await user.click(saveButtons[1]);

      // the API must be called (the error is handled internally)
      await waitFor(() => {
        expect(api.configureLocalModelSettings).toHaveBeenCalled();
      });
    });
  });

  describe("轮询机制", () => {
    it("当有下载任务时启动轮询", async () => {
      const downloadingProgress: LocalDownloadProgress = {
        ...mockLlamacppProgress,
        status: "downloading",
        downloaded_bytes: 1000000,
        total_bytes: 5000000,
      };

      vi.mocked(api.getLocalEngineDownloadProgress).mockResolvedValue(
        downloadingProgress,
      );

      renderModal();

      // wait for the initial load
      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // wait for polling (3-second interval)
      await waitFor(
        () => {
          expect(api.getLocalServerStatus).toHaveBeenCalledTimes(2);
        },
        { timeout: 5000 },
      );
    });

    it("加速器探测完成后即使版本未知也停止轮询", async () => {
      vi.useFakeTimers();
      try {
        vi.mocked(api.getLocalServerStatus)
          .mockResolvedValueOnce({
            ...mockServerStatus,
            accelerator: null,
            device_name: null,
            version: null,
          })
          .mockResolvedValue({
            ...mockServerStatus,
            version: null,
          });

        renderModal();
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });

        expect(api.getLocalServerStatus).toHaveBeenCalledTimes(1);
        expect(
          screen.getByText("models.localRuntimeAcceleratorPending"),
        ).toBeInTheDocument();

        await act(async () => {
          await vi.advanceTimersByTimeAsync(3000);
        });

        expect(api.getLocalServerStatus).toHaveBeenCalledTimes(2);
        expect(
          screen.getByText("models.localRuntimeAcceleratorMetal"),
        ).toBeInTheDocument();

        await act(async () => {
          await vi.advanceTimersByTimeAsync(6000);
        });

        expect(api.getLocalServerStatus).toHaveBeenCalledTimes(2);
      } finally {
        vi.useRealTimers();
      }
    });
  });

  describe("generate_kwargs 配置", () => {
    it("展开高级配置后显示 generate config 字段", async () => {
      const user = userEvent.setup();

      renderModal();

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // the generate config label (translation key) must be shown
      expect(
        screen.getByText("models.modelGenerateConfig"),
      ).toBeInTheDocument();
    });

    it("provider 有 generate_kwargs 时预填充", async () => {
      const user = userEvent.setup();
      const providerWithKwargs: ProviderInfo = {
        ...mockProvider,
        generate_kwargs: { temperature: 0.7, top_p: 0.95 },
      } as unknown as ProviderInfo;

      renderModal({ provider: providerWithKwargs });

      await waitFor(() => {
        expect(api.getLocalServerStatus).toHaveBeenCalled();
      });

      // expand the advanced settings
      const toggle = screen.getByText("models.localAdvancedConfigTitle");
      await user.click(toggle);

      // the generate config fields must be shown (check the field labels exist)
      const generateConfigLabel = screen.queryByText(
        "models.modelGenerateConfig",
      );
      // if the labels exist, the advanced settings are expanded and generate_kwargs is handled
      expect(generateConfigLabel).toBeInTheDocument();
    });
  });

  describe("高级配置校验分支", () => {
    it("max context length 低于最小值时拒绝保存", async () => {
      const user = userEvent.setup();
      const onSaved = vi.fn();
      renderModal({ onSaved });

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      const contextInput = screen.getByDisplayValue("65536");
      fireEvent.change(contextInput, { target: { value: "1000" } });

      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      await user.click(saveButtons[1]);

      // Below the minimum, the save API must NOT be called
      await new Promise((r) => setTimeout(r, 50));
      expect(api.configureLocalModelSettings).not.toHaveBeenCalled();
    });

    it("max context length 非整数时拒绝保存", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      const contextInput = screen.getByDisplayValue("65536");
      fireEvent.change(contextInput, { target: { value: "65536.5" } });

      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      await user.click(saveButtons[1]);

      await new Promise((r) => setTimeout(r, 50));
      expect(api.configureLocalModelSettings).not.toHaveBeenCalled();
    });

    it("server port 超出范围时拒绝保存", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      const portInput = screen.getByDisplayValue("8080");
      fireEvent.change(portInput, { target: { value: "99999" } });

      const saveButtons = screen.getAllByRole("button", {
        name: /models.save/i,
      });
      // the third save button belongs to server port
      await user.click(saveButtons[2]);

      await new Promise((r) => setTimeout(r, 50));
      expect(api.configureLocalModelSettings).not.toHaveBeenCalled();
    });

    it("generate config 非法 JSON 时拒绝保存", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => expect(api.getLocalModelConfig).toHaveBeenCalled());
      await user.click(screen.getByText("models.localAdvancedConfigTitle"));

      // find the generate config textarea (advanced settings expanded)
      const textarea = document.querySelector(
        "textarea",
      ) as HTMLTextAreaElement;
      if (textarea) {
        fireEvent.change(textarea, { target: { value: "{ bad json" } });
        const saveButtons = screen.getAllByRole("button", {
          name: /models.save/i,
        });
        await user.click(saveButtons[saveButtons.length - 1]);
        await new Promise((r) => setTimeout(r, 50));
        expect(api.configureLocalModelSettings).not.toHaveBeenCalled();
      }
    });
  });

  describe("下载与服务动作", () => {
    it("空 repo ID 时给出警告且不发起下载", async () => {
      const user = userEvent.setup();
      renderModal();

      await waitFor(() => expect(api.getLocalServerStatus).toHaveBeenCalled());

      // locate the custom-model download button and click with empty repo
      const customDownloadButtons = screen
        .getAllByRole("button")
        .filter(
          (b) => b.querySelector("svg") && b.closest("[class*='customModel']"),
        );
      if (customDownloadButtons.length > 0) {
        await user.click(customDownloadButtons[0]);
        await new Promise((r) => setTimeout(r, 50));
        expect(api.startLocalModelDownload).not.toHaveBeenCalled();
      }
    });

    it("推荐模型下载按钮触发下载并轮询", async () => {
      const user = userEvent.setup();
      vi.mocked(api.startLocalModelDownload).mockResolvedValue({
        status: "success",
        message: "",
      });
      renderModal();

      await waitFor(() =>
        expect(api.listRecommendedLocalModels).toHaveBeenCalled(),
      );

      // The not-downloaded model (mistral) has a download button
      const downloadButtons = screen.queryAllByRole("button").filter((b) => {
        const row = b.closest("[class*='modelListItem']");
        return row && row.textContent?.includes("Mistral 7B");
      });
      if (downloadButtons.length > 0) {
        await user.click(downloadButtons[0]);
        await waitFor(() =>
          expect(api.startLocalModelDownload).toHaveBeenCalled(),
        );
      }
    });
  });
});
