#!/bin/bash
# Runs the REAL on_publish_done.sh against fake ffmpeg processes in a temp
# VSPOT_HOME. Each scenario below is a case that has gone wrong, or could,
# during a show. Runs anywhere and touches nothing real: no Owncast, no Icecast,
# no nginx, and start_loop.sh is a stub that only records that it was called.
#
#   bash scripts/vps/test_hooks.sh
#
# Never run it while a real relay is up on the same machine: the patterns would
# match the real legs too. On the VPS that means never during a show.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d)
export VSPOT_HOME=$T
export OWNCAST_API=http://127.0.0.1:9 ICECAST_PORT=9

K=TESTKEYdoNotUseAnywhere0123456789
cp "$HERE/stream_lib.sh" "$T/stream_lib.sh"
printf 'STREAM_KEY=%s\nOWNCAST_RTMP=rtmp://127.0.0.1:9/live\n' "$K" > "$T/owncast.conf"

FAKE=$T/bin/ffmpeg
mkdir -p "$T/bin" && cp /bin/sleep "$FAKE"
NEW='-nostdin -nostats -loglevel warning'
RELAY_VIDEO="ffmpeg $NEW -i rtmp://localhost:1935/live/$K -map 0:v -map 0:a -c copy -f flv rtmp://127.0.0.1:9/live/$K"
RELAY_AUDIO="ffmpeg $NEW -i rtmp://localhost:1935/live/$K -vn -c:a libmp3lame -b:a 128k -content_type audio/mpeg -f mp3 icecast://source:pw@127.0.0.1:9/live.mp3"
LOOP_VIDEO="ffmpeg $NEW -re -stream_loop -1 -i $T/loop.mp4 -c copy -f flv rtmp://127.0.0.1:9/live/$K"

# spawn <cmdline> [deaf]  — deaf fakes ignore SIGTERM, like a relay blocked on a
# dead input. Ignored signals survive exec.
spawn() {
    local trap=""
    [ "${2:-}" = deaf ] && trap="trap '' TERM;"
    setsid bash -c "$trap exec -a \"$1\" \"$FAKE\" 300" 8>&- 9>&- &
    echo $! >> "$T/spawned"
    disown 2>/dev/null
    sleep 0.15
}
export -f spawn; export FAKE T

# The stub stands in for start_loop.sh: it records the call and puts a fake loop up.
cat > "$T/start_loop.sh" <<EOF
#!/bin/bash
echo called >> "$T/start_loop.called"
spawn "$LOOP_VIDEO"
exit 0
EOF
chmod +x "$T/start_loop.sh"

source "$T/stream_lib.sh"
pass=0; fail=0
ok()   { pass=$((pass+1)); printf '  ok   %s\n' "$1"; }
bad()  { fail=$((fail+1)); printf '  FAIL %s\n' "$1"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }
count(){ pids_matching "$1" | wc -l; }

reset() {
    [ -f "$T/spawned" ] && kill -9 $(cat "$T/spawned") 2>/dev/null
    cat "$T/loop.log" >> "$T/all_runs.log" 2>/dev/null
    cat "$T/relay.log" >> "$T/all_runs.log" 2>/dev/null
    rm -f "$T/spawned" "$T/start_loop.called" "$T/loop.log" "$T/last_publish" "$T/relay.log" "$T/on_air" "$T/guest_keys"
    sleep 0.3
}
trap 'reset; rm -rf "$T"' EXIT

# A stand-in for 432bleu-houseloop.service: once the relays are gone and the
# lock is free, start the loop.
fake_supervisor() {
    (
        for _ in $(seq 1 100); do
            relay_running || break
            sleep 0.2
        done
        sleep 1
        flock -w 20 "$T/stream.lock" true
        spawn "$LOOP_VIDEO"
    ) &
}

hook() { bash "$HERE/on_publish_done.sh" "$@"; }

echo "== 1. mid-show drop, supervisor up: relays gone fast, loop started ONCE, by the supervisor"
reset
spawn "$RELAY_VIDEO" deaf; spawn "$RELAY_AUDIO" deaf
fake_supervisor
t0=$(date +%s)
HANDOFF_WAIT=15 hook; rc=$?
el=$(( $(date +%s) - t0 ))
check "exit code" "$rc" 0
check "relays gone" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 00
check "exactly one loop" "$(count "$PAT_LOOP_VIDEO")" 1
if [ -f "$T/start_loop.called" ]; then bad "hook started the loop itself"; else ok "hook left the loop to the supervisor"; fi
grep -q "house loop handed to the supervisor" "$T/loop.log" && ok "logged the hand-off" || bad "no hand-off line in log"
if [ "$el" -le 8 ]; then ok "whole hand-off took ${el}s (was ~45s before the rework)"; else bad "hand-off took ${el}s"; fi

