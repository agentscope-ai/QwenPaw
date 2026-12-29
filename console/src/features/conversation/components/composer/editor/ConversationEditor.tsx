import { useTranslation } from "react-i18next";
import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import type { Input } from "antd";
import {
  $addUpdateTag,
  $createLineBreakNode,
  $createParagraphNode,
  $createRangeSelectionFromDom,
  $createTextNode,
  $getRoot,
  $getSelection,
  $isElementNode,
  $isRangeSelection,
  $isTextNode,
  COMMAND_PRIORITY_HIGH,
  KEY_ENTER_COMMAND,
  HISTORY_PUSH_TAG,
  PASTE_COMMAND,
  SKIP_DOM_SELECTION_TAG,
  TextNode,
  type LexicalEditor,
  type LexicalNode,
} from "lexical";
import { LexicalComposer } from "@lexical/react/LexicalComposer";
import { useLexicalComposerContext } from "@lexical/react/LexicalComposerContext";
import { PlainTextPlugin } from "@lexical/react/LexicalPlainTextPlugin";
import { ContentEditable } from "@lexical/react/LexicalContentEditable";
import { LexicalErrorBoundary } from "@lexical/react/LexicalErrorBoundary";
import { HistoryPlugin } from "@lexical/react/LexicalHistoryPlugin";
import { OnChangePlugin } from "@lexical/react/LexicalOnChangePlugin";
import { splitRichComposerValue } from "../../../../../pages/Chat/fileReferenceFormatting";
import { getLastEditorCopy } from "../../../../../pages/Coding/lastEditorCopy";
import { ReferenceNode, $createReferenceNode } from "./ReferenceNode";
import styles from "../../../../../pages/Chat/RichFileReferenceInput.module.less";

type Props = ComponentProps<typeof Input.TextArea> & {
  initialRange?: { start: number; end: number };
  editorCopyScope?: string;
  completionSpace?: number;
  onSelectionChange?(start: number, end: number): void;
};
export interface ConversationEditorHandle {
  focus(offset?: number): void;
  canMoveVertically(direction: "up" | "down"): boolean;
  insertText(text: string, start: number, end: number): void;
  resizableTextArea: { textArea: HTMLTextAreaElement | null };
}

function nodesFor(value: string): LexicalNode[] {
  return splitRichComposerValue(value).flatMap<LexicalNode>((segment) =>
    segment.kind !== "text"
      ? [$createReferenceNode(segment)]
      : segment.raw
          .split(/\r?\n/)
          .flatMap((line, index) => [
            ...(index ? [$createLineBreakNode()] : []),
            ...(line ? [$createTextNode(line)] : []),
          ]),
  );
}

function selectOffset(offset: number) {
  const root = $getRoot();
  let remaining = offset;
  for (const paragraph of root.getChildren()) {
    if (!$isElementNode(paragraph)) continue;
    for (const [index, node] of paragraph.getChildren().entries()) {
      const size = node.getTextContentSize();
      if (remaining <= size) {
        if ($isTextNode(node)) node.select(remaining, remaining);
        else
          paragraph.select(
            index + (remaining ? 1 : 0),
            index + (remaining ? 1 : 0),
          );
        return;
      }
      remaining -= size;
    }
    remaining -= 2;
  }
  root.selectEnd();
}

function pointOffset(key: string, offset: number): number {
  let result = 0;
  const visit = (node: LexicalNode): boolean => {
    if (node.getKey() === key) {
      result += $isElementNode(node)
        ? node
            .getChildren()
            .slice(0, offset)
            .reduce((size, child) => size + child.getTextContentSize(), 0)
        : offset;
      return true;
    }
    if (!$isElementNode(node)) {
      result += node.getTextContentSize();
      return false;
    }
    for (const [index, child] of node.getChildren().entries()) {
      if (index && node === $getRoot()) result += 2;
      if (visit(child)) return true;
    }
    return false;
  };
  visit($getRoot());
  return result;
}

