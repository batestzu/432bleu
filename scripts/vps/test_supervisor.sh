#!/bin/bash
# Runs the REAL houseloop_supervisor.sh and start_loop.sh against fake ffmpeg
# processes, a fake Owncast and a fake Icecast, in a temp VSPOT_HOME. Covers the
# lone dead audio leg (code review 2026-11-16, finding 9): video up, bed silent.
#
#   bash scripts/vps/test_supervisor.sh
#
# Touches nothing real: the services are a local python http.server on a free
# port. The one real ffmpeg it can start reads a loop.mp4 that does not exist and
# exits at once. Never run it on the VPS or anywhere a real loop/relay runs: the
# patterns would match the real legs too.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d)
export VSPOT_HOME=$T
cp "$HERE/stream_lib.sh" "$HERE/start_loop.sh" "$HERE/houseloop_supervisor.sh" "$T/"

# --- fake Owncast + Icecast: static files served by python -------------------
mkdir -p "$T/www/api"
PORT=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
(cd "$T/www" && exec python3 -m http.server "$PORT" --bind 127.0.0.1 >/dev/null 2>&1) &
SERVER=$!
owncast_online() { printf '{"online": %s, "lastConnectTime": "2026-01-01T00:00:00Z"}' "$1" > "$T/www/api/status"; }
icecast_source() {
    if [ "$1" = yes ]; then
        echo '{"icestats": {"source": {"listenurl": "http://127.0.0.1:8005/live.mp3"}}}'
    else
        echo '{"icestats": {}}'
    fi > "$T/www/status-json.xsl"
}
owncast_online true; icecast_source no

K=TESTKEYdoNotUseAnywhere0123456789
write_conf() {   # write_conf [icecast-password]
    {
        printf 'STREAM_KEY=%s\nOWNCAST_RTMP=rtmp://127.0.0.1:9/live\n' "$K"
        printf 'OWNCAST_API=http://127.0.0.1:%s\nICECAST_PORT=%s\n' "$PORT" "$PORT"
        [ -n "${1:-}" ] && printf 'ICECAST_SOURCE_PASSWORD=%s\n' "$1"
    } > "$T/owncast.conf"
}
write_conf testpw

FAKE=$T/bin/ffmpeg
mkdir -p "$T/bin" && cp /bin/sleep "$FAKE"
NEW='-nostdin -nostats -loglevel warning'
LOOP_VIDEO="ffmpeg $NEW -re -stream_loop -1 -i $T/loop.mp4 -c copy -f flv rtmp://127.0.0.1:9/live/$K"
LOOP_AUDIO="ffmpeg $NEW -re -stream_loop -1 -i $T/loop.mp4 -vn -c:a libmp3lame -b:a 128k -content_type audio/mpeg -f mp3 icecast://source:pw@127.0.0.1:9/live.mp3"
RELAY_AUDIO="ffmpeg $NEW -i rtmp://localhost:1935/live/$K -vn -c:a libmp3lame -b:a 128k -content_type audio/mpeg -f mp3 icecast://source:pw@127.0.0.1:9/live.mp3"

spawn() {
    setsid bash -c "exec -a \"$1\" \"$FAKE\" 300" 8>&- 9>&- &
    echo $! >> "$T/spawned"
    disown 2>/dev/null
    sleep 0.15
}

# Same order as the scripts: config first, so its ICECAST_PORT wins over the default.
source "$T/owncast.conf"
source "$T/stream_lib.sh"
pass=0; fail=0
ok()   { pass=$((pass+1)); printf '  ok   %s\n' "$1"; }
bad()  { fail=$((fail+1)); printf '  FAIL %s\n' "$1"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }

# The supervisor scenarios use a stub start_loop.sh that records how it was called.
use_stub() {
    cat > "$T/start_loop.sh" <<EOF
#!/bin/bash
echo "\$* AUDIO_ATTEMPTS=\${AUDIO_ATTEMPTS:-unset}" >> "$T/start_loop.calls"
exit 0
EOF
    chmod +x "$T/start_loop.sh"
}
use_real_start_loop() { cp "$HERE/start_loop.sh" "$T/start_loop.sh"; }

SUP=""
start_supervisor() {   # start_supervisor <audio-retry-seconds>
    HOUSELOOP_INTERVAL=1 HOUSELOOP_AUDIO_RETRY=$1 setsid bash "$T/houseloop_supervisor.sh" >/dev/null 2>&1 9>&- &
    SUP=$!
}
stop_supervisor() { [ -n "$SUP" ] && kill "$SUP" 2>/dev/null; wait "$SUP" 2>/dev/null; SUP=""; }
calls() { local n; n=$(grep -c -- "$1" "$T/start_loop.calls" 2>/dev/null); echo "${n:-0}"; }

