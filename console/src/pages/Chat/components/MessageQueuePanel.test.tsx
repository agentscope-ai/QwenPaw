// @vitest-environment jsdom
import { fireEvent, render, screen, within } from "@testing-library/react";
import { cloneElement } from "react";
import userEvent from "@testing-library/user-event";
import type {
  ButtonHTMLAttributes,
  TextareaHTMLAttributes,
  ReactElement,
  ReactNode,
} from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import MessageQueuePanel, { type QueueItem } from "./MessageQueuePanel";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@agentscope-ai/design", () => ({
  IconButton: ({
    icon,
    iconSize,
    size,
    onClick,
    disabled,
    "aria-label": label,
  }: ButtonHTMLAttributes<HTMLButtonElement> & {
    icon?: ReactElement<{ size?: string | number }>;
    iconSize?: number;
    size?: string;
  }) => (
    <button onClick={onClick} aria-label={label} disabled={disabled}>
      {/* Spark forwards iconSize or the button size to its icon. */}
      {icon && cloneElement(icon, { size: iconSize ?? size })}
    </button>
  ),
}));

vi.mock("antd", () => ({
  Input: {
    TextArea: ({
      defaultValue,
      onBlur,
      onKeyDown,
    }: TextareaHTMLAttributes<HTMLTextAreaElement>) => (
      <textarea
        defaultValue={defaultValue}
        onBlur={onBlur}
        onKeyDown={onKeyDown}
      />
    ),
  },
  Tooltip: ({ children, title }: { children: ReactNode; title: string }) => (
    <span title={title}>{children}</span>
  ),
}));

const item = (status: QueueItem["status"]): QueueItem => ({
  id: status,
  text: `${status} item`,
  status,
  retryCount: 0,
  createdAt: 1,
});

const handlers = {
  onFinishEdit: vi.fn(),
  onRemoveDraftFile: vi.fn(),
  uploadingDraftIds: new Set<string>(),
  onWithdraw: vi.fn(),
  onDelete: vi.fn(),
  onEdit: vi.fn(),
  onReorder: vi.fn(),
  onSendInput: vi.fn(),
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe("MessageQueuePanel actions", () => {
  it("does not revert a peer's draft when an unchanged editor blurs", () => {
    const draft = item("draft");
    const props = { ...handlers, editingDraft: draft };
    const view = render(<MessageQueuePanel {...props} items={[draft]} />);
    const editor = screen.getByRole("textbox");
    view.rerender(
      <MessageQueuePanel
        {...props}
        items={[{ ...draft, text: "peer edit" }]}
      />,
    );
    fireEvent.blur(editor);
    expect(handlers.onEdit).not.toHaveBeenCalled();
    expect(handlers.onFinishEdit).toHaveBeenCalledOnce();
  });

  it("moves a local waiting row without making a host-owned row draggable", () => {
    const first = item("pending");
    const second = { ...first, id: "second", text: "second local" };
    const host = { ...item("sending"), hostInput: "pending" as const };
    const last = { ...first, id: "last", text: "last local" };
    render(
      <MessageQueuePanel {...handlers} items={[first, second, host, last]} />,
    );
    const row = (text: string) =>
      screen.getByText(text).closest("[draggable]")!;
    expect(row(host.text)).toHaveAttribute("draggable", "false");
    expect(
      within(row(host.text) as HTMLElement).queryByTitle("chat.queue.dragSort"),
    ).toBeNull();
    fireEvent.dragStart(row(last.text));
    fireEvent.drop(row(first.text));
    expect(handlers.onReorder).not.toHaveBeenCalled();
    fireEvent.dragStart(row(second.text));
    fireEvent.drop(row(first.text));
    expect(handlers.onReorder).toHaveBeenCalledExactlyOnceWith([
      second,
      first,
      host,
      last,
    ]);
    expect(handlers.onSendInput).not.toHaveBeenCalled();
  });

  it("can change files in an editing or saved draft and preserves empty drafts", async () => {
    const user = userEvent.setup();
    const image = { url: "/first.png", type: "image/png", name: "first.png" };
    const draft = { ...item("draft"), text: "", attachments: [image] };
    const onUploadDraftFiles = vi.fn();
    const props = {
      ...handlers,
      onUploadDraftFiles,
      items: [draft],
    };
    const view = render(<MessageQueuePanel {...props} editingDraft={draft} />);
    const editor = screen.getByRole("textbox");
    await user.type(editor, "unsaved changes");
    await user.click(
      screen.getByRole("button", { name: "common.delete first.png" }),
    );
    expect(editor).toHaveFocus();
    expect(handlers.onRemoveDraftFile).toHaveBeenCalledWith(draft.id, image);
    const file = new File(["replacement"], "second.png", { type: "image/png" });
    const picker =
      view.container.querySelector<HTMLInputElement>('input[type="file"]')!;
    const openPicker = vi.spyOn(picker, "click");
    await user.click(
      screen.getByRole("button", { name: "chat.composer.attach" }),
    );
    expect(openPicker).toHaveBeenCalledOnce();
    expect(editor).toHaveFocus();
    expect(handlers.onFinishEdit).not.toHaveBeenCalled();
    const extra = new File(["document"], "terms.pdf", {
      type: "application/pdf",
    });
    await user.upload(picker, [file, extra]);
    expect(onUploadDraftFiles).toHaveBeenCalledWith(draft.id, [file, extra]);

    view.rerender(
      <MessageQueuePanel {...props} uploadingDraftIds={new Set([draft.id])} />,
    );
    expect(
      screen.getByRole("button", { name: "chat.composer.send" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "chat.queue.delete" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "chat.composer.attach" }),
    ).toBeDisabled();

    view.rerender(<MessageQueuePanel {...props} />);
    expect(
      screen.getByRole("button", { name: "chat.composer.send" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "chat.composer.attach" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "common.delete first.png" }),
    ).toBeEnabled();

    view.rerender(
      <MessageQueuePanel {...props} items={[{ ...draft, attachments: [] }]} />,
    );
    expect(
      screen.getByRole("button", { name: "chat.composer.send" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "chat.queue.edit" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "chat.composer.attach" }),
    ).toBeEnabled();
    view.rerender(
      <MessageQueuePanel {...props} onUploadDraftFiles={undefined} />,
    );
    expect(
      screen.queryByRole("button", { name: "chat.composer.attach" }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "common.delete first.png" }),
    ).toBeEnabled();
  });

  it.each(["pending", "paused"] as const)(
    "offers three pending actions while %s, then locks them after claim",
    (hostInput) => {
      const queued = item("sending");
      const { rerender } = render(
        <MessageQueuePanel {...handlers} items={[{ ...queued, hostInput }]} />,
      );
      expect(
        screen.getByRole("button", { name: "chat.queue.withdraw" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "chat.queue.delete" }),
      ).toBeInTheDocument();
      fireEvent.click(
        screen.getByRole("button", { name: "chat.queue.sendNow" }),
      );
      expect(handlers.onSendInput).toHaveBeenCalledWith({
        ...queued,
        hostInput,
      });
      rerender(
        <MessageQueuePanel
          {...handlers}
          items={[{ ...queued, hostInput: "claimed" }]}
        />,
      );
      expect(
        screen.queryByRole("button", { name: "chat.queue.withdraw" }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "chat.queue.delete" }),
      ).not.toBeInTheDocument();
    },
  );
});

