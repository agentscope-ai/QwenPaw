import type { HarnessModel } from "@/api/modules/harness";

/** Find a model by ID, or the one the plugin recommends if there is no ID. */
export function findHarnessModel(models: HarnessModel[], id?: string | null) {
  return models.find((model) => (id ? model.id === id : model.is_default));
}
