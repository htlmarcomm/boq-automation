import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Download, FileCheck2, FileSpreadsheet, RefreshCw, Upload, XCircle } from "lucide-react";
import { api, errorText } from "../services/api";
import { useAuth } from "../context/AuthContext";
import { useFeedback } from "./feedback";
import { dateText, Disclosure, Spinner, Status } from "./ui";

/*
 * Final BOQ in the Kytes Sales BOM format. Everything shown here comes from the server:
 * the summary and validation of the generated file.
 */

const STATUS_TEXT = {
  passed: ["Validation passed", "text-emerald-700"],
  passed_with_warnings: ["Validation passed with warnings", "text-amber-700"],
  failed: ["Validation failed", "text-rose-700"],
};

function Template({ info, onChanged }) {
  const { can } = useAuth();
  const { notify } = useFeedback();
  const [busy, setBusy] = useState(false);
  async function upload(file) {
    if (!file) return;
    setBusy(true);
    try {
      const r = await api.uploadKytesTemplate(file);
      notify(`Kytes template ${r.filename} is ready.`);
      onChanged();
    } catch (e) { notify(errorText(e), "error"); } finally { setBusy(false); }
  }
  const picker = can("settings:manage") && (
    <label className={`btn btn-secondary btn-sm cursor-pointer ${busy ? "pointer-events-none opacity-60" : ""}`}>
      <Upload size={14} /> {busy ? "Checking…" : info?.available ? "Replace template" : "Upload Sales BOM template"}
      <input type="file" accept=".xlsm,.xlsx" hidden onChange={(e) => { upload(e.target.files?.[0]); e.target.value = ""; }} />
    </label>
  );
  if (!info) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-6 py-3 text-sm">
      {info.available ? (
        <div className="flex min-w-0 items-center gap-2 text-slate-600">
          <FileCheck2 size={16} className="shrink-0 text-emerald-600" />
          <span className="truncate">Template <span className="font-medium text-slate-800">{info.filename}</span>
            {info.uploaded_at ? ` · uploaded ${dateText(info.uploaded_at)}` : " · from server setting"}
            {info.has_macros ? " · macros kept" : ""}</span>
        </div>
      ) : (
        <div className="flex items-center gap-2 text-amber-800">
          <AlertTriangle size={16} className="shrink-0" />
          <span>{info.error}{!can("settings:manage") && " Ask an administrator to upload it."}</span>
        </div>
      )}
      {picker}
    </div>
  );
}

/* Shown only when the BOQ gives quantities for more than one floor / level: ask the client which they want. */
function FloorChoice({ floors, value, onChange, disabled }) {
  if (!floors || floors.length < 2) return null;
  const options = [
    ["separate", "Floor-wise (separately)", `One group per floor with that floor's quantities: ${floors.join(", ")}.`],
    ["combined", "All floors combined", "Each item once, with its total quantity of all floors together."],
  ];
  return (
    <div className="border-t border-slate-100 px-6 py-4">
      <div className="text-sm font-medium text-slate-800">This BOQ has quantities for {floors.length} floors / levels. How does the client want the Kytes BOQ?</div>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        {options.map(([key, label, hint]) => (
          <label key={key} className={`flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2.5 text-sm ${value === key ? "border-brand-500 bg-brand-50/50" : "border-slate-200 hover:bg-slate-50"} ${disabled ? "pointer-events-none opacity-60" : ""}`}>
            <input type="radio" name="kytes-floors" className="mt-0.5" checked={value === key} onChange={() => onChange(key)} disabled={disabled} />
            <span><span className="font-medium text-slate-900">{label}</span><span className="mt-0.5 block text-slate-500">{hint}</span></span>
          </label>
        ))}
      </div>
    </div>
  );
}

