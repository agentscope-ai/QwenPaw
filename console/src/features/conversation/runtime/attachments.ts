import { requestErrorMessage } from "../transport/requestError";
import { getApiUrl } from "../../../api/config";
import { toStoredName } from "../../../pages/Chat/utils";
import { chatApi } from "../../../api/modules/chat";
import { createClientMessageId as createLocalId } from "../../../utils/clientMessageId";
import {
  conversationActivity,
  type ConversationScope,
  type createActivityGate,
} from "../../conversation-host/activityGate";

export interface ConversationAttachment {
  id: string;
  name: string;
  mimeType: string;
  /** Local image source for the mounted composer; never serialized. */
  localImage?: File;
  status: "uploading" | "ready" | "error";
  storedName?: string;
  size?: number;
  fileId?: string;
  error?: string;
  retryable?: boolean;
  invalidReceipt?: boolean;
  sizeLimitMb?: number;
}

// The SDK can hand plugins a preview URL containing temporary credentials.
// Convert only our own preview endpoint, never a similarly named remote path.
function pluginStoredName(raw: string): string {
  const value = raw.trim();
  if (!value.includes("/files/preview/")) return raw;
  const endpoint = new URL(getApiUrl("/files/preview/"), window.location.href);
  let path: string;
  if (value.startsWith(endpoint.pathname) && !value.startsWith("//")) {
    path = value.slice(endpoint.pathname.length).split(/[?#]/, 1)[0];
  } else {
    if (!/^(?:https?:)?\/\//i.test(value)) return raw;
    const url = new URL(value, endpoint);
    if (
      url.origin !== endpoint.origin ||
      !url.pathname.startsWith(endpoint.pathname)
    )
      return raw;
    path = url.pathname.slice(endpoint.pathname.length);
  }
  if (!path.trim()) throw new Error("Plugin attachment is not ready");
  return toStoredName("/files/preview/" + path);
}

/** Uploads are owned by one page visit; removing an item never deletes a server file. */
export function createConversationAttachments({
  getScope,
  upload = chatApi.uploadFile,
  gate = conversationActivity,
}: {
  getScope(): ConversationScope;
  upload?: typeof chatApi.uploadFile;
  gate?: ReturnType<typeof createActivityGate>;
}) {
  let items: readonly ConversationAttachment[] = [];
  let disposed = false;
  const pluginFiles = new WeakSet<ConversationAttachment>();
  const pending = new Map<
    string,
    { controller: AbortController; release(): void }
  >();
  // Only failed local uploads can be retried, within the same visit.
  const failed = new Map<string, { file: File; scope: ConversationScope }>();
  const listeners = new Set<() => void>();
  const publish = (next: readonly ConversationAttachment[]) => {
    if (disposed) return;
    items = next;
    listeners.forEach((listener) => listener());
  };
  const remove = (ids: readonly string[]) => {
    for (const id of ids) {
      failed.delete(id);
      const task = pending.get(id);
      pending.delete(id);
      task?.controller.abort();
      task?.release();
    }
    publish(items.filter((item) => !ids.includes(item.id)));
  };
  function start(file: File, limitMb: number | null, id: string) {
    if (disposed) throw new Error("Attachment owner disposed");
    const scope = { ...getScope() };
    // Admission notifies observers synchronously. Reserve the retry first so
    // a second click cannot acquire another lease for the same attachment.
    const retry = failed.get(id);
    failed.delete(id);
    const lease = gate.begin(scope, "upload");
    if (!lease) {
      if (retry) failed.set(id, retry);
      throw new Error("Conversation version is switching");
    }
    if (disposed || (retry && !items.some((item) => item.id === id))) {
      lease.release();
      if (disposed) throw new Error("Attachment owner disposed");
      return id;
    }
    const update = (item: ConversationAttachment) =>
      publish(
        items.some((row) => row.id === id)
          ? items.map((row) => (row.id === id ? item : row))
          : [...items, item],
      );
    const item: ConversationAttachment = {
      id,
      name: file.name,
      mimeType: file.type,
      size: file.size,
      status: "uploading",
    };
    if (limitMb !== null && file.size > limitMb * 1024 * 1024) {
      try {
        update({
          ...item,
          status: "error",
          sizeLimitMb: limitMb,
          error: `File size exceeds ${limitMb} MB`,
        });
      } finally {
        lease.release();
      }
      return id;
    }
    if (file.type.startsWith("image/")) item.localImage = file;
    const controller = new AbortController();
    pending.set(id, { controller, release: lease.release });
    update(item);
    if (disposed || !pending.has(id)) return id;
    void (async () => {
      let resultItem: ConversationAttachment;
      try {
        const result = await upload(file, {
          agentId: scope.agentId,
          signal: controller.signal,
        });
        const storedName = result?.stored_name ?? result?.url;
        if (
          typeof result?.url !== "string" ||
          !result.url.trim() ||
          typeof storedName !== "string" ||
          !storedName.trim()
        ) {
          resultItem = {
            ...item,
            status: "error",
            retryable: true,
            invalidReceipt: true,
          };
        } else {
          resultItem = { ...item, status: "ready", storedName };
        }
      } catch (error) {
        resultItem = {
          ...item,
          status: "error",
          retryable: true,
          error: requestErrorMessage(error),
        };
      }
      if (pending.get(id)?.controller !== controller || disposed) return;
      pending.delete(id);
      if (resultItem.status === "error") failed.set(id, { file, scope });
      try {
        update(resultItem);
      } finally {
        lease.release();
      }
    })();
    return id;
  }
  return {
    getSnapshot: () => items,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    add(file: File, limitMb: number | null) {
      return start(file, limitMb, createLocalId());
    },
    retry(id: string, limitMb: number | null) {
      const entry = failed.get(id);
      if (!entry || disposed) return;
      const scope = getScope();
      if (
        scope.agentId !== entry.scope.agentId ||
        (entry.scope.chatId && scope.chatId !== entry.scope.chatId)
      )
        return;
      start(entry.file, limitMb, id);
    },
    remove: (id: string) => remove([id]),
    importUploaded(fileList: readonly unknown[]): string[] {
      if (disposed) throw new Error("Attachment owner disposed");
      const imported = fileList.map((value): ConversationAttachment => {
        if (!value || typeof value !== "object")
          throw new Error("Invalid plugin attachment");
        const file = value as Record<string, unknown>;
        const response = file.response as { url?: unknown } | undefined;
        if (
          ["uploading", "error", "removed"].includes(String(file.status)) ||
          !response ||
          typeof response.url !== "string" ||
          !response.url.trim()
        )
          throw new Error("Plugin attachment is not ready");
        return {
          id: createLocalId(),
          name: typeof file.name === "string" ? file.name : "file",
          mimeType: typeof file.type === "string" ? file.type : "",
          status: "ready",
          storedName: pluginStoredName(response.url),
          ...(typeof file.size === "number" &&
          Number.isFinite(file.size) &&
          file.size >= 0
            ? { size: file.size }
            : {}),
          ...(typeof file.file_id === "string" ? { fileId: file.file_id } : {}),
        };
      });
      if (!imported.length) return [];
      const lease = gate.begin(getScope(), "prepare");
      if (!lease) throw new Error("Conversation version is switching");
      try {
        if (disposed) throw new Error("Attachment owner disposed");
        // A rejected plugin submission leaves its files in the tray. Match
        // each retained entry at most once, never a user's own local upload.
        const retained = items.filter((item) => pluginFiles.has(item));
        const added: ConversationAttachment[] = [];
        const ids = imported.map((file) => {
          const index = retained.findIndex(
            (item) =>
              item.storedName === file.storedName &&
              item.fileId === file.fileId &&
              item.name === file.name &&
              item.mimeType === file.mimeType &&
              item.size === file.size,
          );
          if (index >= 0) return retained.splice(index, 1)[0].id;
          pluginFiles.add(file);
          added.push(file);
          return file.id;
        });
        if (added.length) publish([...items, ...added]);
        return ids;
      } finally {
        lease.release();
      }
    },
    capture(
      ids: readonly string[],
    ): { type: string; [key: string]: unknown }[] {
      if (disposed) throw new Error("Attachment owner disposed");
      return [...new Set(ids)].map((id) => {
        const item = items.find((row) => row.id === id);
        if (!item || item.status !== "ready" || !item.storedName)
          throw new Error("Attachment is not ready");
        if (item.mimeType.startsWith("image/"))
          return { type: "image", image_url: item.storedName };
        if (item.mimeType.startsWith("video/"))
          return { type: "video", video_url: item.storedName };
        if (item.mimeType.startsWith("audio/"))
          return {
            type: "audio",
            data: item.storedName,
            audio_url: item.storedName,
            format: item.mimeType.slice("audio/".length),
          };
        return {
          type: "file",
          file_url: item.storedName,
          file_name: item.name,
          ...(item.size !== undefined ? { file_size: item.size } : {}),
          ...(item.fileId !== undefined ? { file_id: item.fileId } : {}),
        };
      });
    },
    settle(
      ids: readonly string[],
      outcome: "accepted" | "rejected" | "unknown",
    ) {
      if (outcome !== "rejected") remove(ids);
    },
    dispose() {
      disposed = true;
      remove([...pending.keys()]);
      failed.clear();
      items = [];
      listeners.clear();
    },
  };
}
