import { StrictMode, useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { useCollection } from "./skillCollection";
import { useSkillMarket } from "./useSkillMarket";
import { useAgentStore } from "@/stores/agentStore";

vi.mock("@/stores/agentStore", async () => {
  const { create } = await import("zustand");
  return { useAgentStore: create(() => ({ selectedAgent: "atlas" })) };
});
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

function Directory({ pool, paged }: { pool: boolean; paged: boolean }) {
  const [batch, setBatch] = useState(paged ? 0 : 2);
  const filters = useCollection([], pool);
  const { openMarket, scroller } = useSkillMarket(
    pool ? "pool" : "workspace",
    filters,
    batch > 0,
    batch < 2,
  );
  return (
    <div ref={scroller} data-testid="list">
      <button
        onClick={() => {
          filters.setSearchQuery("private query");
          filters.setSearchTags(["tag:blue"]);
          filters.collection.setSource("builtin");
          if (!pool) filters.collection.setStatus("enabled");
        }}
      >
        Filter
      </button>
      <button onClick={openMarket}>Browse</button>
      <button onClick={() => filters.setSearchQuery("new query")}>Edit</button>
      {paged && (
        <button onClick={() => setBatch((n) => n + 1)}>Resolve batch</button>
      )}
      <output>
        {[
          filters.searchQuery,
          ...filters.searchTags,
          filters.collection.source,
          filters.collection.status,
        ].join("/")}
      </output>
    </div>
  );
}

async function visit(pool = false, paged = false) {
  const path = pool ? "/settings/skill-pool" : "/skills";
  const router = createMemoryRouter(
    [
      { path, element: <Directory pool={pool} paged={paged} /> },
      { path: "*", element: <div>Market</div> },
    ],
    {
      initialEntries: [
        {
          pathname: path,
          state: {
            settingsReturnTo: "/files",
            settingsSearchTarget: { page: "other" },
          },
        },
      ],
    },
  );
  render(
    <StrictMode>
      <RouterProvider router={router} />
    </StrictMode>,
  );
  fireEvent.click(screen.getByText("Filter"));
  screen.getByTestId("list").scrollTop = 415;
  fireEvent.click(screen.getByText("Browse"));
  await screen.findByText("Market");
  return router;
}

it.each([true, false])(
  "returns to the same filtered history entry (pool=%s)",
  async (pool) => {
    const router = await visit(pool);
    const { pathname, search, state } = router.state.location;
    expect(pathname).toBe(pool ? "/settings/marketplace" : "/market");
    expect(search).toBe("?tab=skills&target=" + (pool ? "pool" : "workspace"));
    expect(state).toEqual(pool ? { settingsReturnTo: "/files" } : null);
    await act(async () => {
      await router.navigate(-1);
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      "private query/tag:blue/builtin/" + (pool ? "all" : "enabled"),
    );
    expect(screen.getByTestId("list").scrollTop).toBe(415);
  },
);

it("does not carry filters to a new visit to the same path", async () => {
  const router = await visit();
  await act(async () => {
    await router.navigate("/skills");
  });
  expect(screen.getByRole("status")).toHaveTextContent("/all/all");
  expect(screen.getByTestId("list").scrollTop).toBe(0);
});

it("discards the trip on agent changes even if the original agent is reselected", async () => {
  const router = await visit();
  useAgentStore.setState({ selectedAgent: "beta" });
  useAgentStore.setState({ selectedAgent: "atlas" });
  await act(async () => {
    await router.navigate(-1);
  });
  expect(screen.getByRole("status")).toHaveTextContent("/all/all");
  expect(screen.getByTestId("list").scrollTop).toBe(0);
});

it.each(["wait", "wheel", "keydown", "touchstart", "pointerdown"])(
  "restores a paged directory only until the user takes over (%s)",
  async (input) => {
    const router = await visit(true, true);
    await act(async () => {
      await router.navigate(-1);
    });
    const list = screen.getByTestId("list");
    expect(list.scrollTop).toBe(0);

    // jsdom has no layout. Clamp only this list to the first batch's extent.
    let limit = 150;
    let top = 0;
    Object.defineProperty(list, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (y: number) => {
        top = Math.min(limit, y);
      },
    });
    const resolve = screen.getByText("Resolve batch");
    fireEvent.click(resolve);
    expect(list.scrollTop).toBe(150);
    if (input !== "wait") {
      fireEvent(list, new Event(input, { bubbles: true }));
      list.scrollTop = 52;
    }
    limit = 700;
    fireEvent.click(resolve);
    expect(list.scrollTop).toBe(input === "wait" ? 415 : 52);
    expect(screen.getByRole("status")).toHaveTextContent(
      "private query/tag:blue/builtin/all",
    );
  },
);

it.each([true, false])(
  "drops the pending scroll on a switch before the first batch (pool %s)",
  async (pool) => {
    const router = await visit(pool, true);
    await act(async () => {
      await router.navigate(-1);
    });
    try {
      act(() => useAgentStore.setState({ selectedAgent: "beta" }));
      fireEvent.click(screen.getByText("Resolve batch"));
      expect(screen.getByTestId("list").scrollTop).toBe(0);
      expect(screen.getByRole("status")).toHaveTextContent(/^\/all\/all$/);
    } finally {
      useAgentStore.setState({ selectedAgent: "atlas" });
    }
  },
);

it("keeps a new query while dropping stale return filters", async () => {
  const router = await visit(false, true);
  await act(async () => {
    await router.navigate(-1);
  });
  try {
    fireEvent.click(screen.getByText("Edit"));
    act(() => useAgentStore.setState({ selectedAgent: "beta" }));
    fireEvent.click(screen.getByText("Resolve batch"));
    expect(screen.getByRole("status")).toHaveTextContent(
      /^new query\/all\/all$/,
    );
    expect(screen.getByTestId("list").scrollTop).toBe(0);
  } finally {
    useAgentStore.setState({ selectedAgent: "atlas" });
  }
});
