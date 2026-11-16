import { useEffect, useState } from "react";
import { KeyRound, Pencil, UserPlus } from "lucide-react";
import { api, errorText } from "../services/api";
import { useAuth } from "../context/AuthContext";
import { useFeedback } from "../components/feedback";
import { dateText, ErrorNote, Menu, Modal, PageHeader, Spinner } from "../components/ui";

const BLANK = { username: "", full_name: "", email: "", role: "boq_user", password: "" };

function UserForm({ initial, roles, onClose, onSaved }) {
  const editing = Boolean(initial.id);
  const [form, setForm] = useState(editing ? { full_name: initial.full_name, email: initial.email ?? "", role: initial.role } : BLANK);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  async function save() {
    setBusy(true); setError(null);
    try {
      onSaved(editing ? await api.updateUser(initial.id, form) : await api.createUser(form), editing);
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }

  return (
    <Modal title={editing ? `Edit ${initial.full_name}` : "Add a user"} subtitle={editing ? undefined : "They sign in with this temporary password and must change it."}
      onClose={onClose} footer={<>
        <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" onClick={save} disabled={busy}>{busy ? "Saving…" : editing ? "Save changes" : "Create user"}</button>
      </>}>
      <ErrorNote text={error} />
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="sm:col-span-2"><label className="label" htmlFor="fn">Full name</label><input id="fn" className="input" value={form.full_name} onChange={set("full_name")} /></div>
        {!editing && <div><label className="label" htmlFor="un">Username</label><input id="un" className="input" autoComplete="off" value={form.username} onChange={set("username")} /></div>}
        <div className={editing ? "sm:col-span-2" : ""}><label className="label" htmlFor="em">Company email</label><input id="em" className="input" type="email" autoComplete="off" value={form.email} onChange={set("email")} /></div>
        <div className="sm:col-span-2"><label className="label" htmlFor="rl">Role</label>
          <select id="rl" className="input" value={form.role} onChange={set("role")}>
            {roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
          </select>
          <p className="mt-1.5 text-xs text-slate-500">{ROLE_HINT[form.role]}</p>
        </div>
        {!editing && <div className="sm:col-span-2"><label className="label" htmlFor="pw">Temporary password</label>
          <input id="pw" className="input" type="text" autoComplete="new-password" value={form.password} onChange={set("password")} />
          <p className="mt-1.5 text-xs text-slate-500">At least 10 characters with letters and a number or symbol. Share it privately.</p></div>}
      </div>
    </Modal>
  );
}

const ROLE_HINT = {
  admin: "Everything, including users, Item Master uploads, the knowledge base and every project.",
  boq_manager: "Creates and runs BOQ projects, approves mappings, exports, assigns people to projects.",
  boq_user: "Works on own and assigned projects: uploads, runs, edits mappings, exports. Cannot approve.",
};

function ResetPassword({ user, onClose, onDone }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  async function save() {
    try { onDone(await api.resetPassword(user.id, password)); } catch (e) { setError(errorText(e)); }
  }
  return (
    <Modal title={`Reset password for ${user.full_name}`} size="sm" onClose={onClose}
      footer={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={!password} onClick={save}>Reset password</button></>}>
      <ErrorNote text={error} />
      <label className="label" htmlFor="rp">New temporary password</label>
      <input id="rp" className="input" type="text" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      <p className="mt-2 text-xs text-slate-500">They are signed out everywhere and must choose a new password at next sign-in.</p>
    </Modal>
  );
}

export default function UsersPage() {
  const { user: me } = useAuth();
  const { notify, confirm } = useFeedback();
  const [users, setUsers] = useState(null);
  const [roles, setRoles] = useState([]);
  const [error, setError] = useState(null);
  const [editing, setEditing] = useState(null);
  const [resetting, setResetting] = useState(null);

  useEffect(() => {
    Promise.all([api.users(), api.roles()]).then(([u, r]) => { setUsers(u); setRoles(r.roles); }).catch((e) => setError(errorText(e)));
  }, []);

  const replace = (u) => setUsers((list) => list.some((x) => x.id === u.id) ? list.map((x) => (x.id === u.id ? u : x)) : [...list, u]);

  async function toggle(u) {
    const disabling = u.status === "active";
    if (disabling && !(await confirm({ title: `Deactivate ${u.full_name}?`, action: "Deactivate", danger: true,
      text: "They are signed out at once and cannot sign in until reactivated. Their work and audit history are kept." }))) return;
    try { replace(await api.updateUser(u.id, { status: disabling ? "disabled" : "active" })); notify(`${u.full_name} ${disabling ? "deactivated" : "reactivated"}`); }
    catch (e) { notify(errorText(e), "error"); }
  }

  async function endSessions(u) {
    try { const r = await api.revokeSessions(u.id); notify(`${r.sessions_ended} session${r.sessions_ended === 1 ? "" : "s"} ended for ${u.full_name}`); }
    catch (e) { notify(errorText(e), "error"); }
  }

  return (
    <>
      <PageHeader title="Users" subtitle="Only people added here can sign in. There is no public sign-up."
        action={<button className="btn btn-primary" onClick={() => setEditing({})} disabled={!roles.length}><UserPlus size={15} /> Add user</button>} />
      <ErrorNote text={error} />
      {!users ? !error && <Spinner /> : (
        <div className="card overflow-x-auto">
          <table className="w-full min-w-[640px]">
            <thead className="table-head border-b border-slate-200 bg-slate-50/70"><tr><th>Name</th><th>Role</th><th>Status</th><th className="hidden md:table-cell">Last sign-in</th><th /></tr></thead>
            <tbody className="divide-y divide-slate-100">
              {users.map((u) => (
                <tr key={u.id} className="table-row">
                  <td><div className="font-medium text-slate-900">{u.full_name}{u.id === me.id && <span className="ml-1.5 text-xs font-normal text-slate-400">(you)</span>}</div>
                    <div className="text-xs text-slate-500">{u.username} · {u.email}</div></td>
                  <td className="text-slate-700">{u.role_label}</td>
                  <td>{u.status === "active"
                    ? <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700">{u.must_change_password ? "Active · new password due" : "Active"}</span>
                    : <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-600">Deactivated</span>}</td>
                  <td className="hidden whitespace-nowrap text-slate-500 md:table-cell">{u.last_login_at ? dateText(u.last_login_at) : "Never"}</td>
                  <td className="text-right">
                    <div className="flex justify-end gap-1">
                      <button className="btn btn-ghost btn-sm" onClick={() => setEditing(u)}><Pencil size={14} /> Edit</button>
                      <Menu items={[
                        { label: "Reset password", icon: <KeyRound size={15} />, onClick: () => setResetting(u) },
                        { label: "Sign out everywhere", onClick: () => endSessions(u) },
                        ...(u.id === me.id ? [] : [{ label: u.status === "active" ? "Deactivate" : "Reactivate", danger: u.status === "active", onClick: () => toggle(u) }]),
                      ]} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {editing && <UserForm initial={editing} roles={roles} onClose={() => setEditing(null)}
        onSaved={(u, wasEdit) => { replace(u); setEditing(null); notify(wasEdit ? `${u.full_name} updated` : `${u.full_name} can now sign in`); }} />}
      {resetting && <ResetPassword user={resetting} onClose={() => setResetting(null)}
        onDone={(u) => { replace(u); setResetting(null); notify(`Password reset for ${u.full_name}`); }} />}
    </>
  );
}
