import {
  Component,
  createRef,
  type ReactNode,
  type ComponentProps,
} from "react";
import { ConversationMarkdown } from "./plugins/ConversationMarkdown";

type AnswerProps = ComponentProps<typeof ConversationMarkdown>;
type Props = Partial<Pick<AnswerProps, "agentId" | "chatId">> & {
  messageId: string;
  contentIndex: number;
  source: string;
  children: ReactNode;
  quote?: boolean;
};

interface SelectionSnapshot {
  start: Text;
  end: Text;
  from: number;
  to: number;
  backward: boolean;
  text: string;
  column?: { cell: HTMLElement; area: HTMLElement; left: number };
}

// For a multi-cell selection follow the moving end, in either direction.
function selectedColumn(focus: Text, anchor: Text) {
  const cell = focus.parentElement?.closest<HTMLElement>("td, th");
  if (!cell) return;
  const area = cell.closest<HTMLElement>("[data-conversation-table]");
  if (!area?.contains(anchor)) return;
  const bounds = area.getBoundingClientRect();
  const rect = cell.getBoundingClientRect();
  if (rect.left >= bounds.right || rect.right <= bounds.left) return;
  return { cell, area, left: rect.left - bounds.left };
}

// Updating a text node resets its selection offsets. Capture the actual DOM
// endpoints immediately before React commits an append, never during render.
export class SelectableText extends Component<Props> {
  private readonly root = createRef<HTMLDivElement>();

  getSnapshotBeforeUpdate(previous: Props): SelectionSnapshot | null {
    const node = this.root.current;
    const next = this.props;
    if (
      !node ||
      previous.agentId !== next.agentId ||
      previous.chatId !== next.chatId ||
      previous.messageId !== next.messageId ||
      previous.contentIndex !== next.contentIndex ||
      previous.source === next.source
    )
      return null;
    const selection = node.ownerDocument.getSelection();
    if (
      !selection ||
      selection.isCollapsed ||
      selection.rangeCount !== 1 ||
      !next.source.startsWith(previous.source)
    )
      return null;
    const range = selection.getRangeAt(0);
    const { startContainer: start, endContainer: end } = range;
    if (
      !(start instanceof Text) ||
      !(end instanceof Text) ||
      !node.contains(start) ||
      !node.contains(end)
    )
      return null;
    const backward =
      selection.anchorNode === end &&
      selection.anchorOffset === range.endOffset;
    return {
      start,
      end,
      from: range.startOffset,
      to: range.endOffset,
      backward,
      text: range.toString(),
      column: backward
        ? selectedColumn(start, end)
        : selectedColumn(end, start),
    };
  }

  componentDidUpdate(
    _previous: Props,
    _state: unknown,
    snapshot: SelectionSnapshot | null,
  ) {
    const node = this.root.current;
    if (!node || !snapshot) return;
    const { start, end, from, to, backward, text } = snapshot;
    // A Markdown reparse or plugin replacement may have removed the original
    // nodes. Never search for a similar occurrence in a different block.
    if (
      !node.contains(start) ||
      !node.contains(end) ||
      from > start.length ||
      to > end.length
    )
      return;
    const selection = node.ownerDocument.getSelection();
    if (!selection || selection.rangeCount !== 1) return;
    const current = selection.getRangeAt(0);
    if (current.startContainer !== start || current.endContainer !== end)
      return;
    const { column } = snapshot;
    const unchanged = current.startOffset === from && current.endOffset === to;
    if (!column && unchanged) return;
    const range = node.ownerDocument.createRange();
    range.setStart(start, from);
    range.setEnd(end, to);
    if (range.toString() !== text) return;
    // A wider value appended to an earlier column can push the selected
    // cell out of view even though the selection itself hasn't changed.
    if (
      column &&
      column.area.contains(column.cell) &&
      column.cell.contains(backward ? start : end)
    ) {
      const { area, cell, left } = column;
      const bounds = area.getBoundingClientRect();
      const rect = cell.getBoundingClientRect();
      if (rect.left >= bounds.right || rect.right <= bounds.left)
        area.scrollLeft += rect.left - bounds.left - left;
    }
    if (unchanged) return;
    if (backward) selection.setBaseAndExtent(end, to, start, from);
    else selection.setBaseAndExtent(start, from, end, to);
  }

  render() {
    return (
      <div ref={this.root} data-quote-response={this.props.quote || undefined}>
        {this.props.children}
      </div>
    );
  }
}

export function SelectableAnswer(props: AnswerProps) {
  return (
    <SelectableText
      agentId={props.agentId}
      chatId={props.chatId}
      messageId={props.messageId}
      contentIndex={props.contentIndex}
      source={props.children}
      quote
    >
      <ConversationMarkdown {...props} />
    </SelectableText>
  );
}
