import type { Metadata } from "next";
import { SITE_NAME, SITE_URL, absoluteUrl } from "@/lib/site";

/** Default share image, declared once so every page references the same file. */
export const SITE_SHARE_IMAGE = {
  url: `${SITE_URL}/qwenpaw_ip.png`,
  width: 804,
  height: 804,
};

type PageMetadataInput = {
  title: string;
  description: string;
  /** Site-relative path with a leading slash, e.g. "/downloads/". */
  path: string;
  /** "article" for blog posts and docs pages; defaults to "website". */
  type?: "website" | "article";
  /** Cover image of this page; defaults to the site share image. */
  image?: string;
};

/**
 * Metadata for a standalone page.
 *
 * `openGraph` and `twitter` have to be set per page: a page that leaves either
 * one out inherits the root layout's object as a whole, including the home URL
 * and title. The root share image is not inherited either, so it is set here.
 */
export function buildPageMetadata({
  title,
  description,
  path,
  type = "website",
  image,
}: PageMetadataInput): Metadata {
  const url = absoluteUrl(path);
  // Next does not apply the root layout's title template to share titles.
  const shareTitle = `${title} | ${SITE_NAME}`;
  const images = image
    ? [{ url: image }]
    : [{ ...SITE_SHARE_IMAGE, alt: title }];
  return {
    title,
    description,
    alternates: {
      canonical: url,
      languages: { en: url, "x-default": url },
    },
    openGraph: {
      type,
      siteName: SITE_NAME,
      title: shareTitle,
      description,
      url,
      locale: "en_US",
      alternateLocale: ["zh_CN"],
      images,
    },
    twitter: {
      card: "summary_large_image",
      title: shareTitle,
      description,
      images,
    },
  };
}
