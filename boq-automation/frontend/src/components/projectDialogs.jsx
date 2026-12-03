import { useEffect, useState } from "react";
import { ArrowLeftRight, Download, Trash2 } from "lucide-react";
import { api, errorText } from "../services/api";
import { useAuth } from "../context/AuthContext";
import { useFeedback } from "./feedback";
import ProjectAccess from "./ProjectAccess";
import ProjectType from "./ProjectType";
import { dateText, Drawer, ErrorNote, FileDrop, Modal, Spinner, Status } from "./ui";

/* ---------- create ---------- */

export function NewProjectModal({ onClose, onCreated }) {
  const [name, setName] = useState("");
  const [client, setClient] = useState("");
  const [type, setType] = useState("");
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState(null);

  async function create() {
    setBusy(true); setError(null);
    try {
      onCreated(await api.createProject({ name: name.trim(), client_name: client.trim(), project_type: type, file }, setProgress));
    } catch (e) { setError(errorText(e)); setBusy(false); }
  }

  return (
    <Modal title="New BOQ" subtitle="Each BOQ is a separate project with its own progress." onClose={onClose}
      footer={<>
        <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" disabled={busy || !type || (!file && !name.trim())} onClick={create}>{busy ? "Creating…" : "Create project"}</button>
      </>}>
      <ErrorNote text={error} />
      <div className="space-y-4">
        <ProjectType value={type} onChange={setType} disabled={busy} />
        <FileDrop accept=".xlsx,.xlsm" compact label={file ? file.name : "Drop the BOQ workbook here, or browse"}
          hint=".xlsx or .xlsm" busy={busy && Boolean(file)} progress={progress}
          onFile={(f) => { setFile(f); if (!name.trim()) setName(f.name.replace(/\.(xlsx|xlsm)$/i, "").replace(/_/g, " ")); }} />
        <div><label className="label" htmlFor="pn">Project name</label>
          <input id="pn" className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. ABC Hospital – Block A" /></div>
        <div><label className="label" htmlFor="pc">Client <span className="font-normal text-slate-400">(optional)</span></label>
          <input id="pc" className="input" value={client} onChange={(e) => setClient(e.target.value)} /></div>
      </div>
    </Modal>
  );
}

/* ---------- rename ---------- */

function RenameModal({ project, onClose, onDone }) {
  const [name, setName] = useState(project.name);
  const [client, setClient] = useState(project.client_name ?? "");
  const [error, setError] = useState(null);
  async function save() {
    try { onDone(await api.editProject(project.id, { name: name.trim(), client_name: client.trim() })); }
    catch (e) { setError(errorText(e)); }
  }
  return (
    <Modal title="Rename project" size="sm" onClose={onClose}
      footer={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={!name.trim()} onClick={save}>Save</button></>}>
      <ErrorNote text={error} />
      <div className="space-y-4">
        <div><label className="label" htmlFor="rn">Project name</label><input id="rn" className="input" value={name} onChange={(e) => setName(e.target.value)} /></div>
        <div><label className="label" htmlFor="rc">Client <span className="font-normal text-slate-400">(optional)</span></label>
          <input id="rc" className="input" value={client} onChange={(e) => setClient(e.target.value)} /></div>
      </div>
    </Modal>
  );
}

/* ---------- revised BOQ ---------- */

const CHANGE_LABEL = {
  unchanged: "Unchanged", quantity_changed: "Quantity changed", modified: "Changed", added: "Added", removed: "Removed",
};

function ChangeCounts({ counts }) {
  if (!counts) return null;
  return (
    <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
      {["modified", "added", "removed", "quantity_changed", "unchanged"].map((k) => (
        <span key={k} className="text-slate-600"><span className="font-semibold tabular-nums text-slate-900">{counts[k] ?? 0}</span> {CHANGE_LABEL[k].toLowerCase()}</span>
      ))}
    </div>
  );
}

function ReviseModal({ project, onClose, onDone }) {
  const [type, setType] = useState(project.project_type ?? "");
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);

  async function send(f) {
    setBusy(true); setError(null);
    try { setResult(await api.uploadRevision(project.id, f, setProgress, type)); }
    catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }

  if (result) {
    const cs = result.change_summary ?? {};
    return (
      <Modal title={`Version ${result.current_version.version} uploaded`} subtitle={result.current_version.filename}
        onClose={() => onDone(result)} footer={<button className="btn btn-primary" onClick={() => onDone(result)}>Done</button>}>
        {cs.counts ? (
          <><p className="mb-3 text-sm text-slate-600">Compared with version {cs.against_version}:</p><ChangeCounts counts={cs.counts} /></>
        ) : <p className="text-sm text-slate-600">{cs.error ? "The changes will be worked out once the columns are confirmed." : ""}</p>}
        <p className="mt-4 text-sm text-slate-600">
          {result.started_job_id
            ? "Mapping has started. Lines that did not change keep their components and approvals; only new and changed lines are matched again."
            : result.current_version.needs_columns
              ? "Confirm the columns of the new version on the Setup tab, then run mapping."
              : "Run mapping when you are ready. Unchanged lines will keep their components and approvals."}
        </p>
      </Modal>
    );
  }
  return (
    <Modal title="Upload revised BOQ" subtitle={project.name} onClose={onClose}>
      <ErrorNote text={error} />
      {!project.project_type && <div className="mb-4"><ProjectType value={type} onChange={setType} disabled={busy} /></div>}
      {type && <FileDrop accept=".xlsx,.xlsm" label="Drop the revised workbook here, or browse" hint=".xlsx or .xlsm" busy={busy} progress={progress} onFile={send} />}
      <p className="mt-4 text-xs text-slate-500">The current version and all its decisions are kept. You can compare versions in the version history.</p>
    </Modal>
  );
}

