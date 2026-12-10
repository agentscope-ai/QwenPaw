/**
 * Server-only content layer.
 *
 * Reads markdown/JSON from disk at build time so that Next.js static export can
 * bake fully-rendered HTML for every route (the SEO win over the old SPA shell
 * that fetched content in useEffect). Only ever imported from React Server
 * Components / generateStaticParams / generateMetadata — never from client code.
 */
import { existsSync, readFileSync } from "fs";
import { join } from "path";
import { ALL_SLUGS, DOC_GROUPS } from "@/views/Docs/navigation";
import {
  BLOG_POSTS,
  getNextBlogSlug,
  getPrevBlogSlug,
  resolveBlogCover,
} from "@/views/Blog/blogData";
import {
  parseBlogMarkdown,
  compareBlogPostsByDateDesc,
  type BlogFrontmatter,
  type ParsedBlogPost,
} from "@/lib/parseBlogMarkdown";
import { RELEASE_NOTES_DATA, type ReleaseNote } from "@/views/releaseNotesData";
import type { History } from "@/views/Evaluation/types";
import { defaultConfig, type SiteConfig } from "@/config";
import enLocale from "@/i18n/locales/en.json";

/** Re-exported so server pages resolve covers like the /blog list does. */
export { resolveBlogCover };

const ROOT = process.cwd();
const DOCS_DIR = join(ROOT, "public", "docs");
const BLOG_DIR = join(ROOT, "public", "blog");
const RELEASE_NOTES_DIR = join(ROOT, "public", "release-notes");
const SESSION_LIST_SLUG = "qwenpaw-developer-day-collection";

export type Lang = "zh" | "en";

function readFileIfExists(path: string): string {
  return existsSync(path) ? readFileSync(path, "utf-8") : "";
}

/** All doc slugs eligible for static generation (deduped). */
export function getAllDocSlugs(): string[] {
  return Array.from(new Set(ALL_SLUGS));
}

const DOC_TITLE_KEYS = new Map<string, string>(
  DOC_GROUPS.flatMap((g) => g.children).map((c) => [c.slug, c.titleKey]),
);

/** Resolve a dotted i18n key against the English locale bundle. */
function translateEn(key: string): string {
  const value = key
    .split(".")
    .reduce<unknown>(
      (acc, part) =>
        acc && typeof acc === "object"
          ? (acc as Record<string, unknown>)[part]
          : undefined,
      enLocale as unknown,
    );
  return typeof value === "string" ? value : "";
}

/** English doc title for a slug (used for metadata/JSON-LD). */
export function getDocTitle(slug: string): string {
  const key = DOC_TITLE_KEYS.get(slug);
  return key ? translateEn(key) : "";
}

/**
 * Read a doc's markdown for a language, falling back to the language-less file
 * (mirrors the runtime `fetchDocContent` behaviour). Defaults to English, which
 * is the prerendered/canonical locale.
 */
export function getDocMarkdown(slug: string, lang: Lang = "en"): string {
  const localized = readFileIfExists(join(DOCS_DIR, `${slug}.${lang}.md`));
  if (localized) return localized;
  return readFileIfExists(join(DOCS_DIR, `${slug}.md`));
}

/** All blog slugs eligible for static generation. */
export function getAllBlogSlugs(): string[] {
  return BLOG_POSTS.map((post) => post.slug);
}

function readBlogMarkdown(slug: string, lang: Lang): string {
  const localized = readFileIfExists(join(BLOG_DIR, `${slug}.${lang}.md`));
  if (localized) return localized;
  if (lang !== "en") {
    return readFileIfExists(join(BLOG_DIR, `${slug}.en.md`));
  }
  return "";
}

/** Parse a single blog post (English by default). Returns null when missing. */
export function getBlogPost(
  slug: string,
  lang: Lang = "en",
): ParsedBlogPost | null {
  const md = readBlogMarkdown(slug, lang);
  if (!md.trimStart().startsWith("---")) return null;
  return parseBlogMarkdown(md, { sessionList: slug === SESSION_LIST_SLUG });
}

/**
 * List-level blog entry: only what the /blog index cards render. The full
 * markdown `body` is deliberately excluded so the SSG props (and thus the
 * prerendered HTML + RSC flight payload) stay small; bodies belong to
 * /blog/[slug] only.
 */
export type BlogListItem = {
  slug: string;
  cover?: string;
  frontmatter: BlogFrontmatter;
  readMinutes: number;
  sessionCount?: number;
};

