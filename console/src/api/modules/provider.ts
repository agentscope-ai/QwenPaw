import { request } from "../request";
import { consoleHost } from "../../features/platform-web/context";
import type {
  ProviderInfo,
  ModelPoolPage,
  ModelInfo,
  ProviderConfigRequest,
  ActiveModelsInfo,
  GetActiveModelsRequest,
  ModelSlotRequest,
  CreateCustomProviderRequest,
  AddModelRequest,
  ModelConfigRequest,
  RealtimeVoiceModelConfig,
  LocalActionResponse,
  LocalModelConfig,
  LocalModelConfigRequest,
  TestConnectionResponse,
  TestProviderRequest,
  DiscoverModelsRequest,
  TestModelRequest,
  DiscoverModelsResponse,
  ProbeMultimodalResponse,
  SeriesResponse,
  DiscoverExtendedResponse,
  FilterModelsRequest,
  FilterModelsResponse,
} from "../types";

function buildActiveModelQuery(params?: GetActiveModelsRequest): string {
  if (!params?.scope && !params?.agent_id) {
    return "/models/active";
  }

  const searchParams = new URLSearchParams();
  if (params.scope) {
    searchParams.set("scope", params.scope);
  }
  if (params.agent_id) {
    searchParams.set("agent_id", params.agent_id);
  }

  return `/models/active?${searchParams.toString()}`;
}

let listProvidersPromise: Promise<ProviderInfo[]> | null = null;
const activeModelPromises = new Map<string, Promise<ActiveModelsInfo>>();

