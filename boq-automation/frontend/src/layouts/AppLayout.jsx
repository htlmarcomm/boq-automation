import { BookOpenCheck, LayoutGrid, LogOut, Menu, Settings, UserCog, Users, X } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { useWork } from "../context/WorkContext";

function initials(name) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";
}

export default function AppLayout() {
  const { refreshProgress } = useWork();
  const { user, can, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const location = useLocation();
  useEffect(() => { refreshProgress(); setOpen(false); }, [location.pathname]); // eslint-disable-line

  const nav = (
    <nav className="flex h-full flex-col">
      <div className="flex items-center gap-2.5 px-5 pb-6 pt-5">
        <div className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-brand-500 to-brand-700 text-[13px] font-bold text-white shadow-sm">BQ</div>
        <div className="leading-tight">
          <div className="text-[14px] font-semibold text-slate-900">BOQ Mapping</div>
          <div className="text-xs text-slate-500">Component automation</div>
        </div>
      </div>

      <div className="eyebrow px-5 pb-2">Workspace</div>
      <div className="space-y-0.5 px-3">
        {[{ to: "/", label: "BOQ projects", icon: LayoutGrid, active: (path) => path === "/" || path.startsWith("/projects") },
          { to: "/knowledge", label: "Knowledge base", icon: BookOpenCheck, perm: "knowledge:view" },
          { to: "/users", label: "Users", icon: Users, perm: "users:manage" },
          { to: "/settings", label: "Settings", icon: Settings, perm: "settings:manage" },
        ].filter((l) => !l.perm || can(l.perm)).map(({ to, label, icon: Icon, active }) => (
          <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => `flex items-center gap-3 rounded-lg px-2.5 py-2 text-[13.5px] transition
            ${(active ? active(location.pathname) : isActive) ? "bg-white font-semibold text-slate-900 shadow-card ring-1 ring-slate-200/70" : "font-medium text-slate-600 hover:bg-white/70"}`}>
            <Icon size={16} className="text-slate-400" /> {label}
          </NavLink>
        ))}
      </div>

      <div className="mt-auto border-t border-slate-200/80 p-3">
        <div className="flex items-center gap-2.5 rounded-lg px-2 py-1.5">
          <div className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-brand-100 text-xs font-semibold text-brand-700" aria-hidden>{initials(user.full_name)}</div>
          <div className="min-w-0 flex-1 leading-tight">
            <div className="truncate text-[13px] font-semibold text-slate-900" title={user.email ?? user.username}>{user.full_name}</div>
            <div className="truncate text-xs text-slate-500">{user.role_label}</div>
          </div>
          <NavLink to="/account" className="btn-icon" aria-label="Your account" title="Your account"><UserCog size={16} /></NavLink>
          <button className="btn-icon" aria-label="Sign out" title="Sign out" onClick={() => logout()}><LogOut size={16} /></button>
        </div>
      </div>
    </nav>
  );

  return (
    <div className="min-h-screen lg:flex">
      <header className="sticky top-0 z-30 flex items-center gap-3 border-b border-slate-200 bg-white/90 px-4 py-3 backdrop-blur lg:hidden">
        <button className="btn-icon" aria-label="Open menu" onClick={() => setOpen(true)}><Menu size={20} /></button>
        <span className="text-sm font-semibold text-slate-900">BOQ Mapping</span>
      </header>
      {open && (
        <div className="fixed inset-0 z-40 bg-slate-900/30 lg:hidden animate-fade-in" onClick={() => setOpen(false)}>
          <aside className="relative h-full w-72 bg-slate-50 shadow-pop" onClick={(e) => e.stopPropagation()}>
            <button className="btn-icon absolute right-3 top-3" aria-label="Close menu" onClick={() => setOpen(false)}><X size={18} /></button>
            {nav}
          </aside>
        </div>
      )}
      <aside className="hidden border-r border-slate-200/80 bg-slate-50/80 lg:sticky lg:top-0 lg:block lg:h-screen lg:w-64 lg:shrink-0">{nav}</aside>
      <main className="min-w-0 flex-1 px-4 py-6 sm:px-8 lg:py-9">
        <div className="mx-auto max-w-6xl"><Outlet /></div>
      </main>
    </div>
  );
}
