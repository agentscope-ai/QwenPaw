import { act, renderHook } from "@testing-library/react";
import { beforeEach, expect, it, onTestFinished, vi } from "vitest";
import { ApiError } from "@/api/request";
import {
  defaultBackendView,
  loadBackend,
  pendingBackend,
  saveBackend,
  type SessionBackendView,
} from "./sessionBackend";
import { useSessionBackend } from "./useSessionBackend";

const message = { error: vi.fn() };
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message }),
}));
const refreshAgents = vi.fn(async () => {});
vi.mock("@/stores/agentStore", () => ({
  useAgentStore: { getState: () => ({ refreshAgents }) },
}));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: String }) }));
vi.mock("./sessionBackend", async (original) => ({
  ...(await original<typeof import("./sessionBackend")>()),
  loadBackend: vi.fn(),
  saveBackend: vi.fn(),
}));

beforeEach(() => {
  vi.useRealTimers();
  message.error.mockReset();
  refreshAgents.mockClear();
  vi.mocked(loadBackend).mockReset().mockResolvedValue(defaultBackendView);
  vi.mocked(saveBackend).mockReset();
});

const open = async (chat: string) => {
  const hook = renderHook(
    ({ chat, agentDefault, running }) =>
      useSessionBackend("agent", chat, chat, running, agentDefault),
    { initialProps: { chat, agentDefault: "qwenpaw", running: false } },
  );
  await act(async () => {});
  return {
    ...hook,
    visit: (chat: string, agentDefault = "qwenpaw", running = false) =>
      act(async () => hook.rerender({ chat, agentDefault, running })),
  };
};

const viewOf = (backend_id: string, effective_approval?: string) => ({
  ...defaultBackendView,
  backend_id,
  effective_approval,
});

// Saves stay out until the test ends each one, in the order they were sent.
// One that is refused found that the chat had changed on the server.
const holdSaves = (outcome: string) => {
  const pending: (() => void)[] = [];
  vi.mocked(saveBackend).mockImplementation(
    () =>
      new Promise((resolve, reject) =>
        pending.push(() =>
          outcome === "saved"
            ? resolve(viewOf("saved"))
            : reject(
                outcome === "refused"
                  ? new ApiError(409, "changed")
                  : new Error("offline"),
              ),
        ),
      ),
  );
  return pending;
};

// The next read stays out until the test answers it, or fails it with nothing.
const holdRead = () => {
  let answer: (view?: SessionBackendView) => void = () => {};
  vi.mocked(loadBackend).mockImplementationOnce(
    () =>
      new Promise((resolve, reject) => {
        answer = (view) => (view ? resolve(view) : reject(new Error("lost")));
      }),
  );
  return (backend_id?: string, permission?: string) =>
    act(async () =>
      answer(backend_id ? viewOf(backend_id, permission) : undefined),
    );
};

it.each(["saved", "failed"])(
  "keeps a chat busy until its own save has %s, whatever happens elsewhere",
  async (outcome) => {
    const pending = holdSaves(outcome);
    const { result, visit } = await open("A");
    const save = () =>
      act(() => void result.current.update({ backend_id: "x" }));
    save();
    expect(result.current.busy).toBe(true);
    await visit("B");
    expect(result.current.busy).toBe(false);
    save();
    await visit("A");
    // The first save of this chat is still out. A second one is not sent.
    expect(result.current.busy).toBe(true);
    save();
    expect(saveBackend).toHaveBeenCalledTimes(2);
    await act(async () => pending[1]());
    expect(result.current.busy).toBe(true);
    // Its result is older than the save of the other chat and is not shown.
    // The chat is read again instead, so that sending is not left waiting.
    vi.mocked(loadBackend).mockResolvedValue(viewOf("fresh"));
    await act(async () => pending[0]());
    expect(result.current.busy).toBe(false);
    expect(result.current.ready).toBe(true);
    expect(result.current.view.backend_id).toBe("fresh");
  },
);

