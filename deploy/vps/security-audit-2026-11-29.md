# PixelBro security audit and pentest (2026-11-29)

**Scope:** the brain on the VPS (155.133.199.47, pixelbro.duckdns.org), its OS and network, the web app and API, the
phone apps' web bundle, the Mac node's Host link, the Legion/Mac helper links, and update signing.

**Method:**
- Code review of the server, focused on sign-in, sessions, permissions, uploads, outbound fetches and the WebSocket hub.
- A read-only review of the VPS configuration over SSH.
- External scans of the live server: all 65,535 TCP ports on IPv4 and IPv6, a TLS and SSH survey, and about 60
  unauthenticated HTTP probes.
- Attacks with test accounts against a local copy of the server on a throwaway database, so no real data could be
  harmed.
- After the fixes were deployed, the same checks were rerun against the live server.

## Summary

The setup is in good shape. There are no signs of intrusion: every SSH login came from your home address, and the
only password logins were on 18 Nov, before key-only SSH was switched on. From the internet, an attacker who isn't
paired gets nothing: no data, no static files, no Host powers. Forged headers, cookie copying, cross-site requests and
path tricks all failed.

Two real vulnerabilities and several small issues were found. All of the code fixes are deployed and published. The
OS-level items are in a script for you to run.

| # | Severity | Finding | Status |
|---|----------|---------|--------|
| 1 | Medium | Any paired device, one-time guests included, could permanently wipe or take over a shared chat it didn't create | Fixed, live; phone update 3.2.1 |
| 2 | Medium | Anyone on the internet could knock every phone offline with ~260 slow, half-sent connections | Fixed, live |
| 3 | Low | A household phone landing on a blocked address (new network, home IP change) stayed locked out until the block expired | Fixed, live |
| 4 | Low | Unpaired visitors could fill the Host's security alerts with refused cross-site WebSocket attempts | Fixed, live |
| 5 | Low | Small information leaks to unpaired visitors (IP echo, list of Host-only endpoints, server start time, `ws://` allowed on HTTPS) | Fixed, live |
| 6 | Low | SSH still offers older algorithms; banned attackers return every hour | Script ready: `harden_vps_2.sh` |
| 7 | Low | The tailnet is flat: every Tailscale device (the Legion, the iPhone, the other Mac) can reach every VPS port, including remote desktop as root with a password | Recommendation (Tailscale admin console) |
| 8 | Info | All signing keys and their passphrases live on the VPS, so a VPS breach could push code to the phones and the Legion | Your earlier decision; options below |
| 9 | Info | The "how they joke" note shown to the model in shared chats is learned from all of a person's chats | Note only |

## Findings

### 1. Shared chats could be wiped or taken over by any paired device (Medium, fixed)

Anyone with a paired device, including someone who paired with a one-time guest code, could:
- make someone else's shared chat private, which deletes its whole history on the spot and moves it to them;
- lock someone else's shared chat, which hides it from the person who made it;
- clear all messages in someone else's shared chat.

**How it was verified:** on the local copy, a guest device wiped and took over a test user's shared chat. Another
device cleared one and hijacked a third. The main chat was already protected. Recovery would only have been possible
from the daily database backup.

**Fix:** locking, making private and clearing are now limited to the chat's owner or the Host. Everyone can still
rename a shared chat. Older apps that send unchanged lock settings with a rename keep working. Phone update 3.2.1 and
the web app hide those controls from non-owners and say why.

### 2. Slow-connection denial of service (Medium, fixed)

The server software (uvicorn) never times out a request whose headers arrive slowly. Each listener also refuses
everyone (503) once 256 connections are open. About 260 half-sent requests from one machine took the app offline for
every phone. The security sentinel never saw it, because nothing reached the app.

This was tested on the local copy only, never against the live server.

**Fix:** `backend/conn_guard.py` adds two rules to every internet-facing listener:
- a request's headers must arrive within 20 seconds;
- one address may hold at most 24 connections at once. Household, private and Tailscale addresses may hold 160,
  since all phones at home share one address.

An address that keeps hitting the limit is reported to the sentinel. Uploads, normal browsing and WebSockets are
unaffected. This was tested on the VPS's own setup (httptools, uvloop, TLS). Live, slow requests are now closed after
about 20 seconds. The connection counts appear in the Host's sentinel status.

### 3. Household phone locked out by a sentinel block (Low, fixed)

The block check runs before sign-in. A paired phone that moved to a blocked address therefore never got far enough to
make that address count as the household's: for example, a mobile network address shared with a scanner, or the home
IP changing. Newly paired addresses could also be blocked for up to a minute.

**Fix:** a blocked address that presents a real paired-device cookie is let in and unblocked. A made-up cookie is
still refused. Pairing refreshes the household list immediately.

### 4. Alert flooding (Low, fixed)

Any visitor could trigger a "web page tried to open a live connection" alert on the Host's screens, as often as they
liked. Now only attempts that ride a household browser's cookie raise an alert, the same rule as for normal requests.

