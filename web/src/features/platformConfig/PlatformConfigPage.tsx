import { ArrowLeft, Bell, ScanSearch, Server, ShieldCheck, SlidersHorizontal } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { NotificationSettings } from "./NotificationSettings";
import { ReproAgents } from "./ReproAgents";
import { ReproNodes } from "./ReproNodes";
import "./platformConfig.css";

export function PlatformConfigPage() {
  const [params] = useSearchParams();
  const section = params.get("section");
  const isNodes = section === "nodes";
  const isNotifications = section === "notifications";
  const isRepro = !isNodes && !isNotifications;
  return <section className="view active platform-config" aria-labelledby="platform-config-title">
    <header className="platform-config-header">
      <div className="platform-config-title"><span className="platform-config-icon"><SlidersHorizontal size={24} /></span>
        <div><h1 id="platform-config-title">平台配置</h1><p>管理复议诊断服务、模型、构建节点与通知设置</p></div>
      </div>
      <div className="platform-config-header-actions"><span className="platform-config-access"><ShieldCheck size={15} />RM 管理</span>
        <Link className="btn ghost sm" to="/jenkins-failures"><ArrowLeft size={15} />返回失败查询</Link>
      </div>
    </header>
    <div className="platform-config-layout">
      <nav className="platform-config-nav" aria-label="平台配置分类">
        <span className="platform-config-nav-label">配置分类</span>
        <Link to="?section=repro" aria-current={isRepro ? "page" : undefined}><ScanSearch size={19} /><span><strong>复议诊断</strong><small>诊断服务与模型</small></span></Link>
        <Link to="?section=nodes" aria-current={isNodes ? "page" : undefined}><Server size={19} /><span><strong>复议节点</strong><small>构建资源与优先级</small></span></Link>
        <Link to="?section=notifications" aria-current={isNotifications ? "page" : undefined}><Bell size={19} /><span><strong>通知设置</strong><small>钉钉机器人与提醒</small></span></Link>
      </nav>
      <div className="platform-config-main">
        {isNotifications ? <NotificationSettings /> : isNodes ? <ReproNodes /> : <ReproAgents />}
      </div>
    </div>
  </section>;
}