export const providerApi = {
  getModelPool: (
    providerId: string,
    query: Record<string, string | number | boolean> = {},
  ) =>
    request<ModelPoolPage>(
      `/models/${encodeURIComponent(providerId)}/pool?${new URLSearchParams(
        Object.entries(query).map(([key, value]) => [key, String(value)]),
      )}`,
    ),
  selectAllModels: (providerId: string, selected: boolean) =>
    request<ProviderInfo>(
      `/models/${encodeURIComponent(providerId)}/pool/selection`,
      { method: "PUT", body: JSON.stringify({ selected }) },
    ),
  updateModelPool: (
    providerId: string,
    modelId: string,
    body: { selected?: boolean; seen?: boolean },
  ) =>
    request<ProviderInfo>(
      `/models/${encodeURIComponent(providerId)}/models/${encodeURIComponent(
        modelId,
      )}/pool`,
      { method: "PUT", body: JSON.stringify(body) },
    ),
  listModelTemplates: () =>
    request<
      { id: string; name: string; model_id: string; provider_id: string }[]
    >("/models/model-templates"),
  previewModelInfo: (
    providerId: string,
    modelId: string,
    templateId?: string,
  ) => {
    const query = new URLSearchParams({ model_id: modelId });
    if (templateId) query.set("template_id", templateId);
    return request<ModelInfo>(
      `/models/${encodeURIComponent(providerId)}/model-info?${query}`,
    );
  },
  listProviders: () => {
    if (listProvidersPromise) return listProvidersPromise;
    listProvidersPromise = request<ProviderInfo[]>("/models")
      .then((providers) =>
        consoleHost?.target.kind === "bound"
          ? providers.map((provider) =>
              provider.id === "openrouter"
                ? { ...provider, supports_oauth: false }
                : provider,
            )
          : providers,
      )
      .finally(() => {
        listProvidersPromise = null;
      });
    return listProvidersPromise;
  },

  configureProvider: (providerId: string, body: ProviderConfigRequest) =>
    request<ProviderInfo>(`/models/${encodeURIComponent(providerId)}/config`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  getActiveModels: (params?: GetActiveModelsRequest) => {
    const key = buildActiveModelQuery(params);
    const cached = activeModelPromises.get(key);
    if (cached) return cached;
    const promise = request<ActiveModelsInfo>(key).finally(() => {
      activeModelPromises.delete(key);
    });
    activeModelPromises.set(key, promise);
    return promise;
  },

  setActiveLlm: (body: ModelSlotRequest) =>
    request<ActiveModelsInfo>("/models/active", {
      method: "PUT",
      body: JSON.stringify(body),
    }).then((result) => {
      activeModelPromises.clear();
      return result;
    }),

  setActiveRealtimeVoice: (body: ModelSlotRequest) =>
    request<ActiveModelsInfo>("/models/active", {
      method: "PUT",
      body: JSON.stringify({ ...body, slot: "realtime_voice" }),
    }).then((result) => {
      activeModelPromises.clear();
      return result;
    }),

  setActiveVoiceRouter: (body: ModelSlotRequest) =>
    request<ActiveModelsInfo>("/models/active", {
      method: "PUT",
      body: JSON.stringify({ ...body, slot: "voice_router" }),
    }).then((result) => {
      activeModelPromises.clear();
      return result;
    }),

  configureRealtimeVoiceModel: (
    providerId: string,
    modelId: string,
    body: Omit<RealtimeVoiceModelConfig, "id" | "name">,
  ) =>
    request<RealtimeVoiceModelConfig>(
      `/models/${encodeURIComponent(
        providerId,
      )}/realtime-models/${encodeURIComponent(modelId)}/config`,
      {
        method: "PUT",
        body: JSON.stringify(body),
      },
    ),

  /* ---- Custom provider CRUD ---- */

  createCustomProvider: (body: CreateCustomProviderRequest) =>
    request<ProviderInfo>("/models/custom-providers", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  deleteCustomProvider: (providerId: string) =>
    request<ProviderInfo[]>(
      `/models/custom-providers/${encodeURIComponent(providerId)}`,
      { method: "DELETE" },
    ),

  /* ---- Model CRUD (works for both built-in and custom providers) ---- */

  addModel: (providerId: string, body: AddModelRequest) =>
    request<ProviderInfo>(`/models/${encodeURIComponent(providerId)}/models`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  removeModel: (providerId: string, modelId: string) =>
    request<ProviderInfo>(
      `/models/${encodeURIComponent(providerId)}/models/${encodeURIComponent(
        modelId,
      )}`,
      { method: "DELETE" },
    ),

  setModelVisibility: (providerId: string, modelId: string, hidden: boolean) =>
    request<ProviderInfo>(
      `/models/${encodeURIComponent(providerId)}/models/${encodeURIComponent(
        modelId,
      )}/visibility`,
      {
        method: "PUT",
        body: JSON.stringify({ hidden }),
      },
    ),

  configureModel: (
    providerId: string,
    modelId: string,
    body: ModelConfigRequest,
  ) =>
    request<ProviderInfo>(
      `/models/${encodeURIComponent(providerId)}/models/${encodeURIComponent(
        modelId,
      )}/config`,
      {
        method: "PUT",
        body: JSON.stringify(body),
      },
    ),

  configureLocalModelSettings: (body: LocalModelConfigRequest) =>
    request<LocalActionResponse>(`/local-models/config`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  getLocalModelConfig: () => request<LocalModelConfig>("/local-models/config"),

  /* ---- Test Connection ---- */

  testProviderConnection: (providerId: string, body?: TestProviderRequest) =>
    request<TestConnectionResponse>(
      `/models/${encodeURIComponent(providerId)}/test`,
      {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      },
    ),

  testModelConnection: (providerId: string, body: TestModelRequest) =>
    request<TestConnectionResponse>(
      `/models/${encodeURIComponent(providerId)}/models/test`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    ),

  discoverModels: (
    providerId: string,
    body?: DiscoverModelsRequest,
    save: boolean = true,
  ) => {
    const url = new URL(
      `/models/${encodeURIComponent(providerId)}/discover`,
      window.location.origin,
    );
    url.searchParams.set("save", save.toString());
    return request<DiscoverModelsResponse>(url.pathname + url.search, {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    });
  },

  probeMultimodal: (providerId: string, modelId: string) =>
    request<ProbeMultimodalResponse>(
      `/models/${encodeURIComponent(providerId)}/models/${encodeURIComponent(
        modelId,
      )}/probe-multimodal`,
      { method: "POST" },
    ),

  /* ---- OpenRouter specific endpoints ---- */

  getOpenRouterSeries: () =>
    request<SeriesResponse>("/models/openrouter/series"),

  discoverOpenRouterExtended: (body?: TestProviderRequest) =>
    request<DiscoverExtendedResponse>("/models/openrouter/discover-extended", {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    }),

  filterOpenRouterModels: (body: FilterModelsRequest) =>
    request<FilterModelsResponse>("/models/openrouter/models/filter", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /* ---- Provider OAuth ---- */

  startOAuth: (providerId: string) =>
    request<{ authorize_url: string; state: string; flow_type: string }>(
      `/providers/${encodeURIComponent(providerId)}/oauth/start`,
      { method: "POST" },
    ),

  getOAuthStatus: (providerId: string, state: string) =>
    request<{ status: string; error?: string }>(
      `/providers/${encodeURIComponent(
        providerId,
      )}/oauth/status?state=${encodeURIComponent(state)}`,
    ),
};