/* ---------- version history ---------- */

function Side({ s }) {
  if (!s) return <span className="text-slate-300">—</span>;
  return (
    <div className="min-w-0">
      <div className="truncate text-slate-800" title={s.description}>{s.description}</div>
      <div className="text-xs text-slate-400">Row {s.row}{s.unique_no ? ` · ${s.unique_no}` : ""}{s.uom ? ` · ${s.quantity} ${s.uom}` : ""}</div>
    </div>
  );
}

function Compare({ project, from, to, onBack }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => { api.compareVersions(project.id, from, to).then(setData).catch((e) => setError(errorText(e))); }, [project.id, from, to]);
  return (
    <div>
      <button className="btn btn-ghost btn-sm -ml-2 mb-3" onClick={onBack}>← All versions</button>
      <h3 className="mb-2 text-sm font-semibold">Version {from} → version {to}</h3>
      <ErrorNote text={error} />
      {!data ? !error && <Spinner /> : (
        <>
          <ChangeCounts counts={data.counts} />
          {data.items.length === 0 ? <p className="mt-4 text-sm text-slate-500">No line changed.</p> : (
            <ul className="mt-4 divide-y divide-slate-100 rounded-lg border border-slate-200">
              {data.items.map((i, n) => (
                <li key={n} className="grid gap-2 px-3 py-2.5 text-sm sm:grid-cols-[110px_1fr_1fr]">
                  <span className="text-xs font-medium text-slate-500">{CHANGE_LABEL[i.change]}</span>
                  <Side s={i.old} /><Side s={i.new} />
                </li>
              ))}
            </ul>
          )}
          {data.truncated && <p className="mt-2 text-xs text-slate-400">Only the first changes are listed.</p>}
        </>
      )}
    </div>
  );
}

