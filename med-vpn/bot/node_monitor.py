"""Read-only, bounded Hysteria /online polling. No traffic destinations collected."""
import asyncio
import ipaddress
import json
import os
import re
from dataclasses import dataclass,field
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlsplit
import aiohttp
import yaml
from config import settings

@dataclass(frozen=True)
class Node:
    id:str
    label:str
    endpoint:str
    stats_url:str=""
    secret_env:str=""
    local:bool=False

@dataclass
class Snapshot:
    node:Node
    state:str
    observed_at:str
    online:dict=field(default_factory=dict,repr=False)

def validate_url(url):
    p=urlsplit(url)
    if p.scheme not in ("http","https") or not p.hostname:
        raise ValueError("Invalid stats URL")
    if p.username or p.password or p.query or p.fragment or p.path not in ("","/"):
        raise ValueError("Stats URL must be an origin")
    if p.scheme=="http":
        try: local=ipaddress.ip_address(p.hostname).is_loopback
        except ValueError: local=False
        if not local: raise ValueError("HTTP requires loopback IP")
    return url.rstrip("/")

def local_stats():
    """Use the existing server secret in memory, never export it into Telegram/env."""
    path=Path(settings.hysteria_config_path)
    if path.stat().st_size>1048576: raise ValueError("Config too large")
    config=yaml.safe_load(path.read_text())
    stats=config.get("trafficStats") if isinstance(config,dict) else None
    if not stats: return "",""
    host,port=stats["listen"].rsplit(":",1)
    if not ipaddress.ip_address(host.strip("[]")).is_loopback or not 1<=int(port)<=65535:
        raise ValueError("Local API must use loopback")
    secret=stats.get("secret","")
    if not isinstance(secret,str) or not secret: raise ValueError("API secret required")
    return validate_url("http://"+stats["listen"]),secret

def load_nodes():
    filename=os.environ.get("MED_VPN_NODES_FILE","")
    if not filename:
        return [Node("primary","Основной сервер",settings.hysteria_server_endpoint,local=True)]
    path=Path(filename)
    if path.stat().st_size>65536: raise ValueError("Registry too large")
    entries=json.loads(path.read_text())
    if not isinstance(entries,list) or not 1<=len(entries)<=32: raise ValueError("Expected 1..32 nodes")
    nodes=[]
    for entry in entries:
        n=Node(**entry)
        if not re.fullmatch(r"[a-z0-9-]{1,32}",n.id): raise ValueError("Invalid node ID")
        if type(n.local) is not bool or not isinstance(n.label,str) or not 1<=len(n.label)<=60:
            raise ValueError("Invalid metadata")
        if not isinstance(n.endpoint,str) or not 1<=len(n.endpoint)<=253: raise ValueError("Invalid endpoint")
        if n.id in {x.id for x in nodes}: raise ValueError("Duplicate ID")
        if n.local:
            if n.stats_url or n.secret_env or any(x.local for x in nodes):
                raise ValueError("Only one local API source, without overrides")
        elif n.stats_url:
            validate_url(n.stats_url)
            if not re.fullmatch(r"MED_VPN_STATS_[A-Z0-9_]+",n.secret_env):
                raise ValueError("Invalid secret variable")
        nodes.append(n)
    if not any(n.id=="primary" and n.local for n in nodes):
        raise ValueError("Registry must include local primary")
    return nodes

def parse_online(payload):
    if not isinstance(payload,dict) or len(payload)>20000: raise ValueError("Invalid snapshot")
    result={}
    for key,value in payload.items():
        if not isinstance(key,str) or len(key)>256 or type(value) is not int or not 0<=value<=100000:
            raise ValueError("Invalid entry")
        if value: result[key]=value
    return result

async def read_node(node):
    observed=datetime.now(timezone.utc).isoformat()
    try:
        if node.local:
            origin,secret=await asyncio.to_thread(local_stats)
        else:
            origin=node.stats_url
            secret=os.environ.get(node.secret_env,"") if node.secret_env else ""
        if not origin: return Snapshot(node,"unconfigured",observed)
        if not secret: return Snapshot(node,"missing_secret",observed)
        origin=validate_url(origin)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3),trust_env=False) as session:
            async with session.get(origin+"/online",headers={"Authorization":secret},allow_redirects=False) as response:
                if response.status!=200: return Snapshot(node,"unavailable",observed)
                body=bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body)>1048576: raise ValueError("Snapshot too large")
                online=parse_online(json.loads(body))
        return Snapshot(node,"ok",datetime.now(timezone.utc).isoformat(),online)
    except FileNotFoundError:
        return Snapshot(node,"unconfigured",observed)
    except (aiohttp.ClientError,asyncio.TimeoutError,ValueError,OSError,KeyError,TypeError,yaml.YAMLError):
        return Snapshot(node,"unavailable",observed)

async def snapshots():
    return await asyncio.gather(*(read_node(n) for n in load_nodes()))

def connection_status(results,identity):
    matched=[r for r in results if r.state=="ok" and identity and r.online.get(identity,0)>0]
    if matched: return "online",sum(r.online[identity] for r in matched),[r.node.label for r in matched]
    if not identity: return "no_identity",0,[]
    if results and all(r.state=="ok" for r in results): return "offline",0,[]
    return "unknown",0,[]
