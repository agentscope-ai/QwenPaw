import {
  BillingTag,
  CapabilityTags,
} from "../../Settings/Models/components/modals/ModelCapabilityTags";
import { saveSessionModel } from "../../../features/session-settings/sessionModel";
import {
  lazy,
  Suspense,
  useState,
  useEffect,
  useLayoutEffect,
  useCallback,
  useId,
  useRef,
  useMemo,
} from "react";
import { Dropdown, Spin, Tooltip, Modal } from "antd";
import { useAppMessage } from "../../../hooks/useAppMessage";
import {
  Gift,
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Link as LinkIcon,
  Eye,
  GitBranch,
  LoaderCircle,
  Search,
  Plug,
  Settings,
  Plus,
  Minus,
  XCircle,
} from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import type { ActiveModelsInfo, ModelType } from "../../../api/types";
import { useAgentStore } from "../../../stores/agentStore";
import { confirmFreeModelSwitch } from "@/utils/freeModelSwitchWarning";
import { ProviderIcon } from "../../Settings/Models/components/ProviderIconComponent";
import { useTurnUsageStore } from "../turnUsageStore";
import { OAuthConfirmModal } from "./OAuthConfirmModal";
import { AgentModelSettings } from "./AgentModelSettings";
import { CandidateModelSection } from "./CandidateModelSection";
import { providerApi } from "../../../api/modules/provider";
import { modelSelectorApi } from "./modelSelectorApi";
import {
  buildDiscoveryCandidates,
  buildEligibleProviders,
  buildHiddenCandidates,
  modelKey,
  splitProvidersByTier,
} from "./modelSelectorModels";
import type { CandidateModel, EligibleProvider } from "./modelSelectorModels";
import { useModelSelectorData } from "./useModelSelectorData";
import type { ProviderCatalog } from "./useEligibleProviders";
import styles from "./index.module.less";

const ProviderCandidatePicker = lazy(() => import("./ProviderCandidatePicker"));

/** Sync Chat context ring with the active model's effective window. */
function publishActiveMaxInputLength(
  effectiveMaxInputLength: number | null | undefined,
): void {
  const maxInputLength =
    typeof effectiveMaxInputLength === "number"
      ? effectiveMaxInputLength
      : null;
  useTurnUsageStore.getState().setActiveMaxInputLength(maxInputLength);
  window.dispatchEvent(new Event("session-model-changed"));
  if (typeof maxInputLength === "number" && maxInputLength > 0) {
    window.dispatchEvent(
      new CustomEvent("model-switched", {
        detail: { maxInputLength },
      }),
    );
  }
}

const RECENT_STORAGE_KEY = "qwenpaw_model_selector_recent";
const DEFAULT_VISIBLE_MODELS = 5;
const VIEW_MORE_STEP = 20;

interface ModelSelectorProps {
  providerCatalog?: ProviderCatalog;
  modelType?: ModelType;
  embedded?: boolean;
  onPick?: (providerId: string, modelId: string) => void;
  selectedSlot?: { provider_id: string; model: string } | null;
  onSelected?: () => void;
  showAdvancedModelControls?: boolean;
  sessionId?: string;
  chatId?: string | null;
}

function readStoredModelKeys(key: string): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(value)
      ? value.filter((item) => typeof item === "string")
      : [];
  } catch {
    return [];
  }
}