describe("MessageQueuePanel icons", () => {
  it("keeps embedded row actions working with numeric icon sizes", () => {
    const queuedItem = item("pending");
    const { container } = render(
      <MessageQueuePanel {...handlers} items={[queuedItem]} />,
    );

    const icons = container.querySelectorAll("button svg");
    expect(icons).toHaveLength(3);
    for (const icon of icons) {
      expect(icon).toHaveAttribute("width", "13");
      expect(icon).toHaveAttribute("height", "13");
    }

    fireEvent.click(
      within(screen.getByTitle("chat.queue.interruptAndSend")).getByRole(
        "button",
        { name: "chat.queue.sendNow" },
      ),
    );
    expect(handlers.onSendInput).toHaveBeenCalledWith(queuedItem);

    fireEvent.click(
      within(screen.getByTitle("chat.queue.delete")).getByRole("button"),
    );
    expect(handlers.onDelete).toHaveBeenCalledWith(queuedItem.id);

    fireEvent.click(
      screen.getByRole("button", { name: "chat.queue.withdraw" }),
    );
    expect(handlers.onWithdraw).toHaveBeenCalledWith(queuedItem.id);
  });

  it("keeps just Send now, Delete and Edit on a failed item", async () => {
    const failedItem = { ...item("failed"), retryCount: 1 };
    const { container } = render(
      <MessageQueuePanel {...handlers} items={[failedItem]} />,
    );
    expect(container.querySelectorAll("button")).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "chat.queue.sendNow" }));
    expect(handlers.onSendInput).toHaveBeenCalledWith(failedItem);
    fireEvent.click(screen.getByRole("button", { name: "chat.queue.delete" }));
    expect(handlers.onDelete).toHaveBeenCalledWith(failedItem.id);
    fireEvent.click(screen.getByRole("button", { name: "chat.queue.edit" }));
    expect(handlers.onWithdraw).toHaveBeenCalledWith(failedItem.id);
  });
});

describe("MessageQueuePanel theme tokens", () => {
  it("uses semantic status tokens for error and sending states", () => {
    const view = render(
      <MessageQueuePanel {...handlers} items={[item("sending")]} />,
    );

    expect(screen.getByText("sending item")).toHaveStyle({
      color: "var(--app-accent-text)",
    });

    view.rerender(
      <div className="dark-mode">
        <MessageQueuePanel {...handlers} items={[item("failed")]} />
      </div>,
    );

    expect(screen.getByText("failed item")).toHaveStyle({
      color: "var(--app-error-text)",
    });
  });
});
