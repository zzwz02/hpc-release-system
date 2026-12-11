/** App & user identity display helpers. */

import type { App } from "../features/appWorkbench/types";

/** Human-readable name: official name plus latest app_info version (from the backend). */
export function displayName(app: Pick<App, "name" | "id"> | null | undefined): string {
  return (app?.name ?? "").trim() || app?.id || "(未命名 app)";
}

export function appSortName(app: Pick<App, "name" | "id"> | null | undefined): string {
  return displayName(app).toLowerCase();
}

/** Two-character uppercase badge initials for user/app avatars. */
export function initials(name: string): string {
  const s = String(name || "").replace(/[^a-zA-Z0-9一-龥]/g, "");
  return (s.slice(0, 2) || "··").toUpperCase();
}

/** Format an owner/user account list using server-supplied display names. */
export function usersLabel(
  accounts: readonly string[] | null | undefined,
  displayNames: Record<string, string>,
  separator = ", ",
): string {
  const items = (accounts ?? [])
    .map((account) => {
      const clean = (account ?? "").trim();
      if (!clean) return "";
      const display = (displayNames[clean] ?? "").trim();
      return display && display !== clean ? display : clean;
    })
    .filter(Boolean);
  return items.join(separator) || "无 owner";
}
