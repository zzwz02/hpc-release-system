import { describe, it, expect, beforeEach } from "vitest";
import { useUiStore } from "../uiStore";

beforeEach(() => {
  useUiStore.getState().resetForAccountChange();
});

describe("selectedApp", () => {
  it("defaults to empty string", () => {
    expect(useUiStore.getState().selectedApp).toBe("");
  });

  it("updates via setSelectedApp", () => {
    useUiStore.getState().setSelectedApp("app1");
    expect(useUiStore.getState().selectedApp).toBe("app1");
  });
});

describe("app detail dirty/edit mode", () => {
  it("setAppDetailDirty updates flag", () => {
    useUiStore.getState().setAppDetailDirty(true);
    expect(useUiStore.getState().appDetailDirty).toBe(true);
    useUiStore.getState().setAppDetailDirty(false);
    expect(useUiStore.getState().appDetailDirty).toBe(false);
  });

  it("setAppDetailEditMode updates flag", () => {
    useUiStore.getState().setAppDetailEditMode(true);
    expect(useUiStore.getState().appDetailEditMode).toBe(true);
  });

  it("setAppDetailEditAppId updates id", () => {
    useUiStore.getState().setAppDetailEditAppId("myapp");
    expect(useUiStore.getState().appDetailEditAppId).toBe("myapp");
  });
});

describe("detailSectionOpen", () => {
  it("individual sections can be toggled", () => {
    useUiStore.getState().setDetailSectionOpen("doc", true);
    expect(useUiStore.getState().detailSectionOpen["doc"]).toBe(true);

    useUiStore.getState().setDetailSectionOpen("doc", false);
    expect(useUiStore.getState().detailSectionOpen["doc"]).toBe(false);
  });

  it("preserves other sections when one is toggled", () => {
    useUiStore.getState().setDetailSectionOpen("doc", true);
    useUiStore.getState().setDetailSectionOpen("qa", true);
    expect(useUiStore.getState().detailSectionOpen["doc"]).toBe(true);
    expect(useUiStore.getState().detailSectionOpen["qa"]).toBe(true);
  });
});

describe("QA edit mode", () => {
  it("setQaEditMode updates flag", () => {
    useUiStore.getState().setQaEditMode(true);
    expect(useUiStore.getState().qaEditMode).toBe(true);
  });

  it("setQaEditReleaseId updates id", () => {
    useUiStore.getState().setQaEditReleaseId("rel1");
    expect(useUiStore.getState().qaEditReleaseId).toBe("rel1");
  });
});

describe("wiki UI state", () => {
  it("defaults to list mode", () => {
    expect(useUiStore.getState().wikiUi.mode).toBe("list");
  });

  it("setWikiUi patches state", () => {
    useUiStore.getState().setWikiUi({ selectedId: "wiki_123", mode: "view" });
    expect(useUiStore.getState().wikiUi.selectedId).toBe("wiki_123");
    expect(useUiStore.getState().wikiUi.mode).toBe("view");
    expect(useUiStore.getState().wikiUi.filter).toBe("");
  });
});

describe("resetForAccountChange", () => {
  it("clears release, app selection, dirty flags, edit locks, and wiki UI state", () => {
    const store = useUiStore.getState();
    store.setSelectedReleaseId("rel-1");
    store.setSelectedApp("app-1");
    store.setAppDetailDirty(true);
    store.setComponentCompatibilityDirty(true);
    store.setAutoWeeklyReportDirty(true);
    store.setAppDetailEditMode(true);
    store.setAppDetailEditAppId("app-1");
    store.setLateDecisionEditAppId("app-2");
    store.setDetailSectionOpen("doc", true);
    store.setQaEditMode(true);
    store.setQaEditReleaseId("rel-1");
    store.setWikiUi({ selectedId: "w-1", filter: "hpc", mode: "edit" });

    useUiStore.getState().resetForAccountChange();

    const reset = useUiStore.getState();
    expect(reset.selectedReleaseId).toBe("");
    expect(reset.selectedApp).toBe("");
    expect(reset.appDetailDirty).toBe(false);
    expect(reset.componentCompatibilityDirty).toBe(false);
    expect(reset.autoWeeklyReportDirty).toBe(false);
    expect(reset.appDetailEditMode).toBe(false);
    expect(reset.appDetailEditAppId).toBe("");
    expect(reset.lateDecisionEditAppId).toBe("");
    expect(reset.detailSectionOpen).toEqual({});
    expect(reset.qaEditMode).toBe(false);
    expect(reset.qaEditReleaseId).toBe("");
    expect(reset.wikiUi).toEqual({ selectedId: "", filter: "", mode: "list" });
  });
});
