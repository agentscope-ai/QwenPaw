import { act, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ExecutionSummary } from "./ExecutionSummary";

it("resumes from the supplied clock and stops ticking on terminal states", () => {
  vi.useFakeTimers();
  try {
    const timing = {
      source: "local-observation",
      durationMs: 2000,
      observingSinceMs: performance.now(),
    } as const;
    const running = <ExecutionSummary status="running" timing={timing} />;
    const first = render(running);
    act(() => vi.advanceTimersByTime(1000));
    expect(first.container).toHaveTextContent(/^执行中 · 3\.0 s$/);
    expect(first.getByTitle("本次连接观察耗时")).toHaveTextContent("3.0 s");
    first.unmount();
    expect(vi.getTimerCount()).toBe(0);
    const next = render(running);
    expect(next.container).toHaveTextContent("3.0 s");
    next.rerender(
      <ExecutionSummary
        status="completed"
        timing={{ source: "server", durationMs: 3800 }}
      />,
    );
    act(() => vi.advanceTimersByTime(2000));
    expect(next.container).toHaveTextContent("3.8 s");
    next.rerender(running);
    next.rerender(<ExecutionSummary status="failed" timing={timing} />);
    expect(next.container.textContent).toBe("执行失败");
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    vi.useRealTimers();
  }
});

it("removes stale time on failure and distinguishes cancellation", () => {
  const timing = { source: "server", durationMs: 4200 } as const;
  const row = (status: Parameters<typeof ExecutionSummary>[0]["status"]) => (
    <ExecutionSummary status={status} timing={timing} />
  );
  const view = render(row("running"));
  expect(view.container).toHaveTextContent("执行中 · 4.2 s");
  for (const [state, text] of [
    ["failed", "执行失败"],
    ["cancelled", "已取消"],
    ["unknown", "状态未知"],
    ["interrupted", "已中断 · 4.2 s"],
    ["completed", "执行完成 · 4.2 s"],
  ] as const) {
    view.rerender(row(state));
    expect(view.container.textContent).toBe(text);
  }
});

it("renders only supplied identity and preserves the full name", () => {
  const view = render(<ExecutionSummary status="completed" />);
  expect(view.container.querySelector("[title], img")).toBeNull();
  const name = "Agent".repeat(50);
  for (const avatar of [undefined, "/avatar.png"]) {
    view.rerender(
      <ExecutionSummary status="completed" identity={{ name, avatar }} />,
    );
    expect(view.getByTitle(name)).toHaveTextContent(name);
    expect(view.container.querySelectorAll("img")).toHaveLength(avatar ? 1 : 0);
  }
});

it.each([
  ["completed", "执行完成"],
  ["interrupted", "已中断"],
] as const)(
  "keeps local timing provenance in the %s tooltip",
  (status, label) => {
    const view = render(
      <ExecutionSummary
        status={status}
        timing={{ source: "local-observation", durationMs: 1300 }}
      />,
    );
    expect(view.container.textContent).toBe(`${label} · 1.3 s`);
    expect(view.getByTitle("本次连接观察耗时")).toHaveTextContent("1.3 s");
  },
);
