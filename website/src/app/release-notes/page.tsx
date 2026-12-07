import type { Metadata } from "next";
import ReleaseNotes from "@/views/ReleaseNotes";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Release Notes",
  description: "QwenPaw release notes and changelog.",
  alternates: {
    canonical: absoluteUrl("/release-notes/"),
    languages: {
      en: absoluteUrl("/release-notes/"),
      "x-default": absoluteUrl("/release-notes/"),
    },
  },
};

export default function ReleaseNotesPage() {
  return <ReleaseNotes />;
}
