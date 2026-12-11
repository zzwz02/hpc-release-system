import { ComponentType, KeyboardEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { PageHeader } from "../../components/PageHeader";
import { CicdOperationsStatus } from "./CicdOperationsStatus";
import "./operations.css";

// Add other modules here; each panel owns its API requests and status content.
const statusModules: { id: string; label: string; Component: ComponentType }[] = [
  { id: "cicd", label: "CICD", Component: CicdOperationsStatus },
];

export function OperationsStatus() {
  const [params, setParams] = useSearchParams();
  const active = statusModules.find(module => module.id === params.get("module")) || statusModules[0];
  const Panel = active.Component;

  function select(id: string) {
    const next = new URLSearchParams(params);
    next.set("section", "operations");
    next.set("module", id);
    setParams(next);
  }

  function navigateTabs(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const count = statusModules.length;
    const next = ({
      ArrowRight: (index + 1) % count,
      ArrowLeft: (index + count - 1) % count,
      Home: 0,
      End: count - 1,
    } as Record<string, number>)[event.key];
    if (next === undefined) return;
    event.preventDefault();
    select(statusModules[next].id);
    event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
  }

  return (
    <div className="platform-operations">
      <PageHeader
        headingLevel={2}
        title="运行状态"
        subtitle="查看各模块服务状态与任务执行"
        className="platform-section-heading"
      />
      <div className="ops-module-tabs" role="tablist" aria-label="运行状态模块">
        {statusModules.map((module, index) => (
          <button
            key={module.id}
            type="button"
            role="tab"
            id={`ops-tab-${module.id}`}
            aria-controls={`ops-panel-${module.id}`}
            aria-selected={module.id === active.id}
            tabIndex={module.id === active.id ? 0 : -1}
            onClick={() => select(module.id)}
            onKeyDown={event => navigateTabs(event, index)}
          >
            {module.label}
          </button>
        ))}
      </div>
      <section
        key={active.id}
        id={`ops-panel-${active.id}`}
        role="tabpanel"
        aria-labelledby={`ops-tab-${active.id}`}
        className="ops-module-panel"
        tabIndex={0}
      >
        <Panel />
      </section>
    </div>
  );
}
