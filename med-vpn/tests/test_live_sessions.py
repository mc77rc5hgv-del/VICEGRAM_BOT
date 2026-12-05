import asyncio
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
os.environ.setdefault("BOT_TOKEN","123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT","127.0.0.1:443")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bot"))
import node_monitor as m
import network_views as views
import operations
import yaml

class ProfileTests(unittest.TestCase):
    def test_origins_and_payload_validation(self):
        for url in ("http://example.com","http://localhost:9999","https://u:pass@x","https://x/online","https://x/?clear=1"):
            with self.assertRaises(ValueError): m.validate_url(url)
        self.assertEqual(m.validate_url("http://127.0.0.1:9999/"),"http://127.0.0.1:9999")
        for payload in ([],{"u":True},{"u":-1},{"u":"1"}):
            with self.assertRaises(ValueError): m.parse_online(payload)
        self.assertEqual(m.parse_online({"u":0,"other":2}),{"other":2})

    def test_no_false_offline_and_no_sensitive_repr(self):
        node=m.Node("primary","Primary","127.0.0.1:443",local=True)
        good=m.Snapshot(node,"ok","2026-01-01T00:00:00+00:00",{"tg1":2})
        bad=m.Snapshot(node,"unavailable",good.observed_at)
        self.assertEqual(m.connection_status([good],"tg1")[:2],("online",2))
        self.assertEqual(m.connection_status([good],"tg2")[0],"offline")
        self.assertEqual(m.connection_status([good,bad],"tg2")[0],"unknown")
        self.assertEqual(m.connection_status([], "tg2")[0],"unknown")
        self.assertEqual(m.connection_status([good],None)[0],"no_identity")
        self.assertNotIn("tg1",repr(good))

    def test_registry_requires_primary_and_no_credentials_in_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"nodes.json"
            primary=dict(id="primary",label="NL",endpoint="example:443",local=True)
            remote=dict(id="de",label="DE",endpoint="de.example:443",
                        stats_url="https://stats.example",secret_env="MED_VPN_STATS_DE_SECRET")
            with patch.dict(os.environ,{"MED_VPN_NODES_FILE":str(path)}):
                path.write_text(json.dumps([primary,remote]))
                self.assertEqual(len(m.load_nodes()),2)
                for entries in ([remote],[primary,primary],[primary]*33,
                                [primary,dict(remote,stats_url="http://remote.example")]):
                    path.write_text(json.dumps(entries))
                    with self.assertRaises(ValueError): m.load_nodes()

    def test_local_secret_read_without_exposure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"hysteria.yaml"
            path.write_text(yaml.safe_dump({"trafficStats":{"listen":"127.0.0.1:9999","secret":"test-only"}}))
            with patch.object(m,"settings",SimpleNamespace(hysteria_config_path=str(path))):
                self.assertEqual(m.local_stats(),("http://127.0.0.1:9999","test-only"))
                path.write_text(yaml.safe_dump({"trafficStats":{"listen":"0.0.0.0:9999","secret":"test-only"}}))
                with self.assertRaises(ValueError): m.local_stats()

