import type { ComponentProps } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import i18n from "../../../i18n";
import type FilesDrawer from "../../files-workspace/FilesDrawer";
import { ConversationWorkspace } from "./ConversationWorkspace";
import { resolveWorkspaceMention } from "../transport/workspaceMention";
import { conversationActivity } from "../../conversation-host/activityGate";
const drawer = vi.hoisted(() => vi.fn());

vi.mock("../../files-workspace/FilesDrawer", () => ({
  default: (props: ComponentProps<typeof FilesDrawer>) => {
    drawer(props);
    return (
      <>
        <button
          onClick={() =>
            props.onMention?.({
              source: "workspace",
              path: "file.ts",
              root: "project:/extra",
            })
          }
        >
          Reference
        </button>
        <button onClick={() => props.dispatch({ type: "CLOSE" })}>Close</button>
      </>
    );
  },
}));
vi.mock("../transport/workspaceMention", () => ({
  resolveWorkspaceMention: vi.fn(),
}));
afterEach(() => vi.resetAllMocks());
const scope = {
  kind: "session" as const,
  agentId: "A",
  sessionId: "next-local",
  chatId: "canonical",
};

it("holds a directory lease beyond panel close and rejects its stale control", () => {
  const view = render(
    <ConversationWorkspace
      scope={scope}
      trigger={null}
      onInsert={vi.fn()}
      onClose={vi.fn()}
    />,
  );
  const begin = drawer.mock.lastCall?.[0].beginWorkspaceMutation;
  const release = begin();
  expect(release).toBeTypeOf("function");
  try {
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
    expect(conversationActivity.begin(scope, "prepare")).toBeNull();
    fireEvent.click(screen.getByText("Close"));
    expect(begin()).toBeNull();
    view.unmount();
    expect(conversationActivity.tryFreeze(scope)).toBeNull();
  } finally {
    release?.();
    view.unmount();
  }
  const permit = conversationActivity.tryFreeze(scope);
  expect(permit).not.toBeNull();
  permit?.release();
});

it("blocks switching during scoped resolution and keeps the panel open on editor rejection", async () => {
  let resolve!: (text: string) => void;
  vi.mocked(resolveWorkspaceMention)
    .mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    )
    .mockResolvedValue("@ /extra/file.ts ");
  const onInsert = vi.fn().mockReturnValue(true);
  const onClose = vi.fn();
  const view = render(
    <ConversationWorkspace
      scope={scope}
      trigger={null}
      onInsert={onInsert}
      onClose={onClose}
    />,
  );
  try {
    fireEvent.click(screen.getByText("Reference"));
    expect(
      conversationActivity.tryFreeze({ agentId: "A", chatId: "canonical" }),
    ).toBeNull();
    expect(resolveWorkspaceMention).toHaveBeenCalledWith(
      { source: "workspace", path: "file.ts", root: "project:/extra" },
      scope,
      expect.any(AbortSignal),
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      i18n.t("files.mentionPreparing"),
    );
    await act(async () => resolve("@ /extra/file.ts "));
    expect(onInsert).toHaveBeenCalledExactlyOnceWith("@ /extra/file.ts ");
    expect(onClose).not.toHaveBeenCalled();
    const permit = conversationActivity.tryFreeze({
      agentId: "A",
      chatId: "canonical",
    });
    expect(permit).not.toBeNull();
    permit?.release();
    onInsert.mockReturnValue(false);
    fireEvent.click(screen.getByText("Reference"));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      i18n.t("files.mentionUnavailable"),
    );
    expect(onClose).not.toHaveBeenCalled();
  } finally {
    view.unmount();
  }
});

