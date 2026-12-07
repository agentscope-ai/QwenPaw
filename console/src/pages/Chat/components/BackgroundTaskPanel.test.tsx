// @vitest-environment jsdom
import { render, screen, fireEvent } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";

const mockCancel = vi.hoisted(() => vi.fn());
const mockStopWatcher = vi.hoisted(() => vi.fn());
const mockStartStream = vi.hoisted(() => vi.fn());
const mockStopStream = vi.hoisted(() => vi.fn());
const mockMessage = vi.hoisted(() => ({
  info: vi.fn(),
  error: vi.fn(),
}));

import {
  backgroundTaskKey,
  useBackgroundTasksStore,
  type BackgroundTask,
} from "../../../stores/backgroundTasksStore";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) => {
      if (typeof fallback === "string") return fallback;
      if (fallback && typeof fallback === "object") {
        const obj = fallback as Record<string, unknown>;
        if (typeof obj.defaultValue === "string") {
          return typeof obj.count === "number"
            ? obj.defaultValue.replace("{{count}}", String(obj.count))
            : obj.defaultValue;
        }
      }
      return key;
    },
  }),
}));

vi.mock("../../../hooks/useBackgroundTaskWatcher", () => ({
  cancelBackgroundTask: mockCancel,
  stopBackgroundTaskWatcher: (toolCallId: string) =>
    mockStopWatcher(toolCallId),
  startBackgroundTaskStream: mockStartStream,
  stopBackgroundTaskStream: (toolCallId: string) => mockStopStream(toolCallId),
}));

vi.mock("antd", () => ({
  message: mockMessage,
}));

import BackgroundTaskPanel from "./BackgroundTaskPanel";

function task(overrides: Partial<BackgroundTask> = {}): BackgroundTask {
  return {
    toolCallId: "call",
    sessionId: "chat",
    runId: "run",
    toolName: "shell",
    status: "running",
    startTime: 0,
    endTime: null,
    liveOutput: "progress",
    result: null,
    hintVisible: false,
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  useBackgroundTasksStore.setState({ tasks: [] });
});

describe("background task rows", () => {
  it("shows how many completed tasks the filter hides", () => {
    render(<BackgroundTaskPanel tasks={[]} hiddenCount={2} />);
    expect(screen.getByText("2 completed (hidden)")).toBeTruthy();
  });

  it.each([
    ["done", "Task completed", "final result", "var(--app-success)"],
    ["cancelled", "Cancelled", "No output yet", "var(--app-status-idle)"],
  ] as const)(
    "shows the %s outcome and removes only the selected call",
    (status, label, output, color) => {
      const entry = task({
        status,
        endTime: 125000,
        result: status === "done" ? output : null,
        liveOutput: "",
      });
      const sibling = { ...entry, runId: "other-run" };
      useBackgroundTasksStore.setState({ tasks: [entry, sibling] });
      render(<BackgroundTaskPanel tasks={[entry]} hiddenCount={0} />);
      const row = screen
        .getByText(label + " · Total 2m 5s")
        .closest("[role=button]")!;
      expect(row.querySelector("span")).toHaveStyle({ background: color });
      fireEvent.click(row);
      expect(screen.getByText(output)).toBeTruthy();
      expect(mockStartStream).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Remove" }));
      expect(mockStopWatcher).toHaveBeenCalledWith(backgroundTaskKey(entry));
      expect(useBackgroundTasksStore.getState().tasks).toEqual([sibling]);
    },
  );

  it("cancels the selected running call", async () => {
    const entry = task();
    render(<BackgroundTaskPanel tasks={[entry]} hiddenCount={0} />);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mockCancel).toHaveBeenCalledWith(entry);
    await vi.waitFor(() => expect(mockMessage.info).toHaveBeenCalledOnce());
  });

  it("streams the selected row only while it is visible", () => {
    const entry = task();
    const sibling = {
      ...entry,
      runId: "other-run",
      liveOutput: "other output",
    };
    const { rerender, unmount } = render(
      <BackgroundTaskPanel tasks={[entry]} hiddenCount={0} />,
    );
    expect(mockStartStream).not.toHaveBeenCalled();
    const row = screen.getByText("shell");
    fireEvent.click(row);
    expect(mockStartStream).toHaveBeenCalledWith({
      sessionId: "chat",
      runId: "run",
      toolCallId: "call",
    });
    expect(screen.getByText("progress")).toBeTruthy();
    fireEvent.click(row);
    expect(screen.queryByText("progress")).toBeNull();
    expect(mockStopStream).toHaveBeenCalledWith(backgroundTaskKey(entry));
    fireEvent.click(row);
    rerender(<BackgroundTaskPanel tasks={[sibling]} hiddenCount={0} />);
    expect(screen.queryByText("other output")).toBeNull();
    fireEvent.click(screen.getByText("shell"));
    expect(screen.getByText("other output")).toBeTruthy();
    unmount();
    expect(mockStopStream).toHaveBeenLastCalledWith(backgroundTaskKey(sibling));
  });
});
