import {
  createContext,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { IAgentScopeRuntimeWebUIMessage as Message } from "@agentscope-ai/chat";
import { ChatAnywhereMessagesContext } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereMessagesContext";
import { useContextSelector } from "use-context-selector";
import { ArrowRight, ArrowRightLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { HarnessIcon } from "@/features/harness/HarnessIcon";
import { compactModelLabel } from "@/features/harness/modelCatalog";
import {
  type HandoffEndpoint as Endpoint,
  HandoffHistory,
  SetHandoffTarget,
} from "./handoffContext";
import type { CopyableResponse } from "./utils";
import { BOTTOM_THRESHOLD_PX, distanceFromBottom } from "./bottomFollow";
import styles from "./ForkBoundary.module.less";

const PendingTarget = createContext<Endpoint | undefined>(undefined);

export function HandoffPreview({
  enabled,
  children,
}: {
  enabled: boolean;
  children: ReactNode;
}) {
  const [target, setTarget] = useState<Endpoint>();
  return (
    <SetHandoffTarget.Provider value={enabled ? setTarget : undefined}>
      <PendingTarget.Provider value={enabled ? target : undefined}>
        {children}
      </PendingTarget.Provider>
    </SetHandoffTarget.Provider>
  );
}

type Response = CopyableResponse & { usage?: { model_name?: string } | null };

function recordedEndpoint(data?: Response): Endpoint | undefined {
  if (!data) return;
  let harness = data.metadata?.harness;
  let model = data.usage?.model_name;
  for (const { metadata } of data.output ?? []) {
    const position = metadata?.qwenpaw_transcript_position;
    if (position && typeof position === "object" && "harness" in position)
      harness ??= position.harness;
    if (!model && typeof metadata?.model_name === "string")
      model = metadata.model_name;
    if (harness && model) break;
  }
  if (typeof harness !== "string" || !harness) return;
  return { harness, model: compactModelLabel(harness, model ?? "") };
}

function nextResponse(messages: Message[], id: string) {
  const index = messages.findIndex((message) => message.id === id);
  if (index < 0 || messages[index + 1]?.role !== "user") return;
  const next = messages[index + 2];
  if (next?.role === "assistant") return next;
}

function Model({ harness, model }: Endpoint) {
  return (
    <span className={styles.model} title={model || harness}>
      <HarnessIcon id={harness} />
      {model && <bdi>{model}</bdi>}
    </span>
  );
}

export function HandoffBoundary({
  id,
  data,
  isLast,
}: {
  id: string;
  data: Response;
  isLast?: boolean;
}) {
  const history = useContext(HandoffHistory);
  const pending = useContext(PendingTarget);
  const following = useContextSelector(
    ChatAnywhereMessagesContext,
    ({ messages }) => {
      if (!isLast) return nextResponse(history ?? messages, id);
      // The end of an older page need not be the end of the chat.
      if (messages[messages.length - 1]?.id === id) return "latest" as const;
    },
  );
  const preview = following === "latest";
  const reply = preview ? undefined : following;
  const recorded = recordedEndpoint(
    reply?.cards?.find((card) => card.code === "AgentScopeRuntimeResponseCard")
      ?.data,
  );
  // The SDK inserts an empty generating bubble before the first stream event.
  // Keep the route in place until the reply identifies its actual model.
  const to =
    preview ||
    (reply?.msgStatus === "generating" &&
      !recorded?.model &&
      (!recorded || recorded.harness === pending?.harness))
      ? pending
      : recorded;
  const from = to && recordedEndpoint(data);
  if (!from || !to || from.harness === to.harness) return null;
  return <Divider from={from} to={to} preview={preview} />;
}

function Divider({
  from,
  to,
  preview,
}: {
  from: Endpoint;
  to: Endpoint;
  preview: boolean;
}) {
  const { t } = useTranslation();
  const row = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    // The paged history view grows downwards. Keep a reader already at the
    // bottom with the new preview without pulling anyone away from old turns.
    const node = row.current;
    const scroll = node?.closest<HTMLElement>(
      '[data-history-message-window="true"]',
    );
    if (
      preview &&
      node &&
      scroll &&
      distanceFromBottom(scroll) <= node.offsetHeight + BOTTOM_THRESHOLD_PX
    )
      scroll.scrollTop = scroll.scrollHeight;
  }, [preview]);
  const label = t(
    preview ? "chat.contextHandoffPending" : "chat.contextHandoff",
  );
  return (
    <div
      ref={row}
      role="separator"
      aria-label={`${label} · ${from.model || from.harness} → ${
        to.model || to.harness
      }`}
      className={`${styles.boundary} ${styles.handoff}`}
    >
      <span className={styles.details}>
        <span className={styles.status}>
          <ArrowRightLeft size={13} aria-hidden />
          {label}
        </span>
        <span className={styles.route}>
          <Model {...from} />
          <ArrowRight size={13} aria-hidden />
          <Model {...to} />
        </span>
      </span>
    </div>
  );
}