class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests=[]; self.status=200; self.body=b'{"tg1":2}'
        outer=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                outer.requests.append((self.path,self.headers.get("Authorization")))
                self.send_response(outer.status)
                if outer.status==302: self.send_header("Location","/should-not-follow")
                self.end_headers()
                try: self.wfile.write(outer.body)
                except (BrokenPipeError,ConnectionResetError): pass
        self.server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
        self.node=m.Node("test","Test","vpn:443",f"http://127.0.0.1:{self.server.server_port}","MED_VPN_STATS_TEST_SECRET")
        self.env=patch.dict(os.environ,{"MED_VPN_STATS_TEST_SECRET":"unit-test-only"}); self.env.start()
    async def asyncTearDown(self):
        self.env.stop()
        await asyncio.to_thread(self.server.shutdown)
        self.server.server_close(); self.thread.join()
    async def test_authenticated_read_only_snapshot(self):
        r=await m.read_node(self.node)
        self.assertEqual(r.state,"ok"); self.assertEqual(r.online,{"tg1":2})
        self.assertEqual(self.requests,[("/online","unit-test-only")])
    async def test_redirect_is_not_followed(self):
        self.status=302
        self.assertEqual((await m.read_node(self.node)).state,"unavailable")
        self.assertEqual(len(self.requests),1)
    async def test_bad_json_and_oversize_are_unknown(self):
        for body in (b'{"tg1":true}',b'not-json',b"x"*1048577):
            self.body=body
            self.assertEqual((await m.read_node(self.node)).state,"unavailable")
    async def test_missing_secret_does_not_send_request(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual((await m.read_node(self.node)).state,"missing_secret")
        self.assertEqual(self.requests,[])

class ViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_and_unconfigured_do_not_claim_no_users(self):
        node=m.Node("primary","<unsafe>","x:443",local=True)
        r=m.Snapshot(node,"unconfigured","2026-01-01T00:00:00+00:00")
        with patch.object(views,"read",AsyncMock(return_value=([r],None))),patch.object(views,"identities",return_value={}):
            text,_=await views.sessions()
        self.assertIn("Нет данных",text)
        self.assertIn("&lt;unsafe&gt;",text)
        self.assertNotIn("клиентов из БД 0",text)
    async def test_parallel_node_probes(self):
        nodes=[m.Node(str(i),"N","x") for i in range(3)]
        started=[]; ready=asyncio.Event()
        async def probe(node):
            started.append(node.id)
            if len(started)==3: ready.set()
            await ready.wait()
            return m.Snapshot(node,"ok","2026-01-01T00:00:00+00:00")
        with patch.object(m,"load_nodes",return_value=nodes),patch.object(m,"read_node",probe):
            results=await asyncio.wait_for(m.snapshots(),1)
        self.assertEqual(len(results),3)

spec=importlib.util.spec_from_file_location("enable_stats_test",
      Path(__file__).resolve().parents[1]/"server"/"enable_stats.py")
enable=importlib.util.module_from_spec(spec); spec.loader.exec_module(enable)

class SetupTests(unittest.TestCase):
    def test_preserves_auth_tls_and_reuses_secure_existing_api(self):
        original={"auth":{"type":"userpass","userpass":{"tg1":"test-only"}},
                  "tls":{"cert":"cert.pem","key":"key.pem"},"listen":":443"}
        changed=enable.updated_config(original)
        self.assertEqual(changed["auth"],original["auth"]); self.assertEqual(changed["tls"],original["tls"])
        self.assertNotIn("trafficStats",original)
        self.assertEqual(changed["trafficStats"]["listen"],"127.0.0.1:9999")
        self.assertEqual(enable.updated_config(changed),changed)
        with self.assertRaises(ValueError):
            enable.updated_config(dict(original,trafficStats={"listen":"0.0.0.0:9999","secret":"test"}))

    def test_failed_health_rolls_back_original_bytes_and_restarts_bot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"config.yaml"; original=b"listen: :443\nauth: {type: userpass, userpass: {tg1: test-only}}\n"
            path.write_bytes(original); calls=[]
            def command(*args): calls.append(args); return 0
            with patch.object(enable,"settings",SimpleNamespace(hysteria_config_path=str(path))), \
                 patch.object(enable,"BACKUP_DIR",Path(tmp)/"backups"),patch.object(enable.os,"geteuid",return_value=0), \
                 patch.object(enable.os,"chdir"),patch.object(enable,"command",side_effect=command), \
                 patch.object(enable,"ready",AsyncMock(return_value=False)),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError,"original configuration restored"): enable.main()
            self.assertEqual(path.read_bytes(),original)
            self.assertIn(("systemctl","start","med-vpn-bot"),calls)
            backups=list((Path(tmp)/"backups").iterdir()); self.assertEqual(len(backups),1)
            self.assertEqual(backups[0].stat().st_mode & 0o777,0o600)

class AuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_admin_callback_cannot_probe_nodes(self):
        callback=SimpleNamespace(from_user=SimpleNamespace(id=1),data="ops:network:0",answer=AsyncMock())
        with patch.object(operations,"settings",SimpleNamespace(admin_ids={99})), \
             patch.object(views,"sessions",AsyncMock()) as probe:
            await operations.callback(callback)
            probe.assert_not_awaited()
