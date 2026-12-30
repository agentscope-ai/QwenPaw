import type {
  InspirationExampleListResponse,
  InspirationExampleOpenProgress,
  InspirationExampleOpenResponse,
  ProjectCreateRequest,
  ProjectCreateResponse,
  ProjectListResponse,
  ProjectPatchRequest,
  ProjectPatchResponse,
  ProjectServerSyncStatus,
  ProjectSnapshotEnvelope,
  ProjectSnapshotPollResult,
  R2VReferenceOrderResponse,
  SubtitleStyle,
  SubtitleStyleUpdateRequest,
} from "@/contracts/creator";
import {
  CreatorHttpError,
  creatorFetch,
  creatorRequest,
  invalidateCreatorListReads,
  jsonBody,
  newClientId,
} from "./client";
import { sha256Bytes } from "@/lib/sha256";
import i18n from "@/i18n";

function syncStatus(
  value: unknown,
  fallback: ProjectServerSyncStatus,
): ProjectServerSyncStatus {
  return value === "healthy" || value === "degraded" || value === "invalid"
    ? value
    : fallback;
}

function optionalGeneration(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isInteger(parsed) && parsed >= 0 ? parsed : null;
}

async function responseObject(
  response: Response,
): Promise<Record<string, unknown>> {
  try {
    const value = (await response.json()) as unknown;
    return value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

/**
 * Read the canonical Project snapshot.  304 is a successful protocol result,
 * not an HTTP error, so it is intentionally handled outside creatorRequest.
 */
export async function getProjectSnapshot(
  projectId: string,
  etag?: string | null,
): Promise<ProjectSnapshotPollResult> {
  const headers = new Headers();
  if (etag) headers.set("If-None-Match", etag);
  const response = await creatorFetch(
    `/projects/${encodeURIComponent(projectId)}/project`,
    { headers },
    { timeoutMs: 30_000 },
  );
  const responseEtag = response.headers?.get("ETag") ?? null;
  const responseGeneration = optionalGeneration(
    response.headers?.get("X-Project-Generation"),
  );
  const responseSyncStatus = syncStatus(
    response.headers?.get("X-Project-Sync-Status"),
    "healthy",
  );

  if (response.status === 304) {
    return {
      kind: "not_modified",
      etag: responseEtag ?? etag ?? null,
      generation: responseGeneration,
      syncStatus: responseSyncStatus,
    };
  }

  const body = await responseObject(response);
  if (!response.ok) {
    if (body.code === "PROJECT_INVALID") {
      return {
        kind: "invalid",
        code: "PROJECT_INVALID",
        syncStatus: "invalid",
        lastGoodGeneration: optionalGeneration(
          body.lastGoodGeneration ?? body.last_good_generation,
        ),
        message:
          typeof body.message === "string"
            ? body.message
            : i18n.t("api.projectValidationFailed"),
      };
    }
    throw new CreatorHttpError(response.status, {
      code: typeof body.code === "string" ? body.code : undefined,
      message:
        typeof body.message === "string" ? body.message : response.statusText,
      retryable:
        typeof body.retryable === "boolean" ? body.retryable : undefined,
      details:
        body.details &&
        typeof body.details === "object" &&
        !Array.isArray(body.details)
          ? (body.details as Record<string, unknown>)
          : undefined,
    });
  }

  const generation = optionalGeneration(body.generation);
  const bodyProjectId = body.projectId ?? body.project_id;
  const project = body.project;
  const resultEtag =
    responseEtag ?? (typeof body.etag === "string" ? body.etag : null);
  if (
    bodyProjectId !== projectId ||
    generation === null ||
    !resultEtag ||
    !project ||
    typeof project !== "object" ||
    Array.isArray(project)
  ) {
    throw new Error("Project snapshot response is malformed");
  }
  const documentProjectId = (project as Record<string, unknown>).project_id;
  if (
    typeof documentProjectId === "string" &&
    documentProjectId !== projectId
  ) {
    throw new Error(
      `Project snapshot mismatch: expected ${projectId}, received ${documentProjectId}`,
    );
  }

  return {
    kind: "updated",
    projectId,
    generation,
    etag: resultEtag,
    syncStatus: syncStatus(
      body.syncStatus ?? body.sync_status,
      responseSyncStatus,
    ),
    builtinExample: body.builtinExample === true,
    project: project as ProjectSnapshotEnvelope["project"],
  };
}

export function listProjects(
  limit = 100,
  offset = 0,
  sortBy: "updated_at" | "created_at" | "name" = "updated_at",
  sortOrder: "asc" | "desc" = "desc",
): Promise<ProjectListResponse> {
  return creatorRequest(
    `/projects?limit=${limit}&offset=${offset}&sort_by=${sortBy}&sort_order=${sortOrder}`,
  );
}

function projectAdded<T>(result: T): T {
  invalidateCreatorListReads("/projects");
  return result;
}

export function createProject(
  request: ProjectCreateRequest,
): Promise<ProjectCreateResponse> {
  return creatorRequest<ProjectCreateResponse>("/projects", {
    method: "POST",
    headers: { "Idempotency-Key": request.clientRequestId },
    body: jsonBody(request),
  }).then(projectAdded);
}

export function deleteProject(
  projectId: string,
  cascade = true,
): Promise<void> {
  const params = cascade ? "" : "?cascade=false";
  return creatorRequest(`/projects/${encodeURIComponent(projectId)}${params}`, {
    method: "DELETE",
    headers: { "Idempotency-Key": newClientId("delete-project") },
  });
}

export function copyProject(
  projectId: string,
  clientRequestId = newClientId("copy-project"),
): Promise<{ projectId: string }> {
  return creatorRequest<{ projectId: string }>(
    `/projects/${encodeURIComponent(projectId)}/copy`,
    { method: "POST", headers: { "Idempotency-Key": clientRequestId } },
  ).then(projectAdded);
}

export interface RecreateSourceFile {
  name: string;
  mediaKind: string;
  assetId: string;
  versionId: string;
}

export interface RecreateParams {
  projectId: string;
  name: string;
  description: string;
  scenario: string;
  contentType: string | null;
  resolution: string;
  aspectRatio: string;
  sourceUrls: string[];
  templateId: string | null;
  sourceFiles: RecreateSourceFile[];
}

export function getRecreateParams(projectId: string): Promise<RecreateParams> {
  return creatorRequest(
    `/projects/${encodeURIComponent(projectId)}/recreate-params`,
  );
}

/** OSS-hosted inspiration examples shown under the home composer. */
export function listInspirationExamples(): Promise<InspirationExampleListResponse> {
  return creatorRequest("/examples");
}

/** Download (if needed) a hosted example and return its project id. */
export function openInspirationExample(
  exampleId: string,
): Promise<InspirationExampleOpenResponse> {
  return creatorRequest(
    `/examples/${encodeURIComponent(exampleId)}/open`,
    { method: "POST" },
    // First open downloads the archive from OSS (tens of MB), so this call
    // gets a much longer budget than regular API requests.
    { timeoutMs: 300_000 },
  );
}

/** Polled archive download progress for one example (while open runs). */
export function getInspirationExampleOpenProgress(
  exampleId: string,
): Promise<InspirationExampleOpenProgress> {
  return creatorRequest(
    `/examples/${encodeURIComponent(exampleId)}/open-progress`,
  );
}

function sortJson(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortJson);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([key, child]) => [key, sortJson(child)]),
    );
  }
  return value;
}

