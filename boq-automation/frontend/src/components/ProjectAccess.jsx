import { useEffect, useState } from "react";
import { UserMinus, UserPlus } from "lucide-react";
import { api, errorText } from "../services/api";
import { useAuth } from "../context/AuthContext";
import { ErrorNote, Modal, Spinner } from "./ui";

/** Who can open a BOQ project: its uploader, the people assigned here, and administrators. */
export default function ProjectAccess({ upload, onClose }) {
  const { can } = useAuth();
  const manage = can("projects:assign");
  const [data, setData] = useState(null);
  const [people, setPeople] = useState([]);
  const [pick, setPick] = useState("");
  const [error, setError] = useState(null);

  const load = () => api.projectMembers(upload.id).then(setData).catch((e) => setError(errorText(e)));
  useEffect(() => {
    load();
    if (manage) api.directory().then(setPeople).catch(() => setPeople([]));
  }, [upload.id]); // eslint-disable-line

  async function run(fn) {
    setError(null);
    try { await fn(); await load(); } catch (e) { setError(errorText(e)); }
  }

  const taken = new Set([data?.owner?.id, ...(data?.members ?? []).map((m) => m.user_id)]);
  const choices = people.filter((p) => !taken.has(p.id) && p.role !== "admin");

  return (
    <Modal title="Project access" subtitle={upload.filename} onClose={onClose}>
      <ErrorNote text={error} />
      {!data ? <Spinner /> : (
        <>
          <p className="text-sm text-slate-500">Administrators can open every project. Others need to have uploaded it or be assigned here.</p>
          <ul className="mt-4 divide-y divide-slate-100 rounded-lg border border-slate-200">
            {data.owner && <li className="flex items-center justify-between px-4 py-2.5 text-sm"><span className="font-medium text-slate-900">{data.owner.full_name}</span><span className="text-xs text-slate-500">Uploaded it</span></li>}
            {data.members.map((m) => (
              <li key={m.user_id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm">
                <span className="text-slate-800">{m.full_name} <span className="text-xs text-slate-400">{m.username}</span></span>
                {manage && <button className="btn btn-ghost btn-sm" onClick={() => run(() => api.removeProjectMember(upload.id, m.user_id))}><UserMinus size={14} /> Remove</button>}
              </li>
            ))}
            {!data.owner && !data.members.length && <li className="px-4 py-2.5 text-sm text-slate-500">Nobody is assigned yet.</li>}
          </ul>
          {manage && (
            <div className="mt-4 flex gap-2">
              <select className="input" aria-label="Person to assign" value={pick} onChange={(e) => setPick(e.target.value)}>
                <option value="">Assign someone…</option>
                {choices.map((p) => <option key={p.id} value={p.id}>{p.full_name} ({p.username})</option>)}
              </select>
              <button className="btn btn-primary" disabled={!pick} onClick={() => run(async () => { await api.addProjectMember(upload.id, Number(pick)); setPick(""); })}>
                <UserPlus size={15} /> Assign</button>
            </div>
          )}
        </>
      )}
    </Modal>
  );
}
