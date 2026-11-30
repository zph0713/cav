#!/usr/bin/env python3
"""在 Synology SSO Server 注册 Huobao 的 OIDC 应用。
   仅 INSERT；先备份 DB；secret 只写进 600 的 env 文件。
"""
import json, os, secrets, shutil, sqlite3, sys, time

DB = "/var/packages/SSOServer/etc/synossoserver.db"
BACKUP_DIR = "/volume1/homes/zhoupeihao/backups"
ENV_FILE = "/volume1/homes/zhoupeihao/jellyfish-sso.env"
APP_NAME = "jellyfish"
REDIRECT_URI = "https://hopezlab.familyds.net:28450/auth/callback"
APP_DOMAIN = "https://hopezlab.familyds.net:28450"
WELL_KNOWN = "https://hopezlab.familyds.net:5001/webman/sso/.well-known/openid-configuration"

if os.geteuid() != 0:
    sys.exit("must run as root (sudo)")

os.makedirs(BACKUP_DIR, exist_ok=True)
stamp = time.strftime("%Y%m%d-%H%M%S")
backup = os.path.join(BACKUP_DIR, f"synossoserver.db.bak-{stamp}")
shutil.copy2(DB, backup)
print("backup:", backup)

app_id = secrets.token_hex(16)
client_secret = secrets.token_hex(16)

con = sqlite3.connect(DB, timeout=15)
con.execute("PRAGMA busy_timeout=15000")
row = con.execute("SELECT app_id FROM applicationInfo WHERE app_name=?", (APP_NAME,)).fetchone()
if row:
    app_id = row[0]
    old = con.execute("SELECT app_config FROM applicationInfo WHERE app_id=?", (app_id,)).fetchone()[0]
    if os.environ.get("ROTATE") != "1":
        try:
            client_secret = json.loads(old).get("ClientSecret") or client_secret
        except Exception:
            pass
    con.execute(
        "UPDATE applicationInfo SET redirect_uri=?, app_domain=?, app_config=? WHERE app_id=?",
        (REDIRECT_URI, APP_DOMAIN, json.dumps({"AppType": "OIDC", "ClientSecret": client_secret}), app_id),
    )
    print("updated app:", app_id)
else:
    con.execute(
        "INSERT INTO applicationInfo (app_name, app_id, redirect_uri, app_domain, app_config) VALUES (?,?,?,?,?)",
        (APP_NAME, app_id, REDIRECT_URI, APP_DOMAIN, json.dumps({"AppType": "OIDC", "ClientSecret": client_secret})),
    )
    print("created app:", app_id)
con.commit()
con.close()

body = (
    f"SSO_WELL_KNOWN={WELL_KNOWN}\n"
    f"SSO_CLIENT_ID={app_id}\n"
    f"SSO_CLIENT_SECRET={client_secret}\n"
    f"SSO_REDIRECT_URI={REDIRECT_URI}\n"
)
with open(ENV_FILE, "w", encoding="utf-8") as f:
    f.write(body)
os.chmod(ENV_FILE, 0o600)
try:
    os.chown(ENV_FILE, 1028, 100)
except Exception:
    pass
print("env written:", ENV_FILE, "secret_len=", len(client_secret))
