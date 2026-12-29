import type { IAgentScopeRuntimeWebUIInputData } from "@agentscope-ai/chat";
import type { UploadProps } from "antd";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { MutableRefObject } from "react";
import { getActiveSenderTextarea } from "./utils";

export type UploadRequest = NonNullable<UploadProps["customRequest"]>;
type Files = NonNullable<IAgentScopeRuntimeWebUIInputData["fileList"]>;

interface DraftEditor {
  getContent(): string;
  setContent(value: string): void;
  getFileList(): Files;
  setFileList(files: Files): void;
  revision(): number;
  mentionsRevision(): number;
  resetPrompt(): void;
}

export interface DraftScope {
  storageKey: string;
  visit: number;
  draftId?: string;
  handoffKey?: string;
  lastSaved?: string | null;
}

export type StageDraft = () => (() => void) | undefined;

interface PendingDraft {
  id: number;
  blankAgent?: string;
  key: string;
  value: string;
  files: Files;
  retained: { uid: string; index: number }[];
  selectionStart: number;
  selectionEnd: number;
  saved: string | null;
  owner: boolean;
  failed: boolean;
}

function ownsSlot(draft: PendingDraft) {
  return draft.owner && localStorage.getItem(draft.key) === draft.saved;
}

function currentKey(scope: DraftScope) {
  return scope.handoffKey ?? scope.storageKey;
}

