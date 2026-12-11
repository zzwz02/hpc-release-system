import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Notice } from "../Notice";

describe("Notice", () => {
  it("defaults to info tone with status role", () => {
    render(<Notice>同步已完成</Notice>);
    const node = screen.getByRole("status");
    expect(node).toHaveClass("notice", "notice-info");
    expect(node).toHaveTextContent("同步已完成");
  });

  it("uses alert role for error and warn tones and status for ok tone", () => {
    const { rerender } = render(<Notice tone="error">保存失败</Notice>);
    expect(screen.getByRole("alert")).toHaveClass("notice-error");

    rerender(<Notice tone="warn">存在未保存变更</Notice>);
    expect(screen.getByRole("alert")).toHaveClass("notice-warn");

    rerender(<Notice tone="ok">操作成功</Notice>);
    expect(screen.getByRole("status")).toHaveClass("notice-ok");
  });

  it("renders optional title, actions, custom role, id, and data-testid", () => {
    render(
      <Notice
        id="custom-notice"
        tone="warn"
        role="status"
        title="注意事项"
        actions={<button type="button">重试</button>}
        data-testid="my-notice"
      >
        请核对版本范围
      </Notice>,
    );
    const node = screen.getByTestId("my-notice");
    expect(node).toHaveAttribute("id", "custom-notice");
    expect(node).toHaveAttribute("role", "status");
    expect(node).toHaveTextContent("注意事项");
    expect(node).toHaveTextContent("请核对版本范围");
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });
});
