import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test/common_setup";
import CommunityPage, { PostBody } from ".";
// Transform the real lazy chunks during test collection so cold Vite imports
// do not consume the interaction timeout for opening the menu destinations.
import "@/pages/CommunityFeedback/PostComposer";
import "@/pages/CommunityFeedback/DraftLibrary";
import {
  openExternalLink,
  openExternalLinkChecked,
} from "@/utils/openExternalLink";
import { communityConnectionApi } from "@/api/modules/community";
import { communityPostsApi, communityRelatedApi } from "./api";
vi.mock("@/utils/openExternalLink", () => ({
  openExternalLink: vi.fn(),
  openExternalLinkChecked: vi.fn(async () => {}),
}));
vi.mock("./api", () => ({
  communityPostsApi: {
    list: vi.fn(),
    detail: vi.fn(),
    comments: vi.fn(),
    comment: vi.fn(),
    interact: vi.fn(),
    likeComment: vi.fn(),
    acceptComment: vi.fn(),
    unacceptComment: vi.fn(),
  },
  communityMediaApi: {
    upload: vi.fn(),
    remove: vi.fn(),
  },
  communityRelatedApi: {
    skill: vi.fn(),
    plugin: vi.fn(),
  },
}));
vi.mock("@/api/modules/community", () => ({
  communityConnectionApi: {
    status: vi.fn(async () => ({
      status: "connected",
      account: { id: "account", display_name: "Alice" },
    })),
  },
}));
vi.mock("../components/MarketplaceHeader", () => ({
  MarketplaceHeader: ({ extra }: { extra?: ReactNode }) => (
    <div>
      Header
      {extra}
    </div>
  ),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { resolvedLanguage: "zh-CN", language: "zh-CN" },
  }),
}));
const post = {
  id: "p1",
  title: "Community post",
  body_html: "<p>Article body</p>",
};
beforeEach(() => {
  vi.clearAllMocks();
  // clearAllMocks keeps implementations, so a test overriding the connection
  // state would leak; re-establish the connected default for every test.
  vi.mocked(communityConnectionApi.status).mockResolvedValue({
    status: "connected",
    account: { id: "account", display_name: "Alice" },
    sync_enabled: true,
    messages_enabled: true,
  });
  vi.mocked(communityPostsApi.list).mockResolvedValue({
    items: [post],
    total: 1,
  });
  vi.mocked(communityPostsApi.detail).mockResolvedValue(post);
  vi.mocked(communityPostsApi.comments).mockResolvedValue({
    items: [{ id: "c1", author_name: "Bob", content: "Existing comment" }],
    total: 1,
  });
  vi.mocked(communityPostsApi.comment).mockResolvedValue({
    id: "new",
    author_name: "Alice",
    content: "Draft",
  });
});
describe("Embedded community", () => {
  it("opens a post inside extensions and shows its comments", async () => {
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community"],
    });
    fireEvent.click(
      await screen.findByRole("link", { name: /Community post/ }),
    );
    expect(await screen.findByText("Article body")).toBeInTheDocument();
    expect(await screen.findByText("Existing comment")).toBeInTheDocument();
    expect(communityPostsApi.comment).not.toHaveBeenCalled();
  });
  it("shows the GitHub link beside the author row when attached", async () => {
    vi.mocked(communityPostsApi.detail).mockResolvedValue({
      ...post,
      github_link: "https://github.com/owner/repo",
    });
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community&post=p1"],
    });
    const link = await screen.findByRole("link", {
      name: /communityPage\.fromGithub/,
    });
    expect(link).toHaveAttribute("href", "https://github.com/owner/repo");
    fireEvent.click(link);
    expect(openExternalLink).toHaveBeenCalledWith(
      "https://github.com/owner/repo",
    );
  });
  it("hides the GitHub link when the post has none", async () => {
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community&post=p1"],
    });
    await screen.findByText("Article body");
    expect(
      screen.queryByRole("link", { name: /communityPage\.fromGithub/ }),
    ).toBeNull();
  });
  it("canonicalizes a scheme-less GitHub link from the server", async () => {
    vi.mocked(communityPostsApi.detail).mockResolvedValue({
      ...post,
      github_link: "github.com/owner/repo",
    });
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community&post=p1"],
    });
    const link = await screen.findByRole("link", {
      name: /communityPage\.fromGithub/,
    });
    expect(link).toHaveAttribute("href", "https://github.com/owner/repo");
  });
  it("refuses to render a github_link that is not a GitHub repo URL", async () => {
    vi.mocked(communityPostsApi.detail).mockResolvedValue({
      ...post,
      github_link: "https://evil.example.com/phish",
    });
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community&post=p1"],
    });
    await screen.findByText("Article body");
    expect(
      screen.queryByRole("link", { name: /communityPage\.fromGithub/ }),
    ).toBeNull();
  });
  it("scrolls to the connect hint when a logged-out visitor taps comments", async () => {
    // jsdom has no scrollIntoView; capture calls to prove the bar button
    // still reacts when there is no composer editor to focus.
    const descriptor = Object.getOwnPropertyDescriptor(
      HTMLElement.prototype,
      "scrollIntoView",
    );
    const scrollIntoView = vi.fn();
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      value: scrollIntoView,
    });
    try {
      vi.mocked(communityConnectionApi.status).mockResolvedValue({
        status: "disconnected",
      } as never);
      renderWithProviders(<CommunityPage />, {
        initialEntries: ["/market?tab=community&post=p1"],
      });
      await screen.findByText("Article body");
      expect(screen.getByText("communityPage.connect")).toBeInTheDocument();
      fireEvent.click(
        screen.getByRole("button", { name: /communityPage\.comments/ }),
      );
      await waitFor(() =>
        expect(scrollIntoView).toHaveBeenCalledWith({ block: "center" }),
      );
    } finally {
      if (descriptor) {
        Object.defineProperty(
          HTMLElement.prototype,
          "scrollIntoView",
          descriptor,
        );
      } else {
        delete (HTMLElement.prototype as unknown as Record<string, unknown>)
          .scrollIntoView;
      }
    }
  });
  it("submits a reply with its parent and connected account", async () => {
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community&post=p1"],
    });
    fireEvent.click(
      await screen.findByRole("button", { name: "communityPage.reply" }),
    );
    fireEvent.input(screen.getByLabelText(/communityPage\.replyTo/), {
      target: { textContent: "Draft" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "communityPage.sendReply" }),
    );
    await waitFor(() =>
      expect(communityPostsApi.comment).toHaveBeenCalledWith(
        "p1",
        "Draft",
        "account",
        "c1",
        "comment",
        [],
      ),
    );
    await waitFor(() =>
      expect(screen.queryByLabelText(/communityPage\.replyTo/)).toBeNull(),
    );
  });
  it("preserves the draft when sending fails", async () => {
    vi.mocked(communityPostsApi.comment).mockRejectedValue(
      new Error("offline"),
    );
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/market?tab=community&post=p1"],
    });
    fireEvent.input(
      await screen.findByLabelText("communityPage.writeComment"),
      { target: { textContent: "Keep this draft" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "communityPage.send" }));
    expect(
      await screen.findByText("communityPage.sendError"),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText("communityPage.writeComment"),
    ).toHaveTextContent("Keep this draft");
    expect(communityPostsApi.comment).toHaveBeenCalledTimes(1);
  });
  it("removes executable content from Platform HTML", () => {
    const { container } = renderWithProviders(
      <PostBody
        post={{
          ...post,
          body_html:
            '<p>Safe text</p><script>alert(1)</script><img src="x" onerror="alert(1)"><a href="javascript:alert(1)">unsafe</a><iframe src="https://evil.example"></iframe>',
        }}
      />,
    );
    expect(
      container.querySelector("script,iframe,[onerror],[href^='javascript:']"),
    ).toBeNull();
    expect(screen.getByText("Safe text")).toBeInTheDocument();
  });
});

