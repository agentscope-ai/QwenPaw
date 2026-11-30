import { request, type RequestOptions } from "../request";
import {
  withAgentRequestContext,
  type AgentRequestContext,
} from "./agentRequestContext";

export type PersonalLibrarySourceKind = "uploaded" | "generated" | "unknown";
export type PersonalLibraryFileType =
  | "pdf"
  | "word"
  | "presentation"
  | "spreadsheet"
  | "text"
  | "other";

export interface PersonalLibraryDocument {
  id: string;
  relative_path: string;
  name: string;
  media_type: string;
  size: number;
  sha256: string;
  created_at: string;
  updated_at: string;
  source_kind?: PersonalLibrarySourceKind;
  source_agent_key?: string | null;
  source_conversation_id?: string | null;
  version_id?: string | null;
  folder_id?: string | null;
}

export interface PersonalKnowledgeFolder {
  id: string;
  parent_id: string | null;
  name: string;
  created_at: string;
  updated_at: string;
}

export interface PersonalLibraryFolderScope {
  folderId?: string;
  rootOnly?: boolean;
}

export interface PersonalLibraryDocumentContent
  extends PersonalLibraryDocument {
  content: string;
  offset: number;
  next_offset: number | null;
  truncated: boolean;
}

export interface PersonalLibraryVersion {
  id: string;
  document_id: string;
  name: string;
  media_type: string;
  size: number;
  created_at: string;
  current: boolean;
}

export interface PersonalLibraryDeleteResult {
  deleted: true;
  cleanup_pending: boolean;
}

export interface PersonalLibraryIndexStatus {
  document_id: string;
  status:
    | "pending"
    | "ready"
    | "partial"
    | "empty"
    | "unsupported"
    | "too_large"
    | "failed"
    | "missing"
    | "unavailable";
  indexed_characters: number;
  updated_at: string | null;
}

function libraryRequestOptions(
  options?: RequestOptions,
  context?: AgentRequestContext,
): RequestOptions {
  if (!context?.agentId) return { ...options, includeAgentContext: false };
  return withAgentRequestContext(options, context) ?? {};
}

const folderPath = "/personal-knowledge-folders";

export const personalKnowledgeFoldersApi = {
  list: (signal?: AbortSignal) =>
    request<{ items: PersonalKnowledgeFolder[] }>(
      folderPath,
      libraryRequestOptions({ signal }),
    ),
  create: (name: string, parentId: string | null) =>
    request<PersonalKnowledgeFolder>(
      folderPath,
      libraryRequestOptions({
        method: "POST",
        body: JSON.stringify({ name, parent_id: parentId }),
      }),
    ),
  update: (id: string, changes: { name?: string; parent_id?: string | null }) =>
    request<PersonalKnowledgeFolder>(
      `${folderPath}/${encodeURIComponent(id)}`,
      libraryRequestOptions({ method: "PATCH", body: JSON.stringify(changes) }),
    ),
  moveDocument: (id: string, folderId: string | null) =>
    request<{ id: string; folder_id: string | null }>(
      `${folderPath}/documents/${encodeURIComponent(id)}`,
      libraryRequestOptions({
        method: "PUT",
        body: JSON.stringify({ folder_id: folderId }),
      }),
    ),
};

