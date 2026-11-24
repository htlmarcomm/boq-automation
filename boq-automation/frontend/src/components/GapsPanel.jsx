import { useEffect, useState } from "react";
import { BookOpenCheck, ChevronDown, CircleHelp } from "lucide-react";
import { api } from "../services/api";
import { useAuth } from "../context/AuthContext";

/** Why lines got no suggestion, grouped by cause, with what to do about each; and what the app has learned. */
export default function GapsPanel({ jobId, refreshKey }) {
  const { can } = useAuth();
  const [gaps, setGaps] = useState(null);
  const [learned, setLearned] = useState(null);
  const [open, setOpen] = useState(null);
  useEffect(() => {
    let live = true;
    api.jobGaps(jobId).then((g) => live && setGaps(g)).catch(() => live && setGaps(null));
    return () => { live = false; };
  }, [jobId, refreshKey]);
  useEffect(() => {
    if (!can("knowledge:view")) return;
    api.knowledgeStats().then((s) => setLearned(s.feedback_parents ?? 0)).catch(() => {});
  }, [can, refreshKey]);

  if (!gaps?.total && !learned) return null;
  return (
    <div className="card mb-5 p-5">
      {learned > 0 && (
        <div className={`flex items-center gap-2 text-sm text-slate-600 ${gaps?.total ? "mb-4 border-b border-line pb-4" : ""}`}>
          <span className="chip-icon !h-8 !w-8"><BookOpenCheck size={15} /></span>
          Learning from <b className="tabular-nums text-ink">{learned}</b> lines reviewed in this app. Your approvals and corrections are
          used as evidence the next time similar wording appears.
        </div>
      )}
      {gaps?.total > 0 && (
        <>
          <div className="mb-3 flex items-center gap-2">
            <h2 className="text-[15px] font-semibold text-ink">{gaps.total} {gaps.total === 1 ? "line has" : "lines have"} no complete suggestion</h2>
            <span className="text-sm text-mute">Grouped by cause, so you know what to fix first.</span>
          </div>
          <div className="space-y-2">
            {gaps.groups.map((g) => (
              <div key={g.code} className="rounded-2xl bg-shell">
                <button className="flex w-full items-center gap-3 px-4 py-3 text-left" aria-expanded={open === g.code}
                  onClick={() => setOpen(open === g.code ? null : g.code)}>
                  <CircleHelp size={16} className="shrink-0 text-slate-500" />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-semibold text-ink">{g.label}</span>
                    <span className="block text-[13px] text-mute">{g.advice}</span>
                  </span>
                  <span className="rounded-full bg-white px-2.5 py-0.5 text-sm font-semibold tabular-nums text-ink">{g.count}</span>
                  <ChevronDown size={15} className={`shrink-0 text-slate-400 transition-transform ${open === g.code ? "" : "-rotate-90"}`} />
                </button>
                {open === g.code && (
                  <ul className="space-y-1.5 px-4 pb-4 text-[13px] text-slate-700">
                    {g.lines.map((l) => (
                      <li key={l.id} className="rounded-xl bg-white px-3 py-2">
                        <span className="mr-2 tabular-nums text-mute">Row {l.row}</span>{l.description}
                        {l.closest && <div className="mt-0.5 text-xs text-mute">Closest: {l.closest}</div>}
                      </li>
                    ))}
                    {g.count > g.lines.length && <li className="px-1 text-xs text-mute">and {g.count - g.lines.length} more. The Unmatched filter below lists them all.</li>}
                  </ul>
                )}
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
