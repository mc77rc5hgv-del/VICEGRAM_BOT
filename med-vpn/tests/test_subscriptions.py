import asyncio
import base64
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
os.environ.setdefault("BOT_TOKEN","123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT","127.0.0.1:443")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bot"))
import db
import subscriptions as sub
import subscription_server as server
from aiohttp.test_utils import TestClient,TestServer
URI="hysteria2://user:test-only@127.0.0.1:443/?sni=example.com&pinSHA256="+("AB"*32)+"#old"

class DatabaseFixture:
    def setup_db(self):
        self.temp=tempfile.TemporaryDirectory()
        self.dbpatch=patch.object(db,"settings",SimpleNamespace(
            db_path=str(Path(self.temp.name)/"db"),referral_commission_rate=.1))
        self.dbpatch.start()
        self.env=patch.dict(os.environ,{"MED_VPN_SUBSCRIPTION_BASE_URL":"https://sub.example.com",
            "MED_VPN_SUBSCRIPTION_NODES_FILE":""})
        self.env.start()
        db.init_db()
        db.create_client(1,"test","user","test-only")
        db.apply_subscription(1,1,149,"RUB")
        self.uri=patch.object(sub.hysteria_backend,"build_hysteria_uri",return_value=URI); self.uri.start()
    def cleanup_db(self):
        self.uri.stop(); self.env.stop(); self.dbpatch.stop(); self.temp.cleanup()

class RenderTests(DatabaseFixture,unittest.TestCase):
    def setUp(self): self.setup_db()
    def tearDown(self): self.cleanup_db()

    def test_public_ca_route_preserves_sni_without_a_pin_or_tls_bypass(self):
        env = {"MED_VPN_HYSTERIA_TLS_MODE": "webpki"}
        route_settings = SimpleNamespace(hysteria_server_endpoint="127.0.0.1:443",
                                         hysteria_sni="vpn.example.com")
        with patch.dict(os.environ, env), patch.object(sub.hysteria_backend, "settings", route_settings):
            self.uri.stop()
            try:
                body = sub.render(db.get_paid_client(1))
                self.assertIn("sni=vpn.example.com", body)
                self.assertNotIn("pinSHA256", body)
                self.assertNotIn("insecure", body)
            finally:
                self.uri.start()
        with self.assertRaises(ValueError):
            sub.named_uri("hysteria2://u:p@vpn.example.com:443/?insecure=1", "test", require_pin=False)

    def test_title_expiry_support_and_stable_link(self):
        link=sub.personal_url(1)
        self.assertEqual(link,sub.personal_url(1))
        body=sub.render(db.get_paid_client(1))
        self.assertIn("#profile-title: base64:"+base64.b64encode(b"MED VPN").decode(),body)
        self.assertIn("#support-url: https://t.me/",body)
        expiry=int(datetime.fromisoformat(db.get_paid_client(1).expires_at).timestamp())
        self.assertIn("#subscription-userinfo: expire="+str(expiry),body)
        self.assertIn("%D0%9D",body)
        self.assertNotIn("upload=0",body)
        db.apply_subscription(1,1,149,"RUB")
        self.assertEqual(link,sub.personal_url(1))
    def test_unprovisioned_and_disabled_nodes_are_not_advertised(self):
        nodes=Path(self.temp.name)/"nodes.json"
        nodes.write_text(json.dumps([{"id":"fi-hel-01","title":"🇫🇮 Финляндия · Хельсинки","enabled":True}]))
        with patch.dict(os.environ,{"MED_VPN_SUBSCRIPTION_NODES_FILE":str(nodes)}):
            body=sub.render(db.get_paid_client(1))
            self.assertEqual(sum(l.startswith("hysteria2://") for l in body.splitlines()),1)
            with db._connect() as conn:
                conn.execute("INSERT INTO subscription_routes VALUES(?,?,?)",(1,"fi-hel-01",URI.replace("127.0.0.1","192.0.2.1")))
            body=sub.render(db.get_paid_client(1))
            self.assertEqual(sum(l.startswith("hysteria2://") for l in body.splitlines()),2)
            nodes.write_text(json.dumps([{"id":"fi-hel-01","title":"Finland","enabled":False}]))
            self.assertEqual(sum(l.startswith("hysteria2://") for l in sub.render(db.get_paid_client(1)).splitlines()),1)
    def test_revocation_removes_old_link_even_after_new_purchase(self):
        token=db.subscription_token(1)
        db.revoke_client(1)
        self.assertIsNone(db.subscription_owner(token))
        db.create_client(1,None,"user","test-only")
        db.apply_subscription(1,1,149,"RUB")
        self.assertNotEqual(token,db.subscription_token(1))
    def test_rejects_plain_http_and_unsafe_uris(self):
        for origin in ("http://sub.example.com","https://u:pass@example.com","https://example.com/path"):
            with patch.dict(os.environ,{"MED_VPN_SUBSCRIPTION_BASE_URL":origin}):
                with self.assertRaises(ValueError): sub.base_url()
        for uri in (URI+"\n#profile-title: injected",URI.replace("AB"*32,"00"),URI.replace("sni=","insecure=1&sni=")):
            with self.assertRaises(ValueError): sub.named_uri(uri,"Node")

class HttpTests(DatabaseFixture,unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.setup_db()
        self.client=TestClient(TestServer(server.app()))
        await self.client.start_server()
    async def asyncTearDown(self):
        await self.client.close(); self.cleanup_db()
    async def test_feed_and_cache_headers(self):
        token=db.subscription_token(1)
        response=await self.client.get("/s/"+token)
        self.assertEqual(response.status,200)
        self.assertEqual(response.headers["Cache-Control"],"no-store, private")
        self.assertIn("MED",base64.b64decode((await response.text()).splitlines()[0].split("base64:")[1]).decode())
    async def test_wrong_unpaid_expired_and_revoked_never_disclose_config(self):
        token=db.subscription_token(1)
        response=await self.client.get("/s/"+("A"*43))
        self.assertEqual(response.status,404)
        with db._connect() as conn:
            conn.execute("UPDATE clients SET expires_at=? WHERE telegram_id=1",
               ((datetime.now(timezone.utc)-timedelta(days=1)).isoformat(),))
        response=await self.client.get("/s/"+token)
        self.assertEqual(response.status,404); self.assertNotIn("test-only",await response.text())
        db.apply_subscription(1,1,149,"RUB")
        db.revoke_client(1)
        response=await self.client.get("/s/"+token)
        self.assertEqual(response.status,404)
    async def test_failures_do_not_echo_secret_urls_or_errors(self):
        token=db.subscription_token(1)
        with patch.object(server,"resolve",side_effect=RuntimeError("test-only-secret")):
            response=await self.client.get("/s/"+token)
        self.assertEqual(response.status,503)
        self.assertNotIn(token,await response.text())
