import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MarkdownOutline } from "../MarkdownOutline";

describe("MarkdownOutline", () => {
  it("renders emptyText when items are empty", () => {
    render(<MarkdownOutline items={[]} data-testid="outline" />);
    expect(screen.getByTestId("outline")).toHaveClass("md-outline");
    expect(screen.getByText("目录")).toBeInTheDocument();
    expect(screen.getByText("这份文档暂无小标题。")).toBeInTheDocument();
  });

  it("renders heading levels, active item, and invokes onSelect", async () => {
    const onSelect = vi.fn();
    render(
      <MarkdownOutline
        title="文档目录"
        activeId="sec-2"
        onSelect={onSelect}
        items={[
          { id: "sec-1", title: "总览", level: 1 },
          { id: "sec-2", title: "安装说明", level: 2 },
          { id: "sec-3", title: "高级参数", level: 5 },
        ]}
      />,
    );
    expect(screen.getByRole("navigation", { name: "文档目录" })).toBeInTheDocument();
    const link1 = screen.getByRole("link", { name: "总览" });
    const link2 = screen.getByRole("link", { name: "安装说明" });
    const link3 = screen.getByRole("link", { name: "高级参数" });

    expect(link1).toHaveAttribute("href", "#sec-1");
    expect(link2.closest("li")).toHaveClass("md-outline-row", "lv2", "active");
    expect(link2).toHaveAttribute("aria-current", "location");
    expect(link3.closest("li")).toHaveClass("md-outline-row", "lv4");

    await userEvent.click(link1);
    expect(onSelect).toHaveBeenCalledWith("sec-1");
  });
});
