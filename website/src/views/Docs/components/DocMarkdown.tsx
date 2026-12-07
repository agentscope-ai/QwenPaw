import { useMemo, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { Link } from "@/components/Link";
import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import rehypeRaw from "rehype-raw";
import { ImageZoom } from "@/components/ImageZoom";
import { CodeBlockWithCopy } from "./CodeBlockWithCopy";
import { slugifyHeading, headingText, buildHeadingIdMap } from "../markdown";

// mermaid touches the DOM at import time; keep it out of the SSR bundle.
const MermaidBlock = dynamic(
  () => import("@/components/MermaidBlock").then((m) => m.MermaidBlock),
  { ssr: false },
);

interface DocMarkdownProps {
  content: string;
  bannerSrc: string;
  isCreatorBanner?: boolean;
}

/** Renders a full doc article body from markdown. */
export function DocMarkdown({
  content,
  bannerSrc,
  isCreatorBanner = false,
}: DocMarkdownProps) {
  const { t } = useTranslation();
  // Heading ids come from the markdown source (pure) so the server prerender,
  // the client hydration render, and React StrictMode's double render all
  // produce identical ids — a render-time counter would drift under StrictMode.
  const headingIdByLine = useMemo(() => buildHeadingIdMap(content), [content]);
  const headingId = (children: ReactNode, line?: number) =>
    (line != null ? headingIdByLine.get(line) : undefined) ??
    slugifyHeading(headingText(children));

  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      rehypePlugins={[rehypeRaw, rehypeHighlight]}
      components={{
        h1: ({ children }) => (
          <>
            <h1>{children}</h1>
            <img
              src={bannerSrc}
              alt=""
              aria-hidden="true"
              className={`docs-title-banner mt-3 mb-5 block w-full ${
                isCreatorBanner
                  ? "docs-title-banner--creator"
                  : "h-[270px] object-cover"
              }`}
            />
          </>
        ),
        pre: ({ children, ...props }) => {
          return (
            <CodeBlockWithCopy>
              <pre {...props}>{children}</pre>
            </CodeBlockWithCopy>
          );
        },
        a: ({ href, children }) => {
          const trimmed = href?.replace(/\.md$/, "") ?? "";
          const isRelative =
            trimmed.startsWith("./") || trimmed.startsWith("/docs/");
          if (isRelative) {
            const path = trimmed.startsWith("./")
              ? "/docs/" + trimmed.slice(2)
              : trimmed;
            const [pathname, hash] = path.split("#");
            const to = hash ? `${pathname}#${hash}` : pathname;
            return <Link to={to}>{children}</Link>;
          }
          return (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          );
        },
        h2: ({ children, node }) => (
          <h2 id={headingId(children, node?.position?.start.line)}>
            {children}
          </h2>
        ),
        h3: ({ children, node }) => (
          <h3 id={headingId(children, node?.position?.start.line)}>
            {children}
          </h3>
        ),
        table: ({ children }) => (
          <div className="docs-table-wrap">
            <table>{children}</table>
          </div>
        ),
        code: ({ className, children, ...props }) => {
          const match = /language-(\w+)/.exec(className || "");
          const langCode = match?.[1];
          if (langCode === "mermaid") {
            const chart = String(children).replace(/\n$/, "");
            return <MermaidBlock chart={chart} />;
          }
          return (
            <code className={className} {...props}>
              {children}
            </code>
          );
        },
        img: ({ src, alt, className }) => {
          const isVideo = /\.(mp4|webm|ogg|mov)(\?|$)/i.test(src ?? "");
          if (isVideo) {
            return (
              <video src={src ?? undefined} controls>
                {alt ?? t("docs.videoNotSupported")}
              </video>
            );
          }
          return (
            <ImageZoom src={src ?? ""} alt={alt ?? ""} className={className} />
          );
        },
      }}
    >
      {content}
    </ReactMarkdown>
  );
}
