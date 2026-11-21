#!/usr/bin/env python3
"""Ask a LiveKit server whether it accepts the API key pair in an env file.

    python3 livekit_token_check.py <env-file> <livekit-url>
    python3 livekit_token_check.py /home/vspot/workadventure/.env http://127.0.0.1:7880
    python3 livekit_token_check.py /home/vspot/workadventure/.env https://livekit.432bleu.com

Reads LIVEKIT_API_KEY / LIVEKIT_API_SECRET from the env file (the LAST uncommented
definition wins, the same as docker compose), signs a 60-second token that may only
list rooms, and calls RoomService/ListRooms.

Prints the HTTP status, the key ID, and the room and participant counts. It never
prints the secret. Exit 0 = the server accepted the key, 1 = it did not.

Use it to prove a rotation: the new .env must get 200, a backup holding the old pair
must get 401, from 127.0.0.1 AND from the public hostname. Stdlib only.
"""
import base64
import hashlib
import hmac
import json
import sys
import time
import urllib.error
import urllib.request


def read_env(path):
    values = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[name.strip()] = value
    return values


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def make_token(key, secret):
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "iss": key,
        "sub": "rotation-check",
        "nbf": now - 10,
        "exp": now + 60,
        "video": {"roomList": True},
    }
    signing_input = b64url(json.dumps(header).encode()) + b"." + b64url(json.dumps(claims).encode())
    signature = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return (signing_input + b"." + b64url(signature)).decode()


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    env_file, url = sys.argv[1], sys.argv[2].rstrip("/")
    env = read_env(env_file)
    key = env.get("LIVEKIT_API_KEY", "")
    secret = env.get("LIVEKIT_API_SECRET", "")
    if not key or not secret:
        sys.exit("LIVEKIT_API_KEY or LIVEKIT_API_SECRET is missing or empty in " + env_file)

    request = urllib.request.Request(
        url + "/twirp/livekit.RoomService/ListRooms",
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + make_token(key, secret),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status = response.status
            body = response.read().decode()
    except urllib.error.HTTPError as err:
        status = err.code
        body = err.read().decode(errors="replace")
    except OSError as err:
        print("NO ANSWER  key=%s  url=%s  (%s)" % (key, url, err))
        return 1

    if status != 200:
        message = body
        try:
            message = json.loads(body).get("msg", body)
        except ValueError:
            pass
        print("HTTP %d  REFUSED  key=%s  url=%s  (%s)" % (status, key, url, message.strip()[:120]))
        return 1

    rooms = json.loads(body or "{}").get("rooms", [])
    people = sum(int(r.get("num_participants", r.get("numParticipants", 0)) or 0) for r in rooms)
    print("HTTP 200  ACCEPTED  key=%s  url=%s  rooms=%d  participants=%d" % (key, url, len(rooms), people))
    return 0


if __name__ == "__main__":
    sys.exit(main())
