import { request, type RequestOptions } from "../request";
import { getApiUrl } from "../config";
import { buildAuthHeaders } from "../authHeaders";
import type {
  BuiltinImportSpec,
  BuiltinUpdateNotice,
  HubInstallTaskResponse,
  HubSkillSpec,
  PoolDownloadJob,
  PoolSkillSpec,
  PoolSkillDetail,
  SkillAutomationResponse,
  SkillAutomationUpdate,
  SkillDetail,
  SkillPoolDownloadRequest,
  SkillSpec,
  WorkspaceSkillSummary,
} from "../types";

// Simple in-memory cache with TTL
const CACHE_TTL_MS = 30000; // 30 seconds
const LIST_REQUEST_OPTIONS: RequestOptions = {
  timeout: 120_000,
  retries: 2,
  retryDelay: 1_000,
};
const apiCache = new Map<string, { data: unknown; timestamp: number }>();

function getCached<T>(key: string): T | null {
  const cached = apiCache.get(key);
  if (!cached) return null;
  if (Date.now() - cached.timestamp > CACHE_TTL_MS) {
    apiCache.delete(key);
    return null;
  }
  return cached.data as T;
}

function setCache<T>(key: string, data: T): void {
  apiCache.set(key, { data, timestamp: Date.now() });
}

// A cache miss can be in flight when another page refreshes or invalidates it.
type DirectoryWriter = { readers?: Set<() => void> };
const directoryWriters = new Map<string, DirectoryWriter>();

function retireDirectoryWriter(key: string) {
  const writer = directoryWriters.get(key);
  directoryWriters.delete(key);
  writer?.readers?.forEach((release) => release());
}

// A GET must not supersede a POST that is reconciling the workspace.
// Readers can leave independently, without cancelling the shared refresh.
function waitForRefresh(readers: Set<() => void>, signal?: AbortSignal | null) {
  return new Promise<void>((resolve) => {
    const release = () => {
      readers.delete(release);
      signal?.removeEventListener("abort", release);
      resolve();
    };
    readers.add(release);
    signal?.addEventListener("abort", release, { once: true });
  });
}

async function requestSkillDirectory(
  cacheKey: string,
  path: "/skills" | "/skills/refresh",
  opts: RequestOptions,
): Promise<SkillSpec[]> {
  if (path === "/skills") {
    let readers = directoryWriters.get(cacheKey)?.readers;
    while (readers) {
      await waitForRefresh(readers, opts.signal);
      opts.signal?.throwIfAborted();
      readers = directoryWriters.get(cacheKey)?.readers;
    }
    const cached = getCached<SkillSpec[]>(cacheKey);
    if (cached) return cached;
  }
  const writer: DirectoryWriter =
    path === "/skills/refresh" ? { readers: new Set() } : {};
  retireDirectoryWriter(cacheKey);
  directoryWriters.set(cacheKey, writer);
  try {
    const data = await request<SkillSpec[]>(path, opts);
    opts.signal?.throwIfAborted();
    if (
      !Array.isArray(data) ||
      data.some(
        (item) =>
          typeof item?.name !== "string" ||
          !item.name.trim() ||
          (item.enabled !== undefined && typeof item.enabled !== "boolean") ||
          (item.channels != null &&
            (!Array.isArray(item.channels) ||
              item.channels.some((channel) => typeof channel !== "string"))),
      )
    )
      throw new Error("Invalid skill directory");
    // A refresh may have completed while the slash menu was still loading.
    if (path === "/skills" && directoryWriters.get(cacheKey) !== writer) {
      if (directoryWriters.get(cacheKey)?.readers)
        return requestSkillDirectory(cacheKey, path, opts);
      return getCached<SkillSpec[]>(cacheKey) ?? data;
    }
    if (directoryWriters.get(cacheKey) === writer) setCache(cacheKey, data);
    return data;
  } finally {
    if (directoryWriters.get(cacheKey) === writer)
      retireDirectoryWriter(cacheKey);
  }
}

