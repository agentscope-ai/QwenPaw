import {
  act,
  fireEvent,
  render as renderReact,
  screen,
  waitFor,
} from "@testing-library/react";
import { ConfigProvider } from "antd";
import type { ReactElement } from "react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import KnowledgeBatchUpload, {
  knowledgeUploadProblem,
} from "./KnowledgeBatchUpload";
import { ApiRequestError } from "../../api/request";

const render = (ui: ReactElement) =>
  renderReact(ui, {
    wrapper: ({ children }) => (
      <ConfigProvider theme={{ token: { motion: false } }}>
        {children}
      </ConfigProvider>
    ),
  });

it("uploads sequentially and retries only failed files, keeping successful files intact", async () => {
  const user = userEvent.setup();
  const first = new File(["one"], "guide.md", { type: "text/markdown" });
  const second = new File(["two"], "rules.pdf", { type: "application/pdf" });
  let finishFirst!: () => void;
  const upload = vi
    .fn()
    .mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          finishFirst = resolve;
        }),
    )
    .mockRejectedValueOnce(new Error("503"))
    .mockResolvedValueOnce(undefined);
  const changed = vi.fn();
  const close = vi.fn();
  render(
    <KnowledgeBatchUpload
      open
      upload={upload}
      onUploaded={changed}
      onClose={close}
    />,
  );
  await user.upload(screen.getByLabelText("选择多个知识文件"), [first, second]);
  await user.click(screen.getByRole("button", { name: "开始上传（2）" }));
  expect(upload).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: /^关\s*闭$/ })).toBeDisabled();
  await act(async () => finishFirst());
  await waitFor(() =>
    expect(
      screen.getByText("上传失败，请检查网络或文件后重试。"),
    ).toBeVisible(),
  );
  expect(upload.mock.calls.map(([file]) => file.name)).toEqual([
    "guide.md",
    "rules.pdf",
  ]);
  expect(changed).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "重试失败项（1）" }));
  await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
  expect(upload.mock.calls.map(([file]) => file.name)).toEqual([
    "guide.md",
    "rules.pdf",
    "rules.pdf",
  ]);
  expect(screen.getAllByText("已上传")).toHaveLength(2);
  await user.click(screen.getByRole("button", { name: /^完\s*成$/ }));
  expect(close).toHaveBeenCalledOnce();
});

it("accepts drag-and-drop documents and blocks images without sending them to the server", async () => {
  const user = userEvent.setup();
  const upload = vi.fn().mockResolvedValue(undefined);
  const file = new File(["table"], "table.xlsx");
  const image = new File(["image"], "picture.png", { type: "image/png" });
  render(
    <KnowledgeBatchUpload
      open
      upload={upload}
      onUploaded={vi.fn()}
      onClose={vi.fn()}
    />,
  );
  fireEvent.drop(screen.getByRole("button", { name: /拖拽文件到这里/ }), {
    dataTransfer: { files: [file, image, file] },
  });
  await waitFor(() =>
    expect(
      screen.getByText("图片仅保留在对话中，不保存到知识库。"),
    ).toBeVisible(),
  );
  expect(screen.getAllByText("table.xlsx")).toHaveLength(1);
  await user.click(screen.getByRole("button", { name: "开始上传（1）" }));
  await waitFor(() => expect(upload).toHaveBeenCalledOnce());
  expect(upload).toHaveBeenCalledWith(file);
});

it("does not start the next file after leaving the upload scope", async () => {
  const user = userEvent.setup();
  let finish!: () => void;
  const upload = vi.fn(
    () =>
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
  );
  const changed = vi.fn();
  const { unmount } = render(
    <KnowledgeBatchUpload
      open
      upload={upload}
      onUploaded={changed}
      onClose={vi.fn()}
    />,
  );
  await user.upload(screen.getByLabelText("选择多个知识文件"), [
    new File(["1"], "one.txt"),
    new File(["2"], "two.txt"),
  ]);
  await user.click(screen.getByRole("button", { name: "开始上传（2）" }));
  unmount();
  await act(async () => finish());
  expect(upload).toHaveBeenCalledOnce();
  expect(changed).not.toHaveBeenCalled();
});

it("uses an explicit original-upload limit only when supplied and reports server size and permission failures", async () => {
  const user = userEvent.setup();
  expect(
    knowledgeUploadProblem(new File(["123"], "large.pdf")),
  ).toBeUndefined();
  expect(knowledgeUploadProblem(new File(["123"], "large.pdf"), 2)).toContain(
    "上传限制",
  );
  expect(knowledgeUploadProblem(new File(["image"], "picture.JFIF"))).toContain(
    "图片",
  );
  const upload = vi
    .fn()
    .mockRejectedValueOnce(new ApiRequestError("body too large", 413))
    .mockRejectedValueOnce(new ApiRequestError("access denied", 403));
  render(
    <KnowledgeBatchUpload
      open
      upload={upload}
      onUploaded={vi.fn()}
      onClose={vi.fn()}
    />,
  );
  await user.upload(screen.getByLabelText("选择多个知识文件"), [
    new File(["1"], "one.pdf"),
    new File(["2"], "two.pdf"),
  ]);
  await user.click(screen.getByRole("button", { name: "开始上传（2）" }));
  await waitFor(() =>
    expect(
      screen.getByText("文件超过平台上传限制，请减小文件后重试。"),
    ).toBeVisible(),
  );
  expect(screen.getByText("没有上传权限，请联系知识库负责人。")).toBeVisible();
});
