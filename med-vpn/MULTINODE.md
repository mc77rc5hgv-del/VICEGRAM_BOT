# One MED VPN subscription: Netherlands + Finland

The Telegram bot keeps the canonical paid account database on Netherlands.
It publishes a complete paid-only snapshot over a dedicated SSH key every 30 seconds
and before delivering a subscription link. Finland serves HTTPS /s/{token} and
authenticates Hysteria2/Salamander on UDP 8443 against the same snapshot.
Existing subscription tokens remain stable on renewal. Unpaid/revoked/expired rows
are excluded; old revoked tokens are not resurrected by later purchases.

## Security and availability
The SSH key is restricted to server/apply_snapshot.py, with PTY, forwarding and user
commands disabled. The write command validates identities, URI credentials, expiry,
size, clock and monotonic snapshot timestamp, then atomically replaces root-owned
state. It never echoes user secrets. There is no public write API.
Public HTTPS exposes only subscription reads; Hysteria auth is loopback-only.
No URL access logs, traffic contents, DNS history or client addresses are stored.

A snapshot is a 300-second lease. On control-plane failure, Finland access and feeds
fail closed after the lease. A local loop checks sessions every 10 seconds and calls
the authenticated loopback Hysteria kick API for unauthorized identities.
New authentication and feed reads stop after five minutes without a fresh snapshot.
The sweep queues kicks every 10 seconds. Hysteria 2 v2.14.1 enforces these kicks when
traffic is processed: an idle connection can remain in /online until traffic resumes.
Multiple existing client instances can require repeated kick cycles. Denied identities
cannot authenticate again. Stats failures are retried and logged and can delay closing
already-open sessions. Live verification must attempt data transfer after revocation,
not assume that an idle connection disappears from /online immediately.
Netherlands keeps its existing primary expiry/revocation mechanism.
The separate administrative owner profile has an explicit local expiry and does
not become a free Telegram entitlement.

Finland uses its publicly trusted IP certificate and standard TLS verification.
No insecure flags are added. Its renewable certificate is not pinned in client URIs,
so routine renewal does not invalidate imported profiles.
The Netherlands URI retains its current settings and certificate fingerprint.

## Deployment
Deploy identical reviewed source on both servers. Install aiohttp in the edge venv.
Use server/med-vpn-edge.service with root-owned /etc/med-vpn/edge.json:
host, obfs_password, snapshot, owners, gid, cert, key, stats_url, stats_secret.
The service reads state only; root owns directories and grants hysteria group read
access. Configure obfs Hysteria auth type http, URL http://127.0.0.1:8788/auth,
and trafficStats.listen 127.0.0.1:10000 with a dedicated random secret.
Migrate the administrative owner credential and expiry to the private owners file
before switching auth. Leave the existing Netherlands server untouched.

Install the fixed forced command /usr/local/sbin/med-vpn-apply-snapshot pointing to
server/apply_snapshot.py. Add its dedicated public key to Finland authorized_keys:
restrict,command="/usr/local/sbin/med-vpn-apply-snapshot" ssh-ed25519 ...
Keep the publishing private key only in the primary server's root SSH directory,
mode 0600. Pin Finland's host key using the already verified operator host key.

In the primary bot .env set:
MED_VPN_EDGE_SSH_KEY=/root/.ssh/medvpn_sync
MED_VPN_SUBSCRIPTION_BASE_URL=https://31.77.128.106

Back up the live primary SQLite using sqlite3.backup before deployment. Ensure a first
snapshot is acknowledged, then verify HTTPS with a paid test account and import into
Happ. Test renewal, two nodes, revoke, expired auth and existing-session kick.
Do not start a second Telegram poller on Finland or copy BOT_TOKEN to Finland.
The code defaults to the existing single-server flow when EDGE_SSH_KEY is absent.

The main bot cannot be deployed until its Netherlands SSH access is available.
Finland provisioning alone does not change the running Telegram bot.

Hysteria auth/session IDs include a credential generation suffix. Renewal preserves
that identity; reissued credentials get a new identity so a pending kick for the old
credential cannot disconnect its replacement. Stats consumers should group versioned
identities by the account prefix for user-facing counts.

## Conservative session-closure fallback
Install med-vpn-revoke-watchdog.service/timer after the agent. This root-only local
helper reads only the authenticated loopback /online API and the read-only access
snapshot. When an unauthorized active identity remains, it restarts the Finland
obfuscated transport. Idle revoked sessions are closed as well.
Authorized clients on that same Finland transport briefly reconnect on such a restart.
Routine snapshot refresh and paid renewal do not restart it. The public HTTPS/auth
service remains unprivileged; it receives no permission to restart services.
The fallback runs about every ten seconds after completion; stats failures are logged
and retried. Netherlands is not restarted by this watchdog.
