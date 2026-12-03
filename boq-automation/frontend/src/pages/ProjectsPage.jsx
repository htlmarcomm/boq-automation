import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { FolderOpen, Plus, Search } from "lucide-react";
import { api, errorText } from "../services/api";
import { useAuth } from "../context/AuthContext";
import { NewProjectModal, useProjectActions } from "../components/projectDialogs";
import { Empty, ErrorNote, Menu, Progress, Spinner, Status } from "../components/ui";

const FILTERS = [
  ["", "All statuses"], ["uploaded", "Uploaded"], ["processing", "Processing"], ["in_progress", "In progress"],
  ["under_review", "Under review"], ["paused", "Paused"], ["approved", "Approved"], ["completed", "Completed"],
  ["failed", "Failed"], ["draft", "Draft"], ["archived", "Archived"],
];

const updated = (s) => {
  const d = new Date(s);
  const days = Math.floor((Date.now() - d.getTime()) / 86400000);
  if (days < 1 && new Date().toDateString() === d.toDateString()) return `Today, ${d.toLocaleTimeString(undefined, { timeStyle: "short" })}`;
  if (days < 2) return "Yesterday";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
};

function Card({ p, onChanged }) {
  const navigate = useNavigate();
  const { items, dialogs } = useProjectActions(p, onChanged);
  const open = () => navigate(`/projects/${p.id}`);
  const label = p.archived ? "Open" : p.status === "draft" || p.status === "uploaded" ? "Open BOQ" : "Continue";
  return (
    <div className="card flex flex-col p-6 transition hover:shadow-float">
      <div className="flex items-start gap-3">
        <button className="min-w-0 flex-1 text-left" onClick={open}>
          <div className="truncate text-[15px] font-semibold text-ink" title={p.name}>{p.name}</div>
          <div className="mt-0.5 h-5 truncate text-sm text-slate-500">{p.client_name}</div>
        </button>
        <Menu label={`Actions for ${p.name}`} items={items} />
      </div>
      <div className="mt-4 flex items-center justify-between gap-3">
        <span className="flex items-center gap-2"><Status status={p.status} />
          {p.project_type && <span className="rounded-full bg-shell px-2 py-0.5 text-xs font-medium text-slate-600">{p.project_type}</span>}</span>
        <span className="text-sm tabular-nums text-slate-500">{p.progress}%</span>
      </div>
      <div className="mt-2"><Progress value={p.progress} tone={p.progress === 100 ? "good" : "brand"} /></div>
      <div className="mt-5 flex items-center justify-between gap-3">
        <div className="min-w-0 text-xs text-slate-400">
          Updated {updated(p.updated_at)}
          {p.assignees.length > 0 && <span title={p.assignees.map((a) => a.full_name).join(", ")}> · {p.assignees.length + 1} people</span>}
        </div>
        <button className="btn btn-primary btn-sm" onClick={open}>{label}</button>
      </div>
      {dialogs}
    </div>
  );
}

export default function ProjectsPage() {
  const { can } = useAuth();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState(null);
  const [creating, setCreating] = useState(false);

  const load = useCallback(() => api.projects({ q: q || undefined, status: status || undefined })
    .then((d) => { setData(d); setError(null); }).catch((e) => setError(errorText(e))), [q, status]);
  useEffect(() => { const t = setTimeout(load, q ? 250 : 0); return () => clearTimeout(t); }, [load, q]);
  useEffect(() => { // keep processing progress moving without a manual refresh
    if (!data?.items.some((p) => p.status === "processing")) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [data, load]);

  const s = data?.summary;
  return (
    <>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-[22px] font-semibold tracking-tight">My BOQ Projects</h1>
          {s && (
            <div className="mt-2 flex gap-5 text-sm text-slate-500">
              <span><span className="font-semibold tabular-nums text-slate-800">{s.total}</span> projects</span>
              <span><span className="font-semibold tabular-nums text-slate-800">{s.in_progress}</span> in progress</span>
              <span><span className="font-semibold tabular-nums text-slate-800">{s.paused}</span> paused</span>
            </div>
          )}
        </div>
        {can("boq:upload") && <button className="btn btn-primary" onClick={() => setCreating(true)}><Plus size={16} /> New BOQ</button>}
      </div>

      <div className="mb-5 flex flex-wrap gap-3">
        <div className="relative w-full sm:w-72">
          <Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
          <input className="input pl-9" placeholder="Search projects" aria-label="Search projects" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <select className="input !w-auto" aria-label="Filter by status" value={status} onChange={(e) => setStatus(e.target.value)}>
          {FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </div>

      <ErrorNote text={error} />
      {!data ? !error && <Spinner /> : data.items.length === 0 ? (
        q || status ? <Empty title="No projects match" text="Try another name or status." /> : (
          <Empty icon={<FolderOpen size={22} />} title="No BOQ projects yet"
            text={can("boq:upload") ? "Start by uploading a BOQ workbook." : "Projects you are assigned to will appear here."}
            action={can("boq:upload") && <button className="btn btn-primary" onClick={() => setCreating(true)}><Plus size={16} /> New BOQ</button>} />
        )
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {data.items.map((p) => <Card key={p.id} p={p} onChanged={load} />)}
        </div>
      )}
      {creating && <NewProjectModal onClose={() => setCreating(false)} onCreated={(p) => navigate(`/projects/${p.id}`)} />}
    </>
  );
}
