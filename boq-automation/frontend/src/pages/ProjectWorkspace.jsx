import { useState } from "react";
import { Link, NavLink, Outlet, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, Pause, Play, RotateCcw } from "lucide-react";
import { api, errorText } from "../services/api";
import { ProjectProvider, useProject } from "../context/ProjectContext";
import { useWork } from "../context/WorkContext";
import { useFeedback } from "../components/feedback";
import { useProjectActions } from "../components/projectDialogs";
import { dateText, Empty, ErrorNote, Menu, Progress, Spinner, Status } from "../components/ui";

const TABS = [["", "Overview"], ["/setup", "Setup"], ["/mapping", "Mapping"], ["/review", "Review"], ["/export", "Export"]];

/** Where to go to carry on, from the project's actual state. */
export function nextStep(p) {
  const v = p.current_version;
  if (!v) return { to: "/setup", title: "Upload the BOQ workbook", cta: "Upload BOQ" };
  if (v.needs_columns) return { to: "/setup", title: "Confirm the BOQ columns", cta: "Confirm columns" };
  if (!p.current_job) return { to: "/mapping", title: "Run component mapping", cta: "Start mapping" };
  if (p.status === "processing") return { to: "/mapping", title: "Mapping is running", cta: "View progress" };
  if (p.status === "failed") return { to: "/mapping", title: "Mapping stopped with an error", cta: "View details" };
  if (p.status === "approved") return { to: "/export", title: "Everything is approved", cta: "Export BOQ" };
  if (p.status === "completed") return { to: "/export", title: "The BOQ is exported", cta: "Download" };
  return { to: "/review", title: "Review and approve the suggestions", cta: "Open review" };
}

