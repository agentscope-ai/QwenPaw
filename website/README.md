# QwenPaw Website

Static marketing/docs site for QwenPaw, built with **Next.js (App Router) + static export** and styled with **Tailwind CSS v4**. The production build emits a fully prerendered `out/` directory that is deployed to **GitHub Pages** (custom domain `qwenpaw.agentscope.io`).

Every route is prerendered to real HTML at build time (docs/blog markdown is read from disk), so search engines can crawl the content directly. English is the prerendered/canonical locale; 中文 is switched client-side at runtime.

## Prerequisites

- Node.js 22+
- pnpm (recommended) or npm

## Install

```bash
pnpm install
# or
npm install
```

## Development

```bash
pnpm run dev
# or
npm run dev
```

The `predev` hook first regenerates `public/evaluation/data/index.json` and `public/search-index.json`, then `next dev` starts at `http://localhost:3000`.

## Build

```bash
pnpm run build
# or
npm run build
```

`prebuild` regenerates the evaluation + search indexes, then `next build` statically exports the site. **Output is in `out/`.**

## Preview the export locally

`out/` is plain static files — serve it with any static file server, e.g.:

```bash
npx serve out
```

## Deployment

Deployment to GitHub Pages is automated by `.github/workflows/deploy-website.yml`, which builds the site and publishes `website/out/` (CNAME `qwenpaw.agentscope.io`). Next.js also emits `out/404.html` (from `src/app/not-found.tsx`), which GitHub Pages serves for unknown paths.

## Environment variables

Supabase-backed blog engagement reads build-time public env vars (see `.env`):

- `NEXT_PUBLIC_SUPABASE_URL`
- `NEXT_PUBLIC_SUPABASE_ANON_KEY`

These are optional; blog view/like counts are simply disabled when unset.

`NEXT_PUBLIC_BASE_PATH` (legacy name `VITE_BASE_PATH`) is optional too: set it to
serve the export from a subdirectory such as `/preview/`. It feeds both Next's
`basePath` and the runtime asset prefix in `src/lib/base-path.ts`.

## Project layout

- `src/app/` — App Router routes (`blog/`, `docs/`, `downloads/`, `evaluation/`, `release-notes/`, `usage-policy/`), root `layout.tsx`, `not-found.tsx`, `sitemap.ts`, `robots.ts`. There are no route groups: whether a route shows the site footer is decided by `src/components/SiteFooter.tsx`.
- `src/views/` — page bodies (Home, Docs, Blog, Evaluation, Downloads, ReleaseNotes, UsagePolicy) rendered by the app routes.
- `src/components/` — shared UI components.
- `src/lib/content.ts` — server-only build-time content readers (markdown/JSON from disk).
- `src/i18n/` — i18next resources + client-side language switching.
- `public/` — static assets, `docs/` and `blog/` markdown, evaluation data, fonts.
