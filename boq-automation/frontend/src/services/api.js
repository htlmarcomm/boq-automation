import axios from "axios";

/*
 * Authentication: the short-lived access token lives only in memory (never localStorage), so
 * page scripts cannot steal a long-lived credential. The refresh token is an httpOnly cookie
 * the browser sends only to /api/auth; on a 401 the client refreshes once and retries.
 */
// Deployed (Vercel + Render): VITE_API_URL is the backend's address, so uploads and downloads go
// straight to it. Sign-in/refresh/logout stay on this site's own /api/auth, which vercel.json
// forwards to the backend, so the refresh cookie is first-party in every browser. Locally
// VITE_API_URL is unset and everything uses /api (the Vite proxy or the backend itself).
const API_ORIGIN = (import.meta.env.VITE_API_URL ?? "").replace(/\/+$/, "");
const http = axios.create({ baseURL: `${API_ORIGIN}/api`, withCredentials: true });
const authHttp = axios.create({ baseURL: "/api/auth", withCredentials: true });

let accessToken = null;
let refreshing = null;
let onSessionEnded = () => {};
let onTokenRefreshed = () => {};

export const auth = {
  setToken: (t) => { accessToken = t; },
  hasToken: () => Boolean(accessToken),
  onSessionEnded: (fn) => { onSessionEnded = fn; },
  onTokenRefreshed: (fn) => { onTokenRefreshed = fn; },

  login: (identifier, password, remember) =>
    authHttp.post("/login", { identifier, password, remember }).then((r) => { accessToken = r.data.access_token; return r.data; }),
  /** One refresh at a time, shared by every request that hit a 401 meanwhile. */
  refresh: () => {
    refreshing ??= authHttp.post("/refresh")
      .then((r) => { accessToken = r.data.access_token; onTokenRefreshed(r.data.user); return r.data; })
      .finally(() => { refreshing = null; });
    return refreshing;
  },
  logout: () => authHttp.post("/logout").catch(() => {}).finally(() => { accessToken = null; }),
  logoutAll: () => http.post("/auth/logout-all").finally(() => { accessToken = null; }),
  me: () => http.get("/auth/me").then((r) => r.data),
  changePassword: (current_password, new_password) =>
    http.post("/auth/change-password", { current_password, new_password }).then((r) => r.data),
};

http.interceptors.request.use((config) => {
  if (accessToken) config.headers.Authorization = `Bearer ${accessToken}`;
  return config;
});

http.interceptors.response.use(undefined, async (error) => {
  const { config, response } = error;
  if (response?.status !== 401 || !config || config._retried) throw error;
  config._retried = true;
  try {
    await auth.refresh();
  } catch (refreshError) {
    accessToken = null;
    onSessionEnded(refreshError?.response?.data?.detail ?? "Your session has expired. Please sign in again.");
    throw error;
  }
  return http(config);
});

export function errorText(e) {
  const d = e?.response?.data?.detail;
  if (Array.isArray(d)) return d.map((x) => x.msg).join("; "); // request validation errors
  return d ?? e?.message ?? "Request failed";
}

const get = (url, params) => http.get(url, { params }).then((r) => r.data);
const post = (url, body) => http.post(url, body ?? {}).then((r) => r.data);
const patch = (url, body) => http.patch(url, body ?? {}).then((r) => r.data);
const del = (url) => http.delete(url).then((r) => r.data);

/** Downloads go through the authenticated client (a plain link cannot carry the token). */
async function download(url, fallbackName) {
  const r = await http.get(url, { responseType: "blob" });
  const header = r.headers["content-disposition"] ?? "";
  const match = /filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i.exec(header);
  const name = match ? decodeURIComponent(match[1] ?? match[2]) : fallbackName;
  const href = URL.createObjectURL(r.data);
  const a = document.createElement("a");
  a.href = href;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(href), 10000);
}

