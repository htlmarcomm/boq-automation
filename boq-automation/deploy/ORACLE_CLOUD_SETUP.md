# Hosting BOQForage on Oracle Cloud (Always Free)

The finished setup is one free ARM server running two containers:

- **app**: the website (backend and built frontend). The database, uploads, exports and Item Master files are stored in `deploy/data` on the server.
- **caddy**: provides HTTPS with a free Let's Encrypt certificate, then passes requests to the app.

All of this stays within Oracle's Always Free limits. Commands marked **PowerShell** run on your Windows PC. Commands marked **server** run on the Oracle server after you connect with SSH.

---

## 1. Create the Oracle Cloud account

1. Sign up at https://signup.cloud.oracle.com. You'll be asked for a card for identity verification only; you won't be charged while you stay within Always Free.
2. **Home region:** pick the region closest to your users, for example *India West (Mumbai)* or *India South (Hyderabad)*. **You can't change it later**, and Always Free servers can only be created in this region.
3. Optional but recommended: once the account is active, go to **Billing → Upgrade and Manage Payment** and upgrade to *Pay As You Go*. Always Free resources stay free after the upgrade, and Oracle no longer reclaims idle free servers. Then add a budget alert (**Billing → Budgets**, for example ₹100) so you'd be warned if anything ever starts costing money.

## 2. Create the server

**Compute → Instances → Create instance**

| Setting | Value |
|---|---|
| Name | `boq-server` |
| Image | **Canonical Ubuntu 24.04** (*Change image → Ubuntu*) |
| Shape | *Change shape → Ampere →* **VM.Standard.A1.Flex**, **4 OCPUs, 24 GB memory** (fewer is fine, for example 2 OCPUs and 12 GB) |
| Networking | Keep *Create new virtual cloud network* and *Assign a public IPv4 address* |
| SSH keys | **Generate a key pair for me → Save private key**. Save it as `C:\Users\<you>\.ssh\boq-oracle.key` |
| Boot volume | Tick *Specify a custom boot volume size* → **100 GB** (the free limit is 200 GB in total) |

Click **Create**. When the server shows *Running*, copy its **Public IP address**.

> **"Out of capacity for shape VM.Standard.A1.Flex"** means the free ARM servers in your region are all taken right now. Try another *Availability domain* in the same form, try 2 OCPUs and 12 GB instead, or try again later (early morning usually works). This is common and doesn't mean anything is wrong with your account.

## 3. Open the web ports (80 and 443)

**3a. Oracle firewall.** Open the instance → click its **Subnet** → **Security Lists** → *Default Security List* → **Add Ingress Rules**:

| Source CIDR | IP Protocol | Destination port |
|---|---|---|
| `0.0.0.0/0` | TCP | `80` |
| `0.0.0.0/0` | TCP | `443` |

**3b. The server's own firewall** is done in step 5. Oracle's Ubuntu images block these ports a second time inside the server.

## 4. Get a free web address (DuckDNS)

HTTPS needs a domain name. DuckDNS gives you one for free, with no card.

1. Go to https://www.duckdns.org and sign in with Google or GitHub.
2. Enter a subdomain, for example `htl-boq`, then click **add domain**.
3. In the **current ip** box, put the server's public IP and click **update ip**.

Your address is now `htl-boq.duckdns.org`. If you own a company domain, you can use it instead by adding an `A` record that points to the server's IP.

## 5. Connect and install Docker

**PowerShell**: lock down the key file. SSH refuses to use a key file that other users can read.

```powershell
icacls "$env:USERPROFILE\.ssh\boq-oracle.key" /inheritance:r /grant:r "$($env:USERNAME):R"
```

**PowerShell**: connect (replace the IP address):

```powershell
ssh -i "$env:USERPROFILE\.ssh\boq-oracle.key" ubuntu@<SERVER-IP>
```

**server**:

```bash
sudo apt update && sudo apt -y upgrade
sudo apt install -y docker.io docker-compose-v2 git sqlite3
sudo usermod -aG docker ubuntu

# Oracle's Ubuntu image blocks web traffic in iptables; allow 80 and 443 and keep it after reboot
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save

exit
```

Reconnect with the same `ssh` command. Docker can now be used without `sudo`.

## 6. Put the code on the server

**server**:

```bash
git clone https://github.com/nishishah01/boq_automation.git
cd boq_automation/boq-automation/deploy
```

If the repository is private, GitHub will ask for a username and password. For the password, enter a **personal access token**, not your GitHub password. Create one at GitHub → *Settings → Developer settings → Personal access tokens → Fine-grained*, with read-only *Contents* access to this repository.

## 7. Copy the existing data (database, uploads, Item Master)

The company data isn't in git. It's in `backend\data` on the PC that runs the website now.

1. **Stop the local website** (close the *Start website* window) so the database is complete.
2. **PowerShell**, from the `boq-automation` folder:

```powershell
scp -i "$env:USERPROFILE\.ssh\boq-oracle.key" -r backend\data ubuntu@<SERVER-IP>:~/boq_automation/boq-automation/deploy/
```

3. **server**: give the folder to the container's user (uid 1000):

```bash
cd ~/boq_automation/boq-automation/deploy
sudo chown -R 1000:1000 data
```

To start with an empty site instead, skip this step and run `mkdir data && sudo chown 1000:1000 data`.

## 8. Settings

**server**:

```bash
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(64))"   # copy the output
nano .env
```

Fill in at least these:

- `DOMAIN=htl-boq.duckdns.org`
- `JWT_SECRET_KEY=` the long random value printed above
- `ALLOWED_EMAIL_DOMAINS=htlaircon.com` (optional)
- `ANTHROPIC_API_KEY=` (or another provider's key). Copy the value from your current `backend\.env`.

To save and exit nano: **Ctrl+O**, **Enter**, **Ctrl+X**.

## 9. Start it

**server**:

```bash
docker compose up -d --build      # the first build takes 5-10 minutes
docker compose logs -f            # Ctrl+C stops watching; the site keeps running
```

Open **https://htl-boq.duckdns.org**. The first visit can take up to a minute while Caddy gets the certificate.

**Only for a new, empty site**, create the first administrator:

```bash
docker compose exec app python scripts/create_admin.py --username admin --email you@htlaircon.com --name "Your Name"
```

If you copied the data in step 7, the existing accounts work as before.

---

## Everyday operations

| Task | server command (from `~/boq_automation/boq-automation/deploy`) |
|---|---|
| Deploy new code | `git pull && docker compose up -d --build` |
| Restart | `docker compose restart app` |
| See logs | `docker compose logs --tail 200 app` |
| Status | `docker compose ps` |
| Stop everything | `docker compose down` |

The containers start again by themselves after a server reboot.

### Backups (do this)

The database and files exist only on this server. Set up a nightly copy that keeps 14 days of backups.

**server**: run `crontab -e` and add this line:

```
30 2 * * * cd ~/boq_automation/boq-automation/deploy && mkdir -p ~/backups && sqlite3 data/boq.db ".backup '/home/ubuntu/backups/boq-$(date +\%F).db'" && tar czf ~/backups/storage-$(date +\%F).tgz -C data storage && find ~/backups -mtime +14 -delete
```

To download a backup to your PC from **PowerShell**:

```powershell
scp -i "$env:USERPROFILE\.ssh\boq-oracle.key" -r ubuntu@<SERVER-IP>:~/backups .\oracle-backups
```

### If something doesn't work

- **The site doesn't open at all:** check both firewalls (steps 3 and 5) and that DuckDNS shows the server's current IP.
- **Certificate error:** `docker compose logs caddy`. Usually the domain doesn't point to this IP yet, or port 80 is blocked.
- **"Server error" in the app:** `docker compose logs --tail 200 app`.
- **Permission denied writing to data:** `sudo chown -R 1000:1000 data`.