it("renders custom emoji in nested comment replies", async () => {
  const { CUSTOM_EMOJI_URLS } = await import("./customEmoji");
  vi.mocked(communityPostsApi.comments).mockResolvedValue({
    items: [
      {
        id: "c1",
        author_name: "Alice",
        content: "😎",
        replies: [
          {
            id: "r1",
            author_name: "Bob",
            content: `A [emoji:${CUSTOM_EMOJI_URLS[0]}] [emoji:${CUSTOM_EMOJI_URLS[1]}] B`,
          },
        ],
      },
    ],
    total: 1,
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  const emojis = await screen.findAllByRole("img", { name: "emoji" });
  expect(emojis).toHaveLength(2);
  expect(emojis[0]).toHaveAttribute("src", CUSTOM_EMOJI_URLS[0]);
  expect(emojis[0].className).toContain("customEmoji");
  expect(screen.getByText("😎")).toBeInTheDocument();
});

it("renders animated snow leopard GIF stickers at the large size", async () => {
  const { CUSTOM_ANIMATED_EMOJI_URLS } = await import("./customEmoji");
  vi.mocked(communityPostsApi.comments).mockResolvedValue({
    items: [
      {
        id: "c1",
        author_name: "Alice",
        content: `Hi [emoji:${CUSTOM_ANIMATED_EMOJI_URLS[0]}]!`,
      },
    ],
    total: 1,
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  const [sticker] = await screen.findAllByRole("img", { name: "emoji" });
  expect(sticker).toHaveAttribute("src", CUSTOM_ANIMATED_EMOJI_URLS[0]);
  expect(sticker.className).toContain("customAnimatedEmoji");
});

it("renders unlisted emoji tokens in comments as literal text", async () => {
  vi.mocked(communityPostsApi.comments).mockResolvedValue({
    items: [
      {
        id: "c1",
        author_name: "Alice",
        content:
          "x [emoji:javascript:alert(1)] " +
          "[emoji:https://evil.example.com/x.png] y",
      },
    ],
    total: 1,
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  // Off-allowlist tokens stay visible as plain text…
  expect(
    await screen.findByText("[emoji:javascript:alert(1)]"),
  ).toBeInTheDocument();
  expect(
    screen.getByText("[emoji:https://evil.example.com/x.png]"),
  ).toBeInTheDocument();
  // …and never materialize as image nodes.
  expect(screen.queryAllByRole("img", { name: "emoji" })).toHaveLength(0);
});

it("inserts quick emojis beside the picker into the comment draft", async () => {
  const { CUSTOM_ANIMATED_EMOJI_URLS } = await import("./customEmoji");
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  const composer = await screen.findByLabelText("communityPage.writeComment");
  fireEvent.click(screen.getByRole("button", { name: "赞" }));
  expect(composer).toHaveTextContent("👍");
  fireEvent.click(screen.getByRole("button", { name: "动态表情 3" }));
  // Sticker picks render as inline images inside the rich input…
  const sticker = composer.querySelector("img[data-emoji-url]");
  expect(sticker).toHaveAttribute("src", CUSTOM_ANIMATED_EMOJI_URLS[2]);
  // …while submission keeps the [emoji:<url>] shortcode protocol.
  fireEvent.click(screen.getByRole("button", { name: "communityPage.send" }));
  await waitFor(() =>
    expect(communityPostsApi.comment).toHaveBeenCalledWith(
      "p1",
      `👍[emoji:${CUSTOM_ANIMATED_EMOJI_URLS[2]}]`,
      "account",
      undefined,
      "comment",
      [],
    ),
  );
});

it("shows related skill cards and a contents sidebar for articles", async () => {
  vi.mocked(communityPostsApi.detail).mockResolvedValue({
    ...post,
    body_html: "<h2>Section one</h2><p>text</p><h2>Section two</h2>",
    related_skill_ids: ["s1"],
  });
  vi.mocked(communityRelatedApi.skill).mockResolvedValue({
    skill_code: "demo-skill",
    version_label: "1.0.0",
    description: "Skill description",
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  expect(await screen.findByText("demo-skill")).toBeInTheDocument();
  expect(screen.getByText("V1.0.0")).toBeInTheDocument();
  expect(
    screen.getByText("communityPage.relatedSkillsTitle"),
  ).toBeInTheDocument();
  expect(communityRelatedApi.skill).toHaveBeenCalledWith("s1");
  expect(
    await screen.findByRole("button", { name: "Section one" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Section two" }));
  expect(
    screen.getByRole("button", { name: "Section two" }).className,
  ).toContain("tocItemActive");
});

it("opens a lightbox when clicking a body image", async () => {
  vi.mocked(communityPostsApi.detail).mockResolvedValue({
    ...post,
    body_html:
      '<p>text</p><img src="https://cdn.example.com/pic.png" alt="pic alt" />',
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  const image = await screen.findByAltText("pic alt");
  fireEvent.click(image);
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toBeInTheDocument();
  fireEvent.click(dialog);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("keeps filters when sorting, and ignores stale page params", async () => {
  renderWithProviders(<CommunityPage />, {
    initialEntries: [
      "/market?tab=community&type=work_share&keyword=demo&page=3",
    ],
  });
  await screen.findByText("Community post");
  expect(communityPostsApi.list).toHaveBeenLastCalledWith(
    1,
    "demo",
    "work_share",
    "recommended",
    expect.any(AbortSignal),
  );
  fireEvent.click(screen.getByText("communityPage.latest"));
  await waitFor(() =>
    expect(communityPostsApi.list).toHaveBeenLastCalledWith(
      1,
      "demo",
      "work_share",
      "latest",
      expect.any(AbortSignal),
    ),
  );
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "appCenter.category" }),
  );
  fireEvent.click(await screen.findByText("communityPage.app_case"));
  await waitFor(() =>
    expect(communityPostsApi.list).toHaveBeenLastCalledWith(
      1,
      "demo",
      "app_case",
      "latest",
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(screen.getByRole("link", { name: /Community post/ }));
  const back = await screen.findByRole("link", { name: /communityPage.back/ });
  expect(back.getAttribute("href")).toContain("sort=latest");
  expect(back.getAttribute("href")).toContain("type=app_case");
});
it("returns to the embedded feed with the market target and focus", async () => {
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/settings/marketplace?tab=community&target=pool"],
  });
  fireEvent.click(await screen.findByText("Community post"));
  const back = await screen.findByRole("link", { name: /communityPage.back/ });
  expect(back).toHaveFocus();
  expect(back.getAttribute("href")).toContain("/settings/marketplace?");
  expect(back.getAttribute("href")).toContain("target=pool");
  fireEvent.click(back);
  expect(
    await screen.findByRole("link", { name: /Community post/ }),
  ).toHaveFocus();
});

it("does not pass old posts off as matches after a failed search", async () => {
  renderWithProviders(<CommunityPage />);
  await screen.findByText("Community post");
  vi.mocked(communityPostsApi.list).mockRejectedValueOnce(
    new Error("network_unavailable"),
  );
  const input = screen.getByLabelText("communityPage.search");
  fireEvent.change(input, { target: { value: "unknown" } });
  fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
  await screen.findByText("communityErrors.network");
  expect(screen.queryByText("Community post")).toBeNull();
  expect(screen.queryByText("communityPage.loadErrorHelp")).toBeNull();
});

it("keeps cached posts with actionable network feedback", async () => {
  renderWithProviders(<CommunityPage />);
  await screen.findByText("Community post");
  vi.mocked(communityPostsApi.list).mockRejectedValueOnce(
    new Error("network_unavailable - private details"),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "communityPage.refresh" }),
  );
  expect(
    await screen.findByText("communityErrors.network"),
  ).toBeInTheDocument();
  expect(screen.getByText("Community post")).toBeInTheDocument();
  expect(screen.getByText("communityPage.loadErrorHelp")).toBeInTheDocument();
  expect(screen.queryByText(/private details/)).toBeNull();
  expect(screen.queryByText("communityPage.empty")).toBeNull();
});
it("opens the local article and question composers without publishing", async () => {
  renderWithProviders(<CommunityPage />);
  fireEvent.click(screen.getByRole("button", { name: /communityPage.goPost/ }));
  fireEvent.click(await screen.findByText("communityPage.writeOnPlatform"));
  expect(
    await screen.findByRole("radio", { name: "communityAssist.article" }),
  ).toBeChecked();
  expect(
    screen.getByRole("heading", { level: 2, name: "communityCompose.title" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "communityCompose.publish" }),
  ).toBeDisabled();
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "communityPage.back" }));
  fireEvent.click(screen.getByRole("button", { name: /communityPage.goPost/ }));
  fireEvent.click(await screen.findByText("communityPage.askOnPlatform"));
  expect(
    await screen.findByRole("radio", { name: "communityPage.question" }),
  ).toBeChecked();
  expect(
    screen.getByRole("heading", { level: 2, name: "communityCompose.title" }),
  ).toBeInTheDocument();
  expect(openExternalLinkChecked).not.toHaveBeenCalled();
  expect(communityPostsApi.comment).not.toHaveBeenCalled();
});

it("leaves the composer for the draft library via the post menu", async () => {
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&compose=question"],
  });
  expect(
    await screen.findByRole("radio", { name: "communityPage.question" }),
  ).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: /communityPage.goPost/ }));
  fireEvent.click(await screen.findByText("communityDrafts.title"));
  // The draft library heading replaces the composer instead of the click
  // being swallowed by the still-mounted editor view.
  expect(
    await screen.findByRole("heading", {
      name: "communityDrafts.title",
      level: 2,
    }),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(
      screen.queryByRole("radio", { name: "communityPage.question" }),
    ).toBeNull(),
  );
});

/** Captures IntersectionObserver callbacks so tests can fire visibility. */
function stubIntersectionObservers() {
  const observers: { fire: () => void }[] = [];
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: IntersectionObserverCallback) {
        observers.push({
          fire: () =>
            callback(
              [{ isIntersecting: true } as IntersectionObserverEntry],
              {} as IntersectionObserver,
            ),
        });
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  return observers;
}

it("drops cached posts and cache hints when access is revoked", async () => {
  renderWithProviders(<CommunityPage />);
  await screen.findByText(post.title);
  vi.mocked(communityPostsApi.list).mockRejectedValueOnce(
    Object.assign(new Error("permission_not_granted"), { status: 403 }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "communityPage.refresh" }),
  );
  await screen.findByText("communityErrors.permission");
  expect(screen.queryByText(post.title)).toBeNull();
  expect(screen.queryByText("communityPage.loadErrorHelp")).toBeNull();
});

it.each(["keep", "remove", "move"])(
  "preserves the focus owner on delayed page-two return: %s",
  async (mode) => {
    const observers = stubIntersectionObservers();
    const second = { ...post, id: "p2", title: "Second post" };
    const replacement = { ...post, id: "p3", title: "Replacement" };
    let finish!: (value: { items: (typeof post)[]; total: number }) => void;
    vi.mocked(communityPostsApi.list)
      .mockResolvedValueOnce({ items: [post], total: 2 })
      .mockResolvedValueOnce({ items: [second], total: 2 })
      .mockResolvedValueOnce({ items: [post], total: 2 })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      );
    renderWithProviders(<CommunityPage />, {
      initialEntries: ["/settings/marketplace?tab=community"],
    });
    await screen.findByText(post.title);
    act(() => observers[observers.length - 1]!.fire());
    fireEvent.click(await screen.findByText(second.title));
    fireEvent.click(
      await screen.findByRole("link", { name: /communityPage.back/ }),
    );
    await waitFor(() =>
      expect(communityPostsApi.list).toHaveBeenCalledTimes(4),
    );
    expect(screen.getByRole("link", { name: /Second post/ })).toHaveFocus();
    const input = screen.getByLabelText("communityPage.search");
    if (mode === "move") act(() => input.focus());
    await act(async () =>
      finish({
        items: [
          { ...post, title: "Duplicate post" },
          mode === "keep" ? second : replacement,
        ],
        total: 2,
      }),
    );
    expect(screen.queryByText("Duplicate post")).toBeNull();
    expect(screen.getByText(post.title)).toBeInTheDocument();
    expect(
      mode === "move"
        ? input
        : screen.getByRole("link", {
            name: mode === "keep" ? /Second post/ : /Replacement/,
          }),
    ).toHaveFocus();
  },
);

