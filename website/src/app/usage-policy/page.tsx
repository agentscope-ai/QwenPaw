import type { Metadata } from "next";
import UsagePolicy from "@/views/UsagePolicy";
import { getUsagePolicy } from "@/lib/content";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Usage Policy",
  description: "QwenPaw usage policy and terms.",
  alternates: {
    canonical: absoluteUrl("/usage-policy/"),
    languages: {
      en: absoluteUrl("/usage-policy/"),
      "x-default": absoluteUrl("/usage-policy/"),
    },
  },
};

export default function UsagePolicyPage() {
  // Read at build time so the policy text is baked into the exported HTML.
  const content = getUsagePolicy();
  return <UsagePolicy content={content} />;
}
