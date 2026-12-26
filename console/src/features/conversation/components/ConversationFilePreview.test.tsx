import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import "../../../i18n";
import { lazyWithRetry } from "../../../utils/lazyWithRetry";
import { ReadOnlyPreview } from "./ReadOnlyPreview";
import { ConversationFilePreview } from "./ConversationFilePreview";
afterEach(() => vi.unstubAllGlobals());
it("fetches artifacts without global auth headers and ignores a late result from another file", async () => {
  let resolveOld!: (response: Response) => void;
  const fetcher = vi
    .fn()
    .mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveOld = resolve;
        }),
    )
    .mockResolvedValue(
      new Response("current file", {
        headers: { "Content-Type": "text/plain" },
      }),
    );
  vi.stubGlobal("fetch", fetcher);
  const onReadResult = vi.fn();
  const props = {
    onReadResult,
  };
  const view = render(
    <ConversationFilePreview
      {...props}
      file={{
        url: "https://example.com/old.txt",
        path: "old.txt",
        name: "old.txt",
      }}
    />,
  );
  const signal = fetcher.mock.calls[0][1].signal as AbortSignal;
  view.rerender(
    <ConversationFilePreview
      {...props}
      file={{
        url: "https://example.com/current.txt",
        path: "current.txt",
        name: "current.txt",
      }}
    />,
  );
  await screen.findByText("current file");
  expect(signal.aborted).toBe(true);
  const cancel = vi.fn();
  await act(async () =>
    resolveOld(new Response(new ReadableStream({ cancel }))),
  );
  expect(cancel).toHaveBeenCalledOnce();
  expect(screen.queryByText("obsolete file")).toBeNull();
  expect(onReadResult).toHaveBeenCalledExactlyOnceWith("loaded");
  for (const [, options] of fetcher.mock.calls)
    expect(options).not.toHaveProperty("headers");
});
it("retries a failed load and sandboxes HTML without scripts", async () => {
  const fetcher = vi
    .fn()
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue(
      new Response("<h1>Preview</h1><script>alert(1)</script>"),
    );
  vi.stubGlobal("fetch", fetcher);
  const onReadResult = vi.fn();
  const view = render(
    <ConversationFilePreview
      onReadResult={onReadResult}
      file={{
        url: "https://example.com/report.html",
        path: "report.html",
        name: "report.html",
      }}
    />,
  );
  await screen.findByRole("alert");
  expect(onReadResult).toHaveBeenCalledExactlyOnceWith("failed");
  fireEvent.click(screen.getByRole("button", { name: /重试|retry/i }));
  await waitFor(() =>
    expect(view.container.querySelector("iframe")).toHaveAttribute(
      "sandbox",
      "",
    ),
  );
  expect(onReadResult.mock.calls).toEqual([["failed"], ["loaded"]]);
  expect(view.container.querySelector("iframe")).toHaveAttribute(
    "srcdoc",
    "<h1>Preview</h1><script>alert(1)</script>",
  );
});

it.each(["png", "txt"])(
  "preserves the resolved same-origin %s preview and download URL",
  async (ext) => {
    const name = "图 #1." + ext;
    const url =
      "/api/files/preview/media/" +
      encodeURIComponent(name) +
      "?token=demo%2Btest";
    const fetcher = vi.fn(async () => new Response("preview text"));
    vi.stubGlobal("fetch", fetcher);
    render(
      <ConversationFilePreview file={{ name, path: "/media/" + name, url }} />,
    );
    const expected = new URL(url, document.baseURI).href;
    if (ext === "png") {
      expect(screen.getByRole("img", { name })).toHaveProperty("src", expected);
      expect(fetcher).not.toHaveBeenCalled();
    } else {
      await screen.findByText("preview text");
      expect(fetcher).toHaveBeenCalledWith(url, expect.anything());
    }
    expect(screen.getByRole("link", { name })).toHaveProperty("href", expected);
  },
);

it("shows one image download before failure, during recovery and after retry", () => {
  const file = {
    url: "https://example.org/logo.png",
    path: "logo.png",
    name: "logo.png",
  };
  render(<ConversationFilePreview file={file} />);
  const checkDownload = () => {
    expect(screen.getByRole("link", { name: file.name })).toHaveAttribute(
      "href",
      file.url,
    );
    expect(
      screen.getByRole("button", { name: /下载|download/i }),
    ).toBeEnabled();
  };
  checkDownload();
  fireEvent.error(screen.getByRole("img", { name: file.name }));
  checkDownload();
  fireEvent.click(screen.getByRole("button", { name: /重试|retry/i }));
  expect(screen.getByRole("img", { name: file.name })).toHaveAttribute(
    "src",
    file.url,
  );
  checkDownload();
});

it("retries a rejected preview import without unmounting the surrounding history", async () => {
  const load = vi
    .fn(async () => ({ default: () => <div>preview ready</div> }))
    .mockRejectedValueOnce(
      new TypeError("Failed to fetch dynamically imported module"),
    );
  const Preview = lazyWithRetry(load);
  const view = render(
    <>
      <article>retained history</article>
      <ReadOnlyPreview
        identity="report.txt"
        pending="loading preview"
        onClose={vi.fn()}
      >
        <Preview />
      </ReadOnlyPreview>
    </>,
  );
  const history = screen.getByRole("article");
  await screen.findByRole("alert");
  expect(load).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: /重试|Retry/ }));
  expect(await screen.findByText("preview ready")).toBeVisible();
  expect(screen.getByRole("article")).toBe(history);
  expect(load).toHaveBeenCalledTimes(2);
  view.unmount();
});

it.each([200, 404])(
  "releases an unread binary response without masking HTTP %i",
  async (status) => {
    const cancel = vi.fn().mockRejectedValue(new Error("cleanup failed"));
    const fetcher = vi.fn().mockResolvedValue(
      new Response(new ReadableStream({ cancel }), {
        status,
        headers: { "Content-Type": "application/octet-stream" },
      }),
    );
    vi.stubGlobal("fetch", fetcher);
    const file = {
      name: "example.bin",
      path: "example.bin",
      url: "https://example.org/example.bin",
    };
    const onReadResult = vi.fn();
    render(<ConversationFilePreview file={file} onReadResult={onReadResult} />);
    await waitFor(() =>
      expect(onReadResult).toHaveBeenCalledExactlyOnceWith(
        status === 200 ? "loaded" : "failed",
      ),
    );
    expect(fetcher).toHaveBeenCalledOnce();
    expect(cancel).toHaveBeenCalledOnce();
    expect(Boolean(screen.queryByRole("alert"))).toBe(status === 404);
    expect(screen.getByRole("link", { name: file.name })).toHaveAttribute(
      "href",
      file.url,
    );
  },
);
