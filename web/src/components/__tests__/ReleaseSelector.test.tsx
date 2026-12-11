import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ReleaseSelector } from "../ReleaseSelector";

describe("ReleaseSelector", () => {
  const releases = [
    { id: "r1", name: "3.10.0", phase: "qa" },
    { id: "r2", name: "3.9.0", phase: "released" },
  ];

  it("renders empty placeholder when releases list is empty", () => {
    render(
      <ReleaseSelector
        releases={[]}
        value=""
        onChange={vi.fn()}
        ariaLabel="选择版本"
      />,
    );
    expect(screen.getByText("暂无版本")).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("renders options with required ariaLabel and invokes onChange", async () => {
    const onChange = vi.fn();
    render(
      <ReleaseSelector
        releases={releases}
        value="r1"
        onChange={onChange}
        ariaLabel="选择 release"
        renderOptionLabel={(r) => `${r.name} (${r.phase})`}
      />,
    );
    const select = screen.getByRole("combobox", { name: "选择 release" });
    expect(select).toHaveValue("r1");
    expect(screen.getByRole("option", { name: "3.10.0 (qa)" })).toBeInTheDocument();

    await userEvent.selectOptions(select, "r2");
    expect(onChange).toHaveBeenCalledWith("r2");
  });

  it("supports optional visible label and disabled state", () => {
    render(
      <ReleaseSelector
        releases={releases}
        value="r1"
        onChange={vi.fn()}
        ariaLabel="选择版本"
        label="发布版本"
        disabled
      />,
    );
    expect(screen.getByText("发布版本")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "选择版本" })).toBeDisabled();
  });
});
