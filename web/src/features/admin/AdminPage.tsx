/**
 * AdminPage — 系统管理 tab.
 *
 * Roles: Admin only (enforced by RequireRole in AppRouter).
 *
 * Two sub-panels:
 *   1. 数据库管理 — 清空数据库 / 删除单个 App
 *   2. 成员管理   — 查看与调整用户角色
 */

import { useState } from "react";
import "./admin.css";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { apiGet, apiPost } from "../../api/http";
import { fetchState } from "../../api/state";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { useUiStore } from "../../store/uiStore";
import { errorMessage } from "../../lib/errorMessage";
import { displayName } from "../../lib/identity";
import { formatGerritUrl } from "../../lib/git";
import { toast } from "../../lib/toast";
import { confirmDialog, promptDialog } from "../../lib/confirm";
import type {
  AdminUser,
  AdminUsersResponse,
  AdminClearDbResponse,
  AdminDeleteAppResponse,
  AdminSetRoleResponse,
} from "./types";
import type { StatePayload } from "../../types/state";
import { ALL_ROLES } from "../../lib/accessControl";

// ---------------------------------------------------------------------------
// Fetchers & constants
// ---------------------------------------------------------------------------

async function fetchUsers(): Promise<AdminUsersResponse> {
  return apiGet<AdminUsersResponse>("/api/platform/admin/users");
}

const ROLE_SOURCE_LABEL: Record<string, string> = {
  local: "内建账号",
  ldap: "域账号",
};

const ROLE_PILL_CLASS: Record<string, string> = {
  RM: "accent",
  Admin: "bad",
  QA: "warn",
  Guest: "neutral",
  SPD: "neutral",
  Owner: "neutral",
};

const ROLE_DESCRIPTIONS: Array<{ role: string; label: string }> = [
  { role: "RM", label: "发布管理" },
  { role: "Owner", label: "App 负责人" },
  { role: "QA", label: "质量测试" },
  { role: "Admin", label: "系统管理" },
  { role: "SPD", label: "交付执行" },
];

// ---------------------------------------------------------------------------
// Sub-panel: database management
// ---------------------------------------------------------------------------

interface DbPanelProps {
  payload: StatePayload | undefined;
  onStateRefresh: () => void;
}

