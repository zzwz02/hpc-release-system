import { ArrowLeft, Bot, ScanSearch, Server, ShieldCheck, SlidersHorizontal } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { ReproAgents } from "./ReproAgents";
import { ReproNodes } from "./ReproNodes";
import { JiraAgentDefaults } from "./JiraAgentDefaults";
import "./platformConfig.css";

export function PlatformConfigPage() {
  const [params] = useSearchParams();
  const nodes = params.get("section") === "nodes";
  const jira = params.get("section") === "jira-agent";
  return <section className="view active platform-config" aria-labelledby="platform-config-title">
    <header className="platform-config-header">
      <div className="platform-config-title"><span className="platform-config-icon"><SlidersHorizontal size={24} /></span>
        <div><h1 id="platform-config-title">平台配置</h1><p>管理数字员工、复议诊断与构建节点</p></div>
      </div>
      <div className="platform-config-header-actions"><span className="platform-config-access"><ShieldCheck size={15} />RM 管理</span>
        <Link className="btn ghost sm" to={jira ? "/jira-agent" : "/jenkins-failures"}><ArrowLeft size={15} />{jira ? "返回 Jira agent" : "返回失败查询"}</Link>
      </div>
    </header>
    <div className="platform-config-layout">
      <nav className="platform-config-nav" aria-label="平台配置分类">
        <span className="platform-config-nav-label">配置分类</span>
        <Link to="?section=jira-agent" aria-current={jira ? "page" : undefined}><Bot size={19} /><span><strong>Jira agent</strong><small>服务与默认模型</small></span></Link>
        <Link to="?section=repro" aria-current={!nodes && !jira ? "page" : undefined}><ScanSearch size={19} /><span><strong>复议诊断</strong><small>诊断服务与模型</small></span></Link>
        <Link to="?section=nodes" aria-current={nodes ? "page" : undefined}><Server size={19} /><span><strong>复议节点</strong><small>构建资源与优先级</small></span></Link>
      </nav>
      <div className="platform-config-main">{jira ? <JiraAgentDefaults /> : nodes ? <ReproNodes /> : <ReproAgents />}</div>
    </div>
  </section>;
}
