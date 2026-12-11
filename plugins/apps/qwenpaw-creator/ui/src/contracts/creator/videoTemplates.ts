export interface VideoTemplateSummary {
  templateId: string;
  name: string;
  description: string;
  contentType: string;
  scenario: string;
  colorGrade: string;
  defaultTransitionKind: string;
  previewDescription: string;
  iconEmoji: string;
  captionBlueprints: string[];
  energy: "low" | "mid" | "high";
  density: "low" | "mid" | "high";
  decoration: "low" | "mid" | "high";
  source: "builtin" | "user";
  /** Creator plugin version the template was saved with. */
  version?: string;
  /** Replica recipe echo; present only for replica templates. */
  replica?: {
    mode: string;
    editModel: string;
    subjectReferences: string[];
    editPrompt?: string;
    targets?: { personRef: string; subjectIndex: number }[];
    backgroundRef?: string;
  } | null;
}

export interface VideoTemplateListResponse {
  items: VideoTemplateSummary[];
}

export interface SaveAsTemplateRequest {
  projectId: string;
  name: string;
  description?: string;
  iconEmoji?: string;
  timelineId?: string;
}

export interface SaveAsTemplateResponse {
  templateId: string;
  name: string;
  source: "user";
}
