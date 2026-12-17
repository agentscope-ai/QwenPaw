/**
 * Tests for MediaPreview error handling.
 *
 * Covers the streaming race where the preview is first probed with a
 * relative param path (404) and the tool result later provides an
 * absolute URL — the stale error must be cleared.
 */
// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("@agentscope-ai/chat", () => {
  throw new Error("Shared tool cards must not import the legacy SDK");
});

vi.mock("@agentscope-ai/design", () => ({
  Audio: () => (
    <div data-testid="audio">
      <div className="spark-media-player-controller">
        <button type="button" data-testid="play-button">
          play
        </button>
        <button type="button" data-testid="volume-button">
          volume
        </button>
        <span>00:00</span>
        <div className="spark-media-progress-container" />
        <span>00:00</span>
      </div>
    </div>
  ),
  Video: ({ onError }: { onError: () => void }) => (
    <video data-testid="video" onError={onError} />
  ),
}));

const { translate } = vi.hoisted(() => ({
  translate: (key: string, opts?: { defaultValue?: string }) =>
    opts && "defaultValue" in opts ? opts.defaultValue ?? "" : key,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: translate,
  }),
}));

import MediaPreview from "./MediaPreview";
import { LegacyToolRenderers } from "./ToolDetailContext";

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

function mockFetchByUrl(responses: Record<string, number>) {
  fetchMock.mockImplementation(async (url: string) => {
    const status = responses[url] ?? 200;
    return {
      ok: status === 200,
      status,
      json: async () => ({ detail: status === 404 ? "NOT_FOUND" : "" }),
    };
  });
}

