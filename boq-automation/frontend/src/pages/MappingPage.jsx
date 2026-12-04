import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AlertTriangle, ArrowRight, Cpu, Play, Plus } from "lucide-react";
import { api, errorText } from "../services/api";
import { useWork } from "../context/WorkContext";
import { useFeedback } from "../components/feedback";
import { useProject, useProjectPath } from "../context/ProjectContext";
import {
  COST_SHEET_TIP, Disclosure, Drawer, Empty, engineName, ErrorNote, Guide, InfoTip, MetricStrip, Modal, PageHeader, Progress,
  Spinner, Status,
} from "../components/ui";
import { inScope, live, lineStatus, nonBillable, missingUnitQty, zeroSkipped } from "../utils/status";

function RunSettings({ onStarted, onCancel }) {
  const { options, boqId, masterId } = useWork();
  const to = useProjectPath();
  const [boq, setBoq] = useState(null);
  const [master, setMaster] = useState(null);
  const [types, setTypes] = useState([]);
  const [threshold, setThreshold] = useState(75);
  const [maxCandidates, setMaxCandidates] = useState(5);
  const [inferred, setInferred] = useState(true);
  const [manualLow, setManualLow] = useState(true);
  const [autoApprove, setAutoApprove] = useState(true);
  const [autoThreshold, setAutoThreshold] = useState(85);
  const [addAll, setAddAll] = useState(true);
  const [error, setError] = useState(null);
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    if (!options) return;
    setTypes(options.cost_sheet_types.map((t) => t.name));
    setThreshold(options.defaults.confidence_threshold);
    setMaxCandidates(options.defaults.max_candidates);
    if (options.defaults.auto_approve !== undefined) setAutoApprove(options.defaults.auto_approve);
    if (options.defaults.auto_approve_threshold) setAutoThreshold(options.defaults.auto_approve_threshold);
    if (options.defaults.add_all_matches !== undefined) setAddAll(options.defaults.add_all_matches);
  }, [options]);
  useEffect(() => {
    api.boqUploads().then((l) => setBoq(l.find((u) => u.id === boqId) ?? null));
    api.itemMasters().then((l) => setMaster(l.find((u) => u.id === masterId) ?? null));
  }, [boqId, masterId]);

  if (!boq || master?.status !== "ready") {
    return <Empty icon={<Cpu size={20} />} title="Upload both workbooks first" text="Mapping needs a BOQ and a ready Item Master."
      action={<Link className="btn btn-primary" to={to("/upload")}>Go to setup</Link>} />;
  }

  async function start() {
    setStarting(true); setError(null);
    try {
      onStarted(await api.createJob({
        boq_upload_id: boq.id, item_master_upload_id: master.id, cost_sheet_types: types,
        confidence_threshold: threshold, max_candidates: maxCandidates, suggest_inferred: inferred, manual_low_confidence: manualLow,
        auto_approve: autoApprove, auto_approve_threshold: autoThreshold, add_all_matches: addAll,
      }));
    } catch (e) { setError(errorText(e)); } finally { setStarting(false); }
  }

  return (
    <div className="space-y-6">
      <ErrorNote text={error} />
      <div className="grid gap-3 text-sm sm:grid-cols-2">
        <div className="rounded-lg bg-slate-50 px-4 py-3"><div className="eyebrow">BOQ</div><div className="mt-1 truncate font-medium text-slate-900">{boq.filename}</div></div>
        <div className="rounded-lg bg-slate-50 px-4 py-3"><div className="eyebrow">Item Master</div><div className="mt-1 truncate font-medium text-slate-900">{master.filename}</div></div>
      </div>
      <div>
        <div className="label flex items-center gap-1.5">Cost Sheet Types to map <InfoTip text={COST_SHEET_TIP} /></div>
        <div className="flex flex-wrap gap-2">
          {options?.cost_sheet_types.map((t) => {
            const on = types.includes(t.name);
            return (
              <button key={t.name} aria-pressed={on} onClick={() => setTypes(on ? types.filter((x) => x !== t.name) : [...types, t.name])}
                className={`rounded-lg border px-3.5 py-2 text-sm font-medium transition ${on ? "border-brand-500 bg-brand-50 text-brand-800 ring-1 ring-brand-500" : "border-slate-300 bg-white text-slate-600 hover:border-slate-400"}`}>
                {t.name}
              </button>
            );
          })}
        </div>
      </div>
      <Disclosure title="Advanced settings">
        <div className="grid gap-5 rounded-lg border border-slate-200 p-4 sm:grid-cols-2">
          <label className="text-sm"><span className="label">Confidence threshold: {threshold}%</span>
            <input type="range" min={0} max={100} className="w-full accent-brand-600" value={threshold} onChange={(e) => setThreshold(Number(e.target.value))} /></label>
          <label className="text-sm"><span className="label">Alternatives kept per item</span>
            <input type="number" min={1} max={20} className="input" value={maxCandidates} onChange={(e) => setMaxCandidates(Number(e.target.value))} /></label>
          <p className="text-xs text-slate-500 sm:col-span-2">Items whose quantity or unit is 0 are always skipped: they get no components and are not sent for review.</p>
          <label className="flex items-center gap-2.5 text-sm text-slate-700"><input type="checkbox" className="accent-brand-600" checked={inferred} onChange={(e) => setInferred(e.target.checked)} /> Suggest inferred components</label>
          <label className="flex items-center gap-2.5 text-sm text-slate-700"><input type="checkbox" className="accent-brand-600" checked={manualLow} onChange={(e) => setManualLow(e.target.checked)} /> Low confidence needs individual approval</label>
          <label className="flex items-center gap-2.5 text-sm text-slate-700 sm:col-span-2"><input type="checkbox" className="accent-brand-600" checked={addAll} onChange={(e) => setAddAll(e.target.checked)} /> Add every match directly (no review queue)</label>
          {addAll ? (
            <p className="text-xs text-slate-500 sm:col-span-2">Every component that passes the technical checks (exact size, thickness, material, model, capacity, piping service) is added straight away. Lines with no reliable match stay unmatched. Check and correct everything in the final BOQ review before export.</p>
          ) : (<>
            <label className="flex items-center gap-2.5 text-sm text-slate-700"><input type="checkbox" className="accent-brand-600" checked={autoApprove} onChange={(e) => setAutoApprove(e.target.checked)} /> Auto-approve components backed by evidence</label>
            <label className="text-sm"><span className="label">Auto-approval confidence: {autoThreshold}%</span>
              <input type="range" min={50} max={100} disabled={!autoApprove} className="w-full accent-brand-600" value={autoThreshold} onChange={(e) => setAutoThreshold(Number(e.target.value))} /></label>
            <p className="text-xs text-slate-500 sm:col-span-2">A component is approved automatically only when every stated size, thickness, material, model and capacity is verified on it, nothing is uncertain, and its evidence-based confidence reaches this level. Everything else goes to the review queue, and every component is shown again in the final BOQ review before export.</p>
          </>)}
        </div>
      </Disclosure>
      <div className="flex items-center justify-between gap-3 border-t border-slate-100 pt-5">
        <span className="text-xs text-slate-500">Engine: {options?.ai_mode === "mock" ? "rule-based" : `${engineName(options?.ai_mode ?? "")} (${options?.model})`}</span>
        <div className="flex gap-2">
          {onCancel && <button className="btn btn-secondary" onClick={onCancel}>Cancel</button>}
          <button className="btn btn-primary" disabled={!types.length || starting} onClick={start}><Play size={14} /> {starting ? "Starting" : "Start mapping"}</button>
        </div>
      </div>
    </div>
  );
}