// A pending submission retains its own identity even if the next draft has
// identical text. Only the latest unedited submission may consume its slot.
export function usePendingDrafts(
  storageKey: string,
  blankAgent: string | undefined,
  scope: MutableRefObject<DraftScope>,
  save: (value: string, start: number, end: number) => void,
) {
  const draftEditorRef = useRef<DraftEditor | null>(null);
  const attempts = useRef(new Set<PendingDraft>());
  const nextId = useRef(0);
  // SDK inputs survive route changes. Only the visible draft owns the
  // live file list. Save the current list (including manual removals) on
  // departure and replace it with the destination's list, never a union.
  const parked = useRef(
    new Map<string, { files: Files; blankAgent?: string }>(),
  );
  const visible = useRef({ key: storageKey, blankAgent });
  useLayoutEffect(() => {
    const previous = visible.current;
    if (previous.key === storageKey) return;
    visible.current = { key: storageKey, blankAgent };
    const editor = draftEditorRef.current;
    if (!editor) return;
    const files = editor.getFileList();
    if (files.length)
      parked.current.set(previous.key, {
        files,
        blankAgent: previous.blankAgent,
      });
    const entering = parked.current.get(storageKey)?.files ?? [];
    // A rotated blank composer id cannot be visited again. Failed sends
    // hold their own snapshots and remain available for explicit recovery.
    if (blankAgent !== undefined) {
      for (const [key, draft] of parked.current) {
        if (draft.blankAgent === blankAgent) parked.current.delete(key);
      }
    }
    parked.current.delete(storageKey);
    editor.setFileList(entering);
  }, [storageKey, blankAgent]);
  // SDK callbacks only update files still in the live editor. Settle an
  // offscreen upload in its original list too, without reviving removed files.
  const scopeUpload = useCallback(
    (request: UploadRequest): UploadRequest =>
      (options, info) => {
        const owner = visible.current;
        const { file, onSuccess, onError } = options;
        const uid =
          draftEditorRef.current
            ?.getFileList()
            .find(
              (item) =>
                item.originFileObj === file && item.status === "uploading",
            )?.uid ??
          (typeof file === "object" && "uid" in file ? file.uid : undefined);
        const settle = (update: Partial<Files[number]>) => {
          const draft = parked.current.get(owner.key);
          if (!draft || !uid) return;
          draft.files = draft.files.map((item) =>
            item.uid === uid && item.status === "uploading"
              ? { ...item, ...update }
              : item,
          );
        };
        return request(
          {
            ...options,
            onSuccess(...args) {
              settle({ status: "done", percent: 100, response: args[0] });
              onSuccess?.(...args);
            },
            onError(...args) {
              const [error, response] = args;
              settle({ status: "error", error, response });
              onError?.(...args);
            },
          },
          info,
        );
      },
    [],
  );
  const [failed, setFailed] = useState<PendingDraft[]>([]);
  const failures = useMemo(
    // A failed first send may never acquire a real chat id. The next
    // blank composer rotates its key, so offer an explicit same-agent retry.
    () =>
      failed.filter(
        (draft) =>
          draft.key === storageKey ||
          (blankAgent !== undefined && draft.blankAgent === blankAgent),
      ),
    [storageKey, failed, blankAgent],
  );
  const invalidate = useCallback((key: string | null) => {
    for (const draft of attempts.current) {
      if (key === null || draft.key === key) draft.owner = false;
    }
  }, []);
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.storageArea !== sessionStorage) invalidate(event.key);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [invalidate]);

  const hasPendingDraft = useCallback(
    () =>
      [...attempts.current].some(
        (draft) => draft.key === currentKey(scope.current) && !draft.failed,
      ),
    [scope],
  );

  const dismiss = useCallback(
    (selection: PendingDraft | PendingDraft[]) => {
      const removed = new Set(
        Array.isArray(selection) ? selection : [selection],
      );
      for (const draft of removed) {
        if (!attempts.current.delete(draft)) continue;
        if (ownsSlot(draft) && draft.saved) {
          localStorage.removeItem(draft.key);
          if (currentKey(scope.current) === draft.key)
            scope.current.lastSaved = null;
        }
      }
      setFailed((prior) => prior.filter((item) => !removed.has(item)));
    },
    [scope],
  );

  const restore = useCallback(
    (draft: PendingDraft, automatic = false) => {
      const editor = draftEditorRef.current;
      const target = currentKey(scope.current);
      const takeFromBlank =
        !automatic &&
        blankAgent !== undefined &&
        draft.blankAgent === blankAgent &&
        target === storageKey &&
        !localStorage.getItem(target);
      if (
        !editor ||
        !draft.failed ||
        !attempts.current.has(draft) ||
        (!automatic && hasPendingDraft()) ||
        (target !== draft.key && !takeFromBlank) ||
        editor.getContent()
      )
        return false;
      const { value, files, selectionStart, selectionEnd } = draft;
      // Only unchanged upload errors left by this submission may coexist
      // with an automatic restore. Manual recovery needs an empty editor.
      const current = editor.getFileList();
      const retained = automatic ? draft.retained : [];
      if (
        current.length !== retained.length ||
        current.some(
          (file, i) => file.status !== "error" || file.uid !== retained[i].uid,
        )
      )
        return false;
      dismiss(draft);
      editor.setContent(value);
      if (files.length) {
        const restored = [...files];
        retained.forEach(({ index }, i) =>
          restored.splice(index, 0, current[i]),
        );
        editor.setFileList(restored);
      }
      // An explicit restore must not overwrite a different tab's newer write.
      if (!localStorage.getItem(target)) {
        save(value, selectionStart, selectionEnd);
      }
      const textarea = getActiveSenderTextarea();
      const edit = editor.revision();
      requestAnimationFrame(() => {
        if (
          textarea?.isConnected &&
          textarea.value === value &&
          currentKey(scope.current) === target &&
          editor.revision() === edit
        ) {
          textarea.setSelectionRange(selectionStart, selectionEnd);
        }
      });
      return true;
    },
    [dismiss, save, scope, hasPendingDraft, blankAgent, storageKey],
  );

  const beginPendingDraft = useCallback(
    (
      snapshot: {
        originalContent: string;
        submitScope: DraftScope;
        mentionsRevision: number;
      },
      files: Files = [],
    ) => {
      const editor = draftEditorRef.current;
      const visit = scope.current.visit;
      if (!editor || snapshot.submitScope.visit !== visit) return;
      const key = currentKey(scope.current);
      invalidate(key);
      const value = snapshot.originalContent;
      const textarea = getActiveSenderTextarea();
      const ids = new Set(files.map((file) => file.uid));
      const retained: PendingDraft["retained"] = [];
      const remaining = editor.getFileList().filter((file, index) => {
        if (ids.has(file.uid)) return false;
        retained.push({ uid: file.uid, index });
        return true;
      });
      const draft: PendingDraft = {
        id: ++nextId.current,
        blankAgent,
        key,
        value,
        files,
        retained,
        selectionStart: textarea?.selectionStart ?? value.length,
        selectionEnd: textarea?.selectionEnd ?? value.length,
        saved: scope.current.lastSaved ?? null,
        owner: true,
        failed: false,
      };
      attempts.current.add(draft);
      scope.current = { ...scope.current, draftId: undefined };
      editor.resetPrompt();
      editor.setContent("");
      if (files.length) editor.setFileList(remaining);
      const edit = editor.revision();
      const accept = () => {
        if (draft.failed || !attempts.current.delete(draft)) return;
        if (ownsSlot(draft) && draft.saved) {
          localStorage.removeItem(draft.key);
          if (currentKey(scope.current) === draft.key)
            scope.current.lastSaved = null;
        }
      };
      const rollback = () => {
        if (!attempts.current.has(draft) || draft.failed) return;
        draft.failed = true;
        if (
          scope.current.visit === visit &&
          draftEditorRef.current === editor &&
          (editor.revision() !== edit ||
            editor.mentionsRevision() !== snapshot.mentionsRevision)
        ) {
          draft.owner = false;
        }
        if (ownsSlot(draft) && restore(draft, true)) return;
        setFailed((prior) => [...prior, draft]);
      };
      return { accept, rollback };
    },
    [scope, invalidate, restore, blankAgent],
  );

  const handover = useCallback(
    (from: string, to: string, moved: string | null) => {
      // The SDK does not remount when this composer gets a real chat id.
      if (visible.current.key === from) {
        visible.current.key = to;
        visible.current.blankAgent = undefined;
      }
      for (const draft of attempts.current) {
        if (draft.key !== from) continue;
        draft.key = to;
        draft.blankAgent = undefined;
        if (draft.saved !== moved || !ownsSlot(draft)) draft.owner = false;
      }
    },
    [],
  );

  const pendingFor = useCallback(
    (key: string) =>
      [...attempts.current].find(
        (draft) => draft.key === key && ownsSlot(draft),
      ),
    [],
  );

  return {
    hasPendingDraft,
    scopeUpload,
    draftEditorRef,
    beginPendingDraft,
    invalidate,
    handover,
    pendingFor,
    failures,
    restore,
    dismiss,
  };
}
