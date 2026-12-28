import { useRef, type ReactNode } from "react";
import { useChatListSnapshot } from "../../../../plugins/registry/useChatExtensions";
import type {
  ChatCardItem,
  WelcomeRenderProps,
} from "../../../../plugins/registry/types";
import type { HistoryRecord } from "../../domain/history";
import type { ExecutionViewerProps } from "../ExecutionViewer";
import { MessageContent, UserMessageParts } from "../MessageContent";
import {
  conversationMediaSource,
  conversationMediaUrl,
  type MediaKind,
} from "../../transport/mediaUrl";
import { usePluginCallback } from "./usePluginCallback";
import { ConversationPluginSurface } from "./ConversationChrome";

const names: Record<string, string> = {
  text: "Text",
  image: "Images",
  video: "Videos",
  audio: "Audios",
  file: "Files",
};
interface CardGroup {
  code?: string;
  blocks: unknown[];
  data: unknown;
}

function projectCards(
  content: unknown,
  registered: ReadonlySet<string>,
): CardGroup[] {
  const groups: CardGroup[] = [];
  for (const value of Array.isArray(content) ? content : [content]) {
    const block =
      typeof value === "string"
        ? { type: "text", text: value }
        : value && typeof value === "object"
        ? (value as Record<string, unknown>)
        : undefined;
    const code = block && names[String(block.type)];
    if (!block || !code || !registered.has(code)) {
      groups.push({ blocks: [value], data: undefined });
      continue;
    }
    if (code === "Text") {
      groups.push({
        code,
        blocks: [value],
        data: { content: block.text, raw: true },
      });
      continue;
    }
    const { url, file } = conversationMediaSource(
      block,
      block.type as MediaKind,
    );
    if (!url) {
      groups.push({ blocks: [value], data: undefined });
      continue;
    }
    const item =
      code === "Images"
        ? { url }
        : code === "Videos"
        ? { src: url, poster: block.video_poster }
        : code === "Audios"
        ? { src: url }
        : file;
    const group = groups.find((entry) => entry.code === code);
    if (group) {
      group.blocks.push(value);
      (group.data as unknown[]).push(item);
    } else groups.push({ code, blocks: [value], data: [item] });
  }
  return groups;
}

function RegisteredContent({
  card,
  group,
  index,
  record,
  onSubmit,
  onOpenFile,
}: {
  card: ChatCardItem;
  group: CardGroup;
  index: number;
  record: HistoryRecord;
  onSubmit?: WelcomeRenderProps["onSubmit"];
  onOpenFile?: ExecutionViewerProps["onOpenFile"];
}) {
  const container = useRef<HTMLDivElement>(null);
  const guardedSubmit = usePluginCallback(card, onSubmit);
  const preview =
    group.code === "Files" && onOpenFile
      ? (file: { url?: string; name?: string }) => {
          if (typeof file?.url !== "string") return;
          const url = conversationMediaUrl(file.url, "file");
          const trigger =
            document.activeElement instanceof HTMLElement &&
            container.current?.contains(document.activeElement)
              ? document.activeElement
              : container.current;
          if (url && trigger)
            onOpenFile(
              record.scope,
              {
                url,
                path: file.url,
                name: file.name || file.url,
              },
              trigger,
            );
        }
      : undefined;
  const guardedPreview = usePluginCallback(card, preview);
  const Renderer = card.render;
  return (
    <div ref={container}>
      <Renderer
        code={group.code}
        index={index}
        data={structuredClone(group.data)}
        context={{
          onInput: { disabled: !onSubmit, onSubmit: onSubmit && guardedSubmit },
        }}
        onClick={preview && guardedPreview}
      />
    </div>
  );
}

/** Only the main request bubble consumes SDK-compatible content card names. */
export function ConversationRequestCards({
  record,
  fallback,
  onSubmit,
  onOpenFile,
}: {
  record: HistoryRecord;
  fallback: ReactNode;
  onSubmit?: WelcomeRenderProps["onSubmit"];
  onOpenFile?: ExecutionViewerProps["onOpenFile"];
}) {
  const { cards } = useChatListSnapshot();
  if (
    !cards.some((entry) => Object.values(names).includes(entry.item.cardName))
  )
    return fallback;
  const groups = projectCards(
    record.message.content,
    new Set(cards.map((entry) => entry.item.cardName)),
  );
  if (!groups.some((group) => group.code)) return fallback;
  return (
    <UserMessageParts
      foldable
      parts={groups}
      blockOf={(group) => group.blocks[0]}
      render={(group, index, mediaPart) => {
        const original = (
          <MessageContent
            content={group.blocks}
            referenceScope={record.scope}
            onOpenFile={
              onOpenFile
                ? (file, trigger) => onOpenFile(record.scope, file, trigger)
                : undefined
            }
          />
        );
        const registration = [...cards]
          .reverse()
          .find((entry) => entry.item.cardName === group.code);
        return registration ? (
          <ConversationPluginSurface
            key={index}
            entry={registration}
            field={`cards:${group.code}`}
            fallback={original}
          >
            <RegisteredContent
              card={registration.item}
              group={group}
              index={index}
              record={record}
              onSubmit={onSubmit}
              onOpenFile={onOpenFile}
            />
          </ConversationPluginSurface>
        ) : (
          <div key={mediaPart?.key ?? index}>{original}</div>
        );
      }}
    />
  );
}
