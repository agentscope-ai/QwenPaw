import type { Metadata } from "next";
import Benchmarks from "@/views/Evaluation/Benchmarks";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Benchmarks",
  description:
    "Benchmark definitions and methodology behind QwenPaw evaluation.",
  alternates: {
    canonical: absoluteUrl("/evaluation/benchmarks/"),
    languages: {
      en: absoluteUrl("/evaluation/benchmarks/"),
      "x-default": absoluteUrl("/evaluation/benchmarks/"),
    },
  },
};

export default function BenchmarksPage() {
  return <Benchmarks />;
}
