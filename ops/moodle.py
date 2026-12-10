"""Register the private demo Moodle site; default is a validation-only preview.

Run from the checkout root: python3 ops/moodle.py --apply
Uses only the standard library and never prints environment contents.
"""
import argparse
import ast
import json
import os
from pathlib import Path
import tempfile
import time

ISSUER = "https://talktofile-demo.moodlecloud.com"
CLIENT = "F9FAWd5ezuUKvrL"
TARGET = "https://talktofile.ai/api/lti/launch"


def configured_text(raw):
    lines = raw.splitlines()
    key = "LTI_PLATFORM_CONFIG"
    matches = [line.partition("=")[2].strip() for line in lines
               if line.partition("=")[0].strip() in (key, "export " + key)]
    if len(matches) > 1:
        raise ValueError("Duplicate platform configuration; refusing to change it")
    value = matches[0] if matches else "[]"
    if value[:1] in ("'", '"'):
        value = ast.literal_eval(value)
    entries = json.loads(value or "[]")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError("Platform configuration must be an array of objects")
    platform = dict(issuer=ISSUER, client_id=CLIENT,
                    authorization_url=ISSUER + "/mod/lti/auth.php",
                    jwks_url=ISSUER + "/mod/lti/certs.php",
                    deployment_ids=["1"], target_link_uris=[TARGET])
    entries = [e for e in entries if (e.get("issuer"), e.get("client_id")) != (ISSUER, CLIENT)]
    entries.append(platform)
    encoded = json.dumps(entries, ensure_ascii=True, separators=(",", ":"))
    # dotenv single-quoted strings decode escaped backslashes and quotes.
    quoted = "'" + encoded.replace("\\", "\\\\").replace("'", "\\'") + "'"
    updates = {key: quoted, "LTI_REDIRECT_URI": TARGET,
               "LTI_FRONTEND_URL": "https://talktofile.ai"}
    kept = [line for line in lines if line.partition("=")[0].strip().removeprefix("export ") not in updates]
    return "\n".join(kept + [k + "=" + v for k, v in updates.items()]) + "\n"


def apply(path):
    original = path.read_bytes()
    updated = configured_text(original.decode())
    backup_dir = Path.home() / ".talktofile-backups"
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    backup = backup_dir / ("env-moodle-" + str(time.time_ns()))
    fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(original)
    fd, temporary = tempfile.mkstemp(prefix=".env-moodle-", dir=path.parent)
    try:
        os.fchmod(fd, path.stat().st_mode & 0o777)
        with os.fdopen(fd, "w") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print("Demo Moodle registration saved; secure backup created; unrelated settings preserved.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    env_path = Path("backend/.env")
    if args.apply:
        apply(env_path)
    else:
        configured_text(env_path.read_text())
        print("Registration validated. Use --apply to back up and update the environment.")
