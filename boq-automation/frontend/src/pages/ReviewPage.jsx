import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  AlertTriangle, ArrowLeft, ArrowRight, BookOpenCheck, Check, ChevronRight, ClipboardCheck, Eye, Flag, Pencil, Plus, RefreshCw, Replace,
  RotateCcw, Ruler, Search, ShieldCheck, Tag, ThumbsDown, Trash2, X,
} from "lucide-react";
import { api, errorText } from "../services/api";
import { useWork } from "../context/WorkContext";
import { useFeedback } from "../components/feedback";
import { useAuth } from "../context/AuthContext";
import { useProject, useProjectPath } from "../context/ProjectContext";
import {
  ClassSource, Confidence, COST_SHEET_TIP, Drawer, Empty, engineName, ErrorNote, Guide, InfoTip, Menu, Modal, PageHeader,
  Progress, Segmented, Spinner, Status,
} from "../components/ui";
import GapsPanel from "../components/GapsPanel";
import { approvalText, componentStatus, inScope, lineStatus, live, missingUnitQty, needsReview, nonBillable, zeroSkipped } from "../utils/status";

const EXTRA_FILTERS = [
  ...["Highside Supply", "Highside Installation", "Lowside Supply", "Lowside Installation"].map((t) => (
    { key: t, label: `${t} items`, test: (d) => live(d).some((m) => m.cost_sheet_type === t) })),
  { key: "auto", label: "Auto-approved", test: (d) => live(d).some((m) => m.status === "approved" && m.approval === "auto") },
  { key: "check", label: "Added, with notes to check", test: (d) => live(d).some((m) => m.approval === "auto" && (m.review_reasons ?? []).length > 0) },
  { key: "low", label: "Low confidence", test: (d, t) => live(d).some((m) => m.confidence < t) },
  { key: "inferred", label: "Inferred components", test: (d) => live(d).some((m) => m.selection_type === "Inferred") },
  { key: "uom", label: "Unit differs from the BOQ line", test: (d) => live(d).some((m) => m.uom_mismatch) },
  { key: "flagged", label: "Flagged lines", test: (d) => d.flagged },
  { key: "history", label: "Backed by verified BOQs", test: (d) => live(d).some((m) => (m.evidence ?? []).length > 0) },
  { key: "reclassified", label: "Reclassified vs Item Master",
    test: (d) => live(d).some((m) => m.master_cost_sheet_type && m.master_cost_sheet_type !== m.cost_sheet_type) },
  { key: "scope", label: "Possibly outside this run's scope", test: (d) => d.status === "scope_review" },
];

const unitNote = (d, m) => `Unit differs: the BOQ line is in ${d.uom}, this component is in ${m.component_uom} in the Item Master. Check the quantity before approving.`;

/* ---------- historical evidence ---------- */

function Evidence({ items, empty }) {
  if (!items?.length) return <p className="text-sm text-slate-500">{empty}</p>;
  return (
    <ul className="space-y-2">
      {items.map((e, i) => (
        <li key={i} className="rounded-lg border border-slate-200 px-3 py-2.5">
          <div className="flex justify-between gap-3 text-sm">
            <span className="text-slate-900">{e.description}</span>
            <span className="shrink-0 tabular-nums text-slate-500" title="Similarity to this BOQ line">{Math.round((e.similarity ?? 0) * 100)}%</span>
          </div>
          <div className="mt-0.5 flex flex-wrap gap-x-2 text-xs text-slate-400">
            <span>{e.source === "historical" ? `Verified BOQ: ${e.file}` : e.file}{e.row ? ` · row ${e.row}` : ""}</span>
            {e.cost_sheet_type && <span>· used as {e.cost_sheet_type}</span>}
            {e.agrees_on?.length > 0 && <span>· {e.agrees_on.join(", ")}</span>}
          </div>
          {e.components && (
            <ul className="mt-1.5 space-y-0.5">{e.components.map((c) => (
              <li key={c.item_no} className="text-xs text-slate-600"><span className="font-mono">{c.item_no}</span> {c.item_brief} · {c.cost_sheet_type}</li>
            ))}</ul>
          )}
        </li>
      ))}
    </ul>
  );
}

/* ---------- details ---------- */

function specs(d) {
  const r = d.requirements;
  const list = (k) => ((r[k]) ?? []).join(", ");
  const cap = Object.entries((r.capacity ?? {})).map(([k, v]) => `${v} ${k.toUpperCase()}`).join(", ");
  const rows = [
    ["Component", String(r.component ?? "")], ["Model", list("models")], ["Make", list("brands")], ["Capacity", cap],
    ["Size (mm)", list("sizes_mm")], ["Material", list("materials")], ["Equipment type", list("equipment_form").replace(/_/g, " ").toLowerCase()],
    ["Indoor / outdoor", list("unit_side")], ["Refrigerant", list("refrigerant")], ["Activities", list("activities")],
    ["Also requires", list("additional_requirements")], ["Included in price", list("included_in_line")],
    ["Engineer specification", String(r.specification ?? "")], ["Engineer note", String(r.engineer_note ?? "")],
  ];
  return rows.filter(([, v]) => v && v !== "undefined");
}

function Specs({ d }) {
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-2.5 text-sm sm:grid-cols-2">
      {specs(d).map(([k, v]) => (
        <div key={k} className="flex gap-3"><dt className="w-32 shrink-0 text-slate-500">{k}</dt><dd className="text-slate-900">{v}</dd></div>
      ))}
    </dl>
  );
}

function Block({ title, children }) {
  return <section className="border-t border-slate-100 pt-5"><div className="eyebrow mb-3">{title}</div>{children}</section>;
}

