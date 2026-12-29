import {
  Suspense,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { PendingApproval } from "../../api/modules/console";
import type { ChatSpec } from "../../api/types/chat";
import type { ConversationComposerProps } from "../../features/conversation/components/composer/ConversationComposer";
import type { ComposerTrigger } from "../../features/conversation/components/composer/triggers";
import { createConversationRuntime } from "../../features/conversation/runtime/conversation";
import { createConversationDraft } from "../../features/conversation/runtime/creation";
import {
  createConversationActivation,
  conversationTargetKey,
  type ConversationTarget,
} from "../../features/conversation/runtime/activation";
import { activePage } from "../../features/conversation-host/chatNextModules";

const ActiveConversation = activePage.Page;
type Activation = ReturnType<typeof createConversationActivation>;

export interface ChatNextProps {
  draftVisit?: string;
  initialText?: string;
  onInitialTextAccepted?(): void;
  approvals?: readonly PendingApproval[];
  approvalRequestId?: string | null;
  approvalFocusKey?: string;
  target: ConversationTarget;
  title?: string;
  titleControls?: ReactNode;
  forkSource?: { turnId: string; content: ReactNode };
  triggers?: readonly ComposerTrigger[];
  toolbar?: ReactNode;
  onOpenReference?: ConversationComposerProps["onOpenReference"];
  onCreated?(chat: ChatSpec): void;
  onForked?(chat: ChatSpec): void;
  createRuntime?: typeof createConversationRuntime;
  createDraft?: typeof createConversationDraft;
}

/** A confirmed draft can adopt its canonical route without remounting the input. */
export default function ChatNext({
  target,
  createRuntime = createConversationRuntime,
  createDraft = createConversationDraft,
  ...props
}: ChatNextProps) {
  const owner = useRef<{
    activation: Activation;
    createRuntime: typeof createRuntime;
    createDraft: typeof createDraft;
  }>();
  const [active, setActive] = useState<{
    activation: Activation;
    visit: number;
  }>();
  const visits = useRef(0);
  const key = conversationTargetKey(target);
  useLayoutEffect(() => {
    if (
      owner.current?.activation.matches(target) &&
      owner.current.createRuntime === createRuntime &&
      owner.current.createDraft === createDraft
    )
      return;
    owner.current?.activation.dispose();
    const activation = createConversationActivation(target, {
      createRuntime,
      createDraft,
    });
    owner.current = { activation, createRuntime, createDraft };
    setActive({ activation, visit: ++visits.current });
    void activation.start();
    // The key includes all identity fields, not caller object identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, createRuntime, createDraft]);
  useLayoutEffect(
    () => () => {
      owner.current?.activation.dispose();
      owner.current = undefined;
    },
    [],
  );
  return active?.activation.matches(target) ? (
    <Suspense fallback={<div role="status">…</div>}>
      <ActiveConversation
        key={active.visit}
        {...props}
        activation={active.activation}
        agentId={
          target.kind === "new" ? target.agentId : target.session.agentId
        }
      />
    </Suspense>
  ) : (
    <div role="status">…</div>
  );
}