function LineDrawer({ d, onClose }) {
  const navigate = useNavigate();
  const to = useProjectPath();
  const ms = live(d);
  return (
    <Drawer title={d.description} subtitle={`Row ${d.row_number} · ${d.cost_sheet_type}`} onClose={onClose}
      footer={missingUnitQty(d) || nonBillable(d) ? undefined : <button className="btn btn-primary" onClick={() => navigate(to(`/review?line=${d.id}`))}>Review this line <ArrowRight size={15} /></button>}>
      {d.context.length > 0 && <p className="mb-5 text-sm text-slate-500">Under: {d.context[0]}</p>}
      {d.flagged && d.flag_note && (
        <div className="mb-5 flex gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <AlertTriangle size={15} className="mt-0.5 shrink-0" />{d.flag_note}
        </div>
      )}
      {nonBillable(d) && (
        <div className="mb-5 rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
          <div className="font-medium text-slate-900">Not mapped</div>
          <div className="mt-0.5">{d.skip_reason}. It stays in the BOQ without components.</div>
        </div>
      )}
      {missingUnitQty(d) && (
        <div className="mb-5 rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
          <div className="font-medium text-slate-900">Not mapped</div>
          <div className="mt-0.5">{d.skip_reason.replace(/^Skipped – Unit\/Quantity Missing: /, "This BOQ item was skipped because its ")}.</div>
          <div className="mt-1.5 text-xs text-slate-500">Unit: {d.uom || "blank"} · Quantity: {d.quantity || "blank or 0"}. Components are only added to items with both; nothing was assumed.</div>
        </div>
      )}
      <div className="eyebrow mb-2">Components found</div>
      {ms.length === 0 ? <p className="text-sm text-slate-500">No Item Master component was found for this line.</p> : (
        <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
          {ms.map((m) => (
            <li key={m.id} className="flex items-start justify-between gap-3 px-4 py-3">
              <div className="min-w-0">
                <div className="text-sm font-medium text-slate-900">{m.item_brief}</div>
                <div className="mt-0.5 text-xs text-slate-500"><span className="font-mono">{m.item_no}</span> · {m.cost_sheet_type}</div>
              </div>
              <Status status={m.status === "review" ? "review" : m.status === "approved" ? "approved" : "matched"} />
            </li>
          ))}
        </ul>
      )}
      {(d.unmatched.length > 0 || d.notes.length > 0) && (
        <div className="mt-6">
          <div className="eyebrow mb-2">Needs attention</div>
          <ul className="space-y-2">
            {[...d.unmatched, ...d.notes].map((n, i) => (
              <li key={i} className="flex gap-2 text-sm text-amber-800"><AlertTriangle size={15} className="mt-0.5 shrink-0" />{n}</li>
            ))}
          </ul>
        </div>
      )}
    </Drawer>
  );
}