reset() {
    stop_supervisor
    [ -f "$T/spawned" ] && kill -9 $(cat "$T/spawned") 2>/dev/null
    cat "$T/loop.log" >> "$T/all_runs.log" 2>/dev/null
    rm -f "$T/spawned" "$T/start_loop.calls" "$T/loop.log"
    owncast_online true; icecast_source no; write_conf testpw; use_stub
    sleep 0.3
}
cleanup() { reset; kill "$SERVER" 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT
sleep 0.5

echo "== bed_silent"
reset
if bed_silent; then ok "silent: no audio leg, nothing on the mount"; else bad "missed a silent bed"; fi
spawn "$LOOP_AUDIO"
if bed_silent; then bad "called silent with the loop audio leg up"; else ok "not silent with the loop audio leg up"; fi
reset; icecast_source yes
if bed_silent; then bad "called silent while another source holds /live.mp3"; else ok "not silent while another source holds /live.mp3"; fi
reset; write_conf; source "$T/owncast.conf"; unset ICECAST_SOURCE_PASSWORD
if bed_silent; then bad "called silent with Icecast not configured"; else ok "not silent with Icecast not configured"; fi
source "$T/owncast.conf"; ICECAST_SOURCE_PASSWORD=testpw

echo "== 1. video up, audio leg dead, mount empty: supervisor restarts AUDIO ONLY, one attempt"
reset; spawn "$LOOP_VIDEO"; start_supervisor 60; sleep 4
check "audio-only restarts" "$(calls --audio-only)" 1
check "with a single attempt" "$(calls AUDIO_ATTEMPTS=1)" 1
check "no full restart" "$(calls --force)" 0
grep -q "bed is SILENT" "$T/loop.log" && ok "logged the silent bed" || bad "no silent-bed line in log"

echo "== 2. still silent: retried, but no more often than the retry interval"
reset; spawn "$LOOP_VIDEO"; start_supervisor 3; sleep 7.5
n=$(calls --audio-only)
if [ "$n" -ge 2 ] && [ "$n" -le 3 ]; then ok "retried $n times in 7.5 s at a 3 s interval"; else bad "retried $n times in 7.5 s (want 2-3)"; fi

echo "== 3. healthy loop (video + audio): nothing to do"
reset; spawn "$LOOP_VIDEO"; spawn "$LOOP_AUDIO"; start_supervisor 60; sleep 3
check "no calls" "$(calls .)" 0

echo "== 4. a show is on air: never touches the mount"
reset; spawn "$LOOP_VIDEO"; spawn "$RELAY_AUDIO"; start_supervisor 60; sleep 3
check "no calls during a show" "$(calls .)" 0

echo "== 5. something else holds /live.mp3: leaves it alone"
reset; spawn "$LOOP_VIDEO"; icecast_source yes; start_supervisor 60; sleep 3
check "no calls" "$(calls .)" 0

echo "== 6. no loop at all: still the full restart, as before"
reset; owncast_online false; start_supervisor 60; sleep 3
if [ "$(calls --force)" -ge 1 ]; then ok "full restart"; else bad "no full restart"; fi
check "not audio-only" "$(calls --audio-only)" 0

echo "== 7. real start_loop.sh, no flags: video healthy but bed silent -> audio only"
reset; use_real_start_loop; spawn "$LOOP_VIDEO"
AUDIO_ATTEMPTS=1 bash "$T/start_loop.sh" >/dev/null 2>&1; rc=$?
grep -q "bed is silent, restarting audio only" "$T/loop.log" && ok "noticed the silent bed" || bad "said it was healthy"
grep -q "loop already publishing, nothing to do" "$T/loop.log" && bad "still reported healthy" || ok "did not report healthy"
check "exit 1 when the audio leg cannot mount" "$rc" 1
check "video leg left alone" "$(pids_matching "$PAT_LOOP_VIDEO" | wc -l)" 1

echo "== 8. real start_loop.sh --audio-only during a show: refuses"
reset; use_real_start_loop; spawn "$RELAY_AUDIO"
bash "$T/start_loop.sh" --audio-only >/dev/null 2>&1; rc=$?
check "exit 1" "$rc" 1
grep -q "a show is on air" "$T/loop.log" && ok "logged why" || bad "no reason logged"
check "relay audio untouched" "$(pids_matching "$PAT_RELAY_AUDIO" | wc -l)" 1

echo "== no scenario wrote the key or the Icecast password to a log"
reset
if grep -rqs -e "$K" -e testpw "$T"/*.log; then bad "secret found in a log"; else ok "no secret in any log"; fi

echo
echo "passed: $pass   failed: $fail"
[ "$fail" = 0 ]
