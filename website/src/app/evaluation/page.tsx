import type { Metadata } from "next";
import Evaluation from "@/views/Evaluation";
import { buildPageMetadata } from "@/lib/metadata";
import { getEvaluationHistory } from "@/lib/content";

export const metadata: Metadata = buildPageMetadata({
  title: "Evaluation",
  description:
    "QwenPaw agent evaluation leaderboard: benchmarks, costs and Pareto frontier across harnesses.",
  path: "/evaluation/",
});

export default function EvaluationPage() {
  // Inlined so the leaderboard is in the prerendered HTML: without it the page
  // shows "0 records" until the browser fetches the dataset.
  return <Evaluation initialData={getEvaluationHistory()} />;
}
