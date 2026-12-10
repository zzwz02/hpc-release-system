import { Activity, ArrowLeft, Bell, Bot, CalendarClock, Mail, ScanSearch, Server, ShieldCheck, SlidersHorizontal, Sparkles } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { LlmSettings } from "./LlmSettings";
import { NotificationSettings } from "./NotificationSettings";
import { ReproAgents } from "./ReproAgents";
import { ReproNodes } from "./ReproNodes";
import { JiraAgentDefaults } from "./JiraAgentDefaults";
import { OperationsStatus } from "./OperationsStatus";
import { NotificationRecords } from "./NotificationRecords";
import { WeeklyReportScheduleSettings } from "./WeeklyReportScheduleSettings";
import "./platformConfig.css";

export function PlatformConfigPage() {
  const [params] = useSearchParams();
  const section = params.get("section");
  const nodes = section === "nodes";
  const jira = section === "jira-agent";
  const llm = section === "llm";
  const notifications = section === "notifications";
  const operations = section === "operations";
  const records = section === "notification-records";
  const weeklyReport = section === "weekly-report";
  const repro = !nodes && !jira && !llm && !notifications && !weeklyReport && !operations && !records;
  return <section className="view active platform-config" aria-labelledby="platform-config-title">
    <header className="platform-config-header">
      <div className="platform-config-title"><span className="platform-config-icon"><SlidersHorizontal size={24} /></span>
        <div><h1 id="platform-config-title">平台配置</h1><p>管理数字员工、复议诊断、构建节点、通用大模型、自动周报与通知设置</p></div>
      </div>
      <div className="platform-config-header-actions"><span className="platform-config-access"><ShieldCheck size={15} />RM 管理</span>
        <Link
          className="btn ghost sm"
          to={jira ? "/jira-agent" : weeklyReport ? "/weekly-report?tab=auto" : "/jenkins-failures"}
        >
          <ArrowLeft size={15} />
          {jira ? "返回 Jira agent" : weeklyReport ? "返回自动周报" : "返回失败查询"}
        </Link>
      </div>
    </header>
    <div className="platform-config-layout">
      <nav className="platform-config-nav" aria-label="平台配置分类">
        <span className="platform-config-nav-label">配置分类</span>
        <Link to="?section=operations" aria-current={operations ? "page" : undefined}><Activity size={19} /><span><strong>运行状态</strong><small>服务状态与任务积压</small></span></Link>
        <Link to="?section=notification-records" aria-current={records ? "page" : undefined}><Mail size={19} /><span><strong>通知记录</strong><small>发送回执与补发</small></span></Link>
        <Link to="?section=jira-agent" aria-current={jira ? "page" : undefined}><Bot size={19} /><span><strong>Jira agent</strong><small>服务与默认模型</small></span></Link>
        <Link to="?section=repro" aria-current={repro ? "page" : undefined}><ScanSearch size={19} /><span><strong>复议诊断</strong><small>诊断服务与模型</small></span></Link>
        <Link to="?section=nodes" aria-current={nodes ? "page" : undefined}><Server size={19} /><span><strong>复议节点</strong><small>构建资源与优先级</small></span></Link>
        <Link to="?section=llm" aria-current={llm ? "page" : undefined}><Sparkles size={19} /><span><strong>通用大模型</strong><small>QA 分析与周报共用</small></span></Link>
        <Link to="?section=weekly-report" aria-current={weeklyReport ? "page" : undefined}><CalendarClock size={19} /><span><strong>自动周报</strong><small>定时生成与统计窗口</small></span></Link>
        <Link to="?section=notifications" aria-current={notifications ? "page" : undefined}><Bell size={19} /><span><strong>通知设置</strong><small>钉钉机器人与提醒</small></span></Link>
      </nav>
      <div className="platform-config-main">
        {operations ? <OperationsStatus /> : records ? <NotificationRecords /> : jira ? <JiraAgentDefaults /> : llm ? <LlmSettings /> : weeklyReport ? <WeeklyReportScheduleSettings /> : notifications ? <NotificationSettings /> : nodes ? <ReproNodes /> : <ReproAgents />}
      </div>
    </div>
  </section>;
}
