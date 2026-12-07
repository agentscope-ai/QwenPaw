import type { Metadata } from "next";
import Evaluation from "@/views/Evaluation";
import { getEvaluationIndex } from "@/lib/content";
import { absoluteUrl } from "@/lib/site";

type Params = { id: string };

export function generateStaticParams(): Params[] {
  return getEvaluationIndex().runs.map((run) => ({ id: run.id }));
}

export async function generateMetadata({
  params,
}: {
  params: Promise<Params>;
}): Promise<Metadata> {
  const { id } = await params;
  const url = absoluteUrl(`/evaluation/runs/${id}/`);
  return {
    title: `Run ${id}`,
    description: `QwenPaw evaluation run ${id}.`,
    // Individual runs are deep links; keep them out of the index.
    robots: { index: false, follow: true },
    alternates: { canonical: url },
  };
}

export default function EvaluationRunPage() {
  // The Evaluation component reads the `id` param and loads run data client-side.
  return <Evaluation />;
}
