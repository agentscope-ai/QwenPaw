import { SharedModal } from "@/components/interaction/SharedModal";
import { useState, useEffect, useCallback, useRef, useMemo } from "react";
import {
  Button,
  Input,
  InputNumber,
  Modal,
  Select,
  Switch,
  Tooltip,
} from "@agentscope-ai/design";
import { useAppMessage } from "../../../../../hooks/useAppMessage.ts";
import {
  X as CloseOutlined,
  Download as DownloadOutlined,
  ChevronDown as DownOutlined,
  Save as SaveOutlined,
} from "lucide-react";
import { Progress, Segmented } from "antd";
import type {
  LocalModelConfig,
  ProviderInfo,
  LocalDownloadProgress,
  LocalDownloadSource,
  LocalEngineId,
  LocalEngineInfo,
  LocalModelInfo,
  LocalServerStatus,
  LocalServerUpdateStatus,
} from "../../../../../api/types";
import api from "../../../../../api";
import { useTranslation } from "react-i18next";
import styles from "../../index.module.less";
import { JsonConfigEditor } from "./JsonConfigEditor.tsx";
import { LocalModelRow } from "./local-models/LocalModelRow";
import { LocalRuntimePanel } from "./local-models/LocalRuntimePanel";
import huggingFaceLogo from "./local-models/huggingface.svg";
import modelScopeLogo from "./local-models/modelscope.png";
import {
  formatProgressText,
  getProgressPercent,
  isDownloadActive,
} from "./local-models/shared";

const POLL_INTERVAL_MS = 3000;
const DEFAULT_LOCAL_MAX_CONTEXT_LENGTH = 65536;
const MIN_LOCAL_MAX_CONTEXT_LENGTH = 32768;
const MIN_LOCAL_SERVER_PORT = 1;
const MAX_LOCAL_SERVER_PORT = 65535;

type LocalDownloadStatus = LocalDownloadProgress["status"];

function getInitialLocalModelConfig(config?: LocalModelConfig | null): {
  maxContextLength: number;
  port: number | null;
  gpuAcceleration: boolean;
  autoUpdate: boolean;
} {
  return {
    maxContextLength:
      typeof config?.max_context_length === "number" &&
      Number.isInteger(config.max_context_length) &&
      config.max_context_length >= MIN_LOCAL_MAX_CONTEXT_LENGTH
        ? config.max_context_length
        : DEFAULT_LOCAL_MAX_CONTEXT_LENGTH,
    port:
      typeof config?.port === "number" &&
      Number.isInteger(config.port) &&
      config.port >= MIN_LOCAL_SERVER_PORT &&
      config.port <= MAX_LOCAL_SERVER_PORT
        ? config.port
        : null,
    gpuAcceleration: config?.gpu_acceleration !== false,
    autoUpdate: config?.auto_update === true,
  };
}

function isRuntimeMetadataPending(
  status: LocalServerStatus | null | undefined,
): boolean {
  return (
    Boolean(status?.installed) &&
    (status?.accelerator === null || status?.version === null)
  );
}

function isSameServerStatus(
  left: LocalServerStatus | null,
  right: LocalServerStatus | null,
): boolean {
  return (
    left?.available === right?.available &&
    left?.installable === right?.installable &&
    left?.installed === right?.installed &&
    left?.id === right?.id &&
    left?.port === right?.port &&
    left?.model_name === right?.model_name &&
    left?.message === right?.message &&
    left?.accelerator === right?.accelerator &&
    left?.device_name === right?.device_name &&
    left?.version === right?.version
  );
}

function isSameServerUpdateStatus(
  left: LocalServerUpdateStatus | null,
  right: LocalServerUpdateStatus | null,
): boolean {
  return left?.has_update === right?.has_update;
}

function isSameDownloadProgress(
  left: LocalDownloadProgress | null,
  right: LocalDownloadProgress | null,
): boolean {
  return (
    left?.status === right?.status &&
    left?.model_name === right?.model_name &&
    left?.downloaded_bytes === right?.downloaded_bytes &&
    left?.total_bytes === right?.total_bytes &&
    left?.speed_bytes_per_sec === right?.speed_bytes_per_sec &&
    left?.source === right?.source &&
    left?.error === right?.error
  );
}

interface LocalStatusSnapshot {
  server: LocalServerStatus;
  runtime: LocalDownloadProgress;
  model: LocalDownloadProgress;
}

function isBusyDownloadStatus(status: LocalDownloadStatus | null | undefined) {
  return (
    status === "pending" || status === "downloading" || status === "canceling"
  );
}

interface LocalModelManageModalProps {
  provider: ProviderInfo;
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
}

