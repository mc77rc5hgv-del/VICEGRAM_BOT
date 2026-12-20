"""Loopback HTTP service. Deploy behind HTTPS with request URI logging disabled."""
import asyncio
import logging
import re
from aiohttp import web
import db
import subscriptions

HEADERS={"Cache-Control":"no-store, private","Pragma":"no-cache",
         "X-Robots-Tag":"noindex, nofollow","Referrer-Policy":"no-referrer"}
def response(text,status=200):
    return web.Response(text=text,status=status,headers=HEADERS,content_type="text/plain",charset="utf-8")

def resolve(token):
    owner=db.subscription_owner(token)
    client=db.get_paid_client(owner) if owner is not None else None
    return subscriptions.render(client) if client else None

@web.middleware
async def errors(request,handler):
    try:
        return await handler(request)
    except web.HTTPException:
        return response("Not found",404)
    except Exception:
        logging.getLogger(__name__).error("Subscription request failed")  # no URI or traceback
        return response("Service unavailable",503)

async def feed(request):
    token=request.match_info["token"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}",token): return response("Not found",404)
    body=await asyncio.to_thread(resolve,token)
    return response(body) if body is not None else response("Not found",404)

def app():
    result=web.Application(middlewares=[errors],client_max_size=1024)
    result.router.add_get("/s/{token}",feed)
    return result

if __name__=="__main__":
    db.init_db()
    web.run_app(app(),host="127.0.0.1",port=8765,access_log=None,print=None)
