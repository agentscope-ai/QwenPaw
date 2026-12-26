import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import { createBackgroundTasks } from "../runtime/backgroundTasks";
import { BackgroundCancelNotSent } from "../transport/backgroundTasks";
import { createActivityGate } from "../../conversation-host/activityGate";
import { ConversationBackgroundTasks } from "./ConversationBackgroundTasks";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function setup() {
  const transport = {
    list: vi.fn().mockResolvedValue({
      items: [
        {
          tool_call_id: "one",
          tool_name: "shell",
          status: "offloaded",
          elapsed: 3,
        },
        {
          tool_call_id: "two",
          tool_name: "python",
          status: "offloaded",
          elapsed: 4,
        },
        {
          tool_call_id: "finished",
          tool_name: "finished-tool",
          status: "completed",
          offload_reason: "user",
          elapsed: 5,
        },
      ],
      unassignedCount: 1,
    }),
    cancel: vi.fn().mockImplementation(async (id) => {
      if (id === "two") throw new Error("offline");
      return { status: "accepted", tool_call_id: id };
    }),
    readStream: vi.fn().mockResolvedValue("disconnected" as const),
    getOutput: vi.fn().mockResolvedValue({
      tool_call_id: "finished",
      is_closed: true,
      final_state: "success",
      content: [{ text: "result" }],
    }),
  };
  const owner = createBackgroundTasks(
    { agentId: "A", chatId: "chat" },
    transport,
    createActivityGate(),
  );
  return { owner, transport };
}

