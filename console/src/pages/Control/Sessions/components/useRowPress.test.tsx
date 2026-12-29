// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, it, expect, vi } from "vitest";
import { useRowPress } from "./useRowPress";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});
function setup() {
  vi.useFakeTimers();
  const select = vi.fn(),
    detail = vi.fn();
  function Row({ enabled }: { enabled: boolean }) {
    const handlers = useRowPress(enabled, select);
    return (
      <div {...handlers}>
        <button onClick={detail}>Title</button>
        <button data-row-actions>More</button>
      </div>
    );
  }
  const view = render(<Row enabled />);
  const title = view.getByText("Title");
  const touch = {
    pointerType: "touch",
    isPrimary: true,
    button: 0,
    clientX: 10,
    clientY: 20,
  };
  const start = (el = title) => fireEvent.pointerDown(el, touch);
  return {
    select,
    detail,
    view,
    title,
    start,
    touch,
    disable: () => view.rerender(<Row enabled={false} />),
  };
}
it("selects once after a hold and consumes only that touch's follow-up click", () => {
  const { title, select, detail, start } = setup();
  start();
  vi.advanceTimersByTime(459);
  expect(select).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  fireEvent.pointerUp(title);
  fireEvent.click(title, { detail: 1 });
  expect(select).toHaveBeenCalledOnce();
  expect(detail).not.toHaveBeenCalled();
  start();
  fireEvent.pointerUp(title);
  fireEvent.click(title, { detail: 1 });
  expect(detail).toHaveBeenCalledOnce();
});
it.each(["move", "cancel", "disable", "unmount"])(
  "cancels a pending hold on %s",
  (event) => {
    const { title, select, start, touch, view, disable } = setup();
    start();
    if (event === "move")
      fireEvent.pointerMove(title, { ...touch, clientY: 40 });
    if (event === "cancel") fireEvent.pointerCancel(title);
    if (event === "disable") disable();
    if (event === "unmount") view.unmount();
    vi.advanceTimersByTime(600);
    expect(select).not.toHaveBeenCalled();
  },
);
it("never starts a selection from row actions or a mouse", () => {
  const { start, view, title, touch, select } = setup();
  start(view.getByText("More"));
  vi.advanceTimersByTime(600);
  fireEvent.pointerDown(title, { ...touch, pointerType: "mouse" });
  vi.advanceTimersByTime(600);
  expect(select).not.toHaveBeenCalled();
});
