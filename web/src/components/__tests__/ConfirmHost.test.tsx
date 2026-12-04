import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ConfirmHost } from "../ConfirmHost";
import { promptDialog } from "../../lib/confirm";

describe("confirmation input", () => {
  it("requires the exact version for button and Enter confirmation", async () => {
    render(<ConfirmHost />);
    const user = userEvent.setup();
    let result!: Promise<string | null>;
    act(() => { result = promptDialog({ matchText: "3.10.2.11", danger: true }); });
    const input = screen.getByRole("textbox");
    const confirm = screen.getByRole("button", { name: "确认" });
    expect(confirm).toBeDisabled();
    await user.type(input, "3.10.2.110{Enter}");
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(confirm).toBeDisabled();
    await user.clear(input);
    await user.type(input, "3.10.2.11");
    expect(confirm).toBeEnabled();
    await user.keyboard("{Enter}");
    expect(await result).toBe("3.10.2.11");
  });
  it("keeps ordinary prompts and Escape cancellation working", async () => {
    render(<ConfirmHost />);
    const user = userEvent.setup();
    let result!: Promise<string | null>;
    act(() => { result = promptDialog({}); });
    await user.type(screen.getByRole("textbox"), "arbitrary text");
    expect(screen.getByRole("button", { name: "确认" })).toBeEnabled();
    await user.keyboard("{Escape}");
    expect(await result).toBeNull();
  });
});
