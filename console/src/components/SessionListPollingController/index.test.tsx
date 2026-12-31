import { act, render, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { SessionListPollingController } from ".";
import {
  SESSION_LIST_REFRESH_EVENT,
  useSessionListStore,
} from "../../stores/sessionListStore";

const list = vi.hoisted(() => vi.fn());
vi.mock("../../pages/Chat/sessionApi", () => ({
  default: {
    getSessionList: list,
    getActiveOwner: () => ({}),
    isActiveOwner: () => true,
  },
}));

it("distinguishes a failed read from an empty successful list", async () => {
  list.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce([]);
  render(<SessionListPollingController />);
  await waitFor(() =>
    expect(useSessionListStore.getState().loadFailed).toBe(true),
  );
  act(() => {
    document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
  });
  await waitFor(() =>
    expect(useSessionListStore.getState().loadFailed).toBe(false),
  );
  expect(useSessionListStore.getState().sessions).toEqual([]);
});
