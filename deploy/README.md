# Moving PixelBro's brain to a VPS

```
            internet (phones, browsers)
                      │  https://pixelbro.duckdns.org:6969
                      ▼
   ┌──────────────────────────────────┐
   │ VPS  "brain"  PIXELBRO_ROLE=brain│  web app, database, every chat, the orchestrator.
   │ /opt/pixelbro (systemd: pixelbro)│  Runs no models.
   └───────┬───────────────┬──────────┘
           │ Tailscale     │ Tailscale (WireGuard, only your machines)
           ▼               ▼
   ┌───────────────┐  ┌──────────────────┐
   │ Mac  "node"   │  │ Legion (worker)   │
   │ :6972 jobs    │  │ :6971, unchanged  │
   │ :6969 Host ↗  │  └──────────────────┘
   └───────────────┘
```

- **Mac node** (`backend/node_server.py`, launchd `com.pixelbro.node`). It does the model work: main chat
  and vision (Ollama), pictures, songs and video (LTX only runs on Apple chips). It speaks the same job API as the
  Legion worker. The brain pins the node's certificate at pairing, every request carries the pairing code, and once
  paired the node only accepts the brain's client certificate.
- **Your Mac's browser is still the Host.** `http://127.0.0.1:6969` on the Mac now goes to the node, which
  forwards each request to the brain over Tailscale and signs it with a secret they share (the "host link"). The
  brain grants Host rights only to signed requests that come from the Mac's Tailscale address. On the internet,
  nothing can become the Host.
- **Legion.** It keeps its pairing and its lock to the Mac's client certificate, which moves to the VPS. Only
  its address changes, to its Tailscale address.
- **Phones and the iPhone app** keep using `pixelbro.duckdns.org:6969`. Their pairings live in the database,
  which moves. The VPS gets the same kind of Let's Encrypt certificate, and the app checks the name, not a specific
  key, so nothing needs re-pairing.

## What I need from you

1. The VPS: its address and an SSH login (root or sudo). Ubuntu 24.04 or Debian 12. 2 vCPU and 2–4 GB RAM is
   plenty.
2. A Tailscale account. Install Tailscale on the **Mac** and the **Legion** and log in. The VPS joins during setup:
   it either prints a login link, or you give it an auth key.

## Steps

**1. Prepare the VPS** (once). Copy the `deploy/vps` folder over, then run the setup as root:
```bash
scp -r deploy/vps root@VPS:/root/pixelbro-setup
```
```bash
ssh root@VPS bash /root/pixelbro-setup/setup_vps.sh
```
This installs the system packages, Tailscale, a `pixelbro` user, Python 3.15, certbot, the systemd unit (not
started yet) and a firewall. The firewall opens only 22, 80, 443 and 6969 to the internet; Tailscale traffic is
allowed in.

**2. Copy code and media while PixelBro keeps running here.** You can repeat this as often as you like:
```bash
deploy/migrate_to_vps.sh root@VPS --sync-only
```

**3. The move.** It waits until nobody is mid-reply, no job is running, and no private chat was used in the last
15 minutes. Then it stops PixelBro on the Mac, copies the database and keys, starts the brain on the VPS and points
DuckDNS at the VPS:
```bash
deploy/migrate_to_vps.sh root@VPS
```
- It copies the update-signing keys (`ios_update.key`, `legion_update.key`), which are passphrase-encrypted. It
  does not copy the remembered passphrases (`*.pass`), so publishing updates from the VPS asks for the passphrase.
  Add `--with-remembered-passphrases` to copy them too; anyone who takes over the VPS could then sign updates.
- It never prints or reads the DuckDNS token; it just copies the file, owner-only.

**4. Turn the Mac into the node.** Do this right after step 3. Until then, a Mac reboot would start the old server
again.
```bash
deploy/mac/install_node.sh
```
This stops the Mac's server for good and keeps its launchd file as `.disabled` for rollback. It then starts the node
and prints a pairing code.