it("moves only the idle trigger into More and restores it for running tasks", async () => {
  const { owner, transport } = setup();
  transport.list.mockResolvedValueOnce({ items: [], unassignedCount: 0 });
  const slot = document.createElement("div");
  const view = render(
    <ConversationBackgroundTasks owner={owner} menuSlot={slot} />,
  );
  try {
    await waitFor(() => expect(transport.list).toHaveBeenCalledOnce());
    const action = slot.querySelector("button")!;
    expect(action).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(action);
    expect(screen.getByRole("checkbox")).toBeVisible();
    await act(async () => owner.refresh());
    expect(slot.childElementCount).toBe(0);
    expect(screen.getByRole("button", { expanded: true })).toHaveTextContent(
      "2",
    );
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("hides bulk cancellation below two active tasks and omits the idle count", async () => {
  const { owner, transport } = setup();
  const title = i18n.t("tool.control.bgQueue.title");
  const cancelAll = i18n.t("tool.control.bgQueue.cancelAll");
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    fireEvent.click(
      await screen.findByRole("button", { name: `${title} · 2` }),
    );
    expect(screen.getByRole("button", { name: cancelAll })).toBeEnabled();
    const items = owner.getSnapshot().tasks.map(({ info }) => info);
    transport.list.mockResolvedValue({
      items: items.map((info) =>
        info.tool_call_id === "two" ? { ...info, status: "completed" } : info,
      ),
      unassignedCount: 0,
    });
    await act(async () => owner.refresh());
    expect(screen.getByRole("heading", { name: `${title} · 1` })).toBeVisible();
    expect(screen.queryByRole("button", { name: cancelAll })).toBeNull();
    expect(
      screen.getByRole("button", {
        name: i18n.t("tool.control.bgQueue.cancel"),
      }),
    ).toBeEnabled();

    transport.list.mockResolvedValue({
      items: items.map((info) => ({ ...info, status: "completed" })),
      unassignedCount: 0,
    });
    await act(async () => owner.refresh());
    expect(screen.getByRole("heading", { name: title })).toBeVisible();
    expect(screen.getByRole("button", { name: title })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.queryByRole("button", { name: cancelAll })).toBeNull();
    expect(screen.queryByRole("button", { name: "shell" })).toBeNull();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(screen.getByRole("button", { name: "shell" })).toBeVisible();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("shows a live empty stream separately from pending, closed, and disconnected output", async () => {
  const { owner, transport } = setup();
  let connect!: () => void;
  let finish!: (phase: "closed" | "disconnected") => void;
  transport.readStream.mockImplementation(
    (_id, _signal, _chunk, onOpen) =>
      new Promise((resolve) => {
        connect = () => onOpen?.();
        finish = resolve;
      }),
  );
  transport.getOutput.mockResolvedValue({ is_closed: true, content: [] });
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    fireEvent.click(await screen.findByRole("button", { name: / · 2$/ }));
    fireEvent.click(screen.getByRole("button", { name: "shell" }));
    expect(screen.getByText(i18n.t("common.loading"))).toBeVisible();
    act(connect);
    expect(
      screen.getByText(i18n.t("chat.backgroundTasks.waitingOutput")),
    ).toBeVisible();
    await act(async () => finish("closed"));
    expect(
      screen.getByText(i18n.t("tool.control.bgQueue.noOutput")),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "python" }));
    act(connect);
    await act(async () => finish("disconnected"));
    expect(
      screen.queryByText(i18n.t("tool.control.bgQueue.noOutput")),
    ).toBeNull();
    expect(
      screen.getByRole("button", {
        name: i18n.t("chat.backgroundTasks.reloadOutput"),
      }),
    ).toBeVisible();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("shows only confirmed success and trusted elapsed time, with scope help on demand", async () => {
  const { owner, transport } = setup();
  const result = await transport.list();
  transport.list.mockResolvedValue({
    ...result,
    items: [
      { ...result.items[0], started_at: 10, elapsed: 30.9 },
      { ...result.items[1], started_at: 10, elapsed: -1 },
      result.items[2],
      ...["success", "error", "interrupted"].map((end_state) => ({
        ...result.items[2],
        tool_call_id: end_state,
        tool_name: end_state,
        end_state,
      })),
    ],
  });
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    fireEvent.click(await screen.findByRole("button", { name: / · 2$/ }));
    expect(screen.getByRole("heading", { name: / · 2$/ })).toBeVisible();
    expect(
      screen.getByText(
        i18n.t("chat.backgroundTasks.elapsed", { seconds: 30 }),
        { exact: false },
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "python" }).closest("li"),
    ).not.toHaveTextContent(/0s/);
    const notice = i18n.t("chat.backgroundTasks.scopeNotice");
    expect(screen.queryByText(notice)).not.toBeVisible();
    const help = screen.getByRole("button", {
      name: i18n.t("chat.backgroundTasks.scopeHelp"),
    });
    help.focus();
    fireEvent.click(help);
    expect(screen.getByText(notice)).toBeVisible();
    expect(help).toHaveFocus();
    expect(
      screen.getByText(i18n.t("chat.backgroundTasks.unassigned", { count: 1 })),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("checkbox"));
    const successIcon = screen.getByLabelText(
      i18n.t("chat.backgroundTasks.succeeded"),
    );
    expect(successIcon.closest("li")).toHaveTextContent("success");
    transport.list.mockRejectedValueOnce(new Error("offline"));
    await act(async () => owner.refresh());
    expect(
      screen.queryByText(
        i18n.t("chat.backgroundTasks.elapsed", { seconds: 30 }),
        { exact: false },
      ),
    ).toBeNull();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("keeps focus in the panel while pressing the completed label", async () => {
  const { owner } = setup();
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    const checkbox = screen.getByRole("checkbox");
    const label = checkbox.closest("label")!;
    expect(fireEvent.mouseDown(label)).toBe(false);
    fireEvent.click(label);
    expect(checkbox).toBeChecked();
    expect(screen.getByText("finished-tool")).toBeVisible();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("backs off failed queries, wakes on focus, and stops reading while hidden or unmounted", async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, "visibilityState", "get")
    .mockReturnValue("visible");
  const { owner, transport } = setup();
  transport.list.mockRejectedValue(new Error("offline"));
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(42_000);
    });
    expect(transport.list).toHaveBeenCalledTimes(4);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(29_999);
    });
    expect(transport.list).toHaveBeenCalledTimes(4);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(transport.list).toHaveBeenCalledTimes(5);
    transport.list.mockResolvedValue({ items: [], unassignedCount: 0 });
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(transport.list).toHaveBeenCalledTimes(6);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(transport.list).toHaveBeenCalledTimes(7);
    visibility.mockReturnValue("hidden");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000);
      window.dispatchEvent(new Event("focus"));
    });
    expect(transport.list).toHaveBeenCalledTimes(7);
    visibility.mockReturnValue("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(transport.list).toHaveBeenCalledTimes(8);
    view.unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000);
      window.dispatchEvent(new Event("focus"));
    });
    expect(transport.list).toHaveBeenCalledTimes(8);
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("aborts a hidden pending query and resumes without letting its late result restart polling", async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, "visibilityState", "get")
    .mockReturnValue("visible");
  const { owner, transport } = setup();
  let resolve!: (value: { items: []; unassignedCount: number }) => void;
  transport.list.mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    const signal = transport.list.mock.calls[0][0] as AbortSignal;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000);
    });
    expect(transport.list).toHaveBeenCalledTimes(1);
    visibility.mockReturnValue("hidden");
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    expect(signal.aborted).toBe(true);
    visibility.mockReturnValue("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(transport.list).toHaveBeenCalledTimes(2);
    await act(async () => resolve({ items: [], unassignedCount: 99 }));
    expect(owner.getSnapshot().unassignedCount).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(transport.list).toHaveBeenCalledTimes(3);
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("keeps cancellation available when verification failed before dispatch", async () => {
  const { owner, transport } = setup();
  transport.cancel.mockRejectedValueOnce(
    new BackgroundCancelNotSent(new Error("offline")),
  );
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    const cancel = screen.getAllByRole("button", {
      name: i18n.t("tool.control.bgQueue.cancel"),
    })[0];
    cancel.focus();
    fireEvent.click(cancel);
    expect(
      screen.getByRole("button", {
        name: i18n.t("chat.backgroundTasks.checkStatus"),
      }),
    ).toHaveFocus();
    await screen.findByText(i18n.t("chat.backgroundTasks.cancel.notSent"));
    expect(cancel).toBeEnabled();
    expect(transport.cancel).toHaveBeenCalledOnce();
    fireEvent.click(cancel);
    await screen.findByText(i18n.t("chat.backgroundTasks.cancel.accepted"));
    expect(cancel).toBeDisabled();
    expect(transport.cancel).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("opens output on demand, filters finished tasks and accurately reports a partial batch failure", async () => {
  const { owner, transport } = setup();
  const previousLanguage = i18n.language;
  await i18n.changeLanguage("zh");
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    expect(transport.readStream).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    expect(screen.getByText(/另有 1 项/)).toBeInTheDocument();
    expect(screen.queryByText("finished-tool")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "shell" }));
    await screen.findByText(/输出连接中断/);
    expect(transport.readStream).toHaveBeenCalledTimes(1);
    const trigger = screen.getByRole("button", { name: /^后台任务 · \d+$/ });
    fireEvent.keyDown(screen.getByRole("checkbox"), { key: "Escape" });
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(owner.getSnapshot().output).toBeUndefined();
    fireEvent.click(trigger);
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("checkbox")).toBeNull();
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("checkbox"));
    expect(screen.queryByText(/最近观测 5s/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "finished-tool" }));
    await screen.findByText("result");
    fireEvent.click(
      screen.getByRole("button", {
        name: i18n.t("tool.control.bgQueue.cancelAll"),
      }),
    );
    await screen.findByRole("alert");
    expect(screen.getByRole("alert")).toHaveTextContent("部分取消请求失败");
    await act(async () => {
      await i18n.changeLanguage("en");
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Some cancellation requests failed or have an unknown result",
    );
    expect(screen.getByRole("button", { name: "Check status" })).toBeVisible();
    expect(
      screen.getByText(
        "Cancellation result unknown. Check status; the request will not be resent automatically.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText("Cancellation accepted; awaiting final status"),
    ).toBeVisible();
    expect(
      screen.getByText(
        /1 additional task has unconfirmed ownership and cannot be controlled here\./,
      ),
    ).toBeVisible();
    expect(transport.cancel).toHaveBeenCalledTimes(2);
    expect(
      owner.getSnapshot().tasks.find((task) => task.info.tool_call_id === "one")
        ?.cancel,
    ).toBe("accepted");
    expect(
      owner.getSnapshot().tasks.find((task) => task.info.tool_call_id === "two")
        ?.cancel,
    ).toBe("unknown");
    fireEvent.click(
      screen.getByRole("button", { name: /清除已完成|Clear completed/ }),
    );
    expect(screen.queryByText("finished-tool")).toBeNull();
    expect(owner.getSnapshot().output).toBeUndefined();
  } finally {
    view.unmount();
    owner.dispose();
    await act(async () => {
      await i18n.changeLanguage(previousLanguage);
    });
  }
});

