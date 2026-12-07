/**
 * Zustand UI store — shared cross-tab client-side interaction state.
 *
 * Server data lives in TanStack Query, NOT here. Page-local filter/sort/window
 * state lives inside each feature's own hook/component. This store holds only
 * genuinely cross-tab shared state:
 *   - selectedReleaseId (header / cross-tab release selector)
 *   - selectedApp & edit/dirty mode flags for unsaved-changes guards
 *   - qaEditMode / qaEditReleaseId
 *   - wikiUi
 */

import { create } from "zustand";

export interface WikiUiState {
  selectedId: string;
  filter: string;
  /** "list" | "view" | "edit" | "new" */
  mode: "list" | "view" | "edit" | "new";
}

const initialWikiUi = (): WikiUiState => ({
  selectedId: "",
  filter: "",
  mode: "list",
});

export interface UiStore {
  // ── Shared release selector ────────────────────────────────────────────
  selectedReleaseId: string;
  setSelectedReleaseId: (id: string) => void;

  // ── App workbench ──────────────────────────────────────────────────────
  selectedApp: string;
  setSelectedApp: (id: string) => void;

  appDetailDirty: boolean;
  setAppDetailDirty: (v: boolean) => void;
  componentCompatibilityDirty: boolean;
  setComponentCompatibilityDirty: (v: boolean) => void;
  autoWeeklyReportDirty: boolean;
  setAutoWeeklyReportDirty: (v: boolean) => void;

  appDetailEditMode: boolean;
  setAppDetailEditMode: (v: boolean) => void;

  appDetailEditAppId: string;
  setAppDetailEditAppId: (id: string) => void;

  lateDecisionEditAppId: string;
  setLateDecisionEditAppId: (id: string) => void;

  detailSectionOpen: Record<string, boolean>;
  setDetailSectionOpen: (section: string, open: boolean) => void;

  // ── QA section ─────────────────────────────────────────────────────────
  qaEditMode: boolean;
  setQaEditMode: (v: boolean) => void;

  qaEditReleaseId: string;
  setQaEditReleaseId: (id: string) => void;

  // ── Wiki section ───────────────────────────────────────────────────────
  wikiUi: WikiUiState;
  setWikiUi: (patch: Partial<WikiUiState>) => void;

  // ── Account lifecycle ──────────────────────────────────────────────────
  resetForAccountChange: () => void;
}

export const useUiStore = create<UiStore>((set) => ({
  selectedReleaseId: "",
  setSelectedReleaseId: (id) => set({ selectedReleaseId: id }),

  selectedApp: "",
  setSelectedApp: (id) => set({ selectedApp: id }),

  appDetailDirty: false,
  setAppDetailDirty: (v) => set({ appDetailDirty: v }),
  componentCompatibilityDirty: false,
  setComponentCompatibilityDirty: (v) => set({ componentCompatibilityDirty: v }),
  autoWeeklyReportDirty: false,
  setAutoWeeklyReportDirty: (v) => set({ autoWeeklyReportDirty: v }),

  appDetailEditMode: false,
  setAppDetailEditMode: (v) => set({ appDetailEditMode: v }),

  appDetailEditAppId: "",
  setAppDetailEditAppId: (id) => set({ appDetailEditAppId: id }),

  lateDecisionEditAppId: "",
  setLateDecisionEditAppId: (id) => set({ lateDecisionEditAppId: id }),

  detailSectionOpen: {},
  setDetailSectionOpen: (section, open) =>
    set((s) => ({
      detailSectionOpen: { ...s.detailSectionOpen, [section]: open },
    })),

  qaEditMode: false,
  setQaEditMode: (v) => set({ qaEditMode: v }),

  qaEditReleaseId: "",
  setQaEditReleaseId: (id) => set({ qaEditReleaseId: id }),

  wikiUi: initialWikiUi(),
  setWikiUi: (patch) =>
    set((s) => ({ wikiUi: { ...s.wikiUi, ...patch } })),

  resetForAccountChange: () =>
    set({
      selectedReleaseId: "",
      selectedApp: "",
      appDetailDirty: false,
      componentCompatibilityDirty: false,
      autoWeeklyReportDirty: false,
      appDetailEditMode: false,
      appDetailEditAppId: "",
      lateDecisionEditAppId: "",
      detailSectionOpen: {},
      qaEditMode: false,
      qaEditReleaseId: "",
      wikiUi: initialWikiUi(),
    }),
}));
