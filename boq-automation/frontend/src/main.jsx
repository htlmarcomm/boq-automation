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
import DashboardPage from "./pages/DashboardPage";
import ExportPage from "./pages/ExportPage";
import KnowledgePage from "./pages/KnowledgePage";
import LoginPage from "./pages/LoginPage";
import MappingPage from "./pages/MappingPage";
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
              <Route index element={<DashboardPage />} />
              <Route path="upload" element={<UploadPage />} />
              <Route path="mapping" element={<MappingPage />} />
              <Route path="review" element={<ReviewPage />} />
              <Route path="exports" element={<ExportPage />} />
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
