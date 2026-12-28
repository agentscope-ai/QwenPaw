import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import {
  notifyPluginChange,
  subscribeToPluginChanges,
} from "../../../utils/pluginChangeEvents";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { useAgentStore } from "../../../stores/agentStore";
import { reviewDependencyUpgrade } from "../PluginManager/dependencyUpgrade";
import { whisperError } from "./whisperError";
import type { LocalWhisperStatus } from "../../../api/modules/agent";

// ─── Types ──────────────────────────────────────────────────────────────────

export type VoiceField = "mode" | "type" | "provider" | "model";
export type VoiceChanges = Partial<Record<VoiceField, string>>;

export function supportsVoiceField(type: string, field: VoiceField) {
  return type === "whisper_api" || field === "mode" || field === "type";
}

export interface TranscriptionProvider {
  id: string;
  name: string;
  available: boolean;
}

export type { LocalWhisperStatus } from "../../../api/modules/agent";

// ─── Hook ───────────────────────────────────────────────────────────────────

export function useVoiceTranscription(draft: VoiceChanges = {}) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { selectedAgent } = useAgentStore();
  const requestGenerationRef = useRef(0);
  const installingRef = useRef(false);
  const installAttempt = useRef(0);
  const installError = useRef("");
  const loadedAgentRef = useRef<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [loadedAgent, setLoadedAgent] = useState<string | null>(null);
  const [loadedAudioMode, setAudioMode] = useState("auto");
  const [loadedProviderType, setProviderType] = useState("disabled");
  const [providers, setProviders] = useState<TranscriptionProvider[]>([]);
  const [loadedSelectedProviderId, setSelectedProviderId] = useState("");
  const [loadedTranscriptionModel, setTranscriptionModel] =
    useState("whisper-1");
  const [localWhisperStatus, setLocalWhisperStatus] =
    useState<LocalWhisperStatus | null>(null);

  const audioMode = draft.mode ?? loadedAudioMode;
  const providerType = draft.type ?? loadedProviderType;
  const selectedProviderId = draft.provider ?? loadedSelectedProviderId;
  const transcriptionModel = draft.model ?? loadedTranscriptionModel;
  const loadSettings = useCallback(async (requestedAgent: string) => {
    const requestGeneration = ++requestGenerationRef.current;
    const isCurrentRequest = () =>
      requestGenerationRef.current === requestGeneration &&
      useAgentStore.getState().selectedAgent === requestedAgent;

    if (!isCurrentRequest()) return;
    loadedAgentRef.current = null;
    setLoadedAgent(null);
    installError.current = "";
    setLoading(true);
    setSaving(false);
    try {
      const [modeRes, provTypeRes, provRes, modelRes, lwStatus] =
        await Promise.all([
          api.getAudioMode(),
          api.getTranscriptionProviderType(),
          api.getTranscriptionProviders(),
          api.getTranscriptionModel(),
          api.getLocalWhisperStatus(),
        ]);
      if (!isCurrentRequest()) return;
      loadedAgentRef.current = requestedAgent;
      setLoadedAgent(requestedAgent);
      setAudioMode(modeRes.audio_mode ?? "auto");
      setProviderType(provTypeRes.transcription_provider_type ?? "disabled");
      setProviders(provRes.providers ?? []);
      setSelectedProviderId(provRes.configured_provider_id ?? "");
      setTranscriptionModel(modelRes.transcription_model ?? "whisper-1");
      setLocalWhisperStatus(lwStatus);
      setError(null);
    } catch (err) {
      if (!isCurrentRequest()) return;
      console.error("Failed to load voice transcription settings:", err);
      setError(err);
    } finally {
      if (isCurrentRequest()) setLoading(false);
    }
  }, []);

  const fetchSettings = useCallback(
    () => loadSettings(selectedAgent),
    [loadSettings, selectedAgent],
  );

  useEffect(() => {
    void fetchSettings();
    return () => {
      // Invalidate reads only. A queued save still belongs to the loaded
      // agent until a new load or a change of identity invalidates it.
      requestGenerationRef.current += 1;
    };
  }, [fetchSettings]);

  // Refresh plugin state independently of unsaved voice settings. Polling also
  // picks up changes from other tabs and the plugin management page.
  useEffect(() => {
    if (
      loading ||
      error ||
      (providerType !== "local_whisper" && audioMode !== "native")
    )
      return;
    let cancelled = false;
    let requestSequence = 0;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      if (installingRef.current) return;
      const attempt = installAttempt.current;
      const sequence = ++requestSequence;
      const isCurrentRequest = () =>
        !cancelled &&
        sequence === requestSequence &&
        attempt === installAttempt.current;
      try {
        const status = await api.getLocalWhisperStatus();
        if (!isCurrentRequest()) return;
        // A missing-state poll has no receipt for the failed install request.
        if (status.state !== "missing" || status.error)
          installError.current = "";
        setLocalWhisperStatus(
          installError.current
            ? { ...status, error: installError.current }
            : status,
        );
      } catch {
        // Do not leave a previously green status after losing the connection.
        if (isCurrentRequest())
          setLocalWhisperStatus(
            (status) =>
              status && {
                ...status,
                available: false,
                state: "failed",
                error: t("voiceTranscription.loadFailed"),
              },
          );
      }
    };
    const poll = async () => {
      await refresh();
      if (!cancelled) timer = setTimeout(() => void poll(), 2000);
    };
    const onChange = () => void refresh();
    const unsubscribe = subscribeToPluginChanges(onChange);
    window.addEventListener("focus", onChange);
    timer = setTimeout(() => void poll(), 2000);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      unsubscribe();
      window.removeEventListener("focus", onChange);
    };
  }, [audioMode, providerType, loading, error, selectedAgent, t]);

  const installLocalWhisper = useCallback(async () => {
    const operation = localWhisperStatus?.dependency_upgrade;
    if (
      installingRef.current ||
      (localWhisperStatus?.state === "installing" && !operation)
    )
      return;
    installingRef.current = true;
    installAttempt.current++;
    installError.current = "";
    const generation = requestGenerationRef.current;
    setLocalWhisperStatus(
      (status) => status && { ...status, state: "installing", error: "" },
    );
    try {
      if (operation) await reviewDependencyUpgrade(operation, t);
      const status = operation
        ? await api.getLocalWhisperStatus()
        : await api.installLocalWhisper();
      notifyPluginChange({ pluginId: "local-whisper", reason: "changed" });
      if (generation === requestGenerationRef.current)
        setLocalWhisperStatus(status);
    } catch (err) {
      if (generation === requestGenerationRef.current) {
        const message = whisperError(err, t("pluginManager.installFailed"), t);
        installError.current = message;
        setLocalWhisperStatus(
          (status) => status && { ...status, state: "failed", error: message },
        );
      }
    } finally {
      installingRef.current = false;
    }
  }, [localWhisperStatus?.state, localWhisperStatus?.dependency_upgrade, t]);

  const enableLocalWhisper = useCallback(async () => {
    const generation = requestGenerationRef.current;
    try {
      await api.enableLocalWhisper();
      notifyPluginChange({ pluginId: "local-whisper", reason: "enabled" });
      const status = await api.getLocalWhisperStatus();
      if (generation === requestGenerationRef.current)
        setLocalWhisperStatus(status);
    } catch (err) {
      message.error(whisperError(err, t("pluginManager.enableFailed"), t));
    }
  }, [message, t]);

  const handleSave = useCallback(
    async (
      automatic = false,
      changes: VoiceChanges = {},
      omit: ReadonlySet<VoiceField> = new Set(),
      settle?: (
        outcomes: Map<VoiceField, PromiseSettledResult<string>>,
      ) => void,
    ) => {
      const currentAgent = useAgentStore.getState().selectedAgent;
      const ownerAgent = loadedAgentRef.current;
      if (
        ownerAgent === null ||
        ownerAgent !== loadedAgent ||
        ownerAgent !== currentAgent
      ) {
        await loadSettings(currentAgent);
        return;
      }
      const type = changes.type ?? loadedProviderType;
      const provider = changes.provider ?? loadedSelectedProviderId;
      if (type === "whisper_api" && !provider) return;

      const isCurrentOwner = () =>
        loadedAgentRef.current === ownerAgent &&
        useAgentStore.getState().selectedAgent === ownerAgent;
      setSaving(true);
      try {
        const writes = new Map<VoiceField, Promise<string>>();
        const mode = changes.mode ?? loadedAudioMode;
        const model = changes.model ?? loadedTranscriptionModel;
        if (!omit.has("mode"))
          writes.set(
            "mode",
            api.updateAudioMode(mode).then((r) => r?.audio_mode ?? mode),
          );
        if (!omit.has("type"))
          writes.set(
            "type",
            api
              .updateTranscriptionProviderType(type)
              .then((r) => r?.transcription_provider_type ?? type),
          );
        if (supportsVoiceField(type, "provider") && !omit.has("provider"))
          writes.set(
            "provider",
            api
              .updateTranscriptionProvider(provider)
              .then((r) => r?.provider_id ?? provider),
          );
        if (supportsVoiceField(type, "model") && !omit.has("model"))
          writes.set(
            "model",
            api
              .updateTranscriptionModel(model)
              .then((r) => r?.transcription_model ?? model),
          );
        // Do not release the next edit until every sibling write has settled.
        const results = await Promise.allSettled(writes.values());
        const fields = [...writes.keys()];
        if (settle)
          return settle(new Map(fields.map((key, i) => [key, results[i]])));
        for (const result of results) {
          if (result.status === "rejected") throw result.reason;
        }
        if (isCurrentOwner() && !automatic) {
          message.success(t("voiceTranscription.saveSuccess"));
        }
      } catch (err) {
        if (!isCurrentOwner()) return;
        if (automatic) throw err;
        console.error("Failed to save voice transcription settings:", err);
        message.error(t("voiceTranscription.saveFailed"));
      } finally {
        if (isCurrentOwner()) setSaving(false);
      }
    },
    [
      loadedAudioMode,
      loadedAgent,
      loadSettings,
      message,
      loadedProviderType,
      loadedSelectedProviderId,
      loadedTranscriptionModel,
      t,
    ],
  );

  // Derived state
  const availableProviders = providers.filter((p) => p.available);
  const showProviderSection = audioMode !== "native";
  const isLocalWhisper = providerType === "local_whisper";
  const isWhisperApi = providerType === "whisper_api";
  const ready = !loading && error === null && loadedAgent === selectedAgent;

  return {
    loading,
    ready,
    saving,
    error,
    audioMode,
    setAudioMode,
    providerType,
    setProviderType,
    selectedProviderId,
    setSelectedProviderId,
    transcriptionModel,
    setTranscriptionModel,
    localWhisperStatus,
    installLocalWhisper,
    enableLocalWhisper,
    availableProviders,
    showProviderSection,
    isLocalWhisper,
    isWhisperApi,
    fetchSettings,
    handleSave,
  };
}