it.each(["close", "unmount", "scope"])(
  "aborts on %s and never writes a late reference",
  async (change) => {
    let resolve!: (text: string) => void;
    vi.mocked(resolveWorkspaceMention).mockReturnValue(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const onInsert = vi.fn();
    const props = { scope, trigger: null, onInsert, onClose: vi.fn() };
    const view = render(<ConversationWorkspace {...props} />);
    try {
      fireEvent.click(screen.getByText("Reference"));
      const signal = vi.mocked(resolveWorkspaceMention).mock.calls[0][2];
      if (change === "close") fireEvent.click(screen.getByText("Close"));
      else if (change === "unmount") view.unmount();
      else
        view.rerender(
          <ConversationWorkspace
            {...props}
            scope={{ ...scope, agentId: "B" }}
          />,
        );
      expect(signal.aborted).toBe(true);
      await act(async () => resolve("late"));
      expect(onInsert).not.toHaveBeenCalled();
      const permit = conversationActivity.tryFreeze({
        agentId: "A",
        chatId: "canonical",
      });
      expect(permit).not.toBeNull();
      permit?.release();
    } finally {
      view.unmount();
    }
  },
);

it.each(["closed", "directory", "round trip"])(
  "rejects retained drawer callbacks after the workspace changes (%s)",
  async (change) => {
    const insert = vi.fn(() => true);
    const close = vi.fn();
    const panel = (dir: string) => (
      <ConversationWorkspace
        scope={{ ...scope, chatId: undefined, projectDirOverride: dir }}
        trigger={null}
        onInsert={insert}
        onClose={close}
      />
    );
    const view = render(panel("/first"));
    const stale = drawer.mock.lastCall![0] as ComponentProps<
      typeof FilesDrawer
    >;
    const target = { source: "workspace" as const, path: "file.ts" };
    const resolver = vi.mocked(resolveWorkspaceMention);
    let finish!: (value: string) => void;
    resolver.mockResolvedValue("stale");
    try {
      if (change === "closed") fireEvent.click(screen.getByText("Close"));
      else {
        view.rerender(panel("/second"));
        if (change === "round trip") view.rerender(panel("/first"));
        const release = stale.beginWorkspaceMutation!();
        release?.();
        expect(release).toBeNull();
        resolver.mockReturnValueOnce(
          new Promise((done) => {
            finish = done;
          }),
        );
        fireEvent.click(screen.getByText("Reference"));
      }
      await act(async () => {
        expect(await stale.onMention!(target)).toBe(false);
        stale.dispatch({ type: "CLOSE" });
      });
      expect(insert).not.toHaveBeenCalled();
      if (change === "closed") {
        expect(resolver).not.toHaveBeenCalled();
        expect(close).toHaveBeenCalledOnce();
      } else {
        expect(close).not.toHaveBeenCalled();
        expect(resolver).toHaveBeenCalledOnce();
        expect(resolver.mock.calls[0][2].aborted).toBe(false);
        await act(async () => finish("@ current "));
        expect(insert).toHaveBeenCalledExactlyOnceWith("@ current ");
      }
    } finally {
      view.unmount();
    }
  },
);

it("reports a pending settings change without starting a reference read", () => {
  const view = render(
    <ConversationWorkspace
      scope={scope}
      trigger={null}
      onInsert={vi.fn()}
      onClose={vi.fn()}
    />,
  );
  const lease = conversationActivity.begin(scope, "agent-settings");
  try {
    fireEvent.click(screen.getByText("Reference"));
    expect(screen.getByRole("alert")).toHaveTextContent(
      i18n.t("chat.versionSwitch.busy"),
    );
    expect(resolveWorkspaceMention).not.toHaveBeenCalled();
  } finally {
    lease?.release();
    view.unmount();
  }
});

it.each(["prepare", "agent-settings"] as const)(
  "releases %s when a subscriber immediately closes the panel",
  (kind) => {
    const view = render(
      <ConversationWorkspace
        scope={scope}
        trigger={null}
        onInsert={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    const controls = drawer.mock.lastCall![0] as ComponentProps<
      typeof FilesDrawer
    >;
    const unsubscribe = conversationActivity.subscribe(() => {
      if (conversationActivity.getOperations(scope).includes(kind))
        controls.dispatch({ type: "CLOSE" });
    });
    try {
      if (kind === "prepare") fireEvent.click(screen.getByText("Reference"));
      else expect(controls.beginWorkspaceMutation!()).toBeNull();
      expect(resolveWorkspaceMention).not.toHaveBeenCalled();
      expect(conversationActivity.getOperations(scope)).toEqual([]);
    } finally {
      unsubscribe();
      view.unmount();
    }
  },
);
