import { Button } from "antd";
import { OsModal } from "../../../../../os/OsOverlay";
import { Code, File, FileCode } from "lucide-react";
import type { FilePreviewReadResult } from "../../ConversationFilePreview";
import {
  $applyNodeReplacement,
  $createLineBreakNode,
  $getNodeByKey,
  $isTextNode,
  DecoratorNode,
  HISTORY_PUSH_TAG,
  type NodeKey,
  type SerializedLexicalNode,
} from "lexical";
import { useLexicalEditable } from "@lexical/react/useLexicalEditable";
import { useLexicalComposerContext } from "@lexical/react/LexicalComposerContext";
import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import {
  compactFileReferenceLabel,
  splitRichComposerValue,
  type RichComposerSegment,
  type ParsedFileReference,
} from "../../../../../pages/Chat/fileReferenceFormatting";
import styles from "./ReferenceNode.module.less";

type ReferenceSegment = Exclude<RichComposerSegment, { kind: "text" }>;
function parseReference(raw: string): ReferenceSegment | undefined {
  const parsed = splitRichComposerValue(raw);
  if (parsed.length === 1 && parsed[0].kind !== "text") return parsed[0];
  // Code chips use the same fenced suffix emitted by an editor line reference.
  const contextual = splitRichComposerValue("/reference:1" + raw);
  if (
    contextual.length === 2 &&
    contextual[1].kind === "code" &&
    contextual[1].raw === raw
  )
    return contextual[1];
  return undefined;
}
export type ReferencePreviewHandler = (
  reference: ParsedFileReference,
  trigger: HTMLElement,
  onReadResult?: (result: FilePreviewReadResult) => void,
  signal?: AbortSignal,
) => void;
export const ReferenceEditingContext = createContext<
  ((editing: boolean) => void) | null
>(null);
export const ReferencePreviewContext = createContext<ReferencePreviewHandler>(
  () => {},
);

/** Serialized form is local editor state; only raw text crosses the request boundary. */
export class ReferenceNode extends DecoratorNode<ReactNode> {
  __segment: ReferenceSegment;
  __spaceKey?: NodeKey;
  static getType() {
    return "conversation-reference";
  }
  static clone(node: ReferenceNode) {
    const clone = new ReferenceNode(node.__segment, node.__key);
    clone.__spaceKey = node.__spaceKey;
    return clone;
  }
  static importJSON(value: SerializedLexicalNode & { raw: string }) {
    const segment = parseReference(value.raw);
    if (!segment) throw new Error("Invalid reference node");
    return $createReferenceNode(segment);
  }
  constructor(segment: ReferenceSegment, key?: NodeKey) {
    super(key);
    this.__segment = segment;
  }
  exportJSON() {
    return {
      ...super.exportJSON(),
      type: ReferenceNode.getType(),
      version: 1,
      raw: this.__segment.raw,
    };
  }
  getTextContent() {
    return this.__segment.raw;
  }
  markCompletionSpace() {
    const next = this.getNextSibling();
    if ($isTextNode(next) && next.getTextContent().startsWith(" "))
      this.getWritable().__spaceKey = next.getKey();
  }
  completionSpace() {
    const next = this.getNextSibling();
    return $isTextNode(next) &&
      next.getKey() === this.getLatest().__spaceKey &&
      next.getTextContent().startsWith(" ")
      ? next
      : undefined;
  }
  protectTextBoundary() {
    if (this.getLatest().__spaceKey && !this.completionSpace())
      this.getWritable().__spaceKey = undefined;
    const segment = this.getLatest().__segment;
    if (segment.kind === "code") {
      const next = this.getNextSibling()?.getTextContent();
      if (next && !next.startsWith("\n"))
        this.insertAfter($createLineBreakNode());
      return;
    }
    if (segment.kind === "file" && segment.reference.kind === "editor") {
      const before = this.getPreviousSiblings()
        .map((node) => node.getTextContent())
        .join("")
        .split("\n")
        .pop();
      const after = this.getNextSiblings()
        .map((node) => node.getTextContent())
        .join("")
        .split("\n")[0];
      if (before?.trim()) this.insertBefore($createLineBreakNode());
      if (after.trim()) this.insertAfter($createLineBreakNode());
      return;
    }
    if (
      segment.kind !== "file" ||
      segment.reference.kind !== "file" ||
      segment.raw.startsWith('@ "') ||
      !/^\S/.test(this.getNextSibling()?.getTextContent() ?? "")
    )
      return;
    this.setSegment({
      ...segment,
      raw: `@ ${JSON.stringify(segment.reference.path)}`,
    });
  }
  createDOM() {
    return document.createElement("span");
  }
  updateDOM() {
    return false;
  }
  isInline() {
    return true;
  }
  setSegment(segment: ReferenceSegment) {
    this.getWritable().__segment = segment;
  }
  decorate() {
    return <ReferenceChip nodeKey={this.getKey()} segment={this.__segment} />;
  }
}
export function $createReferenceNode(segment: ReferenceSegment) {
  return $applyNodeReplacement(new ReferenceNode(segment));
}