it("keeps the selected task readable when it finishes until collapsed or focus leaves", async () => {
  const { owner, transport } = setup();
  const view = render(
    <>
      <ConversationBackgroundTasks owner={owner} />
      <button>Outside</button>
    </>,
  );
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    const trigger = screen.getByRole("button", { expanded: false });
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("button", { name: "shell" }));
    const items = owner
      .getSnapshot()
      .tasks.map(({ info }) =>
        info.tool_call_id === "one" ? { ...info, status: "completed" } : info,
      );
    transport.list.mockResolvedValue({ items, unassignedCount: 0 });
    await act(async () => owner.refresh());
    expect(await screen.findByText("result")).toBeVisible();
    expect(
      screen.queryByText(i18n.t("chat.backgroundTasks.outputLimit")),
    ).toBeNull();
    expect(screen.queryByText("finished-tool")).toBeNull();
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "shell" }));
    expect(screen.queryByText("shell")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "python" }));
    fireEvent.focus(screen.getByRole("button", { name: "Outside" }));
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(owner.getSnapshot().output).toBeUndefined();
    expect(transport.cancel).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("keeps the output readable and focused when reconnecting a disconnected task", async () => {
  const { owner, transport } = setup();
  transport.readStream
    .mockImplementationOnce(async (_id, _signal, chunk) => {
      chunk("before");
      return "disconnected";
    })
    .mockImplementationOnce(async (_id, _signal, chunk) => {
      chunk("after");
      return "disconnected";
    });
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    fireEvent.click(screen.getByRole("button", { name: "shell" }));
    const retry = await screen.findByRole("button", {
      name: i18n.t("chat.backgroundTasks.reloadOutput"),
    });
    retry.focus();
    fireEvent.click(retry);
    const output = await screen.findByText("before … after");
    expect(output).toHaveFocus();
    expect(
      screen.getByText(i18n.t("chat.backgroundTasks.outputGap")),
    ).toBeVisible();
    fireEvent.keyDown(output, { key: "Escape" });
    expect(owner.getSnapshot().output).toBeUndefined();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("keeps keyboard focus during status checks and ignores repeated refresh", async () => {
  const { owner, transport } = setup();
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    const refresh = screen.getByRole("button", {
      name: i18n.t("chat.backgroundTasks.checkStatus"),
    });
    let finish!: () => void;
    transport.list.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = () => resolve({ items: [], unassignedCount: 0 });
        }),
    );
    refresh.focus();
    fireEvent.click(refresh);
    expect(refresh).toBeEnabled();
    expect(refresh).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(refresh);
    expect(transport.list).toHaveBeenCalledTimes(2);
    await act(async () => finish());
    expect(refresh).not.toHaveAttribute("aria-disabled");
    expect(refresh).toHaveFocus();
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("reports ambiguous batch receipts alongside failed reads until the affected task finishes", async () => {
  const { owner, transport } = setup();
  transport.cancel.mockImplementation(async (id) => ({
    status: "accepted",
    tool_call_id: id === "two" ? "other" : id,
  }));
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    fireEvent.click(
      screen.getByRole("button", {
        name: i18n.t("tool.control.bgQueue.cancelAll"),
      }),
    );
    await screen.findByText(i18n.t("chat.backgroundTasks.cancel.unknown"));
    const batch = i18n.t("chat.backgroundTasks.batchFailed");
    expect(await screen.findByText(batch)).toBeVisible();
    expect(
      screen.getByRole("button", {
        name: i18n.t("tool.control.bgQueue.cancelAll"),
      }),
    ).toBeDisabled();
    transport.list.mockRejectedValueOnce(new Error("offline"));
    await act(async () => owner.refresh());
    expect(
      screen.getByText(i18n.t("chat.backgroundTasks.queryFailed")),
    ).toBeVisible();
    expect(screen.getByText(batch)).toBeVisible();
    transport.list.mockResolvedValueOnce({
      items: owner
        .getSnapshot()
        .tasks.map(({ info }) =>
          info.tool_call_id === "two" ? { ...info, status: "completed" } : info,
        ),
      unassignedCount: 0,
    });
    await act(async () => owner.refresh());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(
      screen.getByText(i18n.t("chat.backgroundTasks.cancel.accepted")),
    ).toBeVisible();
    expect(transport.cancel).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
    owner.dispose();
  }
});

