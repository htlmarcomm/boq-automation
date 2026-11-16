import { Navigate, Outlet, useLocation } from "react-router-dom";
import { ShieldAlert } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { Empty } from "./ui";

export function FullPageSpinner() {
  return (
    <div className="grid min-h-screen place-items-center">
      <div className="flex items-center gap-3 text-sm text-slate-500">
        <span className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-brand-600" /> Checking your session…
      </div>
    </div>
  );
}

/** Only signed-in users get past; everyone else goes to the sign-in page and comes back after. */
export function RequireAuth({ children }) {
  const { status, user } = useAuth();
  const location = useLocation();
  if (status === "loading") return <FullPageSpinner />;
  if (status !== "authenticated") return <Navigate to="/login" replace state={{ from: location }} />;
  if (user.must_change_password && location.pathname !== "/account") return <Navigate to="/account" replace />;
  return children ?? <Outlet />;
}

/** Shown in place of a page the user's role does not allow (the API refuses it too). */
export function RequirePermission({ permission, children }) {
  const { can } = useAuth();
  if (can(permission)) return children ?? <Outlet />;
  return (
    <Empty icon={<ShieldAlert size={22} />} title="You do not have access to this page"
      text="Ask an administrator if you need it for your work." />
  );
}
