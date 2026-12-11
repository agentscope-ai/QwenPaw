import {
  render,
  screen,
  within,
  waitFor,
  act,
  fireEvent,
} from "@testing-library/react";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import FilePreview, { getPreviewType, isPreviewable } from "./FilePreview";
import { resolveMarkdownFilePath } from "./markdownFileReferences";
import { workspaceApi } from "../../api/modules/workspace";
import { openExternalLink } from "../../utils/openExternalLink";
import { openHtmlFile } from "../../utils/openHtmlFile";

vi.mock("../../utils/openHtmlFile", () => ({
  openHtmlFile: vi.fn().mockResolvedValue({ opened: true, mode: "native" }),
}));

vi.mock("../../utils/openExternalLink", () => ({
  openExternalLink: vi.fn(),
}));

describe("FilePreview", () => {
  it("renders Markdown tables in a keyboard-accessible scroll container", () => {
    const command = "pytest tests/unit/modes/test_windowed_markdown.py -v";
    render(
      <FilePreview
        filePath="report.md"
        content={`| Command | Result |\n| --- | --- |\n| \`${command}\` | Passed |`}
      />,
    );

    const table = screen.getByRole("table");
    expect(table.parentElement).toHaveAttribute("tabindex", "0");
    expect(within(table).getByRole("cell", { name: command })).toBeVisible();
    expect(within(table).getByRole("cell", { name: "Passed" })).toBeVisible();
  });

  it.each([
    '"memory_tags": [Orion, Vega]',
    "'memory_tags': [Orion, Vega]",
    "defaults: &defaults\n  memory_tags: [Orion, Vega]\n<<: *defaults",
    "memory_tags: [Old]\nmemory_tags: [Orion, Vega]",
  ])("renders one clickable tag row from resolved YAML: %s", (frontmatter) => {
    const onTagClick = vi.fn();
    render(
      <FilePreview
        filePath="memory.md"
        content={`---\n${frontmatter}\n---\nBody`}
        onMemoryTagClick={onTagClick}
      />,
    );
    const tags = screen.getAllByRole("button");
    expect(tags.map((tag) => tag.textContent)).toEqual(["Orion", "Vega"]);
    fireEvent.click(tags[0]);
    expect(onTagClick).toHaveBeenCalledExactlyOnceWith("Orion");
  });
  it("renders individual tags and sends the clicked tag to the workspace", () => {
    const onTagClick = vi.fn();
    render(
      <FilePreview
        filePath="memory.md"
        content={'---\nmemory_tags: ["赵六", "Orion"]\n---\n# Memory'}
        onMemoryTagClick={onTagClick}
      />,
    );
    const tag = screen.getByText("Orion");
    expect(tag.tagName).toBe("BUTTON");
    fireEvent.click(tag);
    expect(onTagClick).toHaveBeenCalledExactlyOnceWith("Orion");
    expect(screen.getByRole("heading", { name: "Memory" })).toBeInTheDocument();
  });

  it("keeps tags readable without a memory navigation context", () => {
    render(
      <FilePreview
        filePath="attachment.md"
        content={"---\nmemory_tags: [Orion]\n---\nText"}
      />,
    );
    expect(screen.getByText("Orion").tagName).toBe("SPAN");
  });

  it("shows memory tags written as a YAML block list", () => {
    render(
      <FilePreview
        filePath="memory.md"
        content={
          "---\nmemory_tags:\n- 赵六\n- 上海示例科技有限公司\n---\n# Memory"
        }
      />,
    );
    const frontmatter = screen.getByLabelText("Front matter");
    expect(frontmatter).toHaveTextContent("赵六");
    expect(frontmatter).toHaveTextContent("上海示例科技有限公司");
  });

  it("keeps math code blocks in the renderable code block controls", () => {
    render(
      <FilePreview
        filePath="formula.md"
        content={["```math", "x^2 + y^2 = z^2", "```"].join("\n")}
      />,
    );

    const tabs = screen.getAllByRole("tab", { hidden: true });
    expect(tabs).toHaveLength(2);
    expect(screen.getByLabelText("common.copy")).toBeInTheDocument();
    expect(screen.getByLabelText("common.download")).toBeInTheDocument();

    (tabs[1] as HTMLButtonElement).click();
    expect(screen.getByRole("tabpanel", { hidden: true })).toHaveTextContent(
      "x^2 + y^2 = z^2",
    );
  });

  it("shows YAML frontmatter as metadata while preserving the body", () => {
    render(
      <FilePreview
        filePath="memory-search.md"
        content={[
          "---",
          "description: Memory Search query guidance",
          "name: memory-search-query-best-practices",
          "---",
          "",
          "## When to Use",
          "",
          "Use this when searching memory.",
        ].join("\n")}
      />,
    );

    const frontmatter = within(screen.getByLabelText("Front matter"));
    expect(frontmatter.getByText("description")).toBeInTheDocument();
    expect(
      frontmatter.getByText("Memory Search query guidance"),
    ).toBeInTheDocument();
    expect(frontmatter.getByText("name")).toBeInTheDocument();
    expect(
      frontmatter.getByText("memory-search-query-best-practices"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { level: 2, name: "When to Use" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Use this when searching memory."),
    ).toBeInTheDocument();
  });
});

describe("FilePreview read-only HTML", () => {
  const dynamicContent = [
    "<!doctype html>",
    '<html><head><meta charset="utf-8">',
    "<style>body { background: #05070f; }</style>",
    '</head><body><div id="root"></div>',
    '<script>document.body.appendChild(document.createElement("canvas"));</script>',
    "</body></html>",
  ].join("\n");

  it.each(["scene.html", "scene.htm"])(
    "shows browser guidance instead of a blank script-generated %s",
    (filePath) => {
      render(<FilePreview filePath={filePath} content={dynamicContent} />);

      expect(screen.queryByTitle("files.htmlPreview")).not.toBeInTheDocument();
      expect(screen.getByRole("status")).toHaveTextContent(
        "files.htmlReadOnlyNotice",
      );
      expect(
        screen.getByRole("button", { name: "files.openHtmlInBrowser" }),
      ).toBeInTheDocument();
    },
  );

  it("opens the original HTML with its workspace context from the fallback", () => {
    const options = {
      filePath: "scene.html",
      content: dynamicContent,
      chatId: "chat-1",
      projectDirOverride: "/project",
      root: "workspace" as const,
      workspaceBacked: true,
    };
    render(<FilePreview {...options} />);

    fireEvent.click(
      screen.getByRole("button", { name: "files.openHtmlInBrowser" }),
    );

    expect(openHtmlFile).toHaveBeenCalledWith(options);
  });

  it("retains static content and explains why its scripts are unavailable", () => {
    const content = [
      "<h1>Sales report</h1>",
      '<button onclick="updateChart()">Update</button>',
      '<input value="report">',
      '<a href="https://example.com" target="_blank">Details</a>',
      '<form action="/submit" method="post"></form>',
      '<meta http-equiv="refresh" content="5">',
      '<p contenteditable="true">Report summary</p>',
      '<script src="chart.js"></script>',
    ].join("\n");
    render(<FilePreview filePath="report.html" content={content} />);

    const frame = screen.getByTitle("files.htmlPreview");
    expect(frame).toHaveAttribute("sandbox", "");
    expect(frame).toHaveAttribute("tabindex", "-1");
    expect(screen.getByRole("status")).toHaveTextContent(
      "files.htmlReadOnlyNotice",
    );
    const document = new DOMParser().parseFromString(
      frame.getAttribute("srcdoc") ?? "",
      "text/html",
    );
    expect(document.querySelector("h1")?.textContent).toBe("Sales report");
    expect(document.querySelector("script")).toBeNull();
    expect(document.querySelector("[onclick]")).toBeNull();
    expect(document.querySelector("meta[http-equiv='refresh']")).toBeNull();
    expect(document.querySelector("[contenteditable]")).toBeNull();
    expect(document.querySelector("button")?.getAttribute("disabled")).toBe("");
    expect(document.querySelector("input")?.getAttribute("disabled")).toBe("");
    expect(document.querySelector("a")?.getAttribute("href")).toBeNull();
    expect(document.querySelector("a")?.getAttribute("target")).toBeNull();
    expect(document.querySelector("form")?.getAttribute("action")).toBeNull();
    expect(document.querySelector("form")?.getAttribute("method")).toBeNull();
  });

  it.each([
    '<script type="application/json">{"name":"report"}</script>',
    '<script type="application/ld+json">{"name":"report"}</script>',
    '<script type="importmap">{"imports":{}}</script>',
    "<template><script>draw()</script></template>",
    "<!-- <script>draw()</script> -->",
  ])("does not warn for inert script markup: %s", (script) => {
    render(
      <FilePreview
        filePath="report.html"
        content={`<h1>Static report</h1>${script}`}
      />,
    );

    expect(screen.getByTitle("files.htmlPreview")).toHaveAttribute(
      "sandbox",
      "",
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it.each([
    '<script src="scene.js"></script>',
    '<script type="module">draw()</script>',
    '<script type="text/javascript">draw()</script>',
    '<script type="application/javascript">draw()</script>',
    '<script type="text/ecmascript">draw()</script>',
    '<div onload="draw()"></div>',
  ])("shows the fallback for executable content: %s", (content) => {
    render(<FilePreview filePath="scene.html" content={content} />);

    expect(screen.getByRole("status")).toHaveTextContent(
      "files.htmlReadOnlyNotice",
    );
    expect(screen.queryByTitle("files.htmlPreview")).not.toBeInTheDocument();
  });

  it.each([
    '<img src="photo.png" alt="Rainy street">',
    '<svg><circle cx="20" cy="20" r="10" /></svg>',
  ])("retains native visual content when scripts are present: %s", (image) => {
    render(
      <FilePreview
        filePath="visual.html"
        content={`${image}<script>enhance()</script>`}
      />,
    );

    expect(screen.getByTitle("files.htmlPreview")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "files.htmlReadOnlyNotice",
    );
  });

  it("preserves a page without scripts as a normal static preview", () => {
    render(
      <FilePreview
        filePath="report.html"
        content="<style>body { color: teal; }</style><h1>Static report</h1>"
      />,
    );

    const frame = screen.getByTitle("files.htmlPreview");
    expect(frame).toHaveAttribute("sandbox", "");
    expect(frame.getAttribute("srcdoc")).toContain("Static report");
    expect(frame.getAttribute("srcdoc")).toContain("color: teal");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("updates between static preview and browser guidance as content changes", () => {
    const { rerender } = render(
      <FilePreview filePath="scene.html" content="<h1>Static report</h1>" />,
    );
    expect(screen.getByTitle("files.htmlPreview")).toBeInTheDocument();

    rerender(<FilePreview filePath="scene.html" content={dynamicContent} />);
    expect(screen.queryByTitle("files.htmlPreview")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toBeInTheDocument();

    rerender(
      <FilePreview filePath="scene.html" content="<h1>Updated report</h1>" />,
    );
    expect(
      screen.getByTitle("files.htmlPreview").getAttribute("srcdoc"),
    ).toContain("Updated report");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// getPreviewType / isPreviewable — regression for #5863
// (Coding session images were not displayed because image files did not
// enable preview mode; the file-type decision must be covered by tests)
// ---------------------------------------------------------------------------
describe("getPreviewType (#5863)", () => {
  it.each([
    ["photo.png", "image"],
    ["photo.jpg", "image"],
    ["photo.JPEG", "image"], // case-insensitive extension
    ["anim.gif", "image"],
    ["pic.webp", "image"],
    ["icon.svg", "image"],
    ["favicon.ico", "image"],
    ["bitmap.bmp", "image"],
  ])("detects image type for %s", (path, expected) => {
    expect(getPreviewType(path)).toBe(expected);
  });

  it("detects pdf / markdown / html / csv types", () => {
    expect(getPreviewType("doc.pdf")).toBe("pdf");
    expect(getPreviewType("README.md")).toBe("markdown");
    expect(getPreviewType("notes.mdx")).toBe("markdown");
    expect(getPreviewType("page.html")).toBe("html");
    expect(getPreviewType("page.htm")).toBe("html");
    expect(getPreviewType("data.csv")).toBe("csv");
  });

  it("returns none for unknown or extensionless paths", () => {
    expect(getPreviewType("script.py")).toBe("none");
    expect(getPreviewType("archive.zip")).toBe("none");
    expect(getPreviewType("Makefile")).toBe("none");
  });

  it("uses only the last extension segment", () => {
    // "notes.md.bak" must NOT be treated as markdown
    expect(getPreviewType("notes.md.bak")).toBe("none");
    expect(getPreviewType("photo.png.tmp")).toBe("none");
  });
});

describe("isPreviewable (#5863)", () => {
  it("returns true for previewable types and false for others", () => {
    expect(isPreviewable("photo.png")).toBe(true);
    expect(isPreviewable("README.md")).toBe(true);
    expect(isPreviewable("script.py")).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// Image preview rendering — regression for A#82584296 (image preview not working)
// When a file has an image extension, FilePreview must render an <img>
// element (after blob loading) rather than falling through to null.
// ---------------------------------------------------------------------------

// Mock dependencies for image preview tests
vi.mock("@/stores/agentStore", () => ({
  useAgentStore: vi.fn(
    (selector?: (s: { selectedAgent: string }) => unknown) =>
      selector
        ? selector({ selectedAgent: "default" })
        : { selectedAgent: "default" },
  ),
}));
vi.mock("@/api/authHeaders", () => ({
  buildAuthHeaders: () => ({
    Authorization: "Bearer test-token",
    "X-Agent-Id": "default",
  }),
}));
vi.mock("@/api/modules/workspace", () => ({
  workspaceApi: {
    getFileDownloadUrl: vi.fn((path: string) => `/api/files/${path}`),
    loadFileChunk: vi.fn(),
  },
}));

describe("FilePreview image rendering (A#82584296)", () => {
  const mockBlobUrl = "blob:http://localhost/fake-blob-id";
  let fetchSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      blob: () =>
        Promise.resolve(new Blob(["fake-image-data"], { type: "image/png" })),
    });
    global.fetch = fetchSpy as unknown as typeof fetch;
    vi.spyOn(URL, "createObjectURL").mockReturnValue(mockBlobUrl);
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  });

  it("renders an <img> element for PNG files after loading", async () => {
    await act(async () => {
      render(<FilePreview filePath="screenshot.png" content="" />);
    });

    await waitFor(() => {
      const img = screen.getByRole("img");
      expect(img).toBeInTheDocument();
      expect(img.getAttribute("src")).toBe(mockBlobUrl);
    });
  });

  it("sets alt text from the filename", async () => {
    await act(async () => {
      render(<FilePreview filePath="photos/vacation.jpg" content="" />);
    });

    await waitFor(() => {
      const img = screen.getByRole("img");
      expect(img.getAttribute("alt")).toBe("vacation.jpg");
    });
  });

  it("shows error state when blob fetch fails", async () => {
    fetchSpy.mockResolvedValue({
      ok: false,
      status: 404,
    });

    await act(async () => {
      render(<FilePreview filePath="missing.png" content="" />);
    });

    // After fetch fails, should not render an <img>
    await waitFor(() => {
      expect(screen.queryByRole("img")).not.toBeInTheDocument();
    });
  });
});

describe("Markdown document-relative paths (#8528)", () => {
  it.each([
    ["docs/a.md", "./b.md", "docs/b.md"],
    ["docs/a.md", "b.md", "docs/b.md"],
    ["docs/nested/a.md", "../b.md", "docs/b.md"],
    ["a.md", "./b.md", "b.md"],
    ["docs\\nested\\a.md", "..\\b.md", "docs/b.md"],
    ["docs/a.md", "./%E5%9B%BE%20%E7%89%87.png", "docs/图 片.png"],
    ["docs/a.md", "./b.md?raw=1#section", "docs/b.md"],
  ])("resolves %s + %s to %s", (filePath, href, expected) => {
    expect(resolveMarkdownFilePath(filePath, href)).toBe(expected);
  });

  it.each([
    "https://example.com/b.md",
    "mailto:team@example.com",
    "/docs/b.md",
    "//example.com/image.png",
    "#section",
    "?raw=1",
    "./invalid%name.md",
    "../../b.md",
  ])("does not resolve %s as a document-relative file", (href) => {
    expect(resolveMarkdownFilePath("docs/a.md", href)).toBeNull();
  });

  it("opens both relative link forms in the current file preview", () => {
    const onOpenFile = vi.fn();
    render(
      <FilePreview
        filePath="docs/a.md"
        content={"[dot](./b.md)\n\n[bare](b.md)"}
        root="workspace"
        workspaceBacked
        onOpenFile={onOpenFile}
      />,
    );

    for (const name of ["dot", "bare"]) {
      const link = screen.getByRole("link", { name });
      expect(link).toHaveAttribute("href", "/api/files/docs/b.md");
      fireEvent.click(link);
    }
    expect(onOpenFile.mock.calls).toEqual([["docs/b.md"], ["docs/b.md"]]);
    expect(workspaceApi.getFileDownloadUrl).toHaveBeenCalledWith(
      "docs/b.md",
      "workspace",
    );
  });

  it("retains non-relative URLs and the external link opener", () => {
    const onOpenFile = vi.fn();
    render(
      <FilePreview
        filePath="docs/a.md"
        content={
          "[external](https://example.com)\n\n[absolute](/docs/b.md)\n\n" +
          "[anchor](#section)\n\n[query](?raw=1)"
        }
        workspaceBacked
        onOpenFile={onOpenFile}
      />,
    );
    expect(screen.getByRole("link", { name: "absolute" })).toHaveAttribute(
      "href",
      "/docs/b.md",
    );
    expect(screen.getByRole("link", { name: "anchor" })).toHaveAttribute(
      "href",
      "#section",
    );
    expect(screen.getByRole("link", { name: "query" })).toHaveAttribute(
      "href",
      "?raw=1",
    );
    fireEvent.click(screen.getByRole("link", { name: "external" }));
    expect(openExternalLink).toHaveBeenCalledWith("https://example.com");
    expect(onOpenFile).not.toHaveBeenCalled();
  });

  it("does not reinterpret historical artifact paths as workspace files", () => {
    const onOpenFile = vi.fn();
    render(
      <FilePreview
        filePath="docs/a.md"
        content="[next](./b.md)"
        binaryUrl="/api/files/preview/historical/a.md"
        workspaceBacked
        onOpenFile={onOpenFile}
      />,
    );
    fireEvent.click(screen.getByRole("link", { name: "next" }));
    expect(onOpenFile).not.toHaveBeenCalled();
  });
});

describe("Markdown relative images (#8528)", () => {
  let fetchSpy: ReturnType<typeof vi.fn>;
  let nextBlob: number;

  beforeEach(() => {
    nextBlob = 0;
    fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      blob: async () => new Blob(["image"], { type: "image/png" }),
    });
    vi.stubGlobal("fetch", fetchSpy);
    vi.spyOn(URL, "createObjectURL").mockImplementation(
      () => `blob:markdown-image-${++nextBlob}`,
    );
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    "![diagram](./image.png)\n\n[next](./b.md)",
    "[![diagram](./image.png)](./b.md)",
  ])(
    "keeps loaded images when the link callback changes: %s",
    async (content) => {
      const firstOpenFile = vi.fn();
      const nextOpenFile = vi.fn();
      const { rerender } = render(
        <FilePreview
          filePath="docs/a.md"
          content={content}
          workspaceBacked
          onOpenFile={firstOpenFile}
        />,
      );
      await waitFor(() =>
        expect(screen.getByRole("img", { name: "diagram" })).toHaveAttribute(
          "src",
          "blob:markdown-image-1",
        ),
      );
      const image = screen.getByRole("img", { name: "diagram" });
      const signal = fetchSpy.mock.calls[0][1].signal;

      rerender(
        <FilePreview
          filePath="docs/a.md"
          content={content}
          workspaceBacked
          onOpenFile={nextOpenFile}
        />,
      );

      expect(fetchSpy).toHaveBeenCalledOnce();
      expect(screen.getByRole("img", { name: "diagram" })).toBe(image);
      expect(image).toHaveAttribute("src", "blob:markdown-image-1");
      expect(signal.aborted).toBe(false);
      expect(URL.revokeObjectURL).not.toHaveBeenCalledWith(
        "blob:markdown-image-1",
      );
      fireEvent.click(screen.getByRole("link"));
      expect(nextOpenFile).toHaveBeenCalledExactlyOnceWith("docs/b.md");
      expect(firstOpenFile).not.toHaveBeenCalled();
    },
  );

  it("loads relative images with the file's root and chat headers", async () => {
    render(
      <FilePreview
        filePath="docs/a.md"
        content={'![diagram](./image.png "Diagram")'}
        root="project:/secondary"
        chatId="chat-1"
        projectDirOverride="/ignored-with-chat"
        workspaceBacked
      />,
    );
    await waitFor(() =>
      expect(screen.getByRole("img", { name: "diagram" })).toHaveAttribute(
        "src",
        "blob:markdown-image-1",
      ),
    );
    expect(workspaceApi.getFileDownloadUrl).toHaveBeenCalledWith(
      "docs/image.png",
      "project:/secondary",
    );
    expect(fetchSpy).toHaveBeenCalledWith("/api/files/docs/image.png", {
      headers: {
        Authorization: "Bearer test-token",
        "X-Agent-Id": "default",
        "X-Chat-Id": "chat-1",
      },
      signal: expect.any(AbortSignal),
    });
    expect(screen.getByRole("img", { name: "diagram" })).toHaveAttribute(
      "title",
      "Diagram",
    );
  });

  it("carries a pending chat's project directory when no chat ID exists", async () => {
    render(
      <FilePreview
        filePath="docs/a.md"
        content="![diagram](./image.png)"
        projectDirOverride={"C:\\Projects\\demo"}
        workspaceBacked
      />,
    );
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    expect(fetchSpy.mock.calls[0][1].headers).toEqual({
      Authorization: "Bearer test-token",
      "X-Agent-Id": "default",
      "X-Session-Project-Dir": "C:\\Projects\\demo",
    });
  });

  it("releases image blobs and cancels requests on replacement and unmount", async () => {
    const { rerender, unmount } = render(
      <FilePreview
        filePath="docs/a.md"
        content="![diagram](./first.png)"
        workspaceBacked
      />,
    );
    await waitFor(() =>
      expect(screen.getByRole("img")).toHaveAttribute(
        "src",
        "blob:markdown-image-1",
      ),
    );
    const firstSignal = fetchSpy.mock.calls[0][1].signal;
    rerender(
      <FilePreview
        filePath="docs/a.md"
        content="![diagram](./second.png)"
        workspaceBacked
      />,
    );
    await waitFor(() =>
      expect(screen.getByRole("img")).toHaveAttribute(
        "src",
        "blob:markdown-image-2",
      ),
    );
    expect(firstSignal.aborted).toBe(true);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:markdown-image-1");
    unmount();
    expect(fetchSpy.mock.calls[1][1].signal.aborted).toBe(true);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:markdown-image-2");
  });

  it("leaves remote and site-absolute images to the browser", () => {
    render(
      <FilePreview
        filePath="docs/a.md"
        content="![remote](https://example.com/image.png)\n\n![site](/image.png)"
        workspaceBacked
      />,
    );
    expect(screen.getByRole("img", { name: "remote" })).toHaveAttribute(
      "src",
      "https://example.com/image.png",
    );
    expect(screen.getByRole("img", { name: "site" })).toHaveAttribute(
      "src",
      "/image.png",
    );
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