export const personalLibraryApi = {
  versions: (id: string, context?: AgentRequestContext, signal?: AbortSignal) =>
    request<PersonalLibraryVersion[]>(
      `/console/personal-library/documents/${encodeURIComponent(id)}/versions`,
      libraryRequestOptions({ signal }, context),
    ),
  indexStatus: (context?: AgentRequestContext, signal?: AbortSignal) =>
    request<PersonalLibraryIndexStatus[]>(
      "/console/personal-library/index",
      libraryRequestOptions(signal ? { signal } : undefined, context),
    ),
  rebuildIndex: (
    documentIds: string[],
    context?: AgentRequestContext,
    signal?: AbortSignal,
  ) =>
    request<PersonalLibraryIndexStatus[]>(
      "/console/personal-library/index/rebuild",
      {
        ...libraryRequestOptions(undefined, context),
        method: "POST",
        signal,
        timeout: 120_000,
        body: JSON.stringify({ document_ids: documentIds }),
      },
    ),
  listPage: (
    query: string,
    offset: number,
    limit: number,
    context?: AgentRequestContext,
    signal?: AbortSignal,
    sourceKind?: PersonalLibrarySourceKind,
    folder?: PersonalLibraryFolderScope,
    fileType?: PersonalLibraryFileType,
  ) =>
    request<{ items: PersonalLibraryDocument[]; total: number }>(
      `/console/personal-library/documents/page?${new URLSearchParams({
        query,
        offset: String(offset),
        limit: String(limit),
        ...(sourceKind ? { source_kind: sourceKind } : {}),
        ...(fileType ? { file_type: fileType } : {}),
        ...(folder?.folderId ? { folder_id: folder.folderId } : {}),
        ...(folder?.rootOnly ? { root_only: "true" } : {}),
      })}`,
      libraryRequestOptions({ signal }, context),
    ),
  move: (
    document: PersonalLibraryDocument,
    destinationPath: string,
    context?: AgentRequestContext,
  ) =>
    request<PersonalLibraryDocument>(
      `/console/personal-library/documents/${encodeURIComponent(document.id)}`,
      libraryRequestOptions(
        {
          method: "PATCH",
          body: JSON.stringify({
            destination_path: destinationPath,
            expected_updated_at: document.updated_at,
          }),
        },
        context,
      ),
    ),
  remove: (document: PersonalLibraryDocument, context?: AgentRequestContext) =>
    request<PersonalLibraryDeleteResult | void>(
      `/console/personal-library/documents/${encodeURIComponent(
        document.id,
      )}?${new URLSearchParams({ expected_updated_at: document.updated_at })}`,
      libraryRequestOptions({ method: "DELETE" }, context),
    ),
  downloadUrl: (id: string) =>
    `/api/console/personal-library/documents/${encodeURIComponent(
      id,
    )}/download`,
  metadata: (id: string) =>
    request<PersonalLibraryDocument>(
      `/console/personal-library/documents/${encodeURIComponent(id)}`,
      libraryRequestOptions(),
    ),
  list: (path = "", context?: AgentRequestContext) => {
    const url = `/console/personal-library/documents?path=${encodeURIComponent(
      path,
    )}`;
    return request<PersonalLibraryDocument[]>(
      url,
      libraryRequestOptions(undefined, context),
    );
  },
  upload: (file: File, context?: AgentRequestContext, folderId?: string) => {
    const formData = new FormData();
    formData.append("file", file);
    if (folderId) formData.append("folder_id", folderId);
    return request<PersonalLibraryDocument>(
      "/console/personal-library/documents/upload",
      libraryRequestOptions({ method: "POST", body: formData }, context),
    );
  },
  readText: (
    id: string,
    offset = 0,
    limit = 65_536,
    context?: AgentRequestContext,
  ) =>
    request<PersonalLibraryDocumentContent>(
      `/console/personal-library/documents/${encodeURIComponent(
        id,
      )}/text?offset=${offset}&limit=${limit}`,
      libraryRequestOptions(undefined, context),
    ),
  copyAttachment: (
    input: {
      attachmentId: string;
      destinationPath: string;
      overwrite?: boolean;
    },
    context?: AgentRequestContext,
  ) =>
    request<PersonalLibraryDocument>(
      "/console/personal-library/imports/attachment",
      {
        ...withAgentRequestContext(undefined, context),
        method: "POST",
        body: JSON.stringify({
          attachment_id: input.attachmentId,
          destination_path: input.destinationPath,
          overwrite: input.overwrite ?? false,
        }),
      },
    ),
  copyRuntimeFile: (
    input: {
      sourcePath: string;
      destinationPath: string;
      overwrite?: boolean;
    },
    context?: AgentRequestContext,
  ) =>
    request<PersonalLibraryDocument>(
      "/console/personal-library/imports/runtime-file",
      {
        ...withAgentRequestContext(undefined, context),
        method: "POST",
        body: JSON.stringify({
          source_path: input.sourcePath,
          destination_path: input.destinationPath,
          overwrite: input.overwrite ?? false,
        }),
      },
    ),
  copyArtifact: (
    input: {
      sourcePath: string;
      destinationPath: string;
      overwrite?: boolean;
    },
    context?: AgentRequestContext,
  ) =>
    request<PersonalLibraryDocument>(
      "/console/personal-library/imports/artifact",
      {
        ...withAgentRequestContext(undefined, context),
        method: "POST",
        body: JSON.stringify({
          source_path: input.sourcePath,
          destination_path: input.destinationPath,
          overwrite: input.overwrite ?? false,
        }),
      },
    ),
};