function VersionHistory({ project, onClose, onChanged }) {
  const { notify, confirm } = useFeedback();
  const [versions, setVersions] = useState(null);
  const [history, setHistory] = useState([]);
  const [comparing, setComparing] = useState(null);
  const [error, setError] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const load = () => {
    api.versions(project.id).then(setVersions).catch((e) => setError(errorText(e)));
    api.projectHistory(project.id).then(setHistory).catch(() => setHistory([]));
  };
  useEffect(load, [project.id]);
  const manage = project.can_manage ?? project.permissions?.manage ?? false;
  const canDeleteLatest = manage && !project.archived && project.status !== "processing" && versions?.length > 1;

  async function deleteLatest(v) {
    if (!await confirm({ title: `Delete version ${v.version}?`, action: "Delete version", danger: true,
      text: `${v.filename} is deleted permanently, with its mapping runs, review decisions and exports. `
        + `Version ${v.version - 1} becomes the current version again. This cannot be undone.` })) return;
    setDeleting(true);
    try {
      const p = await api.deleteLatestVersion(project.id);
      notify(`Version ${v.version} deleted`);
      onChanged?.(p);
      load();
    } catch (e) { notify(errorText(e), "error"); } finally { setDeleting(false); }
  }

  return (
    <Drawer title="Version history" subtitle={project.name} onClose={onClose}>
      <ErrorNote text={error} />
      {comparing ? <Compare project={project} {...comparing} onBack={() => setComparing(null)} /> : !versions ? !error && <Spinner /> : (
        <>
          {versions.length === 0 && <p className="text-sm text-slate-500">No BOQ has been uploaded yet.</p>}
          <ol className="space-y-3">
            {versions.map((v) => (
              <li key={v.id} className="rounded-xl border border-slate-200 p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-slate-900">Version {v.version}{v.current && <span className="ml-2 text-xs font-medium text-brand-600">Current</span>}</div>
                    <div className="truncate text-xs text-slate-500" title={v.filename}>{v.filename} · {dateText(v.created_at)}{v.uploaded_by ? ` · ${v.uploaded_by}` : ""}</div>
                  </div>
                  <div className="flex gap-1">
                    {v.version > 1 && <button className="btn btn-ghost btn-sm" onClick={() => setComparing({ from: v.version - 1, to: v.version })}><ArrowLeftRight size={14} /> Compare</button>}
                    <button className="btn btn-ghost btn-sm" onClick={() => api.downloadVersion(project.id, v.version, v.filename).catch((e) => notify(errorText(e), "error"))}>
                      <Download size={14} /> File</button>
                    {canDeleteLatest && v.version === versions[0].version && (
                      <button className="btn btn-ghost btn-sm text-danger" disabled={deleting} onClick={() => deleteLatest(v)}
                        title="Delete this version if the wrong file was uploaded"><Trash2 size={14} /> Delete</button>)}
                  </div>
                </div>
                {v.changes && <div className="mt-3"><ChangeCounts counts={v.changes} /></div>}
                {v.runs.length > 0 && (
                  <div className="mt-3 space-y-1 border-t border-slate-100 pt-2">
                    {v.runs.map((r) => (
                      <div key={r.id} className="flex flex-wrap items-center gap-x-3 text-xs text-slate-500">
                        <span>Mapping run #{r.id}</span><Status status={r.status} /><span>{dateText(r.created_at)}</span>
                        {r.revision && <span>{r.revision.carried_over} kept from the previous version, {r.revision.matched_again} matched again</span>}
                      </div>
                    ))}
                  </div>
                )}
              </li>
            ))}
          </ol>
          {history.length > 0 && (
            <>
              <h3 className="mb-2 mt-7 text-sm font-semibold">Activity</h3>
              <ul className="space-y-2 text-sm">
                {history.slice(0, 30).map((h, i) => (
                  <li key={i} className="flex gap-3">
                    <span className="w-36 shrink-0 text-xs text-slate-400">{dateText(h.at)}</span>
                    <span className="text-slate-700">{h.note || (h.from !== h.to ? `Status: ${h.to.replace("_", " ")}` : "")}{h.by ? <span className="text-slate-400"> · {h.by}</span> : ""}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </Drawer>
  );
}

/* ---------- actions shared by the dashboard card and the workspace ---------- */

/** The secondary actions of a project, as menu items plus the dialogs they open. */
export function useProjectActions(project, onChanged, { withAccess = false, onDeleted } = {}) {
  const { can } = useAuth();
  const { notify, confirm } = useFeedback();
  const [open, setOpen] = useState(null);
  if (!project) return { items: [], dialogs: null };
  const manage = project.can_manage ?? project.permissions?.manage ?? false;
  const paused = project.status === "paused";
  const running = project.status === "processing";

  async function run(fn, done) {
    try { const p = await fn(); notify(done); onChanged?.(p); } catch (e) { notify(errorText(e), "error"); }
  }

  const remove = { label: "Delete project", danger: true, hidden: !manage || running, onClick: async () => {
    if (!await confirm({ title: `Delete ${project.name}?`, action: "Delete permanently", danger: true,
      text: "Use this when the BOQ was uploaded by mistake. Every version of the workbook, its mapping runs, "
        + "review decisions and exports are deleted, and its approvals stop guiding future mappings. "
        + "This cannot be undone. To keep it but hide it, archive it instead." })) return;
    try {
      await api.deleteProject(project.id);
      notify(`${project.name} deleted`);
      (onDeleted ?? onChanged)?.();
    } catch (e) { notify(errorText(e), "error"); }
  } };

  const items = project.archived ? [
    { label: "Restore project", hidden: !manage, onClick: () => run(() => api.restoreProject(project.id), `${project.name} restored`) },
    { label: "View version history", onClick: () => setOpen("history") },
    remove,
  ] : [
    paused
      ? { label: "Resume", onClick: () => run(() => api.resumeProject(project.id), `${project.name} resumed`) }
      : { label: "Pause", hidden: project.status === "draft", onClick: () => run(() => api.pauseProject(project.id), running
          ? `Pausing ${project.name}. Lines already being matched are finished and saved.` : `${project.name} paused`) },
    { label: "Rename project", hidden: !manage, onClick: () => setOpen("rename") },
    { label: "Upload revised BOQ", hidden: !can("boq:upload") || paused || running, onClick: () => setOpen("revise") },
    { label: "View version history", onClick: () => setOpen("history") },
    { label: "Project access", hidden: !withAccess, onClick: () => setOpen("access") },
    { label: "Archive project", danger: true, hidden: !manage || running, onClick: async () => {
      if (await confirm({ title: `Archive ${project.name}?`, action: "Archive",
        text: "It disappears from your project list. Nothing is deleted; you can restore it from the Archived filter." }))
        run(() => api.archiveProject(project.id), `${project.name} archived`);
    } },
    remove,
  ];

  const close = () => setOpen(null);
  const dialogs = (
    <>
      {open === "rename" && <RenameModal project={project} onClose={close} onDone={(p) => { close(); notify("Project renamed"); onChanged?.(p); }} />}
      {open === "revise" && <ReviseModal project={project} onClose={close} onDone={(p) => { close(); onChanged?.(p); }} />}
      {open === "history" && <VersionHistory project={project} onClose={close} onChanged={onChanged} />}
      {open === "access" && <ProjectAccess project={project} onClose={close} />}
    </>
  );
  return { items, dialogs, open: setOpen };
}
