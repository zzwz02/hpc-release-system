import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { apiGet, apiPost } from "../../api/http";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { operationsApi, shanghaiDay } from "./operationsTypes";

interface BuildRef {job_name:string; build_number:number; build_url:string}
interface Receipt {
  id:number; created_at:string; official_name:string; message:string;
  reason:string; build:BuildRef; reference:BuildRef;
  inputs:{maca_version:string; arch:string; product:string; build_type:string; git_url:string; git_branch:string; source_kind:string; source_revision:string};
}
interface Records {items:Receipt[];total:number;page:number;page_size:number}
interface Retention {revision:number; success_days:number; interception_days:number; baseline_count:number; interception_count:number}
const reasons = {already_succeeded:"已有成功构建", already_running:"已有任务正在构建"};

function BuildLink({value}:{value:BuildRef}) {
  const safe = /^https?:\/\//i.test(value.build_url);
  return safe ? <a href={value.build_url} target="_blank" rel="noopener noreferrer">{value.job_name} #{value.build_number}</a>
    : <span>{value.job_name} #{value.build_number}</span>;
}

export function BuildInterceptions() {
  const [params,setParams] = useSearchParams();
  const query = new URLSearchParams({date_from:params.get("date_from") || shanghaiDay(29),date_to:params.get("date_to") || shanghaiDay(),
    job:params.get("job") || "",app:params.get("app") || "",version:params.get("version") || "",reason:params.get("reason") || "",page:params.get("page") || "1"}).toString();
  const [filters,setFilters] = useState(() => Object.fromEntries(new URLSearchParams(query)));
  const [data,setData] = useState<Records>();
  const [retention,setRetention] = useState<Retention>();
  const [draft,setDraft] = useState({success_days:"365",interception_days:"90"});
  const [busy,setBusy] = useState(false), [saving,setSaving] = useState(false);
  const [error,setError] = useState(""), [retentionError,setRetentionError] = useState(""), [notice,setNotice] = useState("");
  const sequence = useRef(0);
  const load = useCallback(async () => {
    const id = ++sequence.current; setBusy(true);setError("");
    try {const result = await apiGet<Records>(`${operationsApi}/build-interceptions?${query}`); if(id===sequence.current)setData(result);}
    catch(e){if(id===sequence.current){setError(errorMessage(e));setData(undefined);}}
    finally{if(id===sequence.current)setBusy(false);}
  },[query]);
  useEffect(() => {setFilters(Object.fromEntries(new URLSearchParams(query)));void load();return()=>{sequence.current++;};},[query,load]);
  useEffect(() => {
    let active=true;
    apiGet<Retention>(`${operationsApi}/build-retention`).then(result=>{
      if(active){setRetention(result);setDraft({success_days:String(result.success_days),interception_days:String(result.interception_days)});}
    }).catch(e=>{if(active)setRetentionError(errorMessage(e));});
    return()=>{active=false;};
  },[]);
  function apply(event:FormEvent){event.preventDefault();setParams({section:"notification-records",tab:"interceptions",...filters,page:"1"});}
  function page(number:number){const next=new URLSearchParams(params);next.set("page",String(number));setParams(next);}
  async function save(event:FormEvent){
    event.preventDefault();if(!retention || saving)return;
    setSaving(true);setRetentionError("");setNotice("");
    try{
      const result=await apiPost<Retention>(`${operationsApi}/build-retention`,{expected_revision:retention.revision,
        success_days:Number(draft.success_days),interception_days:Number(draft.interception_days)});
      setRetention(result);setNotice("保留期限已保存，后台将自动分批清理到期记录。");
    }catch(e){setRetentionError(errorMessage(e));}finally{setSaving(false);}
  }
  const change=(key:string,value:string)=>setFilters(old=>({...old,[key]:value}));
  return <div className="cicd-operations">
    <form className="platform-card ops-filters" onSubmit={apply}>
      <label>拦截开始日期<input className="input" type="date" required value={filters.date_from} onChange={e=>change("date_from",e.target.value)}/></label>
      <label>拦截结束日期<input className="input" type="date" required min={filters.date_from} value={filters.date_to} onChange={e=>change("date_to",e.target.value)}/></label>
      <label>应用<input className="input" maxLength={255} value={filters.app} onChange={e=>change("app",e.target.value)}/></label>
      <label>Job<input className="input" maxLength={255} value={filters.job} onChange={e=>change("job",e.target.value)}/></label>
      <label>MACA_VERSION<input className="input" maxLength={255} value={filters.version} onChange={e=>change("version",e.target.value)}/></label>
      <label>拦截原因<select className="input" value={filters.reason} onChange={e=>change("reason",e.target.value)}><option value="">全部原因</option>
        {Object.entries(reasons).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
      <button className="btn primary" type="submit" disabled={busy}>查询</button>
      <button className="btn" type="button" disabled={busy} onClick={()=>void load()}>刷新记录</button>
    </form>
    {error&&<Notice tone="error">{error}</Notice>}
    {busy&&<p role="status">正在读取拦截记录…</p>}
    {data&&<section className="platform-card ops-interceptions">
      <div className="ops-heading p-14"><strong>查询范围内：共拦截 {data.total} 次</strong><span>不计入构建失败统计</span></div>
      <div className="table-wrap"><table className="table"><thead><tr>{["时间","应用","构建版本 / 架构 / PRODUCT","本次任务","拦截说明","关联构建"].map(label=><th key={label}>{label}</th>)}</tr></thead>
        <tbody>{data.items.map(item=><tr key={item.id}>
          <td>{formatServerTime(item.created_at)}</td><td>{item.official_name}</td>
          <td>{item.inputs.maca_version}<div className="muted">{item.inputs.arch} / {item.inputs.product} · {item.inputs.build_type}</div></td>
          <td><BuildLink value={item.build}/></td><td>{item.message}<details><summary>查看匹配信息</summary>
            <div className="ops-match-detail">仓库：{item.inputs.git_url}<br/>分支：{item.inputs.git_branch}<br/>
              {item.inputs.source_kind === "repo" ? "Repo 快照 SHA256" : "Git commit"}：{item.inputs.source_revision}</div></details></td>
          <td><BuildLink value={item.reference}/></td>
        </tr>)}</tbody></table></div>
      {data.total===0&&<p className="muted p-14">当前筛选范围没有构建拦截记录。</p>}
      <div className="ops-heading p-14"><span>第 {data.page} 页</span><div>
        <button className="btn sm" disabled={busy||data.page<=1} onClick={()=>page(data.page-1)}>上一页</button>{" "}
        <button className="btn sm" disabled={busy||data.page*data.page_size>=data.total} onClick={()=>page(data.page+1)}>下一页</button>
      </div></div>
    </section>}
    <details className="platform-card p-14"><summary>数据保留设置</summary>
      <p className="muted">成功基线按最近成功或查重命中时间保留；拦截记录按发生时间保留。到期自动清理，正在运行的任务不受影响。</p>
      {retention&&<><p>当前成功基线 {retention.baseline_count} 条，拦截记录 {retention.interception_count} 条。</p>
        <form className="ops-filters" onSubmit={save}>
          <label>成功基线保留天数<input className="input" type="number" min="1" max="3650" required value={draft.success_days} onChange={e=>setDraft({...draft,success_days:e.target.value})}/></label>
          <label>拦截记录保留天数<input className="input" type="number" min="1" max="3650" required value={draft.interception_days} onChange={e=>setDraft({...draft,interception_days:e.target.value})}/></label>
          <button className="btn primary" disabled={saving} type="submit">{saving?"保存中…":"保存保留期限"}</button>
        </form></>}
      <p className="muted">成功基线清理后，相同旧输入再次触发会正常构建，Release 构建仍需通过准入检查。缩短期限后，超期记录会自动清理。</p>
      {retentionError&&<Notice tone="error">{retentionError}</Notice>}{notice&&<Notice tone="ok">{notice}</Notice>}
    </details>
  </div>;
}
