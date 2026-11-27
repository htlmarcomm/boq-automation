# Deploying the BOQ website: Vercel (frontend) + Render (backend)

The result is a public HTTPS address, for example `https://htl-boq.vercel.app`, that anyone with an
account can open. Nothing is installed on anyone's PC.

```
 Browser ──► Vercel  (htl-boq.vercel.app)   the React pages
    │          └─ /api/auth/*  ──forwarded──►┐   sign-in, refresh, sign-out (cookie stays on the Vercel site)
    └────────── /api/* (uploads, mapping, downloads) ──►  Render (htl-boq-backend.onrender.com)
                                                             FastAPI + persistent disk:
                                                             data/boq.db, data/storage/
```

| Piece | Where it is configured |
|---|---|
| Backend service, disk, settings | `render.yaml` (repository root) |
| Backend start (and one-time data restore) | `backend/render-start.sh` |
| Frontend build, sign-in forwarding, page routing | `frontend/vercel.json` |
| Backend address used by the frontend | Vercel env var `VITE_API_URL` |
| Moving your existing data from this PC | `deploy/Export-BoqData.ps1` |

**Why sign-in goes through Vercel:** the refresh cookie must belong to the site the user is on, or
Safari and other privacy-protecting browsers drop it and users get signed out every 15 minutes.
Everything else goes straight to Render, so large uploads and slow exports are not limited by
Vercel's proxy (120 s timeout).

**Costs:** the backend needs a *paid* Render instance because only paid instances keep files on a
disk (the free one erases the database on every restart). `render.yaml` uses **Starter**; if the
Render logs ever show *Out of memory*, change the plan to **Standard** (2 GB). Disk: 5 GB.
Vercel's free Hobby plan is enough for the frontend.

---

## 0. Before you start (PC)

1. Commit and push everything. Render and Vercel build from GitHub, so whatever isn't pushed
   won't be online.
   ```powershell
   git add -A
   git commit -m "Prepare Vercel + Render deployment"
   git push
   ```
2. Have your AI key ready (the `GEMINI_API_KEY` value from `backend\.env`). You will paste it into
   Render's dashboard; it never goes into git or the frontend.

## 1. Backend on Render

1. Sign in at https://dashboard.render.com with GitHub and allow access to the
   `boq_automation` repository.
2. **New → Blueprint** → pick the `boq_automation` repository → Render reads `render.yaml`.
3. It asks for the values marked secret:
   - `GEMINI_API_KEY`: paste your key.
   - `CORS_ORIGINS`: leave empty for now (you get the Vercel address in step 2).
4. **Apply**. The first build takes 5–10 minutes (it installs pandas, scikit-learn, faiss…).
5. When it shows **Live**, open the service and copy its address, e.g.
   `https://htl-boq-backend.onrender.com`. Check `https://<that address>/health` shows
   `{"status":"ok"}`.

> If the name `htl-boq-backend` was taken, Render adds a suffix
> (`htl-boq-backend-x1y2.onrender.com`). Then edit the address in `frontend/vercel.json`
> (the `/api/auth` rule), commit and push, before step 2.

## 2. Frontend on Vercel

1. Sign in at https://vercel.com with GitHub → **Add New… → Project** → import `boq_automation`.
2. **Root Directory**: `boq-automation/frontend` (click *Edit*). Framework preset: **Vite**
   (build `npm run build`, output `dist`; `vercel.json` sets these too).
3. **Environment Variables**: `VITE_API_URL` = your Render address from step 1.5,
   no trailing slash (e.g. `https://htl-boq-backend.onrender.com`).
4. **Deploy**. Copy the production address, e.g. `https://htl-boq.vercel.app`
   (Project → Settings → Domains shows it).

## 3. Connect them

On Render: service → **Environment** → `CORS_ORIGINS` = the Vercel address from 2.4, e.g.
`https://htl-boq.vercel.app` (no trailing slash; comma-separate if you add a custom domain later)
→ **Save, rebuild and deploy**.

## 4. Data: bring your current data, or start fresh

Choose **one**.

### A. Move everything from this PC (users, projects, Item Master, knowledge base, files)

1. Close the local website (`Start website` window), then on the PC, in the `boq-automation` folder:
   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\Export-BoqData.ps1
   ```
   It creates `%USERPROFILE%\boq-transfer\restore.tgz` (database + stored files, no API keys).
2. Let your PC copy files to Render over SSH:
   - If you don't have an SSH key yet: `ssh-keygen -t ed25519` (press Enter at each question).
   - Render dashboard → your avatar → **Account Settings → SSH Public Keys → Add** → paste the
     contents of `%USERPROFILE%\.ssh\id_ed25519.pub`.
   - Service → **Connect → SSH** shows the address, like `srv-abc123@ssh.singapore.render.com`.
3. Upload the file onto the disk (replace the address):
   ```powershell
   scp -s "$env:USERPROFILE\boq-transfer\restore.tgz" srv-abc123@ssh.singapore.render.com:/opt/render/project/src/boq-automation/backend/data/restore.tgz
   ```
4. Service → **Manual Deploy → Restart service**. On start, `render-start.sh` sees `restore.tgz`,
   replaces the database and files with it, and deletes it. The logs show `Restore complete`.
5. Sign in on the Vercel site with your usual account. Delete the local `boq-transfer` folder.
   From now on use only the online site, or the two copies drift apart.

### B. Start empty

Service → **Shell**, then create the first administrator (the password is asked for and not shown):
```bash
cd /opt/render/project/src/boq-automation/backend
python scripts/create_admin.py --username admin --email you@htlaircon.com --name "Your Name"
```
Sign in on the Vercel site, upload the Item Master, and create the other users on the **Users** page.

## 5. Check it works

On the Vercel address: sign in → create a project → upload a BOQ → run mapping → review → export
and download the Excel / Kytes files. Reload the page: you should stay signed in.

## Everyday use

- **Updates**: push to GitHub. Render and Vercel both redeploy automatically. A backend deploy
  restarts the service (about a minute of downtime: a disk allows only one instance). A mapping run
  that was going is paused and can be resumed, as on the PC.
- **Accounts**: there is no public sign-up. Anyone can open the link, but only people an
  administrator creates on the **Users** page can sign in. To limit accounts to company emails,
  add `ALLOWED_EMAIL_DOMAINS=htlaircon.com` on Render.
- **Settings**: any setting from `backend/.env.example` can be added on Render → **Environment**
  (e.g. switch `AI_PROVIDER`, add `ANTHROPIC_API_KEY`). Never put keys in Vercel or the frontend.
- **Backups**: Render snapshots the disk daily (kept 7 days; service → **Disks**). To take your own
  copy: `scp -s srv-abc123@ssh.singapore.render.com:/opt/render/project/src/boq-automation/backend/data/boq.db .`
- **Logs / problems**: Render service → **Logs**. A sign-in error such as *Network Error* usually
  means `CORS_ORIGINS` doesn't exactly match the Vercel address, or `VITE_API_URL` is wrong
  (changing a Vercel env var needs a **Redeploy** to take effect).