it.each([
  ["saved", 0],
  ["failed", 0],
  ["saved", 1],
  ["failed", 1],
])(
  "keeps a chat busy when its Agent's default changes before its save has %s (refreshes asked for meanwhile: %i)",
  async (outcome, asked) => {
    const pending = holdSaves(outcome);
    const { result, visit } = await open("A");
    act(() => void result.current.update({ backend_id: "x" }));
    await visit("A", "codex");
    // A refresh asked for now does not show the chat as loaded.
    if (asked) await act(() => result.current.refreshSelection());
    expect(result.current.busy).toBe(true);
    expect(result.current.ready).toBe(false);
    expect(loadBackend).toHaveBeenCalledTimes(1);
    // What was saved under the old default may not suit the new one. The
    // chat is read again once the save is over.
    vi.mocked(loadBackend).mockResolvedValue(viewOf("fresh"));
    await act(async () => pending[0]());
    expect(result.current.busy).toBe(false);
    expect(loadBackend).toHaveBeenCalledTimes(2);
    expect(result.current.view.backend_id).toBe("fresh");
  },
);

it.each([
  ["saved", 2, 0, "saved"],
  ["failed", 0, 0, null],
  ["failed", 2, 1, "fresh"],
  ["refused", 0, 1, "fresh"],
  ["refused", 2, 1, "fresh"],
])(
  "with its save %s and %i refreshes asked for meanwhile, reads the chat %i more times",
  async (outcome, asked, reads, shown) => {
    const pending = holdSaves(outcome);
    const { result } = await open("A");
    act(() => void result.current.update({ backend_id: "x" }));
    // A read sent now could be answered after the save, with what was there
    // before it. The Agents are read at once: their default may have changed.
    for (let n = 0; n < asked; n++)
      await act(() => result.current.refreshSelection());
    expect(refreshAgents).toHaveBeenCalledTimes(asked);
    expect(loadBackend).toHaveBeenCalledTimes(1);
    const answer = holdRead();
    await act(async () => pending[0]());
    // A save that went wrong is not over until the chat is shown as it is.
    expect(result.current.busy).toBe(reads > 0);
    await answer("fresh");
    expect(result.current.busy).toBe(false);
    expect(loadBackend).toHaveBeenCalledTimes(1 + reads);
    expect(result.current.view.backend_id).toBe(shown);
    // A refused save found a chat that had changed. Its Agent may have too.
    expect(refreshAgents).toHaveBeenCalledTimes(
      asked + Number(outcome === "refused"),
    );
  },
);

it.each([
  ["answered", "A", "fresh", "refresh"],
  ["lost", "A", "fresh", "refresh"],
  ["answered", "B", "fresh", "refresh"],
  // The newer read is lost. What the older one found is still shown.
  ["answered", "A", "old", "refresh"],
  // The window asks as well, when it is focused or back online.
  ["answered", "A", "fresh", "focus"],
  ["answered", "A", "fresh", "online"],
])(
  "with the read after a refused save %s and refreshes asked for meanwhile, reads the chat that is shown (%s) once more and shows what is %s (asked by: %s)",
  async (first, shown, last, event) => {
    const pending = holdSaves("refused");
    const { result, visit } = await open("A");
    act(() => void result.current.update({ backend_id: "x" }));
    const older = holdRead();
    await act(async () => pending[0]());
    for (let n = 0; n < 2; n++) {
      if (event === "refresh")
        await act(() => result.current.refreshSelection());
      else act(() => void window.dispatchEvent(new Event(event)));
    }
    expect(loadBackend).toHaveBeenCalledTimes(2);
    const newer = holdRead();
    await visit(shown);
    // What the older read found may be older than what was asked for since.
    await older(first === "answered" ? "old" : undefined);
    expect(result.current.busy).toBe(shown === "A");
    expect(result.current.view.backend_id).toBeNull();
    await newer(last === "fresh" ? "fresh" : undefined);
    expect(result.current.busy).toBe(false);
    expect(result.current.view.backend_id).toBe(last);
    // A chat that is no longer shown is not read again for that save.
    const read = vi.mocked(loadBackend).mock.calls.map(([, chat]) => chat);
    expect(read).toEqual(["A", "A", shown]);
  },
);

it.each([
  ["focus", "refresh"],
  ["refresh", "focus"],
  ["refresh", "refresh"],
])(
  "shows what the later of a %s and a %s found, whichever answer arrives last",
  async (...asked) => {
    const { result } = await open("A");
    const [older, newer] = asked.map((how) => {
      const answer = holdRead();
      act(() =>
        how === "focus"
          ? void window.dispatchEvent(new Event("focus"))
          : void result.current.refreshSelection(),
      );
      return answer;
    });
    await newer("new");
    await older("old");
    expect(result.current.view.backend_id).toBe("new");
    expect(loadBackend).toHaveBeenCalledTimes(3);
  },
);

