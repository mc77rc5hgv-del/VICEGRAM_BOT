# MED VPN bot reliability and operations update

User menu: one main connect button, green subscription action, account/referrals/help.
Routing and purchase history are inside the account. Dangerous confirmation is red.
Three connection actions are explained without claiming the device is online.

Admin: new dashboard, visitor/paid/expired/recent filters, paged safe account cards,
ID/@username search (/admin_find), event journal. Only ADMIN_IDS in private chats.
Visits mean Telegram messages or button clicks; simply opening a chat is not observable.
No message contents, passwords, configuration URLs or visited sites in activity tables.
Events are deleted after 90 days on the next recorded interaction; visitor summaries remain.
Old users have no fabricated last_seen. Product events include admins and are not VPN sessions.
Several-server observation and provisioning are not implemented in this update.

Payments: receipt persisted by telegram_payment_charge_id before activation;
purchase, expiry, referral commission and applied receipt committed together.
Concurrent grants serialize in SQLite; duplicate applied receipt cannot restore revoked access.
Manual grants still represent a newly confirmed purchase. Existing historical payments lack
charge IDs and cannot be deduplicated retroactively. Pending receipt count is shown to admin.
A crash between server provisioning and DB changes still needs reconciliation; admin can retry a saved pending payment through /admin_retry_payment ID without adding another purchase. Do not use /admin_grant to repair an already paid
receipt without reconciling its purchase and receipt, as that records another purchase.

Revocation: database is marked revoked only after the backend confirms restart.
Expiry rechecked under a shared lock, retries every minute after failure.
Free reset rechecks the current subscription and counts only confirmed revocations.
Hysteria user changes run outside the Telegram event loop and are serialized;
cancellation waits for the worker. systemctl calls have a 30-second timeout each.
The existing backend still restarts the server for auth changes and does not provide
cross-process transactions or crash-safe YAML updates.

Validation: existing bot/routing tests plus new atomic rollback, duplicate payment,
concurrent renewal, failed server revoke, renewal versus expiry, dashboard and private routing tests.
No real Telegram/Stars/Happ/VPS test was possible in the assistant environment.

Deploy on the existing VPS: back up the SQLite database using sqlite3.backup while
the bot is stopped, update the VPN branch with git pull --ff-only, install the bot
requirements using its venv, restart med-vpn-bot, check systemctl and /admin.
Do not rerun server/install.sh on the existing server: it is a fresh-server installer
and overwrites certificates/configuration. SQLite changes are additive.
