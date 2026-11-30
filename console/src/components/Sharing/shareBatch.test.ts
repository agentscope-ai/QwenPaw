import { describe, expect, it, vi } from "vitest";
import { shareWithPeople } from "./shareBatch";

describe("shareWithPeople", () => {
  it("retains successful recipients and isolates a failed recipient for retry", async () => {
    const error = new Error("offline");
    const grant = vi
      .fn()
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(error)
      .mockResolvedValueOnce({});
    const onProgress = vi.fn();
    const result = await shareWithPeople(
      ["one", "two", "one", "three"],
      grant,
      { onProgress },
    );

    expect(grant.mock.calls).toEqual([["one"], ["two"], ["three"]]);
    expect(result).toEqual({
      succeeded: ["one", "three"],
      failed: [{ userId: "two", error }],
    });
    expect(onProgress.mock.calls).toEqual([
      [1, 3],
      [2, 3],
      [3, 3],
    ]);
    await shareWithPeople(
      result.failed.map((item) => item.userId),
      grant,
    );
    expect(grant.mock.calls).toEqual([["one"], ["two"], ["three"], ["two"]]);
  });

  it("stops future grants when the conversation becomes private", async () => {
    const error = new Error("private knowledge");
    const grant = vi.fn().mockRejectedValue(error);
    const result = await shareWithPeople(["one", "two"], grant, {
      stopOnError: () => true,
    });
    expect(grant).toHaveBeenCalledTimes(1);
    expect(result.succeeded).toEqual([]);
    expect(result.failed.map((item) => item.userId)).toEqual(["one", "two"]);
  });
});
