import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { auth } from "../services/api";

const Ctx = createContext(null);

// Workflow ids remembered in this browser belong to whoever was signed in.
const WORK_KEYS = ["boq.upload", "boq.master", "boq.job"];
// Lets other open tabs know this one signed out, so they sign out too.
const SIGNAL = "boq.auth.signal";

function forgetWork() {
  try { WORK_KEYS.forEach((k) => localStorage.removeItem(k)); } catch { /* conveniences only */ }
}

function signalTabs(kind) {
  try { localStorage.setItem(SIGNAL, JSON.stringify({ kind, at: Date.now() })); } catch { /* best effort */ }
}

export function AuthProvider({ children }) {
  // loading: restoring a session from the refresh cookie; then authenticated or anonymous.
  const [state, setState] = useState({ status: "loading", user: null, notice: null });
  const restored = useRef(false);

  const end = useCallback((notice = null) => {
    auth.setToken(null);
    setState({ status: "anonymous", user: null, notice });
  }, []);

  useEffect(() => {
    auth.onSessionEnded((reason) => end(reason));
    auth.onTokenRefreshed((user) => user && setState((s) => (s.status === "authenticated" ? { ...s, user } : s)));
    if (restored.current) return; // StrictMode runs effects twice; refresh once
    restored.current = true;
    auth.refresh()
      .then((r) => setState({ status: "authenticated", user: r.user, notice: null }))
      .catch(() => setState({ status: "anonymous", user: null, notice: null }));
  }, [end]);

  useEffect(() => {
    const onStorage = (e) => {
      if (e.key !== SIGNAL || !e.newValue) return;
      const { kind } = JSON.parse(e.newValue);
      if (kind === "logout") end("You signed out in another tab.");
      if (kind === "login") auth.refresh().then((r) => setState({ status: "authenticated", user: r.user, notice: null })).catch(() => {});
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [end]);

  const login = useCallback(async (identifier, password, remember) => {
    const r = await auth.login(identifier, password, remember);
    const previous = (() => { try { return localStorage.getItem("boq.auth.user"); } catch { return null; } })();
    if (previous !== String(r.user.id)) forgetWork();
    try { localStorage.setItem("boq.auth.user", String(r.user.id)); } catch { /* conveniences only */ }
    setState({ status: "authenticated", user: r.user, notice: null });
    signalTabs("login");
    return r.user;
  }, []);

  const logout = useCallback(async (everywhere = false) => {
    await (everywhere ? auth.logoutAll().catch(() => auth.logout()) : auth.logout());
    signalTabs("logout");
    end(everywhere ? "You have been signed out on every device." : "You have been signed out.");
  }, [end]);

  const updateUser = useCallback((user) => setState((s) => ({ ...s, user })), []);

  const value = useMemo(() => {
    const perms = new Set(state.user?.permissions ?? []);
    return { ...state, login, logout, updateUser, can: (p) => perms.has(p) };
  }, [state, login, logout, updateUser]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth() {
  const c = useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}