it("shows the permission that a refresh found, though a response began to stream before its answer", async () => {
  vi.mocked(loadBackend).mockResolvedValue(viewOf("codex", "full-access"));
  const { result, visit } = await open("A");
  const answer = holdRead();
  act(() => void result.current.refreshSelection());
  await visit("A", "qwenpaw", true);
  await answer("codex", "ask");
  expect(result.current.view.effective_approval).toBe("ask");
});

it("answers a refresh of another chat while a save is out", async () => {
  const pending = holdSaves("failed");
  const { result, visit } = await open("A");
  act(() => void result.current.update({ backend_id: "x" }));
  await visit("B");
  const answer = holdRead();
  act(() => void result.current.refreshSelection());
  await act(async () => pending[0]());
  await answer("fresh");
  expect(result.current.view.backend_id).toBe("fresh");
  expect(loadBackend).toHaveBeenCalledTimes(3);
});

it("does not read a loaded chat again after saving it", async () => {
  vi.mocked(saveBackend).mockResolvedValue(defaultBackendView);
  const { result } = await open("A");
  await act(() => result.current.update({ backend_id: "x" }));
  expect(result.current.ready).toBe(true);
  expect(loadBackend).toHaveBeenCalledTimes(1);
});

it("keeps the changes to a chat in its draft until a read shows the chat's own choice", async () => {
  const actual = await vi.importActual<typeof import("./sessionBackend")>(
    "./sessionBackend",
  );
  vi.mocked(saveBackend).mockImplementation(actual.saveBackend);
  onTestFinished(() => sessionStorage.clear());
  await saveBackend("agent", "A", null, defaultBackendView, {
    backend_id: "codex",
  });
  // The chat was allocated for a first message that has not saved the draft.
  let accept = () => {};
  vi.mocked(loadBackend).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        accept = () => resolve(pendingBackend("agent", "A")!);
      }),
  );
  const { result } = await open("A");
  const shown = () => [result.current.ready, result.current.draft];
  expect(shown()).toEqual([false, true]);
  await act(async () => accept());
  expect(shown()).toEqual([true, true]);
  const change = { backend_id: "qwenpaw" };
  vi.mocked(loadBackend).mockResolvedValueOnce(pendingBackend("agent", "A")!);
  await act(() => result.current.update(change));
  expect(saveBackend).toHaveBeenLastCalledWith(
    "agent",
    "A",
    undefined,
    expect.anything(),
    change,
  );
  expect(pendingBackend("agent", "A")?.backend_id).toBe("qwenpaw");
  expect(shown()).toEqual([true, true]);
  // The first message has saved the choice since. A change asks the chat
  // first and goes to it, also before a read has shown that.
  vi.mocked(loadBackend).mockResolvedValue(viewOf("qwenpaw"));
  vi.mocked(saveBackend).mockResolvedValue(viewOf("codex"));
  await act(() => result.current.update({ backend_id: "codex" }));
  expect(vi.mocked(saveBackend).mock.lastCall?.slice(2, 4)).toEqual([
    "A",
    viewOf("qwenpaw"),
  ]);
  expect(shown()).toEqual([true, false]);
});

it.each([false, true])(
  "reports a failed load once and retries until the selection is known (a response is streaming: %s)",
  async (running) => {
    vi.useFakeTimers();
    vi.mocked(loadBackend)
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"));
    const { result } = renderHook(() =>
      useSessionBackend("agent", "A", "A", running),
    );
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(result.current.ready).toBe(false);
    await act(() => vi.advanceTimersByTimeAsync(2000));
    await act(() => vi.advanceTimersByTimeAsync(4000));
    expect(loadBackend).toHaveBeenCalledTimes(3);
    expect(message.error).toHaveBeenCalledTimes(1);
    expect(result.current.ready).toBe(true);
    // A refresh that fails once the chat is shown leaves it as it is.
    vi.mocked(loadBackend).mockRejectedValueOnce(new Error("offline"));
    await act(() => result.current.refreshSelection());
    await act(() => vi.advanceTimersByTimeAsync(30000));
    expect(loadBackend).toHaveBeenCalledTimes(4);
    expect(message.error).toHaveBeenCalledTimes(1);
  },
);