// Lexical owns this decorator component; it is not a standalone refresh boundary.
// eslint-disable-next-line react-refresh/only-export-components
function ReferenceChip({
  nodeKey,
  segment,
}: {
  nodeKey: NodeKey;
  segment: ReferenceSegment;
}) {
  const [editor] = useLexicalComposerContext();
  const editable = useLexicalEditable();
  const { t } = useTranslation();
  const preview = useContext(ReferencePreviewContext);
  const [editing, setEditing] = useState(false);
  const reportEditing = useContext(ReferenceEditingContext);
  useLayoutEffect(() => {
    if (!editing || !reportEditing) return;
    reportEditing(true);
    return () => reportEditing(false);
  }, [editing, reportEditing]);
  const field = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  useEffect(() => {
    if (editing) field.current?.focus({ preventScroll: true });
  }, [editing]);
  const [raw, setRaw] = useState(segment.raw);
  const [error, setError] = useState("");
  const [previewResult, setPreviewResult] = useState<{
    raw: string;
    result: FilePreviewReadResult;
  }>();
  const previewRequest = useRef<AbortController>();
  useEffect(
    () => () => {
      previewRequest.current?.abort();
    },
    [segment.raw, raw, editing],
  );
  const currentPreview =
    previewResult?.raw === segment.raw ? previewResult.result : undefined;
  const draftPreview =
    previewResult?.raw === raw ? previewResult.result : undefined;
  const draft = editing ? parseReference(raw) : undefined;
  const cancel = () => {
    setEditing(false);
    editor.focus();
  };
  const apply = (remove: boolean) => {
    if (!editor.isEditable()) return;
    const replacement = parseReference(raw);
    if (!remove && replacement?.kind !== segment.kind) {
      setError(
        t("chat.referenceInvalid", "请输入一个完整引用，保留原有引用格式。"),
      );
      return;
    }
    editor.update(
      () => {
        const node = $getNodeByKey(nodeKey);
        if (!(node instanceof ReferenceNode)) return;
        if (remove) {
          // Ownership survives a range edit and Lexical undo, but not a
          // pasted reference or a removed and retyped separator.
          node.completionSpace()?.spliceText(0, 1, "");
          node.remove();
        } else if (replacement) node.setSegment(replacement);
      },
      { tag: HISTORY_PUSH_TAG, discrete: true },
    );
    setEditing(false);
    editor.focus();
  };
  const label =
    segment.kind === "file"
      ? compactFileReferenceLabel(segment.reference)
      : t("chat.fileReference.codeSnippet", {
          count: segment.code.split("\n").length,
        });
  const kind = segment.kind === "code" ? "code" : segment.reference.kind;
  const Icon = kind === "code" ? Code : kind === "editor" ? FileCode : File;
  return (
    <span className={styles.reference} contentEditable={false}>
      <button
        type="button"
        className={styles.chip}
        title={segment.raw}
        data-preview-result={currentPreview}
        aria-label={
          currentPreview === "failed"
            ? `${label} · ${t("chat.referencePreviewFailed")}`
            : undefined
        }
        // Keep native button activation and Tab out of Lexical's editor shortcuts.
        onKeyDownCapture={(event) => event.stopPropagation()}
        onMouseDown={(event) => event.preventDefault()}
        onClick={() => {
          setRaw(segment.raw);
          setError("");
          setEditing(true);
        }}
      >
        <Icon size={14} aria-hidden="true" data-reference-kind={kind} />
        <span>{label}</span>
      </button>
      {editing && (
        <OsModal
          open
          centered
          title={t("chat.referenceDetails", "引用详情")}
          footer={null}
          width={520}
          maskClosable={false}
          focusTriggerAfterClose={false}
          onCancel={cancel}
        >
          <div
            className={styles.details}
            onPasteCapture={(event) => event.stopPropagation()}
            onKeyDown={(event) => {
              if (event.key === "Tab") return;
              event.stopPropagation();
              // Escape dismisses the IME candidate list before the dialog.
              if (
                event.key === "Escape" &&
                !composing.current &&
                !event.nativeEvent.isComposing &&
                event.keyCode !== 229
              )
                cancel();
            }}
          >
            <label>
              {t("chat.referenceTarget", "引用内容")}
              <textarea
                ref={field}
                onCompositionStart={() => {
                  composing.current = true;
                }}
                onCompositionEnd={() => {
                  composing.current = false;
                }}
                onBlur={() => {
                  composing.current = false;
                }}
                aria-label={t("chat.referenceTarget", "引用内容")}
                disabled={!editable}
                value={raw}
                onChange={(event) => {
                  setError("");
                  setRaw(event.target.value);
                }}
              />
            </label>
            <small>
              {t(
                draftPreview === "failed"
                  ? "chat.referencePreviewFailed"
                  : draftPreview === "loaded"
                  ? "chat.referencePreviewed"
                  : "chat.referenceUnchecked",
              )}
            </small>
            {error && <span role="alert">{error}</span>}
            <div className={styles.actions}>
              <Button
                autoInsertSpace={false}
                danger
                disabled={!editable}
                onClick={() => apply(true)}
              >
                {t("common.delete", "删除")}
              </Button>
              {segment.kind === "file" && (
                <Button
                  autoInsertSpace={false}
                  disabled={draft?.kind !== "file"}
                  onClick={(event) => {
                    if (draft?.kind !== "file") return;
                    previewRequest.current?.abort();
                    const request = new AbortController();
                    previewRequest.current = request;
                    preview(
                      draft.reference,
                      event.currentTarget,
                      (result) => {
                        if (!request.signal.aborted)
                          setPreviewResult({ raw, result });
                      },
                      request.signal,
                    );
                  }}
                >
                  {t("common.preview", "查看")}
                </Button>
              )}
              <Button autoInsertSpace={false} onClick={cancel}>
                {t("common.cancel", "取消")}
              </Button>
              <Button
                autoInsertSpace={false}
                type="primary"
                disabled={!editable}
                onClick={() => apply(false)}
              >
                {t("common.save", "保存")}
              </Button>
            </div>
          </div>
        </OsModal>
      )}
    </span>
  );
}
