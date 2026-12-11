import { describe, expect, it } from "vitest";
import { appSortName, displayName, initials, usersLabel } from "../identity";

describe("identity helpers", () => {
  it("resolves displayName and appSortName", () => {
    expect(displayName({ id: "lammps", name: "LAMMPS" })).toBe("LAMMPS");
    expect(displayName({ id: "lammps", name: "  " })).toBe("lammps");
    expect(displayName(null)).toBe("(未命名 app)");
    expect(appSortName({ id: "lammps", name: "LAMMPS" })).toBe("lammps");
  });

  it("extracts two-character initials for Latin and CJK names", () => {
    expect(initials("lammps")).toBe("LA");
    expect(initials("开源应用")).toBe("开源");
    expect(initials("a-b_c")).toBe("AB");
    expect(initials("")).toBe("··");
    expect(initials("---")).toBe("··");
  });

  it("formats usersLabel with display names and customizable separator", () => {
    const names = { alice: "Alice Zhang", bob: "bob", carol: "  " };
    expect(usersLabel(["alice", "bob", "carol"], names)).toBe("Alice Zhang, bob, carol");
    expect(usersLabel(["alice", "bob"], names, ",")).toBe("Alice Zhang,bob");
    expect(usersLabel([], names)).toBe("无 owner");
    expect(usersLabel(null, names)).toBe("无 owner");
    expect(usersLabel(["", "   "], names)).toBe("无 owner");
  });
});