it("only retries unsent batch requests and keeps ambiguous receipts visible", async () => {
  const { owner, transport } = setup();
  transport.cancel.mockRejectedValueOnce(
    new BackgroundCancelNotSent(new Error("offline")),
  );
  const view = render(<ConversationBackgroundTasks owner={owner} />);
  try {
    await waitFor(() => expect(owner.getSnapshot().tasks).toHaveLength(3));
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    const all = screen.getByRole("button", {
      name: i18n.t("tool.control.bgQueue.cancelAll"),
    });
    all.focus();
    fireEvent.click(all);
    expect(
      screen.getByRole("button", {
        name: i18n.t("chat.backgroundTasks.checkStatus"),
      }),
    ).toHaveFocus();
    const batch = i18n.t("chat.backgroundTasks.batchFailed");
    await screen.findByText(batch);
    expect(all).toBeEnabled();
    fireEvent.click(all);
    await screen.findByText(i18n.t("chat.backgroundTasks.cancel.accepted"));
    await screen.findByText(batch);
    expect(
      screen.getByText(i18n.t("chat.backgroundTasks.cancel.unknown")),
    ).toBeVisible();
    expect(all).toBeDisabled();
    expect(transport.cancel.mock.calls.map(([id]) => id)).toEqual([
      "one",
      "two",
      "one",
    ]);
  } finally {
    view.unmount();
    owner.dispose();
  }
});
