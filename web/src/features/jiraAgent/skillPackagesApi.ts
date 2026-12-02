import { apiGetBlob, apiPost } from "../../api/http";

export type SkillTarget = { agent_group: string; executor_backend: string; connection_id: string };
export type SkillChange = { path: string; status: string; diff: string; binary: boolean; mode_changed: boolean };
export type SkillUpload = { id: string; pack_id: string; filename: string; files: number };
export type SkillComparison = { comparison_id: string; matched: boolean; error: string; changes: SkillChange[]; pack_id: string; actual_id: string };
export type SkillPreview = { before_id: string; after_id: string; target: Record<string, string>; changes: SkillChange[] };
export type SkillUpdate = { id: string; before_id: string; after_id: string; status: string; created_by: string; created_at: string; error: string };
export async function uploadSkill(group: string, file: File) {
  if (file.size > 8 * 1024 * 1024) throw new Error("Skill ZIP 不能超过 8 MiB");
  const encoded = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(",")[1]); reader.onerror = reject; reader.readAsDataURL(file);
  });
  return apiPost<SkillUpload>("/api/jira-agent/skills/uploads", { agent_group: group, filename: file.name, content_base64: encoded });
}
export const compareSkill = (uid: string, target: SkillTarget) => apiPost<SkillComparison>(`/api/jira-agent/skills/uploads/${uid}/compare`, target);
export const previewSkill = (target: SkillTarget, upload_id: string, candidate_id = "") => apiPost<SkillPreview>("/api/jira-agent/skills/preview", { ...target, upload_id, candidate_id });
export const applySkill = (target: SkillTarget, upload_id: string, candidate_id: string, preview: SkillPreview) => apiPost<{ id: string; status: string }>("/api/jira-agent/skills/apply", { ...target, upload_id, candidate_id, ...preview });
export const skillUpdates = (target: SkillTarget) => apiPost<{ updates: SkillUpdate[] }>("/api/jira-agent/skills/history", target);
export const reconcileSkill = (target: SkillTarget, id: string) => apiPost<{ updates: SkillUpdate[] }>(`/api/jira-agent/skills/updates/${id}/reconcile`, target);
export const skillBackup = (id: string) => apiGetBlob(`/api/jira-agent/skills/updates/${id}/backup`);
export async function downloadSkillPackage(kind: "jobs" | "candidates", id: string) {
  const blob = await apiGetBlob(`/api/jira-agent/skills/${kind}/${id}/download`);
  saveSkillFile(blob, `${kind === "jobs" ? "baseline" : "candidate"}-skill.zip`);
}
export function saveSkillFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob); const link = document.createElement("a");
  link.href = url; link.download = filename; link.click(); URL.revokeObjectURL(url);
}
