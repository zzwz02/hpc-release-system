export type ArtifactKind =
  | "manual"
  | "ai4sci"
  | "release_note"
  | "data"
  | "manager_review";

export interface ArtifactMeta {
  kind: ArtifactKind;
  name: string;
  final: number; // 0 | 1
  generated_at: string;
}

export interface ArtifactGenerateResponse {
  artifacts: ArtifactMeta[];
}

export interface ArtifactManagerReviewResponse {
  artifact: string;
  bytes: number;
}
