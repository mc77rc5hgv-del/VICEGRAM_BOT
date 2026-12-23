"""Finland read-only HTTPS subscription + loopback Hysteria auth and session expiry."""
import asyncio
import json
import logging
import os
import ssl
from pathlib import Path
from aiohttp import web, ClientSession, ClientTimeout
from edge_snapshot import Store

HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache",
           "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}

def response(body="Not found", status=404):
    return web.Response(text=body, status=status, headers=HEADERS, content_type="text/plain", charset="utf-8")

@web.middleware
async def errors(request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        return response()
    except Exception:
        # Never log bearer URLs, credentials, request bodies or raw exceptions.
        logging.getLogger(__name__).error("Edge request failed")
        return response("Service unavailable", 503)

def apps(store):
    async def feed(request):
        body = store.render(request.match_info["token"])
        return response(body, 200) if body is not None else response()
    async def auth(request):
        try:
            value = await asyncio.wait_for(request.json(), 3)
            identity = store.authenticate(value.get("auth")) if isinstance(value, dict) else None
        except (ValueError, asyncio.TimeoutError):
            identity = None
        return web.json_response({"ok": identity is not None, "id": identity or ""})
    public = web.Application(middlewares=[errors], client_max_size=1024)
    public.router.add_get("/s/{token}", feed)
    local = web.Application(middlewares=[errors], client_max_size=4096)
    local.router.add_post("/auth", auth)
    return public, local

async def sweep(store, session, config):
    headers = {"Authorization": config["stats_secret"]}
    async with session.get(config["stats_url"] + "/online", headers=headers) as r:
        if r.status != 200:
            raise RuntimeError("Stats unavailable")
        raw = await r.content.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Oversized online list")
        online = json.loads(raw)
    if not isinstance(online, dict):
        raise ValueError("Invalid online list")
    expired = [u for u in online if isinstance(u, str) and not store.authorized(u)]
    if expired:
        async with session.post(config["stats_url"] + "/kick", headers=headers, json=expired) as r:
            if r.status not in (200, 204):
                raise RuntimeError("Kick failed")
    return len(expired)

async def maintenance(store, config, context):
    stamp = None
    async with ClientSession(timeout=ClientTimeout(total=3), trust_env=False) as session:
        while True:
            try:
                current = (os.stat(config["cert"]).st_mtime_ns, os.stat(config["key"]).st_mtime_ns)
                if current != stamp:
                    context.load_cert_chain(config["cert"], config["key"])
                    stamp = current
                await sweep(store, session, config)
            except Exception:
                logging.getLogger(__name__).error("Edge maintenance will retry")
            await asyncio.sleep(10)

async def main():
    config = json.loads(Path(os.environ.get("MED_VPN_EDGE_CONFIG", "/etc/med-vpn/edge.json")).read_text())
    store = Store(config["snapshot"], config["owners"], config)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(config["cert"], config["key"])
    public, local = apps(store)
    runners = [web.AppRunner(a, access_log=None, keepalive_timeout=5) for a in (public, local)]
    for runner in runners:
        await runner.setup()
    try:
        await web.TCPSite(runners[1], "127.0.0.1", 8788).start()
        await web.TCPSite(runners[0], "0.0.0.0", 443, ssl_context=context).start()
        await maintenance(store, config, context)
    finally:
        for runner in runners:
            await runner.cleanup()

if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
