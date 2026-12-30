import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { auditStore } from "../../../../plugins/registry/audit";
import { chatExtensions } from "../../../../plugins/registry/chatExtensions";
import { ConversationComposerControl } from "./ConversationComposerControl";

it.each([
  ["send", undefined],
  ["stop", false],
  ["model", "button"],
] as const)(
  "restores %s on invalid renderer but honors null",
  (target, bad) => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const activate = vi.fn();
    const view = render(
      <ConversationComposerControl
        target={target}
        label={target}
        onActivate={activate}
      >
        <button onClick={activate}>{target}</button>
      </ConversationComposerControl>,
    );
    try {
      act(() => {
        chatExtensions.renderComposerControl("base", target, () => (
          <button>base</button>
        ));
        chatExtensions.renderComposerControl("invalid", target, bad as never);
      });
      fireEvent.click(screen.getByRole("button", { name: target }));
      expect(activate).toHaveBeenCalledOnce();
      act(() => chatExtensions.disposeAll("invalid"));
      expect(screen.getByRole("button", { name: "base" })).toBeVisible();
      act(() => {
        chatExtensions.renderComposerControl("hidden", target, null);
      });
      expect(screen.queryByRole("button")).toBeNull();
    } finally {
      view.unmount();
      for (const id of ["base", "invalid", "hidden"])
        chatExtensions.disposeAll(id);
      errors.mockRestore();
    }
  },
);

it.each(["send", "stop"] as const)(
  "prevents held Enter from reactivating %s after the request settles",
  async (target) => {
    const activate = vi.fn().mockResolvedValue(undefined);
    const view = render(
      <ConversationComposerControl
        target={target}
        label={target}
        onActivate={activate}
      >
        <button onClick={activate}>{target}</button>
      </ConversationComposerControl>,
    );
    const enter = (element: HTMLElement, repeat: boolean) =>
      fireEvent.keyDown(element, { key: "Enter", repeat });
    try {
      const builtin = screen.getByRole("button");
      expect(enter(builtin, false)).toBe(true);
      expect.soft(enter(builtin, true)).toBe(false);
      act(() => {
        chatExtensions.renderComposerControl("keyboard", target, (props) => (
          <>
            <input />
            <button
              onKeyDown={(event) => {
                if (event.key === "Enter") void props.activate();
              }}
            >
              replacement
            </button>
          </>
        ));
      });
      const button = screen.getByRole("button", { name: "replacement" });
      const press = async (repeat: boolean) => {
        await act(async () => {
          enter(button, repeat);
        });
      };
      await press(false);
      await press(true);
      expect(activate).toHaveBeenCalledOnce();
      expect(enter(screen.getByRole("textbox"), true)).toBe(true);
      await press(false);
      expect(activate).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
      chatExtensions.disposeAll("keyboard");
    }
  },
);

it("keeps activation failures out of shared audit details and permits retry", async () => {
  const activate = vi
    .fn()
    .mockRejectedValueOnce(new Error("private query marker"))
    .mockResolvedValue(undefined);
  const entry = chatExtensions.renderComposerControl(
    "audit-control",
    "send",
    ({ activate }) => <button onClick={() => void activate()}>send</button>,
  );
  const view = render(
    <ConversationComposerControl
      target="send"
      label="send"
      onActivate={activate}
    >
      <button>default</button>
    </ConversationComposerControl>,
  );
  try {
    const send = screen.getByRole("button", { name: "send" });
    fireEvent.click(send);
    await screen.findByRole("alert");
    const error = auditStore
      .overrides()
      .find((r) => r.kind === "chat.error" && r.pluginId === "audit-control");
    expect(error?.field).toBe("sender.controls");
    expect(error?.detail).not.toContain("private query marker");
    await act(async () => {
      fireEvent.click(send);
    });
    expect(activate).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).toBeNull();
  } finally {
    view.unmount();
    entry.dispose();
  }
});

it.each(["send", "stop", "model"] as const)(
  "settles %s while its renderer is suspended and allows a retry",
  async (target) => {
    let resume!: () => void;
    const loading = new Promise<void>((resolve) => {
      resume = resolve;
    });
    let suspend = false;
    let settle!: () => void;
    const activate = vi
      .fn()
      .mockResolvedValue(undefined)
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve, reject) => {
            settle = () =>
              target === "stop" ? reject(new Error("denied")) : resolve();
          }),
      );
    let saved!: () => Promise<void>;
    const entry = chatExtensions.renderComposerControl(
      "suspending-control",
      target,
      (props) => {
        if (suspend) throw loading;
        saved = props.activate;
        return (
          <button
            disabled={props.disabled}
            onClick={() => void props.activate()}
          >
            plugin
          </button>
        );
      },
    );
    const control = () => (
      <ConversationComposerControl
        target={target}
        label={target}
        onActivate={activate}
      >
        <button onClick={activate}>builtin</button>
      </ConversationComposerControl>
    );
    const view = render(control());
    try {
      const button = screen.getByRole("button", { name: "plugin" });
      fireEvent.click(button);
      expect(button).toBeDisabled();
      suspend = true;
      view.rerender(control());
      expect(screen.getByRole("button", { name: "builtin" })).toBeVisible();
      await act(async () => settle());
      await act(async () => saved());
      expect(activate).toHaveBeenCalledOnce();
      suspend = false;
      await act(async () => resume());
      const restored = await screen.findByRole("button", { name: "plugin" });
      expect(restored).toBeEnabled();
      if (target === "stop") expect(screen.getByRole("alert")).toBeVisible();
      else expect(screen.queryByRole("alert")).toBeNull();
      await act(async () => {
        fireEvent.click(restored);
      });
      expect(activate).toHaveBeenCalledTimes(2);
      expect(screen.queryByRole("alert")).toBeNull();
    } finally {
      view.unmount();
      entry.dispose();
    }
  },
);

it.each(["send", "stop", "model"] as const)(
  "rejects stale %s clicks on built-in and error fallback controls",
  (target) => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const activate = vi.fn();
    let hide = true;
    const view = render(
      <div
        onClickCapture={() => {
          const other = target === "model" ? "send" : "model";
          chatExtensions.renderComposerControl(
            "hide-control",
            hide ? target : other,
            null,
          );
        }}
      >
        <ConversationComposerControl
          target={target}
          label={target}
          onActivate={activate}
        >
          <button onClick={activate}>builtin</button>
        </ConversationComposerControl>
      </div>,
    );
    try {
      for (const broken of [false, true]) {
        if (broken) {
          act(() => {
            chatExtensions.renderComposerControl(
              "broken-control",
              target,
              () => {
                throw new Error("renderer failed");
              },
            );
          });
        }
        hide = true;
        fireEvent.click(screen.getByRole("button", { name: "builtin" }));
        expect(screen.queryByRole("button")).toBeNull();
        expect.soft(activate).not.toHaveBeenCalled();
        act(() => chatExtensions.disposeAll("hide-control"));
        hide = false;
        activate.mockClear();
        fireEvent.click(screen.getByRole("button", { name: "builtin" }));
        expect(activate).toHaveBeenCalledOnce();
        activate.mockClear();
      }
    } finally {
      view.unmount();
      chatExtensions.disposeAll("hide-control");
      chatExtensions.disposeAll("broken-control");
      errors.mockRestore();
    }
  },
);