it("stops paginating once a page adds no new posts", async () => {
  // Platform reports total=3 but page 2 comes back empty: the feed must
  // end there instead of keeping the sentinel on "loading" forever.
  vi.mocked(communityPostsApi.list)
    .mockResolvedValueOnce({ items: [post], total: 3 })
    .mockResolvedValueOnce({ items: [], total: 3 });
  const observers = stubIntersectionObservers();
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community"],
  });
  expect(await screen.findByText("Community post")).toBeInTheDocument();
  // entries(1) < total(3): the loading sentinel sits at the list bottom.
  expect(screen.getByText("common.loading")).toBeInTheDocument();
  act(() => observers[observers.length - 1].fire());
  expect(await screen.findByText("market.noMoreResults")).toBeInTheDocument();
  expect(communityPostsApi.list).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("common.loading")).toBeNull();
  // Scrolling again must not fire another request for a further page.
  expect(observers).toHaveLength(1);
});

it("drops a stale page response when the filter changes mid-flight", async () => {
  const observers = stubIntersectionObservers();
  let releaseStale: (() => void) | null = null;
  vi.mocked(communityPostsApi.list).mockImplementation(
    (page: number, _keyword: string, type: string) => {
      if (page > 1 && type === "all")
        return new Promise((resolve) => {
          releaseStale = () =>
            resolve({
              items: [{ ...post, id: "stale", title: "Stale post" }],
              total: 4,
            });
        });
      return Promise.resolve(
        type === "discussion"
          ? {
              items: [{ ...post, id: "d1", title: "Discussion post" }],
              total: 4,
            }
          : { items: [post], total: 4 },
      );
    },
  );
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community"],
  });
  expect(await screen.findByText("Community post")).toBeInTheDocument();
  // Start page 2 of the current filter, then switch filter while that
  // request is still in flight.
  act(() => observers[observers.length - 1].fire());
  await waitFor(() => expect(communityPostsApi.list).toHaveBeenCalledTimes(2));
  fireEvent.mouseDown(
    screen.getByRole("combobox", { name: "appCenter.category" }),
  );
  fireEvent.click(await screen.findByText("communityPage.discussion"));
  expect(await screen.findByText("Discussion post")).toBeInTheDocument();
  act(() => releaseStale?.());
  await act(async () => {});
  expect(screen.queryByText("Stale post")).toBeNull();
  expect(screen.getByText("Discussion post")).toBeInTheDocument();
});

