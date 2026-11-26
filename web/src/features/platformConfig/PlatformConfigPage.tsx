import { ArrowLeft, ScanSearch, ShieldCheck, SlidersHorizontal } from "lucide-react";
import { Link } from "react-router-dom";
import { ReproAgents } from "./ReproAgents";
import "./platformConfig.css";

export function PlatformConfigPage() {
  return <section className="view active platform-config" aria-labelledby="platform-config-title">
    <header className="platform-config-header">
      <div className="platform-config-title"><span className="platform-config-icon"><SlidersHorizontal size={24} /></span>
        <div><h1 id="platform-config-title">平台配置</h1><p>管理复议诊断服务与模型</p></div>
      </div>
      <div className="platform-config-header-actions"><span className="platform-config-access"><ShieldCheck size={15} />RM 管理</span>
        <Link className="btn ghost sm" to="/jenkins-failures"><ArrowLeft size={15} />返回失败查询</Link>
      </div>
    </header>
    <div className="platform-config-layout">
      <nav className="platform-config-nav" aria-label="平台配置分类">
        <span className="platform-config-nav-label">配置分类</span>
        <Link to="?section=repro" aria-current="page"><ScanSearch size={19} /><span><strong>复议诊断</strong><small>诊断服务与模型</small></span></Link>
      </nav>
      <div className="platform-config-main"><ReproAgents /></div>
    </div>
  </section>;
}
