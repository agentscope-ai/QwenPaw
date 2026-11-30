import { renderWithProviders } from "@/test/common_setup";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import type { AgentRequestContext } from "../../api/modules/agentRequestContext";
import type { FileLocator } from "../../features/files-workspace/fileLocator";
import i18n from "../../i18n";
import FilesPage from "./index";

vi.mock("../../features/files-workspace/AgentConfigPanel", () => ({
  default: () => null,
}));
vi.mock("../../features/files-workspace/MemoryPanel", () => ({
  default: ({
    agentId,
    requestContext,
    initialLocator,
    onOpen,
  }: {
    agentId: string;
    requestContext: AgentRequestContext;
    initialLocator?: FileLocator;
    onOpen: (locator: FileLocator) => void;
  }) => (
    <section
      aria-label="memory"
      data-governance={requestContext.governance ?? false}
    >
      <p>{initialLocator?.relativePath}</p>
      <button
        onClick={() =>
          onOpen({
            category: "memory",
            agentId,
            relativePath: "day.md",
            memoryScope: "public",
            memorySection: "daily",
          })
        }
      >
        打开公共记忆文件
      </button>
    </section>
  ),
}));

function RouteInfo() {
  const { pathname, search } = useLocation();
  return <output aria-label="current route">{pathname + search}</output>;
}

beforeEach(() => i18n.changeLanguage("zh"));

it("opens public memory directly in governance and preserves its scope in the router URL", async () => {
  renderWithProviders(
    <>
      <FilesPage />
      <RouteInfo />
    </>,
    {
      initialEntries: [
        "/files?governance=runtime-config&agentId=remote-agent&agentName=远程智能体",
      ],
    },
  );

  expect(screen.getByRole("region", { name: "memory" })).toHaveAttribute(
    "data-governance",
    "true",
  );
  expect(
    screen.queryByRole("tab", { name: "临时附件" }),
  ).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "打开公共记忆文件" }),
  );

  expect(screen.getByText("day.md")).toBeInTheDocument();
  const route = new URL(
    screen.getByLabelText("current route").textContent!,
    "http://localhost",
  );
  expect(route.pathname).toBe("/files");
  expect(route.searchParams.get("governance")).toBe("runtime-config");
  expect(route.searchParams.get("agentId")).toBe("remote-agent");
  expect(route.searchParams.get("agentName")).toBe("远程智能体");
  expect(route.searchParams.get("memoryScope")).toBe("public");
  expect(route.searchParams.get("item")).toBe("day.md");
});
