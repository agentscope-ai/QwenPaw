import type { Metadata } from "next";
import Downloads from "@/views/Downloads";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Downloads",
  description:
    "Download QwenPaw for desktop and explore one-click cloud deployment options.",
  alternates: {
    canonical: absoluteUrl("/downloads/"),
    languages: {
      en: absoluteUrl("/downloads/"),
      "x-default": absoluteUrl("/downloads/"),
    },
  },
};

export default function DownloadsPage() {
  return <Downloads />;
}
