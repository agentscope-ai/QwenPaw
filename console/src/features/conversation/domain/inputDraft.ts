import { consoleHost } from "../../platform-web/context";

const prefix = "qwenpaw_next_input:";
const attempts = new Map<string, Map<string, string>>();

// Keep the retry journal separate from frequent cursor and text writes.
// Attachments cannot be restored, so their content stays in memory only.
export function queueAttempt(scope: string, text: string, files: unknown[]) {
  const storage = scope + ":queue";
  const key = files.length ? JSON.stringify([text, files]) : "text:" + text;
  let entries = attempts.get(scope);
  if (!entries) {
    entries = new Map<string, string>();
    try {
      const saved: unknown = JSON.parse(
        sessionStorage.getItem(storage) ?? "[]",
      );
      if (Array.isArray(saved))
        for (const item of saved) {
          if (
            Array.isArray(item) &&
            typeof item[0] === "string" &&
            item[0].startsWith("text:") &&
            typeof item[1] === "string" &&
            item[1]
          )
            entries.set(item[0], item[1]);
        }
    } catch {
      // Storage may be inaccessible or malformed. Keep in-page retries.
    }
    attempts.set(scope, entries);
  }
  const journal = entries;
  function save() {
    const rows = [...journal].filter(([name]) => name.startsWith("text:"));
    try {
      if (rows.length) sessionStorage.setItem(storage, JSON.stringify(rows));
      else sessionStorage.removeItem(storage);
    } catch {
      // The in-memory journal remains authoritative until reload.
    }
  }
  return {
    previous: journal.get(key),
    remember(id: string) {
      if (attempts.get(scope) !== journal) return;
      journal.set(key, id);
      if (!files.length) save();
    },
    forget(id: string) {
      if (attempts.get(scope) !== journal || journal.get(key) !== id) return;
      journal.delete(key);
      if (!files.length) save();
      if (!journal.size) attempts.delete(scope);
    },
    confirm(id: string) {
      if (attempts.get(scope) !== journal || journal.get(key) !== id) return;
      // A successful send ends this retry cycle even if the editor has
      // already advanced to the next draft. Leave its text and cursor intact.
      journal.clear();
      attempts.delete(scope);
      save();
    },
  };
}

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
  if (!draft.text) attempts.delete(key);
  try {
    if (draft.text) sessionStorage.setItem(key, JSON.stringify(draft));
    else {
      sessionStorage.removeItem(key);
      sessionStorage.removeItem(key + ":queue");
    }
    if (previous && previous !== key) sessionStorage.removeItem(previous);
    return true;
  } catch {
    return false;
  }
}

let identityEpoch = 0;
export const draftEpoch = () => identityEpoch;

export function clearInputDrafts() {
  identityEpoch++;
  attempts.clear();
  try {
    for (const key of Object.keys(sessionStorage))
      if (key.startsWith(prefix) || key.startsWith("qwenpaw-next-steer:"))
        sessionStorage.removeItem(key);
  } catch {
    // An inaccessible storage area must not prevent logout.
  }
}