export function invalidateSkillCache(options?: {
  agentId?: string;
  workspaces?: boolean;
  pool?: boolean;
}): void {
  if (!options)
    directoryWriters.forEach((_, key) => retireDirectoryWriter(key));
  else if (options.agentId) {
    retireDirectoryWriter("/skills");
    retireDirectoryWriter(`/skills?agent=${options.agentId}`);
  }
  // Clear all skill-related cache entries
  for (const key of Array.from(apiCache.keys())) {
    if (!key.startsWith("/skills")) continue;

    // If no specific options provided, clear all
    if (!options) {
      apiCache.delete(key);
      continue;
    }

    // Targeted invalidation based on options
    if (
      options.pool &&
      (key === "/skills/pool" || key.startsWith("/skills/pool/"))
    ) {
      apiCache.delete(key);
    } else if (options.workspaces && key === "/skills/workspaces") {
      apiCache.delete(key);
    } else if (options.agentId && key === `/skills?agent=${options.agentId}`) {
      apiCache.delete(key);
    } else if (options.agentId && key === "/skills") {
      // Also clear generic /skills cache when specific agent cache is invalidated
      apiCache.delete(key);
    }
  }
}

function getStreamApiUrl(): string {
  return getApiUrl("").replace(/\/$/, "");
}

async function _uploadZip(
  endpoint: string,
  file: File,
  options?: {
    enable?: boolean;
    target_name?: string;
    rename_map?: Record<string, string>;
  },
  agentId?: string,
): Promise<Record<string, unknown>> {
  const formData = new FormData();
  formData.append("file", file);

  const params = new URLSearchParams();
  if (options?.enable !== undefined) {
    params.set("enable", String(options.enable));
  }
  if (options?.target_name) {
    params.set("target_name", options.target_name);
  }
  if (options?.rename_map && Object.keys(options.rename_map).length) {
    params.set("rename_map", JSON.stringify(options.rename_map));
  }
  const qs = params.toString();
  const url = getApiUrl(`${endpoint}${qs ? `?${qs}` : ""}`);

  const headers = new Headers(buildAuthHeaders());
  if (agentId) headers.set("X-Agent-Id", agentId);

  const response = await fetch(url, {
    method: "POST",
    headers,
    body: formData,
  });

  if (!response.ok) {
    const text = await response.text();
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      // Format like request.ts so parseErrorDetail() can extract structured fields
      throw new Error(`${response.status} ${response.statusText} - ${text}`);
    }
    throw new Error(text || `Request failed: ${response.status}`);
  }

  return await response.json();
}