it("does not hide public content when account status cannot load", async () => {
  vi.mocked(communityConnectionApi.status).mockRejectedValueOnce(
    new Error("offline"),
  );
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  expect(await screen.findByText("Article body")).toBeInTheDocument();
  expect(screen.getByText("Existing comment")).toBeInTheDocument();
  expect(screen.queryByLabelText("communityPage.writeComment")).toBeNull();
});
it("opens sanitized HTML links through the desktop-compatible opener and renders comment markdown as plain text", async () => {
  vi.mocked(communityPostsApi.detail).mockResolvedValueOnce({
    ...post,
    body_html: '<p><a href="/skills/demo"><strong>Resource</strong></a></p>',
  });
  vi.mocked(communityPostsApi.comments).mockResolvedValueOnce({
    total: 1,
    items: [
      {
        id: "c1",
        author_name: "Alice",
        content: "[Example](https://example.com)",
      },
    ],
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  fireEvent.click(await screen.findByText("Resource"));
  expect(openExternalLink).toHaveBeenCalledWith(
    "https://platform.agentscope.io/skills/demo",
  );
  expect(
    screen.getByText("[Example](https://example.com)"),
  ).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Example" })).toBeNull();
});

it("renders uploaded video links with controls and removes image transforms", () => {
  const { container } = renderWithProviders(
    <PostBody
      post={{
        ...post,
        body_html:
          '<a href="https://example.com/demo.mp4?x-oss-process=image/resize,w_1920">Demo</a><video src="https://example.com/native.webm" autoplay onerror="alert(1)"></video>',
      }}
    />,
  );
  const videos = container.querySelectorAll("video");
  expect(videos).toHaveLength(2);
  expect(videos[0]).toHaveAttribute("src", "https://example.com/demo.mp4");
  for (const video of videos) {
    expect(video).toHaveAttribute("controls");
    expect(video).not.toHaveAttribute("autoplay");
    expect(video).not.toHaveAttribute("onerror");
  }
});

it("shows question answers and comments together and submits an answer", async () => {
  vi.mocked(communityPostsApi.detail).mockResolvedValue({
    ...post,
    article_type: "question",
  });
  vi.mocked(communityPostsApi.comments).mockImplementation(
    async (_id, _page, _signal, kind) => ({
      total: 1,
      items: [
        {
          id: kind || "c",
          author_name: "Bob",
          content: kind === "answer" ? "A solution" : "A clarification",
          kind,
        },
      ],
    }),
  );
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  expect(await screen.findByText("A solution")).toBeInTheDocument();
  expect(await screen.findByText("A clarification")).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "communityPage.writeAnswer" }),
  );
  fireEvent.change(screen.getByLabelText("communityPage.writeAnswer"), {
    target: { value: "Try restarting" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "communityPage.sendAnswer" }),
  );
  await waitFor(() =>
    expect(communityPostsApi.comment).toHaveBeenCalledWith(
      "p1",
      "Try restarting",
      "account",
      undefined,
      "answer",
    ),
  );
  await waitFor(() =>
    expect(screen.getByLabelText("communityPage.writeAnswer")).toHaveValue(""),
  );
});

