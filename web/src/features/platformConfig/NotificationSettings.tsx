import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { apiGet, apiPost } from "../../api/http";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";

export interface ChannelSetting {
  kind: string;
  label: string;
  description?: string;
  enabled: boolean;
  configured: boolean;
  access_token_mask: string;
  secret_mask: string;
  at_user_ids: string[];
  updated_at: string;
  updated_by: string;
}

function ChannelRow({ channel, onSaved }: { channel: ChannelSetting; onSaved: () => Promise<void> }) {
  const [enabled, setEnabled] = useState(channel.enabled);
  const [token, setToken] = useState("");
  const [secret, setSecret] = useState("");
  const [users, setUsers] = useState(channel.at_user_ids.join(", "));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setEnabled(channel.enabled);
    setUsers(channel.at_user_ids.join(", "));
    setToken("");
    setSecret("");
  }, [channel]);

  async function save() {
    setBusy(true);
    try {
      await apiPost("/api/platform/notifications/channels/save", {
        kind: channel.kind,
        enabled,
        access_token: token.trim() ? token.trim() : null,
        secret: secret.trim() ? secret.trim() : null,
        at_user_ids: users.split(/[,，\s]+/).filter(Boolean),
      });
      toast.success(`「${channel.label}」已保存`);
      await onSaved();
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    try {
      await apiPost("/api/platform/notifications/channels/test", { kind: channel.kind });
      toast.success("测试消息已发送");
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <tr data-testid={`channel-${channel.kind}`}>
      <td>
        <b>{channel.label}</b>
        <div className="small muted">{channel.description || channel.kind}</div>
      </td>
      <td>
        <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} aria-label="启用" />
      </td>
      <td>
        <input
          className="input sm"
          type="password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          placeholder={channel.access_token_mask || "未设置"}
          aria-label="ACCESS_TOKEN"
          autoComplete="off"
        />
      </td>
      <td>
        <input
          className="input sm"
          type="password"
          value={secret}
          onChange={(e) => setSecret(e.target.value)}
          placeholder={channel.secret_mask || "未设置"}
          aria-label="SECRET"
          autoComplete="off"
        />
      </td>
      <td>
        <input
          className="input sm"
          value={users}
          onChange={(e) => setUsers(e.target.value)}
          placeholder="钉钉用户 ID，逗号分隔"
          aria-label="@ 用户"
        />
      </td>
      <td className="small muted num">
        {channel.updated_at ? `${channel.updated_by} · ${formatServerTime(channel.updated_at)}` : "—"}
      </td>
      <td className="nowrap">
        <div className="cell-actions">
          <button className="btn primary sm" onClick={() => void save()} disabled={busy}>保存</button>
          <button className="btn ghost sm" onClick={() => void test()} disabled={busy || !channel.configured}>测试</button>
        </div>
      </td>
    </tr>
  );
}

export function NotificationSettings() {
  const [channels, setChannels] = useState<ChannelSetting[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setBusy(true);
    setError("");
    try {
      const data = await apiGet<{ channels: ChannelSetting[] }>("/api/platform/notifications/channels");
      setChannels(data.channels);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    let active = true;
    setBusy(true);
    setError("");
    apiGet<{ channels: ChannelSetting[] }>("/api/platform/notifications/channels")
      .then((data) => {
        if (active) setChannels(data.channels);
      })
      .catch((e) => {
        if (active) setError(errorMessage(e));
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const enabledCount = (channels ?? []).filter((channel) => channel.enabled).length;

  return (
    <>
      <PageHeader
        headingLevel={2}
        title="通知设置"
        subtitle="配置各通知类型的钉钉机器人（未启用不发送，密钥留空保留原值）"
        className="platform-section-heading"
      />
      {error && <Notice tone="error">{error}</Notice>}
      <article className="platform-card" data-testid="notification-settings-pane">
        <header className="platform-card-header">
          <div>
            <h3>钉钉机器人配置</h3>
            <p>{channels ? `${enabledCount} 个已启用 · 共 ${channels.length} 项` : "正在加载配置…"}</p>
          </div>
          <div className="platform-footer-actions">
            <button className="btn sm" disabled={busy} onClick={() => void load()}>
              <RefreshCw size={14} />
              刷新
            </button>
          </div>
        </header>
        <div className="platform-card-body">
          {channels && channels.length === 0 ? (
            <EmptyState compact title="暂无通知渠道" />
          ) : (
            <div className="table-wrap">
              <table className="notification-channels-table">
                <thead>
                  <tr>
                    <th>通知类型</th>
                    <th>启用</th>
                    <th>ACCESS_TOKEN</th>
                    <th>SECRET</th>
                    <th>@ 用户</th>
                    <th>最近修改</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {(channels ?? []).map((channel) => (
                    <ChannelRow key={channel.kind} channel={channel} onSaved={load} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </article>
    </>
  );
}
