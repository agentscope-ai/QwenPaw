import { request, type RequestOptions } from "../request";

const globalScope = { includeAgentContext: false };
const enterprise = "/enterprise-knowledge";
const sharing = "/knowledge-sharing";

export type EnterpriseRole = "member" | "manager";
export type EnterpriseDocumentStatus = "draft" | "published" | "withdrawn";

export interface EnterpriseMembership {
  role: EnterpriseRole | null;
  can_bootstrap: boolean;
  can_delete_members?: boolean;
  can_manage_group_membership?: boolean;
}

export interface EnterpriseMember {
  user_id: string;
  username?: string;
  display_name?: string | null;
  role: EnterpriseRole;
  enabled: boolean;
  created_at?: string;
  updated_at?: string;
  state_version?: string;
  direct_grant?: boolean;
  source_groups?: { id: string; name: string }[];
  effective_role?: EnterpriseRole | null;
  paused?: boolean;
  status?: "active" | "paused" | "inactive_account" | "no_source";
  can_restore?: boolean;
  can_delete?: boolean;
}

export interface EnterpriseMemberAssignment {
  mode: "add" | "edit" | "restore";
  expected_version?: string;
}

export interface EnterpriseGroupGrant {
  group_id: string;
  name: string;
  member_count: number;
  role: "member";
  state_version: string;
}

export interface EnterpriseGroupGrantList {
  items: EnterpriseGroupGrant[];
  can_manage: boolean;
}

export interface EnterpriseDocument {
  id: string;
  name: string;
  media_type: string;
  size: number;
  status: EnterpriseDocumentStatus;
  current_version_id: string;
  version_id?: string;
  pending_version_id?: string | null;
  created_at: string;
  updated_at: string;
  submitted_by_me: boolean;
  space_id?: string;
  folder_id?: string | null;
  source_kind?: string;
  source_type?: string;
  version_status?: string;
  index_status?: string;
  version_name?: string;
  updated_by_display_name?: string | null;
  submitted_by_display_name?: string | null;
  permission_source?: string;
  can_reference?: boolean;
  can_download?: boolean;
  can_export?: boolean;
  can_reshare?: boolean;
  can_edit?: boolean;
  can_publish?: boolean;
}

export type KnowledgeSpaceVisibility = "enterprise" | "restricted";
export type KnowledgeSpaceRole =
  | "manager"
  | "editor"
  | "contributor"
  | "viewer";
export type KnowledgePrincipalType = "user" | "group";

export interface KnowledgePolicy {
  allow_reference: boolean;
  allow_download: boolean;
  allow_export: boolean;
  allow_reshare: boolean;
}

export interface KnowledgeSpace extends KnowledgePolicy {
  id: string;
  name: string;
  description?: string | null;
  visibility: KnowledgeSpaceVisibility;
  owner_user_id: string;
  owner_display_name?: string | null;
  updated_at: string;
  role: KnowledgeSpaceRole | null;
  can_manage: boolean;
  can_upload: boolean;
  document_count: number;
  allow_access_request?: boolean;
  can_request?: boolean;
}

export interface KnowledgeFolder extends KnowledgePolicy {
  id: string;
  name: string;
  parent_id: string | null;
  restricted: boolean;
  can_manage: boolean;
  can_upload: boolean;
}

export interface KnowledgePrincipalGrant {
  principal_type: KnowledgePrincipalType;
  principal_id: string;
  role: KnowledgeSpaceRole;
  display_name?: string | null;
  username?: string | null;
  name?: string | null;
}

export interface KnowledgeGroup {
  id: string;
  name: string;
  created_by?: string;
  created_by_display_name?: string | null;
  member_count?: number;
  created_at?: string;
  updated_at?: string;
}

export interface KnowledgeGroupList {
  items: KnowledgeGroup[];
  can_manage: boolean;
  can_delete: boolean;
}

export interface KnowledgeGroupMember {
  user_id: string;
  display_name?: string | null;
}

export type KnowledgeCreationMode = "all_members" | "selected";

