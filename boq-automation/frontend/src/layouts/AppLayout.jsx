import { BookOpenCheck, HelpCircle, LayoutGrid, LogOut, Search, Settings, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { useWork } from "../context/WorkContext";
import { Modal } from "../components/ui";

function initials(name) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";
}

export default function AppLayout() {
  const { refreshProgress } = useWork();
  const { user, can, logout } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [help, setHelp] = useState(false);
  useEffect(() => { refreshProgress(); }, [location.pathname]); // eslint-disable-line

  const links = [
    { to: "/", label: "Projects", icon: LayoutGrid, active: (p) => p === "/" || p.startsWith("/projects") },
    { to: "/knowledge", label: "Knowledge base", icon: BookOpenCheck, perm: "knowledge:view" },
    { to: "/users", label: "Users", icon: Users, perm: "users:manage" },
    { to: "/settings", label: "Settings", icon: Settings, perm: "settings:manage" },
  ].filter((l) => !l.perm || can(l.perm));
  const isActive = (l, isNav) => (l.active ? l.active(location.pathname) : isNav);

  function search(e) {
    e.preventDefault();
    navigate(q.trim() ? `/?q=${encodeURIComponent(q.trim())}` : "/");
  }

  return (
    <div className="min-h-screen bg-canvas p-2 sm:p-4">
      <div className="relative min-h-[calc(100vh-2rem)] rounded-[28px] bg-shell">
        {/* floating icon rail */}
        <aside className="fixed left-6 top-1/2 z-30 hidden -translate-y-1/2 lg:block" aria-label="Quick navigation">
          <div className="flex flex-col items-center gap-1.5 rounded-full bg-white p-2 shadow-float">
            {links.map((l) => (
              <NavLink key={l.to} to={l.to} end={l.to === "/"} title={l.label} aria-label={l.label}
                className={({ isActive: a }) => `grid h-10 w-10 place-items-center rounded-full transition
                  ${isActive(l, a) ? "bg-ink text-white" : "text-slate-500 hover:bg-shell hover:text-ink"}`}>
                <l.icon size={18} />
              </NavLink>
            ))}
            <div className="my-1 h-px w-6 bg-line" />
            <button title="Help" aria-label="Help" onClick={() => setHelp(true)}
              className="grid h-10 w-10 place-items-center rounded-full text-slate-500 transition hover:bg-shell hover:text-ink"><HelpCircle size={18} /></button>
            <button title="Sign out" aria-label="Sign out" onClick={() => logout()}
              className="grid h-10 w-10 place-items-center rounded-full text-slate-500 transition hover:bg-shell hover:text-ink"><LogOut size={18} /></button>
          </div>
        </aside>

        <header className="flex flex-wrap items-center gap-3 px-4 pb-2 pt-4 sm:px-6 lg:grid lg:grid-cols-[1fr_auto_1fr] lg:px-8 lg:pt-6">
          <Link to="/" className="flex items-center rounded-full bg-white px-4 py-1.5 shadow-card lg:justify-self-start" aria-label="HTL home">
            <img src="/htl-logo.png" alt="HTL" className="h-9 w-auto" />
          </Link>

          <nav className="order-last flex max-w-full gap-1 overflow-x-auto rounded-full bg-white p-1 shadow-card lg:order-none" aria-label="Main">
            {links.map((l) => (
              <NavLink key={l.to} to={l.to} end={l.to === "/"}
                className={({ isActive: a }) => `whitespace-nowrap rounded-full px-4 py-2 text-[13.5px] font-medium transition
                  ${isActive(l, a) ? "bg-ink text-white" : "text-slate-600 hover:bg-shell hover:text-ink"}`}>{l.label}</NavLink>
            ))}
          </nav>

          <div className="ml-auto flex items-center gap-2 lg:justify-self-end">
            <form onSubmit={search} className="relative hidden sm:block" role="search">
              <Search size={15} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-400" />
              <input className="w-56 rounded-full bg-white py-2.5 pl-9 pr-4 text-sm text-ink shadow-card placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-brand-500/60"
                placeholder="Search projects" aria-label="Search projects" value={q} onChange={(e) => setQ(e.target.value)} />
            </form>
            <Link to="/account" className="flex items-center gap-2.5 rounded-full bg-white py-1 pl-1 pr-4 shadow-card" title="Your account">
              <span className="grid h-8 w-8 place-items-center rounded-full bg-ink text-xs font-semibold text-white" aria-hidden>{initials(user.full_name)}</span>
              <span className="hidden min-w-0 leading-tight sm:block">
                <span className="block max-w-[140px] truncate text-[13px] font-semibold text-ink">{user.full_name}</span>
                <span className="block max-w-[140px] truncate text-[11px] text-mute">{user.role_label}</span>
              </span>
            </Link>
            <button className="grid h-10 w-10 place-items-center rounded-full bg-white text-slate-500 shadow-card hover:text-ink lg:hidden" aria-label="Sign out" onClick={() => logout()}><LogOut size={16} /></button>
          </div>
        </header>

        <main className="min-w-0 px-4 pb-10 pt-4 sm:px-6 lg:pl-28 lg:pr-8">
          <div className="mx-auto max-w-6xl"><Outlet /></div>
        </main>
      </div>
      {help && (
        <Modal title="Help" size="sm" onClose={() => setHelp(false)} footer={<button className="btn btn-primary" onClick={() => setHelp(false)}>Close</button>}>
          <p className="text-sm text-slate-600">Upload a BOQ in a project, run component mapping, then review and approve the suggestions before exporting.
            For access or account problems, contact your administrator.</p>
        </Modal>
      )}
    </div>
  );
}
