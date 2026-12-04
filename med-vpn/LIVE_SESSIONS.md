# MED VPN · Live sessions and multiple-node observation

## What is shown
/admin → VPN-сессии: mapped Telegram users, active Hysteria sessions, unmapped account count,
per-node API state, timestamps, pagination and explicit partial/unknown states.
A user card has its own live-session check. Servers screen lists configured endpoints and API health.
GET /online only, no /traffic, /kick, /dump/streams, visited domains or content.
Sessions are client instances, not physical devices or proof that a website works.
Snapshots are fetched on demand in parallel, not persisted. No cached offline decisions.

## Enable on the existing VPS
After updating the VPN branch and restarting the bot, run its existing venv:
```bash
systemd-run --unit=med-vpn-enable-stats --collect /opt/vicegram-bot-src/med-vpn/bot/venv/bin/python /opt/vicegram-bot-src/med-vpn/server/enable_stats.py
```
The transient systemd task survives an SSH disconnection. Read its result with\n`journalctl -u med-vpn-enable-stats -n 15 --no-pager` and look for API_READY.\nIt stops the bot if active, backs up current Hysteria YAML under /root/med-vpn-backups,
adds trafficStats with a generated secret and loopback listen 127.0.0.1:9999,
atomically writes it and restarts the existing active Hysteria unit.
It verifies authenticated /online before reporting API_READY. On failure it restores the YAML
and restarts Hysteria, and starts the bot again if it was previously active.
A restart interrupts existing VPN sessions. Passwords/certificates/auth settings are not changed.
The bot reads the local API secret from its existing Hysteria config in memory; no token is
printed or sent to Telegram. Existing valid loopback API is reused without a restart.
Config ownership/mode are preserved; backups are 0600. The config must be a regular file.
Coordinate with other config writers: the helper stops med-vpn-bot, not unrelated administrators.
Existing externally exposed or unsecured Stats API requires deliberate manual configuration.

## Several nodes
Set MED_VPN_NODES_FILE in the bot .env to a root-managed JSON file, e.g.
/etc/med-vpn/nodes.json. Restart med-vpn-bot after changes.
```json
[
 {"id":"primary","label":"Amsterdam · 1","endpoint":"87.199.204.114:443","local":true},
 {"id":"de-1","label":"Germany · 1","endpoint":"de.example:443","stats_url":"https://stats-de.example","secret_env":"MED_VPN_STATS_DE_SECRET"}
]
```
The referenced env variable holds that remote server's Stats API secret. Never put it in JSON/chat.
For remote APIs, HTTPS with certificate validation is required; alternatively use an SSH tunnel
to a loopback origin. HTTP is allowed only for literal loopback addresses.
No redirects, URL credentials, query strings, paths or proxy environment variables are used.
Maximum 32 nodes; one local primary is required so the current server cannot be silently omitted.
The registry is for observation: it does not provision servers, distribute keys, move users or
make per-node revocation promises. VPN URIs and auth management still use the primary server.
A remote username must correspond to clients.username to map it to a Telegram account.
Any registered server that cannot be queried makes a negative user-session result UNKNOWN.
Adding a remote node without its API still shows it with API not configured.

## Validation
Offline + local HTTP integration tests in CI. Actual production Hysteria API and Telegram
must be checked after enabling on the VPS. Do not equate public endpoint TCP availability
or admin bot activity with a VPN handshake.
Official schema: https://v2.hysteria.network/docs/advanced/Traffic-Stats-API/