**5. Pair the brain with the Mac** (on the VPS):
```bash
ssh root@VPS 'cd /opt/pixelbro && sudo -u pixelbro .venv/bin/python -m backend.cluster pair <Mac Tailscale IP> <code>'
```
After this, `http://127.0.0.1:6969` on the Mac is the Host again, now served by the VPS. To check:
```bash
ssh root@VPS 'cd /opt/pixelbro && sudo -u pixelbro .venv/bin/python -m backend.cluster status'
```

**6. Point the brain at the Legion's Tailscale address.** First, on the Legion, allow the worker port from
Tailscale. Run this in PowerShell as Administrator; the worker's own rule only allows the home network:
```powershell
New-NetFirewallRule -DisplayName 'PixelBro Worker (Tailscale)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 6971 -RemoteAddress 100.64.0.0/10 -InterfaceAlias Tailscale -Profile Any
```
Then, on the VPS:
```bash
ssh root@VPS 'cd /opt/pixelbro && sudo -u pixelbro .venv/bin/python -m backend.cluster legion-address <Legion Tailscale IP>'
```

## Adding more devices (the Pixel Network)

The server holds all the orchestration. Every device is a tool it uses on its own, whichever are reachable:
- **Each job** goes to the best device that's online and able, preferring idle ones.
- **If the Mac is away,** chat answers on a PC's chat model, with a smaller model and context, and pictures and
  songs go to a PC. Video waits for a Mac, because it only runs on Apple chips.
- **If the Legion is away,** its jobs go to the Mac.

To add a device, open **Settings › Pixel Network** in the web app, as the Host.
- **A Windows PC with an NVIDIA GPU:** click *Download Windows installer*. Unzip it on the PC and double-click
  `Install PixelBro Worker`. When setup finishes, the PC joins by itself, using a one-time token inside the zip
  that is valid for 24 hours.
  - If you also paste a Tailscale auth key, the installer installs Tailscale and logs in by itself. Otherwise, log
    the PC into Tailscale when it asks.
  - The key goes into that download only; the server never stores it.
- **Another Mac** (with PixelBro's folder and `deploy/mac/install_node.sh` already run): click *Add a Mac* and run
  the command it shows.

A device can join only over Tailscale, through the server's Tailscale address; from the internet the join endpoint
answers 404. The server pairs with it the usual way: it pins the device's certificate after the device proves it knows
its own code. *Remove* drops a device; to come back, it needs a new installer or invite.

## Undo

```bash
deploy/mac/rollback_to_mac.sh root@VPS
```
This stops the brain on the VPS first, so the two never both update DuckDNS. It offers to copy the newer database
and media back, removes the node and starts the Mac's own server again.

## What works differently on the server

- **The studio's own programs** (games and animations PixelBro writes in his free time) only run inside the macOS
  sandbox, so the VPS refuses to run them. His pictures and songs still work, made on the Mac or the Legion.
- **Reading .doc and .rtf files** used macOS `textutil`, so the server can't read them. PDFs need the Swift tool
  the Mac has, so they are refused too. Plain text, HTML and images work.
- **Bonjour** (the iPhone app finding the Mac at home) is gone, because the app now always talks to the VPS.
- Models set to llama.cpp instead of Ollama aren't reachable from the brain. Every current model uses Ollama.
- **If the Mac is asleep or off**, chat, pictures, songs and video wait or fail with "the Mac isn't answering". The
  Legion still covers pictures, songs and the smaller chat specialists. Turn off the Mac's sleep (it was already set
  up as a server), or let the Legion take over chat when the Mac is away. That second option isn't built yet.

## Files

| Where | What |
|---|---|
| `backend/cluster.py` | brain mode, the link to the Mac node, the host link, `python -m backend.cluster` |
| `backend/node_server.py` | the Mac node (job API on :6972, Host proxy on 127.0.0.1:6969) |
| `start_node.sh` | what launchd runs on the Mac |
| `deploy/vps/` | `setup_vps.sh`, `pixelbro.service`, `requirements-brain.txt` |
| `deploy/migrate_to_vps.sh` | copy and cut over |
| `deploy/mac/` | `install_node.sh`, `rollback_to_mac.sh` |
