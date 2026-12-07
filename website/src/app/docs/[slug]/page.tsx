import type { Metadata } from "next";
import { notFound } from "next/navigation";
import Docs from "@/views/Docs";
import { getAllDocSlugs, getDocMarkdown, getDocTitle } from "@/lib/content";
import { absoluteUrl, SITE_NAME, SITE_URL } from "@/lib/site";

type Params = { slug: string };

export function generateStaticParams(): Params[] {
  return getAllDocSlugs().map((slug) => ({ slug }));
}

export async function generateMetadata({
  params,
}: {
  params: Promise<Params>;
}): Promise<Metadata> {
  const { slug } = await params;
  const title = getDocTitle(slug) || "Documentation";
  const url = absoluteUrl(`/docs/${slug}/`);
  const description = `${title} — QwenPaw documentation.`;
  return {
    title,
    description,
    alternates: {
      canonical: url,
      languages: { en: url, "x-default": url },
    },
    openGraph: {
      type: "article",
      siteName: SITE_NAME,
      title,
      description,
      url,
    },
    twitter: { card: "summary", title, description },
  };
}

export default async function DocsSlugPage({
  params,
}: {
  params: Promise<Params>;
}) {
  const { slug } = await params;
  if (!getAllDocSlugs().includes(slug)) notFound();

  // `functiondemo` renders a client gallery instead of markdown.
  const initialContent =
    slug === "functiondemo" ? "" : getDocMarkdown(slug, "en");
  const title = getDocTitle(slug) || "Documentation";
  const url = absoluteUrl(`/docs/${slug}/`);

  const jsonLd = [
    {
      "@context": "https://schema.org",
      "@type": "TechArticle",
      headline: title,
      name: title,
      url,
      inLanguage: "en",
      author: { "@type": "Organization", name: SITE_NAME, url: SITE_URL },
      publisher: { "@type": "Organization", name: SITE_NAME, url: SITE_URL },
      mainEntityOfPage: { "@type": "WebPage", "@id": url },
    },
    {
      "@context": "https://schema.org",
      "@type": "BreadcrumbList",
      itemListElement: [
        {
          "@type": "ListItem",
          position: 1,
          name: "Docs",
          item: absoluteUrl("/docs/intro/"),
        },
        { "@type": "ListItem", position: 2, name: title, item: url },
      ],
    },
  ];

  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }}
      />
      <Docs slug={slug} initialContent={initialContent} />
    </>
  );
}
