import type { Metadata } from "next";
import UsagePolicy from "@/views/UsagePolicy";
import { getUsagePolicy } from "@/lib/content";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = buildPageMetadata({
  title: "Usage Policy",
  description: "QwenPaw usage policy and terms.",
  path: "/usage-policy/",
});

export default function UsagePolicyPage() {
  // Read at build time so the policy text is baked into the exported HTML.
  const content = getUsagePolicy();
  return <UsagePolicy content={content} />;
}
