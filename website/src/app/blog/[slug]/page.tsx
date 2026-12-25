import type { Metadata } from "next";
import { notFound } from "next/navigation";
import BlogPost from "@/views/Blog/Post";
import {
  getAllBlogSlugs,
  getBlogAdjacent,
  getBlogPost,
  resolveBlogCover,
} from "@/lib/content";
import { absoluteUrl, SITE_NAME, SITE_URL } from "@/lib/site";
import { buildPageMetadata } from "@/lib/metadata";

type Params = { slug: string };

export function generateStaticParams(): Params[] {
  return getAllBlogSlugs().map((slug) => ({ slug }));
}

export async function generateMetadata({
  params,
}: {
  params: Promise<Params>;
}): Promise<Metadata> {
  const { slug } = await params;
  const post = getBlogPost(slug, "en");
  const title = post?.frontmatter.title ?? "Blog";
  const description =
    post?.frontmatter.excerpt ?? "A QwenPaw engineering blog post.";
  return buildPageMetadata({
    title,
    description,
    path: `/blog/${slug}/`,
    type: "article",
    // Posts without a cover fall back to the site share image.
    image: post ? resolveBlogCover(slug, post.frontmatter) : undefined,
  });
}

export default async function BlogPostPage({
  params,
}: {
  params: Promise<Params>;
}) {
  const { slug } = await params;
  if (!getAllBlogSlugs().includes(slug)) notFound();

  const initialPost = getBlogPost(slug, "en");
  const initialAdjacent = getBlogAdjacent(slug, "en");
  const url = absoluteUrl(`/blog/${slug}/`);
  const cover = initialPost
    ? resolveBlogCover(slug, initialPost.frontmatter)
    : undefined;

  const jsonLd = initialPost
    ? [
        {
          "@context": "https://schema.org",
          "@type": "BlogPosting",
          headline: initialPost.frontmatter.title,
          description:
            initialPost.frontmatter.excerpt ?? initialPost.frontmatter.title,
          datePublished: initialPost.frontmatter.date,
          dateModified: initialPost.frontmatter.date,
          ...(initialPost.frontmatter.author
            ? {
                author: {
                  "@type": "Organization",
                  name: initialPost.frontmatter.author,
                },
              }
            : { author: { "@type": "Organization", name: SITE_NAME } }),
          publisher: {
            "@type": "Organization",
            name: SITE_NAME,
            url: SITE_URL,
          },
          mainEntityOfPage: { "@type": "WebPage", "@id": url },
          ...(cover ? { image: cover } : {}),
        },
        {
          "@context": "https://schema.org",
          "@type": "BreadcrumbList",
          itemListElement: [
            {
              "@type": "ListItem",
              position: 1,
              name: "Home",
              item: absoluteUrl("/"),
            },
            {
              "@type": "ListItem",
              position: 2,
              name: "Blog",
              item: absoluteUrl("/blog/"),
            },
            {
              "@type": "ListItem",
              position: 3,
              name: initialPost.frontmatter.title,
              item: url,
            },
          ],
        },
      ]
    : null;

  return (
    <>
      {jsonLd && (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }}
        />
      )}
      <BlogPost
        slug={slug}
        initialPost={initialPost}
        initialAdjacent={initialAdjacent}
      />
    </>
  );
}