async function sha256(value: string): Promise<string> {
  const bytes = new TextEncoder().encode(value);
  // `crypto.subtle` only exists in secure contexts (HTTPS / localhost); an
  // HTTP LAN deployment must fall back to the pure-JS digest or every CAS
  // edit dies with "Cannot read properties of undefined (reading 'digest')".
  const subtle = globalThis.crypto?.subtle;
  const digest = subtle
    ? new Uint8Array(await subtle.digest("SHA-256", bytes))
    : sha256Bytes(bytes);
  return `sha256:${Array.from(digest)
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("")}`;
}

/** Match backend services.project_files.json_pointer.hash_json_value. */
export function hashProjectValue(
  value: unknown,
  missing = false,
): Promise<string> {
  return sha256(missing ? "MISSING" : JSON.stringify(sortJson(value)));
}

export function patchProject(
  projectId: string,
  request: ProjectPatchRequest,
): Promise<ProjectPatchResponse> {
  return creatorRequest(`/projects/${encodeURIComponent(projectId)}/project`, {
    method: "PATCH",
    headers: { "Idempotency-Key": request.clientCommandId },
    body: jsonBody(request),
  });
}

/** Authoritative [Image N] reference order for one r2v Element. */
export function getR2VReferenceOrder(
  projectId: string,
  elementId: string,
  stage: "video" | "storyboard" = "video",
): Promise<R2VReferenceOrderResponse> {
  return creatorRequest(
    `/projects/${encodeURIComponent(projectId)}/elements/${encodeURIComponent(
      elementId,
    )}/r2v-references${stage === "storyboard" ? "?stage=storyboard" : ""}`,
  );
}

export interface SubtitleToggleResult {
  ok: boolean;
  generation: number;
  toggled: number;
  enabled: boolean;
}

/** Batch enable or disable all subtitle overlay elements. */
export function toggleSubtitles(
  projectId: string,
  enabled: boolean,
): Promise<SubtitleToggleResult> {
  return creatorRequest(
    `/projects/${encodeURIComponent(projectId)}/subtitles/toggle`,
    {
      method: "PATCH",
      body: jsonBody({ enabled }),
    },
  );
}

export interface SubtitleStyleUpdateResult {
  ok: boolean;
  generation: number;
  subtitleTemplate: string | null;
  subtitleStyle: SubtitleStyle | null;
  /**
   * The canonical style sentence the renderer drew from ("" = smart
   * recommend).  Show this text rather than keeping a second copy of the
   * wording in the frontend: it is what the burned-in captions look like.
   */
  styleLine: string;
  syncedPrompts: number;
  redrawnDocuments: number;
  /**
   * Captions whose look belongs to an independent design (a 花字 blueprint, a
   * free-form document or authored css): the route refuses to promise a pack
   * it cannot render there, so the UI has to say that instead of reporting a
   * silent success.
   */
  skippedNonTemplate: number;
}

/**
 * Switch the subtitle style pack and keep every layer of it in step.
 *
 * Only keys that are actually set are sent, so an untouched control cannot
 * silently reset the project.
 */
export function setSubtitleStyle(
  projectId: string,
  request: SubtitleStyleUpdateRequest,
): Promise<SubtitleStyleUpdateResult> {
  const body: Record<string, unknown> = {};
  if ("subtitleTemplate" in request) {
    body.subtitleTemplate = request.subtitleTemplate ?? null;
  }
  if ("subtitleStyle" in request) {
    body.subtitleStyle = request.subtitleStyle ?? null;
  }
  if (request.animation) body.animation = request.animation;
  if (request.elementIds) body.elementIds = request.elementIds;
  if (request.syncPrompts !== undefined) {
    body.syncPrompts = request.syncPrompts;
  }
  return creatorRequest(
    `/projects/${encodeURIComponent(projectId)}/subtitles/style`,
    {
      method: "PATCH",
      body: jsonBody(body),
    },
  );
}