export function LocalModelManageModal({
  provider,
  open,
  onClose,
  onSaved,
}: LocalModelManageModalProps) {
  const { t } = useTranslation();
  const [engine, setEngine] = useState<LocalEngineId>("llamacpp");
  const [engines, setEngines] = useState<LocalEngineInfo[]>([]);
  const [localModels, setLocalModels] = useState<LocalModelInfo[]>([]);
  const [catalogSource, setCatalogSource] =
    useState<LocalDownloadSource>("huggingface");
  const [customModelRepoId, setCustomModelRepoId] = useState("");
  const [customModelSource, setCustomModelSource] =
    useState<LocalDownloadSource>("huggingface");
  const [loadingLocal, setLoadingLocal] = useState(false);
  const [loadingStatus, setLoadingStatus] = useState(false);
  const [serverStatus, setServerStatus] = useState<LocalServerStatus | null>(
    null,
  );
  const [serverUpdateStatus, setServerUpdateStatus] =
    useState<LocalServerUpdateStatus | null>(null);
  const [runtimeDownload, setRuntimeDownload] =
    useState<LocalDownloadProgress | null>(null);
  const [modelDownload, setModelDownload] =
    useState<LocalDownloadProgress | null>(null);
  const [startingModelName, setStartingModelName] = useState<string | null>(
    null,
  );
  const [deletingModelName, setDeletingModelName] = useState<string | null>(
    null,
  );
  const [stoppingServer, setStoppingServer] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [advancedSaving, setAdvancedSaving] = useState(false);
  const [loadingLocalConfig, setLoadingLocalConfig] = useState(false);
  const [maxContextLength, setMaxContextLength] = useState<number>(
    DEFAULT_LOCAL_MAX_CONTEXT_LENGTH,
  );
  const [savedMaxContextLength, setSavedMaxContextLength] = useState<number>(
    DEFAULT_LOCAL_MAX_CONTEXT_LENGTH,
  );
  const [serverPort, setServerPort] = useState<number | null>(null);
  const [savedServerPort, setSavedServerPort] = useState<number | null>(null);
  const [gpuAcceleration, setGpuAcceleration] = useState(true);
  const [savedGpuAcceleration, setSavedGpuAcceleration] = useState(true);
  const [autoUpdate, setAutoUpdate] = useState(false);
  const [savedAutoUpdate, setSavedAutoUpdate] = useState(false);
  const [generateKwargsText, setGenerateKwargsText] = useState("");
  const [savedGenerateKwargsText, setSavedGenerateKwargsText] = useState("");
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const engineRef = useRef<LocalEngineId>("llamacpp");
  const serverStatusRef = useRef<LocalServerStatus | null>(null);
  const modelDownloadRef = useRef<LocalDownloadProgress | null>(null);
  const previousRuntimeStatusRef = useRef<string | null>(null);
  const previousModelStatusRef = useRef<string | null>(null);
  const onSavedRef = useRef(onSaved);
  const initializedOpenRef = useRef(false);

  const { message } = useAppMessage();

  useEffect(() => {
    onSavedRef.current = onSaved;
  }, [onSaved]);

  const initialLocalConfig = useMemo(
    () => ({
      generateKwargsText:
        Object.keys(provider.generate_kwargs ?? {}).length > 0
          ? JSON.stringify(provider.generate_kwargs, null, 2)
          : "",
    }),
    [provider.generate_kwargs],
  );
  const initialLocalConfigRef = useRef(initialLocalConfig);
  initialLocalConfigRef.current = initialLocalConfig;

  const parseGenerateConfig = useCallback(
    (value?: string) => {
      const trimmed = value?.trim();
      if (!trimmed) {
        return undefined;
      }

      let parsed: unknown;
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        throw new Error(t("models.generateConfigInvalidJson"));
      }

      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error(t("models.generateConfigMustBeObject"));
      }

      return parsed as Record<string, unknown>;
    },
    [t],
  );

  const generateKwargsError = useMemo(() => {
    try {
      parseGenerateConfig(generateKwargsText);
      return null;
    } catch (error) {
      return error instanceof Error
        ? error.message
        : t("models.generateConfigInvalidJson");
    }
  }, [generateKwargsText, parseGenerateConfig, t]);

  const getLocalModelDisplayName = useCallback(
    (modelId: string | null) => {
      if (!modelId) {
        return null;
      }
      return (
        localModels.find(
          (model) => model.id === modelId || model.local_path === modelId,
        )?.name ?? modelId
      );
    },
    [localModels],
  );

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const fetchLocalModels = useCallback(
    async (targetEngine: LocalEngineId = engineRef.current) => {
      setLoadingLocal(true);
      try {
        const data = await api.listRecommendedLocalModels(targetEngine);
        setLocalModels(Array.isArray(data) ? data : []);
      } catch {
        setLocalModels([]);
      } finally {
        setLoadingLocal(false);
      }
    },
    [],
  );

  const fetchLocalConfig = useCallback(async () => {
    setLoadingLocalConfig(true);
    try {
      const config = await api.getLocalModelConfig();
      const normalizedConfig = getInitialLocalModelConfig(config);
      setMaxContextLength(normalizedConfig.maxContextLength);
      setSavedMaxContextLength(normalizedConfig.maxContextLength);
      setServerPort(normalizedConfig.port);
      setSavedServerPort(normalizedConfig.port);
      setGpuAcceleration(normalizedConfig.gpuAcceleration);
      setSavedGpuAcceleration(normalizedConfig.gpuAcceleration);
      setAutoUpdate(normalizedConfig.autoUpdate);
      setSavedAutoUpdate(normalizedConfig.autoUpdate);
      return { ...normalizedConfig, engine: config?.engine };
    } catch {
      const fallbackConfig = getInitialLocalModelConfig();
      setMaxContextLength(fallbackConfig.maxContextLength);
      setSavedMaxContextLength(fallbackConfig.maxContextLength);
      setServerPort(fallbackConfig.port);
      setSavedServerPort(fallbackConfig.port);
      setGpuAcceleration(fallbackConfig.gpuAcceleration);
      setSavedGpuAcceleration(fallbackConfig.gpuAcceleration);
      setAutoUpdate(fallbackConfig.autoUpdate);
      setSavedAutoUpdate(fallbackConfig.autoUpdate);
      return {
        ...fallbackConfig,
        engine: undefined as LocalEngineId | undefined,
      };
    } finally {
      setLoadingLocalConfig(false);
    }
  }, []);

  const setModelDownloadState = useCallback(
    (
      value:
        | LocalDownloadProgress
        | null
        | ((
            prev: LocalDownloadProgress | null,
          ) => LocalDownloadProgress | null),
    ) => {
      setModelDownload((prev) => {
        const next = typeof value === "function" ? value(prev) : value;
        modelDownloadRef.current = next;
        return next;
      });
    },
    [],
  );

  const refreshUpdateStatus = useCallback(
    async (
      nextServerStatus?: LocalServerStatus | null,
      targetEngine: LocalEngineId = engineRef.current,
    ) => {
      const effectiveServerStatus = nextServerStatus ?? serverStatusRef.current;

      if (
        !effectiveServerStatus?.installable ||
        !effectiveServerStatus.installed
      ) {
        const fallbackStatus = { has_update: false };
        setServerUpdateStatus((prev) =>
          isSameServerUpdateStatus(prev, fallbackStatus)
            ? prev
            : fallbackStatus,
        );
        return fallbackStatus;
      }

      try {
        const nextUpdateStatus = await api.getLocalServerUpdateStatus(
          targetEngine,
        );
        setServerUpdateStatus((prev) =>
          isSameServerUpdateStatus(prev, nextUpdateStatus)
            ? prev
            : nextUpdateStatus,
        );
        return nextUpdateStatus;
      } catch {
        return null;
      }
    },
    [],
  );

  const refreshStatus = useCallback(
    async (
      showLoading = false,
      targetEngine: LocalEngineId = engineRef.current,
    ) => {
      if (showLoading) {
        setLoadingStatus(true);
      }
      try {
        const [nextServerStatus, nextRuntimeDownload, nextModelDownload] =
          await Promise.all([
            api.getLocalServerStatus(targetEngine),
            api.getLocalEngineDownloadProgress(targetEngine),
            api.getLocalModelDownloadProgress(),
          ]);

        serverStatusRef.current = nextServerStatus;
        setServerStatus((prev) =>
          isSameServerStatus(prev, nextServerStatus) ? prev : nextServerStatus,
        );
        if (!nextServerStatus.installable || !nextServerStatus.installed) {
          setServerUpdateStatus((prev) =>
            isSameServerUpdateStatus(prev, { has_update: false })
              ? prev
              : { has_update: false },
          );
        }
        setRuntimeDownload((prev) =>
          isSameDownloadProgress(prev, nextRuntimeDownload)
            ? prev
            : nextRuntimeDownload,
        );
        setModelDownloadState((prev) =>
          isSameDownloadProgress(prev, nextModelDownload)
            ? prev
            : nextModelDownload,
        );

        const runtimeJustCompleted =
          (previousRuntimeStatusRef.current === "pending" ||
            previousRuntimeStatusRef.current === "downloading") &&
          nextRuntimeDownload.status === "completed";

        if (runtimeJustCompleted) {
          message.success(
            targetEngine === "mlx"
              ? t("models.localMlxInstallSuccess")
              : t("models.localLlamacppInstallSuccess"),
          );
          setServerUpdateStatus((prev) =>
            isSameServerUpdateStatus(prev, { has_update: false })
              ? prev
              : { has_update: false },
          );
          void refreshUpdateStatus(nextServerStatus, targetEngine);
        }

        if (
          (previousModelStatusRef.current === "pending" ||
            previousModelStatusRef.current === "downloading") &&
          nextModelDownload.status === "completed"
        ) {
          message.success(t("models.localDownloadSuccess"));
          onSavedRef.current();
          void fetchLocalModels(targetEngine);
        }

        if (
          previousRuntimeStatusRef.current !== "failed" &&
          nextRuntimeDownload.status === "failed"
        ) {
          message.error(
            nextRuntimeDownload.error ||
              (targetEngine === "mlx"
                ? t("models.localMlxInstallFailed")
                : t("models.localLlamacppInstallFailed")),
          );
        }
        if (
          previousModelStatusRef.current !== "failed" &&
          nextModelDownload.status === "failed" &&
          nextModelDownload.error
        ) {
          message.error(nextModelDownload.error);
        }

        previousRuntimeStatusRef.current = nextRuntimeDownload.status;
        previousModelStatusRef.current = nextModelDownload.status;

        if (
          !isBusyDownloadStatus(nextRuntimeDownload.status) &&
          !isBusyDownloadStatus(nextModelDownload.status) &&
          !isRuntimeMetadataPending(nextServerStatus) &&
          !runtimeJustCompleted
        ) {
          stopPolling();
        }

        return {
          server: nextServerStatus,
          runtime: nextRuntimeDownload,
          model: nextModelDownload,
        } satisfies LocalStatusSnapshot;
      } catch {
        return null;
      } finally {
        if (showLoading) {
          setLoadingStatus(false);
        }
      }
    },
    [
      fetchLocalModels,
      message,
      refreshUpdateStatus,
      setModelDownloadState,
      stopPolling,
      t,
    ],
  );

  const startPolling = useCallback(() => {
    if (pollRef.current) return;
    pollRef.current = setInterval(() => {
      void refreshStatus();
    }, POLL_INTERVAL_MS);
  }, [refreshStatus]);

  const handleEngineChange = useCallback(
    (nextEngine: LocalEngineId) => {
      if (nextEngine === engine) {
        return;
      }
      void (async () => {
        try {
          await api.configureLocalModelSettings({ engine: nextEngine });
        } catch (error) {
          const errMsg =
            error instanceof Error
              ? error.message
              : t("models.localAdvancedConfigSaveFailed");
          message.error(errMsg);
          return;
        }
        stopPolling();
        engineRef.current = nextEngine;
        setEngine(nextEngine);
        if (nextEngine === "mlx") {
          setCatalogSource("huggingface");
          setCustomModelSource("huggingface");
        }
        serverStatusRef.current = null;
        setServerStatus(null);
        setLocalModels([]);
        setRuntimeDownload(null);
        setServerUpdateStatus({ has_update: false });
        previousRuntimeStatusRef.current = null;

        const statuses = await refreshStatus(true, nextEngine);
        await fetchLocalModels(nextEngine);
        void refreshUpdateStatus(statuses?.server ?? null, nextEngine);
        if (
          statuses &&
          (isBusyDownloadStatus(statuses.runtime.status) ||
            isBusyDownloadStatus(statuses.model.status) ||
            isRuntimeMetadataPending(statuses.server))
        ) {
          startPolling();
        }
      })();
    },
    [
      engine,
      fetchLocalModels,
      message,
      refreshStatus,
      refreshUpdateStatus,
      startPolling,
      stopPolling,
      t,
    ],
  );

  useEffect(() => {
    if (!open) {
      initializedOpenRef.current = false;
      return;
    }

    if (initializedOpenRef.current) {
      return;
    }
    initializedOpenRef.current = true;

    setAdvancedOpen(false);
    setMaxContextLength(DEFAULT_LOCAL_MAX_CONTEXT_LENGTH);
    setSavedMaxContextLength(DEFAULT_LOCAL_MAX_CONTEXT_LENGTH);
    setServerPort(null);
    setSavedServerPort(null);
    setGpuAcceleration(true);
    setSavedGpuAcceleration(true);
    setAutoUpdate(false);
    setSavedAutoUpdate(false);
    setGenerateKwargsText(initialLocalConfigRef.current.generateKwargsText);
    setSavedGenerateKwargsText(
      initialLocalConfigRef.current.generateKwargsText,
    );
    serverStatusRef.current = null;
    setServerStatus(null);
    setRuntimeDownload(null);
    setLocalModels([]);
    previousRuntimeStatusRef.current = null;

    void (async () => {
      const [config, engineList] = await Promise.all([
        fetchLocalConfig(),
        api.getLocalEngines().catch(() => [] as LocalEngineInfo[]),
      ]);
      setEngines(engineList);
      const mlxInstallable = engineList.some(
        (item) => item.id === "mlx" && item.installable,
      );
      const initialEngine: LocalEngineId =
        config.engine === "mlx" && mlxInstallable ? "mlx" : "llamacpp";
      engineRef.current = initialEngine;
      setEngine(initialEngine);

      const statuses = await refreshStatus(true, initialEngine);
      await fetchLocalModels(initialEngine);
      void refreshUpdateStatus(statuses?.server ?? null, initialEngine);
      if (
        statuses &&
        (isBusyDownloadStatus(statuses.runtime.status) ||
          isBusyDownloadStatus(statuses.model.status) ||
          isRuntimeMetadataPending(statuses.server))
      ) {
        startPolling();
      }
    })();

    return () => stopPolling();
  }, [
    fetchLocalConfig,
    fetchLocalModels,
    open,
    refreshStatus,
    refreshUpdateStatus,
    startPolling,
    stopPolling,
  ]);

  const handleSaveMaxContextLength = useCallback(async () => {
    if (!Number.isInteger(maxContextLength)) {
      message.error(t("models.localMaxContextLengthRequired"));
      return;
    }

    if (maxContextLength < MIN_LOCAL_MAX_CONTEXT_LENGTH) {
      message.error(
        t("models.localMaxContextLengthMin", {
          min: MIN_LOCAL_MAX_CONTEXT_LENGTH,
        }),
      );
      return;
    }

    setAdvancedSaving(true);
    try {
      await api.configureLocalModelSettings({
        max_context_length: maxContextLength,
      });
      setSavedMaxContextLength(maxContextLength);
      message.success(t("models.localAdvancedConfigSaved"));
      await onSavedRef.current();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.localAdvancedConfigSaveFailed");
      message.error(errMsg);
    } finally {
      setAdvancedSaving(false);
    }
  }, [maxContextLength, message, t]);

  const handleSaveServerPort = useCallback(async () => {
    if (
      serverPort !== null &&
      (!Number.isInteger(serverPort) ||
        serverPort < MIN_LOCAL_SERVER_PORT ||
        serverPort > MAX_LOCAL_SERVER_PORT)
    ) {
      message.error(
        t("models.localServerPortRange", {
          min: MIN_LOCAL_SERVER_PORT,
          max: MAX_LOCAL_SERVER_PORT,
        }),
      );
      return;
    }

    setAdvancedSaving(true);
    try {
      await api.configureLocalModelSettings({
        port: serverPort,
      });
      setSavedServerPort(serverPort);
      message.success(t("models.localAdvancedConfigSaved"));
      await onSavedRef.current();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.localAdvancedConfigSaveFailed");
      message.error(errMsg);
    } finally {
      setAdvancedSaving(false);
    }
  }, [message, serverPort, t]);

  const handleSaveGpuAcceleration = useCallback(async () => {
    setAdvancedSaving(true);
    try {
      await api.configureLocalModelSettings({
        gpu_acceleration: gpuAcceleration,
      });
      setSavedGpuAcceleration(gpuAcceleration);
      message.success(t("models.localAdvancedConfigSaved"));
      await onSavedRef.current();
      await refreshStatus();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.localAdvancedConfigSaveFailed");
      message.error(errMsg);
    } finally {
      setAdvancedSaving(false);
    }
  }, [gpuAcceleration, message, refreshStatus, t]);

  const handleSaveAutoUpdate = useCallback(async () => {
    setAdvancedSaving(true);
    try {
      await api.configureLocalModelSettings({
        auto_update: autoUpdate,
      });
      setSavedAutoUpdate(autoUpdate);
      message.success(t("models.localAdvancedConfigSaved"));
      await onSavedRef.current();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.localAdvancedConfigSaveFailed");
      message.error(errMsg);
    } finally {
      setAdvancedSaving(false);
    }
  }, [autoUpdate, message, t]);

  const handleSaveGenerateKwargs = useCallback(async () => {
    let parsed: Record<string, unknown> = {};

    try {
      parsed = parseGenerateConfig(generateKwargsText) ?? {};
    } catch (error) {
      message.error(
        error instanceof Error
          ? error.message
          : t("models.generateConfigInvalidJson"),
      );
      return;
    }

    const trimmed = generateKwargsText.trim();
    const normalizedText = trimmed ? JSON.stringify(parsed, null, 2) : "";

    setAdvancedSaving(true);
    try {
      await api.configureLocalModelSettings({
        generate_kwargs: parsed,
      });
      setGenerateKwargsText(normalizedText);
      setSavedGenerateKwargsText(normalizedText);
      message.success(t("models.localAdvancedConfigSaved"));
      await onSavedRef.current();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.localAdvancedConfigSaveFailed");
      message.error(errMsg);
    } finally {
      setAdvancedSaving(false);
    }
  }, [generateKwargsText, message, parseGenerateConfig, t]);

  const handleStartRuntimeDownload = useCallback(async () => {
    const previousLlamacppDownload = runtimeDownload;
    const previousLlamacppStatus = previousRuntimeStatusRef.current;
    const engineName =
      engine === "mlx"
        ? t("models.localEngineMlx")
        : t("models.localEngineLlamacpp");

    setRuntimeDownload({
      status: "pending",
      model_name: engineName,
      downloaded_bytes: 0,
      total_bytes: null,
      speed_bytes_per_sec: 0,
      source: null,
      error: null,
      local_path: null,
    });
    previousRuntimeStatusRef.current = "pending";

    try {
      await api.startLocalEngineDownload(engine);
      message.success(
        engine === "mlx"
          ? t("models.localMlxInstallStarted")
          : t("models.localLlamacppInstallStarted"),
      );
      setServerUpdateStatus({ has_update: false });
      await refreshStatus(false, engine);
      startPolling();
    } catch (error) {
      setRuntimeDownload(previousLlamacppDownload);
      previousRuntimeStatusRef.current = previousLlamacppStatus;
      await refreshStatus(false, engine);
      startPolling();
      const errMsg =
        error instanceof Error
          ? error.message
          : engine === "mlx"
          ? t("models.localMlxInstallFailed")
          : t("models.localLlamacppInstallFailed");
      message.error(errMsg);
    }
  }, [engine, runtimeDownload, message, refreshStatus, startPolling, t]);

  const handleCancelRuntimeDownload = useCallback(() => {
    Modal.confirm({
      className: styles.modelConfirmModal,
      title: t("models.localCancelDownloadTitle"),
      content: t("models.localCancelDownloadConfirm", {
        repo:
          engine === "mlx"
            ? t("models.localEngineMlx")
            : t("models.localEngineLlamacpp"),
      }),
      okText: t("models.localCancelDownloadAction"),
      okButtonProps: { danger: true },
      cancelText: t("confirmation.keepDownloading"),
      autoFocusButton: "cancel",
      onOk: async () => {
        try {
          setRuntimeDownload((prev) =>
            prev
              ? {
                  ...prev,
                  status: "canceling",
                }
              : prev,
          );
          await api.cancelLocalEngineDownload(engine);
          message.info(t("confirmation.downloadCancellationRequested"));
          await refreshStatus(false, engine);
          startPolling();
        } catch (error) {
          const errMsg =
            error instanceof Error
              ? error.message
              : t("models.localCancelDownloadFailed");
          message.error(errMsg);
        }
      },
    });
  }, [engine, message, refreshStatus, startPolling, t]);

  const handleStartModelDownload = useCallback(
    async (model: LocalModelInfo) => {
      const previousModelDownload = modelDownloadRef.current;
      const previousModelStatus = previousModelStatusRef.current;

      setModelDownloadState({
        status: "pending",
        model_name: model.id,
        downloaded_bytes: 0,
        total_bytes: null,
        speed_bytes_per_sec: 0,
        source: model.source,
        error: null,
        local_path: null,
      });
      previousModelStatusRef.current = "pending";

      try {
        await api.startLocalModelDownload(model.id, model.source, engine);
        await refreshStatus(false, engine);
        startPolling();
      } catch (error) {
        setModelDownloadState(previousModelDownload);
        previousModelStatusRef.current = previousModelStatus;
        const errMsg =
          error instanceof Error
            ? error.message
            : t("models.localDownloadFailed");
        message.error(errMsg);
      }
    },
    [engine, message, refreshStatus, setModelDownloadState, startPolling, t],
  );

  const handleStartCustomModelDownload = useCallback(async () => {
    const trimmedRepoId = customModelRepoId.trim();

    if (!trimmedRepoId) {
      message.warning(t("models.localRepoIdRequired"));
      return;
    }

    await handleStartModelDownload({
      id: trimmedRepoId,
      name: trimmedRepoId,
      size_bytes: 0,
      downloaded: false,
      source: customModelSource,
    });
  }, [
    customModelRepoId,
    customModelSource,
    handleStartModelDownload,
    message,
    t,
  ]);

  const handleCancelModelDownload = useCallback(
    (modelName: string) => {
      Modal.confirm({
        className: styles.modelConfirmModal,
        title: t("models.localCancelDownloadTitle"),
        content: t("models.localCancelDownloadConfirm", { repo: modelName }),
        okText: t("models.localCancelDownloadAction"),
        okButtonProps: { danger: true },
        cancelText: t("confirmation.keepDownloading"),
        autoFocusButton: "cancel",
        onOk: async () => {
          try {
            setModelDownloadState((prev) =>
              prev
                ? {
                    ...prev,
                    status: "canceling",
                  }
                : prev,
            );
            await api.cancelLocalModelDownload();
            message.info(t("confirmation.downloadCancellationRequested"));
            await refreshStatus(false, engine);
            startPolling();
          } catch (error) {
            const errMsg =
              error instanceof Error
                ? error.message
                : t("models.localCancelDownloadFailed");
            message.error(errMsg);
          }
        },
      });
    },
    [engine, message, refreshStatus, setModelDownloadState, startPolling, t],
  );

  const handleStartServer = useCallback(
    async (model: LocalModelInfo) => {
      const run = async () => {
        setStartingModelName(model.id);
        try {
          await api.startLocalServer({
            model_id: model.id,
            engine,
          });
          await refreshStatus(false, engine);
          onSaved();
        } catch (error) {
          const errMsg =
            error instanceof Error
              ? error.message
              : t("models.localServerStartFailed");
          message.error(errMsg);
        } finally {
          setStartingModelName(null);
        }
      };

      if (
        serverStatus?.available &&
        serverStatus.model_name &&
        serverStatus.model_name !== model.id
      ) {
        Modal.confirm({
          className: styles.modelConfirmModal,
          title: t("models.localServerSwitchTitle"),
          content: t("models.localServerSwitchConfirm", {
            current: getLocalModelDisplayName(serverStatus.model_name),
            next: model.name,
          }),
          okText: t("confirmation.switchModel"),
          cancelText: t("confirmation.keepCurrentModel"),
          onOk: run,
        });
        return;
      }

      await run();
    },
    [
      engine,
      getLocalModelDisplayName,
      message,
      onSaved,
      refreshStatus,
      serverStatus?.available,
      serverStatus?.model_name,
      t,
    ],
  );

  const handleStopServer = useCallback(async () => {
    setStoppingServer(true);
    try {
      await api.stopLocalServer(engine);
      await refreshStatus(false, engine);
      onSaved();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.localServerStopFailed");
      message.error(errMsg);
    } finally {
      setStoppingServer(false);
    }
  }, [engine, message, onSaved, refreshStatus, t]);

  const handleDeleteModel = useCallback(
    (model: LocalModelInfo) => {
      Modal.confirm({
        className: styles.modelConfirmModal,
        title: t("models.localDeleteModel"),
        content: t("models.localDeleteConfirm", { name: model.name }),
        okText: t("models.localDeleteModel"),
        okButtonProps: { danger: true },
        autoFocusButton: "cancel",
        cancelText: t("common.cancel"),
        onOk: async () => {
          setDeletingModelName(model.id);
          try {
            await api.deleteLocalModel(model.id, engine);
            message.success(
              t("models.localModelDeleted", { name: model.name }),
            );
            await fetchLocalModels(engine);
            onSaved();
          } catch (error) {
            const errMsg =
              error instanceof Error
                ? error.message
                : t("models.localDeleteFailed");
            message.error(errMsg);
          } finally {
            setDeletingModelName(null);
          }
        },
      });
    },
    [engine, fetchLocalModels, message, onSaved, t],
  );

  const handleClose = () => {
    onClose();
  };

  const isModelDownloading = isDownloadActive(modelDownload);
  const isServerBusy =
    stoppingServer ||
    startingModelName !== null ||
    deletingModelName !== null ||
    isDownloadActive(runtimeDownload);
  const isRuntimeInstallable = serverStatus?.installable ?? true;
  const isRuntimeInstalled = Boolean(serverStatus?.installed);
  const runtimeLockedMessage =
    !isRuntimeInstallable && serverStatus?.message
      ? serverStatus.message
      : t("models.localModelsLockedHint");
  const isCustomDownloadDisabled =
    customModelRepoId.trim().length === 0 || isModelDownloading || isServerBusy;
  const downloadedModelCount = localModels.filter(
    (model) => model.downloaded,
  ).length;

  const currentRunningModelName = serverStatus?.model_name ?? null;
  const currentRunningModelDisplayName = getLocalModelDisplayName(
    currentRunningModelName,
  );
  const currentModelDownloadName =
    getLocalModelDisplayName(modelDownload?.model_name ?? null) ||
    t("models.localDownloadPending");
  const currentModelDownloadPercent = getProgressPercent(modelDownload);
  // Removed isAdvancedDirty, now handled per-field

  return (
    <SharedModal
      surfaceId={`provider:${provider.id}`}
      title={provider.name}
      open={open}
      onCancel={handleClose}
      footer={null}
      width={800}
      className={styles.modelManageModal}
      destroyOnHidden
    >
      {(loadingLocal || loadingStatus || loadingLocalConfig) &&
      localModels.length === 0 ? (
        <div className={styles.modelListEmpty}>{t("common.loading")}</div>
      ) : null}

      <section className={styles.localSection}>
        <LocalRuntimePanel
          engine={engine}
          engines={engines}
          serverStatus={serverStatus}
          hasUpdate={Boolean(serverUpdateStatus?.has_update)}
          progress={runtimeDownload}
          onEngineChange={handleEngineChange}
          onStart={handleStartRuntimeDownload}
          onCancel={handleCancelRuntimeDownload}
        />
        {!isRuntimeInstalled ? (
          <div className={styles.localLockedPanel}>
            <div className={styles.localLockedPanelTitle}>
              {isRuntimeInstallable
                ? t("models.localRuntimeMissing")
                : t("models.localRuntimeUnsupported")}
            </div>
            <div className={styles.localLockedPanelDescription}>
              <div>{runtimeLockedMessage}</div>
              {!isRuntimeInstallable ? (
                <div>{t("models.localAlternativeRuntimeHint")}</div>
              ) : null}
            </div>
          </div>
        ) : null}
      </section>

      {isRuntimeInstalled ? (
        <section className={styles.localSection}>
          {isRuntimeInstalled && isModelDownloading ? (
            <div className={styles.localSectionInfoRow}>
              <div className={styles.localSectionInfoContent}>
                <span className={styles.localSectionInfoLabel}>
                  {t("models.localCurrentDownloadTitle")}
                </span>
                <span className={styles.localSectionInfoValue}>
                  {currentModelDownloadName}
                </span>
                <div className={styles.localRuntimeDownloadRow}>
                  <div className={styles.localRuntimeProgressBlock}>
                    <div className={styles.localRuntimeProgressBarRow}>
                      <Progress
                        className={styles.localRuntimeProgress}
                        percent={currentModelDownloadPercent ?? undefined}
                        showInfo={false}
                        status="active"
                        strokeColor="var(--app-accent)"
                        strokeWidth={10}
                      />
                      <Tooltip title={t("models.localCancelDownloadAction")}>
                        <Button
                          danger
                          size="small"
                          icon={<CloseOutlined size="1em" />}
                          onClick={() =>
                            handleCancelModelDownload(currentModelDownloadName)
                          }
                        />
                      </Tooltip>
                    </div>
                    <span className={styles.localRuntimeProgressMeta}>
                      {formatProgressText(modelDownload)}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          {isRuntimeInstalled && currentRunningModelName ? (
            <div className={styles.localSectionInfoRow}>
              <span className={styles.localSectionInfoLabel}>
                {t("models.localEngineCurrentModelLabel")}
              </span>
              <span className={styles.localSectionInfoValue}>
                {currentRunningModelDisplayName}
              </span>
            </div>
          ) : null}

          {isRuntimeInstalled && downloadedModelCount === 0 ? (
            <div className={styles.localSectionNotice}>
              {t("models.localNoDownloadedModelsHint")}
            </div>
          ) : null}

          {engine === "llamacpp" ? (
            <div className={styles.localSectionHeader}>
              <span>{t("models.localSource")}</span>
              <Segmented
                aria-label={t("models.localSource")}
                value={catalogSource}
                options={[
                  {
                    label: "Hugging Face",
                    value: "huggingface",
                    icon: (
                      <img
                        src={huggingFaceLogo}
                        width={18}
                        height={18}
                        alt=""
                      />
                    ),
                  },
                  {
                    label: "ModelScope",
                    value: "modelscope",
                    icon: (
                      <img src={modelScopeLogo} width={18} height={18} alt="" />
                    ),
                  },
                ]}
                onChange={(value) => {
                  const source = value as LocalDownloadSource;
                  setCatalogSource(source);
                  setCustomModelSource(source);
                }}
              />
            </div>
          ) : null}
          <div className={styles.localModelGroups}>
            {(engine === "mlx"
              ? (["chat"] as const)
              : (["chat", "decision"] as const)
            ).map((group) => {
              const title = t(
                group === "decision"
                  ? "models.localDecisionModelsTitle"
                  : "models.localChatModelsTitle",
              );
              const models = localModels.filter(
                (model) =>
                  (model.source === catalogSource || model.source === "auto") &&
                  (group === "decision"
                    ? model.model_type === "decision"
                    : model.model_type !== "decision"),
              );
              return (
                <section key={group} aria-label={title}>
                  <h3 className={styles.localModelGroupTitle}>{title}</h3>
                  <div
                    className={`${styles.modelList} ${styles.localModelGroupList}`}
                    tabIndex={0}
                    aria-label={title}
                  >
                    {models.length === 0 ? (
                      <div className={styles.modelListEmpty}>
                        {!loadingLocal && t("models.localNoRecommendedModels")}
                      </div>
                    ) : (
                      models.map((model) => (
                        <LocalModelRow
                          key={model.id}
                          model={model}
                          currentRunningModelName={currentRunningModelName}
                          isModelDownloading={isModelDownloading}
                          isServerBusy={isServerBusy}
                          startingModelName={startingModelName}
                          stoppingServer={stoppingServer}
                          deletingModelName={deletingModelName}
                          onStartDownload={handleStartModelDownload}
                          onStartServer={handleStartServer}
                          onStopServer={handleStopServer}
                          onDeleteModel={handleDeleteModel}
                        />
                      ))
                    )}
                  </div>
                </section>
              );
            })}
          </div>

          <div className={styles.modelList}>
            {serverStatus?.installed ? (
              <div
                className={`${styles.modelListItem} ${styles.customModelListItem}`}
              >
                <div className={styles.customModelHeader}>
                  <div className={styles.customModelListItemInfo}>
                    <span className={styles.modelListItemName}>
                      {t("models.localCustomModelTitle")}
                    </span>
                    <span className={styles.customModelHint}>
                      {engine === "mlx"
                        ? t("models.localMlxCustomModelHint")
                        : t("models.localCustomModelHint")}
                    </span>
                  </div>
                  <Button
                    type="primary"
                    size="small"
                    icon={<DownloadOutlined size="1em" />}
                    onClick={() => {
                      void handleStartCustomModelDownload();
                    }}
                    disabled={isCustomDownloadDisabled}
                  >
                    {t("common.download")}
                  </Button>
                </div>
                <div className={styles.customModelInputRow}>
                  <Input
                    value={customModelRepoId}
                    onChange={(e) => setCustomModelRepoId(e.target.value)}
                    onPressEnter={() => {
                      void handleStartCustomModelDownload();
                    }}
                    placeholder={
                      engine === "mlx"
                        ? t("models.localMlxRepoIdPlaceholder")
                        : t("models.localRepoIdPlaceholder")
                    }
                    className={styles.customModelRepoInput}
                  />
                  {engine === "llamacpp" ? (
                    <Select
                      value={customModelSource}
                      onChange={(value) =>
                        setCustomModelSource(value as LocalDownloadSource)
                      }
                      className={styles.customModelSourceSelect}
                      options={[
                        {
                          value: "huggingface",
                          label: t("models.localSourceHuggingFace"),
                        },
                        {
                          value: "modelscope",
                          label: t("models.localSourceModelScope"),
                        },
                      ]}
                    />
                  ) : null}
                </div>
              </div>
            ) : null}
          </div>
        </section>
      ) : null}

      <section className={styles.localAdvancedConfigSection}>
        <div className={styles.localAdvancedConfigHeader}>
          <button
            type="button"
            className={styles.advancedConfigToggle}
            onClick={() => setAdvancedOpen((prev) => !prev)}
          >
            <span className={styles.advancedConfigToggleLabel}>
              {t("models.localAdvancedConfigTitle")}
            </span>
            <DownOutlined
              size="1em"
              className={
                advancedOpen
                  ? styles.localAdvancedConfigChevronOpen
                  : styles.localAdvancedConfigChevronClosed
              }
            />
          </button>
        </div>

        {advancedOpen ? (
          <div className={styles.localAdvancedConfigFields}>
            {engine === "llamacpp" ? (
              <div
                className={`${styles.localAdvancedConfigField} ${styles.localAdvancedConfigFieldRow}`}
              >
                <div
                  className={`${styles.localAdvancedConfigLabel} ${styles.localAdvancedConfigLabelRow}`}
                >
                  <span>{t("models.localGpuAccelerationLabel")}</span>
                  <Button
                    type="primary"
                    size="small"
                    icon={<SaveOutlined size="1em" />}
                    loading={advancedSaving}
                    disabled={gpuAcceleration === savedGpuAcceleration}
                    onClick={() => {
                      if (gpuAcceleration !== savedGpuAcceleration) {
                        void handleSaveGpuAcceleration();
                      }
                    }}
                  >
                    {t("models.save")}
                  </Button>
                </div>
                <Switch
                  checked={gpuAcceleration}
                  onChange={setGpuAcceleration}
                  aria-label={t("models.localGpuAccelerationLabel")}
                />
                <div className={styles.localAdvancedConfigHint}>
                  {t("models.localGpuAccelerationHint")}
                </div>
              </div>
            ) : null}
            <div
              className={`${styles.localAdvancedConfigField} ${styles.localAdvancedConfigFieldRow}`}
            >
              <div
                className={`${styles.localAdvancedConfigLabel} ${styles.localAdvancedConfigLabelRow}`}
              >
                <span>{t("models.localMaxContextLengthLabel")}</span>
                <Button
                  type="primary"
                  size="small"
                  icon={<SaveOutlined size="1em" />}
                  loading={advancedSaving}
                  disabled={maxContextLength === savedMaxContextLength}
                  onClick={() => {
                    if (maxContextLength !== savedMaxContextLength) {
                      void handleSaveMaxContextLength();
                    }
                  }}
                >
                  {t("models.save")}
                </Button>
              </div>
              <InputNumber
                min={MIN_LOCAL_MAX_CONTEXT_LENGTH}
                step={1024}
                precision={0}
                value={maxContextLength}
                onChange={(value) =>
                  setMaxContextLength(
                    typeof value === "number"
                      ? Math.trunc(value)
                      : DEFAULT_LOCAL_MAX_CONTEXT_LENGTH,
                  )
                }
                className={styles.localAdvancedConfigInput}
                placeholder={t("models.localMaxContextLengthPlaceholder")}
              />
              <div className={styles.localAdvancedConfigHint}>
                {t("models.localMaxContextLengthHint")}
              </div>
            </div>

            <div
              className={`${styles.localAdvancedConfigField} ${styles.localAdvancedConfigFieldRow}`}
            >
              <div
                className={`${styles.localAdvancedConfigLabel} ${styles.localAdvancedConfigLabelRow}`}
              >
                <span>{t("models.localServerPortLabel")}</span>
                <Button
                  type="primary"
                  size="small"
                  icon={<SaveOutlined size="1em" />}
                  loading={advancedSaving}
                  disabled={serverPort === savedServerPort}
                  onClick={() => {
                    if (serverPort !== savedServerPort) {
                      void handleSaveServerPort();
                    }
                  }}
                >
                  {t("models.save")}
                </Button>
              </div>
              <InputNumber
                min={MIN_LOCAL_SERVER_PORT}
                max={MAX_LOCAL_SERVER_PORT}
                step={1}
                precision={0}
                value={serverPort}
                onChange={(value) =>
                  setServerPort(
                    typeof value === "number" ? Math.trunc(value) : null,
                  )
                }
                className={styles.localAdvancedConfigInput}
                placeholder={t("models.localServerPortPlaceholder")}
              />
              <div className={styles.localAdvancedConfigHint}>
                {t("models.localServerPortHint")}
              </div>
            </div>
            <div
              className={`${styles.localAdvancedConfigField} ${styles.localAdvancedConfigFieldRow}`}
            >
              <div
                className={`${styles.localAdvancedConfigLabel} ${styles.localAdvancedConfigLabelRow}`}
              >
                <span>{t("models.localAutoUpdateLabel")}</span>
                <Button
                  type="primary"
                  size="small"
                  icon={<SaveOutlined size="1em" />}
                  loading={advancedSaving}
                  disabled={autoUpdate === savedAutoUpdate}
                  onClick={() => {
                    if (autoUpdate !== savedAutoUpdate) {
                      void handleSaveAutoUpdate();
                    }
                  }}
                >
                  {t("models.save")}
                </Button>
              </div>
              <Switch
                checked={autoUpdate}
                onChange={setAutoUpdate}
                aria-label={t("models.localAutoUpdateLabel")}
              />
              <div className={styles.localAdvancedConfigHint}>
                {t("models.localAutoUpdateHint")}
              </div>
            </div>

            <div className={styles.localAdvancedConfigField}>
              <div
                className={`${styles.localAdvancedConfigLabel} ${styles.localAdvancedConfigLabelRow}`}
              >
                <span>{t("models.modelGenerateConfig")}</span>
                <Button
                  type="primary"
                  size="small"
                  icon={<SaveOutlined size="1em" />}
                  loading={advancedSaving}
                  disabled={
                    generateKwargsText === savedGenerateKwargsText ||
                    Boolean(generateKwargsError)
                  }
                  onClick={() => {
                    if (
                      generateKwargsText !== savedGenerateKwargsText &&
                      !generateKwargsError
                    ) {
                      void handleSaveGenerateKwargs();
                    }
                  }}
                >
                  {t("models.save")}
                </Button>
              </div>
              <JsonConfigEditor
                value={generateKwargsText}
                onChange={setGenerateKwargsText}
                placeholder={`Example:\n{\n  "temperature": 0.7,\n  "top_p": 0.95\n}`}
                variant="expanded"
              />
              {generateKwargsError ? (
                <div className={styles.localAdvancedConfigError}>
                  {generateKwargsError}
                </div>
              ) : null}
              <div className={styles.localAdvancedConfigHint}>
                {t("models.localGenerateConfigHint")}
              </div>
            </div>
          </div>
        ) : null}
      </section>
    </SharedModal>
  );
}