function Candidates({ d, highlight }) {
  if (!d.candidates.length) return <p className="text-sm text-slate-500">No alternatives were recorded for this line.</p>;
  const chosen = new Set(live(d).map((m) => m.item_no));
  return (
    <div className="overflow-hidden rounded-lg border border-slate-200">
      <table className="w-full text-[13px]">
        <tbody className="divide-y divide-slate-100">
          {d.candidates.map((c, i) => {
            const decision = chosen.has(c.item_no) ? "Selected" : c.decision === "rejected" ? "Rejected" : "Alternative";
            const why = decision === "Rejected" ? c.conflicts ?? [] : [...c.reasons, ...c.warnings];
            return (
              <tr key={`${c.item_no}-${i}`} className={c.item_no === highlight ? "bg-brand-50/50" : ""}>
                <td className="px-3 py-2 align-top">
                  <div className="font-medium text-slate-900">{c.item_brief}{c.exact_model && <span className="ml-1.5 rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700">Exact model</span>}
                    {c.historical_uses > 0 && <span className="ml-1.5 rounded bg-sky-50 px-1.5 py-0.5 text-[11px] font-medium text-sky-700">Used {c.historical_uses}× before</span>}</div>
                  <div className="mt-0.5 text-slate-500">{why.join(" · ")}</div>
                </td>
                <td className="w-24 px-3 py-2 align-top font-mono text-xs text-slate-500">{c.item_no}</td>
                <td className={`w-24 px-3 py-2 text-right align-top font-medium ${decision === "Selected" ? "text-emerald-700" : decision === "Rejected" ? "text-rose-700" : "text-slate-500"}`}>{decision}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ComponentDetails({ d, m, threshold, onClose }) {
  const cand = d.candidates.find((c) => c.item_no === m.item_no);
  const matched = cand?.reasons.length ? cand.reasons : m.reason ? [m.reason] : [];
  const concerns = [...(m.uom_mismatch ? [unitNote(d, m)] : []), ...m.flags, ...(cand?.warnings ?? [])].filter((x, i, a) => a.indexOf(x) === i);
  return (
    <Modal title={m.item_brief} subtitle={<span><span className="font-mono">{m.item_no}</span> · {m.cost_sheet_type}{m.component_uom ? ` · ${m.component_uom}` : ""}</span>} size="lg" onClose={onClose}>
      <div className="space-y-5">
        <div className="rounded-lg bg-slate-50 px-4 py-3">
          <div className="eyebrow">BOQ description</div>
          <div className="mt-1 text-sm text-slate-900">{d.description}</div>
          {d.context[0] && <div className="mt-0.5 text-xs text-slate-500">Under: {d.context[0]}</div>}
        </div>
        <div className="grid gap-4 sm:grid-cols-3">
          <div><div className="eyebrow mb-1.5">Confidence</div><Confidence value={m.confidence} threshold={threshold} /></div>
          <div><div className="eyebrow mb-1.5">Selected by</div><div className="text-sm text-slate-900">{engineName(m.source)} · {m.selection_type}</div></div>
          <div><div className="eyebrow mb-1.5 flex items-center gap-1">Cost Sheet Type <InfoTip text={COST_SHEET_TIP} /></div>
            <div className="text-sm text-slate-900">{m.cost_sheet_type}</div><div className="mt-1"><ClassSource m={m} showMaster={false} /></div></div>
        </div>
        <Block title="Classification">
          <dl className="grid gap-3 text-sm sm:grid-cols-3">
            <div><dt className="text-slate-500">Item Master</dt><dd className="text-slate-900">{m.master_cost_sheet_type || "–"}</dd></div>
            <div><dt className="text-slate-500">Engine recommended</dt><dd className="text-slate-900">{m.ai_cost_sheet_type || m.cost_sheet_type}</dd></div>
            <div><dt className="text-slate-500">Exported as</dt><dd className="font-medium text-slate-900">{m.cost_sheet_type}</dd></div>
          </dl>
          {m.classification_note && <p className="mt-2 text-sm text-slate-600">{m.classification_note}</p>}
        </Block>
        <Block title="Why this component">
          <p className="text-sm text-slate-700">{m.reason || "No reason recorded."}</p>
          <p className="mt-2 text-xs text-slate-500">{m.approval === "auto" ? "Added automatically: it passed every technical check. Confirm, replace or remove it here."
            : m.approval === "manual" ? "Approved by an engineer." : m.status === "approved" ? "Approved." : "Waiting for a decision."}</p>
        </Block>
        {(m.review_reasons ?? []).length > 0 && m.approval !== "manual" && (
          <Block title={m.status === "approved" ? "Worth checking" : "Why it needs review"}>
            <ul className="space-y-1.5">{m.review_reasons.map((x) => <li key={x} className="flex gap-2 text-sm text-amber-800"><AlertTriangle size={15} className="mt-0.5 shrink-0" />{x}</li>)}</ul>
          </Block>
        )}
        {(m.confidence_factors ?? []).length > 0 && (
          <Block title="How the confidence was built">
            <table className="w-full text-[13px]"><tbody className="divide-y divide-slate-100">
              {m.confidence_factors.map((f) => (
                <tr key={f.factor}><td className="py-1.5 pr-3 font-medium text-slate-800">{f.factor}</td>
                  <td className="py-1.5 pr-3 text-slate-500">{f.detail}</td>
                  <td className={`w-14 py-1.5 text-right tabular-nums ${f.points < 0 ? "text-rose-700" : "text-slate-700"}`}>{f.points > 0 ? "+" : ""}{f.points}</td></tr>
              ))}
            </tbody></table>
          </Block>
        )}
        <Block title="Verified examples supporting it">
          <Evidence items={m.evidence} empty="No verified BOQ or approved review used this component for a similar description." />
        </Block>
        <div className="grid gap-5 sm:grid-cols-2">
          <Block title="Matched">
            {matched.length ? <ul className="space-y-1.5">{matched.map((x) => <li key={x} className="flex gap-2 text-sm text-slate-700"><Check size={15} className="mt-0.5 shrink-0 text-emerald-600" />{x}</li>)}</ul>
              : <p className="text-sm text-slate-500">Nothing recorded.</p>}
          </Block>
          <Block title="Check before approving">
            {concerns.length ? <ul className="space-y-1.5">{concerns.map((x) => <li key={x} className="flex gap-2 text-sm text-amber-800"><AlertTriangle size={15} className="mt-0.5 shrink-0" />{x}</li>)}</ul>
              : <p className="text-sm text-slate-500">No concerns.</p>}
          </Block>
        </div>
        <Block title="Extracted from the BOQ"><Specs d={d} /></Block>
        <Block title="Alternatives considered"><Candidates d={d} highlight={m.item_no} /></Block>
      </div>
    </Modal>
  );
}

function LineDetails({ d, onClose }) {
  return (
    <Modal title={d.description} subtitle={`Row ${d.row_number} · ${d.unique_no}${d.context[0] ? ` · under ${d.context[0]}` : ""}`} size="lg" onClose={onClose}>
      <div className="space-y-5">
        <Specs d={d} />
        {(d.unmatched.length > 0 || d.notes.length > 0) && (
          <Block title="Needs attention">
            <ul className="space-y-2">{[...d.unmatched, ...d.notes].map((n, i) => <li key={i} className="flex gap-2 text-sm text-amber-800"><AlertTriangle size={15} className="mt-0.5 shrink-0" />{n}</li>)}</ul>
          </Block>
        )}
        <Block title="Similar verified descriptions">
          <Evidence items={d.requirements.historical_examples} empty="No similar, technically compatible description in the knowledge base yet." />
        </Block>
        <Block title="Candidates considered"><Candidates d={d} /></Block>
      </div>
    </Modal>
  );
}

function Reclassify({ m, types, onSave, onClose }) {
  const [value, setValue] = useState(m.cost_sheet_type);
  const [note, setNote] = useState("");
  return (
    <Modal title="Change Cost Sheet Type" subtitle={<span><span className="font-mono">{m.item_no}</span> · {m.item_brief}</span>} onClose={onClose}
      footer={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" onClick={() => onSave(value, note)}>Save and approve</button></>}>
      <div className="mb-4 rounded-lg bg-slate-50 px-4 py-3 text-sm">
        <div className="flex justify-between gap-3"><span className="text-slate-500">Item Master</span><span className="text-slate-900">{m.master_cost_sheet_type || "–"}</span></div>
        <div className="mt-1 flex justify-between gap-3"><span className="text-slate-500">Recommended</span><span className="text-slate-900">{m.ai_cost_sheet_type || m.cost_sheet_type}</span></div>
      </div>
      <fieldset className="mb-4 space-y-2">
        <legend className="label">Export this component as</legend>
        {types.map((t) => (
          <label key={t} className="flex items-center gap-2.5 text-sm text-slate-800">
            <input type="radio" name="cst" className="accent-brand-600" checked={value === t} onChange={() => setValue(t)} /> {t}
          </label>
        ))}
      </fieldset>
      <label className="block"><span className="label">Reason (optional)</span><input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. used as Lowside Supply in our projects" /></label>
      <p className="mt-3 text-xs text-slate-500">The correction is approved, written on export, and remembered for similar lines in future runs. The Item Master itself is not changed.</p>
    </Modal>
  );
}

/* ---------- add / replace ---------- */

function Picker({ masterId, types, d, replacing, onDone, onClose }) {
  const [q, setQ] = useState("");
  const [type, setType] = useState(""); // "" = every Cost Sheet Type this run maps
  const [items, setItems] = useState(null);
  const [error, setError] = useState(null);
  const [pick, setPick] = useState(null); // the record whose details are open (or, when replacing, the choice)
  const [pickRaw, setPickRaw] = useState(null);
  const [basket, setBasket] = useState([]); // adding: every record ticked, kept across searches
  const [saving, setSaving] = useState(false);
  const taken = new Set(live(d).map((m) => m.item_no));
  const suggestions = d.candidates.filter((c) => c.decision !== "rejected" && !taken.has(c.item_no)
    && (!type || c.cost_sheet_type === type));
  const multi = !replacing;
  const inBasket = (i) => basket.some((b) => b.item_no === i.item_no);
  const toggle = (i) => setBasket((b) => (b.some((x) => x.item_no === i.item_no) ? b.filter((x) => x.item_no !== i.item_no) : [...b, i]));

  useEffect(() => {
    if (!q.trim()) { setItems(null); return; }
    const t = setTimeout(() => {
      api.searchItems(masterId, q, type, 30, 0, types).then((r) => setItems(r.items)).catch((e) => setError(errorText(e)));
    }, 250);
    return () => clearTimeout(t);
  }, [q, masterId, type]); // eslint-disable-line

  useEffect(() => {
    setPickRaw(null);
    if (pick) api.itemDetail(masterId, pick.item_no).then((r) => setPickRaw(r.raw)).catch(() => setPickRaw({}));
  }, [pick, masterId]);

  const fromCandidate = (c) =>
    ({ item_no: c.item_no, item_brief: c.item_brief, cost_sheet_type: c.cost_sheet_type, uom: "", cost: 0, family: "" });
  const list = (items ?? suggestions.map(fromCandidate)).filter((i) => !taken.has(i.item_no));

  async function confirm() {
    const chosen = multi ? basket : pick ? [pick] : [];
    if (!chosen.length) return;
    setSaving(true);
    try { await onDone(multi ? chosen : chosen[0]); } catch (e) { setError(errorText(e)); setSaving(false); }
  }

  const facts = (raw) =>
    ["Family", "Make", "Model", "Size", "QuantityUom", "Description"].map((k) => [k === "QuantityUom" ? "UOM" : k, raw?.[k] ?? ""]).filter(([, v]) => v);

  const addLabel = saving ? "Saving" : basket.length > 1 ? `Add ${basket.length} components` : "Add component";
  const footer = pick
    ? (<>
        <button className="btn btn-secondary" onClick={() => setPick(null)}>Back</button>
        {multi
          ? <button className="btn btn-primary" onClick={() => { if (!inBasket(pick)) toggle(pick); setPick(null); }}>
              {inBasket(pick) ? "Selected" : "Select"}</button>
          : <button className="btn btn-primary" disabled={saving} onClick={confirm}>{saving ? "Saving" : "Replace"}</button>}
      </>)
    : multi && basket.length > 0
      ? (<>
          <button className="btn btn-secondary" onClick={() => setBasket([])}>Clear selection</button>
          <button className="btn btn-primary" disabled={saving} onClick={confirm}>{addLabel}</button>
        </>)
      : undefined;

  return (
    <Drawer title={replacing ? "Replace component" : "Add components"} subtitle={d.description} onClose={onClose} footer={footer}>
      <ErrorNote text={error} />
      {pick ? (
        <div className="space-y-4">
          <div className="eyebrow">Compare</div>
          <div className={`grid gap-3 ${replacing ? "sm:grid-cols-2" : ""}`}>
            {replacing && (
              <div className="rounded-xl border border-slate-200 p-4">
                <div className="text-xs text-slate-500">Current</div>
                <div className="mt-1 font-medium text-slate-900">{replacing.item_brief}</div>
                <div className="mt-1 text-xs text-slate-500"><span className="font-mono">{replacing.item_no}</span> · {replacing.cost_sheet_type}</div>
              </div>
            )}
            <div className="rounded-xl border-2 border-brand-500 bg-brand-50/40 p-4">
              <div className="text-xs text-brand-700">{replacing ? "Replacement" : "To add"}</div>
              <div className="mt-1 font-medium text-slate-900">{pick.item_brief}</div>
              <div className="mt-1 text-xs text-slate-500"><span className="font-mono">{pick.item_no}</span> · {pick.cost_sheet_type}</div>
              {pickRaw === null ? <div className="mt-3 text-xs text-slate-400">Loading details…</div> : (
                <dl className="mt-3 space-y-1 text-xs">{facts(pickRaw).map(([k, v]) => <div key={k} className="flex gap-2"><dt className="w-20 shrink-0 text-slate-500">{k}</dt><dd className="text-slate-800">{v}</dd></div>)}</dl>
              )}
            </div>
          </div>
          <p className="text-xs text-slate-500">The Item No., brief and Cost Sheet Type are taken from the Item Master record. Your choice is approved and remembered for this line.</p>
        </div>
      ) : (
        <>
          {multi && basket.length > 0 && (
            <div className="mb-4 rounded-xl border border-brand-200 bg-brand-50/40 p-3">
              <div className="mb-2 text-xs font-medium text-brand-700">Selected ({basket.length})</div>
              <ul className="space-y-1.5">
                {basket.map((b) => (
                  <li key={b.item_no} className="flex items-center gap-2 text-sm">
                    <span className="min-w-0 flex-1 truncate text-slate-900">{b.item_brief}</span>
                    <span className="shrink-0 text-xs text-slate-500"><span className="font-mono">{b.item_no}</span> · {b.cost_sheet_type}</span>
                    <button className="btn btn-ghost btn-sm" aria-label={`Remove ${b.item_brief} from the selection`} onClick={() => toggle(b)}><X size={14} /></button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <div className="relative min-w-[220px] flex-1">
              <Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
              <input autoFocus className="input pl-9" placeholder="Search the Item Master by brief or Item No." aria-label="Search Item Master" value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            {types.length > 1 && (
              <select className="input w-auto" aria-label="Cost Sheet Type" value={type} onChange={(e) => setType(e.target.value)}>
                <option value="">All types</option>
                {types.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            )}
          </div>
          {multi && <p className="mt-2 text-xs text-slate-500">Tick every component this line needs (supply and installation), then add them together. You can search again without losing your selection.</p>}
          <div className="eyebrow mb-2 mt-5">{items ? `Search results (${items.length})` : "Suggested by the engine"}</div>
          {list.length === 0 ? <p className="text-sm text-slate-500">{items ? `No ${type || types.join(" or ")} record matches.` : "Type to search the Item Master."}</p> : (
            <ul className="space-y-2">
              {list.map((i) => {
                const on = multi && inBasket(i);
                return (
                  <li key={i.item_no} className={`flex items-center gap-2 rounded-xl border px-4 py-3 transition ${on ? "border-brand-500 bg-brand-50/40" : "border-slate-200 hover:border-brand-300 hover:bg-brand-50/30"}`}>
                    {multi && (
                      <input type="checkbox" className="accent-brand-600" checked={on} onChange={() => toggle(i)}
                        aria-label={`Select ${i.item_brief}`} />
                    )}
                    <button onClick={() => (multi ? toggle(i) : setPick(i))} className="min-w-0 flex-1 text-left">
                      <div className="text-sm font-medium text-slate-900">{i.item_brief}</div>
                      <div className="mt-0.5 text-xs text-slate-500"><span className="font-mono">{i.item_no}</span> · {i.cost_sheet_type}{i.uom ? ` · ${i.uom}` : ""}</div>
                    </button>
                    <button className="btn btn-ghost btn-sm" onClick={() => setPick(i)} aria-label={`Details of ${i.item_brief}`} title="Details">
                      <ChevronRight size={16} className="text-slate-400" />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </Drawer>
  );
}

function EditSpecs({ d, onSave, onClose }) {
  const [spec, setSpec] = useState(String(d.requirements.specification ?? ""));
  const [note, setNote] = useState(String(d.requirements.engineer_note ?? ""));
  return (
    <Modal title="Correct the specification" subtitle="Your values take priority when suggestions are regenerated. The BOQ text itself is not changed." onClose={onClose}
      footer={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" onClick={() => onSave(spec, note)}>Save and regenerate</button></>}>
      <label className="mb-4 block"><span className="label">Specification</span><input className="input" value={spec} placeholder="e.g. 8 TR, 40 mm, FXKQ63ARV16" onChange={(e) => setSpec(e.target.value)} /></label>
      <label className="block"><span className="label">Engineer note</span><input className="input" value={note} onChange={(e) => setNote(e.target.value)} /></label>
    </Modal>
  );
}

/* ---------- one BOQ line ---------- */

function LineSection({ d, stage, open, onToggle, act, onDetails, onLine, onPick, onEdit, onReclass, onEditLine }) {
  const { confirm } = useFeedback();
  const canApprove = useAuth().can("mapping:approve");
  const every = live(d);
  // The exceptions queue shows only what needs a decision; the final review shows everything.
  const ms = stage === "queue" ? every.filter((m) => m.status !== "approved") : every;
  const hiddenApproved = every.length - ms.length;
  const autoCount = every.filter((m) => m.status === "approved" && m.approval === "auto").length;
  const rejected = d.mappings.filter((m) => m.status === "incorrect");
  const pending = ms.filter((m) => m.status === "pending").length;
  const attention = d.unmatched.length + d.notes.length;
  const status = lineStatus(d);
  const [picked, setPicked] = useState(new Set());
  const selected = ms.filter((m) => picked.has(m.id)); // ignores ids that no longer exist after a reload
  const allPicked = ms.length > 0 && selected.length === ms.length;
  const togglePick = (id) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });

  async function deleteSelected() {
    if (!selected.length) return;
    const one = selected.length === 1;
    const ok = await confirm({
      title: one ? "Delete component?" : `Delete ${selected.length} components?`, action: "Delete", danger: true,
      text: one
        ? <>“{selected[0].item_brief}” will be removed from this line and not exported. The change is recorded in the audit history.</>
        : <>{selected.length} components will be removed from this line and not exported. The change is recorded in the audit history.</>,
    });
    if (!ok) return;
    const doomed = selected;
    act(async () => { for (const m of doomed) await api.remove(m.id); setPicked(new Set()); },
      one ? `Deleted ${doomed[0].item_brief}` : `Deleted ${doomed.length} components`);
  }

  return (
    <div id={`line-${d.id}`} className={`card overflow-hidden transition ${open ? "ring-1 ring-brand-200" : ""}`}>
      <button className="flex w-full items-center gap-4 px-5 py-4 text-left hover:bg-slate-50/60" onClick={onToggle} aria-expanded={open}>
        <ChevronRight size={17} className={`shrink-0 text-slate-400 transition-transform ${open ? "rotate-90" : ""}`} />
        <div className="min-w-0 flex-1">
          <div className="truncate font-medium text-slate-900" title={d.description}>{d.description}</div>
          <div className="truncate text-xs text-slate-400">Row {d.row_number}{d.uom ? ` · ${d.quantity} ${d.uom}` : ""}{d.context[0] ? ` · ${d.context[0]}` : ""}</div>
        </div>
        <div className="hidden w-28 text-right text-[13px] text-slate-500 sm:block">{ms.length} component{ms.length === 1 ? "" : "s"}</div>
        <div className="hidden w-32 text-right text-[13px] text-slate-500 md:block">{approvalText(d)}</div>
        <div className="shrink-0 sm:w-36"><Status status={status} /></div>
      </button>

      {open && (
        <div className="border-t border-slate-100 bg-slate-50/40 px-5 pb-4 pt-3 animate-fade-in">
          {d.flagged && d.flag_note && (
            <div className="mb-3 flex gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[13px] text-amber-900">
              <AlertTriangle size={15} className="mt-0.5 shrink-0" />{d.flag_note}
            </div>
          )}
          {attention > 0 && (
            <button onClick={onLine} className="mb-3 flex items-center gap-2 text-[13px] text-amber-800 hover:underline">
              <AlertTriangle size={14} /> {attention} note{attention > 1 ? "s" : ""} need{attention > 1 ? "" : "s"} attention
            </button>
          )}
          {ms.length === 0 ? (
            <p className="py-3 text-sm text-slate-500">{d.status === "scope_review"
              ? "Nothing was added automatically. If this line belongs to this run's Cost Sheet Types after all, add its components from the Item Master."
              : "No component selected. Add one from the Item Master, or regenerate after correcting the specification."}</p>
          ) : (
            <div className="overflow-hidden rounded-lg border border-slate-200 bg-white">
              <table className="w-full">
                <thead className="table-head border-b border-slate-100"><tr>
                  <th className="w-8 !pr-0"><input type="checkbox" className="accent-brand-600" aria-label="Select all components"
                    checked={allPicked} onChange={() => setPicked(allPicked ? new Set() : new Set(ms.map((m) => m.id)))} /></th>
                  <th>Component to insert below this line</th><th className="hidden sm:table-cell">Item No.</th>
                  <th className="hidden md:table-cell"><span className="inline-flex items-center gap-1">Cost Sheet Type <InfoTip text={COST_SHEET_TIP} /></span></th>
                  <th>Status</th><th className="!text-right">Actions</th>
                </tr></thead>
                <tbody className="divide-y divide-slate-100">
                  {ms.map((m) => (
                    <tr key={m.id} className={`table-row ${picked.has(m.id) ? "bg-rose-50/40" : m.uom_mismatch ? "bg-amber-50/60" : ""}`}>
                      <td className="w-8 !pr-0"><input type="checkbox" className="accent-brand-600" aria-label={`Select ${m.item_brief}`}
                        checked={picked.has(m.id)} onChange={() => togglePick(m.id)} /></td>
                      <td>
                        <button className="text-left font-medium text-slate-900 hover:text-brand-700" onClick={() => onDetails(m)}>{m.item_brief}</button>
                        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
                          <span className="sm:hidden"><span className="font-mono">{m.item_no}</span> · {m.cost_sheet_type}</span>
                          <span>{m.confidence}% · {engineName(m.source)}</span>
                          {(m.evidence ?? []).length > 0 && <span className="inline-flex items-center gap-1 text-sky-700"><BookOpenCheck size={12} /> {m.evidence.length} verified example{m.evidence.length > 1 ? "s" : ""}</span>}
                        </div>
                        {(m.review_reasons ?? []).length > 0 && m.approval !== "manual" && (
                          <div className="mt-1 flex items-start gap-1.5 text-xs text-amber-800">
                            <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                            <span>{m.status === "approved" ? "Check: " : ""}{m.review_reasons[0]}{m.review_reasons.length > 1 ? ` (+${m.review_reasons.length - 1} more)` : ""}</span>
                          </div>
                        )}
                        {m.uom_mismatch && (
                          <div className="mt-1 flex items-start gap-1.5 text-xs font-medium text-amber-800">
                            <Ruler size={13} className="mt-0.5 shrink-0" />
                            <span>{unitNote(d, m)}</span>
                          </div>
                        )}
                        {m.excluded && (
                          <div className="mt-1 flex items-start gap-1.5 text-xs font-medium text-rose-700" role="alert">
                            <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                            <span>Excluded: {m.excluded}. It cannot be approved or exported. Replace or remove it.</span>
                          </div>
                        )}
                      </td>
                      <td className="hidden whitespace-nowrap font-mono text-xs text-slate-500 sm:table-cell">{m.item_no}</td>
                      <td className="hidden md:table-cell"><div className="whitespace-nowrap text-slate-700">{m.cost_sheet_type}</div><ClassSource m={m} /></td>
                      <td><Status status={componentStatus(m)} /></td>
                      <td>
                        <div className="flex items-center justify-end gap-1">
                          {canApprove && m.status !== "approved" && !m.excluded && (
                            <button className="btn btn-secondary btn-sm" onClick={() => act(() => api.approve(m.id), `Approved ${m.item_brief}`)}><Check size={14} /> Approve</button>
                          )}
                          {canApprove && m.status === "approved" && m.approval === "auto" && !m.excluded && stage === "final" && (
                            <button className="btn btn-ghost btn-sm" title="Confirm this auto-approved component" onClick={() => act(() => api.approve(m.id), `Confirmed ${m.item_brief}`)}><ShieldCheck size={14} /> Confirm</button>
                          )}
                          <button className="btn btn-ghost btn-sm" onClick={() => onPick(m)}><Replace size={14} /> Replace</button>
                          <Menu items={[
                            { label: "View details", icon: <Eye size={15} />, onClick: () => onDetails(m) },
                            { label: "Change Cost Sheet Type", icon: <Tag size={15} />, onClick: () => onReclass(m), hidden: !canApprove || Boolean(m.excluded) },
                            { label: m.approval === "auto" ? "Undo auto-approval" : "Undo approval", icon: <RotateCcw size={15} />, hidden: !canApprove || m.status !== "approved",
                              onClick: () => act(() => api.reopen(m.id), `${m.item_brief} sent back for review`) },
                            { label: "Mark as incorrect", icon: <ThumbsDown size={15} />, onClick: async () => {
                              if (await confirm({ title: "Mark as incorrect?", action: "Mark incorrect", danger: true,
                                text: <>“{m.item_brief}” will be excluded from the export and not suggested for this line again.</> }))
                                act(() => api.markIncorrect(m.id, ""), `${m.item_brief} marked incorrect`);
                            } },
                            { label: "Remove", icon: <Trash2 size={15} />, danger: true, onClick: async () => {
                              if (await confirm({ title: "Remove component?", action: "Remove", danger: true,
                                text: <>“{m.item_brief}” will be removed from this line. The change is recorded in the audit history.</> }))
                                act(() => api.remove(m.id), `Removed ${m.item_brief}`);
                            } },
                          ]} />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {hiddenApproved > 0 && <p className="mt-2 text-xs text-slate-500">{hiddenApproved} approved component{hiddenApproved > 1 ? "s" : ""} on this line {hiddenApproved > 1 ? "are" : "is"} not shown here; check {hiddenApproved > 1 ? "them" : "it"} in the final BOQ review.</p>}
          {rejected.length > 0 && <p className="mt-2 text-xs text-slate-400">{rejected.length} rejected component{rejected.length > 1 ? "s" : ""} hidden; they are excluded from the export.</p>}

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button className="btn btn-secondary btn-sm" onClick={() => onPick(null)}><Plus size={14} /> Add component</button>
            {ms.length > 0 && (
              <button className="btn btn-secondary btn-sm text-rose-700 hover:text-rose-800 disabled:text-slate-400" disabled={!selected.length}
                title={selected.length ? undefined : "Tick the components to delete first"} onClick={deleteSelected}>
                <Trash2 size={14} /> {selected.length > 1 ? `Delete ${selected.length} components` : "Delete component"}
              </button>
            )}
            {canApprove && pending > 0 && <button className="btn btn-secondary btn-sm" onClick={() => act(() => api.approveAll(d.id), `Approved ${pending} component${pending > 1 ? "s" : ""}`)}><ClipboardCheck size={14} /> Approve all pending</button>}
            {canApprove && stage === "final" && pending === 0 && autoCount > 0 && <button className="btn btn-secondary btn-sm" onClick={() => act(() => api.approveAll(d.id), "Line confirmed")}><ShieldCheck size={14} /> Confirm line</button>}
            <div className="ml-auto">
              <Menu label="Line actions" items={[
                { label: "Line details", icon: <Eye size={15} />, onClick: onLine },
                { label: "Correct the specification", icon: <Pencil size={15} />, onClick: onEdit },
                { label: "Edit line text, unit or quantity", icon: <Pencil size={15} />, onClick: onEditLine },
                { label: "Regenerate suggestions", icon: <RefreshCw size={15} />, onClick: () => act(() => api.regenerate(d.id), "Suggestions regenerated") },
                { label: d.flagged ? "Clear review flag" : "Flag for manual review", icon: <Flag size={15} />,
                  onClick: () => act(() => api.flag(d.id, !d.flagged, d.flagged ? "" : "Needs manual review"), d.flagged ? "Flag cleared" : "Line flagged for review") },
              ]} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function EditLine({ d, onSave, onClose }) {
  const [text, setText] = useState(d.description);
  const [uom, setUom] = useState(d.uom);
  const [qty, setQty] = useState(String(d.quantity ?? ""));
  const original = d.edits?.original ?? {};
  const body = () => ({ description: text.trim(), uom: uom.trim(), quantity: qty === "" ? null : Number(qty) });
  const valid = text.trim() && (qty === "" || Number(qty) >= 0);
  return (
    <Modal title="Edit BOQ line" subtitle={`Row ${d.row_number}${d.unique_no ? ` · ${d.unique_no}` : ""}`} onClose={onClose}
      footer={<>
        <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
        <button className="btn btn-secondary" disabled={!valid} onClick={() => onSave(body(), false)}>Save</button>
        <button className="btn btn-primary" disabled={!valid} onClick={() => onSave(body(), true)}>Save and match again</button>
      </>}>
      <div className="space-y-4">
        <div><label className="label" htmlFor="el-d">Description</label>
          <textarea id="el-d" rows={3} className="input" value={text} onChange={(e) => setText(e.target.value)} /></div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div><label className="label" htmlFor="el-u">Unit</label><input id="el-u" className="input" value={uom} onChange={(e) => setUom(e.target.value)} /></div>
          <div><label className="label" htmlFor="el-q">Quantity</label><input id="el-q" type="number" min={0} step="any" className="input" value={qty} onChange={(e) => setQty(e.target.value)} /></div>
        </div>
        {Object.keys(original).length > 0 && (
          <p className="text-xs text-slate-500">As in the workbook: {Object.entries(original).map(([k, v]) => `${k} “${v}”`).join(", ")}</p>
        )}
        <p className="text-xs text-slate-500">This changes how the line is matched and reviewed. The workbook itself is not changed; upload a revised BOQ to change it.</p>
      </div>
    </Modal>
  );
}

function RerunLines({ lines, onRun, onClose }) {
  const needs = (d) => ["review", "unmatched", "scope_review", "partial"].includes(lineStatus(d));
  const [picked, setPicked] = useState(() => new Set(lines.filter(needs).map((d) => d.id)));
  const toggle = (id) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  return (
    <Modal title="Match lines again" subtitle="Approved and manually added components on these lines are kept." size="lg" onClose={onClose}
      footer={<>
        <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" disabled={!picked.size} onClick={() => onRun([...picked])}>Match {picked.size} line{picked.size === 1 ? "" : "s"} again</button>
      </>}>
      <div className="mb-3 flex gap-2 text-sm">
        <button className="btn btn-ghost btn-sm" onClick={() => setPicked(new Set(lines.filter(needs).map((d) => d.id)))}>Lines needing review</button>
        <button className="btn btn-ghost btn-sm" onClick={() => setPicked(new Set(lines.map((d) => d.id)))}>All</button>
        <button className="btn btn-ghost btn-sm" onClick={() => setPicked(new Set())}>None</button>
      </div>
      <ul className="max-h-[50vh] divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-200">
        {lines.map((d) => (
          <li key={d.id}>
            <label className="flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-slate-50">
              <input type="checkbox" className="h-4 w-4 rounded border-slate-300 text-brand-600" checked={picked.has(d.id)} onChange={() => toggle(d.id)} />
              <span className="min-w-0 flex-1 truncate text-slate-800" title={d.description}>{d.description}</span>
              <Status status={lineStatus(d)} />
            </label>
          </li>
        ))}
      </ul>
    </Modal>
  );
}

/* ---------- page ---------- */

export default function ReviewPage() {
  const { jobId, setJobId, refreshProgress } = useWork();
  const { notify } = useFeedback();
  const navigate = useNavigate();
  const ctx = useProject();
  const projectId = ctx?.project?.id;
  const to = useProjectPath();
  const [lineEdit, setLineEdit] = useState(null);
  const [rerunning, setRerunning] = useState(false);
  const [params, setParams] = useSearchParams();
  const [jobs, setJobs] = useState([]);
  const [descs, setDescs] = useState(null);
  const [open, setOpen] = useState(new Set());
  const [view, setView] = useState("all");
  const addAllRun = Boolean(jobs.find((j) => j.id === jobId)?.config.add_all_matches);
  // A run that adds every match has no exceptions queue: the final review is the review.
  const stage = addAllRun || params.get("stage") === "final" ? "final" : "queue";
  const setStage = (s) => { const p = new URLSearchParams(params); if (s === "final") p.set("stage", "final"); else p.delete("stage"); setParams(p, { replace: true }); setView("all"); };
  const [extra, setExtra] = useState("");
  const [q, setQ] = useState("");
  const [error, setError] = useState(null);
  const [details, setDetails] = useState(null);
  const [lineInfo, setLineInfo] = useState(null);
  const [picker, setPicker] = useState(null);
  const [editing, setEditing] = useState(null);
  const [reclassing, setReclassing] = useState(null);
  const scrolled = useRef(false);

  useEffect(() => { api.jobs(projectId).then(setJobs).catch((e) => setError(errorText(e))); }, [projectId, jobId]);
  const job = jobs.find((j) => j.id === jobId) ?? null;
  const threshold = job?.config.confidence_threshold ?? 75;

  const load = useCallback(() => {
    if (jobId) api.descriptions(jobId).then(setDescs).catch((e) => setError(errorText(e)));
  }, [jobId]);
  useEffect(() => { setDescs(null); load(); }, [load]);

  useEffect(() => { // deep link from the mapping page: ?line=<id>
    const target = Number(params.get("line"));
    if (!target || !descs || scrolled.current) return;
    scrolled.current = true;
    setOpen((o) => new Set(o).add(target));
    setTimeout(() => document.getElementById(`line-${target}`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 80);
    params.delete("line"); setParams(params, { replace: true });
  }, [descs]); // eslint-disable-line

  const act = (fn, done) => {
    setError(null);
    fn().then(() => { notify(done); load(); refreshProgress(); ctx?.refresh(); }).catch((e) => notify(errorText(e), "error"));
  };

  const scoped = useMemo(() => (descs ?? []).filter(inScope), [descs]);
  const scopedCount = scoped.length;
  const all = scoped.flatMap(live);
  const approved = all.filter((m) => m.status === "approved").length;
  const autoApproved = all.filter((m) => m.status === "approved" && m.approval === "auto").length;
  const queue = scoped.filter(needsReview);
  const base = stage === "queue" ? queue : scoped;
  const byView = {
    all: () => true,
    attention: (d) => ["review", "matched", "scope_review", "partial"].includes(lineStatus(d)),
    approved: (d) => lineStatus(d) === "approved",
    unmatched: (d) => lineStatus(d) === "unmatched",
  };
  const extraTest = EXTRA_FILTERS.find((f) => f.key === extra)?.test;
  const needle = q.trim().toLowerCase();
  const visible = base.filter((d) => byView[view](d) && (!extraTest || extraTest(d, threshold))
    && (!needle || d.description.toLowerCase().includes(needle) || live(d).some((m) => `${m.item_brief} ${m.item_no}`.toLowerCase().includes(needle))));
  const toggle = (id) => setOpen((prev) => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n; });

  return (
    <>
      <PageHeader eyebrow={stage === "queue" ? "Step 3" : "Step 4"} title={stage === "queue" ? "Review exceptions" : "Final BOQ review"}
        subtitle={stage === "queue" ? "Only components the engine could not approve on evidence are listed here."
          : "Every mapped component, auto-approved or approved by hand. Only approved components are written to the exported BOQ."}
        action={<>
          <select className="input !w-auto text-[13px]" aria-label="Processing run" value={jobId ?? ""} onChange={(e) => { setJobId(Number(e.target.value)); setOpen(new Set()); }}>
            <option value="" disabled>Select a run</option>
            {jobs.map((j) => <option key={j.id} value={j.id}>Run #{j.id}{j.status !== "completed" ? ` (${j.status})` : ""}</option>)}
          </select>
          {job?.status === "completed" && scopedCount > 0 && <button className="btn btn-secondary" onClick={() => setRerunning(true)}><RefreshCw size={15} /> Re-run lines</button>}
          {stage === "queue"
            ? <button className="btn btn-primary" disabled={!scopedCount} onClick={() => setStage("final")}>Final BOQ review <ArrowRight size={15} /></button>
            : <>
              {!addAllRun && <button className="btn btn-secondary" onClick={() => setStage("queue")}><ArrowLeft size={15} /> Exceptions</button>}
              <button className="btn btn-primary" disabled={!approved} onClick={() => navigate(to("/exports"))}>Export BOQ <ArrowRight size={15} /></button>
            </>}
        </>} />
      <ErrorNote text={error} />

      {!jobId ? <Empty icon={<ClipboardCheck size={20} />} title="No run selected" text="Start a mapping run first, then review its suggestions here."
        action={<Link className="btn btn-primary" to={to("/mapping")}>Go to mapping</Link>} />
        : !descs ? <Spinner /> : scoped.length === 0 ? (
          <Empty icon={<ClipboardCheck size={20} />} title="Nothing to review in this run" text="Every line was outside the selected scope or already mapped." />
        ) : (
          <>
            <Guide id="review">Components that passed every technical check with strong evidence are approved automatically. The exceptions queue lists
              only what needs your decision: approve, replace, add, remove or correct the Cost Sheet Type. Then check the whole BOQ in the final review
              before exporting. Every decision you make is remembered and improves future runs.</Guide>

            {!addAllRun && <div className="mb-4"><Segmented value={stage} onChange={setStage} options={[
              { value: "queue", label: "Exceptions queue", count: queue.length },
              { value: "final", label: "Final BOQ review", count: scoped.length },
            ]} /></div>}

            <div className="card mb-5 flex flex-wrap items-center gap-x-6 gap-y-3 px-5 py-4">
              <div className="min-w-[220px] flex-1">
                <div className="mb-1.5 flex items-baseline justify-between text-sm">
                  <span className="font-medium text-slate-900">{approved} of {all.length} components approved{autoApproved ? ` (${autoApproved} automatically)` : ""}</span>
                  <span className="tabular-nums text-slate-400">{all.length ? Math.round((approved / all.length) * 100) : 0}%</span>
                </div>
                <Progress value={all.length ? (approved / all.length) * 100 : 0} tone="good" />
              </div>
            </div>

            <GapsPanel jobId={jobId} refreshKey={descs.length} />

            <div className="mb-4 flex flex-wrap items-center gap-3">
              <Segmented value={view} onChange={setView} options={[
                { value: "all", label: "All", count: base.length },
                { value: "attention", label: "To review", count: base.filter(byView.attention).length },
                ...(stage === "final" ? [{ value: "approved", label: "Approved", count: base.filter(byView.approved).length }] : []),
                { value: "unmatched", label: "Unmatched", count: base.filter(byView.unmatched).length },
              ]} />
              <select className="input !w-auto text-[13px]" aria-label="More filters" value={extra} onChange={(e) => setExtra(e.target.value)}>
                <option value="">All components</option>
                {EXTRA_FILTERS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
              </select>
              <div className="relative ml-auto w-full sm:w-64">
                <Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
                <input className="input pl-9" placeholder="Search lines or items" aria-label="Search lines" value={q} onChange={(e) => setQ(e.target.value)} />
              </div>
            </div>

            {visible.length === 0 ? (stage === "queue" && queue.length === 0
              ? <Empty icon={<ShieldCheck size={20} />} title="No exceptions left" text="Every component is approved. Check the whole BOQ in the final review before exporting."
                  action={<button className="btn btn-primary" onClick={() => setStage("final")}>Open final BOQ review</button>} />
              : <Empty title="No lines match" text="Try a different filter or search." />) : (
              <div className="space-y-2.5">
                {visible.map((d) => (
                  <LineSection key={d.id} d={d} stage={stage} open={open.has(d.id)} onToggle={() => toggle(d.id)} act={act}
                    onDetails={(m) => setDetails({ d, m })} onLine={() => setLineInfo(d)}
                    onPick={(replacing) => setPicker({ d, replacing })} onEdit={() => setEditing(d)} onReclass={setReclassing}
                    onEditLine={() => setLineEdit(d)} />
                ))}
              </div>
            )}
            {descs.some(missingUnitQty) && (
              <p className="mt-4 text-xs text-slate-500">{descs.filter(missingUnitQty).length} BOQ item{descs.filter(missingUnitQty).length > 1 ? "s were" : " was"} skipped
                because the unit or quantity is missing; they get no components. <Link className="underline" to={to("/mapping")}>See them on the mapping page</Link>.</p>
            )}
            {descs.some(nonBillable) && (
              <p className="mt-1 text-xs text-slate-500">{descs.filter(nonBillable).length} item{descs.filter(nonBillable).length > 1 ? "s are" : " is"} marked
                non-billable; no components are added to {descs.filter(nonBillable).length > 1 ? "them" : "it"}.</p>
            )}
            {descs.some(zeroSkipped) && (
              <p className="mt-1 text-xs text-slate-500">{descs.filter(zeroSkipped).length} item{descs.filter(zeroSkipped).length > 1 ? "s were" : " was"} skipped
                because the quantity or unit is 0; no components are added to {descs.filter(zeroSkipped).length > 1 ? "them" : "it"}.</p>
            )}
            {descs.length - scoped.length - descs.filter(missingUnitQty).length - descs.filter(zeroSkipped).length - descs.filter(nonBillable).length > 0 && (
              <p className="mt-1 text-xs text-slate-400">{descs.length - scoped.length - descs.filter(missingUnitQty).length - descs.filter(zeroSkipped).length - descs.filter(nonBillable).length} other line(s) outside this run's scope or already mapped are left unchanged.</p>
            )}
          </>
        )}

      {details && <ComponentDetails d={details.d} m={details.m} threshold={threshold} onClose={() => setDetails(null)} />}
      {lineInfo && <LineDetails d={lineInfo} onClose={() => setLineInfo(null)} />}
      {picker && job && (
        <Picker masterId={job.item_master_upload_id} types={job.config.cost_sheet_types} d={picker.d} replacing={picker.replacing}
          onClose={() => setPicker(null)}
          onDone={async (chosen) => {
            const p = picker;
            if (p.replacing) {
              await api.replace(p.replacing.id, chosen.item_no);
              setPicker(null);
              notify(`Replaced with ${chosen.item_brief}`);
              load(); refreshProgress();
              return;
            }
            // Several components (supply and installation): added one after another; one that fails
            // (already on the line, say) does not stop the rest, and every failure is reported.
            const added = [], failed = [];
            for (const item of chosen) {
              try { await api.addMapping(p.d.id, item.item_no); added.push(item); }
              catch (e) { failed.push(`${item.item_no}: ${errorText(e)}`); }
            }
            setPicker(null);
            if (added.length) notify(added.length === 1 ? `Added ${added[0].item_brief}` : `Added ${added.length} components`);
            if (failed.length) notify(`Not added: ${failed.join("; ")}`, "error");
            load(); refreshProgress();
          }} />
      )}
      {reclassing && job && <Reclassify m={reclassing} types={job.config.cost_sheet_types} onClose={() => setReclassing(null)}
        onSave={(t, note) => { const m = reclassing; setReclassing(null); act(() => api.reclassify(m.id, t, note), `${m.item_brief}: ${t}, approved`); }} />}
      {lineEdit && <EditLine d={lineEdit} onClose={() => setLineEdit(null)} onSave={(body, again) => {
        const d = lineEdit; setLineEdit(null);
        act(async () => { await api.editLine(d.id, body); if (again) await api.regenerate(d.id); },
          again ? "Line updated and matched again" : "Line updated");
      }} />}
      {rerunning && job && <RerunLines lines={scoped} onClose={() => setRerunning(false)} onRun={async (ids) => {
        setRerunning(false);
        try {
          await api.rerun(job.id, ids);
          notify(`Matching ${ids.length} line${ids.length > 1 ? "s" : ""} again. Approved and manual components are kept.`);
          ctx?.refresh();
          navigate(to("/mapping"));
        } catch (e) { notify(errorText(e), "error"); }
      }} />}
      {editing && <EditSpecs d={editing} onClose={() => setEditing(null)} onSave={(s, n) => {
        const d = editing; setEditing(null);
        act(async () => { await api.editRequirements(d.id, s, n); await api.regenerate(d.id); }, "Specification saved and suggestions regenerated");
      }} />}
    </>
  );
}