it("toggles favorite next to write-answer on question pages", async () => {
  vi.mocked(communityPostsApi.detail).mockResolvedValue({
    ...post,
    article_type: "question",
  });
  // One-shot: a persistent implementation would leak into later tests,
  // because beforeEach's clearAllMocks does not reset implementations.
  vi.mocked(communityPostsApi.interact).mockResolvedValueOnce({
    favorited: true,
    favorite_count: 2,
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  fireEvent.click(
    await screen.findByRole("button", {
      name: "communityPage.favorite",
      pressed: false,
    }),
  );
  expect(
    await screen.findByRole("button", {
      name: "communityPage.favorited 2",
      pressed: true,
    }),
  ).toBeInTheDocument();
  expect(communityPostsApi.interact).toHaveBeenCalledWith(
    "p1",
    "favorite",
    "account",
  );
});

it("reflects Platform likes and saved state", async () => {
  vi.mocked(communityPostsApi.interact)
    .mockResolvedValueOnce({ liked: true, like_count: 6 })
    .mockResolvedValueOnce({ favorited: true, favorite_count: 1 });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  fireEvent.click(
    (
      await screen.findAllByRole("button", {
        name: "communityPage.like",
        pressed: false,
      })
    )[0],
  );
  expect(
    await screen.findByRole("button", {
      name: "communityPage.like 6",
      pressed: true,
    }),
  ).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", {
      name: "communityPage.favorite",
      pressed: false,
    }),
  );
  expect(
    await screen.findByRole("button", {
      name: "communityPage.favorited 1",
      pressed: true,
    }),
  ).toBeInTheDocument();
  expect(communityPostsApi.interact).toHaveBeenLastCalledWith(
    "p1",
    "favorite",
    "account",
  );
});

