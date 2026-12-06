#!/usr/bin/env bash
# Venue health check. Runs on the VPS from cron; prints a report and exits non-zero
# if anything is wrong.
#
# Dead-man's-switch mode: set HEALTHCHECK_PING_URL (e.g. a healthchecks.io ping URL)
# and this script pings it ONLY when every check passes. The external service alerts
# on the ABSENCE of a ping, so it catches both failure modes with one free dependency:
#   - services down but box alive  -> checks fail  -> no ping -> alert
#   - whole box down / rebooted    -> cron never runs -> no ping -> alert
#
# Install:
#   sudo cp scripts/vps/healthcheck.sh /home/vspot/healthcheck.sh && sudo chmod +x /home/vspot/healthcheck.sh
#   echo 'HEALTHCHECK_PING_URL=https://hc-ping.com/<uuid>' | sudo tee /home/vspot/healthcheck.conf
#   crontab -e   ->   */5 * * * * /home/vspot/healthcheck.sh >> /home/vspot/healthcheck.log 2>&1

set -u
[ -r /home/vspot/healthcheck.conf ] && . /home/vspot/healthcheck.conf
FAILED=""

check_http() {
    local label=$1 url=$2 want=$3
    local code
    code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 15 "$url" 2>/dev/null)
    case " $want " in
        *" $code "*) echo "  OK   $label ($code)" ;;
        *) echo "  FAIL $label (got $code, want one of: $want)"; FAILED="$FAILED $label" ;;
    esac
}

echo "[$(date '+%Y-%m-%d %H:%M:%S')] healthcheck"

# The ticket gate, checked as an outsider. Anything but a redirect to /enter is a
# failure: an OPEN gate answers 200, which the old "200 302" check counted as healthy,
# and the gate has been found open twice (2026-08-13, 2026-11-16 via /register + /ws/).
# The websocket probe carries real handshake headers on purpose: on 2026-11-17 the gate
# check itself went out as a websocket, got 403, and nobody could join for 10.5 h. That
# outage answers an anonymous handshake with 403, not 302, so this line catches it too.
WS_HEADERS=(--http1.1 -H 'Connection: Upgrade' -H 'Upgrade: websocket'
            -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==')
check_gate() {
    local label=$1 path=$2; shift 2
    local got
    got=$(curl -s -o /dev/null --max-time 15 -w '%{http_code} %{redirect_url}' "$@" \
          "https://play.432bleu.com$path" 2>/dev/null)
    case "$got" in
        "302 https://boxoffice.432bleu.com/enter") echo "  OK   $label (302 -> /enter)" ;;
        *) echo "  FAIL $label (got '${got:-no answer}', want 302 -> /enter: GATE OPEN OR BROKEN)"
           FAILED="$FAILED $label" ;;
    esac
}
check_gate "gate-root"     "/"
check_gate "gate-room"     "/~/concert.wam"
check_gate "gate-register" "/register/~/concert.wam"
check_gate "gate-ws"       "/ws/room" "${WS_HEADERS[@]}"

# The gate answering says nothing about the venue app behind it (Caddy can 302 while
# play is down). /map is outside the gate and served by play's pusher.
check_http "play"      "https://play.432bleu.com/map?playUri=https://play.432bleu.com/~/concert.wam" "200"
check_http "boxoffice" "https://boxoffice.432bleu.com/api/events" "200"
check_http "owncast"   "https://owncast.432bleu.com/api/status"   "200"

# Owncast being UP is not the same as Owncast having a SOURCE. The house loop is a bare
# process that no reboot restores, so the stream can sit sourceless indefinitely --
# exactly what happened for ~40 min on 2026-08-01 and went unnoticed.
ONLINE=$(curl -s --max-time 15 https://owncast.432bleu.com/api/status 2>/dev/null \
         | grep -oE '"online":[a-z]+' | cut -d: -f2)
if [ "$ONLINE" = "true" ]; then
    echo "  OK   owncast-source (stream online)"
else
    echo "  FAIL owncast-source (online=${ONLINE:-unknown} -- house loop dead or no performer?)"
    FAILED="$FAILED owncast-source"
fi

# The venue's audio bed. Owncast being online says nothing about Icecast: on 2026-09-03 a
# stalled publisher left the mount sourceless and the lobby was silent while every container
# reported healthy. Read the status JSON -- Icecast answers EVERY HEAD request with 400 whether
# the mount is fine or not, so a `curl -I` probe here would be permanently and misleadingly red.
if curl -s --max-time 15 https://icecast.432bleu.com/status-json.xsl 2>/dev/null \
     | grep -q '"listenurl":"[^"]*/live\.mp3"'; then
    echo "  OK   icecast-bed (source mounted on /live.mp3)"
else
    echo "  FAIL icecast-bed (no source on /live.mp3 -- the lobby zones are SILENT)"
    FAILED="$FAILED icecast-bed"
fi

# LiveKit runs on the host network and dials Redis at 127.0.0.1:6379. That port is published
# only by docker-compose.livekit.yaml, so a redis recreated from the base compose file alone
# silently removes it: every proximity bubble fails while every container still reports Up.
# That ran undetected for 17 days and through two shows. Test the PORT, not the container --
# "redis is running" was true the entire time it was broken.
if timeout 5 bash -c 'exec 3<>/dev/tcp/127.0.0.1/6379' 2>/dev/null; then
    echo "  OK   livekit-redis (127.0.0.1:6379 reachable)"
else
    echo "  FAIL livekit-redis (127.0.0.1:6379 refused -- proximity chat and megaphone are broken;"
    echo "       fix: docker compose -f docker-compose.yaml -f docker-compose.livekit.yaml up -d redis)"
    FAILED="$FAILED livekit-redis"
fi

# Any container that exited is a problem: prod services should all carry a restart policy.
# Note: "could not check" must FAIL, never silently pass -- a monitor that reports healthy
# when it was unable to look is worse than no monitor at all.
COMPOSE_DIR=/home/vspot/workadventure
if ! command -v docker >/dev/null 2>&1; then
    echo "  FAIL containers (docker not found)"
    FAILED="$FAILED docker-missing"
elif [ ! -d "$COMPOSE_DIR" ]; then
    echo "  FAIL containers (compose dir $COMPOSE_DIR not found)"
    FAILED="$FAILED compose-dir"
elif ! PS=$(cd "$COMPOSE_DIR" && docker compose -f docker-compose.yaml -f docker-compose.livekit.yaml \
              ps --status exited --status dead --format '{{.Service}}' 2>/dev/null); then
    echo "  FAIL containers (docker compose ps failed)"
    FAILED="$FAILED compose-ps"
else
    DOWN=$(echo "$PS" | grep -vE '^(messages|redisinsight|oidc-server-mock)$' | tr '\n' ' ')
    if [ -n "${DOWN// /}" ]; then
        echo "  FAIL containers exited: $DOWN"
        FAILED="$FAILED containers"
    else
        echo "  OK   containers (no unexpected exits)"
    fi
fi

if [ -n "$FAILED" ]; then
    echo "  RESULT: UNHEALTHY --$FAILED"
    exit 1
fi

echo "  RESULT: healthy"
[ -n "${HEALTHCHECK_PING_URL:-}" ] && curl -fsS --max-time 10 "$HEALTHCHECK_PING_URL" >/dev/null 2>&1
exit 0
