#!/usr/bin/env python3
"""给 Huobao 网关加 DSM 反向代理规则：
   28449 https -> localhost:18505
（与 dsm_add_rules.py 同源，只改端口）
"""
import json, os, shutil, subprocess, sys, time

SYNO = "/usr/syno/bin/synowebapi"
RP_JSON = "/usr/syno/etc/www/ReverseProxy.json"
BACKUP_DIR = "/volume1/homes/zhoupeihao/backups"
DOMAIN = "hopezlab.familyds.net"
BACKEND = 18506

WS_HEADERS = [
    {"name": "Upgrade", "value": "$http_upgrade"},
    {"name": "Connection", "value": "$connection_upgrade"},
]


def run(*args):
    p = subprocess.run([SYNO, "--exec", *args], capture_output=True, text=True)
    out = p.stdout
    start = out.find("{")
    if start < 0:
        raise RuntimeError(f"no json: {out[:200]} / {p.stderr[:200]}")
    return json.loads(out[start:])


def list_rules():
    r = run("api=SYNO.Core.AppPortal.ReverseProxy", "method=list", "version=1")
    return (r.get("data") or {}).get("entries") or []


def entry(desc, port, https):
    fe = {"acl": None, "fqdn": DOMAIN, "port": port, "protocol": 1 if https else 0}
    if https:
        fe["https"] = {"hsts": False}
    return {
        "description": desc,
        "frontend": fe,
        "backend": {"fqdn": "localhost", "port": BACKEND, "protocol": 0},
        "proxy_connect_timeout": 60,
        "proxy_read_timeout": 3600,
        "proxy_send_timeout": 3600,
        "proxy_http_version": 1,
        "proxy_intercept_errors": False,
        "customize_headers": WS_HEADERS,
    }


def main():
    if os.geteuid() != 0:
        sys.exit("run as root")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bak = os.path.join(BACKUP_DIR, f"ReverseProxy.json.bak-{stamp}")
    shutil.copy2(RP_JSON, bak)
    print("backup:", bak)
    existing = [(e.get("description"), (e.get("frontend") or {}).get("port")) for e in list_rules()]
    print("existing:", existing)
    for desc, port, https in [("jellyfish-https", 28450, True)]:
        if any(p == port for _, p in existing):
            print(f"skip: port {port} exists")
            continue
        r = run("api=SYNO.Core.AppPortal.ReverseProxy", "method=create", "version=1",
                "entry=" + json.dumps(entry(desc, port, https)))
        print("create", port, "->", json.dumps(r)[:160])
    print("after:", [(e.get("description"), (e.get("frontend") or {}).get("port")) for e in list_rules()])


if __name__ == "__main__":
    main()
