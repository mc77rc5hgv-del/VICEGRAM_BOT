#!/usr/bin/env python3
"""Enable local Hysteria session API with backup, rollback and health verification."""
import asyncio
import copy
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import yaml

BOT_DIR=Path(__file__).resolve().parents[1]/"bot"
sys.path.insert(0,str(BOT_DIR))
from config import settings
BACKUP_DIR=Path("/root/med-vpn-backups")
import node_monitor

def command(*args):
    return subprocess.run(args,capture_output=True,timeout=45).returncode

def unit():
    for name in ("hysteria-server","hysteria-server@config"):
        if command("systemctl","is-active","--quiet",name)==0: return name
    raise RuntimeError("No active Hysteria unit; nothing changed")

def atomic_write(path,data,info):
    fd,name=tempfile.mkstemp(prefix=".med-vpn-stats-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as file:
            file.write(data); file.flush(); os.fsync(file.fileno())
            os.fchown(file.fileno(),info.st_uid,info.st_gid)
            os.fchmod(file.fileno(),stat.S_IMODE(info.st_mode))
        os.replace(name,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(name): os.unlink(name)

def updated_config(config):
    if not isinstance(config,dict): raise ValueError("Invalid Hysteria config")
    result=copy.deepcopy(config)
    stats=result.get("trafficStats")
    if stats:
        if not isinstance(stats,dict): raise ValueError("Invalid existing trafficStats")
        listen=stats.get("listen","")
        node_monitor.validate_url("http://"+listen)
        host=listen.rsplit(":",1)[0].strip("[]")
        import ipaddress
        if not ipaddress.ip_address(host).is_loopback: raise ValueError("Existing API is not loopback")
        if not isinstance(stats.get("secret"),str) or not stats["secret"]:
            raise ValueError("Existing API has no secret; configure it explicitly")
    else:
        result["trafficStats"]={"listen":"127.0.0.1:9999","secret":secrets.token_urlsafe(32)}
    return result

async def ready():
    node=node_monitor.Node("primary","Primary",settings.hysteria_server_endpoint,local=True)
    for _ in range(8):
        result=await node_monitor.read_node(node)
        if result.state=="ok": return True
        await asyncio.sleep(.5)
    return False

def main():
    os.chdir(BOT_DIR)
    if os.geteuid()!=0: raise RuntimeError("Run as root")
    path=Path(settings.hysteria_config_path)
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode): raise ValueError("Config must be a regular file")
    original=path.read_bytes()
    config=yaml.safe_load(original)
    proposed=updated_config(config)
    if proposed==config:
        if not asyncio.run(ready()): raise RuntimeError("Existing API is not healthy; nothing changed")
        print("API_READY: existing loopback API responds; no restart needed")
        return
    service=unit()
    running=command("systemctl","is-active","--quiet","med-vpn-bot")==0
    if running and command("systemctl","stop","med-vpn-bot")!=0:
        raise RuntimeError("Could not stop bot; config unchanged")
    changed=False
    try:
        # Re-read after stopping bot, preserving the latest authentication entries.
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode): raise ValueError("Config changed to non-regular file")
        original=path.read_bytes()
        proposed=updated_config(yaml.safe_load(original))
        directory=BACKUP_DIR
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        backup=directory/("hysteria-before-stats-"+str(time.time_ns())+".yaml")
        fd=os.open(backup,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,"wb") as file:
            file.write(original); file.flush(); os.fsync(file.fileno())
        changed=True
        atomic_write(path,yaml.safe_dump(proposed,sort_keys=False).encode(),info)
        if command("systemctl","restart",service)!=0 or not asyncio.run(ready()):
            raise RuntimeError("API health verification failed")
        print("API_READY: loopback /online responds; configuration backup:",backup)
    except Exception:
        if changed:
            atomic_write(path,original,info)
            if command("systemctl","restart",service)!=0:
                raise RuntimeError("ROLLBACK_FAILED: inspect Hysteria service on VPS") from None
        raise RuntimeError("API setup failed; original configuration restored") from None
    finally:
        if running and command("systemctl","start","med-vpn-bot")!=0:
            raise RuntimeError("Bot could not start; inspect systemctl status med-vpn-bot")
if __name__=="__main__":
    try: main()
    except Exception as error:
        # Never dump YAML, HTTP headers, environment or exceptions containing secrets.
        if isinstance(error,(RuntimeError,ValueError)):
            print(str(error),file=sys.stderr)
        else:
            print("API setup failed; inspect services on VPS",file=sys.stderr)
        sys.exit(1)
