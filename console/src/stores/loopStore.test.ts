/**
 * loopStore.test.ts — regression for A#85096690 (loop indicator not refreshing)
 *
 * The loop indicator must update when session events arrive:
 *   - idle → starting → running → awaiting_user → idle
 *
 * The bug was that the indicator stayed stale after session events because
 * the store's state transitions didn't properly propagate to the UI.
 *
 * We test the loopStore's state machine directly:
 *   - setStartingMode transitions to "starting"
 *   - setSessionMode transitions to "running" or "awaiting_user"
 *   - resetSessionMode returns to "idle"
 *   - Each transition updates both sessionState and activeMode
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { request } from "@/api/request";
import {
  useLoopStore,
  DEFAULT_LOOP_MODE,
  beginLoopModeSubmission,
  fetchActiveLoopMode,
  prepareLoopModeMessage,
  type LoopModeInfo,
} from "./loopStore";

vi.mock("@/api/request", () => ({ request: vi.fn() }));

const goalMode: LoopModeInfo = {
  id: "goal",
  name: "Goal Mode",
  slash_command: "goal",
  description: "Run until goal is met",
  source: "builtin",
};

const customMode: LoopModeInfo = {
  id: "custom:review",
  name: "Code Review",
  slash_command: "review",
  description: "Iterative code review loop",
  source: "custom",
};

const missionMode: LoopModeInfo = {
  id: "mission",
  name: "Mission Mode",
  slash_command: "mission",
  description: "Run a structured mission",
  source: "builtin",
};

describe("loopStore state transitions (A#85096690)", () => {
  beforeEach(() => {
    useLoopStore.setState({
      selectedModeId: "default",
      availableModes: [DEFAULT_LOOP_MODE, goalMode, missionMode, customMode],
      sessionState: "idle",
      activeMode: null,
      catalogLoading: false,
      catalogError: false,
    });
  });

  it("starts in idle state with no active mode", () => {
    expect(useLoopStore.getState().sessionState).toBe("idle");
    expect(useLoopStore.getState().activeMode).toBeNull();
  });

  it("transitions to starting when setStartingMode is called", () => {
    useLoopStore.getState().setStartingMode(goalMode);
    const state = useLoopStore.getState();
    expect(state.sessionState).toBe("starting");
    expect(state.activeMode).toEqual(goalMode);
  });

  it("transitions from starting to running on first response event", () => {
    useLoopStore.getState().setStartingMode(goalMode);
    useLoopStore.getState().setRunningMode();
    const state = useLoopStore.getState();
    expect(state.sessionState).toBe("running");
    expect(state.activeMode).toEqual(goalMode);
  });

  it("transitions to running via setSessionMode", () => {
    useLoopStore.getState().setSessionMode(customMode, "running");
    const state = useLoopStore.getState();
    expect(state.sessionState).toBe("running");
    expect(state.activeMode).toEqual(customMode);
  });

  it("transitions to awaiting_user via setSessionMode", () => {
    useLoopStore.getState().setSessionMode(customMode, "awaiting_user");
    const state = useLoopStore.getState();
    expect(state.sessionState).toBe("awaiting_user");
    expect(state.activeMode).toEqual(customMode);
  });

  it("returns to idle after resetSessionMode", () => {
    useLoopStore.getState().setSessionMode(goalMode, "running");
    useLoopStore.getState().resetSessionMode();
    const state = useLoopStore.getState();
    expect(state.sessionState).toBe("idle");
    expect(state.activeMode).toBeNull();
  });

  it("full lifecycle: idle → starting → running → awaiting_user → idle", () => {
    // Start
    useLoopStore.getState().setStartingMode(customMode);
    expect(useLoopStore.getState().sessionState).toBe("starting");

    // First response → running
    useLoopStore.getState().setSessionMode(customMode, "running");
    expect(useLoopStore.getState().sessionState).toBe("running");

    // Needs user input
    useLoopStore.getState().setSessionMode(customMode, "awaiting_user");
    expect(useLoopStore.getState().sessionState).toBe("awaiting_user");

    // User responds, loop completes
    useLoopStore.getState().resetSessionMode();
    expect(useLoopStore.getState().sessionState).toBe("idle");
    expect(useLoopStore.getState().activeMode).toBeNull();
  });

  it("resets the preference when switching chats", () => {
    useLoopStore.getState().setSelectedMode("custom:review");
    useLoopStore.getState().setSessionMode(customMode, "running");
    useLoopStore.getState().resetSessionMode();

    expect(useLoopStore.getState().selectedModeId).toBe("default");
  });

  it.each([goalMode, missionMode, customMode])(
    "keeps the selected $id for the next turn without restarting an active loop",
    async (mode) => {
      const store = useLoopStore.getState();
      store.setSelectedMode(mode.id);
      expect(beginLoopModeSubmission("first")).toBe(
        `/${mode.slash_command} first`,
      );
      store.setSessionMode(mode, "awaiting_user");
      expect(useLoopStore.getState().selectedModeId).toBe(mode.id);
      expect(beginLoopModeSubmission("reply")).toBe("reply");
      vi.mocked(request).mockResolvedValueOnce({ state: "idle", mode: null });
      await fetchActiveLoopMode({ chatId: "a" });
      expect(useLoopStore.getState().activeMode).toBeNull();
      expect(beginLoopModeSubmission("next")).toBe(
        `/${mode.slash_command} next`,
      );
    },
  );

  it("restores a saved choice separately from a one-off command", async () => {
    vi.mocked(request).mockResolvedValueOnce({
      state: "idle",
      mode: null,
      selected_mode_id: "goal",
    });
    await fetchActiveLoopMode({ chatId: "a" });
    expect(beginLoopModeSubmission("/mission once")).toBe("/mission once");
    expect(useLoopStore.getState().activeMode?.id).toBe("mission");
    useLoopStore.getState().clearActiveMode();
    expect(beginLoopModeSubmission("next")).toBe("/goal next");
  });

  it("ignores stale preferences after a selection or navigation", async () => {
    const status = { state: "idle", mode: null, selected_mode_id: "mission" };
    vi.mocked(request).mockResolvedValue(status);
    const old = fetchActiveLoopMode({ chatId: "a" });
    useLoopStore.getState().setSelectedMode("goal");
    await old;
    expect(prepareLoopModeMessage("hello")).toBe("/goal hello");
    const late = fetchActiveLoopMode({ chatId: "a" });
    useLoopStore.getState().resetSessionMode();
    await late;
    expect(prepareLoopModeMessage("hello")).toBe("hello");
  });

  it("isolates pending writes when switching chats", async () => {
    const store = useLoopStore.getState();
    const old = store.saveSelectedMode("mission", async () => true);
    expect(useLoopStore.getState().pendingSelection).toBe(old);
    store.resetSessionMode();
    expect(useLoopStore.getState().pendingSelection).toBeNull();
    const current = store.saveSelectedMode("goal", async () => true);
    expect(await old).toBe(false);
    expect(await current).toBe(true);
    expect(useLoopStore.getState().pendingSelection).toBeNull();
    expect(prepareLoopModeMessage("next")).toBe("/goal next");
  });

  it("indicator reflects correct state after rapid transitions", () => {
    // Simulate rapid state changes (e.g., fast loop iterations)
    useLoopStore.getState().setStartingMode(goalMode);
    useLoopStore.getState().setSessionMode(goalMode, "running");
    useLoopStore.getState().resetSessionMode();
    useLoopStore.getState().setStartingMode(customMode);
    useLoopStore.getState().setSessionMode(customMode, "running");

    const state = useLoopStore.getState();
    expect(state.sessionState).toBe("running");
    expect(state.activeMode).toEqual(customMode);
  });

  it.each([
    ["goal", goalMode, "do the task", "/goal do the task"],
    ["mission", missionMode, "build it", "/mission build it"],
    ["custom", customMode, "review it", "/review review it"],
  ])("prepares a selected %s mode command", (_label, mode, text, expected) => {
    useLoopStore.getState().setSelectedMode(mode.id);

    expect(prepareLoopModeMessage(text)).toBe(expected);
  });

  it("leaves default mode messages unchanged", () => {
    expect(prepareLoopModeMessage("hello")).toBe("hello");
  });

  it("does not turn an attachment-only submission into a help command", () => {
    useLoopStore.getState().setSelectedMode("goal");
    expect(beginLoopModeSubmission("")).toBe("");
    expect(beginLoopModeSubmission("  ")).toBe("  ");
    expect(beginLoopModeSubmission("inspect this")).toBe("/goal inspect this");
  });

  it("does not duplicate a manually entered loop command", () => {
    useLoopStore.getState().setSelectedMode(goalMode.id);

    expect(beginLoopModeSubmission("/goal do the task")).toBe(
      "/goal do the task",
    );
  });

  it("leaves unrelated slash commands unchanged", () => {
    useLoopStore.getState().setSelectedMode(goalMode.id);

    expect(beginLoopModeSubmission("/clear")).toBe("/clear");
  });

  it("leaves follow-up text unchanged while a loop is active", () => {
    useLoopStore.getState().setSessionMode(goalMode, "running");

    expect(beginLoopModeSubmission("continue")).toBe("continue");
  });
});
