import { describe, expect, it } from "vitest";
import {
  ALL_ROLES,
  can,
  canAccessTab,
  rolesForCapability,
  rolesForTab,
} from "../accessControl";

describe("shared access control", () => {
  it("loads the canonical role catalog", () => {
    expect(ALL_ROLES).toEqual(["RM", "Owner", "QA", "Guest", "Admin", "SPD"]);
  });

  it("uses the requested diagnostic tab matrices", () => {
    expect(rolesForTab("cicd")).toEqual(["RM", "Owner", "SPD"]);
    expect(rolesForTab("jenkins-failures")).toEqual(["RM", "Owner", "SPD", "QA"]);
    expect(rolesForTab("cicd-assistant")).toEqual(["RM", "Owner", "SPD"]);
    expect(rolesForTab("jira-agent")).toEqual(["RM", "Owner"]);
    expect(rolesForTab("weekly-report")).toEqual(["RM", "Owner"]);
    expect(rolesForTab("mcp")).toEqual(["RM", "Owner", "QA", "SPD", "Guest"]);
    expect(canAccessTab("Guest", "mcp")).toBe(true);
    expect(can("Guest", "mcp.tools.all")).toBe(false);
    expect(can("Guest", "mcp.tool.jira_search")).toBe(true);
    expect(rolesForCapability("mcp.permissions.manage")).toEqual(["RM"]);
    expect(rolesForCapability("mcp.logs.view.all")).toEqual(["RM"]);
    expect(canAccessTab("Admin", "admin")).toBe(true);
    expect(canAccessTab("Admin", "dashboard")).toBe(false);
    expect(rolesForTab("platform-config")).toEqual(["RM"]);
  });

  it("exposes operation-level capabilities separately from tabs", () => {
    expect(rolesForCapability("qa.edit")).toEqual(["RM", "QA"]);
    expect(can("Owner", "artifact.generate")).toBe(true);
    expect(can("Owner", "artifact.export.test_scope")).toBe(false);
    expect(can("SPD", "cicd.delivery.return")).toBe(true);
    expect(rolesForCapability("app.app_info.sync")).toEqual(["RM", "Owner"]);
    expect(rolesForCapability("notification.manage")).toEqual(["RM"]);
    expect(rolesForCapability("llm.manage")).toEqual(["RM"]);
    expect(rolesForCapability("weekly-report.personal.own")).toEqual(["Owner"]);
    expect(rolesForCapability("app.app_info.expand_qa_scope")).toEqual(["QA"]);
  });
});