/** All blog posts parsed + sorted newest-first, with cover from blogData. */
export function getBlogList(lang: Lang = "en"): BlogListItem[] {
  const items: BlogListItem[] = [];
  for (const { slug } of BLOG_POSTS) {
    const parsed = getBlogPost(slug, lang);
    if (!parsed) continue;
    items.push({
      slug,
      cover: resolveBlogCover(slug, parsed.frontmatter),
      frontmatter: parsed.frontmatter,
      readMinutes: parsed.readMinutes,
      sessionCount: parsed.sessionCount,
    });
  }
  items.sort(compareBlogPostsByDateDesc);
  return items;
}

/**
 * Adjacent (next/prev) blog post link for a slug, computed from the English
 * date-desc list — mirrors the client logic so it can be prerendered.
 */
export function getBlogAdjacent(
  slug: string,
  lang: Lang = "en",
): { slug: string; title: string; direction: "next" | "prev" } | null {
  const sorted = getBlogList(lang);
  const sortedSlugs = sorted.map((item) => item.slug);
  const currentIndex = sortedSlugs.indexOf(slug);
  if (currentIndex < 0) return null;
  const isLast = currentIndex === sortedSlugs.length - 1;
  const adjacentSlug = isLast
    ? getPrevBlogSlug(slug, sortedSlugs)
    : getNextBlogSlug(slug, sortedSlugs);
  if (!adjacentSlug) return null;
  const adjacent = sorted.find((item) => item.slug === adjacentSlug);
  if (!adjacent) return null;
  return {
    slug: adjacentSlug,
    title: adjacent.frontmatter.title,
    direction: isLast ? "prev" : "next",
  };
}

/** Usage policy markdown (replaces the Vite `?raw` import). */
export function getUsagePolicy(): string {
  return readFileIfExists(
    join(ROOT, "src", "views", "UsagePolicy", "usage-policy.md"),
  );
}

/**
 * Read and validate the evaluation dataset (written by the `prebuild` hook).
 * Mirrors the checks the client view makes, so a missing or malformed file
 * prerenders the empty state instead of failing the build.
 */
function readEvaluationHistory(): History | null {
  const raw = readFileIfExists(
    join(ROOT, "public", "evaluation", "data", "index.json"),
  );
  if (!raw) return null;

  let parsed: History;
  try {
    parsed = JSON.parse(raw) as History;
  } catch {
    return null;
  }

  const valid =
    parsed.schema_version === 4 &&
    Array.isArray(parsed.runs) &&
    parsed.runs.every(
      (run) =>
        run.board?.id &&
        Array.isArray(run.records) &&
        ["testing", "official"].includes(run.kind),
    );
  return valid ? parsed : null;
}

/** Evaluation dataset (runs list drives /evaluation/runs/[id] generation). */
export function getEvaluationIndex(): History {
  return readEvaluationHistory() ?? { schema_version: 4, runs: [] };
}

/**
 * Dataset inlined into `/evaluation`, so the leaderboard is in the prerendered
 * HTML instead of appearing only after the browser fetches it.
 */
export function getEvaluationHistory(): History | null {
  return readEvaluationHistory();
}

/** Just the run behind `/evaluation/runs/[id]`; the others are dead weight. */
export function getEvaluationRun(id: string): History | null {
  const history = readEvaluationHistory();
  const run = history?.runs.find((entry) => entry.id === id);
  if (!history || !run) return null;
  return { schema_version: 4, runs: [run] };
}

/**
 * The newest English release note, inlined so `/release-notes/` prerenders real
 * content instead of a loading state. The view still fetches the remaining
 * versions (and the Chinese text) in the browser.
 */
export function getPrerenderedReleaseNotes(): ReleaseNote[] {
  const [latest] = RELEASE_NOTES_DATA;
  if (!latest) return [];

  const content = readFileIfExists(
    join(RELEASE_NOTES_DIR, `${latest.version}.md`),
  );
  if (!content) return [];

  return [{ ...latest, content }];
}

/** Site config read from public/site.config.json (falls back to defaults). */
export function getSiteConfig(): SiteConfig {
  const raw = readFileIfExists(join(ROOT, "public", "site.config.json"));
  if (!raw) return defaultConfig;
  try {
    return { ...defaultConfig, ...(JSON.parse(raw) as Partial<SiteConfig>) };
  } catch {
    return defaultConfig;
  }
}
