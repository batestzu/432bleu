#!/usr/bin/env python3
"""Give LiveKit a fresh API key pair, written into .env without ever printing the secret.

    python3 rotate_livekit_keys.py /home/vspot/workadventure/.env

What it does:
  1. Backs up the env file to <file>.bak-livekit-<UTC time>, mode 600.
  2. Makes a new key ID ("API" + 12 hex) and a 64-character hex secret. Hex only, so
     there is nothing a shell, sed or YAML could mangle.
  3. Replaces EVERY uncommented LIVEKIT_API_KEY= and LIVEKIT_API_SECRET= line (the
     template defines them twice, and compose uses the last one), keeping the file's
     owner and mode, via a temp file and an atomic rename.
  4. Reads the file back and prints the new key ID and the first 12 hex characters of
     the secret's sha256, to compare with what the containers end up with.

Nothing running changes until livekit and back are recreated:

    docker compose up -d --force-recreate --no-deps livekit back

(COMPOSE_FILE in .env supplies both compose files.) Since 2026-11-21 LiveKit reads its
key pair from LIVEKIT_KEYS, which docker-compose.livekit.yaml builds from these same two
.env values, so LiveKit and back can no longer disagree. Prove the result with
livekit_token_check.py: the new .env must get 200, the backup must get 401. Stdlib only.
"""
import hashlib
import os
import re
import secrets
import sys
import tempfile
import time

NAMES = ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = sys.argv[1]
    with open(path) as f:
        lines = f.readlines()

    pattern = re.compile(r"^(%s)=" % "|".join(NAMES))
    hits = {name: 0 for name in NAMES}
    for line in lines:
        m = pattern.match(line)
        if m:
            hits[m.group(1)] += 1
    if not all(hits.values()):
        sys.exit("Refusing: %s not found in %s. Nothing changed." % (hits, path))

    st = os.stat(path)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    backup = "%s.bak-livekit-%s" % (path, stamp)
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.writelines(lines)

    new = {
        "LIVEKIT_API_KEY": "API" + secrets.token_hex(6),
        "LIVEKIT_API_SECRET": secrets.token_hex(32),
    }
    out = []
    for line in lines:
        m = pattern.match(line)
        if m:
            name = m.group(1)
            line = name + "=" + new[name] + "\n"
        out.append(line)

    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".env.rotate-", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(out)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise

    with open(path) as f:
        check = {}
        for line in f:
            m = pattern.match(line)
            if m:
                check.setdefault(m.group(1), set()).add(line.rstrip("\n").split("=", 1)[1])
    for name in NAMES:
        if check.get(name) != {new[name]}:
            sys.exit("READ-BACK MISMATCH for %s. Restore with: cp %s %s" % (name, backup, path))

    print("backup:        %s (old pair, mode 600)" % backup)
    print("lines changed: LIVEKIT_API_KEY x%d, LIVEKIT_API_SECRET x%d" % (hits[NAMES[0]], hits[NAMES[1]]))
    print("new key ID:    %s" % new["LIVEKIT_API_KEY"])
    print("secret sha256: %s... (prefix only)" % hashlib.sha256(new["LIVEKIT_API_SECRET"].encode()).hexdigest()[:12])
    return 0


if __name__ == "__main__":
    sys.exit(main())