function Bridge({
  props,
  textarea,
  editorRef,
  onPasteFallback,
}: {
  props: Props;
  textarea: React.RefObject<HTMLTextAreaElement>;
  editorRef: React.MutableRefObject<LexicalEditor | null>;
  onPasteFallback(value: "text" | "empty" | undefined): void;
}) {
  const [editor] = useLexicalComposerContext();
  const value = String(props.value ?? "");
  const initialRange = useRef(props.initialRange);
  const latest = useRef(props);
  latest.current = props;
  useLayoutEffect(() => {
    editorRef.current = editor;
    return () => {
      editorRef.current = null;
    };
  }, [editor, editorRef]);
  useEffect(() => {
    editor.setEditable(!props.disabled);
  }, [editor, props.disabled]);
  useLayoutEffect(() => {
    const stopReference = editor.registerNodeTransform(ReferenceNode, (node) =>
      node.protectTextBoundary(),
    );
    const stopText = editor.registerNodeTransform(TextNode, (node) => {
      const previous = node.getPreviousSibling();
      if (previous instanceof ReferenceNode) previous.protectTextBoundary();
      const next = node.getNextSibling();
      if (next instanceof ReferenceNode) next.protectTextBoundary();
    });
    return () => {
      stopReference();
      stopText();
    };
  }, [editor]);
  useLayoutEffect(() => {
    // Compare against the pending tree too: a suggestion can be replaced
    // by the previous string before its editor transaction commits.
    editor.update(() => {
      const root = $getRoot();
      if (root.getTextContent() === value) return;
      // A controlled write can commit after focus moved to another input.
      // Updating the browser selection here would focus the editor again.
      const element = editor.getRootElement();
      const active = element?.ownerDocument.activeElement;
      if (
        element &&
        active &&
        active !== element.ownerDocument.body &&
        !element.contains(active)
      )
        $addUpdateTag(SKIP_DOM_SELECTION_TAG);
      root.clear();
      const nodes = nodesFor(value);
      root.append($createParagraphNode().append(...nodes));
      // Legacy controlled writes serialize a lone completion as "@ path ".
      // Direct edits and pastes already have a Lexical tree and skip this path.
      if (
        nodes.length === 2 &&
        nodes[0] instanceof ReferenceNode &&
        nodes[0].getTextContent().startsWith("@ ") &&
        nodes[1].getTextContent() === " "
      ) {
        nodes[0].markCompletionSpace();
      } else if (props.completionSpace !== undefined) {
        let offset = 0;
        for (const node of nodes) {
          offset += node.getTextContentSize();
          if (offset === props.completionSpace && node instanceof ReferenceNode)
            node.markCompletionSpace();
        }
      }
      const range = initialRange.current;
      initialRange.current = undefined;
      if (!range)
        selectOffset(textarea.current?.selectionStart ?? value.length);
      else {
        selectOffset(range.start);
        const start = $getSelection();
        if ($isRangeSelection(start)) {
          const { key, offset, type } = start.anchor;
          selectOffset(range.end);
          const selection = $getSelection();
          if ($isRangeSelection(selection))
            selection.anchor.set(key, offset, type);
        }
      }
    });
  }, [editor, value, textarea, props.completionSpace]);
  useEffect(() => {
    const enter = editor.registerCommand(
      KEY_ENTER_COMMAND,
      (event) => {
        if (!event) return false;
        // Focus can move during capture, dismissing a suggestion before
        // Lexical dispatches the Enter intended to select it.
        const root = editor.getRootElement();
        const active = root?.ownerDocument.activeElement;
        if (
          root &&
          active &&
          active !== root.ownerDocument.body &&
          !root.contains(active)
        ) {
          event.preventDefault();
          return true;
        }
        latest.current.onKeyDown?.(
          event as unknown as Parameters<NonNullable<Props["onKeyDown"]>>[0],
        );
        return event.defaultPrevented;
      },
      COMMAND_PRIORITY_HIGH,
    );
    const paste = editor.registerCommand(
      PASTE_COMMAND,
      (event) => {
        onPasteFallback(undefined);
        latest.current.onPaste?.(
          event as unknown as Parameters<NonNullable<Props["onPaste"]>>[0],
        );
        if (event.defaultPrevented) return true;
        const text =
          "clipboardData" in event
            ? event.clipboardData?.getData("text/plain")
            : undefined;
        const structured =
          "clipboardData" in event &&
          Array.from(event.clipboardData?.types ?? []).includes(
            "application/x-lexical-editor",
          );
        if (structured) {
          onPasteFallback(text ? "text" : "empty");
          if (!text) {
            event.preventDefault();
            return true;
          }
        }
        if (text === undefined) return false;
        const copied = getLastEditorCopy();
        const now = Date.now();
        const raw =
          !structured &&
          copied?.scope &&
          copied.scope === latest.current.editorCopyScope &&
          copied.text === text &&
          copied.ts <= now &&
          now - copied.ts < 60_000
            ? copied.formatted
            : text;
        const selection = $getSelection();
        if (!$isRangeSelection(selection)) return false;
        event.preventDefault();
        // Parse plain text only; never import untrusted cross-scope editor JSON/HTML.
        selection.insertNodes(nodesFor(raw));
        return true;
      },
      COMMAND_PRIORITY_HIGH,
    );
    return () => {
      enter();
      paste();
    };
  }, [editor, onPasteFallback]);
  return (
    <OnChangePlugin
      ignoreSelectionChange={false}
      onChange={(state) =>
        state.read(() => {
          const input = textarea.current;
          if (!input) return;
          const raw = $getRoot().getTextContent();
          const selection = $getSelection();
          const offsets = $isRangeSelection(selection)
            ? [
                pointOffset(selection.anchor.key, selection.anchor.offset),
                pointOffset(selection.focus.key, selection.focus.offset),
              ].sort((a, b) => a - b)
            : [raw.length, raw.length];
          input.value = raw;
          input.setSelectionRange(offsets[0], offsets[1]);
          if ($isRangeSelection(selection))
            latest.current.onSelectionChange?.(offsets[0], offsets[1]);
          if (raw !== String(latest.current.value ?? ""))
            latest.current.onChange?.({
              target: input,
              currentTarget: input,
            } as Parameters<NonNullable<Props["onChange"]>>[0]);
        })
      }
    />
  );
}

