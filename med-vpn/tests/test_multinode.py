import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote
os.environ.setdefault("BOT_TOKEN", "123456:OFFLINE_TEST_ONLY")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT", "127.0.0.1:443")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import db
import edge_snapshot as edge
import edge_agent
import multinode
import apply_snapshot
from aiohttp.test_utils import TestClient, TestServer

PASSWORD = "offline-test-password-32-characters"
TOKEN = "A" * 43
NODE = {"host": "31.77.128.106", "obfs_password": "offline-test-obfuscation"}
def uri(user="tg1", password=PASSWORD):
    return "hysteria2://" + quote(user) + ":" + quote(password) + "@192.0.2.1:443/?sni=nl.example.com#old"

def sample(issued=1000, expiry=1200):
    return {"version": 1, "issued_at": issued, "support": "medvpn_support",
            "users": [{"username": "tg1", "password": PASSWORD, "token": TOKEN,
                       "expires": expiry, "primary_uri": uri()}]}

class StoreFixture:
    def setup_store(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "snapshot.json"
        self.owner_path = Path(self.temp.name) / "owners.json"
        self.path.write_text(json.dumps(sample(expiry=1600)))
        self.owner_path.write_text("{}")
        self.now = 1010
        self.store = edge.Store(self.path, self.owner_path, NODE, lambda: self.now)
    def cleanup_store(self):
        self.temp.cleanup()

class StoreTests(StoreFixture, unittest.TestCase):
    def setUp(self): self.setup_store()
    def tearDown(self): self.cleanup_store()
    def test_two_servers_and_actual_expiry(self):
        body = self.store.render(TOKEN)
        self.assertEqual(sum(l.startswith("hysteria2://") for l in body.splitlines()), 2)
        self.assertIn("31.77.128.106:8443", body)
        self.assertIn("expire=1600", body)
        self.assertIn("MED", __import__("base64").b64decode(body.splitlines()[0].split("base64:")[1]).decode())
        self.assertNotIn("insecure", body)
    def test_correct_wrong_and_unicode_passwords(self):
        self.assertEqual(self.store.authenticate("tg1:" + PASSWORD), edge.connection_id("tg1", PASSWORD))
        self.assertIsNone(self.store.authenticate("tg1:wrong"))
        self.assertIsNone(self.store.authenticate("tg1:пароль"))
    def test_snapshot_lease_expires_even_if_subscription_is_still_paid(self):
        self.now = 1300
        self.assertIsNone(self.store.render(TOKEN))
        self.assertIsNone(self.store.authenticate("tg1:" + PASSWORD))
    def test_expired_unknown_and_invalid_tokens(self):
        self.now = 1601
        self.assertIsNone(self.store.render(TOKEN))
        self.assertIsNone(self.store.render("B" * 43))
        self.assertIsNone(self.store.render("../" + TOKEN))
    def test_removal_revokes_both_feed_and_auth(self):
        identity = self.store.authenticate("tg1:" + PASSWORD)
        self.assertTrue(self.store.authorized(identity))
        value = sample(issued=1010)
        value["users"] = []
        self.path.write_text(json.dumps(value))
        self.assertFalse(self.store.authorized(identity))
        self.assertIsNone(self.store.render(TOKEN))
    def test_invalid_missing_or_corrupt_snapshot_fails_closed(self):
        for body in ("not json", json.dumps(sample(issued=float("nan")))):
            self.path.write_text(body)
            self.assertIsNone(self.store.render(TOKEN))
        self.path.unlink()
        self.assertIsNone(self.store.authenticate("tg1:" + PASSWORD))
    def test_owner_access_independent_of_control_lease_but_expires(self):
        self.owner_path.write_text(json.dumps({"owner-fi-offline": {"password": PASSWORD, "expires": 2000}}))
        self.now = 1800
        self.assertEqual(self.store.authenticate("owner-fi-offline:" + PASSWORD), edge.connection_id("owner-fi-offline", PASSWORD))
        self.now = 2000
        self.assertFalse(self.store.authorized("owner-fi-offline"))
    def test_future_snapshot_is_not_accepted_by_reader(self):
        self.now = 989
        self.assertIsNone(self.store.render(TOKEN))

class ValidationTests(unittest.TestCase):
    def test_bad_rows_do_not_enter_state(self):
        for field, value in (("primary_uri", uri("tg2")), ("primary_uri", uri() + "\n#bad"),
                             ("primary_uri", uri().replace("sni=", "insecure=1&sni=")),
                             ("password", "short"), ("expires", float("inf")), ("token", "bad")):
            data = sample()
            data["users"][0][field] = value
            with self.assertRaises((ValueError, TypeError)):
                edge.validate(data)
        data = sample(); data["users"].append(dict(data["users"][0]))
        with self.assertRaises(ValueError): edge.validate(data)
    def test_writer_rejects_stale_future_and_out_of_order_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "state.json"
            cfg = {"snapshot": str(p), "gid": os.getgid()}
            def write(path, raw, gid): Path(path).write_bytes(raw)
            with patch.object(apply_snapshot, "atomic_write", side_effect=write):
                apply_snapshot.apply(cfg, json.dumps(sample()).encode(), now=1000)
                for stamp in (900, 1020, 999):
                    with self.assertRaises(ValueError):
                        apply_snapshot.apply(cfg, json.dumps(sample(issued=stamp)).encode(), now=1000)
                self.assertEqual(json.loads(p.read_bytes())["issued_at"], 1000)
    def test_oversized_snapshot_rejected_before_decode(self):
        with self.assertRaises(ValueError): edge.decode(b" " * (edge.MAX_BYTES + 1))

class HttpTests(StoreFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.setup_store()
        public, local = edge_agent.apps(self.store)
        self.public = TestClient(TestServer(public)); await self.public.start_server()
        self.local = TestClient(TestServer(local)); await self.local.start_server()
    async def asyncTearDown(self):
        await self.public.close(); await self.local.close(); self.cleanup_store()
    async def test_feed_and_auth_do_not_share_public_routes(self):
        r = await self.public.get("/s/" + TOKEN)
        self.assertEqual(r.status, 200); self.assertIn("no-store", r.headers["Cache-Control"])
        self.assertEqual((await self.public.post("/auth", json={"auth": "tg1:" + PASSWORD})).status, 404)
        r = await self.local.post("/auth", json={"auth": "tg1:" + PASSWORD})
        self.assertEqual(await r.json(), {"ok": True, "id": edge.connection_id("tg1", PASSWORD)})
        r = await self.local.post("/auth", json={"auth": "tg1:wrong"})
        self.assertEqual(await r.json(), {"ok": False, "id": ""})
    async def test_unknown_stale_and_errors_never_return_credentials(self):
        self.now = 1400
        r = await self.public.get("/s/" + TOKEN)
        self.assertEqual(r.status, 404); self.assertNotIn(PASSWORD, await r.text())
        with patch.object(self.store, "render", side_effect=RuntimeError(PASSWORD)):
            r = await self.public.get("/s/" + TOKEN)
            self.assertEqual(r.status, 503)
            self.assertNotIn(PASSWORD, await r.text())

class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = patch.object(db, "settings", SimpleNamespace(db_path=str(Path(self.temp.name) / "db"), referral_commission_rate=.1))
        self.settings.start(); db.init_db()
        self.ms = patch.object(multinode, "settings", SimpleNamespace(db_path=db.settings.db_path, support_username="medvpn_support")); self.ms.start()
        self.uri = patch.object(multinode.hysteria_backend, "build_hysteria_uri", side_effect=lambda u,p,l: uri(u,p)); self.uri.start()
    def tearDown(self):
        self.uri.stop(); self.ms.stop(); self.settings.stop(); self.temp.cleanup()
    def test_only_paid_active_clients_published_and_token_survives_renewal(self):
        db.create_client(1, None, "tg1", PASSWORD); db.apply_subscription(1, 1, 149, "RUB")
        db.create_client(2, None, "tg2", PASSWORD)
        first = json.loads(multinode.snapshot())
        self.assertEqual([u["username"] for u in first["users"]], ["tg1"])
        db.apply_subscription(1, 1, 149, "RUB")
        self.assertEqual(json.loads(multinode.snapshot())["users"][0]["token"], first["users"][0]["token"])
        db.revoke_client(1)
        self.assertEqual(json.loads(multinode.snapshot())["users"], [])

class SessionRevocationTests(StoreFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.setup_store()
    async def asyncTearDown(self):
        self.cleanup_store()
    async def test_only_unauthorized_sessions_are_kicked_and_stale_lease_is_enforced(self):
        from aiohttp import web, ClientSession, ClientTimeout
        seen = []
        self.owner_path.write_text(json.dumps({"owner-fi-offline": {"password": PASSWORD, "expires": 2000}}))
        async def online(request):
            self.assertEqual(request.headers["Authorization"], "offline-stats-secret")
            return web.json_response({edge.connection_id("tg1", PASSWORD): 1, "revoked": 1, edge.connection_id("owner-fi-offline", PASSWORD): 1})
        async def kick(request):
            seen.append(await request.json())
            return web.Response()
        app = web.Application()
        app.router.add_get("/online", online); app.router.add_post("/kick", kick)
        server = TestServer(app); await server.start_server()
        try:
            cfg = {"stats_url": str(server.make_url("/")).rstrip("/"), "stats_secret": "offline-stats-secret"}
            async with ClientSession(timeout=ClientTimeout(total=2)) as session:
                self.assertEqual(await edge_agent.sweep(self.store, session, cfg), 1)
                self.assertEqual(seen[-1], ["revoked"])
                self.now = 1400
                self.assertEqual(await edge_agent.sweep(self.store, session, cfg), 2)
                self.assertCountEqual(seen[-1], [edge.connection_id("tg1", PASSWORD), "revoked"])
        finally:
            await server.close()

class MigrationTests(unittest.TestCase):
    def test_owner_credentials_and_expiry_are_preserved(self):
        from install_edge_agent import migrate_owners
        owners = migrate_owners({"auth": {"type": "userpass", "userpass": {
            "_placeholder": "placeholder", "owner-fi-offline": PASSWORD}}}, {"owner-fi-offline": 2000})
        self.assertEqual(owners, {"owner-fi-offline": {"password": PASSWORD, "expires": 2000}})
    def test_unknown_static_accounts_are_not_silently_removed(self):
        from install_edge_agent import migrate_owners
        with self.assertRaises(ValueError):
            migrate_owners({"auth": {"type": "userpass", "userpass": {"tg1": PASSWORD}}}, {})

class DirectoryPermissionsTests(unittest.TestCase):
    def test_service_can_traverse_config_directory_under_root_umask(self):
        from install_edge_agent import prepare_directory
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config"
            old = os.umask(0o077)
            try:
                with patch("install_edge_agent.os.chown"):
                    prepare_directory(p, os.getgid())
            finally:
                os.umask(old)
            self.assertEqual(p.stat().st_mode & 0o777, 0o750)

class CredentialGenerationTests(StoreFixture, unittest.TestCase):
    def setUp(self): self.setup_store()
    def tearDown(self): self.cleanup_store()
    def test_reissued_credential_gets_a_different_session_identity(self):
        old = self.store.authenticate("tg1:" + PASSWORD)
        data = sample(expiry=1600)
        password = "replacement-" + PASSWORD
        data["users"][0]["password"] = password
        data["users"][0]["primary_uri"] = uri(password=password)
        self.path.write_text(json.dumps(data))
        new = self.store.authenticate("tg1:" + password)
        self.assertIsNotNone(new); self.assertNotEqual(old, new)
        self.assertFalse(self.store.authorized(old))
        self.assertTrue(self.store.authorized(new))
    def test_renewal_preserves_the_session_identity(self):
        old = self.store.authenticate("tg1:" + PASSWORD)
        self.path.write_text(json.dumps(sample(issued=1010, expiry=1800)))
        self.assertEqual(self.store.authenticate("tg1:" + PASSWORD), old)

class RevocationWatchdogTests(StoreFixture, unittest.TestCase):
    def setUp(self): self.setup_store()
    def tearDown(self): self.cleanup_store()
    def test_paid_active_sessions_do_not_restart_transport(self):
        from revoke_watchdog import enforce
        restart = unittest.mock.Mock()
        identity = self.store.authenticate("tg1:" + PASSWORD)
        self.assertFalse(enforce(self.store, {identity: 2}, restart))
        restart.assert_not_called()
    def test_revoked_idle_session_forces_transport_closure(self):
        from revoke_watchdog import enforce
        restart = unittest.mock.Mock()
        identity = self.store.authenticate("tg1:" + PASSWORD)
        data = sample(); data["users"] = []
        self.path.write_text(json.dumps(data))
        self.assertTrue(enforce(self.store, {identity: 1}, restart))
        restart.assert_called_once()
    def test_owner_session_survives_control_lease_expiry(self):
        from revoke_watchdog import enforce
        self.owner_path.write_text(json.dumps({"owner-fi-offline": {"password": PASSWORD, "expires": 2000}}))
        self.now = 1800
        identity = self.store.authenticate("owner-fi-offline:" + PASSWORD)
        restart = unittest.mock.Mock()
        self.assertFalse(enforce(self.store, {identity: 1, "disconnected": 0}, restart))
        restart.assert_not_called()


class PublisherReuseTests(unittest.TestCase):
    def test_only_acknowledged_unchanged_state_can_skip_ssh(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "key"
            key.touch(mode=0o600)
            state = {"issued_at": 1000, "users": [{"expires": 2000}]}
            settings = SimpleNamespace(db_path=str(Path(folder) / "db"))
            accepted = SimpleNamespace(returncode=0, stdout=b"SNAPSHOT_OK")
            failed = SimpleNamespace(returncode=255, stdout=b"")
            with patch.dict(os.environ, {"MED_VPN_EDGE_SSH_KEY": str(key)}), \
                 patch.object(multinode, "settings", settings), \
                 patch.object(multinode, "_last_ack", None), \
                 patch.object(multinode, "snapshot", side_effect=lambda: json.dumps(state).encode()), \
                 patch.object(multinode.subprocess, "run", return_value=accepted) as ssh:
                multinode.sync_once()
                state["issued_at"] += 1
                multinode.ensure_synced()
                self.assertEqual(ssh.call_count, 1)

                state["users"][0]["expires"] += 1
                ssh.return_value = failed
                with self.assertRaises(multinode.SyncError):
                    multinode.ensure_synced()

                state["users"][0]["expires"] -= 1
                ssh.return_value = accepted
                multinode.ensure_synced()
                self.assertEqual(ssh.call_count, 3)
                multinode.sync_once()
                self.assertEqual(ssh.call_count, 4)