echo "== 2. supervisor down: the hook falls back to starting the loop itself"
reset
spawn "$RELAY_VIDEO" deaf; spawn "$RELAY_AUDIO" deaf
HANDOFF_WAIT=3 hook; rc=$?
check "exit code" "$rc" 0
check "start_loop.sh called once" "$(cat "$T/start_loop.called" 2>/dev/null | wc -l)" 1
check "loop up" "$(count "$PAT_LOOP_VIDEO")" 1
grep -q "WARNING: no house loop 3s after the drop" "$T/loop.log" && ok "logged the fallback warning" || bad "no fallback warning in log"

echo "== 3. OBS reconnected and its on_publish won the lock: the NEW relay is left alone"
reset
spawn "$RELAY_VIDEO" deaf; spawn "$RELAY_AUDIO" deaf      # the old, dead relays
exec 8> "$T/stream.lock"; flock 8                          # on_publish holds the lock...
HANDOFF_WAIT=3 hook 8>&- & HOOK=$!
sleep 0.5
stamp_publish                                              # ...stamped after the drop fired...
kill -9 $(cat "$T/spawned"); rm -f "$T/spawned"            # ...killed the stale relays...
spawn "$RELAY_VIDEO"; spawn "$RELAY_AUDIO"                 # ...and brought the new one up
flock -u 8; exec 8>&-
wait $HOOK; rc=$?
check "exit code" "$rc" 0
check "new relay still up" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 11
check "no loop over the live show" "$(count "$PAT_LOOP_VIDEO")" 0
grep -q "OBS already reconnected" "$T/loop.log" && ok "logged the stand-down" || bad "no stand-down line in log"

echo "== 4. a publisher with the WRONG key leaves: the show on air is untouched"
reset
spawn "$RELAY_VIDEO"; spawn "$RELAY_AUDIO"
HANDOFF_WAIT=3 hook "not-the-key-xyz"; rc=$?
check "exit code" "$rc" 0
check "show relay untouched" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 11
grep -q "unknown publisher (key #" "$T/loop.log" && ok "logged by fingerprint" || bad "no unknown-publisher line"
if grep -q "not-the-key-xyz" "$T/loop.log"; then bad "the raw key reached the log"; else ok "the raw key is not in the log"; fi

echo "== 5. the RIGHT key, passed by nginx, still tears down as normal"
reset
spawn "$RELAY_VIDEO" deaf; spawn "$RELAY_AUDIO" deaf
HANDOFF_WAIT=3 hook "$K"; rc=$?
check "relays gone" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 00
check "fallback loop up" "$(count "$PAT_LOOP_VIDEO")" 1

echo "== 6. OBS comes back before the supervisor starts the loop: nothing to do"
reset
spawn "$RELAY_VIDEO" deaf; spawn "$RELAY_AUDIO" deaf
( for _ in $(seq 1 50); do relay_running || break; sleep 0.2; done; sleep 0.5
  spawn "$RELAY_VIDEO"; spawn "$RELAY_AUDIO" ) &
HANDOFF_WAIT=10 hook; rc=$?
check "exit code" "$rc" 0
check "no loop started" "$(count "$PAT_LOOP_VIDEO")" 0
if [ -f "$T/start_loop.called" ]; then bad "fallback ran anyway"; else ok "no fallback"; fi
grep -q "OBS came back before the loop started" "$T/loop.log" && ok "logged it" || bad "no line in log"

echo "== 7. on_publish refuses a wrong key and leaves the house loop alone"
reset; spawn "$LOOP_VIDEO"
bash "$HERE/on_publish.sh" WRONGkeyWRONGkeyWRONGkey >/dev/null 2>&1; rc=$?
check "exit 1" "$rc" 1
grep -q "REFUSED unknown stream key" "$T/relay.log" && ok "logged the refusal" || bad "no refusal logged"
check "loop still up" "$(count "$PAT_LOOP_VIDEO")" 1

