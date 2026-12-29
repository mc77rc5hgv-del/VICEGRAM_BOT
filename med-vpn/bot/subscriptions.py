"""MED VPN Happ subscription metadata and provisioned node filtering."""
import base64
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit,urlunsplit,quote,parse_qs
import db
import hysteria_backend
from config import settings

PRIMARY_TITLE="🇳🇱 Нидерланды · Амстердам"

def base_url():
    value=os.environ.get("MED_VPN_SUBSCRIPTION_BASE_URL","").rstrip("/")
    if not value: return ""
    p=urlsplit(value)
    if p.scheme!="https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.path:
        raise ValueError("Subscription base must be an HTTPS origin")
    return value

def personal_url(telegram_id):
    origin=base_url()
    if not origin: return None
    if db.get_paid_client(telegram_id) is None:
        raise ValueError("Paid subscription required")
    return origin+"/s/"+db.subscription_token(telegram_id)

def named_uri(uri,title, *, require_pin=True):
    if not isinstance(uri,str) or any(ord(c)<32 or ord(c)==127 for c in uri):
        raise ValueError("Invalid VPN URI")
    p=urlsplit(uri)
    if p.scheme not in ("hysteria2","hy2") or not p.hostname or not p.username or not p.password:
        raise ValueError("Expected authenticated Hysteria URI")
    query=parse_qs(p.query)
    pin=query.get("pinSHA256",[])
    if (pin or require_pin) and (len(pin)!=1 or not re.fullmatch(r"[a-fA-F0-9]{64}",pin[0].replace(":",""))):
        raise ValueError("Pinned certificate required")
    if any(k.lower() in ("insecure","allowinsecure","allow_insecure") for k in query):
        raise ValueError("TLS bypass flags not supported")
    return urlunsplit(p._replace(fragment=quote(title,safe="")))

def additional_nodes():
    filename=os.environ.get("MED_VPN_SUBSCRIPTION_NODES_FILE","")
    if not filename: return []
    path=Path(filename)
    if path.stat().st_size>65536: raise ValueError("Node list too large")
    nodes=json.loads(path.read_text())
    if not isinstance(nodes,list) or len(nodes)>31: raise ValueError("Invalid node list")
    seen=set()
    for node in nodes:
        if set(node)!={"id","title","enabled"}: raise ValueError("Invalid node fields")
        if not re.fullmatch(r"[a-z0-9-]{1,32}",node["id"]) or node["id"]=="primary" or node["id"] in seen:
            raise ValueError("Invalid node ID")
        title=node["title"]
        if not isinstance(title,str) or not 1<=len(title)<=30 or any(ord(c)<32 for c in title):
            raise ValueError("Invalid title")
        if type(node["enabled"]) is not bool: raise ValueError("Invalid enabled flag")
        seen.add(node["id"])
    return nodes

def render(client):
    title=os.environ.get("MED_VPN_PRIMARY_TITLE",PRIMARY_TITLE)
    if not 1<=len(title)<=30 or any(ord(c)<32 for c in title): raise ValueError("Invalid primary title")
    primary=hysteria_backend.build_hysteria_uri(client.username,client.password,title)
    uris=[named_uri(primary,title,require_pin=not hysteria_backend.uses_public_ca())]
    provisioned=db.subscription_routes(client.telegram_id)
    for node in additional_nodes():
        if node["enabled"] and node["id"] in provisioned:
            uris.append(named_uri(provisioned[node["id"]],node["title"]))
    support=settings.support_username.lstrip("@")
    if not re.fullmatch(r"[a-zA-Z0-9_]{5,32}",support): raise ValueError("Invalid support username")
    expires=datetime.fromisoformat(client.expires_at)
    if expires.tzinfo is None: raise ValueError("Timezone required")
    brand=base64.b64encode(b"MED VPN").decode()
    announce=base64.b64encode("Личная подписка MED VPN. Выберите сервер.".encode()).decode()
    return "\n".join([
        "#profile-title: base64:"+brand,
        "#profile-update-interval: 1",
        "#subscription-userinfo: expire="+str(int(expires.timestamp())),
        "#support-url: https://t.me/"+support,
        "#announce: base64:"+announce,
        *uris,"",
    ])
