import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useRuntimeSave } from "./useRuntimeSave";

vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: { destroy: vi.fn(), error: vi.fn() } }),
}));

it("serializes edits and never reports an earlier save as the latest", async () => {
  let release!: () => void;
  const save = vi
    .fn()
    .mockReturnValueOnce(
      new Promise<void>((resolve) => {
        release = resolve;
      }),
    )
    .mockResolvedValueOnce(false)
    .mockResolvedValueOnce(true);
  const { result } = renderHook(() => useRuntimeSave(save));
  let first!: Promise<boolean>;
  act(() => {
    result.current.edit();
    first = result.current.flush();
  });
  expect(result.current.state).toBe("saving");
  act(() => {
    result.current.edit();
    result.current.edit();
  });
  expect(result.current.state).toBe("draft");
  expect(save).toHaveBeenCalledTimes(1);
  await act(async () => {
    release();
    expect(await first).toBe(false);
  });
  expect(result.current.state).toBe("invalid");
  expect(save).toHaveBeenCalledTimes(2);
  await act(async () => {
    result.current.edit();
    expect(await result.current.flush()).toBe(true);
  });
  expect(result.current.state).toBe("saved");
});
