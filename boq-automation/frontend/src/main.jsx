import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import { FeedbackProvider } from "./components/feedback";
import { RequireAuth, RequirePermission } from "./components/RequireAuth";
import { AuthProvider } from "./context/AuthContext";
import { WorkProvider } from "./context/WorkContext";
import AppLayout from "./layouts/AppLayout";
import AccountPage from "./pages/AccountPage";
import ExportPage from "./pages/ExportPage";
import KnowledgePage from "./pages/KnowledgePage";
import LoginPage from "./pages/LoginPage";
import MappingPage from "./pages/MappingPage";
import ProjectsPage from "./pages/ProjectsPage";
import ProjectWorkspace, { ProjectOverview } from "./pages/ProjectWorkspace";
import ReviewPage from "./pages/ReviewPage";
import SettingsPage from "./pages/SettingsPage";
import UploadPage from "./pages/UploadPage";
import UsersPage from "./pages/UsersPage";

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <FeedbackProvider>
          <Routes>
            <Route path="login" element={<LoginPage />} />
            {/* Everything else needs a signed-in user; workflow state loads only after sign-in. */}
            <Route element={<RequireAuth><WorkProvider><AppLayout /></WorkProvider></RequireAuth>}>
              <Route index element={<ProjectsPage />} />
              {/* Each BOQ project is a workspace of its own; the workflow pages live inside it. */}
              <Route path="projects/:pid" element={<ProjectWorkspace />}>
                <Route index element={<ProjectOverview />} />
                <Route path="setup" element={<UploadPage />} />
                <Route path="mapping" element={<MappingPage />} />
                <Route path="review" element={<ReviewPage />} />
                <Route path="export" element={<ExportPage />} />
              </Route>
              {["upload", "mapping", "review", "exports"].map((p) => <Route key={p} path={p} element={<Navigate to="/" replace />} />)}
              <Route path="knowledge" element={<RequirePermission permission="knowledge:view"><KnowledgePage /></RequirePermission>} />
              <Route path="users" element={<RequirePermission permission="users:manage"><UsersPage /></RequirePermission>} />
              <Route path="settings" element={<RequirePermission permission="settings:manage"><SettingsPage /></RequirePermission>} />
              <Route path="account" element={<AccountPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
        </FeedbackProvider>
      </AuthProvider>
    </BrowserRouter>
  </React.StrictMode>,
);
