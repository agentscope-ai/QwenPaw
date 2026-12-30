import { useState } from "react";
import { Check, Copy } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import { ExternalMarkdownLink } from "../components/Markdown/externalLinkComponents";
import styles from "./index.module.less";

function UpdateCodeBlock({ code }: { code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard.writeText(code).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  };

  return (
    <div className={styles.codeBlock}>
      <code className={styles.codeBlockInner}>{code}</code>
      <button
        className={`${styles.copyBtn} ${
          copied ? styles.copyBtnCopied : styles.copyBtnDefault
        }`}
        onClick={handleCopy}
        title="Copy"
      >
        {copied ? <Check size="1em" /> : <Copy size="1em" />}
      </button>
    </div>
  );
}

export default function AppBrandMarkdown({ children }: { children: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm, remarkMath]}
      rehypePlugins={[rehypeKatex]}
      components={{
        a: ExternalMarkdownLink,
        code({ node, className, children, ...props }) {
          const match = /language-(\w+)/.exec(className || "");
          const isBlock =
            node?.position?.start?.line !== node?.position?.end?.line || match;
          return isBlock ? (
            <UpdateCodeBlock code={String(children).replace(/\n$/, "")} />
          ) : (
            <code className={styles.codeInline} {...props}>
              {children}
            </code>
          );
        },
      }}
    >
      {children}
    </ReactMarkdown>
  );
}
