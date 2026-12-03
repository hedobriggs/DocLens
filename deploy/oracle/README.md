# DocLens demo on Oracle Cloud Always Free

A personal DocLens for demos and monitoring, on an Oracle Cloud **Always Free**
Ampere A1 virtual machine (Arm, no GPU). Answers come from a small local model
in Ollama on the same machine, so there are no per-question AI bills. People reach
it at an HTTPS address of your choice through **Cloudflare Tunnel**, so no port on
the VM is open to the internet apart from SSH.

This is a showroom, not the product a paying firm gets. When a client buys, they get
a proper deployment in the cloud of their choice.

## What you need

| | Cost |
| --- | --- |
| Oracle Cloud account (asks for a card to verify you; Always Free resources are not charged) | £0 |
| A domain name on Cloudflare, for example `yourname-legal.co.uk` (about £5–10 a year at Cloudflare Registrar, or move one you own) | ~£8/year |
| Cloudflare account, Free plan (Tunnel and Access are free) | £0 |
| An SSH key on your laptop (`ssh-keygen -t ed25519` if you have none) | £0 |

## How big the free VM is

Oracle cut the Always Free Arm allowance on 15 June 2026 from 4 OCPUs / 24 GB to
**2 OCPUs / 12 GB** (1,500 OCPU hours and 9,000 GB hours a month). Older accounts and
Pay As You Go accounts may still show more. Check yours in the Oracle console under
**Governance & Administration → Limits, Quotas and Usage**, service *Compute*,
`Standard.A1` cores and memory.

This setup is sized for **2 OCPUs / 12 GB**. If your limits allow 4 / 24, use them:
answers get roughly twice as fast and you can try a bigger model (see *Models*).

Rough memory plan on 12 GB (limits, not typical use):

| Part | Limit |
| --- | --- |
| Ollama with `llama3.2:3b` (4k context) | 4 GB |
| Backend API + upload worker | 1.5 GB each |
| Qdrant, MinIO, frontend, Postgres | 0.75, 0.5, 0.5, 0.25 GB |
| Cloudflare Tunnel | 0.125 GB |
| Prometheus, Grafana, node exporter (optional) | 0.7 GB |
| Ubuntu and Docker | ~1 GB |

Add a 4 GB swap file (step 3) as a safety margin.

## Step 1 · Oracle account (you)

1. Sign up at <https://signup.cloud.oracle.com>. Pick **UK South (London)** as your
   home region: Always Free compute only runs in the home region and it cannot be
   changed later.
