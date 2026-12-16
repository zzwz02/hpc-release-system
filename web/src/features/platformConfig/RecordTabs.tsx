import { KeyboardEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { PageHeader } from "../../components/PageHeader";
import { NotificationRecords } from "./NotificationRecords";
import { BuildInterceptions } from "./BuildInterceptions";
import "./operations.css";

const tabs = [{id:"notifications", label:"通知记录"}, {id:"interceptions", label:"构建拦截记录"}];

export function RecordTabs() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") === "interceptions" ? "interceptions" : "notifications";
  function select(id: string) {
    const next = new URLSearchParams({section:"notification-records", tab:id});
    for (const key of ["date_from", "date_to"]) if (params.get(key)) next.set(key, params.get(key)!);
    setParams(next);
  }
  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const next = ({ArrowRight:(index+1)%2, ArrowLeft:(index+1)%2, Home:0, End:1} as Record<string,number>)[event.key];
    if (next === undefined) return;
    event.preventDefault(); select(tabs[next].id);
    event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
  }
  return <div className="platform-operations">
    <PageHeader headingLevel={2} title="通知记录" subtitle="查询通知发送回执与重复构建拦截记录" className="platform-section-heading" />
    <div className="ops-module-tabs" role="tablist" aria-label="记录类型">
      {tabs.map((tab,index) => <button key={tab.id} type="button" role="tab" id={`record-tab-${tab.id}`}
        aria-controls={`record-panel-${tab.id}`} aria-selected={active === tab.id} tabIndex={active === tab.id ? 0 : -1}
        onClick={() => select(tab.id)} onKeyDown={event => navigate(event,index)}>{tab.label}</button>)}
    </div>
    <section key={active} id={`record-panel-${active}`} role="tabpanel" aria-labelledby={`record-tab-${active}`} className="ops-module-panel">
      {active === "interceptions" ? <BuildInterceptions /> : <NotificationRecords embedded />}
    </section>
  </div>;
}
