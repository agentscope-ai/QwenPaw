import type { Metadata } from "next";
import Benchmarks from "@/views/Evaluation/Benchmarks";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = buildPageMetadata({
  title: "Benchmarks",
  description:
    "Benchmark definitions and methodology behind QwenPaw evaluation.",
  path: "/evaluation/benchmarks/",
});

export default function BenchmarksPage() {
  return <Benchmarks />;
}
