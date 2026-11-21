# 432True: picture/sound sync for multi-camera show recordings

OBS delays the desk audio by **one** number (Mic/Aux → Sync Offset). Each phone camera arrives
with its **own** delay, and that delay changes every time the phone's feed reconnects, and
sometimes after a WiFi stall. One number can't match two phones, so on a two-phone show at least one
angle is out of sync, by different amounts at different times.

432True measures the offset of every angle, for every stretch, from the recording itself, and
re-times the picture to the untouched audio. The gaps this opens at camera switches get a soft 432 Bleu
card. When both phones were down, the gap gets the slow-zoom ad card.

Show #23 (2026-11-11) is the worked example. Cam 2 ran **1.52 s** behind the sound for 72 minutes,
cam 1 **0.41 s**, and after the reconnects the offsets were −0.09 s, −0.83 s, 0.23 s and 0.46 → 1.00 s.

Needs: `python3` with `numpy` and `Pillow`, plus `ffmpeg`/`ffprobe`. Feature caches go to
`~/.cache/432true/<recording name>/`.

## The workflow

```sh
T=studio/432true/432true.py
REC=~/"2026-11-11 16-01-19.mkv"
LOG=~/.config/obs-studio/logs/"2026-11-11 14-42-32.txt"   # the OBS log that covers the recording

# 1. Measure. The first run reads the whole video (about 8 min for 2 h). After that it's cached.
python3 $T measure "$REC" --obs-log "$LOG" --box 450,200,896,880 --out offsets.json

# 2. Preview a stretch, then render everything (about 1 h for 2 h).
python3 $T fix offsets.json --out preview.mp4 --start 1320 --end 1400
python3 $T songs "$REC" --out songs.json          # edit "title" fields if you have the setlist
python3 $T fix offsets.json --songs songs.json --out "show (synced).mp4"

# 3. One file per song: MP4 to share, DNxHR .mov with timecode for free Resolve on Linux.
python3 $T split "show (synced).mp4" --songs songs.json --outdir songs/ --prefix "Artist 2026-11-11 - "

# Check any moment by eye: frames labelled in seconds after a sound (a clap, a first strum).
python3 $T check "$REC" --at 14.95 --before 0.2 --after 0.8 --crop 560,440,640,150
```

### Reading the `measure` table

| confidence | meaning | what `fix` does |
|---|---|---|
| `exact` | from the phone's own audio track (see below) | uses it |
| `strong` | the confident 5-minute chunks of that phone connection agree within 0.1 s | uses it |
| `medium` | one clear peak, but not enough on-air time to cross-check | uses it. Worth a `check` |
| `unsteady` | the delay wandered within one connection. Each stretch gets the nearest confident chunk | uses it. Worth a `check` |
| `weak` / `none` | no clear answer | leaves that stretch exactly as recorded |

`offset > 0` means the sound is **early** on that angle (the picture lags), so `fix` shows later
frames. To override a number, edit `"d"` in the JSON. `"d": null` means "leave as recorded".

**Wide shots: use `--box x,y,w,h`** (source pixels) around the performer. In the full-frame default
a strummed hand is only a few cells, and the song's beat can fool it: tempo makes false peaks one beat
apart, about 0.5 s or 1.3 s. On #23's front-wide angle, whole-frame mode found the same numbers but
with weaker confidence. Pick the box with `check` or any frame grab. It should cover the performer
in every framing used that night.

## Mid-show: after a phone reconnects

The recording file is readable while OBS is still writing it. After a phone drops and comes back:

```sh
python3 $T measure "$REC" --obs-log "$LOG" --last 300     # the last 5 minutes only
```

It reads only that window (about a minute) and prints the current offset for each phone. Each
angle needs a couple of minutes on air in the window. If the wide angle comes back `weak`, use
`--last 600`. Then put the difference between the phones into a **Video Delay (Async)** filter on the
faster phone's media source, and the slower phone's delay into Mic/Aux Sync Offset. Render Delay caps
at 500 ms; Video Delay (Async) doesn't. If OBS hasn't written a duration into the file yet, 432True
works out how much has been recorded from the OBS log and the clock.

Tested on #23: a 9-minute window gave the same +0.23 / +1.53 s as the full run. A 5-minute window
read the close-up (+1.53 s) and called the wide angle `weak`.

## Exact mode: record each phone's own audio (do this from now on)

Each phone sends its own microphone audio with its picture, so the two stay locked together. If
that audio is recorded on its own track, the offset of each phone at every moment is an audio-to-
audio match, exact and in seconds of compute:

```sh
python3 $T measure "$REC" --tracks --out offsets.json    # then 'fix' as usual (still needs --obs-log for the cuts)
```

OBS setup (once):
1. Settings → Output → Recording: tick audio tracks **1, 2, 3**. Streaming stays on track 1.
2. Edit → Advanced Audio Properties:
   - `Mic/Aux` (the desk) → track 1 only.
   - `iPhone 1 feed` → **track 2 only**, unmuted.
   - `iPhone 2 feed` → **track 3 only**, unmuted.
   Set monitoring off on both feeds.
3. A source only outputs audio while it's in the live scene. Add **both** phone feeds to **both**
   camera scenes, with the other phone's feed hidden behind the main picture (same size, lower in the
   list, but visible). Then both tracks run all show.

Synthetic test (show audio delayed 0.80 s on track 2; 1.50 s on track 3, changing to 0.40 s at 2:00):
`measure --tracks` returned +0.80, +1.50, +0.40, with the change placed at 1:59.

## How the picture method works

- **Sound:** onset strength (log-spectral flux), 120 values a second, averaged into each video frame.
- **Picture:** absolute frame difference in ~1,300 small cells (or the `--box` region at half
  resolution).
- **Matching:** for each camera, only the on-air stretches (camera cuts and phone reconnects come from
  the OBS log), skipping the 0.6 s around each cut. Every cell's motion is correlated with the sound at
  lags from −4 to +4 s. The cells that react to the lag at all (hands, head, guitar) vote.
- **Cross-check:** the result is checked across independent 5-minute chunks, and outliers are
  dropped. Checked against a frame-counted clap: 0.377 s vs 0.38 s.
