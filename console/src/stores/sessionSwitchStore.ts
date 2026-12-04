import { create } from "zustand";
import type { SessionOwnerToken } from "../pages/Chat/sessionApi";

export interface SessionSwitchIntent {
  requestId: number;
  owner: SessionOwnerToken;
  sourcePath: string;
  targetId: string;
  targetName: string;
  controller: AbortController;
  phase: "preloading" | "handoff";
}

// 提交版本与轮询锁分离；取消回原会话也必须使旧提交失效。
export const useSessionSwitchStore = create<{
  version: number;
  intent: SessionSwitchIntent | null;
}>(() => ({ version: 0, intent: null }));

export const sessionSwitch = {
  begin(input: Omit<SessionSwitchIntent, "requestId" | "phase">) {
    const previous = useSessionSwitchStore.getState();
    previous.intent?.controller.abort();
    const version = previous.version + 1;
    const intent: SessionSwitchIntent = {
      ...input,
      requestId: version,
      phase: "preloading",
    };
    useSessionSwitchStore.setState({ version, intent });
    return intent;
  },
  isCurrent(requestId: number) {
    return useSessionSwitchStore.getState().intent?.requestId === requestId;
  },
  handoff(requestId: number, targetId: string) {
    const { intent } = useSessionSwitchStore.getState();
    if (intent?.requestId !== requestId) return;
    useSessionSwitchStore.setState({
      intent: { ...intent, targetId, phase: "handoff" },
    });
  },
  complete(requestId: number) {
    if (!sessionSwitch.isCurrent(requestId)) return;
    const { version } = useSessionSwitchStore.getState();
    useSessionSwitchStore.setState({ intent: null, version: version + 1 });
  },
  cancel(requestId?: number) {
    const { intent } = useSessionSwitchStore.getState();
    if (!intent || (requestId !== undefined && intent.requestId !== requestId))
      return;
    intent.controller.abort();
    sessionSwitch.complete(intent.requestId);
  },
  canSubmit(version?: number) {
    const state = useSessionSwitchStore.getState();
    return (
      !state.intent && (version === undefined || version === state.version)
    );
  },
};
