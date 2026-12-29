import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MarketPanel } from "./MarketPanel";

const search = vi.hoisted(() => vi.fn());

vi.mock("../../../api/modules/market", () => ({
  marketApi: {
    listMarketProviders: async () => [
      {
        key: "qwenpaw",
        label: "Catalog",
        available: true,
        supports_browse: true,
      },
      {
        key: "clawhub",
        label: "Catalog B",
        available: true,
        supports_browse: true,
      },
    ],
    listMarketCategories: async () => [],
    searchMarket: search,
  },
}));

vi.mock("react-i18next", async (original) => ({
  ...(await original<typeof import("react-i18next")>()),
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));

const empty = {
  results: [],
  errors: [],
  by_provider: { qwenpaw: { total: 0, has_more: false } },
};

it.each(["http", "source"])(
  "keeps %s failure private and distinguishes a successful empty retry",
  async (failure) => {
    search.mockReset();
    const raw = '{"detail":"raw-response-marker"}';
    if (failure === "http") search.mockRejectedValueOnce(new Error(raw));
    else
      search.mockResolvedValueOnce({
        ...empty,
        errors: [{ provider: "qwenpaw", message: raw }],
      });
    let complete!: (data: typeof empty) => void;
    search.mockImplementationOnce(
      () => new Promise<typeof empty>((resolve) => (complete = resolve)),
    );
    const enqueue = vi.fn();
    render(
      <MarketPanel
        installTarget="pool"
        install={{
          selectedAgent: "current",
          queue: [],
          enqueue,
          cancel: vi.fn(),
          retry: vi.fn(),
          clearFinished: vi.fn(),
          reveal: undefined,
        }}
      />,
    );
    await screen.findByText("market.retry");
    expect(document.body.textContent).not.toContain("raw-response-marker");
    expect(screen.queryByText("market.noResults")).toBeNull();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    const retry = screen.getByRole("button", { name: "market.retry" });
    act(() => retry.focus());
    fireEvent.click(retry);
    await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
    expect(search.mock.calls[1][0]).toEqual(search.mock.calls[0][0]);
    expect(screen.queryByText("market.noResults")).toBeNull();
    const filter = screen.getByPlaceholderText("market.searchShort");
    const refresh = screen.getByRole("button", { name: "common.refresh" });
    if (failure === "http") act(() => filter.focus());
    await act(async () => complete(empty));
    expect(failure === "http" ? filter : refresh).toHaveFocus();
    expect(await screen.findByText("market.noResults")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(enqueue).not.toHaveBeenCalled();
  },
);

it("keeps healthy pages accessible while the other provider stays offline", async () => {
  const key = "qwenpaw-market-providers";
  localStorage.setItem(key, JSON.stringify(["qwenpaw", "clawhub"]));
  try {
    const item = { slug: "one", name: "First", source: "qwenpaw", stats: null };
    search
      .mockReset()
      .mockResolvedValueOnce({
        results: [item],
        by_provider: { qwenpaw: { has_more: true, total: 2 } },
        errors: [{ provider: "clawhub", message: "raw-response-marker" }],
      })
      .mockResolvedValueOnce({
        results: [{ ...item, name: "Next", slug: "two" }],
        by_provider: { qwenpaw: { has_more: false, total: 2 } },
        errors: [],
      })
      .mockResolvedValueOnce({
        results: [],
        by_provider: {},
        errors: [{ provider: "clawhub", message: "raw-response-marker" }],
      });
    const enqueue = vi.fn();
    render(
      <MarketPanel
        installTarget="pool"
        install={{
          selectedAgent: "current",
          queue: [],
          enqueue,
          cancel: vi.fn(),
          retry: vi.fn(),
          clearFinished: vi.fn(),
          reveal: undefined,
        }}
      />,
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "market.loadMore" }),
    );
    await screen.findByText("Next");
    expect(search.mock.calls[1][0].provider_pages).toEqual({ qwenpaw: 2 });
    expect(screen.queryByText("market.loadMore")).toBeNull();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "market.retry" }));
    });
    expect(search.mock.calls[2][0].provider_pages).toEqual({ clawhub: 1 });
    expect(screen.getByText("First")).toBeVisible();
    expect(screen.getByText("Next")).toBeVisible();
    expect(document.body.textContent).not.toContain("raw-response-marker");
    expect(screen.getByRole("alert")).toBeVisible();
    expect(enqueue).not.toHaveBeenCalled();
  } finally {
    localStorage.removeItem(key);
  }
});