export type KnowledgeCreator = Omit<KnowledgePrincipalGrant, "role">;

export interface KnowledgeAccessRequest {
  id: string;
  requester_user_id: string;
  display_name?: string | null;
  reason?: string | null;
  status: "pending" | "approved" | "rejected";
  created_at?: string;
}

export interface KnowledgeMoveTarget {
  kind: "document" | "folder";
  id: string;
  space_id: string;
  folder_id: string | null;
}

export interface KnowledgeMoveImpact {
  revision: string;
  expansion: boolean;
  impact: { action: string; added: number; removed: number }[];
}

export interface KnowledgeDocumentVersion {
  id: string;
  name: string;
  created_at: string;
  current: boolean;
  pending: boolean;
  status?: string;
  version_status?: string;
  published_at?: string | null;
  revoked_at?: string | null;
  published_by_display_name?: string | null;
  created_by_display_name?: string | null;
}

export interface ReceivedKnowledge {
  id: string;
  document_id: string;
  name: string;
  media_type: string;
  allow_download: boolean;
  shared_by?: string | null;
  shared_at?: string;
  created_at?: string;
  size?: number;
  source_kind?: string;
  index_status?: string;
  source_agent_key?: string | null;
}

export interface KnowledgeGrant {
  recipient_user_id: string;
  username?: string;
  display_name?: string | null;
  version_id: string;
  allow_download: boolean;
  revoked_at: string | null;
}

export interface KnowledgeUserCandidate {
  user_id: string;
  username: string;
  display_name: string | null;
}

export interface KnowledgeTextPage {
  content: string;
  next_offset?: number | null;
  truncated?: boolean;
}

const enterpriseDocument = (id: string) =>
  `${enterprise}/documents/${encodeURIComponent(id)}`;
const sharedDocument = (id: string) =>
  `${sharing}/documents/${encodeURIComponent(id)}`;
const sharedVersion = (id: string) =>
  `${sharing}/versions/${encodeURIComponent(id)}`;

function scoped<T>(path: string, options?: RequestOptions) {
  return request<T>(path, { ...options, ...globalScope });
}

function uploadEnterpriseDocument(path: string, file: File) {
  const data = new FormData();
  data.append("file", file);
  return scoped<EnterpriseDocument>(path, {
    method: "POST",
    body: data,
    timeout: 120_000,
  });
}

const spaceEndpoint = "/knowledge-spaces";
const spacePath = (spaceId: string) =>
  `${spaceEndpoint}/${encodeURIComponent(spaceId)}`;
const folderPath = (spaceId: string, folderId: string) =>
  `${spacePath(spaceId)}/folders/${encodeURIComponent(folderId)}`;
const membersPath = (spaceId: string, folderId: string | null) =>
  `${folderId ? folderPath(spaceId, folderId) : spacePath(spaceId)}/members`;

type NewSpace = {
  name: string;
  description?: string;
  visibility: KnowledgeSpaceVisibility;
  approve_expansion?: boolean;
  allow_access_request?: boolean;
} & Partial<KnowledgePolicy>;

type NewFolder = {
  name: string;
  parent_id?: string | null;
  restricted?: boolean;
  approve_expansion?: boolean;
} & Partial<KnowledgePolicy>;

