import { conversationActivity } from "../../features/conversation-host/activityGate";
import type {
  ComposerSnapshot,
  ModelSelection,
  Disposable,
} from "../types/qwenpaw";

type Scope = Omit<ComposerSnapshot, "text" | "revision">;
interface Binding {
  element(): HTMLTextAreaElement | null;
  scope(): Scope | null;
  content?(): { text: string; revision: number };
  write(text: string): boolean | void;
  model(): Promise<ModelSelection | null>;
}
let active: Binding | undefined;
let revision = 0;
let last = "";
const issued = new WeakMap<
  ComposerSnapshot,
  { binding: Binding; element: HTMLTextAreaElement }
>();

/** Only the visible host composer binds; old cleanup cannot remove a new one. */
export function bindChatComposer(binding: Binding): Disposable {
  active = binding;
  revision++;
  const changed = (event: Event) => {
    if (
      active === binding &&
      (event.type !== "input" || event.target === binding.element())
    )
      revision++;
  };
  const rotated = (event: Event) => {
    const scope = binding.scope();
    const agentId = (event as CustomEvent<{ agentId?: string }>).detail
      ?.agentId;
    if (active === binding && (!scope || scope.agentId === (agentId ?? "")))
      revision++;
  };
  document.addEventListener("input", changed, true);
  window.addEventListener("qwenpaw:pending-composer-rotated", rotated);
  window.addEventListener("session-model-changed", changed);
  window.addEventListener("model-switched", changed);
  return {
    dispose() {
      document.removeEventListener("input", changed, true);
      window.removeEventListener("qwenpaw:pending-composer-rotated", rotated);
      window.removeEventListener("session-model-changed", changed);
      window.removeEventListener("model-switched", changed);
      if (active === binding) {
        active = undefined;
        revision++;
      }
    },
  };
}

function read(): ComposerSnapshot | null {
  // The outgoing composer remains mounted while the host checks a switch.
  if (conversationActivity.isFrozen()) return null;
  const binding = active;
  const scope = binding?.scope();
  const element = binding?.element();
  if (!binding || !scope || !element || !element.isConnected) return null;
  const content = binding.content?.();
  const text = content?.text ?? element.value;
  const value = JSON.stringify([
    scope.agentId,
    scope.sessionId,
    scope.chatId,
    text,
    content?.revision,
  ]);
  if (value !== last) {
    last = value;
    revision++;
  }
  const snapshot = Object.freeze({ ...scope, text, revision });
  issued.set(snapshot, { binding, element });
  return snapshot;
}

function matches(snapshot: ComposerSnapshot): boolean {
  const owner = issued.get(snapshot);
  const current = read();
  return (
    !!owner &&
    owner.binding === active &&
    owner.element === active?.element() &&
    current?.revision === snapshot.revision
  );
}

export const composer = {
  read,
  replace(snapshot: ComposerSnapshot, text: string): boolean {
    if (typeof text !== "string" || !matches(snapshot)) return false;
    revision++; // One successful replacement consumes every older snapshot.
    return active!.write(text) !== false;
  },
  async model(): Promise<ModelSelection | null> {
    const snapshot = read();
    if (!snapshot) return null;
    let model: ModelSelection | null;
    try {
      model = await active!.model();
    } catch (error) {
      if (!matches(snapshot)) return null;
      throw error;
    }
    return matches(snapshot) ? model : null;
  },
};
