declare const window: any;

const sdk = window.QwenPaw;
const React = sdk.host.React;
const { useCallback, useEffect, useRef, useState } = React;
const {
  Alert,
  Button,
  Input,
  InputNumber,
  Modal,
  Progress,
  Spin,
  Switch,
  Tag,
  Tooltip,
} = sdk.host.antd;
const {
  CloseOutlined,
  DeleteOutlined,
  DownloadOutlined,
  PlayCircleOutlined,
  QuestionCircleOutlined,
  ReloadOutlined,
  SaveOutlined,
  StopOutlined,
  ThunderboltOutlined,
} = sdk.host.antdIcons;

const pluginId = "local-mlx";

const messages: Record<string, Record<string, string>> = {
  en: {
    title: "QwenPaw Local MLX",
    subtitle:
      "Runs local chat models with MLX on Apple Silicon. The runtime and model files live in this plugin's own data directory.",
    runtime: "MLX runtime",
    runtimeDescription:
      "Managed mlx-lm environment, installed separately from QwenPaw's Python.",
    accelerator: "Accelerator",
    acceleratorHint:
      "MLX uses unified memory and the Apple GPU on supported Macs.",
    install: "Install runtime",
    updateRuntime: "Update runtime",
    installing: "Installing MLX runtime…",
    cancel: "Cancel",
    runtimeInstalled: "Installed",
    runtimeMissing: "Not installed",
    runtimeUpdate: "Update available",
    runtimeUnsupported: "Unsupported",
    running: "Running",
    stopped: "Stopped",
    autoUpdate: "Automatically update MLX runtime",
    autoUpdateHint:
      "Off by default. When enabled, QwenPaw checks when the plugin activates, when you turn on this setting, and after you stop the MLX server. It installs a newer mlx-lm release from PyPI only while the server is idle.",
    serverPort: "Server port",
    serverPortHint:
      "Leave empty to let MLX choose a free port. Changes apply on the next server start.",
    serverPortPlaceholder: "Auto",
    save: "Save",
    saved: "Settings saved",
    saveFailed: "Could not save settings",
    models: "Models",
    modelsDescription:
      "Download recommended 4-bit MLX models, or enter a Hugging Face repository that contains config.json and safetensors weights.",
    installFirst:
      "Install the MLX runtime before downloading or starting a model.",
    unsupported:
      "MLX requires Apple Silicon (macOS on arm64) with macOS 14 or newer.",
    notInstalled: "Not downloaded",
    downloaded: "Downloaded",
    download: "Download",
    start: "Start",
    stop: "Stop",
    delete: "Delete",
    deleting: "Deleting",
    cancelDownload: "Cancel download",
    modelDownloading: "Downloading {{name}}…",
    customModel: "Download custom model",
    customModelPlaceholder:
      "Hugging Face repo ID, e.g. mlx-community/Qwen3-4B-Instruct-2507-4bit",
    customModelHint:
      "MLX models use config.json and safetensors weights and are downloaded from Hugging Face only.",
    runtimeInstallSuccess: "MLX runtime installed",
    runtimeInstallStarted: "MLX runtime install started",
    runtimeInstallFailed: "Could not install the MLX runtime",
    runtimeUpdateStarted: "MLX runtime update started",
    runtimeCancelRequested: "Runtime install cancellation requested",
    modelDownloadStarted: "Model download started",
    modelDownloadFailed: "Could not start the model download",
    modelDownloadSuccess: "Model downloaded",
    modelDownloadCancelRequested: "Model download cancellation requested",
    modelStartSuccess: "MLX server started",
    modelStartFailed: "Could not start the MLX server",
    modelStopSuccess: "MLX server stopped",
    modelStopFailed: "Could not stop the MLX server",
    modelDeleted: "Model deleted",
    modelDeleteFailed: "Could not delete the model",
    switchTitle: "Switch running model",
    switchContent:
      "The MLX server is running {{current}}. Start {{next}} instead?",
    deleteTitle: "Delete model",
    deleteContent: "Delete {{name}} from disk?",
    confirmStop: "Stop server",
    confirmStopContent: "Stop the MLX server? Downloaded models stay on disk.",
    loadFailed: "Could not read the MLX plugin status",
    retry: "Retry",
    downloadServiceFailed: "Could not read download progress",
    runningModel: "Serving {{name}}",
    noModels: "No MLX models are available for this device yet.",
    version: "mlx-lm {{version}}",
    refresh: "Refresh",
  },
  zh: {
    title: "QwenPaw Local MLX",
    subtitle:
      "在 Apple Silicon 上使用 MLX 运行本地对话模型。运行库和模型文件保存在此插件自己的数据目录中。",
    runtime: "MLX 运行库",
    runtimeDescription:
      "独立管理的 mlx-lm 环境，不会改动 QwenPaw 自身的 Python 环境。",
    accelerator: "加速器",
    acceleratorHint: "在受支持的 Mac 上，MLX 使用统一内存和 Apple GPU。",
    install: "安装运行库",
    updateRuntime: "更新运行库",
    installing: "正在安装 MLX 运行库…",
    cancel: "取消",
    runtimeInstalled: "已安装",
    runtimeMissing: "未安装",
    runtimeUpdate: "有可用更新",
    runtimeUnsupported: "不支持",
    running: "运行中",
    stopped: "未运行",
    autoUpdate: "自动更新 MLX 运行库",
    autoUpdateHint:
      "默认关闭。开启后，QwenPaw 会在插件激活、启用此设置以及停止 MLX 服务后检查；仅在服务空闲时从 PyPI 安装较新的 mlx-lm 版本。",
    serverPort: "服务端口",
    serverPortHint: "留空由 MLX 自动选择空闲端口。下次启动服务时生效。",
    serverPortPlaceholder: "自动",
    save: "保存",
    saved: "设置已保存",
    saveFailed: "保存设置失败",
    models: "模型",
    modelsDescription:
      "下载推荐的 4 bit MLX 模型，或填写包含 config.json 和 safetensors 权重的 Hugging Face 仓库。",
    installFirst: "请先安装 MLX 运行库，再下载或启动模型。",
    unsupported:
      "MLX 仅支持 Apple Silicon（arm64 架构的 macOS）且系统版本为 macOS 14 或更高。",
    notInstalled: "未下载",
    downloaded: "已下载",
    download: "下载",
    start: "启动",
    stop: "停止",
    delete: "删除",
    deleting: "删除中",
    cancelDownload: "取消下载",
    modelDownloading: "正在下载 {{name}}…",
    customModel: "下载自定义模型",
    customModelPlaceholder:
      "Hugging Face 仓库 ID，例如 mlx-community/Qwen3-4B-Instruct-2507-4bit",
    customModelHint:
      "MLX 模型使用 config.json 和 safetensors 权重，仅从 Hugging Face 下载。",
    runtimeInstallSuccess: "MLX 运行库安装完成",
    runtimeInstallStarted: "已开始安装 MLX 运行库",
    runtimeInstallFailed: "安装 MLX 运行库失败",
    runtimeUpdateStarted: "已开始更新 MLX 运行库",
    runtimeCancelRequested: "已请求取消安装运行库",
    modelDownloadStarted: "已开始下载模型",
    modelDownloadFailed: "无法开始下载模型",
    modelDownloadSuccess: "模型下载完成",
    modelDownloadCancelRequested: "已请求取消下载模型",
    modelStartSuccess: "MLX 服务已启动",
    modelStartFailed: "启动 MLX 服务失败",
    modelStopSuccess: "MLX 服务已停止",
    modelStopFailed: "停止 MLX 服务失败",
    modelDeleted: "模型已删除",
    modelDeleteFailed: "删除模型失败",
    switchTitle: "切换运行中的模型",
    switchContent: "MLX 服务正在运行 {{current}}。要改为启动 {{next}} 吗？",
    deleteTitle: "删除模型",
    deleteContent: "要从磁盘删除 {{name}} 吗？",
    confirmStop: "停止服务",
    confirmStopContent: "要停止 MLX 服务吗？已下载的模型仍保留在磁盘上。",
    loadFailed: "读取 MLX 插件状态失败",
    retry: "重试",
    downloadServiceFailed: "读取下载进度失败",
    runningModel: "正在运行 {{name}}",
    noModels: "当前设备暂无推荐的 MLX 模型。",
    version: "mlx-lm {{version}}",
    refresh: "刷新",
  },
};

