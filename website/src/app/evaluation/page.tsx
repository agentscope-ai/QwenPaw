import type { Metadata } from "next";
import Evaluation from "@/views/Evaluation";
import { buildPageMetadata } from "@/lib/metadata";

export const metadata: Metadata = buildPageMetadata({
  title: "Evaluation",
  description:
    "QwenPaw agent evaluation leaderboard: benchmarks, costs and Pareto frontier across harnesses.",
  path: "/evaluation/",
});

export default function EvaluationPage() {
  return <Evaluation />;
}
