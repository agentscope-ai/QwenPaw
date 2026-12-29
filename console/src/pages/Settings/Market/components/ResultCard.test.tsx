import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { MarketResult } from "@/api/modules/market";
import { ResultCard } from "./ResultCard";

vi.mock("react-i18next", async (original) => ({
  ...(await original<typeof import("react-i18next")>()),
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/components/CommunityFeedback", () => ({
  CommunityFeedback: () => null,
}));

function renderResult(stats: MarketResult["stats"]) {
  const install = vi.fn();
  const detail = vi.fn();
  render(
    <ResultCard
      item={{
        source: "qwenpaw",
        slug: "docs",
        name: "Docs",
        description: "Documents",
        author: null,
        icon_url: null,
        source_url: "",
        version: null,
        stats,
      }}
      ambiguous={false}
      actionLabel="Install"
      actionWithTarget="Install here"
      onInstall={install}
      onOpenDetail={detail}
    />,
  );
  return { install, detail };
}

const missingCounts: MarketResult["stats"][] = [
  null,
  { stars: 8 },
  { downloads: " " },
];

it.each(missingCounts)(
  "omits an unavailable count without losing actions or other metrics (%j)",
  (stats) => {
    const { install, detail } = renderResult(stats);
    expect(screen.queryByTitle("market.stats.downloads")).toBeNull();
    if (stats?.stars)
      expect(screen.getByTitle("market.stats.stars")).toHaveTextContent("8");
    fireEvent.click(screen.getByRole("button", { name: /Install here/ }));
    expect(install).toHaveBeenCalledOnce();
    expect(detail).not.toHaveBeenCalled();
  },
);

it("keeps real zero ahead of the fallback count", () => {
  renderResult({ downloads: 0, installs: 42 });
  expect(screen.getByTitle("market.stats.downloads")).toHaveTextContent(/^0$/);
});

it("retains the install count when downloads are absent", () => {
  renderResult({ installs: 7 });
  expect(screen.getByTitle("market.stats.downloads")).toHaveTextContent(/^7$/);
});