function DbPanel({ payload, onStateRefresh }: DbPanelProps) {
  const [clearConfirm, setClearConfirm] = useState("");
  const [clearPassword, setClearPassword] = useState("");
  const [log, setLog] = useState("");
  const [clearing, setClearing] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const apps = payload?.apps ?? [];

  async function handleClearDb() {
    if (!clearPassword) {
      toast.info("请重新输入 admin 密码以确认");
      return;
    }
    if (!(await confirmDialog({
      title: "清空数据库",
      body: "确认要备份并清空数据库？",
      danger: true,
      confirmText: "备份并清空",
    }))) return;
    setClearing(true);
    setLog("清空中...");
    try {
      const r = await apiPost<AdminClearDbResponse>("/api/platform/admin/clear-db", {
        confirm: clearConfirm,
        password: clearPassword,
      });
      setLog("已清空，备份文件：" + r.backup);
      setClearPassword("");
      setClearConfirm("");
      onStateRefresh();
    } catch (e) {
      toast.error("清空失败：" + errorMessage(e));
      setLog("");
    } finally {
      setClearing(false);
    }
  }

  async function handleDeleteApp(appId: string) {
    const confirmText = await promptDialog({
      title: "删除 App",
      body: `删除 app 会先备份数据库，并删除所有未锁定 release 中的相关 snapshot。\n\n请输入 app_id 确认删除：${appId}`,
      placeholder: appId,
      danger: true,
      confirmText: "删除",
    });
    if (confirmText === null) return;
    if (confirmText !== appId) {
      toast.info(`输入的 app_id 与 ${appId} 不一致，已取消删除`);
      return;
    }
    setDeletingId(appId);
    setLog("删除中...");
    try {
      const r = await apiPost<AdminDeleteAppResponse>(
        "/api/apps/delete",
        { app_id: appId, confirm: confirmText },
      );
      void r;
      setLog(`已删除 ${appId}，操作完成`);
      onStateRefresh();
    } catch (e) {
      setLog("删除失败：" + errorMessage(e));
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="admin-stack">
      {/* Clear database */}
      <div className="panel">
        <div className="panel-head admin-panel-head">
          <h2>清空数据库</h2>
          <span className="pill bad">高危操作</span>
        </div>
        <div className="panel-body">
          <Notice tone="warn" className="mb-12">
            清空前会自动备份当前 SQLite 文件，随后删除 app、release、snapshot、artifact 与审计数据（保留默认账号）。
          </Notice>
          <div className="admin-clear-form">
            <input
              className="input"
              placeholder="输入：CLEAR_DATABASE"
              value={clearConfirm}
              onChange={(e) => setClearConfirm(e.target.value)}
              data-testid="clear-confirm-input"
            />
            <input
              className="input"
              type="password"
              placeholder="再次输入 admin 密码"
              autoComplete="current-password"
              value={clearPassword}
              onChange={(e) => setClearPassword(e.target.value)}
              data-testid="clear-password-input"
            />
            <button
              className="btn danger"
              onClick={handleClearDb}
              disabled={clearing}
              data-testid="clear-db-btn"
            >
              备份并清空数据库
            </button>
          </div>
          {log && (
            <div className="log mt-12" data-testid="admin-log">
              {log}
            </div>
          )}
        </div>
      </div>

      {/* Delete single app */}
      <div className="panel">
        <div className="panel-head admin-panel-head">
          <h2>删除单个 App</h2>
          <span className="count">{apps.length}</span>
        </div>
        <div className="panel-body">
          <p className="hint mt-0 mb-12">
            删除前自动备份数据库；已最终锁定 release 中的 App 不可删除。
          </p>
          <div className="table-wrap">
            <table data-testid="admin-app-table">
              <thead>
                <tr>
                  <th>App</th>
                  <th>Owner</th>
                  <th>Gerrit</th>
                  <th className="ta-r">操作</th>
                </tr>
              </thead>
              <tbody>
                {apps.length > 0 ? (
                  apps.map((app) => {
                    const name = displayName(app);
                    const owners = app.owners ?? [];
                    return (
                      <tr key={app.id}>
                        <td>
                          <span className="fw-600">{name}</span>
                          <div className="small muted mono">{app.id}</div>
                        </td>
                        <td>{owners.join(", ") || "—"}</td>
                        <td className="cell-wrap">
                          {formatGerritUrl(app.git_url)}
                          <div className="small muted">
                            {app.git_branch || ""}
                          </div>
                        </td>
                        <td className="ta-r">
                          <button
                            className="btn danger sm"
                            onClick={() => handleDeleteApp(app.id)}
                            disabled={deletingId === app.id}
                            data-testid={`delete-app-${app.id}`}
                          >
                            删除
                          </button>
                        </td>
                      </tr>
                    );
                  })
                ) : (
                  <tr>
                    <td colSpan={4}>
                      <EmptyState compact title="无数据" />
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sub-panel: member management
// ---------------------------------------------------------------------------

interface MemberPanelProps {
  users: AdminUser[];
  onRefresh: () => void;
}

function MemberPanel({
  users,
  onRefresh,
}: MemberPanelProps) {
  // Local role overrides keyed by username (before save)
  const [roleOverrides, setRoleOverrides] = useState<Record<string, string>>({});
  const [savingUser, setSavingUser] = useState<string | null>(null);
  const [saveLog, setSaveLog] = useState<Record<string, string>>({});

  async function handleSaveRole(username: string) {
    const newRole = roleOverrides[username] ?? users.find((u) => u.username === username)?.role ?? "";
    setSavingUser(username);
    try {
      await apiPost<AdminSetRoleResponse>("/api/platform/admin/users/set-role", {
        username,
        role: newRole,
      });
      setSaveLog((prev) => ({
        ...prev,
        [username]: `已将角色设为 ${newRole}`,
      }));
      // Remove override since it's now saved
      setRoleOverrides((prev) => {
        const next = { ...prev };
        delete next[username];
        return next;
      });
      onRefresh();
    } catch (e) {
      toast.error("保存失败：" + errorMessage(e));
    } finally {
      setSavingUser(null);
    }
  }

  return (
    <div className="panel">
      <div className="panel-head admin-panel-head">
        <h2>成员管理</h2>
        <span className="count">{users.length}</span>
      </div>
      <div className="panel-body">
        <div className="admin-role-legend">
          <span>角色：</span>
          {ROLE_DESCRIPTIONS.map(({ role, label }) => (
            <span key={role} className="admin-role-legend-item">
              <span className={`pill ${ROLE_PILL_CLASS[role] ?? "neutral"}`}>{role}</span>
              <span>{label}</span>
            </span>
          ))}
        </div>
        <div className="table-wrap">
          <table data-testid="members-table">
            <thead>
              <tr>
                <th>用户名</th>
                <th>登录方式</th>
                <th>当前角色</th>
                <th>修改为</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {users.length > 0 ? (
                users.map((u) => {
                  const currentRole = roleOverrides[u.username] ?? u.role;
                  const pillCls = ROLE_PILL_CLASS[u.role] ?? "neutral";
                  return (
                    <tr key={u.username}>
                      <td>
                        <span className="fw-600">
                          {u.display_name
                            ? `${u.display_name} (${u.username})`
                            : u.username}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`pill ${u.auth_source === "ldap" ? "accent" : "neutral"}`}
                        >
                          {ROLE_SOURCE_LABEL[u.auth_source] ?? u.auth_source}
                        </span>
                      </td>
                      <td>
                        <span className={`pill ${pillCls}`}>{u.role}</span>
                      </td>
                      <td>
                        <select
                          className="select sm w-88"
                          value={currentRole}
                          onChange={(e) =>
                            setRoleOverrides((prev) => ({
                              ...prev,
                              [u.username]: e.target.value,
                            }))
                          }
                          data-testid={`role-select-${u.username}`}
                        >
                          {ALL_ROLES.map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <div className="row2">
                          <button
                            className="btn sm primary"
                            onClick={() => handleSaveRole(u.username)}
                            disabled={savingUser === u.username}
                            data-testid={`save-role-${u.username}`}
                          >
                            保存
                          </button>
                          {saveLog[u.username] && (
                            <span className="small muted">
                              {saveLog[u.username]}
                            </span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={5}>
                    <EmptyState compact title="无数据" />
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// AdminPage
// ---------------------------------------------------------------------------

type AdminPane = "db" | "members";

export function AdminPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const [activePane, setActivePane] = useState<AdminPane>("db");

  const selectedReleaseId = useUiStore((s) => s.selectedReleaseId) || undefined;

  // State query for the app table in DbPanel
  const {
    data: stateData,
    isFetching: stateFetching,
    dataUpdatedAt: stateUpdatedAt,
    refetch: refetchState,
    error: stateError,
  } = useQuery({
    queryKey: queryKeys.state.summary(user, selectedReleaseId),
    queryFn: () => fetchState(selectedReleaseId),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  // Users query — only fetched when the members pane is active
  const {
    data: usersData,
    isFetching: usersFetching,
    dataUpdatedAt: usersUpdatedAt,
    refetch: refetchUsers,
    error: usersError,
  } = useQuery({
    queryKey: queryKeys.admin.users(user),
    queryFn: fetchUsers,
    enabled: activePane === "members",
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const users = usersData?.users ?? [];

  return (
    <section className="view active">
      <PageHeader
        title="系统管理"
        actions={(
          <RefreshBar
            dataUpdatedAt={
              activePane === "members" ? usersUpdatedAt : stateUpdatedAt
            }
            isFetching={activePane === "members" ? usersFetching : stateFetching}
            onRefresh={() => {
              if (activePane === "members") void refetchUsers();
              else void refetchState();
            }}
          />
        )}
      />

      {/* Sub-tabs */}
      <div className="subtabs">
        <button
          className={`subtab${activePane === "db" ? " active" : ""}`}
          onClick={() => setActivePane("db")}
          data-testid="admin-tab-db"
        >
          数据库管理
        </button>
        <button
          className={`subtab${activePane === "members" ? " active" : ""}`}
          onClick={() => setActivePane("members")}
          data-testid="admin-tab-members"
        >
          成员管理
        </button>
      </div>

      {/* Error banners */}
      {stateError && activePane === "db" && (
        <Notice tone="error">
          加载失败：{errorMessage(stateError)}
        </Notice>
      )}
      {usersError && activePane === "members" && (
        <Notice tone="error">
          加载成员失败：{errorMessage(usersError)}
        </Notice>
      )}

      {/* Panes */}
      {activePane === "db" && (
        <DbPanel
          payload={stateData}
          onStateRefresh={() => {
            void queryClient.invalidateQueries({ queryKey: queryKeys.state.summary(user, selectedReleaseId) });
          }}
        />
      )}

      {activePane === "members" && (
        <MemberPanel
          users={users}
          onRefresh={() => void refetchUsers()}
        />
      )}
    </section>
  );
}
