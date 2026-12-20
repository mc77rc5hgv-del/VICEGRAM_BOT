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