it("keeps only one reply composer open at a time", async () => {
  vi.mocked(communityPostsApi.comments).mockResolvedValue({
    items: [
      { id: "c1", author_name: "Bob", content: "First comment" },
      { id: "c2", author_name: "Bob", content: "Second comment" },
    ],
    total: 2,
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  const replyButtons = await screen.findAllByRole("button", {
    name: "communityPage.reply",
  });
  fireEvent.click(replyButtons[0]);
  expect(screen.getAllByLabelText(/communityPage\.replyTo/)).toHaveLength(1);
  fireEvent.click(replyButtons[1]);
  expect(screen.getAllByLabelText(/communityPage\.replyTo/)).toHaveLength(1);
});

it("hides the main composer while a reply is open", async () => {
  vi.mocked(communityPostsApi.comments).mockResolvedValue({
    items: [{ id: "c1", author_name: "Bob", content: "First comment" }],
    total: 1,
  });
  renderWithProviders(<CommunityPage />, {
    initialEntries: ["/market?tab=community&post=p1"],
  });
  expect(
    await screen.findByLabelText("communityPage.writeComment"),
  ).toBeInTheDocument();
  fireEvent.click(
    await screen.findByRole("button", { name: "communityPage.reply" }),
  );
  // Only the reply composer remains; the always-on main box yields.
  expect(screen.queryByLabelText("communityPage.writeComment")).toBeNull();
  expect(screen.getAllByLabelText(/communityPage\.replyTo/)).toHaveLength(1);
  fireEvent.click(
    screen.getByRole("button", { name: "communityPage.cancelReply" }),
  );
  expect(
    await screen.findByLabelText("communityPage.writeComment"),
  ).toBeInTheDocument();
});