function Summary({ rec }) {
  const s = rec.summary ?? {};
  const v = rec.validation ?? {};
  const ok = rec.status === "verified";
  const [label, tone] = STATUS_TEXT[s.validation_status] ?? (ok ? STATUS_TEXT.passed : STATUS_TEXT.failed);
  const figures = [
    ["Sections", s.sections], ["BOQ items", s.parent_items],
    ["Components", s.components, s.components_existing ? `${s.components_approved ?? 0} approved here, ${s.components_existing} already in the BOQ` : null],
    ...(s.components_empty ? [["Empty component rows", s.components_empty, "Items with a quantity and a rate but no mapped component: a yellow row is left under each, to fill in Kytes"]] : []),
    ["Rows written", s.rows], ["Fields populated", s.fields_populated], ["Left blank", s.fields_blank, "No value in the source BOQ"],
  ].filter(([, value]) => value !== undefined);
  const floorText = s.floor_names?.length > 1
    ? (s.floors === "combined" ? `All ${s.floor_names.length} floors combined (total quantities)` : `Floor-wise: ${s.floor_names.join(", ")}`)
    : null;
  return (
    <>
      <div className={`flex items-start gap-4 px-6 py-5 ${ok ? "bg-gradient-to-br from-emerald-50/70 to-white" : "bg-rose-50/60"}`}>
        {ok ? <CheckCircle2 className="mt-0.5 shrink-0 text-emerald-600" size={22} /> : <XCircle className="mt-0.5 shrink-0 text-rose-600" size={22} />}
        <div className="min-w-0 flex-1">
          <div className="text-[15px] font-semibold text-slate-900">{ok ? "Kytes BOQ generated and checked" : "Kytes BOQ not generated"}</div>
          <div className="mt-0.5 text-sm text-slate-500">#{rec.id} · {dateText(rec.created_at)}{rec.template_name ? ` · ${rec.template_name}` : ""}</div>
          <div className={`mt-2 text-sm font-medium ${tone}`}>{label}</div>
          {floorText && <div className="mt-1 text-sm text-slate-600">{floorText}</div>}
          {ok && (
            <p className="mt-1 text-sm text-slate-600">
              Every row was read back from the file: {String(v.checks?.cells_mismatched ?? 0)} cells differ from the BOQ
              {v.checks?.macros_identical ? ", macros identical to the template" : ""}
              {v.checks?.sales_bom_validations_kept ? `, ${v.checks.sales_bom_validations_kept} dropdown lists kept` : ""}.
              Unique No and ParentUniqueNo are left empty; {String(v.checks?.components_highlighted ?? 0)} component rows are highlighted yellow.
            </p>
          )}
          {!ok && (
            <ul className="mt-2 list-disc space-y-0.5 pl-5 text-sm text-rose-800">
              {(v.errors ?? []).slice(0, 12).map((e, i) => <li key={i}>{e}</li>)}
              {(v.errors?.length ?? 0) > 12 && <li>…and {v.errors.length - 12} more</li>}
            </ul>
          )}
        </div>
      </div>
      {figures.length > 0 && (
        <div className="grid grid-cols-2 border-t border-slate-100 text-sm sm:grid-cols-3 lg:grid-cols-6 lg:divide-x lg:divide-slate-100">
          {figures.map(([k, value, hint]) => (
            <div key={k} className="px-6 py-3" title={hint ?? undefined}>
              <div className="text-slate-500">{k}</div>
              <div className="mt-0.5 text-lg font-semibold tabular-nums text-slate-900">{value ?? 0}</div>
            </div>
          ))}
        </div>
      )}
    </>
  );
}

