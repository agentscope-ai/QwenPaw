// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({
    t: (key: string, opts?: { defaultValue?: string }) =>
      opts?.defaultValue ?? key,
  }),
}));
vi.mock("@agentscope-ai/chat/lib/Attachments/FileList/FileListCard", () => ({
  default: ({ item }: { item: { name: string } }) => (
    <button>{item.name}</button>
  ),
}));
vi.mock("@agentscope-ai/design", () => ({
  Audio: () => null,
  Video: () => null,
}));
vi.mock("./GenericToolCard", () => ({ default: () => null }));
vi.mock("../shared", async () => ({
  ToolCardShell: ({ children }: { children?: React.ReactNode }) => (
    <div>{children}</div>
  ),
  MediaPreview: (await import("../shared/MediaPreview")).default,
}));

import SendFileCard from "./SendFileCard";
import { adaptCardForV1 } from "../adapters/v1Adapter";
import { setApiAuthMode, setAuthToken } from "../../../../api/config";
import { useAgentStore } from "../../../../stores/agentStore";

const Card = adaptCardForV1(SendFileCard);
const filename = "2026-09-17_防水行业新闻简报.pdf";
const download =
  "/api/console/artifacts/11111111-1111-4111-8111-111111111111/download";
const fetchMock = vi.fn();

beforeEach(() => {
  setApiAuthMode("multi_user");
  setAuthToken("local-file-card-test");
  useAgentStore.setState({ selectedAgent: "default" });
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => new Response(null, { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
});

function message(sourceUrl: string, text: string) {
  return {
    status: "completed",
    content: [
      {
        data: {
          name: "send_file_to_user",
          call_id: "send-report",
          arguments: JSON.stringify({ file_path: filename }),
        },
      },
      {
        data: {
          name: "send_file_to_user",
          call_id: "send-report",
          state: "success",
          output: JSON.stringify([
            {
              type: "data",
              name: filename,
              source: {
                type: "url",
                url: sourceUrl,
                media_type: "application/pdf",
              },
            },
            { type: "text", text },
          ]),
        },
      },
    ],
  };
}

it.each([
  [download, "File sent successfully."],
  [
    `file:///C:/old-server/user_workspaces/owner/default/artifacts/${encodeURIComponent(
      filename,
    )}`,
    `File sent successfully. Download link: ${download}\nUse this exact relative URL.`,
  ],
])(
  "opens the registered delivery through the real adapter and authenticated file probe",
  async (source, text) => {
    const open = vi.fn();
    window.addEventListener("qwenpaw:open-file-preview", open);
    try {
      render(<Card data={message(source, text)} />);
      const card = await screen.findByRole("button", { name: filename });
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      const [url, options] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(url).toBe(download);
      expect(options.method).toBe("HEAD");
      expect(new Headers(options.headers).get("Authorization")).toBe(
        "Bearer local-file-card-test",
      );
      expect(new Headers(options.headers).get("X-Agent-Id")).toBe("default");
      fireEvent.click(card);
      expect(open).toHaveBeenCalledTimes(1);
      expect((open.mock.calls[0][0] as CustomEvent).detail.target).toEqual({
        source: "attachment",
        path: filename,
        artifactUrl: download,
      });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally {
      window.removeEventListener("qwenpaw:open-file-preview", open);
    }
  },
);

it("shows a version warning without probing or opening conflicting delivery references", async () => {
  render(
    <Card
      data={message(
        download,
        "File sent successfully. Download link: /api/console/artifacts/22222222-2222-4222-8222-222222222222/download",
      )}
    />,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("多个产物版本");
  expect(
    screen.queryByRole("button", { name: filename }),
  ).not.toBeInTheDocument();
  expect(fetchMock).not.toHaveBeenCalled();
});

it.each([
  ["ambiguous", "多个产物版本"],
  ["unavailable", "文件登记无法恢复"],
] as const)(
  "carries server status %s through the adapter without a preview request",
  async (status, warning) => {
    const projected = message(
      "file:///C:/old-server/user_workspaces/owner/default/artifacts/.registered/version-a/report.pdf",
      `File sent successfully. Download link: ${download}`,
    );
    Object.assign(projected.content[1].data, {
      artifact_reference_status: status,
    });
    render(<Card data={projected} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(warning);
    expect(
      screen.queryByRole("button", { name: filename }),
    ).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  },
);
