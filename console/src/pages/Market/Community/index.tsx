import actionPaint from "@/styles/primaryAction.module.less";
import { SearchField } from "@/components/interaction/SearchField";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Alert, Avatar, Button, Dropdown, Empty, Spin, Select } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { MessageSquare, RefreshCw, ThumbsUp } from "lucide-react";
import {
  SparkDownLine,
  SparkDocumentLine,
  SparkEditLine,
  SparkMagicNoteLine,
  SparkUserLine,
  SparkVisableLine,
} from "@agentscope-ai/icons";
import { MarketplaceHeader } from "../components/MarketplaceHeader";
import { communityPostsApi, type Post } from "./api";
import AuthorBadges from "./AuthorBadges";
import { PostDetail, QuestionStatus } from "./PostDetail";
import { mediaUrl } from "./media";
export { PostBody } from "./PostBody";
import {
  COMMUNITY_FILTER_TYPES,
  COMMUNITY_POST_TYPES,
  communitySortsForType,
  communityPostActionForType,
} from "@/constants/community";
import { communityErrorKey, communityAccessLost } from "@/utils/communityError";
import styles from "./index.module.less";
import { communityConnectionApi } from "@/api/modules/community";
import {
  latestWritingSession,
  type WritingSession,
} from "@/pages/CommunityFeedback/writingSession";

const PostComposer = lazy(() =>
  import("@/pages/CommunityFeedback/PostComposer").then((module) => ({
    default: module.PostComposer,
  })),
);

const DraftLibrary = lazy(() =>
  import("@/pages/CommunityFeedback/DraftLibrary").then((module) => ({
    default: module.DraftLibrary,
  })),
);

