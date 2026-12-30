import type { Metadata } from "next";
import Evaluation from "@/views/Evaluation";
import { getEvaluationIndex, getEvaluationRun } from "@/lib/content";
import { absoluteUrl } from "@/lib/site";
import { buildPageMetadata } from "@/lib/metadata";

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
  const path = `/evaluation/runs/${id}/`;
  return {
    ...buildPageMetadata({
      title: `Run ${id}`,
      description: `QwenPaw evaluation run ${id}.`,
      path,
    }),
    // Individual runs are deep links; keep them out of the index.
    robots: { index: false, follow: true },
    // No hreflang alternates on a page that is not indexed.
    alternates: { canonical: absoluteUrl(path) },
  };
}

export default async function EvaluationRunPage({
  params,
}: {
  params: Promise<Params>;
}) {
  const { id } = await params;
  // The run itself is inlined so the score is readable without JavaScript; the
  // Evaluation component still reads the `id` param to pick the detail view.
  return <Evaluation initialData={getEvaluationRun(id)} />;
}
