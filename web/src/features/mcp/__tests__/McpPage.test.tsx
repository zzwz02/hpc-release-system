import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { McpPage } from "../McpPage";
import { getInfo, getLogs, getPermissions, getStats, listTokens, type McpStats } from "../mcpApi";
import { useAuth } from "../../../api/AuthContext";

vi.mock("../mcpApi", async () => {
  const actual = await vi.importActual<typeof import("../mcpApi")>("../mcpApi");
  return {
    ...actual,
    getInfo: vi.fn(),
    listTokens: vi.fn(),
    getStats: vi.fn(),
    getLogs: vi.fn(),
    getPermissions: vi.fn(),
  };
});

vi.mock("../../../api/AuthContext", () => ({
  useAuth: vi.fn(),
}));

if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

const SAMPLE_STATS: McpStats = {
  since: "2026-11-03 00:00:00",
  scope: "all",
  totals: { calls: 15, errors: 1, users: 2, sessions: 3, tool_calls: 14 },
  by_tool: [
    { kind: "tool", category: "jira", tool: "jira_pull_issue", calls: 10, errors: 1, avg_ms: 85, users: 2 },
    { kind: "tool", category: "jira", tool: "jira_search", calls: 5, errors: 0, avg_ms: 42, users: 1 },
  ],
  by_token: [
    {
      token_id: 1,
      token_name: "laptop",
      token_prefix: "mcp_abc",
      revoked_at: "",
      username: "alice",
      display_name: "Alice",
      calls: 15,
      errors: 1,
      tool_calls: 14,
      sessions: 3,
      clients: "claude-code",
      last_at: "2026-12-02 10:00:00",
    },
  ],
  by_category: [{ category: "jira", calls: 15, errors: 1, users: 2 }],
  by_user: [
    { username: "alice", display_name: "Alice", calls: 10, errors: 1, tool_calls: 9, last_at: "2026-12-02 10:00:00" },
    { username: "bob", display_name: "Bob", calls: 5, errors: 0, tool_calls: 5, last_at: "2026-12-01 09:00:00" },
  ],
  by_client: [{ client: "claude-code", calls: 15, users: 2 }],
  // Deliberately unsorted to verify the UI defensively sorts descending by date.
  by_day: [
    { day: "2026-11-28", calls: 3, errors: 0, users: 1 },
    { day: "2026-12-02", calls: 8, errors: 1, users: 2 },
    { day: "2026-11-30", calls: 4, errors: 0, users: 1 },
  ],
  top_targets: [],
};

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <McpPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useAuth).mockReturnValue({
    user: { username: "rm", role: "RM", display_name: "RM User" },
    loading: false,
    login: vi.fn(),
    logout: vi.fn(),
    refresh: vi.fn(),
  } as unknown as ReturnType<typeof useAuth>);
  vi.mocked(getInfo).mockResolvedValue({
    endpoint: "https://release.example/mcp",
    server_name: "release-system",
    tools: [],
    can_view_all: true,
    default_jira_projects: ["MC3"],
    guest_jira_write_all: false,
  });
  vi.mocked(listTokens).mockResolvedValue({ tokens: [], active: null });
  vi.mocked(getStats).mockResolvedValue(SAMPLE_STATS);
  vi.mocked(getLogs).mockResolvedValue({ total: 0, items: [] });
  vi.mocked(getPermissions).mockResolvedValue({
    revision: 1,
    guests: [],
    default_jira_projects: ["MC3"],
    columns: [],
    tools: [],
  });
});

describe("McpPage usage statistics", () => {
  it("sorts daily calls descending by date and uses uniform-height scroll containers on summary cards", async () => {
    const { container } = renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "使用统计" }));

    await screen.findByText("12-02");
    const dayLabels = [...container.querySelectorAll(".mcp-day-label")].map((el) => el.textContent);
    expect(dayLabels).toEqual(["12-02", "11-30", "11-28"]);

    const summaryPanels = [...container.querySelectorAll<HTMLElement>(".mcp-grid > .panel")];
    expect(summaryPanels).toHaveLength(3);
    for (const panel of summaryPanels) {
      const scroll = panel.querySelector<HTMLElement>(".mcp-stats-scroll");
      expect(scroll).not.toBeNull();
      expect(scroll?.style.maxHeight).toBe("");
    }
    expect(container.querySelector(".mcp-logs .mcp-stats-scroll")).not.toBeNull();
  });
});
