import type { Metadata } from "next";
import Downloads from "@/views/Downloads";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = buildPageMetadata({
  title: "Downloads",
  description:
    "Download QwenPaw for desktop and explore one-click cloud deployment options.",
  path: "/downloads/",
});

export default function DownloadsPage() {
  return <Downloads />;
}
