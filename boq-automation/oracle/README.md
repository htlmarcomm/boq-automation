# Hosting the BOQ website on Oracle Cloud

The result is one free Oracle server (Always Free, ARM) that runs the same website as `Start website.bat`. It uses the same code, the same settings and **the same database**: your current `boq.db` with every user, project, mapping, Item Master and historical BOQ, plus all stored files.

```
 Browser ──HTTPS──► caddy (certificate, port 443) ──► app (website, port 8000)
                                                       │
                                     /srv/boq/data ◄───┘  boq.db + storage/   (outside git, never rebuilt)
```

| Where | What |
|---|---|
| `/home/ubuntu/boq_automation` | the code (a git clone). Updates replace only this. |
| `/srv/boq/data` | the database and files. Updates never touch this. |
| `/srv/boq/backups` | nightly backups, 30 days |
| `oracle/.env` on the server | settings: your PC's `backend\.env` plus `DOMAIN` |

Steps marked **PC** run in PowerShell on Windows. Steps marked **server** run in the SSH session. The whole setup takes about an hour, and most of that is waiting.

---

## Before you start (PC)

The server downloads the code from GitHub, so **commit and push all your changes first**. Whatever isn't pushed won't be on the server.

```powershell
git status          # should be clean after you commit
git push
```

## 1. Oracle account

1. Sign up at https://signup.cloud.oracle.com. The card is for identity verification; Always Free resources are never charged.
2. **Home region**: pick the one closest to your users, for example *India West (Mumbai)*. **It can't be changed later**, and free servers exist only in this region.
3. Recommended: **Billing → Upgrade and Manage Payment → Pay As You Go**. Free resources stay free, and Oracle stops reclaiming "idle" free servers. Add a budget alert of ₹100 (**Billing → Budgets**) as a safety net.

## 2. Server

**Compute → Instances → Create instance**

| Setting | Value |
|---|---|
| Name | `boq-server` |
| Image | **Canonical Ubuntu 24.04** |
| Shape | **Ampere → VM.Standard.A1.Flex**, 4 OCPU / 24 GB (minimum 2 OCPU / 12 GB). *Don't use the 1 GB AMD micro shape: the build runs out of memory.* |
| Networking | new virtual cloud network, **Assign a public IPv4 address**: yes |
| SSH keys | **Generate a key pair for me → Save private key** → save as `C:\Users\<you>\.ssh\boq-oracle.key` |
| Boot volume | custom size **100 GB** |

When it shows *Running*, copy the **Public IP address**.

> *"Out of capacity"* is common for the free ARM shape. Try another availability domain, try 2 OCPU / 12 GB, or try again a few hours later.

**Open the web ports in Oracle's firewall:** instance → **Subnet** → **Security Lists** → *Default Security List* → **Add Ingress Rules**. Add two rules, Source `0.0.0.0/0`, TCP, destination port **80**, then the same for **443**.

## 3. Web address (DuckDNS)

1. https://www.duckdns.org → sign in → choose a name, for example `htl-boq` → **add domain**.
2. Put the server's public IP in **current ip** → **update ip**.

The site will be at `https://htl-boq.duckdns.org`.

## 4. Connect and prepare the server

**PC**: make the key private (SSH refuses keys that others can read), then connect:

```powershell
icacls "$env:USERPROFILE\.ssh\boq-oracle.key" /inheritance:r /grant:r "$($env:USERNAME):R"
```

```powershell
ssh -i "$env:USERPROFILE\.ssh\boq-oracle.key" ubuntu@<SERVER-IP>
```

**server**: get the code and run the one-time setup (Docker, firewall, folders, nightly backup):

```bash
git clone https://github.com/nishishah01/boq_automation.git
bash ~/boq_automation/boq-automation/oracle/server-setup.sh
exit
```

If the repository is private, git asks for a username and password. The password is a GitHub **personal access token** (GitHub → Settings → Developer settings → Fine-grained tokens, read-only *Contents* on this repository), not your GitHub password.

## 5. Move the database and files

**PC**: close the *Start website* window, then from the `boq-automation` folder:

```powershell
powershell -ExecutionPolicy Bypass -File oracle\Export-BoqData.ps1
```