export const skillApi = {
  listSkills: async (agentId?: string, signal?: AbortSignal) => {
    signal?.throwIfAborted();
    const cacheKey = `/skills${agentId ? `?agent=${agentId}` : ""}`;
    const opts: RequestOptions = { ...LIST_REQUEST_OPTIONS };
    if (agentId) opts.headers = new Headers({ "X-Agent-Id": agentId });
    if (signal) opts.signal = signal;
    return requestSkillDirectory(cacheKey, "/skills", opts);
  },

  listSkillWorkspaces: async () => {
    const cacheKey = "/skills/workspaces";
    const cached = getCached<WorkspaceSkillSummary[]>(cacheKey);
    if (cached) return cached;

    const data = await request<WorkspaceSkillSummary[]>(
      "/skills/workspaces",
      LIST_REQUEST_OPTIONS,
    );
    setCache(cacheKey, data);
    return data;
  },

  listSkillPoolSkills: async () => {
    const cacheKey = "/skills/pool";
    const cached = getCached<PoolSkillSpec[]>(cacheKey);
    if (cached) return cached;

    const data = await request<PoolSkillSpec[]>(
      "/skills/pool",
      LIST_REQUEST_OPTIONS,
    );
    // Ensure data is an array
    if (!Array.isArray(data)) {
      throw new Error(
        `Expected array from /skills/pool but got ${typeof data}`,
      );
    }
    setCache(cacheKey, data);
    return data;
  },

  getSkill: (skillName: string, agentId?: string) => {
    const opts: RequestInit = {};
    if (agentId) opts.headers = new Headers({ "X-Agent-Id": agentId });
    return request<SkillDetail>(
      `/skills/${encodeURIComponent(skillName)}`,
      opts,
    );
  },

  getPoolSkill: (skillName: string) =>
    request<PoolSkillDetail>(`/skills/pool/${encodeURIComponent(skillName)}`),

  refreshSkills: async (agentId?: string) => {
    const opts: RequestInit = { method: "POST" };
    if (agentId) opts.headers = new Headers({ "X-Agent-Id": agentId });
    const cacheKey = `/skills${agentId ? `?agent=${agentId}` : ""}`;
    return requestSkillDirectory(cacheKey, "/skills/refresh", opts);
  },

  refreshSkillPool: async () => {
    const data = await request<PoolSkillSpec[]>("/skills/pool/refresh", {
      method: "POST",
    });
    // Ensure data is an array
    if (!Array.isArray(data)) {
      throw new Error(
        `Expected array from /skills/pool/refresh but got ${typeof data}`,
      );
    }
    setCache("/skills/pool", data);
    return data;
  },

  searchHubSkills: (q: string, limit: number = 20) =>
    request<HubSkillSpec[]>(
      `/skills/hub/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),

  createSkill: (
    skillName: string,
    content: string,
    config?: Record<string, unknown>,
    enable?: boolean,
    agentId?: string,
  ) =>
    request<{ created: boolean; name: string }>("/skills", {
      headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
      method: "POST",
      body: JSON.stringify({
        name: skillName,
        content,
        config,
        enable,
      }),
    }),

  saveSkill: (
    payload: {
      name: string;
      content: string;
      source_name?: string;
      config?: Record<string, unknown>;
      overwrite?: boolean;
    },
    agentId?: string,
  ) =>
    request<{
      success: boolean;
      mode: "edit" | "rename" | "noop";
      name: string;
    }>("/skills/save", {
      headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  createSkillPoolSkill: (payload: {
    name: string;
    content: string;
    config?: Record<string, unknown>;
  }) =>
    request<{ created: boolean; name: string }>("/skills/pool/create", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  saveSkillPoolSkill: (payload: {
    name: string;
    content: string;
    source_name?: string;
    config?: Record<string, unknown>;
    overwrite?: boolean;
  }) =>
    request<{
      success: boolean;
      mode: "edit" | "rename" | "noop";
      name: string;
    }>("/skills/pool/save", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  enableSkill: (skillName: string, agentId?: string) =>
    request<void>(`/skills/${encodeURIComponent(skillName)}/enable`, {
      headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
      method: "POST",
    }),

  disableSkill: (skillName: string, agentId?: string) =>
    request<void>(`/skills/${encodeURIComponent(skillName)}/disable`, {
      headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
      method: "POST",
    }),

  batchEnableSkills: (skillNames: string[]) =>
    request<{
      results: Record<
        string,
        {
          success?: boolean;
          reason?: string;
          detail?: unknown;
        }
      >;
    }>("/skills/batch-enable", {
      method: "POST",
      body: JSON.stringify(skillNames),
    }),

  batchDisableSkills: (skillNames: string[]) =>
    request<{
      results: Record<string, { success: boolean; reason?: string }>;
    }>("/skills/batch-disable", {
      method: "POST",
      body: JSON.stringify(skillNames),
    }),

  batchDeleteSkills: (skillNames: string[], agentId?: string) =>
    request<{
      results: Record<string, { success: boolean; reason?: string }>;
    }>("/skills/batch-delete", {
      headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
      method: "POST",
      body: JSON.stringify(skillNames),
    }),

  batchDeletePoolSkills: (skillNames: string[]) =>
    request<{
      results: Record<string, { success: boolean; reason?: string }>;
    }>("/skills/pool/batch-delete", {
      method: "POST",
      body: JSON.stringify(skillNames),
    }),

  deleteSkill: (skillName: string, agentId?: string) =>
    request<{ deleted: boolean }>(`/skills/${encodeURIComponent(skillName)}`, {
      headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
      method: "DELETE",
    }),

  startHubSkillInstall: (
    payload: {
      bundle_url: string;
      provider_key?: string;
      version?: string;
      enable?: boolean;
      target_name?: string;
    },
    agentId?: string,
  ) => {
    const headers = agentId
      ? new Headers({ "X-Agent-Id": agentId })
      : undefined;
    return request<HubInstallTaskResponse>("/skills/hub/install/start", {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
  },

  importPoolSkillFromHub: (payload: {
    bundle_url: string;
    provider_key?: string;
    version?: string;
    target_name?: string;
  }) =>
    request<{
      installed: boolean;
      name: string;
      enabled: boolean;
      source_url: string;
    }>("/skills/pool/import", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getHubSkillInstallStatus: (taskId: string, agentId?: string) => {
    const headers = agentId
      ? new Headers({ "X-Agent-Id": agentId })
      : undefined;
    return request<HubInstallTaskResponse>(
      `/skills/hub/install/status/${encodeURIComponent(taskId)}`,
      { headers },
    );
  },

  cancelHubSkillInstall: (taskId: string, agentId?: string) => {
    const headers = agentId
      ? new Headers({ "X-Agent-Id": agentId })
      : undefined;
    return request<{ task_id: string; status: string }>(
      `/skills/hub/install/cancel/${encodeURIComponent(taskId)}`,
      { method: "POST", headers },
    );
  },

  listPoolBuiltinSources: () =>
    request<BuiltinImportSpec[]>("/skills/pool/builtin-sources"),

  getPoolBuiltinNotice: async () => {
    const cacheKey = "/skills/pool/builtin-notice";
    const cached = getCached<BuiltinUpdateNotice>(cacheKey);
    if (cached) return cached;

    const data = await request<BuiltinUpdateNotice>(
      "/skills/pool/builtin-notice",
    );
    setCache(cacheKey, data);
    return data;
  },

  importSelectedPoolBuiltins: (payload: {
    imports: Array<{ skill_name: string; language: string }>;
    overwrite_conflicts?: boolean;
  }) =>
    request<{
      imported: string[];
      updated: string[];
      unchanged: string[];
      conflicts: Array<{
        skill_name: string;
        language?: string;
        status?: string;
        source_name?: string;
        source_version_text?: string;
        current_version_text?: string;
        current_source?: string;
        current_language?: string;
      }>;
    }>("/skills/pool/import-builtin", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updatePoolBuiltin: (skillName: string, language: string) =>
    request<Record<string, unknown>>(
      `/skills/pool/${encodeURIComponent(skillName)}/update-builtin`,
      {
        method: "POST",
        body: JSON.stringify({ language }),
      },
    ),

  deleteSkillPoolSkill: (skillName: string) =>
    request<{ deleted: boolean }>(
      `/skills/pool/${encodeURIComponent(skillName)}`,
      {
        method: "DELETE",
      },
    ),

  uploadWorkspaceSkillToPool: (payload: {
    workspace_id: string;
    skill_name: string;
    overwrite?: boolean;
    preview_only?: boolean;
  }) =>
    request<{ success: boolean; name: string }>("/skills/pool/upload", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  downloadSkillPoolSkill: (payload: {
    skill_name: string;
    targets: Array<{ workspace_id: string }>;
    all_workspaces?: boolean;
    overwrite?: boolean;
    preview_only?: boolean;
  }) =>
    request<{
      downloaded: Array<{
        workspace_id: string;
        workspace_name?: string;
        name: string;
      }>;
      conflicts?: Array<{
        reason?: string;
        skill_name?: string;
        workspace_id?: string;
        workspace_name?: string;
        suggested_name?: string;
        current_version_text?: string;
        source_version_text?: string;
      }>;
    }>("/skills/pool/download", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Pool downloads as a cancellable job: the endpoint above keeps its
  // blocking behaviour, this one returns a job the console can follow and
  // stop without holding a request open for the whole copy.
  startSkillPoolDownload: (payload: SkillPoolDownloadRequest) =>
    request<PoolDownloadJob>("/skills/pool/downloads", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getSkillPoolDownload: (jobId: string, options?: RequestOptions) =>
    request<PoolDownloadJob>(
      `/skills/pool/downloads/${encodeURIComponent(jobId)}`,
      options,
    ),

  cancelSkillPoolDownload: (jobId: string) =>
    request<PoolDownloadJob>(
      `/skills/pool/downloads/${encodeURIComponent(jobId)}`,
      { method: "DELETE" },
    ),

  updateSkillChannels: (
    skillName: string,
    channels: string[],
    agentId?: string,
  ) =>
    request<{ updated: boolean; channels: string[] }>(
      `/skills/${encodeURIComponent(skillName)}/channels`,
      {
        headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
        method: "PUT",
        body: JSON.stringify(channels),
      },
    ),

  updateSkillPreload: (skillName: string, preload: boolean, agentId?: string) =>
    request<{ updated: boolean; preload: boolean }>(
      `/skills/${encodeURIComponent(skillName)}/preload`,
      {
        headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
        method: "PUT",
        body: JSON.stringify({ preload }),
      },
    ),

  updateSkillTags: (skillName: string, tags: string[], agentId?: string) =>
    request<{ updated: boolean; tags: string[] }>(
      `/skills/${encodeURIComponent(skillName)}/tags`,
      {
        headers: agentId ? new Headers({ "X-Agent-Id": agentId }) : undefined,
        method: "PUT",
        body: JSON.stringify(tags),
      },
    ),

  updatePoolSkillTags: (skillName: string, tags: string[]) =>
    request<{ updated: boolean; tags: string[] }>(
      `/skills/pool/${encodeURIComponent(skillName)}/tags`,
      {
        method: "PUT",
        body: JSON.stringify(tags),
      },
    ),

  updatePoolSkillAutoSync: (
    skillName: string,
    payload: { enabled: boolean; targets: string[] | null },
  ) =>
    request<{
      updated: boolean;
      enabled: boolean;
      targets: string[] | null;
    }>(`/skills/pool/${encodeURIComponent(skillName)}/auto-sync`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  updatePoolSkillAutomation: (
    skillName: string,
    payload: SkillAutomationUpdate,
  ) =>
    request<SkillAutomationResponse>(
      `/skills/pool/${encodeURIComponent(skillName)}/automation`,
      {
        method: "PUT",
        body: JSON.stringify(payload),
      },
    ),

  streamOptimizeSkill: async function (
    content: string,
    onChunk: (text: string) => void,
    signal: AbortSignal,
    language: string = "en",
  ): Promise<void> {
    const apiUrl = getStreamApiUrl();

    const response = await fetch(`${apiUrl}/skills/ai/optimize/stream`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ content, language }),
      signal,
    });

    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }

    const reader = response.body?.getReader();
    if (!reader) {
      throw new Error("No reader available");
    }

    const decoder = new TextDecoder();
    let buffer = "";

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");

        for (let i = 0; i < lines.length - 1; i++) {
          const line = lines[i].trim();
          if (line.startsWith("data: ")) {
            const data = line.slice(6);
            try {
              const parsed = JSON.parse(data);
              if (parsed.text) {
                onChunk(parsed.text);
              } else if (parsed.error) {
                throw new Error(parsed.error);
              } else if (parsed.done) {
                return;
              }
            } catch {
              // Ignore malformed chunks.
            }
          }
        }

        buffer = lines[lines.length - 1];
      }
    } finally {
      reader.releaseLock();
    }
  },

  uploadSkill: (
    file: File,
    options?: {
      enable?: boolean;
      target_name?: string;
      rename_map?: Record<string, string>;
    },
    agentId?: string,
  ) =>
    _uploadZip("/skills/upload", file, options, agentId) as Promise<{
      imported: string[];
      count: number;
      enabled: boolean;
      conflicts?: Array<{
        reason: string;
        skill_name: string;
        suggested_name: string;
      }>;
    }>,

  uploadSkillPoolZip: (
    file: File,
    options?: {
      target_name?: string;
      rename_map?: Record<string, string>;
    },
  ) =>
    _uploadZip("/skills/pool/upload-zip", file, options) as Promise<{
      imported: string[];
      count: number;
      conflicts?: Array<{
        reason: string;
        skill_name: string;
        suggested_name: string;
      }>;
    }>,
};