export const ConversationEditor = forwardRef<ConversationEditorHandle, Props>(
  function ConversationEditor(props, ref) {
    const { t } = useTranslation();
    const [pasteFallback, setPasteFallback] = useState<"text" | "empty">();
    const textarea = useRef<HTMLTextAreaElement>(null);
    const editor = useRef<LexicalEditor | null>(null);
    const viewport = useRef<HTMLDivElement>(null);
    const pathname = window.location.pathname;
    useEffect(() => {
      // React ignores focusout during unmount. Blur before history navigation
      // removes the editor so its selection plugin can release the old tree.
      const blurOnNavigation = () => {
        if (window.location.pathname === pathname) return;
        const root = editor.current?.getRootElement();
        if (root && root.ownerDocument.activeElement === root) root.blur();
      };
      window.addEventListener("popstate", blurOnNavigation, true);
      return () =>
        window.removeEventListener("popstate", blurOnNavigation, true);
    }, [pathname]);
    // Safari can deliver the confirmation Enter after compositionend.
    // Match Chat's 50 ms window before Lexical handles that Enter.
    const ignoreEnterUntil = useRef(0);
    const suppressTrailingEnter = (event: ReactKeyboardEvent) => {
      if (
        event.key === "Enter" &&
        !event.shiftKey &&
        performance.now() < ignoreEnterUntil.current
      ) {
        event.preventDefault();
        event.stopPropagation();
      }
    };
    useEffect(() => {
      // Resizing a focused contenteditable can leave its caret outside the
      // scrollport. Only move the draft, never the surrounding timeline.
      const revealCaret = () => {
        const box = viewport.current;
        const root = editor.current?.getRootElement();
        if (!box || !root || document.activeElement !== root) return;
        const selection = document.getSelection();
        if (
          !selection?.isCollapsed ||
          !selection.rangeCount ||
          !root.contains(selection.anchorNode)
        )
          return;
        const caret = selection.getRangeAt(0).getBoundingClientRect();
        if (!caret.height) return;
        const bounds = box.getBoundingClientRect();
        if (caret.bottom > bounds.bottom)
          box.scrollTop += caret.bottom - bounds.bottom;
        else if (caret.top < bounds.top)
          box.scrollTop -= bounds.top - caret.top;
      };
      window.addEventListener("resize", revealCaret);
      return () => window.removeEventListener("resize", revealCaret);
    }, []);
    useImperativeHandle(
      ref,
      () => ({
        canMoveVertically(direction) {
          const root = editor.current?.getRootElement();
          const selection = root?.ownerDocument.getSelection();
          if (
            !root ||
            !selection?.rangeCount ||
            !root.contains(selection.anchorNode)
          )
            return false;
          if (!selection.isCollapsed) return true;
          // Use the paragraph, not the scrollport: a scrolled draft can
          // have more rows above and below the visible area.
          const up = direction === "up";
          const edge = up ? root.firstElementChild : root.lastElementChild;
          if (!edge) return false;
          const caret = selection.getRangeAt(0).getBoundingClientRect();
          if (!caret.height) return false;
          const bounds = edge.getBoundingClientRect();
          const lineHeight = parseFloat(getComputedStyle(edge).lineHeight);
          const center = (caret.top + caret.bottom) / 2;
          return (
            (up ? center - bounds.top : bounds.bottom - center) > lineHeight
          );
        },
        focus(offset) {
          const current = editor.current;
          if (!current?.isEditable()) return;
          current.focus();
          // Restoring a Lexical selection alone may leave focus on a toolbar button.
          const root = current.getRootElement();
          if (root && !root.contains(root.ownerDocument.activeElement))
            root.focus({ preventScroll: true });
          if (offset !== undefined) current.update(() => selectOffset(offset));
        },
        insertText: (text, start, end) => {
          const current = editor.current;
          if (!current || !current.isEditable()) return;
          current.focus(() =>
            current.update(
              () => {
                if (editor.current !== current || !current.isEditable()) return;
                selectOffset(start);
                const startSelection = $getSelection();
                if (!$isRangeSelection(startSelection)) return;
                const anchor = {
                  key: startSelection.anchor.key,
                  offset: startSelection.anchor.offset,
                  type: startSelection.anchor.type,
                };
                selectOffset(end);
                const selection = $getSelection();
                if (!$isRangeSelection(selection)) return;
                selection.anchor.set(anchor.key, anchor.offset, anchor.type);
                selection.insertNodes(nodesFor(text));
              },
              { tag: HISTORY_PUSH_TAG },
            ),
          );
        },
        resizableTextArea: { textArea: textarea.current },
      }),
      [],
    );
    return (
      <div
        className={styles.richInputRoot}
        ref={viewport}
        data-conversation-editor=""
        data-disabled={props.disabled || undefined}
      >
        <LexicalComposer
          initialConfig={{
            namespace: "qwenpaw-conversation-input",
            nodes: [ReferenceNode],
            onError: (error) => {
              throw error;
            },
            theme: { paragraph: styles.paragraph },
          }}
        >
          <PlainTextPlugin
            contentEditable={
              <ContentEditable
                className={styles.richEditor}
                role="textbox"
                aria-multiline="true"
                aria-label={props["aria-label"]}
                aria-autocomplete={props["aria-autocomplete"]}
                aria-controls={props["aria-controls"]}
                aria-activedescendant={props["aria-activedescendant"]}
                spellCheck={false}
                onKeyUp={(event) => {
                  // Reload can precede the browser's queued selectionchange.
                  const instance = editor.current;
                  if (!instance || event.nativeEvent.isComposing) return;
                  const root = event.currentTarget;
                  const dom = root.ownerDocument.getSelection();
                  if (
                    !dom ||
                    !root.contains(dom.anchorNode) ||
                    !root.contains(dom.focusNode)
                  )
                    return;
                  instance.read(() => {
                    const selection = $createRangeSelectionFromDom(
                      dom,
                      instance,
                    );
                    if (!selection) return;
                    const { anchor, focus } = selection;
                    const a = pointOffset(anchor.key, anchor.offset);
                    const b = pointOffset(focus.key, focus.offset);
                    props.onSelectionChange?.(Math.min(a, b), Math.max(a, b));
                  });
                }}
                onKeyDownCapture={suppressTrailingEnter}
                onKeyPressCapture={suppressTrailingEnter}
                onCompositionStartCapture={() => {
                  ignoreEnterUntil.current = 0;
                }}
                onCompositionEndCapture={() => {
                  ignoreEnterUntil.current = performance.now() + 50;
                }}
                onKeyDown={(event) => {
                  if (event.key !== "Enter")
                    props.onKeyDown?.(
                      event as unknown as Parameters<
                        NonNullable<Props["onKeyDown"]>
                      >[0],
                    );
                }}
                onCompositionStart={(event) =>
                  props.onCompositionStart?.(
                    event as unknown as Parameters<
                      NonNullable<Props["onCompositionStart"]>
                    >[0],
                  )
                }
                onCompositionEnd={(event) =>
                  props.onCompositionEnd?.(
                    event as unknown as Parameters<
                      NonNullable<Props["onCompositionEnd"]>
                    >[0],
                  )
                }
              />
            }
            placeholder={
              <div
                className={styles.placeholder}
                data-editor-hint=""
                aria-hidden="true"
              >
                {props.placeholder}
              </div>
            }
            ErrorBoundary={LexicalErrorBoundary}
          />
          <HistoryPlugin />
          <Bridge
            props={props}
            textarea={textarea}
            editorRef={editor}
            onPasteFallback={setPasteFallback}
          />
        </LexicalComposer>
        {pasteFallback && (
          <div role="status">
            {t(
              pasteFallback === "text"
                ? "chat.referencePasteText"
                : "chat.referencePasteEmpty",
            )}
          </div>
        )}
        <textarea
          ref={textarea}
          value={String(props.value ?? "")}
          disabled={props.disabled}
          className={styles.hiddenTextarea}
          tabIndex={-1}
          aria-hidden="true"
          onChange={props.onChange}
          onSelect={(event) =>
            props.onSelectionChange?.(
              event.currentTarget.selectionStart,
              event.currentTarget.selectionEnd,
            )
          }
          onFocus={() => {
            editor.current?.focus();
            editor.current?.update(() =>
              selectOffset(textarea.current?.selectionStart ?? 0),
            );
          }}
        />
      </div>
    );
  },
);
