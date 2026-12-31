import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Providers } from "./providers";
import { Nav } from "@/components/Nav";
import { SiteFooter } from "@/components/SiteFooter";
import { getSiteConfig } from "@/lib/content";
import { SITE_NAME, SITE_URL } from "@/lib/site";
import { SITE_SHARE_IMAGE } from "@/lib/metadata";
import { BASE_URL } from "@/lib/base-path";
import "./globals.css";

const DEFAULT_TITLE = "QwenPaw — Works for you, grows with you.";
const DEFAULT_DESCRIPTION =
  "QwenPaw is your personal AI agent workstation running in your own environment. It supports local or cloud deployment, connects to 10+ channels including DingTalk, Feishu, QQ, Discord, and Telegram, and is extensible with Skills and MCP for multi-agent collaboration and memory management.";
const OG_DESCRIPTION =
  "Your personal AI assistant that runs in your own environment. Local or cloud deployment, multi-channel access (DingTalk, Feishu, WeChat, Discord, Telegram), extensible via Skills.";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  applicationName: SITE_NAME,
  title: {
    default: DEFAULT_TITLE,
    template: `%s | ${SITE_NAME}`,
  },
  description: DEFAULT_DESCRIPTION,
  icons: {
    icon: `${BASE_URL}qwenpaw-symbol.svg`,
  },
  verification: {
    google: "kRy3rs7ns4DbvoAKOafWZldfesOJOut0I82DwT7ombg",
    other: {
      "msvalidate.01": "9F648E7030DEAA7958D1CA55FDEB04E1",
      "baidu-site-verification": "codeva-q5MuCpIdd2",
    },
  },
  openGraph: {
    type: "website",
    siteName: SITE_NAME,
    title: DEFAULT_TITLE,
    description: OG_DESCRIPTION,
    url: SITE_URL,
    locale: "en_US",
    alternateLocale: ["zh_CN"],
    images: [
      {
        url: SITE_SHARE_IMAGE.url,
        width: SITE_SHARE_IMAGE.width,
        height: SITE_SHARE_IMAGE.height,
        alt: `${SITE_NAME} — your personal AI agent workstation`,
      },
    ],
  },
  twitter: {
    card: "summary_large_image",
    title: DEFAULT_TITLE,
    description: OG_DESCRIPTION,
    images: [SITE_SHARE_IMAGE.url],
  },
};

// Site-level structured data: organization + website identity, emitted on
// every page so crawlers can attribute content and build rich results.
const siteJsonLd = {
  "@context": "https://schema.org",
  "@graph": [
    {
      "@type": "Organization",
      "@id": `${SITE_URL}/#organization`,
      name: SITE_NAME,
      url: SITE_URL,
      logo: `${SITE_URL}/logo.png`,
    },
    {
      "@type": "WebSite",
      "@id": `${SITE_URL}/#website`,
      name: SITE_NAME,
      url: SITE_URL,
      inLanguage: "en",
      publisher: { "@id": `${SITE_URL}/#organization` },
    },
  ],
};

// A .css file cannot read the site base path, so the font faces are declared
// here instead of globals.css. The font files are preloaded in <body> below.
const fontFaces = ["Newsreader", "Inter"]
  .map(
    (family) =>
      `@font-face{font-family:"${family}";src:url("${BASE_URL}font/${family}.woff2") format("woff2");font-display:swap}`,
  )
  .join("");

export default function RootLayout({ children }: { children: ReactNode }) {
  const config = getSiteConfig();
  return (
    // English is the prerendered/canonical locale; the real language is applied
    // client-side after mount (see SiteLanguageProvider), hence suppress warning.
    <html lang="en" suppressHydrationWarning>
      <body>
        <style dangerouslySetInnerHTML={{ __html: fontFaces }} />
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: JSON.stringify(siteJsonLd) }}
        />
        <link
          rel="preload"
          href={`${BASE_URL}font/Inter.woff2`}
          as="font"
          type="font/woff2"
          crossOrigin="anonymous"
        />
        <link
          rel="preload"
          href={`${BASE_URL}font/Newsreader.woff2`}
          as="font"
          type="font/woff2"
          crossOrigin="anonymous"
        />
        <Providers initialConfig={config}>
          <Nav />
          {children}
          <SiteFooter />
        </Providers>
      </body>
    </html>
  );
}