export default function ModelSelector({
  providerCatalog,
  embedded = false,
  modelType = "chat",
  onPick,
  selectedSlot,
  onSelected,
  showAdvancedModelControls = false,
  sessionId,
  chatId,
}: ModelSelectorProps) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);
  const [addingKey, setAddingKey] = useState<string | null>(null);
  const [visibilityKey, setVisibilityKey] = useState<string | null>(null);
  const [open, setOpen] = useState(embedded);
  const [managingModels, setManagingModels] = useState(false);
  const [addingProvider, setAddingProvider] = useState<string | null>(null);
  const [removingModel, setRemovingModel] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [activeTab, setActiveTab] = useState<"pro" | "free">("pro");
  const [collapsedProviders, setCollapsedProviders] = useState<Set<string>>(
    () => new Set(),
  );
  const savingRef = useRef(false);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const panelId = useId();
  const tabPanelId = useId();
  const moreProvidersId = useId();
  const candidateModelsId = useId();
  const location = useLocation();
  const navigate = useNavigate();
  const { selectedAgent } = useAgentStore();
  const { message } = useAppMessage();
  const activationRevisionRef = useRef(0);
  const selectedAgentRef = useRef(selectedAgent);
  selectedAgentRef.current = selectedAgent;

  const [showMoreFree, setShowMoreFree] = useState(false);
  const moreContentRef = useRef<HTMLDivElement>(null);
  const [expandedModels, setExpandedModels] = useState<Record<string, number>>(
    {},
  );
  const [showCandidateModels, setShowCandidateModels] = useState(false);
  const [recentModelKeys, setRecentModelKeys] = useState<string[]>(() =>
    readStoredModelKeys(RECENT_STORAGE_KEY),
  );

  // Mobile viewport detection for dropdown placement
  const [isMobile, setIsMobile] = useState(() => window.innerWidth <= 768);
  useEffect(() => {
    const media = window.matchMedia("(max-width: 768px)");
    const handler = (e: MediaQueryListEvent | MediaQueryList) => {
      setIsMobile(e.matches);
    };
    handler(media);
    media.addEventListener("change", handler);
    return () => media.removeEventListener("change", handler);
  }, []);

  // OAuth modal state
  const [oauthModal, setOauthModal] = useState<{
    open: boolean;
    providerId: string;
    providerName: string;
    pendingModelId: string;
  }>({ open: false, providerId: "", providerName: "", pendingModelId: "" });

  // Navigate-to-config confirmation state
  const [configNavModal, setConfigNavModal] = useState<{
    open: boolean;
    providerId: string;
    providerName: string;
  }>({ open: false, providerId: "", providerName: "" });

  const handleActiveModels = useCallback(
    (activeData: ActiveModelsInfo) => {
      if (!onPick)
        publishActiveMaxInputLength(activeData.effective_max_input_length);
    },
    [onPick],
  );
  const {
    activeModels,
    fetchData,
    loading,
    loadError,
    providers,
    refreshActiveModels,
    setActiveModels,
    setProviders,
  } = useModelSelectorData({
    providerCatalog,
    agentId: selectedAgent,
    session: sessionId ? { sessionId, chatId } : undefined,
    onActiveModels: handleActiveModels,
  });

  useEffect(() => {
    activationRevisionRef.current += 1;
    savingRef.current = false;
    setSaving(false);
  }, [selectedAgent, sessionId, chatId]);

  // Re-sync active model whenever the route switches back to /chat
  const prevPathRef = useRef(location.pathname);
  useEffect(() => {
    const prev = prevPathRef.current;
    const curr = location.pathname;
    prevPathRef.current = curr;
    const comingToChat = curr.startsWith("/chat") && !prev.startsWith("/chat");
    if (comingToChat) {
      void refreshActiveModels().catch(() => {});
    }
  }, [location.pathname, refreshActiveModels]);

  // Eligible providers: configured + has models, OR is_free_tier
  const eligibleProviders = useMemo(
    () => buildEligibleProviders(providers, modelType),
    [providers, modelType],
  );

  // Models are split by is_free; mixed-tier providers can appear in both tabs.
  const { freeProviders } = useMemo(() => {
    return splitProvidersByTier(eligibleProviders);
  }, [eligibleProviders]);

  // Filter by search query
  const trimmedSearch = searchQuery.trim();
  const filterProviders = (list: EligibleProvider[]) => {
    if (!trimmedSearch) return list;
    const query = trimmedSearch.toLowerCase();
    return list
      .map((p) => ({
        ...p,
        models: p.models.filter(
          (m) =>
            (m.name || m.id).toLowerCase().includes(query) ||
            p.name.toLowerCase().includes(query),
        ),
      }))
      .filter(
        (p) => p.models.length > 0 || p.name.toLowerCase().includes(query),
      );
  };

  const filteredFree = filterProviders(freeProviders);
  const filteredPro = filterProviders(eligibleProviders);

  // Focus search input when dropdown opens; clear query when closes
  useEffect(() => {
    if (open) {
      const timer = window.setTimeout(() => {
        const input = searchInputRef.current;
        const dialog = input?.closest('[role="dialog"]');
        // A harness switch can mount this search below the focused selector.
        if (!dialog?.contains(document.activeElement))
          input?.focus({ preventScroll: true });
      }, 50);
      return () => window.clearTimeout(timer);
    } else {
      setSearchQuery("");
    }
  }, [open]);

  const activeProviderId = onPick
    ? selectedSlot?.provider_id ??
      (modelType === "chat" ? activeModels?.active_llm?.provider_id : undefined)
    : activeModels?.active_llm?.provider_id;
  const activeModelId = onPick
    ? selectedSlot?.model
    : activeModels?.active_llm?.model;
  const expansionSession = useRef<string>();
  useEffect(() => {
    if (!open) {
      expansionSession.current = undefined;
      return;
    }
    if (!providers.length || !activeModels) return;
    const key = `${selectedAgent}:${sessionId ?? ""}:${activeProviderId ?? ""}`;
    if (expansionSession.current === key) return;
    expansionSession.current = key;
    setCollapsedProviders(
      new Set(
        providers
          .filter(
            (p) => p.id !== (activeProviderId ?? eligibleProviders[0]?.id),
          )
          .map((p) => p.id),
      ),
    );
  }, [
    open,
    providers,
    activeModels,
    selectedAgent,
    sessionId,
    activeProviderId,
    eligibleProviders,
  ]);
  const actualUsage = useTurnUsageStore((state) => state.snapshot?.usage);
  const fallbackModel = useMemo(() => {
    const providerId = actualUsage?.provider_id;
    const modelId = actualUsage?.model_name;
    if (
      !providerId ||
      !modelId ||
      (providerId === activeProviderId && modelId === activeModelId)
    ) {
      return null;
    }
    const provider = providers.find((item) => item.id === providerId);
    const model = [
      ...(provider?.models ?? []),
      ...(provider?.extra_models ?? []),
    ].find((item) => item.id === modelId);
    return {
      providerId,
      providerName: provider?.name || providerId,
      label: model?.name || modelId,
    };
  }, [actualUsage, activeModelId, activeProviderId, providers]);

  const discoveryCandidates = useMemo(
    () => buildDiscoveryCandidates(providers, modelType),
    [providers, modelType],
  );

  const hiddenCandidates = useMemo(
    () => buildHiddenCandidates(providers, modelType),
    [providers, modelType],
  );

  const visibleCandidates = useMemo(() => {
    const query = trimmedSearch.toLowerCase();
    return discoveryCandidates.filter(({ provider, model }) => {
      const matchesQuery = query
        ? model.id.toLowerCase().includes(query) ||
          model.name.toLowerCase().includes(query) ||
          provider.name.toLowerCase().includes(query)
        : true;
      if (!matchesQuery) return false;
      return activeTab !== "free" || Boolean(model.is_free);
    });
  }, [activeTab, discoveryCandidates, trimmedSearch]);
  const candidateModelsExpanded = Boolean(trimmedSearch) || showCandidateModels;

  const rankModels = useCallback(
    (list: EligibleProvider[]): EligibleProvider[] => {
      const ranked = list.flatMap((provider) =>
        provider.models.map((model) => ({ provider, model })),
      );
      ranked.sort((left, right) => {
        const leftKey = modelKey(left.provider.id, left.model.id);
        const rightKey = modelKey(right.provider.id, right.model.id);
        const score = (key: string, providerId: string, id: string) => {
          const recent = recentModelKeys.indexOf(key);
          if (recent >= 0) return recent - 200;
          if (providerId === activeProviderId && id === activeModelId)
            return -100;
          return 0;
        };
        return (
          score(leftKey, left.provider.id, left.model.id) -
          score(rightKey, right.provider.id, right.model.id)
        );
      });
      const grouped = new Map<string, EligibleProvider>();
      for (const item of ranked) {
        const current = grouped.get(item.provider.id);
        if (current) current.models.push(item.model);
        else
          grouped.set(item.provider.id, {
            ...item.provider,
            models: [item.model],
          });
      }
      return [...grouped.values()];
    },
    [activeModelId, activeProviderId, recentModelKeys],
  );

  const rememberRecent = (providerId: string, modelId: string) => {
    const key = modelKey(providerId, modelId);
    setRecentModelKeys((previous) => {
      const next = [key, ...previous.filter((item) => item !== key)].slice(
        0,
        5,
      );
      localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(next));
      return next;
    });
  };

  // Display the active model metadata in the trigger button.
  const activeModel = (() => {
    if (!activeProviderId || !activeModelId) return null;
    const provider = eligibleProviders.find(
      (item) => item.id === activeProviderId,
    );
    return provider?.models.find((model) => model.id === activeModelId) ?? null;
  })();
  const activeModelName =
    activeModel?.name ||
    (activeProviderId === "hub-managed" ? undefined : activeModelId) ||
    t("modelSelector.selectModel");
  const activeModelIsFree = Boolean(activeModel?.is_free);

  const showActiveProviderIcon = Boolean(activeProviderId);

  useEffect(() => {
    if (!open) {
      setManagingModels(false);
      setAddingProvider(null);
      setRemovingModel(null);
    }
  }, [open]);

  const handleOpenChange = useCallback(
    async (next: boolean) => {
      setOpen(next);
      if (next) {
        try {
          await refreshActiveModels();
        } catch {
          // ignore
        }
      }
    },
    [refreshActiveModels],
  );

  const activateModel = async (providerId: string, modelId: string) => {
    if (onPick) {
      onPick(providerId, modelId);
      return;
    }
    if (savingRef.current) return;
    if (providerId === activeProviderId && modelId === activeModelId) {
      setOpen(false);
      onSelected?.();
      return;
    }

    const targetAgentId = selectedAgent;
    const activationRevision = ++activationRevisionRef.current;
    savingRef.current = true;
    setSaving(true);
    try {
      const updated = sessionId
        ? await saveSessionModel(
            targetAgentId,
            { sessionId, chatId },
            { provider_id: providerId, model: modelId },
          )
        : await modelSelectorApi.setActiveLlm({
            provider_id: providerId,
            model: modelId,
            scope: "agent",
            agent_id: targetAgentId,
          });
      if (
        activationRevision !== activationRevisionRef.current ||
        targetAgentId !== selectedAgentRef.current
      ) {
        return;
      }
      setActiveModels(
        updated?.active_llm
          ? updated
          : {
              ...updated,
              active_llm: { provider_id: providerId, model: modelId },
            },
      );
      publishActiveMaxInputLength(updated?.effective_max_input_length);
      rememberRecent(providerId, modelId);
      onSelected?.();
    } catch (err) {
      if (
        activationRevision !== activationRevisionRef.current ||
        targetAgentId !== selectedAgentRef.current
      ) {
        return;
      }
      const msg =
        err instanceof Error ? err.message : t("modelSelector.switchFailed");
      message.error(msg);
    } finally {
      if (activationRevision === activationRevisionRef.current) {
        setSaving(false);
        savingRef.current = false;
      }
    }
  };

  const handleSelect = async (providerId: string, modelId: string) => {
    if (onPick) {
      onPick(providerId, modelId);
      return;
    }
    const targetProvider = eligibleProviders.find(
      (provider) => provider.id === providerId,
    );
    const targetModel = targetProvider?.models.find(
      (model) => model.id === modelId,
    );

    // Check if OAuth is needed
    if (
      targetProvider?.supports_oauth &&
      !targetProvider.has_api_key &&
      !targetProvider.oauth_connected
    ) {
      setOpen(false);
      setOauthModal({
        open: true,
        providerId,
        providerName: targetProvider.name,
        pendingModelId: modelId,
      });
      return;
    }

    setOpen(false);

    if (targetProvider && targetModel) {
      const confirmed = await confirmFreeModelSwitch({
        provider: targetProvider,
        model: targetModel,
        t,
      });
      if (!confirmed) return;
    }

    await activateModel(providerId, modelId);
  };

  const handleAddCandidate = async (candidate: CandidateModel) => {
    const key = modelKey(candidate.provider.id, candidate.model.id);
    if (addingKey) return;

    const confirmed = await confirmFreeModelSwitch({
      provider: candidate.provider,
      model: candidate.model,
      t,
    });
    if (!confirmed) return;

    setAddingKey(key);
    try {
      if (candidate.provider.id === "hub-managed") {
        await providerApi.updateModelPool(
          candidate.provider.id,
          candidate.model.id,
          { selected: true },
        );
      } else
        await modelSelectorApi.addModel(candidate.provider.id, {
          id: candidate.model.id,
          name: candidate.model.name || candidate.model.id,
          is_free: candidate.model.is_free,
          supports_multimodal: candidate.model.supports_multimodal,
          supports_image: candidate.model.supports_image,
          supports_video: candidate.model.supports_video,
          probe_source: candidate.model.probe_source,
        });
      await activateModel(candidate.provider.id, candidate.model.id);
      await fetchData();
    } catch (err) {
      const text =
        err instanceof Error ? err.message : t("modelSelector.addFailed");
      message.error(text);
    } finally {
      setAddingKey(null);
    }
  };

  const handleVisibility = async (
    candidate: CandidateModel,
    hidden: boolean,
  ) => {
    const key = modelKey(candidate.provider.id, candidate.model.id);
    if (visibilityKey) return;
    setVisibilityKey(key);
    try {
      const updated = await modelSelectorApi.setModelVisibility(
        candidate.provider.id,
        candidate.model.id,
        hidden,
      );
      setProviders((current) =>
        current.map((provider) =>
          provider.id === updated.id ? updated : provider,
        ),
      );
    } catch (err) {
      const text =
        err instanceof Error
          ? err.message
          : t("modelSelector.visibilityFailed");
      message.error(text);
    } finally {
      setVisibilityKey(null);
    }
  };

  const handleOAuthSuccess = async () => {
    const { providerId, pendingModelId } = oauthModal;
    setOauthModal({
      open: false,
      providerId: "",
      providerName: "",
      pendingModelId: "",
    });
    const refreshed = await fetchData();
    if (!providerId) return;

    if (pendingModelId) {
      const provider = refreshed?.providers?.find(
        (candidate) => candidate.id === providerId,
      );
      const resolvedModel = [
        ...(provider?.models ?? []),
        ...(provider?.extra_models ?? []),
      ].find((model) => model.id === pendingModelId);
      if (provider && resolvedModel) {
        await activateModel(provider.id, resolvedModel.id);
        return;
      }
      message.error(t("modelSelector.oauthModelUnavailable"));
    }

    navigate(`/models?provider=${providerId}&manageModels=true`);
  };

  const handleOAuthCancel = () => {
    setOauthModal({
      open: false,
      providerId: "",
      providerName: "",
      pendingModelId: "",
    });
  };

  const handleOAuthConnect = (provider: EligibleProvider) => {
    setOpen(false);
    setOauthModal({
      open: true,
      providerId: provider.id,
      providerName: provider.name,
      pendingModelId: "",
    });
  };

  const listRef = useRef<HTMLDivElement>(null);
  const collapseAnchor = useRef<{ element: HTMLElement; top: number } | null>(
    null,
  );
  useLayoutEffect(() => {
    const anchor = collapseAnchor.current;
    const list = listRef.current;
    if (!anchor || !list) return;
    collapseAnchor.current = null;
    const shift = anchor.element.getBoundingClientRect().top - anchor.top;
    const target = Math.max(0, list.scrollTop + shift);
    list.style.paddingBottom = "0px";
    const missing = target - (list.scrollHeight - list.clientHeight);
    if (missing > 0) list.style.paddingBottom = `${missing}px`;
    list.scrollTop = target;
    anchor.element.focus({ preventScroll: true });
  }, [collapsedProviders]);

  const toggleProviderCollapse = (providerId: string, element: HTMLElement) => {
    collapseAnchor.current = {
      element,
      top: element.getBoundingClientRect().top,
    };
    setCollapsedProviders((prev) => {
      const next = new Set(prev);
      if (next.has(providerId)) {
        next.delete(providerId);
      } else {
        next.add(providerId);
      }
      return next;
    });
  };

  const renderProviderModels = (
    provider: EligibleProvider,
    limitInitialModels = false,
  ) => {
    const isManagingProvider = managingModels && addingProvider === provider.id;
    const needsOAuth =
      provider.supports_oauth &&
      !provider.has_api_key &&
      !provider.oauth_connected;
    const isCollapsed = !searchQuery && collapsedProviders.has(provider.id);
    const shouldLimitModels = !trimmedSearch && limitInitialModels;
    const visibleCount = shouldLimitModels
      ? Math.min(
          expandedModels[provider.id] ?? DEFAULT_VISIBLE_MODELS,
          provider.models.length,
        )
      : provider.models.length;
    const visibleModels = provider.models.slice(0, visibleCount);
    const remaining = provider.models.length - visibleCount;
    const hasMore = remaining > 0;

    return (
      <div key={provider.id} className={styles.providerGroup}>
        <div className={styles.providerHeading}>
          <button
            type="button"
            className={styles.providerHeader}
            aria-expanded={!isCollapsed}
            onClick={(event) =>
              toggleProviderCollapse(provider.id, event.currentTarget)
            }
          >
            <ProviderIcon providerId={provider.id} size={16} />
            <span className={styles.providerHeaderName} title={provider.name}>
              {provider.name}
            </span>
            {needsOAuth && (
              <AlertTriangle size={12} className={styles.oauthWarningIcon} />
            )}
            <span className={styles.collapseIcon}>
              {isCollapsed ? (
                <ChevronDown size={12} />
              ) : (
                <ChevronUp size={12} />
              )}
            </span>
          </button>
          {managingModels && (
            <button
              type="button"
              className={styles.addModelControl}
              aria-label={`${t("modelSelector.addToSelector")} ${
                provider.name
              }`}
              aria-expanded={addingProvider === provider.id}
              onClick={() =>
                setAddingProvider((value) =>
                  value === provider.id ? null : provider.id,
                )
              }
            >
              <Plus size={15} strokeWidth={1.8} />
            </button>
          )}
        </div>
        {managingModels && addingProvider === provider.id && (
          <Suspense fallback={<Spin size="small" />}>
            <ProviderCandidatePicker
              modelType={modelType}
              key={`${provider.id}:${activeTab}`}
              tier={activeTab === "free" ? "free" : undefined}
              providerId={provider.id}
              onSaved={async () => {
                await fetchData();
              }}
            />
          </Suspense>
        )}
        {!isCollapsed && (
          <>
            {visibleModels.map((model) => {
              const isActive =
                provider.id === activeProviderId && model.id === activeModelId;
              return (
                <div
                  key={model.id}
                  className={[
                    styles.modelItem,
                    isActive ? styles.modelItemActive : "",
                  ].join(" ")}
                >
                  <button
                    type="button"
                    className={styles.modelSelectButton}
                    disabled={saving}
                    aria-current={isActive ? "true" : undefined}
                    onClick={() => handleSelect(provider.id, model.id)}
                  >
                    <span
                      className={styles.modelName}
                      title={model.name || model.id}
                    >
                      {model.name || model.id}
                    </span>
                  </button>
                  <div className={styles.modelTags}>
                    {needsOAuth && (
                      <AlertTriangle
                        size={12}
                        className={styles.oauthWarningIcon}
                      />
                    )}
                    {!needsOAuth && <BillingTag model={model} iconOnly />}
                    <CapabilityTags model={model} iconOnly />
                    {isActive && (
                      <Check size={14} className={styles.checkIcon} />
                    )}
                  </div>
                  {managingModels && (
                    <Tooltip
                      title={
                        isActive
                          ? t("modelSelector.currentModelProtected")
                          : undefined
                      }
                    >
                      <button
                        type="button"
                        className={styles.removeModelControl}
                        aria-label={`${t("modelSelector.removeFromSelector")} ${
                          model.name || model.id
                        }`}
                        disabled={isActive || removingModel !== null}
                        onClick={async () => {
                          setRemovingModel(`${provider.id}:${model.id}`);
                          try {
                            const updated = await providerApi.updateModelPool(
                              provider.id,
                              model.id,
                              { selected: false },
                            );
                            setProviders((previous) =>
                              previous.map((item) =>
                                item.id === updated.id ? updated : item,
                              ),
                            );
                            await fetchData();
                          } catch (error) {
                            message.error(
                              error instanceof Error
                                ? error.message
                                : String(error),
                            );
                          } finally {
                            setRemovingModel(null);
                          }
                        }}
                      >
                        <Minus size={15} strokeWidth={1.8} />
                      </button>
                    </Tooltip>
                  )}
                </div>
              );
            })}
            {hasMore && (
              <button
                type="button"
                className={styles.viewMore}
                onClick={(e) => {
                  e.stopPropagation();
                  setExpandedModels((prev) => ({
                    ...prev,
                    [provider.id]: Math.min(
                      visibleCount + VIEW_MORE_STEP,
                      provider.models.length,
                    ),
                  }));
                }}
              >
                {t("modelSelector.viewMore", {
                  count: Math.min(remaining, VIEW_MORE_STEP),
                })}
              </button>
            )}
          </>
        )}
        <button
          type="button"
          className={styles.manageModelsEntry}
          aria-expanded={isManagingProvider}
          onClick={() => {
            if (isManagingProvider) {
              setAddingProvider(null);
              return;
            }
            setCollapsedProviders((previous) => {
              const next = new Set(previous);
              next.delete(provider.id);
              return next;
            });
            setManagingModels(true);
            setAddingProvider(provider.id);
          }}
        >
          <Plus size={14} />
          <span>
            {t(
              provider.models.length
                ? "modelSelector.manageModels"
                : "modelSelector.addModels",
            )}
          </span>
          {isManagingProvider ? (
            <ChevronUp size={14} />
          ) : (
            <ChevronRight size={14} />
          )}
        </button>
      </div>
    );
  };

  const renderOAuthConnectEntry = (provider: EligibleProvider) => {
    const isConnected = provider.has_api_key || provider.oauth_connected;
    if (isConnected && provider.models.length > 0) return null;

    return (
      <div key={provider.id} className={styles.providerGroup}>
        <div className={styles.providerHeader}>
          <ProviderIcon providerId={provider.id} size={16} />
          <span className={styles.providerHeaderName} title={provider.name}>
            {provider.name}
          </span>
        </div>
        {isConnected && provider.models.length === 0 ? (
          <div className={styles.connectHint}>
            {t("modelSelector.noModelsDiscovered")}
          </div>
        ) : (
          <button
            type="button"
            className={styles.connectEntry}
            onClick={() => handleOAuthConnect(provider)}
          >
            <LinkIcon size={14} className={styles.connectIcon} />
            <span>
              {t("modelSelector.connectToUse", { provider: provider.name })}
            </span>
          </button>
        )}
      </div>
    );
  };

  const renderApiKeyEntry = (provider: EligibleProvider) => {
    return (
      <div key={provider.id} className={styles.providerGroup}>
        <div className={styles.providerHeader}>
          <ProviderIcon providerId={provider.id} size={16} />
          <span className={styles.providerHeaderName} title={provider.name}>
            {provider.name}
          </span>
        </div>
        <button
          type="button"
          className={styles.connectEntry}
          onClick={() => {
            setOpen(false);
            setConfigNavModal({
              open: true,
              providerId: provider.id,
              providerName: provider.name,
            });
          }}
        >
          <Settings size={14} className={styles.connectIcon} />
          <span>
            {t("modelSelector.configureApiKey", { provider: provider.name })}
          </span>
        </button>
      </div>
    );
  };

  const renderFreeTab = () => {
    if (loading) {
      return (
        <div className={styles.spinWrapper} role="status">
          <Spin size="small" />
          <span>{t("modelSelector.loadingModels")}</span>
        </div>
      );
    }

    // Providers already usable (has key or doesn't need one)
    const readyProviders = filteredFree.filter(
      (p) =>
        p.models.length > 0 && (p.has_api_key || p.require_api_key === false),
    );
    // OAuth providers not yet connected
    const oauthOnlyProviders = filteredFree.filter(
      (p) => p.supports_oauth && !p.has_api_key && !p.oauth_connected,
    );
    // Providers that need API key (not OAuth, no key yet)
    const needsKeyProviders = filteredFree.filter(
      (p) => !p.supports_oauth && !p.has_api_key && p.require_api_key !== false,
    );

    const hasAny =
      readyProviders.length > 0 ||
      oauthOnlyProviders.length > 0 ||
      needsKeyProviders.length > 0;

    if (!hasAny) {
      if (loadError) return null;
      return (
        <div className={styles.emptyTip} role="status">
          {trimmedSearch
            ? t("modelSelector.noModelsFound")
            : t("modelSelector.noFreeModels")}
        </div>
      );
    }

    return (
      <>
        {rankModels(readyProviders).map((provider) =>
          renderProviderModels(provider, false),
        )}
        {oauthOnlyProviders.map(renderOAuthConnectEntry)}
        {needsKeyProviders.length > 0 && (
          <>
            <button
              type="button"
              className={styles.moreToggle}
              aria-expanded={showMoreFree}
              aria-controls={moreProvidersId}
              onClick={() => {
                setShowMoreFree((v) => {
                  if (!v) {
                    setTimeout(() => {
                      moreContentRef.current?.scrollIntoView({
                        behavior: "smooth",
                        block: "nearest",
                      });
                    }, 50);
                  }
                  return !v;
                });
              }}
            >
              <span>{t("modelSelector.moreProviders")}</span>
              {showMoreFree ? (
                <ChevronUp size={12} />
              ) : (
                <ChevronDown size={12} />
              )}
            </button>
            {showMoreFree && (
              <div
                id={moreProvidersId}
                ref={moreContentRef}
                className={styles.moreContent}
              >
                {needsKeyProviders.map(renderApiKeyEntry)}
              </div>
            )}
          </>
        )}
      </>
    );
  };

  const renderProTab = () => {
    if (loading) {
      return (
        <div className={styles.spinWrapper} role="status">
          <Spin size="small" />
          <span>{t("modelSelector.loadingModels")}</span>
        </div>
      );
    }

    if (!filteredPro.some((provider) => provider.models.length > 0)) {
      if (loadError) return null;
      const configured = providers.filter(
        (provider) =>
          provider.enabled !== false &&
          (Boolean(provider.api_key) ||
            provider.oauth_connected ||
            ((provider.is_custom || provider.require_api_key === false) &&
              Boolean(provider.base_url))),
      );
      if (!trimmedSearch && configured.length > 0) {
        const provider =
          configured.find((item) => item.id === addingProvider) ??
          configured[0];
        return (
          <div className={styles.initialModelPicker}>
            <div className={styles.initialProvider}>
              <ProviderIcon providerId={provider.id} size={18} />
              {configured.length === 1 ? (
                <strong>{provider.name}</strong>
              ) : (
                <select
                  aria-label={t("modelSelector.chooseProvider")}
                  value={provider.id}
                  onChange={(event) => setAddingProvider(event.target.value)}
                >
                  {configured.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              )}
            </div>
            <Suspense fallback={<Spin size="small" />}>
              <ProviderCandidatePicker
                modelType={modelType}
                key={provider.id}
                providerId={provider.id}
                onSaved={async (modelId) => {
                  await activateModel(provider.id, modelId);
                  await fetchData();
                }}
              />
            </Suspense>
          </div>
        );
      }
      return (
        <div className={styles.emptyTip} role="status">
          <div className={styles.emptyHeading}>
            <Plug size={20} strokeWidth={1.6} aria-hidden="true" />
            <strong>
              {trimmedSearch
                ? t("modelSelector.noModelsFound")
                : t("modelSelector.noProviders")}
            </strong>
          </div>
          {!trimmedSearch && <p>{t("modelSelector.configureProviderHint")}</p>}
          {trimmedSearch ? (
            <button
              type="button"
              className={styles.emptyAction}
              onClick={() => setSearchQuery("")}
            >
              {t("modelSelector.clearSearch")}
            </button>
          ) : (
            <button
              type="button"
              className={styles.emptyAction}
              onClick={() => {
                setOpen(false);
                navigate("/models");
              }}
            >
              <Plus size={14} />
              <span>{t("modelSelector.addProvider")}</span>
              <ChevronRight size={14} />
            </button>
          )}
        </div>
      );
    }

    return (
      <>
        {showAdvancedModelControls && (
          <div className={styles.proBanner}>
            <span>{t("modelSelector.proBannerText")}</span>
          </div>
        )}
        {rankModels(filteredPro).map((provider) =>
          renderProviderModels(provider, true),
        )}
      </>
    );
  };

  const showSearchControls =
    loading ||
    loadError ||
    showAdvancedModelControls ||
    Boolean(searchQuery) ||
    activeTab === "free" ||
    eligibleProviders.some((provider) => provider.models.length > 0);
  const dropdownContent = (
    <div
      id={panelId}
      className={[styles.panel, embedded ? styles.embedded : ""].join(" ")}
    >
      {showSearchControls && (
        <div className={styles.searchWrapper}>
          <Search size={15} className={styles.searchIcon} />
          <input
            ref={searchInputRef}
            className={styles.searchInput}
            aria-label={t("modelSelector.searchModels")}
            placeholder={t("modelSelector.searchModels")}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          {searchQuery && (
            <button
              type="button"
              className={styles.searchClear}
              aria-label={t("modelSelector.clearSearch")}
              onClick={(e) => {
                e.stopPropagation();
                setSearchQuery("");
                searchInputRef.current?.focus();
              }}
            >
              <XCircle size={15} />
            </button>
          )}
          <Tooltip title={t("modelSelector.freeModelsOnly")}>
            <button
              type="button"
              className={styles.manageButton}
              aria-label={t("modelSelector.freeModelsOnly")}
              aria-pressed={activeTab === "free"}
              onClick={() =>
                setActiveTab(activeTab === "free" ? "pro" : "free")
              }
            >
              <Gift size={17} />
            </button>
          </Tooltip>
          <Tooltip
            title={t(
              managingModels
                ? "common.done"
                : "modelSelector.manageSelectorModels",
            )}
          >
            <button
              type="button"
              className={[
                styles.manageButton,
                managingModels ? styles.manageDoneButton : "",
              ].join(" ")}
              aria-label={t(
                managingModels
                  ? "common.done"
                  : "modelSelector.manageSelectorModels",
              )}
              onClick={() => {
                setManagingModels((value) => !value);
                setAddingProvider(null);
              }}
            >
              {managingModels ? (
                <>
                  <Check size={15} />
                  <span>{t("common.done")}</span>
                </>
              ) : (
                <Settings size={17} />
              )}
            </button>
          </Tooltip>
        </div>
      )}

      <div
        id={tabPanelId}
        ref={listRef}
        className={styles.listContainer}
        role="region"
        aria-label={t("models.models")}
      >
        {loadError && (
          <div className={styles.loadError} role="alert">
            <span>{t("modelSelector.partialLoadFailed")}</span>
            <button type="button" onClick={() => fetchData()}>
              {t("modelSelector.retry")}
            </button>
          </div>
        )}
        {activeTab === "free" ? renderFreeTab() : renderProTab()}
        {showAdvancedModelControls && (
          <CandidateModelSection
            candidates={visibleCandidates}
            expanded={candidateModelsExpanded}
            controlsId={candidateModelsId}
            searchActive={Boolean(trimmedSearch)}
            addingKey={addingKey}
            visibilityKey={visibilityKey}
            t={t}
            onToggle={() => setShowCandidateModels((value) => !value)}
            onAdd={handleAddCandidate}
            onHide={(candidate) => handleVisibility(candidate, true)}
          />
        )}
        {showAdvancedModelControls &&
          !trimmedSearch &&
          hiddenCandidates.length > 0 && (
            <details className={styles.hiddenModels}>
              <summary>
                {t("modelSelector.hiddenModels", {
                  count: hiddenCandidates.length,
                })}
              </summary>
              {hiddenCandidates.map((candidate) => {
                const key = modelKey(candidate.provider.id, candidate.model.id);
                return (
                  <div key={key} className={styles.hiddenModelItem}>
                    <span title={candidate.model.name || candidate.model.id}>
                      {candidate.model.name || candidate.model.id}
                    </span>
                    <button
                      type="button"
                      aria-label={t("modelSelector.restoreModel")}
                      disabled={visibilityKey === key}
                      onClick={() => handleVisibility(candidate, false)}
                    >
                      <Eye size={14} />
                      {t("modelSelector.restore")}
                    </button>
                  </div>
                );
              })}
            </details>
          )}
        {showAdvancedModelControls && (
          <AgentModelSettings
            agentId={selectedAgent}
            providers={eligibleProviders}
            activeProviderId={activeProviderId}
            activeModelId={activeModelId}
          />
        )}
      </div>
    </div>
  );

  return (
    <>
      {embedded ? (
        dropdownContent
      ) : (
        <Dropdown
          open={open}
          onOpenChange={handleOpenChange}
          popupRender={() => (
            <div style={{ transform: "translateY(0)" }}>{dropdownContent}</div>
          )}
          trigger={["click"]}
          placement={isMobile ? "bottomCenter" : "bottomLeft"}
        >
          <Tooltip title={t("chat.modelSelectTooltip")} mouseEnterDelay={0.5}>
            <button
              type="button"
              aria-expanded={open}
              aria-controls={panelId}
              aria-label={t("chat.modelSelectTooltip")}
              className={[
                styles.trigger,
                open ? styles.triggerActive : "",
              ].join(" ")}
            >
              {saving && <LoaderCircle size={12} className={styles.spinning} />}
              {showActiveProviderIcon && activeProviderId && (
                <ProviderIcon providerId={activeProviderId} size={16} />
              )}
              {showAdvancedModelControls && fallbackModel && (
                <Tooltip
                  title={t("modelSelector.fallbackActive", {
                    provider: fallbackModel.providerName,
                    model: fallbackModel.label,
                  })}
                >
                  <span
                    className={styles.fallbackBadge}
                    aria-label={t("modelSelector.fallbackActive", {
                      provider: fallbackModel.providerName,
                      model: fallbackModel.label,
                    })}
                  >
                    <ProviderIcon
                      providerId={fallbackModel.providerId}
                      size={13}
                    />
                    <GitBranch size={12} />
                    <span>{fallbackModel.label}</span>
                  </span>
                </Tooltip>
              )}
              <span className={styles.triggerName} title={activeModelName}>
                {activeModelName}
              </span>
              {activeModelIsFree && (
                <span className={styles.freeTag}>
                  {t("modelSelector.free")}
                </span>
              )}
            </button>
          </Tooltip>
        </Dropdown>
      )}

      <Modal
        open={configNavModal.open}
        title={t("modelSelector.configureApiKeyTitle")}
        onCancel={() => setConfigNavModal((prev) => ({ ...prev, open: false }))}
        onOk={() => {
          setConfigNavModal((prev) => ({ ...prev, open: false }));
          navigate(`/models?provider=${configNavModal.providerId}`);
        }}
        okText={t("modelSelector.goToConfigure")}
        cancelText={t("common.cancel")}
      >
        <p>
          {t("modelSelector.configureApiKeyConfirm", {
            provider: configNavModal.providerName,
          })}
        </p>
      </Modal>

      <OAuthConfirmModal
        open={oauthModal.open}
        providerId={oauthModal.providerId}
        providerName={oauthModal.providerName}
        onSuccess={handleOAuthSuccess}
        onCancel={handleOAuthCancel}
      />
    </>
  );
}
