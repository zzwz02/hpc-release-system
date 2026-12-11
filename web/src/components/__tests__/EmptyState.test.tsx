import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EmptyState } from "../EmptyState";

describe("EmptyState", () => {
  it("renders title, optional icon, description, action, and compact modifier", () => {
    render(
      <EmptyState
        icon={<span data-testid="empty-ico">!</span>}
        title="暂无记录"
        description="调整筛选条件或刷新重试"
        action={<button type="button">立即刷新</button>}
        compact
        data-testid="empty-box"
      />,
    );
    const box = screen.getByTestId("empty-box");
    expect(box).toHaveClass("empty-state", "empty-state--compact");
    expect(screen.getByTestId("empty-ico")).toBeInTheDocument();
    expect(screen.getByText("暂无记录")).toBeInTheDocument();
    expect(screen.getByText("调整筛选条件或刷新重试")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "立即刷新" })).toBeInTheDocument();
  });
});