describe("MediaPreview error state", () => {
  it("ignores late video diagnostics after changing the preview", async () => {
    let finish!: (response: Response) => void;
    fetchMock.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
    );
    const video = (url: string) => (
      <MediaPreview media={{ type: "video", url, name: "clip.mp4" }} />
    );
    const view = render(video("/old"));
    fireEvent.error(screen.getByTestId("video"));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    view.rerender(video("/new"));
    await act(async () => {
      finish(new Response("{}", { status: 404 }));
    });
    expect(screen.getByTestId("video")).toBeVisible();
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true);
  });

  it("isolates previews that reuse a URL with a different media type", async () => {
    let finish!: (response: Response) => void;
    fetchMock.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
    );
    const view = render(
      <MediaPreview media={{ type: "video", url: "/same", name: "clip" }} />,
    );
    fireEvent.error(screen.getByTestId("video"));
    const previousSignal = fetchMock.mock.calls[0][1].signal;

    view.rerender(
      <MediaPreview media={{ type: "audio", url: "/same", name: "clip" }} />,
    );
    await act(async () => finish(new Response("{}", { status: 404 })));

    expect(screen.getByTestId("audio")).toBeVisible();
    expect(
      screen.queryByText("preview.error.NOT_FOUND"),
    ).not.toBeInTheDocument();
    expect(previousSignal.aborted).toBe(true);
  });

  it("releases pending file probes on each replacement and unmount", () => {
    fetchMock.mockImplementation(() => new Promise(() => {}));
    const preview = (id: number) => (
      <MediaPreview
        media={{ type: "file", url: "/doc/" + id, name: "doc.txt" }}
      />
    );
    const view = render(preview(0));
    for (let i = 1; i < 100; i++) view.rerender(preview(i));
    view.unmount();
    expect(fetchMock).toHaveBeenCalledTimes(100);
    for (const [, options] of fetchMock.mock.calls)
      expect(options.signal.aborted).toBe(true);
  });

  it("shows a download action for audio previews", () => {
    render(
      <MediaPreview
        media={{
          url: "/api/files/preview/media.audio",
          name: "media.audio",
          type: "audio",
        }}
      />,
    );

    expect(
      screen.getByRole("button", { name: "common.download" }),
    ).toBeInTheDocument();
  });

  it.each(["image", "video"] as const)(
    "does not show a download action for %s previews",
    (type) => {
      render(
        <MediaPreview
          media={{
            url: `/api/files/preview/media.${type}`,
            name: `media.${type}`,
            type,
          }}
        />,
      );

      expect(
        screen.queryByRole("button", { name: "common.download" }),
      ).not.toBeInTheDocument();
    },
  );

  it("keeps the failure compact until its details are opened", async () => {
    mockFetchByUrl({ "/api/files/preview/file1.txt": 404 });

    render(
      <MediaPreview
        media={{
          url: "/api/files/preview/file1.txt",
          name: "file1.txt",
          type: "file",
        }}
      />,
    );

    const trigger = await screen.findByRole("button", {
      expanded: false,
      name: /file1.txt/,
    });
    const details = screen.getByText("preview.error.NOT_FOUND");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("preview.unavailable")).toBeVisible();
    expect(details).not.toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(details).toBeVisible();
    expect(
      document.getElementById(trigger.getAttribute("aria-controls")!),
    ).toContainElement(details);

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(details).not.toBeVisible();
  });

  it("supports keyboard activation and a hover hint", async () => {
    const user = userEvent.setup();
    mockFetchByUrl({ "/api/files/preview/file1.txt": 404 });
    render(
      <MediaPreview
        media={{
          url: "/api/files/preview/file1.txt",
          name: "file1.txt",
          type: "file",
        }}
      />,
    );

    const trigger = await screen.findByRole("button", {
      expanded: false,
      name: /file1.txt/,
    });
    await user.hover(trigger);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "preview.showDetails",
    );
    expect(trigger).toHaveAttribute("aria-expanded", "false");

    await user.unhover(trigger);
    await user.tab();
    expect(trigger).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByText("preview.error.NOT_FOUND")).toBeVisible();
    await user.keyboard(" ");
    expect(screen.getByText("preview.error.NOT_FOUND")).not.toBeVisible();
  });

  it("shows the full filename inside the expanded details", async () => {
    const filename = "很长的文件名_browser_screenshot_2815ac68.png";
    mockFetchByUrl({ "/api/files/preview/missing.png": 404 });
    render(
      <MediaPreview
        media={{
          url: "/api/files/preview/missing.png",
          name: filename,
          type: "file",
        }}
      />,
    );

    fireEvent.click(
      await screen.findByRole("button", {
        expanded: false,
        name: new RegExp(filename),
      }),
    );
    expect(screen.getAllByText(filename)).toHaveLength(2);
    expect(screen.getAllByText(filename)[1]).toBeVisible();
  });

  it("clears a stale error once the media URL changes to a valid one", async () => {
    mockFetchByUrl({
      "/api/files/preview/file1.txt": 404,
      "/api/files/preview/abs/path/file1.txt": 200,
    });

    const { rerender } = render(
      <MediaPreview
        media={{
          url: "/api/files/preview/file1.txt",
          name: "file1.txt",
          type: "file",
        }}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("preview.error.NOT_FOUND")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /file1.txt/ }));
    expect(screen.getByText("preview.error.NOT_FOUND")).toBeVisible();

    // Tool result arrives with the resolved absolute path
    rerender(
      <MediaPreview
        media={{
          url: "/api/files/preview/abs/path/file1.txt",
          name: "file1.txt",
          type: "file",
        }}
      />,
    );

    await waitFor(() => {
      expect(
        screen.queryByText("preview.error.NOT_FOUND"),
      ).not.toBeInTheDocument();
    });
    expect(
      screen.getByRole("button", { name: "file1.txt" }),
    ).toBeInTheDocument();

    rerender(
      <MediaPreview
        media={{
          url: "/api/files/preview/file1.txt",
          name: "file1.txt",
          type: "file",
        }}
      />,
    );
    expect(
      await screen.findByRole("button", { expanded: false, name: /file1.txt/ }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("preview.error.NOT_FOUND")).not.toBeVisible();
  });

  it("retries a failed file preview using the same URL", async () => {
    fetchMock
      .mockResolvedValueOnce({
        ok: false,
        status: 404,
        json: async () => ({ detail: "NOT_FOUND" }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: null,
      });
    render(
      <MediaPreview
        media={{
          url: "/api/files/preview/file1.txt",
          name: "file1.txt",
          type: "file",
        }}
      />,
    );

    fireEvent.click(
      await screen.findByRole("button", {
        expanded: false,
        name: /file1.txt/,
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));

    await waitFor(() => {
      expect(
        screen.queryByText("preview.error.NOT_FOUND"),
      ).not.toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "file1.txt" })).toBeVisible();
  });

  it("retries a failed video player using the same URL", async () => {
    mockFetchByUrl({ "/clip.mp4": 404 });
    render(
      <MediaPreview
        media={{ url: "/clip.mp4", name: "clip.mp4", type: "video" }}
      />,
    );

    fireEvent.error(screen.getByTestId("video"));
    fireEvent.click(
      await screen.findByRole("button", {
        expanded: false,
        name: /clip\.mp4/,
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));

    expect(screen.getByTestId("video")).toBeVisible();
    expect(
      screen.queryByText("preview.error.NOT_FOUND"),
    ).not.toBeInTheDocument();
  });

  it("keeps a native keyboard trigger in the legacy chat", async () => {
    mockFetchByUrl({});
    const open = vi.fn();
    const user = userEvent.setup();
    const legacy = { markdown: () => null };
    render(
      <LegacyToolRenderers.Provider value={legacy}>
        <MediaPreview
          media={{ name: "focus.txt", url: "/focus.txt", type: "file" }}
          onFileOpen={open}
        />
      </LegacyToolRenderers.Provider>,
    );
    await user.tab();
    const trigger = screen.getByRole("button", { name: "focus.txt" });
    expect(trigger).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(open).toHaveBeenCalledWith(trigger);
  });

  it("opens a file card in Preview without downloading it", async () => {
    mockFetchByUrl({ "/api/files/preview/hello.txt": 200 });
    const onFileOpen = vi.fn();

    render(
      <MediaPreview
        media={{
          url: "/api/files/preview/hello.txt",
          name: "hello.txt",
          type: "file",
        }}
        onFileOpen={onFileOpen}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "hello.txt" }),
      ).toBeInTheDocument();
    });
    const button = screen.getByRole("button", { name: "hello.txt" });
    button.focus();
    await userEvent.keyboard("{Enter}");
    expect(onFileOpen).toHaveBeenCalledWith(button);
    expect(onFileOpen).toHaveBeenCalledTimes(1);
  });
});
