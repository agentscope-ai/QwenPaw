import type { Metadata } from "next";
import ReleaseNotes from "@/views/ReleaseNotes";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = buildPageMetadata({
  title: "Release Notes",
  description: "QwenPaw release notes and changelog.",
  path: "/release-notes/",
});

export default function ReleaseNotesPage() {
  return <ReleaseNotes />;
}
