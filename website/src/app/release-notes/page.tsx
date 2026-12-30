import type { Metadata } from "next";
import ReleaseNotes from "@/views/ReleaseNotes";
import { buildPageMetadata } from "@/lib/metadata";
import { getPrerenderedReleaseNotes } from "@/lib/content";

export const metadata: Metadata = buildPageMetadata({
  title: "Release Notes",
  description: "QwenPaw release notes and changelog.",
  path: "/release-notes/",
});

export default function ReleaseNotesPage() {
  // The newest note is inlined so the page has content without JavaScript; the
  // view fetches the remaining versions (and the Chinese text) in the browser.
  return <ReleaseNotes initialReleases={getPrerenderedReleaseNotes()} />;
}
