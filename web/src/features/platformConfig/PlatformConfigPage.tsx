import { CoveragePolicy } from "../coverage/CoveragePolicy";
import { Activity, ArrowLeft, Bell, Bot, CalendarClock, Mail, ScanSearch, Server, ShieldCheck, SlidersHorizontal, Sparkles } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { PageHeader } from "../../components/PageHeader";
import { LlmSettings } from "./LlmSettings";
import { NotificationSettings } from "./NotificationSettings";
import { ReproAgents } from "./ReproAgents";
import { ReproNodes } from "./ReproNodes";
import { JiraAgentDefaults } from "./JiraAgentDefaults";
import { OperationsStatus } from "./OperationsStatus";
import { RecordTabs } from "./RecordTabs";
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
  const coverage = section === "coverage";
  const repro = !coverage && !nodes && !jira && !llm && !notifications && !weeklyReport && !operations && !records;

  return (
    <section className="view active platform-config" aria-labelledby="platform-config-title">
      <PageHeader
        headingLevel={1}
        className="platform-config-header"
        title={
          <span className="platform-config-title-inner">
            <span className="platform-config-icon" aria-hidden="true">
              <SlidersHorizontal size={18} />
            </span>
            <span id="platform-config-title">平台配置</span>
          </span>
        }
        subtitle="集中管理系统运行状态、数字员工、模型与通知配置"
        meta={
          <span className="pill accent">
            <ShieldCheck size={13} aria-hidden="true" />
            RM 管理
          </span>
        }
        actions={
          <Link
            className="btn sm"
            to={coverage ? "/coverage" : jira ? "/jira-agent" : weeklyReport ? "/weekly-report?tab=auto" : "/jenkins-failures"}
          >
            <ArrowLeft size={15} />
            {coverage ? "返回 CICD覆盖率" : jira ? "返回 Jira agent" : weeklyReport ? "返回自动周报" : "返回失败查询"}
          </Link>
        }
      />
      <div className="platform-config-layout">
        <nav className="platform-config-nav" aria-label="平台配置分类">
          <span className="platform-config-nav-label">配置分类</span>
          <Link to="?section=operations" aria-current={operations ? "page" : undefined}>
            <Activity size={18} aria-hidden="true" />
            <span><strong>运行状态</strong><small>服务状态与任务积压</small></span>
          </Link>
          <Link to="?section=coverage" aria-current={coverage ? "page" : undefined}>
            <ShieldCheck size={18} aria-hidden="true" />
            <span><strong>测试覆盖策略</strong><small>CHIP、APP 名单与 ECC</small></span>
          </Link>
          <Link to="?section=notification-records" aria-current={records ? "page" : undefined}>
            <Mail size={18} aria-hidden="true" />
            <span><strong>通知记录</strong><small>通知与构建拦截</small></span>
          </Link>
          <Link to="?section=jira-agent" aria-current={jira ? "page" : undefined}>
            <Bot size={18} aria-hidden="true" />
            <span><strong>Jira agent</strong><small>服务与默认模型</small></span>
          </Link>
          <Link to="?section=repro" aria-current={repro ? "page" : undefined}>
            <ScanSearch size={18} aria-hidden="true" />
            <span><strong>失败分析</strong><small>构建失败的 Agent 配置</small></span>
          </Link>
          <Link to="?section=nodes" aria-current={nodes ? "page" : undefined}>
            <Server size={18} aria-hidden="true" />
            <span><strong>复现节点</strong><small>构建资源与优先级</small></span>
          </Link>
          <Link to="?section=llm" aria-current={llm ? "page" : undefined}>
            <Sparkles size={18} aria-hidden="true" />
            <span><strong>通用大模型</strong><small>QA 分析与周报共用</small></span>
          </Link>
          <Link to="?section=weekly-report" aria-current={weeklyReport ? "page" : undefined}>
            <CalendarClock size={18} aria-hidden="true" />
            <span><strong>自动周报</strong><small>定时生成与统计窗口</small></span>
          </Link>
          <Link to="?section=notifications" aria-current={notifications ? "page" : undefined}>
            <Bell size={18} aria-hidden="true" />
            <span><strong>通知设置</strong><small>钉钉机器人与提醒</small></span>
          </Link>
        </nav>
        <div className="platform-config-main">
          {coverage ? <CoveragePolicy /> : operations ? (
            <OperationsStatus />
          ) : records ? (
            <RecordTabs />
          ) : jira ? (
            <JiraAgentDefaults />
          ) : llm ? (
            <LlmSettings />
          ) : weeklyReport ? (
            <WeeklyReportScheduleSettings />
          ) : notifications ? (
            <NotificationSettings />
          ) : nodes ? (
            <ReproNodes />
          ) : (
            <ReproAgents />
          )}
        </div>
      </div>
    </section>
  );
}