function Header() {
  const { project: p, refresh, setProject } = useProject();
  const { notify } = useFeedback();
  const navigate = useNavigate();
  const { items, dialogs } = useProjectActions(p, (x) => (x?.id ? setProject(x) : refresh()),
    { withAccess: true, onDeleted: () => navigate("/", { replace: true }) });
  const [busy, setBusy] = useState(false);
  const paused = p.status === "paused";
  const pausing = p.current_job?.status === "pausing";

  async function toggle() {
    setBusy(true);
    try {
      setProject(await (paused ? api.resumeProject(p.id) : api.pauseProject(p.id)));
      notify(paused ? "Project resumed" : p.status === "processing" ? "Pausing: lines already being matched are finished and saved" : "Project paused");
    } catch (e) { notify(errorText(e), "error"); } finally { setBusy(false); }
  }

  const canPause = p.permissions.pause && !p.archived && p.status !== "draft";
  return (
    <>
      <Link to="/" className="mb-3 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-800"><ArrowLeft size={15} /> All projects</Link>
      <div className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="truncate text-[22px] font-semibold tracking-tight" title={p.name}>{p.name}</h1>
          <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-500">
            {p.client_name && <span>{p.client_name}</span>}
            <Status status={pausing ? "pausing" : p.status} />
            {p.current_version && <span>Version {p.current_version.version}</span>}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {canPause && (p.status === "failed"
            ? <button className="btn btn-secondary" disabled={busy} onClick={toggle}><RotateCcw size={15} /> Retry</button>
            : <button className="btn btn-secondary" disabled={busy || pausing} onClick={toggle}>
              {paused ? <><Play size={15} /> Resume</> : <><Pause size={15} /> {pausing ? "Pausing…" : "Pause"}</>}</button>)}
          <Menu label="Project actions" items={items.filter((i) => !/^(Pause|Resume)$/.test(i.label))} />
        </div>
      </div>
      <div className="mb-5 max-w-md">
        <div className="mb-1 flex justify-between text-xs text-slate-500"><span>Progress</span><span className="tabular-nums">{p.progress}%</span></div>
        <Progress value={p.progress} tone={p.progress === 100 ? "good" : "brand"} />
      </div>
      {paused && (
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[#FEF0C7]/70 px-4 py-3 text-sm text-[#7A2E0E]">
          <span>This project is paused. Everything done so far is saved{p.current_job?.status === "paused" && p.current_job.total
            ? `, including ${p.current_job.processed} of ${p.current_job.total} lines mapped` : ""}. Resume to continue.</span>
          {canPause && <button className="btn btn-secondary btn-sm" disabled={busy} onClick={toggle}><Play size={14} /> Resume</button>}
        </div>
      )}
      {p.archived && <div className="mb-5 rounded-2xl bg-white px-4 py-3 text-sm text-slate-700 shadow-card">This project is archived and read-only. Restore it from the actions menu to work on it.</div>}
      <nav className="mb-6 flex gap-1 overflow-x-auto border-b border-slate-200" aria-label="Project sections">
        {TABS.map(([to, label]) => (
          <NavLink key={label} to={`/projects/${p.id}${to}`} end={to === ""} className={({ isActive }) =>
            `-mb-px whitespace-nowrap border-b-2 px-3 py-2.5 text-sm font-medium transition ${isActive ? "border-brand-500 text-ink" : "border-transparent text-slate-500 hover:text-slate-800"}`}>
            {label}
          </NavLink>
        ))}
      </nav>
      {dialogs}
    </>
  );
}

/** The project's overview tab: what to do next, and the details kept out of the dashboard. */
export function ProjectOverview() {
  const { project: p } = useProject();
  const navigate = useNavigate();
  const next = nextStep(p);
  const job = p.current_job;
  const rows = [
    ["Project ID", `#${p.id}`], ["Project type", p.project_type || "Not selected (choose it on Setup)"], ["Client", p.client_name || "—"], ["Created by", p.created_by || "—"],
    ["Created", dateText(p.created_at)], ["Last updated", dateText(p.updated_at)],
    ["Current BOQ", p.current_version ? `${p.current_version.filename} (version ${p.current_version.version} of ${p.version_count})` : "Not uploaded yet"],
    ["Assigned", p.assignees.length ? p.assignees.map((a) => a.full_name).join(", ") : "Nobody else"],
  ];
  if (job) rows.push(["Mapping run", `#${job.id} · ${job.processed} of ${job.total || "…"} lines${job.revision ? ` · ${job.revision.carried_over} kept from the previous version` : ""}`]);
  return (
    <div className="space-y-5">
      {!p.archived && (
        <div className="card flex flex-wrap items-center gap-4 p-6">
          <div className="min-w-0 flex-1">
            <div className="eyebrow text-brand-600">Next step</div>
            <div className="mt-0.5 text-[17px] font-semibold text-slate-900">{next.title}</div>
          </div>
          <button className="btn btn-primary" onClick={() => navigate(`/projects/${p.id}${next.to}`)}>{next.cta} <ArrowRight size={15} /></button>
        </div>
      )}
      <ErrorNote text={job?.status === "failed" || job?.status === "paused" ? job.error : null} />
      <section className="card max-w-3xl">
        <h2 className="border-b border-slate-100 px-6 py-3.5 text-sm font-semibold">Project details</h2>
        <dl className="divide-y divide-slate-100">
          {rows.map(([k, v]) => (
            <div key={k} className="grid gap-1 px-6 py-3 text-sm sm:grid-cols-[180px_1fr]"><dt className="text-slate-500">{k}</dt><dd className="min-w-0 break-words text-slate-900">{v}</dd></div>
          ))}
        </dl>
      </section>
    </div>
  );
}

function Body() {
  const { project, error } = useProject();
  const { boqId, jobId } = useWork();
  if (error && !project) return <Empty title="Project not available" text={error} action={<Link className="btn btn-primary" to="/">All projects</Link>} />;
  if (!project) return <Spinner />;
  // The workflow pages read the current version and run from the shared work state; wait until
  // it points at this project so another project's run never flashes up.
  const synced = boqId === (project.current_upload_id ?? null) && jobId === (project.current_job_id ?? null);
  return (<><Header />{synced ? <Outlet /> : <Spinner />}</>);
}

export default function ProjectWorkspace() {
  const { pid } = useParams();
  return <ProjectProvider key={pid} projectId={Number(pid)}><Body /></ProjectProvider>;
}
