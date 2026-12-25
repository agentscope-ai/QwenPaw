import {
  useEffect,
  useLayoutEffect,
  useState,
  useSyncExternalStore,
} from "react";
import type { LoopModeInfo } from "../../../stores/loopStore";
import {
  createConversationLoop,
  type ConversationLoopSnapshot,
} from "../runtime/loop";

const empty: ConversationLoopSnapshot = {
  selectedId: "default",
  modes: [],
  state: "idle",
  loading: false,
  switching: false,
};
const subscribeEmpty = () => () => {};
const getEmpty = () => empty;

export function useConversationLoop({
  agentId,
  native,
  chatId,
  modes,
  connection,
  tracking,
}: {
  agentId: string;
  native: boolean;
  chatId?: string;
  modes?: readonly LoopModeInfo[];
  connection?: string;
  tracking?: string;
}) {
  const [instance, setInstance] = useState<{
    agentId: string;
    owner: ReturnType<typeof createConversationLoop>;
  }>();
  useLayoutEffect(() => {
    if (!native) return;
    const owner = createConversationLoop(agentId);
    setInstance({ agentId, owner });
    return () => owner.dispose();
  }, [agentId, native]);
  const owner =
    native && instance?.agentId === agentId ? instance.owner : undefined;
  const snapshot = useSyncExternalStore(
    owner?.subscribe ?? subscribeEmpty,
    owner?.getSnapshot ?? getEmpty,
  );
  useLayoutEffect(() => {
    owner?.setChat(chatId);
  }, [owner, chatId]);
  useLayoutEffect(() => {
    if (modes) owner?.setModes(modes);
  }, [owner, modes]);
  useEffect(() => {
    if (!connection || connection === "disconnected") {
      void owner?.refresh();
    } else if (
      connection === "connected" &&
      tracking === "active" &&
      owner?.getSnapshot().state === "unknown"
    ) {
      // Retry once on connection, not on every failed status read.
      void owner.refresh();
    }
  }, [owner, chatId, connection, tracking]);
  return { owner, snapshot };
}
