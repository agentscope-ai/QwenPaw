// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) =>
      ({
        "files.artifactCreated": "已新增",
        "files.artifactModified": "已修改",
        "files.artifactSent": "已发送",
        "files.artifactsCollapse": "收起",
        "files.artifactsExpand": "展开更多",
      })[key] ?? key,
  }),
}));

import ResponseArtifactList from "./ResponseArtifactList";

function successfulFileIo(path: string, name = "write_file") {
  return [
    {
      id: `result-${path}`,
      type: "tool_call_output",
      status: "completed",
      content: [
        {
          data: {
            call_id: `call-${path}`,
            name,
            arguments: JSON.stringify({ file_path: path }),
          },
        },
        { data: { call_id: `call-${path}`, state: "success" } },
      ],
    },
  ];
}

function batch(actions: unknown, output: unknown, state = "success") {
  const name = "run_tool_batch";
  const call_id = "batch";
  return {
    type: "plugin_call_output",
    status: "completed",
    content: [
      { data: { call_id, name, arguments: JSON.stringify({ actions }) } },
      { data: { call_id, name, state, output } },
    ],
  };
}

/**
 * A successful ``send_file_to_user`` result in block or chat-history form.
 *
 * The DataBlock source shape varies with the delivery path: text files arrive
 * as ``{type: "url", url: "file://…"}`` while images are inlined as
 * ``{type: "base64", data: …}``. Detection keys on the block type, so the
 * base64 shape is deliberately used here as the stricter fixture — it fails
 * immediately if any ``source.url`` coupling is reintroduced.
 */
function successfulSendFile(path: string, serializedOutput = false) {
  const name = path.split("/").pop() ?? path;
  const output = [
    {
      type: "data",
      source: { type: "base64", data: "iVBORw0KGgoAAAANSUhEUg" },
      name,
    },
    { type: "text", text: "File sent successfully." },
  ];
  return [
    {
      id: `result-send-${path}`,
      type: "tool_call_output",
      status: "completed",
      content: [
        {
          data: {
            call_id: `call-send-${path}`,
            name: "send_file_to_user",
            arguments: JSON.stringify({ file_path: path }),
          },
        },
        {
          data: {
            call_id: `call-send-${path}`,
            state: "success",
            output: serializedOutput ? JSON.stringify(output) : output,
          },
        },
      ],
    },
  ];
}

/**
 * A failed ``send_file_to_user`` result. The backend reports state=success
 * even for errors, but the result carries only a TextBlock (no DataBlock),
 * so ResponseArtifactList must not surface an artifact.
 */
function failedSendFile(path: string, serializedOutput = false) {
  const output = [
    { type: "text", text: `Error: The file ${path} does not exist.` },
  ];
  return [
    {
      id: `result-sendfail-${path}`,
      type: "tool_call_output",
      status: "completed",
      content: [
        {
          data: {
            call_id: `call-sendfail-${path}`,
            name: "send_file_to_user",
            arguments: JSON.stringify({ file_path: path }),
          },
        },
        {
          data: {
            call_id: `call-sendfail-${path}`,
            state: "success",
            output: serializedOutput ? JSON.stringify(output) : output,
          },
        },
      ],
    },
  ];
}

