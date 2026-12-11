import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LoginPage } from "../LoginPage";

vi.mock("../../../api/AuthContext", () => ({
  useAuth: vi.fn(),
}));

import { useAuth } from "../../../api/AuthContext";

describe("LoginPage", () => {
  const login = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(useAuth).mockReturnValue({
      user: undefined,
      ldapStatus: { enabled: false, uri: "" },
      login,
      logout: vi.fn(),
      clearUser: vi.fn(),
    } as unknown as ReturnType<typeof useAuth>);
  });

  it("submits local credentials when LDAP is disabled", async () => {
    login.mockResolvedValueOnce(undefined);
    render(<LoginPage />);

    expect(screen.queryByText("域账号")).not.toBeInTheDocument();
    await userEvent.type(screen.getByPlaceholderText("请输入用户名"), " alice ");
    await userEvent.type(screen.getByPlaceholderText("请输入密码"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "登 录" }));

    expect(login).toHaveBeenCalledWith("alice", "secret", "local");
  });

  it("defaults to ldap when enabled, supports switching, and shows Notice on failure", async () => {
    vi.mocked(useAuth).mockReturnValue({
      user: undefined,
      ldapStatus: { enabled: true, uri: "ldap://example" },
      login,
      logout: vi.fn(),
      clearUser: vi.fn(),
    } as unknown as ReturnType<typeof useAuth>);
    login.mockRejectedValueOnce(new Error("账号或密码错误"));

    render(<LoginPage />);
    expect(screen.getByRole("button", { name: "域账号" })).toHaveClass("active");

    await userEvent.click(screen.getByRole("button", { name: "内建账号" }));
    expect(screen.getByRole("button", { name: "内建账号" })).toHaveClass("active");

    await userEvent.type(screen.getByPlaceholderText("请输入用户名"), "bob");
    await userEvent.type(screen.getByPlaceholderText("请输入密码"), "badpass");
    await userEvent.click(screen.getByRole("button", { name: "登 录" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveAttribute("id", "lpError");
    expect(alert).toHaveTextContent("账号或密码错误");
    await waitFor(() => {
      expect(screen.getByPlaceholderText("请输入密码")).toHaveValue("");
    });
  });
});
