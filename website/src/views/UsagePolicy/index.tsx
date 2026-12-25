"use client";

import ReactMarkdown from "react-markdown";

/**
 * Usage policy page body. The markdown is read from disk at build time
 * (see `lib/content.ts#getUsagePolicy`) and passed in as a prop, replacing the
 * old Vite `?raw` import so the text is baked into the exported HTML.
 */
export default function UsagePolicy({ content }: { content: string }) {
  return (
    <main className="mx-auto w-full max-w-4xl px-6 py-10 sm:py-14">
      <article className="docs-content" lang="en">
        <ReactMarkdown>{content}</ReactMarkdown>
      </article>
    </main>
  );
}
