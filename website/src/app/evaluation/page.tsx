import type { Metadata } from "next";
import Evaluation from "@/views/Evaluation";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "Evaluation",
  description:
    "QwenPaw agent evaluation leaderboard: benchmarks, costs and Pareto frontier across harnesses.",
  alternates: {
    canonical: absoluteUrl("/evaluation/"),
    languages: {
      en: absoluteUrl("/evaluation/"),
      "x-default": absoluteUrl("/evaluation/"),
    },
  },
};

export default function EvaluationPage() {
  return <Evaluation />;
}
