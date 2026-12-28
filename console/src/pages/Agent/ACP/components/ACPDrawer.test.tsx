import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { Form } from "@agentscope-ai/design";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ACPDrawer } from "./ACPDrawer";
vi.mock("@agentscope-ai/design", async () =>
  vi.importActual<typeof import("antd")>("antd"),
);
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
const confirm = vi.hoisted(() => vi.fn());
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { destroy: vi.fn(), error: vi.fn() },
    modal: { confirm },
  }),
}));
vi.mock("@/components/interaction/SettingsDrawer", () => ({
  SettingsDrawer: ({
    children,
    footer,
    onClose,
  }: {
    children: React.ReactNode;
    footer: React.ReactNode;
    onClose: () => void;
  }) => (
    <div role="dialog">
      <button onClick={onClose}>Close editor</button>
      {children}
      {footer}
    </div>
  ),
}));
function Fixture({
  onClose,
  onSubmit,
  isCreateMode = false,
}: {
  onClose: () => void;
  onSubmit: () => Promise<boolean>;
  isCreateMode?: boolean;
}) {
  const [form] = Form.useForm();
  const initialValues = {
    agentKey: "preset",
    command: "node",
    enabled: false,
    trusted: false,
    args: [],
    env: {},
    tool_parse_mode: "call_title" as const,
    stdio_buffer_limit_bytes: 1048576,
  };
  return (
    <ACPDrawer
      open
      activeKey="preset"
      isCreateMode={isCreateMode}
      form={form}
      saving={false}
      onClose={onClose}
      onSubmit={onSubmit}
      initialValues={initialValues}
    />
  );
}
describe("ACP connection editor", () => {
  beforeEach(() => vi.clearAllMocks());
  it("retries a rejected edit with the same draft and announces the acknowledged save", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(true);
    render(<Fixture onClose={vi.fn()} onSubmit={onSubmit} />);
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("acp.autoSaveHint");
    const command = document.querySelector("input#command")!;
    fireEvent.change(command, { target: { value: "updated" } });
    expect(status).toHaveTextContent("common.saving");
    fireEvent.submit(document.querySelector("form")!);
    fireEvent.click(
      await screen.findByRole("button", { name: "common.retry" }),
    );
    await waitFor(() => expect(status).toHaveTextContent("acp.configSaved"));
    expect(status).toHaveFocus();
    expect(command).toHaveValue("updated");
    expect(onSubmit).toHaveBeenCalledTimes(2);
    expect(onSubmit.mock.calls[1][0]).toEqual(onSubmit.mock.calls[0][0]);
  });

  it("does not report a late success as saving the next draft", async () => {
    let finish!: (saved: boolean) => void;
    const onSubmit = vi
      .fn()
      .mockReturnValueOnce(
        new Promise<boolean>((resolve) => {
          finish = resolve;
        }),
      )
      .mockResolvedValueOnce(false);
    render(<Fixture onClose={vi.fn()} onSubmit={onSubmit} />);
    const command = document.querySelector("input#command")!;
    fireEvent.change(command, { target: { value: "first" } });
    fireEvent.submit(document.querySelector("form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    fireEvent.change(command, { target: { value: "second" } });
    await act(async () => finish(true));
    await screen.findByRole("button", { name: "common.retry" });
    expect(screen.getByRole("status")).toHaveTextContent(
      "common.autoSaveFailed",
    );
    expect(onSubmit).toHaveBeenLastCalledWith(
      expect.objectContaining({ command: "second" }),
    );
    expect(command).toHaveValue("second");
  });

  it("keeps a failed save open and exposes the trusted-execution explanation", async () => {
    const onClose = vi.fn(),
      onSubmit = vi.fn().mockResolvedValue(false);
    render(<Fixture onClose={onClose} onSubmit={onSubmit} />);
    expect(screen.getByText("acp.trustedHelp")).toBeInTheDocument();
    fireEvent.change(document.querySelector("input#command")!, {
      target: { value: "updated-command" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Close editor" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onClose).not.toHaveBeenCalled();
    await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
    await act(async () => confirm.mock.calls[0][0].onOk());
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("reveals an invalid advanced field on submit and preserves exact bytes", async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(<Fixture isCreateMode onClose={vi.fn()} onSubmit={onSubmit} />);
    expect(screen.queryByText("acp.autoSaveHint")).toBeNull();
    const form = document.querySelector("form")!;
    const env = document.getElementById("envText")!;
    const input = document.getElementById("stdio_buffer_limit_bytes")!;
    fireEvent.change(input, { target: { value: "1025" } });
    fireEvent.blur(input);
    fireEvent.change(env, { target: { value: "invalid" } });
    fireEvent.submit(form);
    await waitFor(() =>
      expect(
        screen.getByText("common.advancedSettings").closest("[aria-expanded]"),
      ).toHaveAttribute("aria-expanded", "true"),
    );
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.change(env, { target: { value: "MODE=test" } });
    fireEvent.submit(form);
    await waitFor(() =>
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          stdio_buffer_limit_bytes: 1025,
          envText: "MODE=test",
        }),
      ),
    );
  });

  it("can discard an edit with a missing command", async () => {
    const onClose = vi.fn();
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(<Fixture onClose={onClose} onSubmit={onSubmit} />);
    fireEvent.change(document.querySelector("input#command")!, {
      target: { value: "" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Close editor" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
    await act(async () => confirm.mock.calls[0][0].onOk());
    expect(onClose).toHaveBeenCalledOnce();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("closes a new draft without validation or creating a connection", async () => {
    const onClose = vi.fn();
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(<Fixture isCreateMode onClose={onClose} onSubmit={onSubmit} />);
    fireEvent.change(document.querySelector("input#command")!, {
      target: { value: "" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Close editor" }));
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(onSubmit).not.toHaveBeenCalled();
    expect(confirm).not.toHaveBeenCalled();
  });
});
