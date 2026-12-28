import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert } from "antd";
import { Button } from "@agentscope-ai/design";
import type { MCPClientInfo } from "@/api/types";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { MCPConnectionEditor } from "./MCPConnectionEditor";
import {
  readConnection,
  connectionDraft,
  prepareEdit,
  queuedChanges,
  connectionError,
  needsBindingInput,
  observeEnabled,
  observeEdits,
  interruptedField,
  unfinishedMetadata,
  resumeMetadata,
  type Metadata,
  type EnabledDraft,
} from "./connectionValue";
import type { useMCP, PendingEditor } from "../useMCP";
import { useAutoSave } from "@/hooks/useAutoSave";

// One session per client, independent of the current collection view.
export function MCPConnectionDialog({
  client,
  onUpdate,
  editorFlush,
  recovery,
  onEditorExit,
  canStillEdit,
  afterClose,
}: {
  client: MCPClientInfo;
  afterClose: () => void;
  canStillEdit?: () => boolean;
  onUpdate: ReturnType<typeof useMCP>["updateClient"];
  editorFlush?: React.MutableRefObject<PendingEditor | null>;
  recovery?: { values: Metadata; clear: () => void };
  onEditorExit?: (key: string, editor: EnabledDraft, values?: Metadata) => void;
}) {
  const { t } = useTranslation();
  const [jsonModalOpen, setJsonModalOpen] = useState(true);
  const [{ submitted, json }] = useState(() => {
    const initial = { ...client };
    delete initial.connection_status;
    delete initial.connection_error;
    return {
      submitted: connectionDraft(initial),
      json: JSON.stringify(initial, null, 2),
    };
  });
  // Undefined means an explicit PUT may have landed without a receipt.
  const enabledDraft = React.useRef<EnabledDraft>({ current: client.enabled });

  const [editedJson, setEditedJson] = useState(json);
  const parsed = readConnection(editedJson);
  const editRevision = React.useRef(0);
  const interrupted = React.useRef<{
    previous: Record<string, unknown>;
    field?: string;
  }>();
  const latest = React.useRef(submitted.initial);
  const exit = React.useRef(onEditorExit);
  React.useLayoutEffect(() => {
    if (parsed) latest.current = parsed;
    exit.current = onEditorExit;
  });
  const {
    schedule: scheduleJson,
    requestClose,
    flush,
  } = useAutoSave(async () => {
    if (enabledDraft.current.detached) return;
    if (enabledDraft.current.invalidated) return false;
    if (canStillEdit && !canStillEdit()) return;
    if (
      !parsed ||
      connectionError(parsed) ||
      needsBindingInput(submitted, parsed)
    )
      return false;
    const revision = editRevision.current;
    const edit = prepareEdit(submitted, parsed, revision);
    const updates = { ...edit.fields, enabled: parsed.enabled };
    // A rename must never replay the switch captured when editing began.
    // Only an intentional JSON change owns this field.
    const savedEnabled = enabledDraft.current;
    const verifyForDraft =
      savedEnabled.current === undefined || edit.reconcile
        ? () => !savedEnabled.detached && revision === editRevision.current
        : undefined;
    const saved = await onUpdate(
      client.key,
      updates,
      verifyForDraft,
      savedEnabled,
      {
        retry: edit.retry,
        reconcile: edit.reconcile,
        consume(sending) {
          if (
            revision === editRevision.current &&
            editorFlush?.current?.flush === flush
          )
            editorFlush.current = null;
          return edit.consume(sending);
        },
      },
    );
    if (!saved && canStillEdit && !canStillEdit()) return;
    return saved && edit.unresolved ? false : saved;
  });

  React.useLayoutEffect(() => {
    if (!jsonModalOpen) return;
    const session = enabledDraft.current;
    session.detached = false;
    return () => {
      if (editorFlush?.current?.flush === flush) editorFlush.current = null;
      exit.current?.(
        client.key,
        session,
        unfinishedMetadata(submitted, latest.current),
      );
    };
  }, [client.key, jsonModalOpen, editorFlush, flush, submitted]);

  // Opening a client must never retry a write. Keep the server values
  // visible until the user chooses to continue with the interrupted draft.
  const [resumed, setResumed] = useState(false);
  const offer = !resumed && recovery;

  const closeEditor = () => {
    // Before the first edit there is no save job. Route a pending
    // decision through the normal close prompt without sending anything.
    if ((resumed || offer) && !editRevision.current)
      scheduleJson(async () => false);
    void requestClose(() => {
      recovery?.clear();
      setJsonModalOpen(false);
    });
  };

  return (
    <Modal
      styles={{
        body: {
          maxHeight: "min(68dvh, 640px)",
          overflowY: "auto",
          padding: "2px",
        },
      }}
      title={`${client.name} · ${t("common.configure")}`}
      open={jsonModalOpen}
      afterClose={afterClose}
      onCancel={closeEditor}
      footer={
        <div style={{ textAlign: "right" }}>
          <Button onClick={closeEditor} style={{ marginRight: 8 }}>
            {t("common.close")}
          </Button>
        </div>
      }
      width={700}
    >
      {offer && (
        <Alert
          type="warning"
          showIcon
          message={t("common.autoSaveFailed")}
          action={
            <Button
              onClick={() => {
                if (canStillEdit && !canStillEdit()) return;
                resumeMetadata(submitted, offer.values);
                setEditedJson(
                  JSON.stringify(
                    { ...submitted.initial, ...offer.values },
                    null,
                    2,
                  ),
                );
                offer.clear();
                setResumed(true);
              }}
            >
              {t("common.keepEditing")}
            </Button>
          }
        />
      )}
      <fieldset disabled={!!offer} style={{ display: "contents" }}>
        <MCPConnectionEditor
          needsBinding={!!parsed && needsBindingInput(submitted, parsed)}
          value={editedJson}
          onChange={(next) => {
            const draft = readConnection(next);
            editRevision.current += 1;
            // An incomplete JSON value is not an omission or a second save.
            if (!draft && parsed) {
              interrupted.current = {
                previous: parsed,
                field: interruptedField(editedJson, next),
              };
            } else if (draft) {
              const previous = parsed ?? interrupted.current?.previous;
              const field = interrupted.current?.field;
              interrupted.current = undefined;
              if (!connectionError(draft)) {
                if (field === "enabled")
                  observeEnabled(enabledDraft.current, undefined);
                observeEnabled(enabledDraft.current, draft.enabled);
              }
              if (previous)
                observeEdits(
                  submitted,
                  previous,
                  draft,
                  editRevision.current,
                  field,
                );
            }
            setEditedJson(next);
            scheduleJson();
            if (editorFlush)
              editorFlush.current = {
                flush,
                key: client.key,
                editor: enabledDraft.current,
                changes: () =>
                  queuedChanges(submitted, draft, enabledDraft.current),
              };
          }}
        />
      </fieldset>
    </Modal>
  );
}
