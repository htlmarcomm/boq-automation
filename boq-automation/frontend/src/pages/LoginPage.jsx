import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { AlertCircle, Eye, EyeOff, Info, LogIn } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { FullPageSpinner } from "../components/RequireAuth";
import { errorText } from "../services/api";

export default function LoginPage() {
  const { status, login, notice } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const from = location.state?.from?.pathname && location.state.from.pathname !== "/login" ? location.state.from : { pathname: "/" };
  if (status === "loading") return <FullPageSpinner />;
  if (status === "authenticated") return <Navigate to={from} replace />;

  async function submit(e) {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      const user = await login(identifier.trim(), password, remember);
      navigate(user.must_change_password ? "/account" : from, { replace: true });
    } catch (err) {
      setError(errorText(err));
      setPassword("");
    } finally { setBusy(false); }
  }

  return (
    <div className="grid min-h-screen place-items-center bg-gradient-to-br from-slate-50 via-white to-brand-50/60 px-4 py-10">
      <div className="w-full max-w-sm">
        <div className="mb-7 flex items-center gap-2.5">
          <div className="grid h-9 w-9 place-items-center rounded-lg bg-gradient-to-br from-brand-500 to-brand-700 text-[13px] font-bold text-white shadow-sm">BQ</div>
          <div className="leading-tight">
            <div className="text-[15px] font-semibold text-slate-900">BOQ Mapping</div>
            <div className="text-xs text-slate-500">Component automation</div>
          </div>
        </div>

        <form onSubmit={submit} className="card p-6" noValidate>
          <h1 className="text-lg font-semibold">Sign in</h1>
          <p className="mt-1 text-sm text-slate-500">For authorised company members only.</p>

          {notice && !error && (
            <div className="mt-4 flex items-start gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-sm text-slate-700" role="status">
              <Info size={16} className="mt-0.5 shrink-0 text-slate-500" /> {notice}
            </div>
          )}
          {error && (
            <div className="mt-4 flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-sm text-rose-800" role="alert">
              <AlertCircle size={16} className="mt-0.5 shrink-0" /> {error}
            </div>
          )}

          <div className="mt-5 space-y-4">
            <div>
              <label className="label" htmlFor="identifier">Email or username</label>
              <input id="identifier" className="input" autoComplete="username" autoFocus required value={identifier}
                onChange={(e) => setIdentifier(e.target.value)} />
            </div>
            <div>
              <label className="label" htmlFor="password">Password</label>
              <div className="relative">
                <input id="password" className="input pr-10" type={show ? "text" : "password"} autoComplete="current-password" required
                  value={password} onChange={(e) => setPassword(e.target.value)} />
                <button type="button" className="btn-icon absolute right-1.5 top-1/2 -translate-y-1/2" onClick={() => setShow(!show)}
                  aria-label={show ? "Hide password" : "Show password"}>{show ? <EyeOff size={16} /> : <Eye size={16} />}</button>
              </div>
            </div>
            <label className="flex items-center gap-2 text-sm text-slate-600">
              <input type="checkbox" className="h-4 w-4 rounded border-slate-300 text-brand-600" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
              Keep me signed in on this device
            </label>
          </div>

          <button className="btn btn-primary mt-6 w-full" disabled={busy || !identifier.trim() || !password}>
            <LogIn size={15} /> {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <p className="mt-5 text-center text-xs text-slate-500">No account? Accounts are created by an administrator.</p>
      </div>
    </div>
  );
}