/** Information only: these lines were left exactly as they are, nothing to approve or fix. */
function ZeroNotice({ lines, onClose }) {
  const groups = [...new Set(lines.map((d) => d.skip_reason))];
  return (
    <Modal title={`${lines.length} item${lines.length > 1 ? "s" : ""} skipped`} size="lg" onClose={onClose}
      footer={<button className="btn btn-primary" onClick={onClose} autoFocus>OK</button>}>
      <div className="space-y-5">
        {groups.map((reason) => {
          const these = lines.filter((d) => d.skip_reason === reason);
          return (
            <div key={reason}>
              <p className="text-sm text-slate-700">{reason}</p>
              <ul className="mt-2 max-h-56 divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-200">
                {these.map((d) => (
                  <li key={d.id} className="flex items-baseline gap-3 px-3 py-2 text-sm">
                    <span className="w-14 shrink-0 text-xs text-slate-400">Row {d.row_number}</span>
                    <span className="min-w-0 flex-1 truncate text-slate-800" title={d.description}>{d.description}</span>
                    <span className="shrink-0 text-xs tabular-nums text-slate-500">{d.quantity} {d.uom}</span>
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
        <p className="text-xs text-slate-500">These items are kept exactly as they are in the BOQ. They are not in the review list and are not counted as unmatched.</p>
      </div>
    </Modal>
  );
}

export default function MappingPage() {
  const { jobId, setJobId, refreshProgress } = useWork();
  const { notify } = useFeedback();
  const navigate = useNavigate();
  const to = useProjectPath();
  const ctx = useProject();
  const projectId = ctx?.project?.id;
  const [jobs, setJobs] = useState(null);
  const [job, setJob] = useState(null);
  const [descs, setDescs] = useState([]);
  const [error, setError] = useState(null);
  const [configuring, setConfiguring] = useState(false);
  const [open, setOpen] = useState(null);
  const [showAll, setShowAll] = useState(false);

  useEffect(() => { api.jobs(projectId).then(setJobs).catch((e) => setError(errorText(e))); }, [jobId, projectId]);

  const poll = useCallback(() => {
    if (!jobId) return () => undefined;
    let live = true;
    let timer;
    const tick = async () => {
      try {
        const j = await api.job(jobId);
        if (!live) return;
        setJob(j);
        setDescs(await api.descriptions(jobId));
        if (["queued", "running", "pausing"].includes(j.status)) timer = setTimeout(tick, 1200);
        else { refreshProgress(); ctx?.refresh(); api.jobs(projectId).then((l) => { if (live) setJobs(l); }).catch(() => undefined); }
      } catch (e) { if (live) setError(errorText(e)); }
    };
    tick();
    return () => { live = false; clearTimeout(timer); };
  }, [jobId]); // eslint-disable-line
  // Poll again whenever the run's state changes elsewhere (resumed or paused from the header).
  const runState = ctx?.project?.current_job?.status;
  useEffect(() => poll(), [poll, runState]);

  const scoped = useMemo(() => descs.filter(inScope), [descs]);
  const counts = useMemo(() => {
    const s = scoped.map(lineStatus);
    return {
      mapped: s.filter((x) => x === "matched" || x === "approved").length,
      partial: s.filter((x) => x === "partial").length,
      review: s.filter((x) => x === "review").length,
      scope: s.filter((x) => x === "scope_review").length,
      unmatched: s.filter((x) => x === "unmatched").length,
    };
  }, [scoped]);

  const started = (j) => { setConfiguring(false); setJob(j); setDescs([]); setJobId(j.id); ctx?.refresh(); notify(`Run #${j.id} started.`); };
  const running = ["queued", "running", "pausing"].includes(job?.status);
  const stopped = job?.status === "paused";
  const incomplete = useMemo(() => descs.filter(missingUnitQty), [descs]);
  const zeros = useMemo(() => descs.filter(zeroSkipped), [descs]);
  const [zeroNotice, setZeroNotice] = useState(false);
  useEffect(() => { // once per run, say which lines were skipped for a 0 quantity or unit
    if (job?.status !== "completed" || !zeros.length) return;
    const key = `zero-notice.${job.id}`;
    try { if (localStorage.getItem(key)) return; localStorage.setItem(key, "1"); } catch { /* convenience only */ }
    setZeroNotice(true);
  }, [job?.status, job?.id, zeros.length]);
  const excluded = useMemo(() => descs.filter((d) => d.status === "skipped" && d.skip_reason?.startsWith("Excluded:")), [descs]);
  const [perf, setPerf] = useState(null);
  useEffect(() => { // coverage and accuracy of this run, kept apart (GET /metrics/mapping)
    if (job?.status !== "completed") { setPerf(null); return; }
    let live = true;
    api.mappingMetrics(job.id).then((m) => { if (live) setPerf(m.runs[0] ?? null); }).catch(() => undefined);
    return () => { live = false; };
  }, [job?.id, job?.status, descs]);
  const pct = (v) => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);
  const listed = useMemo(() => descs.filter((d) => inScope(d) || missingUnitQty(d) || nonBillable(d)), [descs]);
  const rows = showAll ? descs : listed;
  const hidden = descs.length - listed.length;

  if (jobs === null || (jobId && !job && !error)) return <Spinner />;
  if (!jobId || !job) {
    return (<>
      <PageHeader eyebrow="Step 2" title="Run mapping" subtitle="Choose what to map, then the engine matches every BOQ line to the Item Master." />
      <div className="card max-w-3xl p-6"><RunSettings onStarted={started} /></div>
    </>);
  }

  return (
    <>
      <PageHeader eyebrow="Step 2" title="Run mapping"
        subtitle={<>Run #{job.id} · {engineName(job.mode)} · {job.config.cost_sheet_types.join(", ")}
          {job.summary?.knowledge ? ` · ${job.summary.knowledge.historical_descriptions} verified descriptions in the knowledge base` : ""}</>}
        action={<>
          <select className="input !w-auto text-[13px]" aria-label="Processing run" value={jobId} onChange={(e) => setJobId(Number(e.target.value))}>
            {jobs.map((j) => <option key={j.id} value={j.id}>Run #{j.id}{j.status !== "completed" ? ` (${j.status})` : ""}</option>)}
          </select>
          <button className="btn btn-secondary" disabled={running || stopped || ctx?.project?.paused} onClick={() => setConfiguring(true)}><Plus size={15} /> New run</button>
          {job.status === "completed" && <button className="btn btn-primary" onClick={() => navigate(to("/review"))}>Review components <ArrowRight size={15} /></button>}
        </>} />
      <ErrorNote text={error ?? job.error} />
      {job.status === "completed" && <Guide id="mapping">The engine has identified components for each BOQ line. Open a line to see what was found, then review and approve.</Guide>}

      {running || stopped ? (
        <div className="card p-6">
          <div className="mb-3 flex items-center justify-between text-sm">
            <Status status={job.status === "queued" ? "queued" : job.status} />
            <span className="tabular-nums text-slate-500">{job.processed} of {job.total || "…"} lines</span>
          </div>
          <Progress value={job.total ? (job.processed / job.total) * 100 : 3} />
          <p className="mt-3 text-xs text-slate-500">{stopped
            ? "Mapping is paused. Every line mapped so far is saved; resuming maps only the remaining lines."
            : job.status === "pausing" ? "Finishing the lines already being matched, then pausing…"
              : "You can leave this page or open another project; mapping continues in the background."}</p>
        </div>
      ) : (
        <MetricStrip items={[
          { label: "Identified", value: descs.length, hint: "BOQ items found in the worksheet" },
          { label: "Processed", value: scoped.length, hint: "Items with both a unit and a quantity, in the selected Cost Sheet Types" },
          { label: "Skipped: no unit/qty", value: incomplete.length, hint: "Items whose own unit or quantity is blank or not valid. They are never given components." },
          ...(zeros.length ? [{ label: "Skipped: qty/unit 0", value: <button className="underline decoration-slate-300 underline-offset-4 hover:decoration-slate-500" onClick={() => setZeroNotice(true)}>{zeros.length}</button>,
            hint: "Items whose quantity or unit is 0. No components are added and they are not sent for review. Click to see them." }] : []),
          { label: "Mapped", value: counts.mapped, tone: "good" },
          ...(counts.partial ? [{ label: "Partly matched", value: counts.partial, tone: "warn", hint: "Components were added, but part of the line (often an installation item the Item Master lacks) has no reliable match." }] : []),
          ...(counts.review ? [{ label: "Review required", value: counts.review, tone: "warn" }] : []),
          { label: "Manual scope review", value: counts.scope, tone: counts.scope ? "warn" : undefined,
            hint: "Lines that look like work of a Cost Sheet Type this run does not map, or whose SITC / supply / installation does not say which equipment or system it covers. Nothing is added to them automatically; review them manually." },
          { label: "Unmatched", value: counts.unmatched, tone: counts.unmatched ? "bad" : undefined },
          ...(excluded.length ? [{ label: "Excluded", value: excluded.length,
            hint: "Lines whose own description names an excluded brand or term (for example Daikin or Multikit). They get no component mapping, automatic or manual. Show all lines to see them." }] : []),
        ]} />
      )}
      {perf && (
        <div className="mt-3"><MetricStrip items={[
          { label: "Coverage", value: pct(perf.descriptions.coverage), hint: `${perf.descriptions.mapped} of ${perf.descriptions.eligible} eligible descriptions received components. Measured apart from accuracy: more coverage is only useful if the components are right.` },
          { label: "Reviewed accuracy", value: pct(perf.components.accuracy), hint: `Of the engine's components an engineer has reviewed (${perf.components.reviewed}), the share kept. Marked wrong, replaced or removed components count against it; auto-approvals nobody confirmed are not counted.` },
          { label: "Auto-approved", value: perf.components.auto_approved, hint: "Approved without a human by the evidence-based confidence check" },
          { label: "For review", value: perf.components.manual_review, hint: "Engine components waiting for an engineer" },
          { label: "Corrections", value: perf.components.corrections, hint: `Replaced ${perf.components.replaced}, removed as unnecessary ${perf.components.removed_as_unnecessary}, marked wrong ${perf.components.marked_incorrect}, added by hand ${perf.components.added_manually}, Cost Sheet Type corrected ${perf.components.cost_sheet_type_corrected}` },
          { label: "Business rules", value: Object.values(perf.rules).reduce((n, r) => n + r.descriptions, 0),
            hint: Object.keys(perf.rules).length ? "Descriptions where a mapping rule recognised the work: " + Object.entries(perf.rules).map(([k, r]) => `${k.replaceAll("_", " ")} ${r.descriptions} (${r.mapped} mapped)`).join(", ") : "No business rule applied in this run" },
        ]} /></div>
      )}

      {rows.length > 0 && (
        <div className="card mt-6 overflow-hidden">
          <table className="w-full">
            <thead className="table-head border-b border-slate-200 bg-slate-50/70">
              <tr><th>BOQ description</th><th className="!text-right">Components</th><th>Status</th><th /></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rows.map((d) => (
                <tr key={d.id} className="table-row cursor-pointer hover:bg-slate-50/70" onClick={() => setOpen(d)}>
                  <td className="max-w-0">
                    <div className="truncate font-medium text-slate-900" title={d.description}>{d.description}</div>
                    {d.context[0] && <div className="truncate text-xs text-slate-400" title={d.context[0]}>{d.context[0]}</div>}
                  </td>
                  <td className="w-28 text-right tabular-nums text-slate-700">{inScope(d) ? live(d).length : "-"}</td>
                  <td className="w-40" title={d.skip_reason}><Status status={lineStatus(d)} /></td>
                  <td className="w-20 text-right"><button className="btn btn-ghost btn-sm" onClick={(e) => { e.stopPropagation(); setOpen(d); }}>View</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {hidden > 0 && !running && !stopped && (
        <button className="btn btn-ghost btn-sm mt-3" onClick={() => setShowAll(!showAll)}>
          {showAll ? "Hide lines outside this run's scope" : `Show ${hidden} line${hidden > 1 ? "s" : ""} out of scope or already mapped`}
        </button>
      )}
      {!running && job.status === "completed" && descs.length === 0 && (
        <Empty title="No BOQ items found" text="No BOQ line could be read from this worksheet. Check that it has Sales Item = Y rows with an Item Brief or Description, then upload it again." />
      )}
      {!running && job.status === "completed" && descs.length > 0 && scoped.length === 0 && (
        <Empty title="Nothing to map in this scope" text="Every line in this BOQ is outside the selected Cost Sheet Types or already has components. Start a new run with a different scope." />
      )}

      {open && <LineDrawer d={open} onClose={() => setOpen(null)} />}
      {zeroNotice && <ZeroNotice lines={zeros} onClose={() => setZeroNotice(false)} />}
      {configuring && (
        <Modal title="New mapping run" subtitle="The current run and its approvals are kept." size="lg" onClose={() => setConfiguring(false)}>
          <RunSettings onStarted={started} onCancel={() => setConfiguring(false)} />
        </Modal>
      )}
    </>
  );
}
