import { useEffect, useState } from "react";
import { Library, Trash2 } from "lucide-react";
import { api, errorText } from "../services/api";
import { useAuth } from "../context/AuthContext";
import { useFeedback } from "./feedback";
import { dateText, FileDrop, FileSummary } from "./ui";

const mb = (n) => `${(n / 1024 / 1024).toFixed(2)} MB`;

/** The one Item Master every BOQ is mapped against. Uploaded here only. */
export default function ItemMasterCard() {
  const { can } = useAuth();
  const { notify, confirm } = useFeedback();
  const [current, setCurrent] = useState(undefined);
  const [reading, setReading] = useState(null);
  const [unused, setUnused] = useState(null);
  const [sources, setSources] = useState([]);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const manage = can("item_master:manage");

  const load = async () => {
    try {
      const list = await api.itemMasters();
      setCurrent(list.find((m) => m.is_current || m.status === "ready") ?? null);
      setReading(list.find((m) => m.status === "processing") ?? null);
      setSources(await api.itemMasterSources());
      if (manage) setUnused(await api.itemMasterUnused());
    } catch (e) { notify(errorText(e), "error"); setCurrent(null); }
  };
  useEffect(() => { load(); }, []); // eslint-disable-line
  useEffect(() => { // a new Item Master is read in the background
    if (!reading) return;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [reading?.id]); // eslint-disable-line

  async function upload(f) {
    if (current && !(await confirm({
      title: "Replace an Item Master file?", action: "Replace",
      text: <>Every new BOQ run will use <b>{f.name}</b> in place of the stored file of the same kind (Components has CO- codes, Installation has IN- codes);
        the other file is kept. Runs already made keep the Item Master they were made with.</>,
    }))) return;
    setBusy(true); setProgress(0);
    try {
      const u = await api.uploadItemMaster(f, setProgress);
      notify(u.duplicate ? `This file is already stored (${u.filename}); it is the Item Master in use. Nothing new was saved.`
        : `${u.filename} uploaded. Reading its records…`);
      await load();
    } catch (e) { notify(errorText(e), "error"); } finally { setBusy(false); }
  }

  async function cleanup() {
    if (!unused?.uploads?.length) return;
    if (!(await confirm({
      title: "Remove unused Item Masters?", action: "Remove permanently",
      text: <>{unused.uploads.length} older upload{unused.uploads.length === 1 ? "" : "s"} ({unused.records.toLocaleString()} records, {mb(unused.bytes)})
        that no BOQ run uses will be deleted from the database and storage. This cannot be undone. The current Item Master and any used by a run are kept.</>,
    }))) return;
    try {
      const r = await api.cleanupItemMasters();
      notify(`Removed ${r.uploads.length} unused Item Master upload${r.uploads.length === 1 ? "" : "s"}.`);
      await load();
    } catch (e) { notify(errorText(e), "error"); }
  }

  return (
    <section className="card max-w-3xl">
      <div className="flex items-start gap-3 border-b border-slate-100 px-6 py-4">
        <div className="rounded-lg bg-brand-50 p-2 text-brand-600"><Library size={18} /></div>
        <div>
          <h2 className="text-sm font-semibold">Item Master</h2>
          <p className="mt-0.5 text-sm text-slate-500">Every BOQ is mapped against the Components and Installation files together. Both are kept on the server;
            upload a file here only when it changes. It replaces the stored file of its kind (CO- codes: Components, IN- codes: Installation).</p>
        </div>
      </div>
      <div className="space-y-4 px-6 py-5">
        {current === undefined ? <p className="text-sm text-slate-500">Loading…</p> : current ? (
          <FileSummary name={current.filename} status="ready"
            meta={`${current.record_count.toLocaleString()} records · ${mb(current.size_bytes)} · uploaded ${dateText(current.created_at)}`} />
        ) : <p className="text-sm text-amber-800">No Item Master yet. Upload it to start mapping BOQs.</p>}
        {sources.length > 0 && (
          <div className="grid gap-2 sm:grid-cols-2">
            {sources.map((x) => (
              <div key={x.kind} className={`rounded-lg border px-3 py-2 text-sm ${x.present ? "border-slate-200 bg-slate-50" : "border-amber-200 bg-amber-50"}`}>
                <div className="font-medium text-slate-800">{x.label} Item Master</div>
                <div className="truncate text-xs text-slate-500">{x.present ? `${x.filename} · ${mb(x.size_bytes)}` : "Not attached yet"}</div>
              </div>
            ))}
          </div>
        )}
        {reading && <FileSummary name={reading.filename} status="processing" meta="Reading records… it becomes the Item Master in use when done." />}
        {manage && (
          <FileDrop compact accept=".xlsx" label="Replace a file: drop the Components or Installation workbook, or browse"
            hint=".xlsx · the kind is recognised from the item codes (CO- / IN-)" busy={busy} progress={progress} onFile={upload} />
        )}
        {manage && unused?.uploads?.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm">
            <span className="text-slate-600">{unused.uploads.length} older Item Master upload{unused.uploads.length === 1 ? " is" : "s are"} stored but unused
              ({unused.records.toLocaleString()} records, {mb(unused.bytes)}).</span>
            <button className="btn btn-secondary btn-sm" onClick={cleanup}><Trash2 size={14} /> Remove unused</button>
          </div>
        )}
      </div>
    </section>
  );
}
