import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { api, errorText } from "../services/api";
import { useWork } from "./WorkContext";

const Ctx = createContext(null);

// Workspace tabs; the existing pages still link to their old paths, mapped here.
const PATHS = { "/upload": "/setup", "/setup": "/setup", "/mapping": "/mapping", "/review": "/review", "/exports": "/export", "/export": "/export", "/": "" };

/**
 * The open project. Loads it from the server (so a refresh or another device shows the same
 * state), keeps it fresh while mapping runs, and points the workflow pages at its current
 * BOQ version and run.
 */
export function ProjectProvider({ projectId, children }) {
  const { setBoqId, setJobId, masterId, setMasterId, refreshProgress } = useWork();
  const [project, setProject] = useState(null);
  const [error, setError] = useState(null);
  const loaded = useRef(null);

  const refresh = useCallback(() => api.project(projectId)
    .then((p) => { setProject(p); setError(null); return p; })
    .catch((e) => { setError(errorText(e)); return null; }), [projectId]);

  useEffect(() => { setProject(null); refresh(); }, [refresh]);

  // Point the pages at this project's current version and run whenever they change.
  const uploadId = project?.current_upload_id ?? null;
  const jobId = project?.current_job_id ?? null;
  const jobMaster = project?.current_job?.item_master_upload_id ?? null;
  useEffect(() => {
    if (!project) return;
    setBoqId(uploadId);
    setJobId(jobId);
    if (jobMaster) setMasterId(jobMaster);
    else if (!masterId || loaded.current !== project.id) {
      api.itemMasters().then((l) => { const ready = l.find((m) => m.status === "ready"); if (ready && !masterId) setMasterId(ready.id); })
        .catch(() => undefined);
    }
    loaded.current = project.id;
  }, [project?.id, uploadId, jobId, jobMaster]); // eslint-disable-line

  const busy = project && (project.status === "processing" || project.current_job?.status === "pausing");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => { refresh(); refreshProgress(); }, 2000);
    return () => clearInterval(t);
  }, [busy, refresh, refreshProgress]);

  const base = `/projects/${projectId}`;
  return <Ctx.Provider value={{ project, error, refresh, setProject, base }}>{children}</Ctx.Provider>;
}

export function useProject() {
  return useContext(Ctx);
}

/** A workflow link: inside a project it stays in that project's workspace. */
export function useProjectPath() {
  const ctx = useContext(Ctx);
  return (path) => {
    if (!ctx) return path;
    const [p, query] = path.split("?");
    return `${ctx.base}${PATHS[p] ?? p}${query ? `?${query}` : ""}`;
  };
}
