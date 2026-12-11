import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PageHeader } from "../PageHeader";

describe("PageHeader", () => {
  it("renders .page-toolbar as root element with h2 by default", () => {
    const { container } = render(<PageHeader title="发布总览" />);
    const root = container.firstElementChild as HTMLElement;
    expect(root).toHaveClass("page-toolbar");
    expect(screen.getByRole("heading", { level: 2, name: "发布总览" })).toBeInTheDocument();
  });

  it("supports headingLevel={1}, subtitle, meta, and actions inside .page-toolbar", () => {
    render(
      <PageHeader
        headingLevel={1}
        title="平台配置"
        subtitle="管理运行配置与通知策略"
        meta={<span data-testid="meta-pill">3 项</span>}
        actions={<button type="button">保存</button>}
        className="custom-toolbar"
      />,
    );
    const heading = screen.getByRole("heading", { level: 1, name: "平台配置" });
    const toolbar = heading.closest(".page-toolbar");
    expect(toolbar).toHaveClass("page-toolbar", "custom-toolbar");
    expect(screen.getByText("管理运行配置与通知策略").closest(".page-toolbar")).toBe(toolbar);
    expect(screen.getByTestId("meta-pill").closest(".page-toolbar")).toBe(toolbar);
    expect(screen.getByRole("button", { name: "保存" }).closest(".page-toolbar")).toBe(toolbar);
  });
});