echo "== 8. on_publish with NO key configured fails CLOSED (it used to wave every key through)"
reset; spawn "$LOOP_VIDEO"; cp "$T/owncast.conf" "$T/owncast.conf.keep"
printf 'STREAM_KEY=\nOWNCAST_RTMP=rtmp://127.0.0.1:9/live\n' > "$T/owncast.conf"
bash "$HERE/on_publish.sh" anyKeyAtAllanyKeyAtAll >/dev/null 2>&1; rc=$?
mv "$T/owncast.conf.keep" "$T/owncast.conf"
check "exit 1" "$rc" 1
grep -q "STREAM_KEY is empty" "$T/relay.log" && ok "said why, loudly" || bad "no reason logged"
check "loop still up (publisher not relayed)" "$(count "$PAT_LOOP_VIDEO")" 1
if grep -q "anyKeyAtAll" "$T/relay.log"; then bad "logged the offered key"; else ok "offered key not logged"; fi

# --- guest keys ---
G=GUESTKEYdoNotUseAnywhere987654321
GUEST_VIDEO=${RELAY_VIDEO/live\/$K/live/$G}; GUEST_AUDIO=${RELAY_AUDIO/live\/$K/live/$G}
add_guest() { echo "$(printf %s "$G" | sha256sum | cut -d' ' -f1) testguest" > "$T/guest_keys"; }
# Runs the real on_publish.sh only up to acceptance, before it launches any ffmpeg.
accept_only() { sed '/^# Owncast accepts one publisher/,$d' "$HERE/on_publish.sh" > "$T/accept.sh"; bash "$T/accept.sh" "$1"; }

echo "== 9. a listed guest key is accepted when the stage is free"
reset; add_guest; accept_only "$G"; rc=$?
check "exit 0" "$rc" 0
check "on_air is the guest" "$(cat "$T/on_air" 2>/dev/null)" "$(key_tag "$G")"
grep -q "publisher is testguest" "$T/relay.log" && ok "logged by name" || bad "no name logged"

echo "== 10. a guest cannot take the stage from a live show, and leaving doesn't hurt it"
reset; add_guest; key_tag "$K" > "$T/on_air"; spawn "$RELAY_VIDEO"; spawn "$RELAY_AUDIO"
accept_only "$G"; rc=$?
check "exit 1" "$rc" 1
if [ -f "$T/last_publish" ]; then bad "refused guest left a stamp"; else ok "refused guest left no stamp"; fi
HANDOFF_WAIT=3 hook "$G"
check "show relay untouched" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 11

echo "== 11. the main key can take over from a guest; the guest leaving is ignored"
reset; add_guest; key_tag "$G" > "$T/on_air"; spawn "$GUEST_VIDEO"; spawn "$GUEST_AUDIO"
accept_only "$K"; rc=$?
check "exit 0" "$rc" 0
check "on_air is main" "$(cat "$T/on_air")" "$(key_tag "$K")"
HANDOFF_WAIT=3 hook "$G"
check "relay untouched" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 11

echo "== 12. a live guest leaves (even if revoked meanwhile): relays down, loop back"
reset; key_tag "$G" > "$T/on_air"; spawn "$GUEST_VIDEO" deaf; spawn "$GUEST_AUDIO" deaf
HANDOFF_WAIT=3 hook "$G"
check "relays gone" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 00
check "loop up" "$(count "$PAT_LOOP_VIDEO")" 1

echo "== 13. main drops just as a guest arrives: the dead relay is still torn down"
reset; add_guest; key_tag "$K" > "$T/on_air"; spawn "$RELAY_VIDEO" deaf; spawn "$RELAY_AUDIO" deaf
exec 8> "$T/stream.lock"; flock 8
HANDOFF_WAIT=3 hook "$K" 8>&- & HOOK=$!
sleep 0.5; stamp_publish "$G"; flock -u 8; exec 8>&-; wait $HOOK
check "dead relays gone" "$(count "$PAT_RELAY_VIDEO")$(count "$PAT_RELAY_AUDIO")" 00

echo "== no scenario wrote the real key to any log"
cat "$T/loop.log" >> "$T/all_runs.log" 2>/dev/null
cat "$T/relay.log" >> "$T/all_runs.log" 2>/dev/null
if grep -qF -e "$K" -e "$G" "$T/all_runs.log"; then bad "key found in a log"; else ok "no key in any log"; fi

echo
echo "passed: $pass   failed: $fail"
[ "$fail" = 0 ]