function useLocaleMessages() {
  const locale = String(sdk.host.useLocale() || "en").toLowerCase();
  return locale.startsWith("zh") ? messages.zh : messages.en;
}

async function apiRequest(path: string, options: any = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  const response = await sdk.host.fetch(`/local-mlx${path}`, {
    ...options,
    headers,
  });
  const text = await response.text();
  let payload: any = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = text;
    }
  }
  if (!response.ok) {
    const detail = payload?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : detail
        ? JSON.stringify(detail)
        : `HTTP ${response.status}`;
    throw new Error(message);
  }
  return payload;
}

function formatBytes(value?: number | null) {
  if (!value || value <= 0) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = value;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return `${amount.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function isActiveProgress(progress: any) {
  return ["pending", "downloading", "canceling"].includes(progress?.status);
}

function progressPercent(progress: any) {
  if (
    !progress ||
    !progress.total_bytes ||
    progress.total_bytes <= 0 ||
    typeof progress.downloaded_bytes !== "number"
  ) {
    return undefined;
  }
  return Math.min(
    100,
    Math.round((progress.downloaded_bytes / progress.total_bytes) * 100),
  );
}

function HelpHint({ children, text, label }: any) {
  return (
    <Tooltip title={children}>
      <button
        type="button"
        className="qwenpaw-local-mlx-help"
        aria-label={`${label} · ${text}`}
        onClick={(event: any) => {
          event.preventDefault();
          event.stopPropagation();
        }}
      >
        <QuestionCircleOutlined />
      </button>
    </Tooltip>
  );
}

const pluginCss = `
.qwenpaw-local-mlx-page {
  max-width: 880px;
  margin: 0 auto;
  padding: 24px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  color: var(--app-text);
  font-size: 14px;
  line-height: 1.5;
}
.qwenpaw-local-mlx-header { display: flex; flex-direction: column; gap: 4px; }
.qwenpaw-local-mlx-title { margin: 0; font-size: 22px; font-weight: 600; color: var(--app-text); }
.qwenpaw-local-mlx-subtitle { margin: 0; color: var(--app-text-secondary); font-size: 13px; }
.qwenpaw-local-mlx-card {
  display: flex; flex-direction: column; gap: 16px;
  padding: 20px 24px; border: 1px solid var(--app-border-subtle);
  border-radius: 16px; background: var(--app-surface);
}
.qwenpaw-local-mlx-section-header {
  display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
}
.qwenpaw-local-mlx-section-title { margin: 0; font-size: 15px; font-weight: 600; color: var(--app-text); }
.qwenpaw-local-mlx-section-desc { margin: 4px 0 0; color: var(--app-text-secondary); font-size: 13px; }
.qwenpaw-local-mlx-pills { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.qwenpaw-local-mlx-pill {
  display: inline-flex; align-items: center; min-height: 24px; padding: 0 10px;
  border-radius: 999px; font-size: 12px; font-weight: 500; line-height: 1.4;
}
.qwenpaw-local-mlx-pill-installed { background: var(--app-success-bg); color: var(--app-success-text); }
.qwenpaw-local-mlx-pill-running { background: var(--app-accent-soft); color: var(--app-accent-text); }
.qwenpaw-local-mlx-pill-muted { background: var(--app-surface-subtle); color: var(--app-text-secondary); }
.qwenpaw-local-mlx-pill-dead { background: var(--app-surface-sunken); color: var(--app-text-tertiary); }
.qwenpaw-local-mlx-setting-row {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  min-height: 44px; padding: 10px 12px; border: 1px solid var(--app-border-subtle);
  border-radius: 10px; background: var(--app-surface-subtle);
}
.qwenpaw-local-mlx-setting-label { display: flex; align-items: center; gap: 4px; font-size: 14px; color: var(--app-text); }
.qwenpaw-local-mlx-help {
  display: inline-flex; align-items: center; justify-content: center;
  width: 32px; height: 32px; padding: 0; border: 0; border-radius: 50%;
  background: transparent; color: var(--app-text-tertiary); cursor: pointer;
}
.qwenpaw-local-mlx-help:hover, .qwenpaw-local-mlx-help:focus-visible {
  color: var(--app-text); background: var(--app-fill-hover); outline: none;
}
.qwenpaw-local-mlx-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.qwenpaw-local-mlx-progress { display: flex; flex-direction: column; gap: 8px; }
.qwenpaw-local-mlx-progress-meta { color: var(--app-text-secondary); font-size: 12px; }
.qwenpaw-local-mlx-model-list { display: flex; flex-direction: column; gap: 8px; }
.qwenpaw-local-mlx-model-row {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 16px; border: 1px solid var(--app-border-subtle);
  border-radius: 12px; background: var(--app-surface-subtle);
}
.qwenpaw-local-mlx-model-info { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.qwenpaw-local-mlx-model-name { font-size: 14px; font-weight: 500; color: var(--app-text); overflow-wrap: anywhere; }
.qwenpaw-local-mlx-model-id { font-size: 12px; color: var(--app-text-secondary); overflow-wrap: anywhere; }
.qwenpaw-local-mlx-custom { display: flex; flex-direction: column; gap: 8px; padding-top: 8px; border-top: 1px solid var(--app-border-subtle); }
.qwenpaw-local-mlx-custom-label { display: flex; align-items: center; gap: 4px; font-size: 13px; color: var(--app-text-secondary); }
.qwenpaw-local-mlx-custom-row { display: flex; gap: 8px; align-items: center; }
.qwenpaw-local-mlx-custom-row .ant-input { flex: 1; }
.qwenpaw-local-mlx-notice {
  padding: 10px 12px; border: 1px solid var(--app-border-subtle);
  border-radius: 8px; background: var(--app-surface-subtle);
  color: var(--app-text-secondary); font-size: 13px;
}
.qwenpaw-local-mlx-port-row { display: flex; align-items: center; gap: 8px; }
@media (max-width: 640px) {
  .qwenpaw-local-mlx-page { padding: 16px; }
  .qwenpaw-local-mlx-card { padding: 16px; }
  .qwenpaw-local-mlx-model-row { align-items: flex-start; flex-direction: column; }
  .qwenpaw-local-mlx-custom-row { align-items: stretch; flex-direction: column; }
  .qwenpaw-local-mlx-help { width: 44px; height: 44px; }
}
@media (prefers-reduced-motion: reduce) {
  .qwenpaw-local-mlx-page * { transition: none !important; animation: none !important; }
}
`;

function LocalMlxPage() {
  const text = useLocaleMessages();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [server, setServer] = useState<any>(null);
  const [update, setUpdate] = useState<any>(null);
  const [runtimeProgress, setRuntimeProgress] = useState<any>(null);
  const [modelProgress, setModelProgress] = useState<any>(null);
  const [models, setModels] = useState<any[]>([]);
  const [config, setConfig] = useState<any>({ port: null, auto_update: false });
  const [portValue, setPortValue] = useState<number | null>(null);
  const [customRepo, setCustomRepo] = useState("");
  const [busy, setBusy] = useState("");
  const [savingPort, setSavingPort] = useState(false);
  const [savingAutoUpdate, setSavingAutoUpdate] = useState(false);
  const aliveRef = useRef(true);
  const actionMessage = sdk.host.antd.message;

  const refresh = useCallback(
    async (showLoading = false) => {
      if (showLoading) setLoading(true);
      try {
        const results = await Promise.all([
          apiRequest("/server"),
          apiRequest("/server/update").catch(() => ({ has_update: false })),
          apiRequest("/server/download").catch(() => null),
          apiRequest("/models/download").catch(() => null),
          apiRequest("/models"),
          apiRequest("/config"),
        ]);
        if (!aliveRef.current) return;
        const [
          nextServer,
          nextUpdate,
          nextRuntime,
          nextModelProgress,
          nextModels,
          nextConfig,
        ] = results;
        setServer(nextServer);
        setUpdate(nextUpdate);
        setRuntimeProgress(nextRuntime);
        setModelProgress(nextModelProgress);
        setModels(Array.isArray(nextModels) ? nextModels : []);
        setConfig(nextConfig || { port: null, auto_update: false });
        setPortValue(nextConfig?.port ?? null);
        setError("");
      } catch (failure: any) {
        if (aliveRef.current) {
          setError(failure?.message || text.loadFailed);
        }
      } finally {
        if (aliveRef.current && showLoading) setLoading(false);
      }
    },
    [text.loadFailed],
  );

  useEffect(() => {
    aliveRef.current = true;
    void refresh(true);
    const timer = setInterval(() => {
      void refresh(false);
    }, 3000);
    return () => {
      aliveRef.current = false;
      clearInterval(timer);
    };
  }, [refresh]);

  const notifyError = useCallback(
    (failure: any, fallback: string) => {
      actionMessage.error(failure?.message || fallback);
    },
    [actionMessage],
  );

  const runAction = useCallback(
    async (key: string, action: () => Promise<void>, failureText: string) => {
      if (busy) return;
      setBusy(key);
      try {
        await action();
        await refresh(false);
      } catch (failure: any) {
        notifyError(failure, failureText);
      } finally {
        setBusy("");
      }
    },
    [busy, notifyError, refresh],
  );

  const installed = Boolean(server?.installed);
  const installable = server?.installable !== false;
  const runtimeBusy = isActiveProgress(runtimeProgress);
  const modelBusy = isActiveProgress(modelProgress);
  const runtimePercent = progressPercent(runtimeProgress);
  const modelPercent = progressPercent(modelProgress);
  const runningModelName = server?.model_name || "";
  const runningModel = models.find(
    (model) =>
      model.id === runningModelName ||
      model.local_path === runningModelName ||
      model.name === runningModelName,
  );
  const runningDisplayName = runningModel?.name || runningModelName;

  const handleInstallRuntime = () => {
    void runAction(
      "install-runtime",
      async () => {
        await apiRequest("/server/download", { method: "POST" });
        actionMessage.success(
          installed ? text.runtimeUpdateStarted : text.runtimeInstallStarted,
        );
      },
      text.runtimeInstallFailed,
    );
  };

  const handleCancelRuntime = () => {
    void runAction(
      "cancel-runtime",
      async () => {
        await apiRequest("/server/download", { method: "DELETE" });
        actionMessage.info(text.runtimeCancelRequested);
      },
      text.runtimeInstallFailed,
    );
  };

  const handleAutoUpdate = (checked: boolean) => {
    setSavingAutoUpdate(true);
    setConfig((prev: any) => ({ ...prev, auto_update: checked }));
    void apiRequest("/config", {
      method: "PUT",
      body: JSON.stringify({ auto_update: checked }),
    })
      .then(async () => {
        actionMessage.success(text.saved);
        await refresh(false);
      })
      .catch((failure: any) => {
        setConfig((prev: any) => ({ ...prev, auto_update: !checked }));
        notifyError(failure, text.saveFailed);
      })
      .finally(() => setSavingAutoUpdate(false));
  };

  const handleSavePort = () => {
    setSavingPort(true);
    void apiRequest("/config", {
      method: "PUT",
      body: JSON.stringify({ port: portValue }),
    })
      .then(async () => {
        actionMessage.success(text.saved);
        await refresh(false);
      })
      .catch((failure: any) => notifyError(failure, text.saveFailed))
      .finally(() => setSavingPort(false));
  };

  const handleStartModel = (model: any) => {
    const run = () => {
      void runAction(
        `start:${model.id}`,
        async () => {
          await apiRequest("/server", {
            method: "POST",
            body: JSON.stringify({ model_id: model.id }),
          });
          actionMessage.success(text.modelStartSuccess);
        },
        text.modelStartFailed,
      );
    };
    if (
      server?.running &&
      !(runningModel?.id === model.id || runningModelName === model.local_path)
    ) {
      Modal.confirm({
        title: text.switchTitle,
        content: text.switchContent
          .replace("{{current}}", runningDisplayName || text.running)
          .replace("{{next}}", model.name),
        okText: text.start,
        cancelText: text.cancel,
        onOk: run,
      });
      return;
    }
    run();
  };

  const handleStopServer = () => {
    Modal.confirm({
      title: text.confirmStop,
      content: text.confirmStopContent,
      okText: text.stop,
      cancelText: text.cancel,
      onOk: () =>
        runAction(
          "stop",
          async () => {
            await apiRequest("/server", { method: "DELETE" });
            actionMessage.success(text.modelStopSuccess);
          },
          text.modelStopFailed,
        ),
    });
  };

  const handleDownloadModel = (modelId: string) => {
    void runAction(
      `download:${modelId}`,
      async () => {
        await apiRequest("/models/download", {
          method: "POST",
          body: JSON.stringify({ model_name: modelId, source: "huggingface" }),
        });
        actionMessage.success(text.modelDownloadStarted);
      },
      text.modelDownloadFailed,
    );
  };

  const handleCancelModelDownload = () => {
    void runAction(
      "cancel-model-download",
      async () => {
        await apiRequest("/models/download", { method: "DELETE" });
        actionMessage.info(text.modelDownloadCancelRequested);
      },
      text.modelDownloadFailed,
    );
  };

  const handleDeleteModel = (model: any) => {
    Modal.confirm({
      title: text.deleteTitle,
      content: text.deleteContent.replace("{{name}}", model.name),
      okText: text.delete,
      okButtonProps: { danger: true },
      cancelText: text.cancel,
      onOk: () =>
        runAction(
          `delete:${model.id}`,
          async () => {
            await apiRequest(`/models/${encodeURIComponent(model.id)}`, {
              method: "DELETE",
            });
            actionMessage.success(text.modelDeleted);
          },
          text.modelDeleteFailed,
        ),
    });
  };

  const sortedModels = [...models].sort((left, right) => {
    if (Boolean(left.downloaded) !== Boolean(right.downloaded)) {
      return left.downloaded ? -1 : 1;
    }
    return String(left.name).localeCompare(String(right.name));
  });

  const runtimeBadge = !installable
    ? {
        className: "qwenpaw-local-mlx-pill-dead",
        label: text.runtimeUnsupported,
      }
    : update?.has_update
    ? {
        className: "qwenpaw-local-mlx-pill-installed",
        label: text.runtimeUpdate,
      }
    : installed
    ? {
        className: "qwenpaw-local-mlx-pill-installed",
        label: text.runtimeInstalled,
      }
    : { className: "qwenpaw-local-mlx-pill-muted", label: text.runtimeMissing };

  const acceleratorLabel =
    server?.accelerator === "metal"
      ? `Metal · ${server?.device_name || "Apple GPU"}`
      : server?.accelerator === "cpu"
      ? "CPU"
      : "Metal";

  const customRepoValid = customRepo.trim().includes("/");

  return (
    <>
      <style>{pluginCss}</style>
      <div className="qwenpaw-local-mlx-page">
        <div className="qwenpaw-local-mlx-header">
          <h1 className="qwenpaw-local-mlx-title">{text.title}</h1>
          <p className="qwenpaw-local-mlx-subtitle">{text.subtitle}</p>
        </div>

        {error ? (
          <Alert
            type="error"
            showIcon
            message={error}
            action={
              <Button
                size="small"
                icon={<ReloadOutlined />}
                onClick={() => void refresh(true)}
              >
                {text.retry}
              </Button>
            }
          />
        ) : null}

        {!installable && server?.message ? (
          <Alert
            type="warning"
            showIcon
            message={server.message || text.unsupported}
          />
        ) : null}

        <Spin spinning={loading}>
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <section
              className="qwenpaw-local-mlx-card"
              aria-label={text.runtime}
            >
              <div className="qwenpaw-local-mlx-section-header">
                <div>
                  <h2 className="qwenpaw-local-mlx-section-title">
                    {text.runtime}
                  </h2>
                  <p className="qwenpaw-local-mlx-section-desc">
                    {text.runtimeDescription}
                  </p>
                </div>
                <div className="qwenpaw-local-mlx-actions">
                  {!runtimeBusy &&
                  installable &&
                  (!installed || update?.has_update) ? (
                    <Button
                      type="primary"
                      icon={
                        update?.has_update ? (
                          <ReloadOutlined />
                        ) : (
                          <DownloadOutlined />
                        )
                      }
                      loading={busy === "install-runtime"}
                      disabled={Boolean(busy)}
                      onClick={handleInstallRuntime}
                    >
                      {!installed ? text.install : text.updateRuntime}
                    </Button>
                  ) : null}
                  {runtimeBusy ? (
                    <Button
                      danger
                      icon={<CloseOutlined />}
                      loading={runtimeProgress?.status === "canceling"}
                      onClick={handleCancelRuntime}
                    >
                      {text.cancel}
                    </Button>
                  ) : null}
                </div>
              </div>

              <div className="qwenpaw-local-mlx-pills">
                <span
                  className={`qwenpaw-local-mlx-pill ${runtimeBadge.className}`}
                >
                  {runtimeBadge.label}
                </span>
                {server?.version ? (
                  <span className="qwenpaw-local-mlx-pill qwenpaw-local-mlx-pill-muted">
                    {text.version.replace("{{version}}", server.version)}
                  </span>
                ) : null}
                <span className="qwenpaw-local-mlx-pill qwenpaw-local-mlx-pill-muted">
                  <ThunderboltOutlined style={{ marginRight: 4 }} />
                  {acceleratorLabel}
                </span>
                {installed ? (
                  <span
                    className={`qwenpaw-local-mlx-pill ${
                      server?.running
                        ? "qwenpaw-local-mlx-pill-running"
                        : "qwenpaw-local-mlx-pill-dead"
                    }`}
                  >
                    {server?.running ? text.running : text.stopped}
                  </span>
                ) : null}
              </div>

              {runtimeBusy ? (
                <div className="qwenpaw-local-mlx-progress">
                  <Progress
                    percent={runtimePercent}
                    showInfo={false}
                    status="active"
                    strokeColor="var(--app-accent)"
                  />
                  <span className="qwenpaw-local-mlx-progress-meta">
                    {text.installing}
                  </span>
                </div>
              ) : null}

              <div className="qwenpaw-local-mlx-setting-row">
                <span className="qwenpaw-local-mlx-setting-label">
                  {text.autoUpdate}
                  <HelpHint label={text.autoUpdate} text={text.autoUpdateHint}>
                    {text.autoUpdateHint}
                  </HelpHint>
                </span>
                <Switch
                  checked={Boolean(config.auto_update)}
                  loading={savingAutoUpdate}
                  aria-label={text.autoUpdate}
                  onChange={handleAutoUpdate}
                />
              </div>

              <div className="qwenpaw-local-mlx-setting-row">
                <span className="qwenpaw-local-mlx-setting-label">
                  {text.serverPort}
                  <HelpHint label={text.serverPort} text={text.serverPortHint}>
                    {text.serverPortHint}
                  </HelpHint>
                </span>
                <div className="qwenpaw-local-mlx-port-row">
                  <InputNumber
                    min={1}
                    max={65535}
                    precision={0}
                    value={portValue}
                    placeholder={text.serverPortPlaceholder}
                    aria-label={text.serverPort}
                    onChange={(value: any) =>
                      setPortValue(
                        typeof value === "number" ? Math.trunc(value) : null,
                      )
                    }
                    style={{ width: 120 }}
                  />
                  <Button
                    type="primary"
                    size="small"
                    icon={<SaveOutlined />}
                    loading={savingPort}
                    disabled={portValue === (config.port ?? null)}
                    onClick={handleSavePort}
                  >
                    {text.save}
                  </Button>
                </div>
              </div>
            </section>

            <section
              className="qwenpaw-local-mlx-card"
              aria-label={text.models}
            >
              <div className="qwenpaw-local-mlx-section-header">
                <div>
                  <h2 className="qwenpaw-local-mlx-section-title">
                    {text.models}
                  </h2>
                  <p className="qwenpaw-local-mlx-section-desc">
                    {text.modelsDescription}
                  </p>
                </div>
                {server?.running ? (
                  <div className="qwenpaw-local-mlx-actions">
                    <Button
                      icon={<StopOutlined />}
                      loading={busy === "stop"}
                      disabled={Boolean(busy)}
                      onClick={handleStopServer}
                    >
                      {text.stop}
                    </Button>
                  </div>
                ) : null}
              </div>

              {installed && server?.running && runningDisplayName ? (
                <div className="qwenpaw-local-mlx-notice">
                  {text.runningModel.replace("{{name}}", runningDisplayName)}
                </div>
              ) : null}

              {!installed ? (
                <div className="qwenpaw-local-mlx-notice">
                  {text.installFirst}
                </div>
              ) : null}

              {modelBusy ? (
                <div className="qwenpaw-local-mlx-progress">
                  <Progress
                    percent={modelPercent}
                    showInfo={false}
                    status="active"
                    strokeColor="var(--app-accent)"
                  />
                  <div
                    className="qwenpaw-local-mlx-actions"
                    style={{ justifyContent: "space-between" }}
                  >
                    <span className="qwenpaw-local-mlx-progress-meta">
                      {text.modelDownloading.replace(
                        "{{name}}",
                        modelProgress?.model_name || "",
                      )}
                    </span>
                    <Button
                      danger
                      size="small"
                      icon={<CloseOutlined />}
                      loading={modelProgress?.status === "canceling"}
                      onClick={handleCancelModelDownload}
                    >
                      {text.cancelDownload}
                    </Button>
                  </div>
                </div>
              ) : null}

              <div className="qwenpaw-local-mlx-model-list">
                {sortedModels.length === 0 ? (
                  <div className="qwenpaw-local-mlx-notice">
                    {text.noModels}
                  </div>
                ) : (
                  sortedModels.map((model) => {
                    const isRunning =
                      server?.running &&
                      (runningModel?.id === model.id ||
                        runningModelName === model.local_path ||
                        runningModelName === model.id ||
                        runningModelName === model.name);
                    const isDownloading =
                      modelBusy && modelProgress?.model_name === model.id;
                    const startBusy = busy === `start:${model.id}`;
                    const downloadBusy = busy === `download:${model.id}`;
                    const deleteBusy = busy === `delete:${model.id}`;
                    return (
                      <div
                        className="qwenpaw-local-mlx-model-row"
                        key={model.id}
                      >
                        <div className="qwenpaw-local-mlx-model-info">
                          <span className="qwenpaw-local-mlx-model-name">
                            {model.name}
                          </span>
                          <span className="qwenpaw-local-mlx-model-id">
                            {model.id}
                            {model.size_bytes
                              ? ` · ${formatBytes(model.size_bytes)}`
                              : ""}
                          </span>
                          <div
                            className="qwenpaw-local-mlx-pills"
                            style={{ marginTop: 4 }}
                          >
                            <span
                              className={`qwenpaw-local-mlx-pill ${
                                model.downloaded
                                  ? "qwenpaw-local-mlx-pill-installed"
                                  : "qwenpaw-local-mlx-pill-muted"
                              }`}
                            >
                              {model.downloaded
                                ? text.downloaded
                                : text.notInstalled}
                            </span>
                            {isRunning ? (
                              <span className="qwenpaw-local-mlx-pill qwenpaw-local-mlx-pill-running">
                                {text.running}
                              </span>
                            ) : null}
                          </div>
                        </div>
                        <div className="qwenpaw-local-mlx-actions">
                          {!model.downloaded ? (
                            <Button
                              type="primary"
                              icon={<DownloadOutlined />}
                              loading={downloadBusy}
                              disabled={
                                !installed || Boolean(busy) || modelBusy
                              }
                              onClick={() => handleDownloadModel(model.id)}
                            >
                              {text.download}
                            </Button>
                          ) : null}
                          {model.downloaded && !isRunning ? (
                            <Button
                              type="primary"
                              icon={<PlayCircleOutlined />}
                              loading={startBusy}
                              disabled={!installed || Boolean(busy)}
                              onClick={() => handleStartModel(model)}
                            >
                              {text.start}
                            </Button>
                          ) : null}
                          {model.downloaded ? (
                            <Button
                              danger
                              icon={<DeleteOutlined />}
                              loading={deleteBusy}
                              disabled={Boolean(busy) || isRunning || modelBusy}
                              onClick={() => handleDeleteModel(model)}
                            >
                              {deleteBusy ? text.deleting : text.delete}
                            </Button>
                          ) : null}
                        </div>
                      </div>
                    );
                  })
                )}
              </div>

              <div className="qwenpaw-local-mlx-custom">
                <label
                  className="qwenpaw-local-mlx-custom-label"
                  htmlFor="local-mlx-custom-repo"
                >
                  {text.customModel}
                  <HelpHint
                    label={text.customModel}
                    text={text.customModelHint}
                  >
                    {text.customModelHint}
                  </HelpHint>
                </label>
                <div className="qwenpaw-local-mlx-custom-row">
                  <Input
                    id="local-mlx-custom-repo"
                    value={customRepo}
                    placeholder={text.customModelPlaceholder}
                    disabled={!installed || Boolean(busy) || modelBusy}
                    onChange={(event: any) => setCustomRepo(event.target.value)}
                    onPressEnter={() => {
                      if (installed && customRepoValid && !busy && !modelBusy) {
                        handleDownloadModel(customRepo.trim());
                      }
                    }}
                  />
                  <Button
                    type="primary"
                    icon={<DownloadOutlined />}
                    loading={busy === "download:custom"}
                    disabled={
                      !installed ||
                      !customRepoValid ||
                      Boolean(busy) ||
                      modelBusy
                    }
                    onClick={() => {
                      const value = customRepo.trim();
                      if (!value) return;
                      setCustomRepo("");
                      setBusy("download:custom");
                      void apiRequest("/models/download", {
                        method: "POST",
                        body: JSON.stringify({
                          model_name: value,
                          source: "huggingface",
                        }),
                      })
                        .then(async () => {
                          actionMessage.success(text.modelDownloadStarted);
                          await refresh(false);
                        })
                        .catch((failure: any) =>
                          notifyError(failure, text.modelDownloadFailed),
                        )
                        .finally(() => setBusy(""));
                    }}
                  >
                    {text.download}
                  </Button>
                </div>
              </div>
            </section>
          </div>
        </Spin>
      </div>
    </>
  );
}

sdk.modules ??= {};
const ownModule = (sdk.modules[pluginId] ??= {});
ownModule.page?.dispose?.();
ownModule.menu?.dispose?.();

ownModule.page = sdk.route.add(pluginId, {
  id: "local-mlx.page",
  path: "/settings/local-mlx",
  component: LocalMlxPage,
  meta: {
    domain: "settings",
    title: (locale: string) =>
      String(locale).toLowerCase().startsWith("zh")
        ? "QwenPaw Local MLX"
        : "QwenPaw Local MLX",
    description: (locale: string) =>
      String(locale).toLowerCase().startsWith("zh")
        ? "管理 MLX 运行库和本地模型"
        : "Manage the MLX runtime and local models",
    scope: "global",
    layout: "standard",
    navigation: "settings",
  },
});

ownModule.menu = sdk.menu.add(pluginId, {
  id: "local-mlx.settings",
  location: "primary.settings",
  parentId: "core.settings-group",
  route: "local-mlx.page",
  label: "QwenPaw Local MLX",
  icon: sdk.host.antdIcons.ThunderboltOutlined,
  order: 21,
});
