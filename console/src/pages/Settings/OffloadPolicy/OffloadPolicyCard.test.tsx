import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { toolCallsApi } from "@/api/modules/toolCalls";
import { OffloadPolicyCard } from "./OffloadPolicyCard";

const message = vi.hoisted(() => ({ error: vi.fn(), destroy: vi.fn() }));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message }),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/api/modules/toolCalls", () => ({
  toolCallsApi: { getOffloadPolicy: vi.fn(), setOffloadPolicy: vi.fn() },
}));

const get = vi.mocked(toolCallsApi.getOffloadPolicy);
const put = vi.mocked(toolCallsApi.setOffloadPolicy);
const tick = (ms = 0) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
const radio = (value: string) => screen.getByDisplayValue(value);
const retry = () => screen.getByRole("button", { name: "common.retry" });

beforeEach(() => {
  vi.useFakeTimers();
  vi.resetAllMocks();
  get.mockResolvedValue({ default_action: "keep_foreground" });
  put.mockResolvedValue({});
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("keeps each radio's own explanation when the selection changes", async () => {
  render(<OffloadPolicyCard />);
  await tick();
  const checkDescriptions = () => {
    expect(radio("keep_foreground")).toHaveAttribute(
      "aria-description",
      "agentConfig.offloadPolicy.keepForegroundDesc",
    );
    expect(radio("offload")).toHaveAttribute(
      "aria-description",
      "agentConfig.offloadPolicy.offloadDesc",
    );
  };
  expect(radio("keep_foreground")).toBeChecked();
  checkDescriptions();
  fireEvent.click(radio("offload"));
  expect(radio("offload")).toBeChecked();
  checkDescriptions();
  await tick(1100);
  expect(put).toHaveBeenCalledExactlyOnceWith("offload");
});

it.each([true, false])(
  "recovers the loaded policy, moved focus %s",
  async (moved) => {
    get
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ default_action: "offload" });
    render(<OffloadPolicyCard />);
    await tick();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.queryByText(/offloadPolicy.automatic/)).toBeNull();
    const read = screen.getByRole("button", { name: /offloadPolicy.reload/ });
    const help = screen.getByRole("button", { name: /common.help/ });
    read.focus();
    fireEvent.click(read);
    if (moved) help.focus();
    await tick();
    expect(radio("offload")).toBeChecked();
    expect(moved ? help : radio("offload")).toHaveFocus();
    expect(put).not.toHaveBeenCalled();
  },
);

it.each([true, false])(
  "retries inline without duplicate feedback, moved focus %s",
  async (moved) => {
    put.mockRejectedValueOnce(new Error("offline"));
    render(<OffloadPolicyCard />);
    await tick();
    fireEvent.click(radio("offload"));
    await tick(1000);
    expect(message.error).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent(
      "offloadPolicy.saveFailed",
    );
    expect(radio("offload")).toBeChecked();
    const help = screen.getByRole("button", { name: /common.help/ });
    retry().focus();
    fireEvent.click(retry());
    if (moved) help.focus();
    await tick();
    expect(put.mock.calls).toEqual([["offload"], ["offload"]]);
    expect(moved ? help : radio("offload")).toHaveFocus();
    expect(screen.getByRole("status")).toHaveTextContent("offloadPolicy.saved");
    await tick(2400);
    expect(screen.getByRole("status")).toHaveTextContent(
      "offloadPolicy.automatic",
    );
  },
);

it.each([true, false])("ignores stale saves, failed %s", async (failed) => {
  let finish!: () => void;
  put.mockImplementationOnce(
    () =>
      new Promise((resolve, reject) => {
        finish = () => (failed ? reject(new Error("offline")) : resolve({}));
      }),
  );
  render(<OffloadPolicyCard />);
  await tick();
  for (const value of ["offload", "keep_foreground", "offload"]) {
    fireEvent.click(radio(value));
  }
  await tick(1000);
  fireEvent.click(radio("keep_foreground"));
  await tick(1100);
  expect(put.mock.calls).toEqual([["offload"]]);
  finish();
  await tick();
  expect(put.mock.calls).toEqual([["offload"], ["keep_foreground"]]);
  expect(message.error).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("offloadPolicy.saved");
  expect(radio("keep_foreground")).toBeChecked();
});

it("retains the shared retry notification when leaving before a failed save", async () => {
  put.mockRejectedValueOnce(new Error("offline"));
  const { unmount } = render(<OffloadPolicyCard />);
  await tick();
  fireEvent.click(radio("offload"));
  unmount();
  await tick();
  expect(put).toHaveBeenCalledWith("offload");
  expect(message.error).toHaveBeenCalledOnce();
});