function upload(url, file, onProgress = () => {}, method = "post") {
  const form = new FormData();
  form.append("file", file);
  return http[method](url, form, {
    onUploadProgress: (ev) => onProgress(Math.round((ev.loaded / (ev.total ?? ev.loaded)) * 100)),
  }).then((r) => r.data);
}

export const api = {
  options: () => get("/config/options"),
  dashboard: () => get("/dashboard"),
  progress: (boq, master, job) => get("/progress", { boq: boq ?? undefined, master: master ?? undefined, job: job ?? undefined }),

  boqUploads: (projectId) => get("/uploads/boq", { project_id: projectId ?? undefined }),
  uploadBoq: (f, p) => upload("/uploads/boq", f, p),
  boqPreview: (id, sheet) => get(`/uploads/boq/${id}/preview`, { sheet }),

  boqLayout: (id, sheet, header_row) =>
    get(`/uploads/boq/${id}/layout`, { sheet, header_row }),
  saveBoqLayout: (id, body) =>
    http.put(`/uploads/boq/${id}/layout`, body).then((r) => r.data),

  itemMasters: () => get("/uploads/item-master"),
  uploadItemMaster: (f, p) => upload("/uploads/item-master", f, p),
  itemMasterCurrent: () => get("/item-master/current"),
  itemMasterSources: () => get("/item-master/sources"),
  itemMasterUnused: () => get("/item-master/unused"),
  cleanupItemMasters: () => post("/item-master/cleanup"),
  searchItems: (id, q, cost_sheet_type = "", limit = 50, offset = 0, types = []) =>
    get(`/item-master/${id}/search`, { q, cost_sheet_type, limit, offset, types: types.join(",") }),
  itemDetail: (id, itemNo) =>
    get(`/item-master/${id}/items/${encodeURIComponent(itemNo)}`),

  jobs: (projectId) => get("/jobs", { project_id: projectId ?? undefined }),
  job: (id) => get(`/jobs/${id}`),
  createJob: (body) => post("/jobs", body),
  descriptions: (id) => get(`/jobs/${id}/descriptions`),
  jobGaps: (id) => get(`/jobs/${id}/gaps`),
  mappingMetrics: (jobId) => get("/metrics/mapping", { job_id: jobId }),

  approve: (id) => post(`/mappings/${id}/approve`),
  reopen: (id) => post(`/mappings/${id}/reopen`),
  markIncorrect: (id, note) => post(`/mappings/${id}/incorrect`, { note }),
  remove: (id) => http.delete(`/mappings/${id}`),
  replace: (id, item_no, note = "") => post(`/mappings/${id}/replace`, { item_no, note }),
  addMapping: (descId, item_no) => post(`/descriptions/${descId}/mappings`, { item_no }),
  approveAll: (descId) => post(`/descriptions/${descId}/approve-all`),
  regenerate: (descId) => post(`/descriptions/${descId}/regenerate`),
  flag: (descId, flagged, note) => post(`/descriptions/${descId}/flag`, { flagged, note }),
  editRequirements: (descId, specification, engineer_note) =>
    http.patch(`/descriptions/${descId}/requirements`, { specification, engineer_note }).then((r) => r.data),

  reclassify: (id, cost_sheet_type, note = "") => post(`/mappings/${id}/cost-sheet-type`, { cost_sheet_type, note }),
  editLine: (descId, body) => patch(`/descriptions/${descId}`, body),
  rerun: (jobId, description_ids) => post(`/jobs/${jobId}/rerun`, { description_ids }),

  projects: (params) => get("/projects", params),
  project: (id) => get(`/projects/${id}`),
  createProject: ({ name, client_name, file }, onProgress = () => {}) => {
    const form = new FormData();
    form.append("name", name ?? "");
    form.append("client_name", client_name ?? "");
    if (file) form.append("file", file);
    return http.post("/projects", form, {
      onUploadProgress: (ev) => onProgress(Math.round((ev.loaded / (ev.total ?? ev.loaded)) * 100)),
    }).then((r) => r.data);
  },
  editProject: (id, body) => patch(`/projects/${id}`, body),
  archiveProject: (id) => post(`/projects/${id}/archive`),
  restoreProject: (id) => post(`/projects/${id}/restore`),
  deleteProject: (id) => del(`/projects/${id}`),
  deleteLatestVersion: (id) => del(`/projects/${id}/versions/latest`),
  pauseProject: (id) => post(`/projects/${id}/pause`),
  resumeProject: (id) => post(`/projects/${id}/resume`),
  versions: (id) => get(`/projects/${id}/versions`),
  uploadRevision: (id, f, p) => upload(`/projects/${id}/versions`, f, p),
  downloadVersion: (id, version, filename) => download(`/projects/${id}/versions/${version}/file`, filename),
  compareVersions: (id, from_version, to_version) => get(`/projects/${id}/compare`, { from_version, to_version }),
  projectHistory: (id) => get(`/projects/${id}/history`),


  historical: (q = "", status = "") => get("/historical", { q, status }),
  historicalOne: (id) => get(`/historical/${id}`),
  uploadHistorical: (f, p) => upload("/historical", f, p),
  replaceHistorical: (id, f, p) => upload(`/historical/${id}/file`, f, p, "put"),
  reprocessHistorical: (id) => post(`/historical/${id}/reprocess`),
  reprocessAllHistorical: () => post("/historical/reprocess-all"),
  deleteHistorical: (id) => http.delete(`/historical/${id}`).then((r) => r.data),
  historicalMappings: (id, q = "", limit = 50, offset = 0, scope = "enabled") =>
    get(`/historical/${id}/mappings`, { q, limit, offset, scope }),
  retryFailedHistorical: () => post("/historical/retry-failed"),
  startScan: (root_path, reprocess_changed = true) => post("/historical/scans", { root_path, reprocess_changed }),
  scans: () => get("/historical/scans"),
  scan: (id, status = "") => get(`/historical/scans/${id}`, { status }),
  knowledgeMappings: (params) => get("/knowledge/mappings", params),
  knowledgeParent: (id) => get(`/knowledge/parents/${id}`),
  rebuildIndex: () => post("/knowledge/index/rebuild"),
  knowledgeStats: () => get("/knowledge/stats"),
  knowledgeSearch: (q) => get("/knowledge/search", { q }),

  exportJob: (id) => post(`/jobs/${id}/export`),
  exports: (projectId) => get("/exports", { project_id: projectId ?? undefined }),
  download: (id, kind) => download(`/exports/${id}/download/${kind}`, `export-${id}-${kind}.xlsx`),

  kytesTemplate: () => get("/kytes/template"),
  uploadKytesTemplate: (f, p) => upload("/kytes/template", f, p),
  generateKytes: (jobId) => post(`/jobs/${jobId}/kytes`),
  kytesExports: (jobId) => get(`/jobs/${jobId}/kytes`),
  kytesPreview: (id) => get(`/kytes-exports/${id}/preview`),
  downloadKytes: (id) => download(`/kytes-exports/${id}/download`, `kytes-boq-${id}.xlsm`),

  roles: () => get("/roles"),
  users: () => get("/users"),
  createUser: (body) => post("/users", body),
  updateUser: (id, body) => patch(`/users/${id}`, body),
  resetPassword: (id, password) => post(`/users/${id}/reset-password`, { password }),
  revokeSessions: (id) => post(`/users/${id}/revoke-sessions`),
  directory: () => get("/users/directory"),
  projectMembers: (projectId) => get(`/projects/${projectId}/members`),
  addProjectMember: (projectId, user_id) => post(`/projects/${projectId}/members`, { user_id }),
  removeProjectMember: (projectId, userId) => del(`/projects/${projectId}/members/${userId}`),
};