export const knowledgeSpacesApi = {
  list: (signal?: AbortSignal) =>
    scoped<{
      items: KnowledgeSpace[];
      can_create: boolean;
      can_open_enterprise: boolean;
      can_manage_groups: boolean;
    }>(spaceEndpoint, { signal }),
  space: (spaceId: string, signal?: AbortSignal) =>
    scoped<KnowledgeSpace>(spacePath(spaceId), { signal }),
  create: (body: NewSpace) =>
    scoped<KnowledgeSpace>(spaceEndpoint, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  update: (spaceId: string, body: Partial<NewSpace>) =>
    scoped<KnowledgeSpace>(spacePath(spaceId), {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  folders: (spaceId: string, signal?: AbortSignal) =>
    scoped<{ items: KnowledgeFolder[] }>(`${spacePath(spaceId)}/folders`, {
      signal,
    }),
  createFolder: (spaceId: string, body: NewFolder) =>
    scoped<KnowledgeFolder>(`${spacePath(spaceId)}/folders`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateFolder: (spaceId: string, folderId: string, body: Partial<NewFolder>) =>
    scoped<KnowledgeFolder>(folderPath(spaceId, folderId), {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  members: (spaceId: string, folderId: string | null, signal?: AbortSignal) =>
    scoped<{ items: KnowledgePrincipalGrant[] }>(
      membersPath(spaceId, folderId),
      {
        signal,
      },
    ),
  candidates: (spaceId: string, query: string, signal: AbortSignal) =>
    scoped<{ items: { id: string; display_name: string | null }[] }>(
      `${spacePath(spaceId)}/member-candidates?${new URLSearchParams({
        query,
      })}`,
      { signal },
    ),
  grant: (
    spaceId: string,
    folderId: string | null,
    principalType: KnowledgePrincipalType,
    principalId: string,
    role: KnowledgeSpaceRole,
  ) =>
    scoped<void>(membersPath(spaceId, folderId), {
      method: "PUT",
      body: JSON.stringify({
        principal_type: principalType,
        principal_id: principalId,
        role,
      }),
    }),
  revoke: (
    spaceId: string,
    folderId: string | null,
    principalType: KnowledgePrincipalType,
    principalId: string,
  ) =>
    scoped<void>(
      `${membersPath(spaceId, folderId)}/${principalType}/${encodeURIComponent(
        principalId,
      )}`,
      { method: "DELETE" },
    ),
  groups: (signal?: AbortSignal) =>
    scoped<KnowledgeGroupList>(`${spaceEndpoint}/groups`, { signal }),
  group: (id: string, signal?: AbortSignal) =>
    scoped<KnowledgeGroup>(
      `${spaceEndpoint}/groups/${encodeURIComponent(id)}`,
      {
        signal,
      },
    ),
  createGroup: (name: string) =>
    scoped<KnowledgeGroup>(`${spaceEndpoint}/groups`, {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  updateGroup: (id: string, name: string) =>
    scoped<KnowledgeGroup>(
      `${spaceEndpoint}/groups/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ name }),
      },
    ),
  deleteGroup: (id: string) =>
    scoped<void>(`${spaceEndpoint}/groups/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  orphaned: (signal?: AbortSignal) =>
    scoped<{ items: { id: string; name: string }[] }>(
      `${spaceEndpoint}/orphaned`,
      { signal },
    ),
  recoverManager: (spaceId: string, userId: string, reason: string) =>
    scoped<void>(`${spacePath(spaceId)}/recover-manager`, {
      method: "POST",
      body: JSON.stringify({
        successor_user_id: userId,
        reason,
        confirmed: true,
      }),
    }),
  groupMembers: (id: string, signal?: AbortSignal) =>
    scoped<{ items: KnowledgeGroupMember[] }>(
      `${spaceEndpoint}/groups/${encodeURIComponent(id)}/members`,
      { signal },
    ),
  groupCandidates: (id: string, query: string, signal: AbortSignal) =>
    scoped<KnowledgeUserCandidate[]>(
      `${spaceEndpoint}/groups/${encodeURIComponent(
        id,
      )}/candidates?${new URLSearchParams({ query })}`,
      { signal },
    ),
  setGroupMember: (group: string, user: string, enabled: boolean) =>
    scoped<void>(
      `${spaceEndpoint}/groups/${encodeURIComponent(
        group,
      )}/members/${encodeURIComponent(user)}`,
      {
        method: enabled ? "PUT" : "DELETE",
      },
    ),
  creationPolicy: (signal?: AbortSignal) =>
    scoped<{ creation_mode: KnowledgeCreationMode; items: KnowledgeCreator[] }>(
      `${spaceEndpoint}/creators`,
      { signal },
    ),
  setCreationMode: (mode: KnowledgeCreationMode) =>
    scoped<void>(`${spaceEndpoint}/creators`, {
      method: "PUT",
      body: JSON.stringify({ creation_mode: mode }),
    }),
  setCreator: (type: KnowledgePrincipalType, id: string, enabled: boolean) =>
    scoped<void>(`${spaceEndpoint}/creators/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify({ principal_type: type, enabled }),
    }),
  submitAccess: (spaceId: string, reason: string) =>
    scoped<{ id: string; status: string }>(
      `${spacePath(spaceId)}/access-requests`,
      {
        method: "POST",
        body: JSON.stringify({ reason }),
      },
    ),
  accessRequests: (spaceId: string, signal?: AbortSignal) =>
    scoped<{ items: KnowledgeAccessRequest[] }>(
      `${spacePath(spaceId)}/access-requests`,
      { signal },
    ),
  decideAccess: (
    spaceId: string,
    id: string,
    approved: boolean,
    role: "viewer" | "contributor",
  ) =>
    scoped<void>(
      `${spacePath(spaceId)}/access-requests/${encodeURIComponent(
        id,
      )}/decision`,
      {
        method: "POST",
        body: JSON.stringify({ approved, ...(approved ? { role } : {}) }),
      },
    ),
  previewMove: (target: KnowledgeMoveTarget, signal?: AbortSignal) =>
    scoped<KnowledgeMoveImpact>(`${spaceEndpoint}/move/preview`, {
      method: "POST",
      body: JSON.stringify(target),
      signal,
    }),
  move: (
    target: KnowledgeMoveTarget,
    revision: string,
    approveExpansion: boolean,
  ) =>
    scoped<void>(`${spaceEndpoint}/move`, {
      method: "POST",
      body: JSON.stringify({
        ...target,
        revision,
        approve_expansion: approveExpansion,
      }),
    }),
};

function enterpriseTarget(spaceId: string, folderId: string | null) {
  const params = new URLSearchParams({ space_id: spaceId });
  if (folderId) params.set("folder_id", folderId);
  return params;
}

export const enterpriseKnowledgeApi = {
  membership: (signal?: AbortSignal) =>
    scoped<EnterpriseMembership>(`${enterprise}/membership`, { signal }),
  bootstrap: () =>
    scoped<EnterpriseMembership>(`${enterprise}/bootstrap`, { method: "POST" }),
  members: (signal?: AbortSignal) =>
    scoped<EnterpriseMember[]>(`${enterprise}/members`, { signal }),
  member: (
    id: string,
    role: EnterpriseRole,
    assignment: EnterpriseMemberAssignment,
  ) =>
    scoped<EnterpriseMember>(
      `${enterprise}/members/${encodeURIComponent(id)}`,
      { method: "PUT", body: JSON.stringify({ role, ...assignment }) },
    ),
  removeMember: (id: string) =>
    scoped<void>(`${enterprise}/members/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  deleteMember: (id: string) =>
    scoped<void>(`${enterprise}/members/${encodeURIComponent(id)}/record`, {
      method: "DELETE",
    }),
  groupGrants: (signal?: AbortSignal) =>
    scoped<EnterpriseGroupGrantList>(`${enterprise}/group-grants`, { signal }),
  grantGroup: (id: string) =>
    scoped<EnterpriseGroupGrant>(
      `${enterprise}/group-grants/${encodeURIComponent(id)}`,
      {
        method: "PUT",
        body: JSON.stringify({}),
      },
    ),
  revokeGroup: (id: string, expectedVersion: string) =>
    scoped<void>(
      `${enterprise}/group-grants/${encodeURIComponent(
        id,
      )}?${new URLSearchParams({ expected_version: expectedVersion })}`,
      {
        method: "DELETE",
      },
    ),
  list: (query: string, offset: number, limit: number, signal?: AbortSignal) =>
    scoped<{ items: EnterpriseDocument[]; total: number }>(
      `${enterprise}/documents?${new URLSearchParams({
        query,
        offset: String(offset),
        limit: String(limit),
      })}`,
      { signal },
    ),
  upload: (file: File) =>
    uploadEnterpriseDocument(`${enterprise}/documents`, file),
  listInFolder: (
    spaceId: string,
    folderId: string | null,
    query: string,
    offset: number,
    limit: number,
    signal?: AbortSignal,
  ) => {
    const params = enterpriseTarget(spaceId, folderId);
    params.set("query", query);
    params.set("offset", String(offset));
    params.set("limit", String(limit));
    return scoped<{ items: EnterpriseDocument[]; total: number }>(
      `${enterprise}/documents?${params}`,
      { signal },
    );
  },
  document: (id: string, versionId: string | null, signal?: AbortSignal) =>
    scoped<EnterpriseDocument>(
      versionId
        ? `${enterpriseDocument(id)}?${new URLSearchParams({
            version_id: versionId,
          })}`
        : enterpriseDocument(id),
      { signal },
    ),
  versions: (id: string, signal?: AbortSignal) =>
    scoped<KnowledgeDocumentVersion[]>(`${enterpriseDocument(id)}/versions`, {
      signal,
    }),
  uploadTo: (spaceId: string, folderId: string | null, file: File) =>
    uploadEnterpriseDocument(
      `${enterprise}/documents?${enterpriseTarget(spaceId, folderId)}`,
      file,
    ),
  uploadVersion: (id: string, file: File) =>
    uploadEnterpriseDocument(`${enterpriseDocument(id)}/versions`, file),
  publish: (id: string, versionId: string) =>
    scoped<EnterpriseDocument>(
      `${enterpriseDocument(id)}/publish?${new URLSearchParams({
        version_id: versionId,
      })}`,
      { method: "POST" },
    ),
  withdraw: (id: string) =>
    scoped<EnterpriseDocument>(`${enterpriseDocument(id)}/withdraw`, {
      method: "POST",
    }),
  withdrawVersion: (id: string, versionId: string) =>
    scoped<void>(
      `${enterpriseDocument(id)}/versions/${encodeURIComponent(
        versionId,
      )}/withdraw`,
      { method: "POST" },
    ),
  text: (id: string, versionId: string, offset: number, signal?: AbortSignal) =>
    scoped<KnowledgeTextPage>(
      `${enterpriseDocument(id)}/text?${new URLSearchParams({
        version_id: versionId,
        offset: String(offset),
        limit: "65536",
      })}`,
      { signal },
    ),
  downloadUrl: (id: string, versionId: string) =>
    `/api${enterpriseDocument(id)}/download?${new URLSearchParams({
      version_id: versionId,
    })}`,
};

export const knowledgeSharingApi = {
  candidates: (query: string, signal: AbortSignal) =>
    scoped<KnowledgeUserCandidate[]>(
      `${sharing}/candidates?${new URLSearchParams({ query })}`,
      { signal },
    ),
  received: (signal?: AbortSignal) =>
    scoped<ReceivedKnowledge[]>(`${sharing}/received`, { signal }),
  recipients: (id: string, signal?: AbortSignal) =>
    scoped<KnowledgeGrant[]>(`${sharedDocument(id)}/recipients`, { signal }),
  grant: (id: string, recipientId: string, allowDownload: boolean) =>
    scoped<KnowledgeGrant>(`${sharedDocument(id)}/grants`, {
      method: "PUT",
      body: JSON.stringify({
        recipient_user_id: recipientId,
        allow_download: allowDownload,
      }),
    }),
  revoke: (id: string, recipientId: string) =>
    scoped<void>(
      `${sharedDocument(id)}/grants/${encodeURIComponent(recipientId)}`,
      { method: "DELETE" },
    ),
  text: (id: string, offset: number, signal?: AbortSignal) =>
    scoped<KnowledgeTextPage>(
      `${sharedVersion(id)}/text?offset=${offset}&limit=65536`,
      { signal },
    ),
  downloadUrl: (id: string) => `/api${sharedVersion(id)}/download`,
};
