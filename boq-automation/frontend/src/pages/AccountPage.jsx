import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { KeyRound, LogOut } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useFeedback } from "../components/feedback";
import { auth, errorText } from "../services/api";
import { dateText, ErrorNote, PageHeader } from "../components/ui";

export default function AccountPage() {
  const { user, updateUser, logout } = useAuth();
  const { notify, confirm } = useFeedback();
  const navigate = useNavigate();
  const [form, setForm] = useState({ current: "", next: "", repeat: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const forced = user.must_change_password;

  async function change(e) {
    e.preventDefault();
    if (form.next !== form.repeat) { setError("The new passwords do not match"); return; }
    setBusy(true); setError(null);
    try {
      updateUser(await auth.changePassword(form.current, form.next));
      setForm({ current: "", next: "", repeat: "" });
      notify("Password changed. Other devices have been signed out.");
      if (forced) navigate("/", { replace: true });
    } catch (err) { setError(errorText(err)); } finally { setBusy(false); }
  }

  async function signOutEverywhere() {
    if (await confirm({ title: "Sign out everywhere?", action: "Sign out everywhere",
      text: "Every browser and device signed in to your account, including this one, will need to sign in again." })) {
      await logout(true);
    }
  }

  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const rows = [["Name", user.full_name], ["Username", user.username], ["Email", user.email ?? "—"], ["Role", user.role_label],
    ["Last sign-in", user.last_login_at ? dateText(user.last_login_at) : "—"]];

  return (
    <>
      <PageHeader title="Your account" subtitle={forced ? undefined : "Profile, password and sign-in sessions"} />
      {forced && (
        <div className="mb-5 max-w-3xl rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          Your password was set by an administrator. Choose your own password to continue.
        </div>
      )}
      <div className="max-w-3xl space-y-5">
        <section className="card">
          <h2 className="border-b border-slate-100 px-6 py-3.5 text-sm font-semibold">Profile</h2>
          <dl className="divide-y divide-slate-100">
            {rows.map(([k, v]) => (
              <div key={k} className="grid gap-1 px-6 py-3 text-sm sm:grid-cols-[180px_1fr]">
                <dt className="text-slate-500">{k}</dt><dd className="text-slate-900">{v}</dd>
              </div>
            ))}
          </dl>
        </section>

        <form className="card" onSubmit={change}>
          <h2 className="flex items-center gap-2 border-b border-slate-100 px-6 py-3.5 text-sm font-semibold"><KeyRound size={15} /> Change password</h2>
          <div className="space-y-4 px-6 py-5">
            <ErrorNote text={error} />
            <input type="text" autoComplete="username" value={user.username} readOnly hidden />
            <div><label className="label" htmlFor="cur">Current password</label>
              <input id="cur" className="input" type="password" autoComplete="current-password" value={form.current} onChange={set("current")} /></div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div><label className="label" htmlFor="new">New password</label>
                <input id="new" className="input" type="password" autoComplete="new-password" value={form.next} onChange={set("next")} /></div>
              <div><label className="label" htmlFor="rep">Repeat new password</label>
                <input id="rep" className="input" type="password" autoComplete="new-password" value={form.repeat} onChange={set("repeat")} /></div>
            </div>
            <p className="text-xs text-slate-500">At least 10 characters, with letters and a number or symbol. Not your username or email.</p>
          </div>
          <div className="flex justify-end border-t border-slate-100 bg-slate-50/60 px-6 py-3.5">
            <button className="btn btn-primary" disabled={busy || !form.current || !form.next || !form.repeat}>{busy ? "Saving…" : "Change password"}</button>
          </div>
        </form>

        {!forced && (
          <section className="card flex flex-wrap items-center justify-between gap-3 px-6 py-4">
            <div><div className="text-sm font-semibold text-slate-900">Sign-in sessions</div>
              <div className="text-sm text-slate-500">Lost a device or signed in on a shared computer? End every session.</div></div>
            <button className="btn btn-danger" onClick={signOutEverywhere}><LogOut size={15} /> Sign out everywhere</button>
          </section>
        )}
      </div>
    </>
  );
}
