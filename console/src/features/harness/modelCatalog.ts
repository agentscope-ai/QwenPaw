import type { HarnessModel } from "@/api/modules/harness";

/** Find a model by ID, or the one the plugin recommends if there is no ID. */
export function findHarnessModel(models: HarnessModel[], id?: string | null) {
  const found = models.find((row) => (id ? row.id === id : row.is_default));
  return models.find((row) => row.id === found?.alias_for) ?? found;
}

/** A resolved alias is only a saved name, so it is not offered as a choice. */
export function harnessModelChoices(models: HarnessModel[]) {
  return models.filter((row) => findHarnessModel(models, row.id) === row);
}

/** Compact names for the picker and the two ends of a chat handoff. */
export function compactModelLabel(harness: string, model: string) {
  if (harness === "codex" && /^gpt[- ]\d/i.test(model)) {
    return model
      .slice(4)
      .replace(/-([a-z])/gi, (_, letter: string) => " " + letter.toUpperCase());
  }
  if (harness === "qwenpaw" && /^qwen[\d.]+-(max|plus|flash)$/i.test(model)) {
    return model
      .replace(/^qwen/i, "Qwen")
      .replace(/-([a-z])/i, (_, letter: string) => " " + letter.toUpperCase());
  }
  return model;
}
