import type { ToolCallControlOwner } from "../../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import type { createConversationRuntime } from "../../runtime/conversation";

type Runtime = ReturnType<typeof createConversationRuntime>;

/** Keep the existing card API at the presentation boundary, with no global state. */
export function createToolCardOwner(
  control: Runtime["toolControl"],
  background: Runtime["backgroundTasks"],
): ToolCallControlOwner {
  const { session, signal, commands } = control;
  const check = (sid: string, id: string) => {
    signal.throwIfAborted();
    if (sid !== session.runtimeSessionId || !control.ownsToolCall(id))
      throw new Error("Tool card does not belong to this conversation");
  };
  const invoke = async <T>(
    sid: string,
    id: string,
    action: () => Promise<T>,
  ) => {
    check(sid, id);
    return action();
  };
  return {
    runtimeSessionId: session.runtimeSessionId,
    background: {
      subscribe: background.subscribe,
      getTask: (id, name) =>
        !signal.aborted && control.ownsToolCall(id)
          ? background
              .getSnapshot()
              .tasks.find(
                ({ info }) =>
                  info.tool_call_id === id && info.tool_name === name,
              )
          : undefined,
      openOutput: async (id) => {
        if (!signal.aborted && control.ownsToolCall(id))
          await background.openOutput(id);
      },
    },
    api: {
      getInfo: (sid, id) => invoke(sid, id, () => commands.getInfo(id, signal)),
      getOffloadPolicy: () => commands.getOffloadPolicy(signal),
      offload: (sid, id) => invoke(sid, id, () => commands.offload(id, signal)),
      cancel: (sid, id) => invoke(sid, id, () => commands.cancel(id, signal)),
      preventOffload: (sid, id) =>
        invoke(sid, id, () => commands.preventOffload(id, signal)),
      extendOffload: (sid, id, seconds) =>
        invoke(sid, id, () => commands.extendOffload(id, signal, seconds)),
      extendKill: (sid, id, seconds) =>
        invoke(sid, id, () => commands.extendKill(id, signal, seconds)),
    },
    hasBackgroundTask: (id) =>
      !signal.aborted &&
      control.ownsToolCall(id) &&
      background
        .getSnapshot()
        .tasks.some((task) => task.info.tool_call_id === id),
    registerBackgroundTask({ sessionId, toolCallId }) {
      check(sessionId, toolCallId);
      void background.refresh();
    },
  };
}