It prints the integrity check (`ok`) and row counts for users, projects and so on. Note them down. It creates `%USERPROFILE%\boq-transfer\boq-transfer.tgz` with the database, all stored files and your `backend\.env`.

**PC**: upload it:

```powershell
scp -i "$env:USERPROFILE\.ssh\boq-oracle.key" "$env:USERPROFILE\boq-transfer\boq-transfer.tgz" ubuntu@<SERVER-IP>:~/
```

**server** (connect again with the `ssh` command):

```bash
bash ~/boq_automation/boq-automation/oracle/restore-data.sh ~/boq-transfer.tgz
```

The row counts it prints must match the ones from the PC.

> From this moment the server is the real website. **Don't use the website on the PC any more**, or the two copies will drift apart.

## 6. Settings

**server**:

```bash
nano ~/boq_automation/boq-automation/oracle/.env
```

The file is your PC's settings, so the AI provider, key, models and matching settings are unchanged. Only set the last line:

```
DOMAIN=htl-boq.duckdns.org
```

Save with **Ctrl+O**, **Enter**, **Ctrl+X**. You don't need to change the database location, the cookie security or CORS settings: `docker-compose.yml` sets them for the server.

## 7. Start

**server**:

```bash
cd ~/boq_automation/boq-automation/oracle
docker compose up -d --build        # first build: 5 to 10 minutes
docker compose ps                   # app should become "healthy"
```

Open **https://htl-boq.duckdns.org**. The first visit can take a minute while the certificate is issued. Sign in with your usual account: users, projects, mappings and exports are all there.

---

## Everyday use

All server commands below run from `~/boq_automation/boq-automation/oracle`.

| Task | Command |
|---|---|
| **Deploy new code** (after `git push` on the PC) | `./update.sh` (backs up, pulls, rebuilds, restarts) |
| Logs | `docker compose logs --tail 200 app` |
| Restart | `docker compose restart app` |
| Status | `docker compose ps` |
| Stop / start | `docker compose stop` / `docker compose up -d` |
| Backup now | `sudo ./backup.sh` |
| Change a setting | `nano .env`, then `docker compose up -d` |
| New administrator / reset an admin password | `docker compose exec app python scripts/create_admin.py --username admin --email you@htlaircon.com --name "Your Name"` |

The website starts again by itself after a server reboot.

**Download backups to the PC** (worth doing weekly):

```powershell
scp -i "$env:USERPROFILE\.ssh\boq-oracle.key" -r ubuntu@<SERVER-IP>:/srv/boq/backups "$env:USERPROFILE\boq-backups"
```

**Restore a backup** (server):

```bash
docker compose stop app
gunzip -c /srv/boq/backups/boq-<DATE>.db.gz | sudo tee /srv/boq/data/boq.db >/dev/null
sudo rm -f /srv/boq/data/boq.db-wal /srv/boq/data/boq.db-shm
sudo chown -R 1000:1000 /srv/boq/data
docker compose up -d
```

## What works differently on the server

- **Historical BOQ folder scans** read a folder on the machine that runs the website. Paths like `C:\...\Kytes Projects` don't exist on the server. Historical BOQs already ingested keep working, because their copies are in `storage`. To add new ones, upload the files on the website. "Retry failed" on a file from a PC folder reports it as unavailable.
- **Editing `mapping_logic.md`**: edit it on the PC, push, then run `./update.sh`.
- File locations saved in the database on Windows (`data\storage\...`) are read correctly on Linux. The database text itself isn't rewritten.

## Troubleshooting

| Symptom | Check |
|---|---|
| Site doesn't open | Oracle Security List rules (step 2), `sudo iptables -L INPUT -n` shows 80 and 443, DuckDNS shows the current server IP |
| Certificate / HTTPS error | `docker compose logs caddy`: usually DuckDNS isn't pointing at this IP yet, or port 80 is blocked |
| "Server error" in the website | `docker compose logs --tail 200 app` |
| `permission denied` in the logs for `data` | `sudo chown -R 1000:1000 /srv/boq/data` |
| `Set DOMAIN in oracle/.env` | step 6 |
| Signed out after an update | normal if `JWT_SECRET_KEY` changed; it comes from your PC's `.env` and should stay the same |