function Details({ rec }) {
  const s = rec.summary ?? {};
  const warnings = rec.validation?.warnings ?? [];
  if (!warnings.length && !s.columns && !s.uom_changes?.length) return null;
  return (
    <div className="space-y-4 border-t border-slate-100 px-6 py-4">
      {warnings.length > 0 && (
        <Disclosure title={`Warnings (${warnings.length})`} defaultOpen={rec.status !== "verified"}>
          <ul className="max-h-64 list-disc space-y-0.5 overflow-auto pl-5 text-sm text-amber-900">
            {warnings.map((w, i) => <li key={i}>{w}</li>)}
          </ul>
        </Disclosure>
      )}
      {s.uom_changes?.length > 0 && (
        <Disclosure title={`Units matched to the Kytes UOM list (${s.uom_changes.length})`}>
          <ul className="space-y-0.5 text-sm text-slate-600">
            {s.uom_changes.map((u) => <li key={`${u.from}-${u.to}`}>“{u.from}” written as <span className="font-medium">{u.to}</span> · {u.rows} row{u.rows === 1 ? "" : "s"}</li>)}
          </ul>
        </Disclosure>
      )}
      {s.columns && (
        <Disclosure title="Where each Kytes column comes from">
          <div className="overflow-auto rounded-lg border border-slate-200">
            <table className="w-full text-[13px]">
              <thead className="bg-slate-50 text-left text-slate-500">
                <tr><th className="px-3 py-2 font-medium">Col</th><th className="px-3 py-2 font-medium">Kytes column</th>
                  <th className="px-3 py-2 font-medium">Source</th><th className="px-3 py-2 text-right font-medium">Filled</th><th className="px-3 py-2 text-right font-medium">Blank</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {s.columns.map((c) => (
                  <tr key={c.column} className={c.populated ? "text-slate-700" : "text-slate-400"}>
                    <td className="px-3 py-1.5 font-mono text-xs">{c.column}</td><td className="px-3 py-1.5">{c.header}</td>
                    <td className="px-3 py-1.5">{c.source}</td>
                    <td className="px-3 py-1.5 text-right tabular-nums">{c.populated}</td><td className="px-3 py-1.5 text-right tabular-nums">{c.blank}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Disclosure>
      )}
    </div>
  );
}

export default function KytesBoq({ jobId, pending, disabled }) {
  const { can } = useAuth();
  const { notify, confirm } = useFeedback();
  const [template, setTemplate] = useState(null);
  const [records, setRecords] = useState(null);
  const [busy, setBusy] = useState(false);
  const [busyDownload, setBusyDownload] = useState(null);
  const [floorNames, setFloorNames] = useState([]);
  const [floors, setFloors] = useState("separate");

  const loadTemplate = () => api.kytesTemplate().then(setTemplate).catch(() => setTemplate({ available: false, error: "Template status unavailable" }));
  const load = () => (jobId ? api.kytesExports(jobId).then(setRecords).catch(() => setRecords([])) : setRecords([]));
  useEffect(() => { loadTemplate(); }, []);
  useEffect(() => { setRecords(null); load(); }, [jobId]); // eslint-disable-line
  useEffect(() => {
    setFloorNames([]);
    if (jobId) api.kytesOptions(jobId).then((o) => setFloorNames(o.floors ?? [])).catch(() => setFloorNames([]));
  }, [jobId]);
  // Start from the choice made for this run's last Kytes BOQ.
  useEffect(() => { setFloors(records?.[0]?.summary?.floors === "combined" ? "combined" : "separate"); }, [records]);

  async function generate() {
    if (pending > 0 && !(await confirm({
      title: "Generate with unapproved components?", action: "Generate with approved only",
      text: <>{pending} component{pending > 1 ? "s are" : " is"} not approved and will be left out of the Kytes BOQ.</>,
    }))) return;
    setBusy(true);
    try {
      const rec = await api.generateKytes(jobId, floorNames.length > 1 ? floors : "separate");
      await load();
      if (rec.status === "verified") notify(`Kytes BOQ #${rec.id} is ready to download.`);
      else notify("The Kytes BOQ was not generated. See the reasons below.", "error");
    } catch (e) { notify(errorText(e), "error"); } finally { setBusy(false); }
  }
  async function download(rec) {
    setBusyDownload(rec.id);
    try { await api.downloadKytes(rec.id); } catch (e) { notify(errorText(e), "error"); } finally { setBusyDownload(null); }
  }

  const latest = records?.[0];
  return (
    <div className="card mt-6 overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-4 px-6 py-5">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-[15px] font-semibold text-slate-900"><FileSpreadsheet size={17} className="text-brand-600" /> Final BOQ in Kytes format</div>
          <p className="mt-1 max-w-2xl text-sm text-slate-500">
            Writes the reviewed BOQ into the Sales BOM sheet of your Kytes workbook: sections, BOQ items with their original descriptions, and their
            approved components with Item No. and Cost Sheet Type. Other sheets are left as they are. Nothing is remapped or reworded.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {latest?.status === "verified" && (
            <button className="btn btn-secondary" disabled={busyDownload === latest.id} onClick={() => download(latest)}><Download size={15} /> Download</button>
          )}
          <button className="btn btn-primary" onClick={generate}
            disabled={!jobId || busy || disabled || !template?.available || !can("export:run")}
            title={!template?.available ? "Upload the Sales BOM template first" : undefined}>
            {busy ? <><RefreshCw size={15} className="animate-spin" /> Generating…</> : <><FileSpreadsheet size={15} /> {latest ? "Generate again" : "Generate Kytes BOQ"}</>}
          </button>
        </div>
      </div>
      <Template info={template} onChanged={loadTemplate} />
      <FloorChoice floors={floorNames} value={floors} onChange={setFloors} disabled={busy} />
      {records === null ? <Spinner /> : !latest ? (
        <div className="px-6 py-5 text-sm text-slate-500">{jobId ? "No Kytes BOQ generated for this run yet." : "Select a run."}</div>
      ) : (
        <>
          <div className="border-t border-slate-100" />
          <Summary rec={latest} />
          <Details rec={latest} />
          {records.length > 1 && (
            <div className="border-t border-slate-100 px-6 py-4">
              <Disclosure title={`Earlier Kytes BOQs of this run (${records.length - 1})`}>
                <ul className="divide-y divide-slate-100">
                  {records.slice(1).map((r) => (
                    <li key={r.id} className="flex flex-wrap items-center justify-between gap-3 py-2.5">
                      <div className="flex items-center gap-3 text-sm"><Status status={r.status} /><span className="text-slate-500">#{r.id} · {dateText(r.created_at)}</span></div>
                      {r.status === "verified" && <button className="btn btn-secondary btn-sm" disabled={busyDownload === r.id} onClick={() => download(r)}><Download size={14} /> Download</button>}
                    </li>
                  ))}
                </ul>
              </Disclosure>
            </div>
          )}
        </>
      )}
    </div>
  );
}
