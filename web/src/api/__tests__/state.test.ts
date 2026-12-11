import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiGet } from "../http";
import { fetchState } from "../state";

vi.mock("../http", () => ({
  apiGet: vi.fn(),
}));

describe("fetchState", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(apiGet).mockResolvedValue({ apps: [], releases: [] });
  });

  it("calls /api/state without query params by default", async () => {
    await fetchState();
    expect(apiGet).toHaveBeenCalledWith("/api/state");
  });

  it("includes release_id when provided and omits include_allowed_actions by default", async () => {
    await fetchState("rel-2026");
    expect(apiGet).toHaveBeenCalledWith("/api/state?release_id=rel-2026");

    await fetchState("rel-2026", { includeAllowedActions: false });
    expect(apiGet).toHaveBeenLastCalledWith("/api/state?release_id=rel-2026");
  });

  it("includes include_allowed_actions=1 when requested", async () => {
    await fetchState("rel-2026", { includeAllowedActions: true });
    expect(apiGet).toHaveBeenCalledWith(
      "/api/state?release_id=rel-2026&include_allowed_actions=1",
    );

    await fetchState(undefined, { includeAllowedActions: true });
    expect(apiGet).toHaveBeenLastCalledWith("/api/state?include_allowed_actions=1");
  });
});