describe("ResponseArtifactList", () => {
  it("renders each file as a flat preview entry", () => {
    render(
      <ResponseArtifactList
        messages={[
          ...successfulFileIo("snack-shop/public/main.js"),
          ...successfulFileIo("snack-shop/package.json"),
        ]}
      />,
    );

    expect(screen.getByText("main.js")).toBeInTheDocument();
    expect(screen.getByText("snack-shop/public/main.js")).toBeInTheDocument();
    expect(screen.getByText("package.json")).toBeInTheDocument();
    expect(screen.getAllByText("已新增")).toHaveLength(2);
    expect(screen.getAllByText("已新增")[0].tagName).toBe("SMALL");
  });

  it("marks edit and append operations as modified", () => {
    render(
      <ResponseArtifactList
        messages={[
          ...successfulFileIo("notes.md", "edit_file"),
          ...successfulFileIo("journal.md", "append_file"),
        ]}
      />,
    );

    expect(screen.getAllByText("已修改")).toHaveLength(2);
  });

  it.each(["live", "history"])(
    "keeps the same file clickable across direct and batched edits (%s)",
    (mode) => {
      const path = "docs/spec.md";
      const action = { tool_name: "edit_file", arguments: { file_path: path } };
      const step = { step: 0, tool_name: "edit_file", ok: true };
      const output = (result: object) => {
        const text = JSON.stringify({ ok: true, ...result });
        return mode === "live"
          ? text
          : JSON.stringify([{ type: "text", text }]);
      };
      const turns = [
        successfulFileIo(path),
        successfulFileIo(path, "edit_file"),
        successfulFileIo(path, "edit_file"),
        [batch([action], output({ results: [step] }))],
        [batch(JSON.stringify([action]), output({ last_step_result: step }))],
      ];
      const listener = vi.fn();
      window.addEventListener("qwenpaw:open-file-preview", listener);
      try {
        render(
          <>
            {turns.map((messages, i) => (
              <ResponseArtifactList key={i} messages={messages} />
            ))}
          </>,
        );
        const cards = screen.getAllByRole("button", {
          name: "spec.md docs/spec.md",
        });
        expect(cards).toHaveLength(5);
        expect(screen.getAllByText("已修改")).toHaveLength(4);
        for (const card of cards) fireEvent.click(card);
        expect(listener.mock.calls.map(([e]) => e.detail.target.path)).toEqual(
          Array(5).fill(path),
        );
      } finally {
        window.removeEventListener("qwenpaw:open-file-preview", listener);
      }
    },
  );

  it("pairs separate completed SSE call/output messages and keeps the last edit", () => {
    const file_path = "docs/outline.md";
    const actions = [
      { tool_name: "write_file", arguments: { file_path } },
      { tool_name: "edit_file", arguments: { file_path } },
      { tool_name: "edit_file", arguments: { file_path } },
    ];
    const results = [
      { step: 0, tool_name: "write_file", ok: true },
      { step: 1, tool_name: "edit_file", ok: true },
      { step: 2, tool_name: "edit_file", ok: true },
    ];
    const call_id = "paired-batch";
    render(
      <ResponseArtifactList
        messages={[
          {
            type: "plugin_call",
            status: "completed",
            content: [
              {
                data: {
                  call_id,
                  name: "run_tool_batch",
                  arguments: JSON.stringify({ actions }),
                },
              },
            ],
          },
          {
            type: "plugin_call_output",
            status: "completed",
            content: [
              {
                data: {
                  call_id,
                  name: "run_tool_batch",
                  state: "success",
                  output: JSON.stringify({ ok: true, results }),
                },
              },
            ],
          },
        ]}
      />,
    );
    expect(
      screen.getByRole("button", { name: "outline.md docs/outline.md" }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.getByText("已修改")).toBeInTheDocument();
    expect(screen.queryByText("已新增")).not.toBeInTheDocument();
  });

  it("accepts a complete first summary with data and trailing text blocks", () => {
    const actions = [
      { tool_name: "edit_file", arguments: { file_path: "note.md" } },
    ];
    const text = JSON.stringify({
      ok: true,
      results: [{ step: 0, tool_name: "edit_file", ok: true }],
    });
    const blocks = [
      { type: "text", text },
      { type: "data", source: { type: "base64", data: "YQ==" } },
      { type: "text", text: "A separate note." },
    ];
    const { rerender } = render(
      <ResponseArtifactList messages={[batch(actions, blocks)]} />,
    );
    expect(
      screen.getByRole("button", { name: "note.md note.md" }),
    ).toBeInTheDocument();
    rerender(
      <ResponseArtifactList
        messages={[batch(actions, JSON.stringify(blocks))]}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(1);
  });

  it("omits cards for coalesced or truncated summaries without guessing", () => {
    const actions = [
      { tool_name: "edit_file", arguments: { file_path: "note.md" } },
    ];
    const text = JSON.stringify({
      ok: true,
      results: [{ step: 0, tool_name: "edit_file", ok: true }],
    });
    const { rerender } = render(
      <ResponseArtifactList
        messages={[batch(actions, text + " Additional tool text.")]}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    rerender(
      <ResponseArtifactList messages={[batch(actions, text.slice(0, -3))]} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    rerender(
      <ResponseArtifactList
        messages={[
          batch(actions, [
            { type: "text", text: text.slice(0, -3) },
            { type: "data", source: { type: "base64", data: "YQ==" } },
            { type: "text", text },
          ]),
        ]}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("keeps an edit when a later step fails, but never guesses missing results", () => {
    const actions = ["done.md", "absent.md"].map((file_path) => ({
      tool_name: "edit_file",
      arguments: { file_path },
    }));
    const first = { step: 0, tool_name: "edit_file", ok: true };
    const failed = { step: 1, tool_name: "edit_file", ok: false };
    const { rerender } = render(
      <ResponseArtifactList
        messages={[
          batch(actions, { ok: false, results: [first, failed] }, "error"),
        ]}
      />,
    );
    expect(
      screen.getByRole("button", { name: "done.md done.md" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("absent.md")).not.toBeInTheDocument();
    rerender(
      <ResponseArtifactList
        messages={[
          batch(actions, { ok: false, last_step_result: failed }, "error"),
          batch(actions, { ok: true, results: [first] }, "denied"),
          batch(actions, "incomplete"),
          batch(undefined, { ok: true, results: [first] }),
        ]}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("uses batch args when arguments is empty, as the executor does", () => {
    const action = {
      tool: "edit_file",
      arguments: {},
      args: { file_path: "fallback.md" },
    };
    const result = { step: 0, tool_name: "edit_file", ok: true };
    render(
      <ResponseArtifactList
        messages={[batch([action], { ok: true, results: [result] })]}
      />,
    );
    expect(
      screen.getByRole("button", { name: "fallback.md fallback.md" }),
    ).toBeInTheDocument();
  });

  it("skips batch paths that the preview would reinterpret", () => {
    const paths = [
      "/tmp/spec.md",
      "docs/Report #3.md",
      "/tmp/spec%20draft.md",
      "~/spec#notes.md",
      "/tmp/spec?draft.md",
      "C:/docs/spec#notes.md",
      " spec.md",
      "draft.md ",
    ];
    const actions = paths.map((file_path) => ({
      tool: "edit_file",
      args: { file_path },
    }));
    const results = paths.map((_, step) => ({
      step,
      tool_name: "edit_file",
      ok: true,
    }));
    render(
      <ResponseArtifactList
        messages={[batch(actions, { ok: true, results })]}
      />,
    );
    expect(screen.getAllByRole("button").map((card) => card.title)).toEqual([
      "docs/Report #3.md",
      "/tmp/spec.md",
    ]);
  });

  it("matches successful batch steps by index and tool, not by position", () => {
    const actions = [
      "skipped.md",
      "updated.md",
      "failed.md",
      "mismatch.md",
      "../outside.md",
      "${vars.path}",
      "name%20with%20spaces.md",
      "100%.md",
    ].map((file_path) => ({ tool: "edit_file", args: { file_path } }));
    const step = { step: 1, tool_name: "edit_file", ok: true };
    const results = [
      step,
      step,
      { ...step, step: 2, ok: false },
      { ...step, step: 3, tool_name: "read_file" },
      { ...step, step: 4 },
      { ...step, step: 5 },
      { ...step, step: 6 },
      { ...step, step: 7 },
      { ...step, step: 8 },
    ];
    render(
      <ResponseArtifactList
        messages={[batch(actions, { ok: true, results })]}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(
      screen.getByText("updated.md", { selector: "strong" }),
    ).toBeInTheDocument();
  });

  it("collapses files beyond two rows and allows expanding them", () => {
    render(
      <ResponseArtifactList
        messages={Array.from({ length: 3 }, (_, index) =>
          successfulFileIo(`file-${index}.md`),
        ).flat()}
      />,
    );

    const toggle = screen.getByRole("button", { name: /展开更多/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("收起")).toBeInTheDocument();
  });

  it("shows two columns when the response has enough width", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 700 } as DOMRect);
    render(
      <ResponseArtifactList
        messages={Array.from({ length: 5 }, (_, index) =>
          successfulFileIo(`wide-${index}.md`),
        ).flat()}
      />,
    );

    expect(
      screen.queryByRole("button", { name: "wide-0.md wide-0.md" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /展开更多/ }),
    ).toBeInTheDocument();
    rect.mockRestore();
  });

  it("opens the existing file preview when clicked", () => {
    const listener = vi.fn();
    window.addEventListener("qwenpaw:open-file-preview", listener);
    render(
      <ResponseArtifactList messages={successfulFileIo("reports/final.md")} />,
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: "final.md reports/final.md",
      }),
    );

    const event = listener.mock.calls[0][0] as CustomEvent;
    expect(event.detail.target).toEqual({
      source: "workspace",
      path: "reports/final.md",
      root: "project",
    });
    window.removeEventListener("qwenpaw:open-file-preview", listener);
  });

  it("renders nothing when the response has no successful file IO", () => {
    const { container } = render(
      <ResponseArtifactList
        messages={[
          { type: "message", content: [{ text: "hello" }] },
          {
            type: "tool_call_output",
            content: [
              {
                data: {
                  name: "shell",
                  arguments: JSON.stringify({
                    file_path: "not-an-artifact.md",
                  }),
                },
              },
              { data: { state: "success" } },
            ],
          },
        ]}
      />,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("renders a live SSE file by pairing its tool call and result", () => {
    const liveOutput = [
      {
        id: "write-call",
        type: "tool_call",
        content: [
          {
            data: {
              call_id: "write-call",
              name: "write_file",
              arguments: JSON.stringify({ file_path: "result.md" }),
            },
          },
        ],
      },
      {
        id: "write-output",
        type: "tool_call_output",
        content: [{ data: { call_id: "write-call", state: "success" } }],
      },
    ];
    render(<ResponseArtifactList messages={liveOutput} />);

    expect(
      screen.getByRole("button", { name: "result.md result.md" }),
    ).toBeInTheDocument();
  });

  it("does not show failed file operations", () => {
    const { container } = render(
      <ResponseArtifactList
        messages={[
          {
            type: "tool_call_output",
            status: "failed",
            content: [
              {
                data: {
                  call_id: "failed-write",
                  name: "write_file",
                  arguments: JSON.stringify({ file_path: "failed.md" }),
                },
              },
              { data: { call_id: "failed-write", state: "failed" } },
            ],
          },
        ]}
      />,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("surfaces a successfully sent file as an artifact", () => {
    render(
      <ResponseArtifactList
        messages={successfulSendFile("reports/summary.pdf")}
      />,
    );

    expect(screen.getByText("summary.pdf")).toBeInTheDocument();
    expect(screen.getByText("reports/summary.pdf")).toBeInTheDocument();
  });

  it("surfaces a sent file from serialized chat history output", () => {
    render(
      <ResponseArtifactList
        messages={successfulSendFile("reports/summary.pdf", true)}
      />,
    );

    expect(screen.getByText("summary.pdf")).toBeInTheDocument();
    expect(screen.getByText("已发送")).toBeInTheDocument();
  });

  it("marks sent files with the sent status", () => {
    render(<ResponseArtifactList messages={successfulSendFile("notes.txt")} />);

    expect(screen.getByText("已发送")).toBeInTheDocument();
  });

  it("does not show send_file_to_user when the result has no DataBlock", () => {
    const { container } = render(
      <ResponseArtifactList messages={failedSendFile("missing.pdf")} />,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("requires a data block for serialized send artifacts", () => {
    const { container } = render(
      <ResponseArtifactList messages={failedSendFile("missing.pdf", true)} />,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("surfaces an absolute path as an attachment artifact", () => {
    render(
      <ResponseArtifactList
        messages={successfulSendFile("/tmp/workspace/export.csv")}
      />,
    );

    expect(screen.getByText("export.csv")).toBeInTheDocument();
    expect(screen.getByText("已发送")).toBeInTheDocument();
  });

  it("routes a ~ path to the attachment preview the backend expands", () => {
    // parseInternalFileLink would treat `~` as a workspace-relative segment;
    // the preview endpoint expanduser()s it instead, so it must reach the
    // attachment branch.
    const listener = vi.fn();
    window.addEventListener("qwenpaw:open-file-preview", listener);
    render(
      <ResponseArtifactList
        messages={successfulSendFile("~/reports/summary.md")}
      />,
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: "summary.md ~/reports/summary.md",
      }),
    );

    const event = listener.mock.calls[0][0] as CustomEvent;
    expect(event.detail.target.source).toBe("attachment");
    expect(event.detail.target.path).toBe("~/reports/summary.md");
    window.removeEventListener("qwenpaw:open-file-preview", listener);
  });

  it("surfaces a filename containing a literal #", () => {
    // Tool paths are filesystem paths, not Markdown hrefs: `#` must stay part
    // of the name instead of being parsed as a line-reference fragment.
    const listener = vi.fn();
    window.addEventListener("qwenpaw:open-file-preview", listener);
    render(
      <ResponseArtifactList
        messages={successfulSendFile("reports/Report #3.pdf")}
      />,
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: "Report #3.pdf reports/Report #3.pdf",
      }),
    );

    const event = listener.mock.calls[0][0] as CustomEvent;
    expect(event.detail.target).toEqual({
      source: "workspace",
      path: "reports/Report #3.pdf",
      root: "project",
    });
    window.removeEventListener("qwenpaw:open-file-preview", listener);
  });

  it("still rejects parent-segment traversal", () => {
    const { container } = render(
      <ResponseArtifactList
        messages={successfulSendFile("../shared/report.pdf")}
      />,
    );

    expect(container).toBeEmptyDOMElement();
  });
});
