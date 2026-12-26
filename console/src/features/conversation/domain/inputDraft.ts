import { consoleHost } from "../../platform-web/context";

const prefix = "qwenpaw_next_input:";
export interface InputDraft {
  text: string;
  start: number;
  end: number;
}

export function draftKey(agent: string, chat: string, visit: string) {
  return (
    prefix +
    JSON.stringify([
      consoleHost?.account.id,
      consoleHost?.target.kind,
      consoleHost?.target.id,
      agent,
      chat ? "chat" : "new",
      chat || visit,
    ])
  );
}

export function readDraft(key?: string): {
  value?: InputDraft;
  failed?: boolean;
} {
  if (!key) return {};
  try {
    const raw = sessionStorage.getItem(key);
    if (raw === null) return {};
    const draft = JSON.parse(raw);
    if (
      typeof draft?.text !== "string" ||
      !Number.isInteger(draft.start) ||
      !Number.isInteger(draft.end) ||
      draft.start < 0 ||
      draft.start > draft.end ||
      draft.end > draft.text.length
    )
      return { failed: true };
    return { value: draft };
  } catch {
    return { failed: true };
  }
}

export function writeDraft(key: string, draft: InputDraft, previous?: string) {
  try {
    if (draft.text) sessionStorage.setItem(key, JSON.stringify(draft));
    else sessionStorage.removeItem(key);
    if (previous && previous !== key) sessionStorage.removeItem(previous);
    return true;
  } catch {
    return false;
  }
}

export function clearInputDrafts() {
  try {
    for (const key of Object.keys(sessionStorage))
      if (key.startsWith(prefix)) sessionStorage.removeItem(key);
  } catch {
    // An inaccessible storage area must not prevent logout.
  }
}
