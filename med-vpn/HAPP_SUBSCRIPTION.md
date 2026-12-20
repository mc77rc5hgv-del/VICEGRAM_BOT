# MED VPN branded Happ subscription

Happ profile MED VPN, node titles such as Netherlands/Amsterdam and Finland/Helsinki,
actual subscription expiry, support link and one-hour update hint.
Metadata format: https://github.com/Flyfrog-LLC/Happ-docs/blob/main/dev-docs/meta-info.md
No invented traffic quotas or usage totals. No ProviderID/HWID tracking is added.

## Deployment prerequisites
An HTTPS domain pointing to the existing bot VPS, a valid certificate and reverse proxy.
The feed service binds 127.0.0.1:8765 only. Use server/med-vpn-subscriptions.service.
Apply additive DB migration via db.init_db before serving (service does this at startup).
Use the same bot .env and DB as the Telegram bot. Install the nginx example with actual
domain/certificate paths; validate nginx config before reloading. Disable URI access AND
error logging for /s/ because the path contains a bearer credential.
Do not place subscription URLs into analytics, screenshots or public logs.
No live DNS/TLS/domain is configured automatically by this release.

Set MED_VPN_SUBSCRIPTION_BASE_URL=https://sub.YOUR-DOMAIN in the bot .env only AFTER
the endpoint is deployed and verified. Restart bot to load it.
Without this variable, the existing paid direct-server link flow remains available;
its node name becomes Netherlands/Amsterdam.
When enabled, the final onboarding step sends one private HTTPS subscription URL and QR.

## Identity and revocation
Stable random 32-byte bearer token per Telegram user, stored in the same private SQLite
database that already contains VPN credentials. Protect DB/backups with owner-only access.
Every feed request rechecks actual paid active subscription. Unknown, unpaid, revoked or
expired access returns 404 with no credentials. Responses use Cache-Control: no-store.
On revoke, remove the token and additional routes in the same transaction; future purchase
does not revive the old URL. Existing imported VPN credentials remain subject to server-side
revocation, exactly as with direct links. Subscription revocation is not a remote tunnel kill.
The application does not log request URLs or exception contents.

## Second server
MED_VPN_SUBSCRIPTION_NODES_FILE is a root-managed JSON metadata allowlist:
```json
[{"id":"fi-hel-01","title":"🇫🇮 Финляндия · Хельсинки","enabled":true}]
```
The file contains no credentials. A node is included ONLY if its per-user provisioned URI
also exists in subscription_routes. Current primary URI is generated from the existing paid
client record and current pinned primary certificate. Additional URIs must include userpass
and pinSHA256 and must not contain insecure TLS flags or control characters.
Never populate subscription_routes until that node's provisioning AND paid expiry/revocation
are implemented and verified. There is intentionally no Telegram button or public API to
mark a node provisioned. This release does not provision Finland or distribute keys.
Finland IP, node access and full multi-node revocation path are still required.
Removing a node from the subscription does not invalidate a previously copied node URI.

## Validation
CI: stable token/renewal, revoke/recreate invalidation, metadata, disabled/unprovisioned
node exclusion, URI validation, HTTP status/cache policy and non-disclosing error responses.
Production Happ import and automatic refresh must be checked after DNS/TLS deployment.

## No-domain HTTPS option for the primary VPS
A domain purchase is optional. Publicly trusted IP certificates are available:
https://letsencrypt.org/2026/03/11/shorter-certs-certbot
These certificates last six days; deploy and test renewal before enabling the feed in the bot.
The primary feed should stay on 87.199.204.114 because its service reads the current bot DB.
31.77.128.106 is the new Finland VPN node, not a copy of the subscription database.

Deployment order (not performed automatically here):
1. Check TCP ports 80/443 availability and existing nginx sites. Hysteria UDP/443 can coexist
   with nginx TCP/443, but an existing TCP listener/site must not be overwritten.
2. Install nginx and a separate Certbot >=5.4 environment at /opt/med-vpn-acme.
   Do not replace the bot's Python environment. Install standard dependencies only after checking
   the actual Ubuntu version/package state.
3. Create /var/lib/med-vpn-acme-challenges and enable ONLY the HTTP server block from
   server/subscription-ip-nginx.conf.example. Make HTTP-01 challenges reachable from the internet.
4. Obtain the IP certificate with a current Certbot using:
   certonly --preferred-profile shortlived --webroot -w /var/lib/med-vpn-acme-challenges
   --ip-address 87.199.204.114 --cert-name med-vpn-subscription
   --config-dir /etc/med-vpn-acme --work-dir /var/lib/med-vpn-acme --logs-dir /var/log/med-vpn-acme
   Complete account registration with the operator's contact details.
   A staging rehearsal does not produce a trusted certificate; production import needs a
   production certificate and validation without disabling TLS checks.
5. Install med-vpn-subscriptions.service, then enable the TLS block only after the referenced
   certificate files exist. Validate nginx -t before reload.
6. Install med-vpn-reload-nginx as /usr/local/sbin/med-vpn-reload-nginx (root-owned, executable),
   and the renewal service/timer under /etc/systemd/system.
   Enable med-vpn-cert-renew.timer and verify its next run.
   Run certbot renew --dry-run with the same cert-name/config/work/log directories.
7. Verify HTTPS externally with OS certificate validation, response privacy headers and a paid
   test account; import the URL into actual Happ and verify profile title, expiry and refresh.
8. Only then set MED_VPN_SUBSCRIPTION_BASE_URL=https://87.199.204.114 and restart the bot.

Do not use a self-signed HTTPS feed certificate or client TLS bypass flags.
The existing pinned VPN certificate is independent and is not changed by feed TLS.
Do not enable a Finland route until that user's credentials and expiry/revocation on Finland work.