function dedupePosts(posts: Post[], seen = new Set<Post["id"]>()) {
  return posts.filter(({ id }) => {
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

/** Mirrors agentscope-platform-front: "M月D日" for zh, "Mon D" otherwise. */
function formatFeedDate(value: string | undefined, locale: string) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  if (locale.startsWith("zh"))
    return `${date.getMonth() + 1}月${date.getDate()}日`;
  return date.toLocaleDateString(locale, { month: "short", day: "numeric" });
}

/** Sentinel row that triggers the next page when scrolled into view. */
function LoadMoreSentinel({ onVisible }: { onVisible: () => void }) {
  const { t } = useTranslation();
  const nodeRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const node = nodeRef.current;
    if (!node) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) onVisible();
      },
      { rootMargin: "200px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [onVisible]);
  return (
    <div ref={nodeRef} className={styles.sentinel}>
      {t("common.loading")}
    </div>
  );
}

export default function CommunityPage() {
  const { t, i18n } = useTranslation();
  const [params, setParams] = useSearchParams();
  const showingDrafts = params.get("drafts") === "1";
  const requestedEditor = params.get("compose");
  const editor =
    requestedEditor === "question" || requestedEditor === "discussion"
      ? requestedEditor
      : undefined;
  const [resumable, setResumable] = useState<WritingSession>();
  const [accountName, setAccountName] = useState<string | null>(null);
  const [accountAvatar, setAccountAvatar] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    if (!editor) {
      void communityConnectionApi
        .status()
        .then((status) => {
          if (!active) return;
          const connected =
            status.status === "connected" && status.account
              ? status.account
              : null;
          setAccountName(connected ? connected.display_name : null);
          setAccountAvatar(connected ? connected.avatar_url ?? null : null);
          setResumable(
            connected ? latestWritingSession(connected.id) : undefined,
          );
        })
        .catch(() => {
          if (active) {
            setResumable(undefined);
            setAccountName(null);
            setAccountAvatar(null);
          }
        });
    }
    return () => {
      active = false;
    };
  }, [editor, showingDrafts]);
  const openEditor = (path: "write" | "ask", articleType?: string) => {
    const next = new URLSearchParams(params);
    next.delete("post");
    next.delete("drafts");
    next.delete("draft");
    next.set("compose", path === "ask" ? "question" : "discussion");
    if (articleType) next.set("article", articleType);
    else next.delete("article");
    setParams(next);
  };
  const closeEditor = () => {
    const next = new URLSearchParams(params);
    next.delete("compose");
    next.delete("draft");
    next.delete("drafts");
    next.delete("article");
    setParams(next, { replace: true });
  };
  const id = params.get("post");
  const keyword = params.get("keyword") || "";
  const [searchDraft, setSearchDraft] = useState(keyword);
  // History navigation must update the draft without remounting the input.
  useEffect(() => {
    setSearchDraft(keyword);
  }, [keyword, id]);
  const requestedType = params.get("type") || "all";
  const type = COMMUNITY_FILTER_TYPES.some((value) => value === requestedType)
    ? requestedType
    : "all";
  const requestedSort = params.get("sort") || "recommended";
  const sort = (communitySortsForType(type) as string[]).includes(requestedSort)
    ? requestedSort
    : "recommended";

  const requestedArticle = params.get("article") || "";
  const articleType = (COMMUNITY_POST_TYPES as readonly string[]).includes(
    requestedArticle,
  )
    ? requestedArticle
    : undefined;
  const [entries, setEntries] = useState<Post[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [autoLoadBlocked, setAutoLoadBlocked] = useState(false);
  const [error, setError] = useState<string>();
  const [reload, setReload] = useState(0);
  const returnPost = useRef<string | null>(null);
  const feed = useRef<HTMLDivElement>(null);
  const actions = useRef<HTMLDivElement>(null);
  const displaced = useRef<{ node: Element; index: number }>();
  // Only repair focus if the refresh removed the active row.
  useLayoutEffect(() => {
    const previous = displaced.current;
    displaced.current = undefined;
    if (
      !previous ||
      previous.node.isConnected ||
      document.activeElement !== document.body
    )
      return;
    const links =
      feed.current?.querySelectorAll<HTMLAnchorElement>("a[data-post]");
    const next = links?.[Math.min(previous.index, links.length - 1)];
    (
      next ?? actions.current?.querySelector<HTMLInputElement>("input")
    )?.focus();
  }, [entries, loading]);
  const lastQuery = useRef("");
  const pageRef = useRef(1);
  const loadingMoreRef = useRef(false);
  const pageControllerRef = useRef<AbortController | null>(null);
  useEffect(() => {
    if (id) {
      returnPost.current = lastQuery.current ? id : null;
      return;
    }
    if (editor || showingDrafts) return;
    const query = JSON.stringify([keyword, type, sort]);
    const sameQuery = lastQuery.current === query;
    const depth = sameQuery ? pageRef.current : 1;
    if (!sameQuery) {
      setEntries([]);
      setTotal(0);
      lastQuery.current = query;
      pageRef.current = 1;
    }
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    setError(undefined);
    const rememberFocusedRow = () => {
      const node = document.activeElement;
      if (!node?.matches("a[data-post]") || !feed.current?.contains(node))
        return;
      displaced.current = {
        node,
        index: Array.from(
          feed.current.querySelectorAll("a[data-post]"),
        ).indexOf(node),
      };
    };
    // Refresh the loaded prefix atomically. Publishing page one alone
    // would unmount a restored link while later pages are still in flight.
    async function refresh() {
      let page = 1;
      let result = await communityPostsApi.list(
        page,
        keyword,
        type,
        sort,
        signal,
      );
      if (signal.aborted) return;
      // Keep first occurrence order, including pinned posts. Each refresh
      // owns its IDs so an aborted query cannot contaminate its successor.
      const seen = new Set<Post["id"]>();
      const rows = dedupePosts(
        [...(result.pinned || []), ...result.items],
        seen,
      );
      let count = result.total;
      while (page < depth && rows.length < count) {
        result = await communityPostsApi.list(
          ++page,
          keyword,
          type,
          sort,
          signal,
        );
        if (signal.aborted) return;
        const added = dedupePosts(result.items, seen);
        rows.push(...added);
        count = added.length ? result.total : rows.length;
      }
      rememberFocusedRow();
      setEntries(rows);
      setTotal(count);
      pageRef.current = page;
      setAutoLoadBlocked(false);
    }
    void refresh()
      .catch((err) => {
        if (signal.aborted) return;
        if (communityAccessLost(err)) {
          rememberFocusedRow();
          setEntries([]);
          setTotal(0);
          pageRef.current = 1;
        }
        setError(communityErrorKey(err));
      })
      .finally(() => {
        if (!signal.aborted) setLoading(false);
      });
    return () => {
      controller.abort();
      // An in-flight pagination request from the previous filter must not
      // write its pages into the new list either.
      pageControllerRef.current?.abort();
    };
  }, [id, editor, showingDrafts, keyword, type, sort, reload]);
  const loadNextPage = useCallback(() => {
    if (loading || loadingMoreRef.current || entries.length >= total) return;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    const controller = new AbortController();
    pageControllerRef.current = controller;
    const before = entries;
    communityPostsApi
      .list(pageRef.current + 1, keyword, type, sort, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        const merged = dedupePosts([...before, ...result.items]);
        setEntries(merged);
        // The platform total can outrun the pages it actually serves: a
        // page that adds nothing means the feed ended, so clamp the total
        // or the sentinel would keep showing "loading" forever.
        setTotal(
          merged.length === before.length ? merged.length : result.total,
        );
        pageRef.current += 1;
      })
      .catch((err) => {
        if (!controller.signal.aborted && communityAccessLost(err)) {
          setEntries([]);
          setTotal(0);
          pageRef.current = 1;
          setError(communityErrorKey(err));
        }
        // Stop the sentinel from retrying; the manual button stays available.
        if (!controller.signal.aborted) setAutoLoadBlocked(true);
      })
      .finally(() => {
        // Clear the flags even when aborted, or a cancelled request would
        // wedge pagination for the next query.
        if (pageControllerRef.current === controller)
          pageControllerRef.current = null;
        loadingMoreRef.current = false;
        setLoadingMore(false);
      });
  }, [entries, keyword, loading, sort, total, type]);
  const update = (values: Record<string, string>) => {
    const next = new URLSearchParams(params);
    next.delete("page");
    for (const [key, value] of Object.entries({
      tab: "community",
      keyword,
      type,
      sort,
      ...values,
    }))
      next.set(key, value);
    setParams(next);
  };
  const changeType = (next: string) => {
    const nextSort = (communitySortsForType(next) as string[]).includes(sort)
      ? sort
      : "recommended";
    update({ type: next, sort: nextSort });
  };
  const openDrafts = () => {
    const next = new URLSearchParams(params);
    next.delete("post");
    next.delete("draft");
    // The composer view outranks the draft library, so leaving it must
    // clear compose (and the editor-only board) or the click looks dead.
    next.delete("compose");
    next.delete("article");
    next.set("drafts", "1");
    setParams(next);
  };
  const postAction = communityPostActionForType(type);
  const board = postAction?.kind === "write" ? postAction : undefined;
  const postMenuItems = [
    {
      key: "ask",
      label: t("communityPage.askOnPlatform"),
      Icon: SparkEditLine,
    },
    {
      key: "write",
      label: t(board?.labelKey ?? "communityPage.writeOnPlatform"),
      Icon: SparkMagicNoteLine,
    },
    {
      key: "drafts",
      label: t("communityDrafts.title"),
      Icon: SparkDocumentLine,
    },
    ...(resumable
      ? [
          {
            key: "resume",
            label: t("communityAssist.resumeWriting"),
            Icon: SparkEditLine,
          },
        ]
      : []),
  ];
  const handlePostMenu = ({ key }: { key: string }) => {
    if (key === "ask") openEditor("ask");
    else if (key === "write") openEditor("write", board?.articleType);
    else if (key === "drafts") openDrafts();
    else if (key === "resume" && resumable) {
      const next = new URLSearchParams(params);
      next.delete("post");
      next.delete("drafts");
      next.delete("draft");
      // The restored session's own type wins; a stale board from the
      // current editor would override it in PostComposer.
      next.delete("article");
      next.set("compose", resumable.initialType);
      // Reopen the original in-window session, including unsaved edits.
      if (resumable.id && resumable.draftId)
        next.set("draft", resumable.draftId);
      setParams(next);
    }
  };
  const postDropdown = (label: string) => (
    <Dropdown
      trigger={["click"]}
      autoFocus
      menu={{
        items: postMenuItems.map(({ key, label: text, Icon }) => ({
          key,
          label: text,
          icon: <Icon size={16} />,
        })),
        onClick: handlePostMenu,
      }}
    >
      <Button
        type="primary"
        aria-haspopup="menu"
        className={styles.postBtn + " " + actionPaint.primary}
      >
        {label}
        <SparkDownLine />
      </Button>
    </Dropdown>
  );
  const headerActions = (
    <div className={`${styles.headerActions} ${layout.userPost}`}>
      <Link to="/settings/community" className={styles.accountBtn}>
        <Avatar
          size={20}
          src={mediaUrl(accountAvatar ?? undefined)}
          icon={<SparkUserLine />}
        />
        <span className={styles.accountLabel} title={accountName || undefined}>
          {accountName || t("communityPage.account")}
        </span>
      </Link>
      {postDropdown(t("communityPage.goPost"))}
    </div>
  );
  const locale = i18n.resolvedLanguage || i18n.language;
  return (
    <div className={styles.page}>
      <MarketplaceHeader
        activeSection="community"
        extra={editor || showingDrafts || id ? headerActions : undefined}
      />
      {editor ? (
        <Suspense fallback={<Spin />}>
          <PostComposer
            key={`${editor}:${params.get("draft") || "new"}`}
            draftId={params.get("draft") || undefined}
            presentation="page"
            initialType={editor}
            initialArticleType={articleType}
            onClose={closeEditor}
          />
        </Suspense>
      ) : showingDrafts ? (
        <div className={styles.scroll}>
          <Suspense fallback={<Spin />}>
            <DraftLibrary
              onBack={closeEditor}
              onOpen={(draft) => {
                const next = new URLSearchParams(params);
                next.delete("drafts");
                next.set(
                  "compose",
                  draft.type === "question" ? "question" : "discussion",
                );
                next.set("draft", draft.id);
                setParams(next);
              }}
            />
          </Suspense>
        </div>
      ) : (
        <div key={id ? "detail" : "feed"} className={styles.scroll}>
          {id ? (
            <PostDetail key={id} id={id} />
          ) : (
            <div
              className={`${styles.content} ${layout.xframe} ${layout.communityFrame}`}
            >
              <div className={`${styles.feedToolbar} ${layout.feedBar}`}>
                {headerActions}
                <div
                  ref={actions}
                  className={`${styles.feedActions} ${layout.feedControls}`}
                >
                  <SearchField
                    mode="submit"
                    enterOnly
                    placeholder={t("communityPage.search")}
                    className={styles.searchInput}
                    value={searchDraft}
                    onChange={setSearchDraft}
                    onSubmit={(next) => update({ keyword: next })}
                  />
                  <Select
                    className={`${styles.groupFilter} ${layout.scopeFilter}`}
                    aria-label={t("appCenter.category")}
                    value={type}
                    popupMatchSelectWidth={false}
                    onChange={changeType}
                    options={COMMUNITY_FILTER_TYPES.map((value) => ({
                      value,
                      label: t(`communityPage.${value}`),
                    }))}
                  />
                  <Button
                    type="default"
                    className={styles.refreshBtn}
                    icon={<RefreshCw size={14} />}
                    onClick={() => setReload((value) => value + 1)}
                    disabled={loading}
                    aria-label={t("communityPage.refresh")}
                    title={t("communityPage.refresh")}
                  />
                </div>
              </div>
              <div
                className={`${layout.chips} ${layout.communitySort}`}
                role="group"
                aria-label={t("communityPage.sort")}
              >
                {communitySortsForType(type).map((value) => (
                  <button
                    key={value}
                    type="button"
                    className={layout.chip}
                    aria-pressed={sort === value}
                    onClick={() => update({ sort: value })}
                  >
                    {t("communityPage." + value)}
                  </button>
                ))}
              </div>
              {error && (
                <Alert
                  type="error"
                  message={t(error)}
                  description={
                    entries.length
                      ? t("communityPage.loadErrorHelp")
                      : undefined
                  }
                  action={
                    <Button
                      onClick={() => {
                        actions.current
                          ?.querySelector<HTMLInputElement>("input")
                          ?.focus();
                        setReload((v) => v + 1);
                      }}
                    >
                      {t("communityPage.retry")}
                    </Button>
                  }
                />
              )}
              <Spin spinning={loading && Boolean(entries.length)} size="large">
                {loading && !entries.length && (
                  <div className={styles.spinFill}>
                    <Spin size="large" />
                  </div>
                )}
                <div ref={feed} className={`${styles.feed} ${layout.feedList}`}>
                  {!loading && !error && !entries.length && (
                    <Empty
                      description={t(
                        keyword || type !== "all"
                          ? "communityPage.noMatches"
                          : "communityPage.empty",
                      )}
                    />
                  )}
                  {entries.map((post) => {
                    const dateText = formatFeedDate(
                      post.published_at || post.created_at,
                      locale,
                    );
                    const dateLabel = dateText
                      ? post.article_type === "question"
                        ? t("communityPage.askedOn", { date: dateText })
                        : t("communityPage.publishedOn", { date: dateText })
                      : "";
                    return (
                      <Link
                        className={`${styles.post} ${layout.feedItem}`}
                        key={post.id}
                        data-post={post.id}
                        ref={(node) => {
                          if (node && returnPost.current === post.id) {
                            returnPost.current = null;
                            node.focus();
                          }
                        }}
                        to={`?${new URLSearchParams({
                          ...Object.fromEntries(params),
                          tab: "community",
                          post: post.id,
                          sort,
                          type,
                          keyword,
                        })}`}
                      >
                        <div className={styles.postMain}>
                          <div className={styles.postContent}>
                            <div
                              className={`${styles.postTitle} ${layout.feedTitle}`}
                            >
                              <h2>{post.title}</h2>
                              {dateLabel && (
                                <span
                                  className={`${styles.postDate} ${layout.feedDate}`}
                                >
                                  {dateLabel}
                                </span>
                              )}
                            </div>
                            {post.summary && (
                              <p
                                className={`${styles.postSummary} ${layout.feedSummary}`}
                              >
                                {post.summary}
                              </p>
                            )}
                          </div>
                          {mediaUrl(post.cover_url) && (
                            <img
                              className={styles.postCover}
                              src={mediaUrl(post.cover_url)}
                              alt=""
                            />
                          )}
                        </div>
                        <div className={layout.metrics}>
                          {" "}
                          <span>
                            <ThumbsUp size={14} aria-hidden="true" />
                            {post.like_count || 0}
                          </span>
                          <span>
                            <MessageSquare size={14} aria-hidden="true" />
                            {post.comment_count || 0}
                          </span>
                          {typeof post.view_count === "number" && (
                            <span>
                              <SparkVisableLine size={14} aria-hidden="true" />
                              {post.view_count}
                            </span>
                          )}
                        </div>
                        <div
                          className={`${styles.postFooter} ${layout.feedBottom}`}
                        >
                          <div
                            className={`${styles.postStats} ${layout.feedStats}`}
                          >
                            {post.article_type === "question" ? (
                              <QuestionStatus post={post} />
                            ) : (
                              !!post.author_name && (
                                <span className={styles.authorName}>
                                  {post.author_name}
                                  <AuthorBadges
                                    officialIconOnly
                                    identity_badge={post.identity_badge}
                                    identity_badges={post.identity_badges}
                                  />
                                </span>
                              )
                            )}
                            {(post.article_type === "question" ||
                              post.author_name) && (
                              <span
                                className={`${styles.statDivider} ${layout.separator}`}
                                aria-hidden
                              >
                                |
                              </span>
                            )}
                          </div>
                          {!!post.tags?.length && (
                            <div
                              className={`${styles.postTags} ${layout.feedTags}`}
                            >
                              {post.tags.slice(0, 4).map((tag) => (
                                <span key={tag} className={styles.postTag}>
                                  {tag}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      </Link>
                    );
                  })}
                </div>
              </Spin>
              {!loading && entries.length > 0 && (
                <div className={styles.loadMoreRow}>
                  {entries.length < total && autoLoadBlocked ? (
                    <Button onClick={loadNextPage} loading={loadingMore}>
                      {t("market.loadMore")}
                    </Button>
                  ) : entries.length < total ? (
                    <LoadMoreSentinel
                      key={entries.length}
                      onVisible={loadNextPage}
                    />
                  ) : (
                    <span className={styles.noMoreText}>
                      {t("market.noMoreResults")}
                    </span>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