2. Optional but recommended: **upgrade to Pay As You Go** (Billing → Upgrade). You
   still pay nothing while you stay inside the Always Free limits, Arm capacity is
   much easier to get, and Oracle support has said the June 2026 cut applies to free
   accounts only (Oracle's docs say all accounts, so check your limits after).
   Set a **budget alert** at £1 (Billing → Budgets) so any accidental paid resource
   emails you.

## Step 2 · Create the VM (you)

Console → **Compute → Instances → Create instance**.

1. **Name:** `doclens-demo`.
2. **Image:** *Canonical Ubuntu 24.04* (the plain one, not Minimal). Oracle picks the
   aarch64 build automatically once you choose the Ampere shape.
3. **Shape:** *Ampere → VM.Standard.A1.Flex*, **2 OCPUs, 12 GB** (or the most your
   limits show, up to 4 / 24).
4. **Networking:** create a new virtual cloud network with a **public subnet** and
   **assign a public IPv4 address** (needed for SSH and for the VM to reach the
   internet).
5. **SSH keys:** paste your public key (`~/.ssh/id_ed25519.pub`).
6. **Boot volume:** set **100 GB** (Always Free covers 200 GB of volumes in total).
7. Create. If you get *Out of host capacity*, try another availability domain or try
   again later (or upgrade to Pay As You Go, which usually fixes it).

Note the public IP address. Do **not** add any ingress rules: the tunnel needs none.

## Step 3 · Prepare the VM (copy and paste)

```sh
ssh ubuntu@<public-ip>

# Updates, Docker and Compose
sudo apt-get update && sudo apt-get -y upgrade
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu

# 4 GB swap as a safety margin
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

exit   # log out and back in so the docker group applies
```

Ubuntu installs security updates automatically (unattended-upgrades is on by default).

## Step 4 · Get DocLens and write the private settings

```sh
ssh ubuntu@<public-ip>
git clone https://github.com/hedobriggs/DocLens.git doclens && cd doclens
( set -eu; test ! -e .env; umask 077; cp .env.example .env; chmod 600 .env )
openssl rand -hex 24   # run three times: database, storage and Grafana passwords
nano .env
```

In `.env` set:

| Setting | Value |
| --- | --- |
| `LLM_PROVIDER` | `ollama` (leave `GEMINI_API_KEY` as it is; it is not used) |
| `OLLAMA_MODEL` | `llama3.2:3b` to start with |
| `DOCLENS_ADMIN_EMAIL`, `DOCLENS_ADMIN_PASSWORD` | your sign-in (12+ characters) |
| `DOCLENS_DB_PASSWORD`, `DOCLENS_STORAGE_PASSWORD` | two of the random values |
| `DOCLENS_PUBLIC_URL` | `https://doclens.<your-domain>` |
| Oracle block at the end | remove the `#` from `COMPOSE_FILE`, `COMPOSE_PROFILES`, `CLOUDFLARE_TUNNEL_TOKEN` (step 5) and `GRAFANA_ADMIN_PASSWORD` (third random value) |

Never commit or share `.env`.

## Step 5 · Cloudflare Tunnel (you)

1. In Cloudflare, **add your domain** (or buy one under *Domain Registration*), and
   follow the steps until it is *Active*.
2. Go to **Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared**, name it
   `doclens-demo`.
3. On the *Install connector* page pick **Docker**. Copy only the long token after
   `--token` and paste it into `.env` as `CLOUDFLARE_TUNNEL_TOKEN=...`. You do not run
   Cloudflare's command: DocLens starts the connector itself.
4. **Public hostname:** subdomain `doclens`, your domain, service type **HTTP**, URL
   **`frontend:3000`**. Save.
5. Recommended for a demo: **Zero Trust → Access → Applications → Add → Self-hosted**
   for `doclens.<your-domain>`, with a policy that allows only the email addresses you
   list (Cloudflare emails them a one-time code). Prospects then can't even see the
   sign-in page unless you invite them. Free for up to 50 users.

## Step 6 · Start it

```sh
cd ~/doclens
docker compose up -d --wait
```

The first start builds both images on the VM and downloads the model, so allow
**30–60 minutes** on 2 OCPUs. Later starts take a minute or two. To watch:
`docker compose logs -f ollama-model backend`.

An exited `setup` and `ollama-model` container with code 0 is expected.

Then open `https://doclens.<your-domain>`, sign in with your admin email and password,
upload a PDF and ask a question.

Stop with `docker compose down` (documents and settings are kept). The containers
restart on their own after a VM reboot.

## Monitoring

- **Grafana** (profile `monitoring`): DocLens dashboard (uploads, queue, answers, AI
  latency, errors, sign-ins) and the alert rules from `deploy/monitoring/`. It only
  listens on the VM itself, so open it through SSH:
  `ssh -L 3001:127.0.0.1:3001 ubuntu@<public-ip>`, then <http://localhost:3001>
  (user `admin`, your `GRAFANA_ADMIN_PASSWORD`). For CPU, memory and disk, import
  Grafana dashboard ID **1860** (*Node Exporter Full*) and pick the Prometheus source.
- **Oracle console:** the instance page shows CPU, memory and network graphs, and you
  can add free email alarms there.
- **Uptime:** a free external check (for example UptimeRobot) on
  `https://doclens.<your-domain>` emails you when the site is down. If you set up
  Cloudflare Access, check the Access login page instead (it answers 302/200).
- `docker compose ps` and `docker compose logs --tail 100 <service>` on the VM.

## Models

Change `OLLAMA_MODEL` in `.env`, then `docker compose up -d --wait`. The model is
downloaded once and kept loaded in memory.

| Model | RAM | Notes |
| --- | --- | --- |
| `llama3.2:3b` (default) | ~3 GB | Best balance on 2 OCPUs. |
| `qwen2.5:3b` | ~3 GB | Similar speed; often follows the JSON/citation format more strictly. |
| `llama3.2:1b`, `qwen2.5:1.5b` | 1.5–2 GB | Much faster, noticeably weaker answers. Use if 3B answers time out. |
| `qwen2.5:7b`, `llama3.1:8b` | 6–7 GB | Only with 4 OCPUs / 24 GB (set `OLLAMA_MEM_LIMIT=8g`). Expect over 2 minutes per answer, which is beyond Cloudflare's limit, so use the Caddy option below. |

## Known limits

- **Answers are slow.** A CPU-only 3B model takes tens of seconds per answer (CI times
  one on an Arm runner; expect it slower on 2 OCPUs) and handles **one question at a
  time**. Upload processing shares the same two cores. Fine for a one-person demo, not
  for a room of users.
- **125-second ceiling through Cloudflare.** Cloudflare drops a request after 125 s
  (error 524), so DocLens gives the model 110 s and does not retry. If answers time
  out, use a smaller model, or the Caddy option.
- **Smaller model, weaker answers** than Gemini or Claude. Say so in demos: paying
  clients get a GPU or a stronger model.
- **Oracle can reclaim idle free VMs** when, over 7 days, CPU (95th percentile),
  network and memory all stay under 20%. The model stays loaded in memory, which
  normally keeps memory above that line, but check the instance now and then.
  Oracle can also change free-tier terms without notice (as in June 2026).
- **Not for real client data.** No contract with Oracle or Cloudflare covers a
  client's documents, there is no backup or uptime promise, and Cloudflare decrypts
  traffic at its edge. Use synthetic or public documents only.
- **Backups:** none by default. You can schedule a boot volume backup in the Oracle
  console (5 backups are free).

## Updating

```sh
cd ~/doclens && git pull && docker compose up -d --wait --build
```

## Alternative: Caddy instead of Cloudflare Tunnel

No 125-second limit and no Cloudflare in the path, but ports 80 and 443 are open.

1. DNS: an `A` record for `doclens.<your-domain>` pointing at the VM's public IP.
2. Oracle console → your VCN → *Security Lists* → *Default* → add ingress rules for
   TCP 80 and 443 from `0.0.0.0/0`.
3. On the VM (Oracle's Ubuntu images block everything but SSH in iptables):
   ```sh
   sudo iptables -I INPUT 6 -p tcp -m multiport --dports 80,443 -m state --state NEW -j ACCEPT
   sudo netfilter-persistent save
   ```
4. In `.env`: `COMPOSE_PROFILES=caddy,monitoring` and `DOMAIN=doclens.<your-domain>`,
   then `docker compose up -d --wait`. Caddy gets a Let's Encrypt certificate itself.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `setup` exits with an error | `docker compose logs setup`; usually a placeholder or short password in `.env`. |
| Site shows Cloudflare error 1033 | The tunnel is not connected: check `CLOUDFLARE_TUNNEL_TOKEN`, then `docker compose logs cloudflared`. |
| Site shows error 502 | Public hostname service must be `http://frontend:3000`. |
| Answers fail or Cloudflare shows error 524 | Model too slow: switch to a smaller model. `docker compose logs ollama`. |
| Build killed or very slow | Out of memory: check the swap file is on (`swapon --show`), keep `COMPOSE_PARALLEL_LIMIT=1`. |