### 5. Small leaks to unpaired visitors (Low, fixed)

Before the fix:
- Host-only endpoints answered "Restricted to Host… (Your IP: …)" with a 403, which also revealed which endpoints
  exist.
- Every response carried the server's start time.
- The content security policy allowed plain `ws://` on the HTTPS site.

Now unpaired callers get the same 401 as everywhere else, the start time goes only to paired devices, and HTTPS pages
allow only `wss://`.

### 6. SSH extras (Low, script ready)

SSH accepts keys only, which is the important part. It still offers older algorithms (hmac-sha1, umac-64, nistp key
exchanges). The same few attackers return as soon as their one-hour fail2ban ban ends: about 150–200 failed attempts
a day.

`deploy/vps/harden_vps_2.sh` sets escalating bans (up to a week) and a recidive jail, keeps only modern SSH
algorithms, and turns off ICMP redirects. It was validated on a copy of the server's config and not applied. Your
Mac's SSH client still matches the new set.

Optionally, `--ssh-tailnet-only` closes SSH to the internet entirely. Read the note in the script first.

### 7. Flat tailnet (Low, recommendation)

The firewall allows anything arriving over Tailscale. If the Windows gaming laptop or a phone on the tailnet were
compromised, it could reach the VPS's remote desktop, which accepts root with a password and has no lockout.

The app's own Host link is safe: it needs a per-request signature from the Mac node.

**Suggested Tailscale ACL (admin console):** only the Mac(s) may reach the VPS on 22, 3389 and 6969. The VPS may reach
the Mac node on 6972 and the Legion on 6971. Also consider a non-root desktop user for remote desktop.

### 8. Signing keys on the VPS (Info)

You chose server-side signing on 19 Nov. The consequence is that anyone who fully compromises the VPS could sign
phone-bundle and Legion updates. Android still asks before installing an APK update.

Mitigations already in place:
- the app runs as its own user inside a tight systemd sandbox;
- the keys are readable by that user only;
- deploying needs the Host.

If you ever want more, an offline release key used only from the Mac is the standard next step.

### 9. Shared-chat persona note (Info)

When others speak in a shared chat, the model sees each speaker's "how they joke" note. That note is learned from all
of the person's chats. Each person can review it on their dossier's public-view page.

## What held up (tested, no issues)

- **Unpaired access:** every API route has a permission check, and 28 cross-user attacks were blocked. Those included
  reading or posting in locked chats, reading or adding someone's facts, editing profiles, granting yourself admin or
  OP mode, viewing the pairing code, restarting the server, deploying app packages, changing the sentinel, and
  reading or deleting someone's uploads and personal tasks.
- **Cookie theft:** cookies rotate every 10 minutes. A copied cookie used after rotation revokes the device, and a
  cookie replayed from another device type is refused. Key-bound logins can't be renewed without the device key.
- **Pairing:** 8-character codes from a 62-symbol alphabet, valid for 90 seconds, stored hashed with scrypt. Limits of
  5 attempts a minute per address and 20 overall, plus lockouts; both limits were tested.
- **Host trust:** spoofed `X-Forwarded-For` / `X-Real-IP` headers, a forged host-link header and `Host: localhost` from
  the internet all fail. A request by bare IP gets a 421. The Mac's proxy refuses DNS-rebinding and cross-site
  WebSockets.
- **Cross-site requests:** refused (including `Origin: null`). Cookies are HttpOnly, SameSite=Strict and Secure.
- **Content security policy:** nonce-based scripts. Uploaded HTML is served as plain text, SVG uploads are refused,
  and chat text is escaped in both apps.
- **Outbound requests:** the web reader connects only to public addresses, checks the address actually connected to
  and every redirect, and allows only ports 80/443. Settings can't point the model host anywhere else.
- **Sentinel:** blocks exploit probes, scanner tools, text aimed at its own model and request floods, and never blocks
  household addresses.
- **TLS:** only TLS 1.2 and 1.3, with AEAD ciphers and post-quantum key exchange on TLS 1.3 (grade A). The Let's
  Encrypt certificate is valid until 30 Jan 2027.
- **OS:** fully patched, no reboot pending, unattended upgrades on. The firewall exposes only 22, 80, 443 and 6969.
  Secrets are readable by the app user only, and there are no odd cron jobs, SUID files or accounts.
- **Helper links:** the Mac node refuses connections without the brain's client certificate, and even with it,
  without the pairing code. The Mac's local Host proxy isn't reachable from the tailnet. The pinned update keys
  match.

## Notes

- Rollback copies of the replaced server files are in `/root/rollback-20261129-225415` on the VPS.
- The live security log has a few "cross-origin blocked" and "unauthorized WebSocket" entries from this test, all
  from your home address. They are expected. No security alerts or push notifications were sent.
- An `nmap` scan started at 12:48 on the Mac (`/tmp/pb_fullport.txt`) is still sitting idle. It isn't from this
  audit's run and can be stopped.
