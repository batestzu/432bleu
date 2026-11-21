#!/usr/bin/env python3
"""432True: find and fix picture/sound drift in multi-camera OBS show recordings.

Why this exists: OBS delays the desk audio by ONE number (the Mic/Aux Sync Offset), but each
phone camera arrives with its own delay, and that delay changes every time a phone's feed
reconnects (and sometimes after a WiFi stall). One number can't match two phones.

What it does:
  measure   Finds how far the sound is ahead of (or behind) each camera angle, per phone
            connection, from the recording itself (picture motion vs. sound onsets), or exactly
            from extra audio tracks if the phones' own audio was recorded (--tracks).
  fix       Re-times each angle's picture to the untouched audio. The gaps this opens at camera
            switches get a soft 432 Bleu card; long gaps (both phones down) get the ad card.
  songs     Finds where songs start and stop.
  split     Cuts the fixed show into per-song files (MP4 to share, DNxHR .mov for Resolve).
  check     Frame sheet around a moment (a clap, a first strum) for checking sync by eye.
  checkobs  SAFETY, before doors: only the desk can reach the stream track; phones on their own tracks.
  checktracks  SAFETY, on a 15 s test recording: the desk track has sound and no phone audio is in it.

Needs: python3 with numpy (and Pillow for the card), ffmpeg/ffprobe on PATH.
Run `432true.py <command> -h` for options. Sign convention everywhere: d > 0 means the sound
is EARLY (the picture lags); the fix shows later frames: out(t) = in(t + d).
"""
import argparse, json, os, re, subprocess, sys
import numpy as np

FPS_DEFAULT = 30.0
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
BRAND_LOGO = os.path.join(REPO, "maps", "assets", "brand-logo.png")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fmt(t):
    t = max(t, 0.0)
    return "%d:%02d:%05.2f" % (int(t // 3600), int(t % 3600 // 60), t % 60)


# ----------------------------------------------------------------------------- media helpers
def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                         capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    num, den = v.get("avg_frame_rate", "30/1").split("/")
    fps = float(num) / float(den) if float(den) else FPS_DEFAULT
    dur = float(j["format"].get("duration") or 0)
    audio = [s for s in j["streams"] if s["codec_type"] == "audio"]
    return {"fps": fps, "duration": dur, "width": int(v["width"]), "height": int(v["height"]),
            "naudio": len(audio)}


def work_dir(rec, override=None):
    d = override or os.path.join(os.path.expanduser("~/.cache/432true"),
                                 re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(rec))[0]))
    os.makedirs(d, exist_ok=True)
    return d


def audio_features(rec, stream=0, ss=None, t=None):
    """Onset strength (log-spectral flux) and level, 120 per second, read in chunks."""
    SR, HOP, N = 48000, 400, 2048
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", str(ss)] if ss is not None else []) + ["-i", rec] + \
          (["-t", str(t)] if t is not None else []) + \
          ["-map", "0:a:%d" % stream, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=1 << 22)
    win = np.hanning(N).astype(np.float32)
    flux, rms = [], []
    buf = np.zeros(0, np.float32)
    prev = None
    CH = HOP * 4000
    while True:
        b = p.stdout.read(CH * 4)
        if b:
            buf = np.concatenate([buf, np.frombuffer(b, np.float32)])
        nfr = (len(buf) - N) // HOP + 1 if len(buf) >= N else 0
        if nfr <= 0 and not b:
            break
        if nfr <= 0:
            continue
        if b and nfr < 1000:
            continue
        idx = np.arange(nfr)[:, None] * HOP + np.arange(N)[None, :]
        fr = buf[idx]
        m = np.log1p(1000 * np.abs(np.fft.rfft(fr * win, axis=1))[:, :700])
        rms.append(10 * np.log10((fr ** 2).mean(1) + 1e-12))
        full = m if prev is None else np.vstack([prev[None], m])
        d = np.diff(full, axis=0)
        d[d < 0] = 0
        fl = d.sum(1)
        if prev is None:
            fl = np.concatenate([[0], fl])
        flux.append(fl.astype(np.float32))
        prev = m[-1]
        buf = buf[nfr * HOP:]
        if not b:
            break
    p.wait()
    return {"flux": np.concatenate(flux), "rms": np.concatenate(rms).astype(np.float32),
            "t0": (N / 2) / SR + (ss or 0.0), "hop": HOP / SR}


def motion_features(rec, box=None, ss=None, t=None):
    """Per-frame motion of small cells (abs frame difference). Whole frame: 384x216 with 8 px
    cells (~40 px of 1080p). With box=(x,y,w,h): that region at half resolution, 8 px cells.
    Also returns per-frame mean luma and whole-frame motion (for finding black/frozen video)."""
    if box:
        x, y, w, h = box
        W, H = (w // 2) // 8 * 8, (h // 2) // 8 * 8
        vf = "crop=%d:%d:%d:%d,scale=%d:%d:flags=area,format=gray" % (w, h, x, y, W, H)
    else:
        W, H = 384, 216
        vf = "scale=%d:%d:flags=area,format=gray" % (W, H)
    C = 8
    cmd = ["ffmpeg", "-v", "error", "-threads", "0"] + (["-ss", str(ss)] if ss is not None else []) + \
          ["-i", rec] + (["-t", str(t)] if t is not None else []) + \
          ["-map", "0:v:0", "-vf", vf, "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=W * H * 32)
    fs = W * H
    prev = None
    mot, luma, whole = [], [], []
    while True:
        b = p.stdout.read(fs)
        if len(b) < fs:
            break
        fr = np.frombuffer(b, np.uint8).reshape(H, W).astype(np.int16)
        luma.append(fr.mean())
        if prev is None:
            d = np.zeros((H // C, W // C), np.float32)
        else:
            d = np.abs(fr - prev).reshape(H // C, C, W // C, C).mean((1, 3))
        whole.append(float(d.mean()))
        mot.append(d.ravel().astype(np.float16))
        prev = fr
        if len(mot) % 9000 == 0:
            log("  motion: %s" % fmt(len(mot) / FPS_DEFAULT))
    p.wait()
    return {"mot": np.array(mot, np.float16), "luma": np.array(luma, np.float32),
            "whole": np.array(whole, np.float32)}


def cached(path, fn):
    if os.path.exists(path):
        z = np.load(path)
        return {k: (z[k] if z[k].shape else z[k].item()) for k in z.files}
    r = fn()
    np.savez(path, **r)
    return r


# ----------------------------------------------------------------------------- OBS log
TS = re.compile(r"^(\d\d):(\d\d):(\d\d\.\d+): (.*)")


def live_duration(log_path, rec_path):
    """Seconds recorded so far, for a recording OBS is still writing (no duration in the file yet)."""
    import datetime
    base = os.path.basename(rec_path)
    start = None
    for ln in open(log_path, errors="replace"):
        m = TS.match(ln)
        if m and "Writing file" in m.group(4) and base in m.group(4):
            start = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    if start is None:
        return 0.0
    now = datetime.datetime.now()
    t = now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
    return (t - start) % 86400 - 3.0        # OBS writes a few seconds behind


def obs_timeline(log_path, rec_path, cam_re, feed_re, duration):
    """Camera segments and phone-feed reconnects, in recording time."""
    lines = []
    for ln in open(log_path, errors="replace"):
        m = TS.match(ln)
        if m:
            lines.append((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), m.group(4)))
    base = os.path.basename(rec_path)
    start = next((t for t, msg in lines if "Writing file" in msg and base in msg), None)
    if start is None:
        raise SystemExit("432true: no 'Writing file ... %s' line in %s. Is this the OBS log of that "
                         "recording?" % (base, log_path))
    # day roll-over: OBS log times have no date
    lines = [((t + 86400) if t < start - 43200 else t, msg) for t, msg in lines]
    cre, fre = re.compile(cam_re), re.compile(feed_re)
    cam0 = None
    cuts, feeds = [], []
    for t, msg in lines:
        rt = t - start
        m = cre.search(msg)
        if m and "switched to scene" in msg:
            if rt <= 0:
                cam0 = int(m.group(1))
            elif rt < duration:
                cuts.append((rt, int(m.group(1))))
            continue
        m = fre.search(msg)
        if m and ("Disconnected" in msg or "Reconnected" in msg) and -600 < rt < duration:
            feeds.append((round(rt, 3), "disco" if "Disconnected" in msg else "recon", int(m.group(1))))
    if cam0 is None:
        cam0 = cuts[0][1] if cuts else 1
    pts = [(0.0, cam0)] + cuts
    segs = []
    for i, (t, c) in enumerate(pts):
        e = pts[i + 1][0] if i + 1 < len(pts) else duration
        if segs and segs[-1]["cam"] == c:
            segs[-1]["end"] = e
        else:
            segs.append({"start": t, "end": e, "cam": c})
    cams = sorted({s["cam"] for s in segs})
    return {"rec_start_clock": start, "segs": segs, "feeds": feeds, "cams": cams}


def connections(cam, feeds, T):
    """Intervals during which a phone's feed stayed connected (its delay can only change between)."""
    ev = sorted((t, k) for t, k, c in feeds if c == cam)
    iv, up, st = [], True, 0.0
    for t, k in ev:
        if k == "disco" and up:
            iv.append((max(st, 0.0), t))
            up = False
        elif k == "recon":
            st, up = t, True
    if up:
        iv.append((max(st, 0.0), T))
    return [(s, e) for s, e in iv if e > 0 and e > s]


def on_air(segs, cam, s, e):
    return [(max(g["start"], s), min(g["end"], e)) for g in segs if g["cam"] == cam and g["end"] > s and g["start"] < e]


# ----------------------------------------------------------------------------- measurement core
def audio_at_frames(af, nframes, fps):
    """Average onset strength over each video frame interval (frame i covers ((i-1)/fps, i/fps])."""
    t = af["t0"] + np.arange(len(af["flux"])) * af["hop"]
    idx = np.floor(t * fps).astype(int) + 1
    A = np.zeros(nframes)
    cnt = np.zeros(nframes)
    ok = (idx >= 0) & (idx < nframes)
    np.add.at(A, idx[ok], af["flux"][ok])
    np.add.at(cnt, idx[ok], 1)
    return A / np.maximum(cnt, 1)


def _hp(x, w=15):
    n = len(x)
    h = w // 2
    lo = np.clip(np.arange(n) - h, 0, n)
    hi = np.clip(np.arange(n) + h + 1, 0, n)
    if x.ndim == 1:
        c = np.concatenate([[0], np.cumsum(x)])
        return x - (c[hi] - c[lo]) / (hi - lo)
    c = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(x, 0)])
    return x - (c[hi] - c[lo]) / (hi - lo)[:, None]


def lag_curve(M, A, ranges, lags, fps, fade=0.6):
    """Correlation of every cell's motion with the sound, for each lag, summed over the on-air
    ranges. Returns ([nlags, ncells], frames used)."""
    Al = _hp(np.log1p(A))
    tot, used = None, 0
    for s, e in ranges:
        i0 = max(int(np.ceil((s + fade) * fps)), int(lags.max()))
        i1 = min(int(np.floor((e - fade) * fps)), len(A) + int(lags.min()), len(M))
        if i1 - i0 < 60:
            continue
        idx = np.arange(i0, i1)[:, None] - lags[None, :]
        V = _hp(np.log1p(M[i0:i1].astype(np.float32)))
        V = (V - V.mean(0)) / (V.std(0) + 1e-3)
        Ash = Al[idx]
        Ash = (Ash - Ash.mean(0)) / (Ash.std(0) + 1e-9)
        C = (Ash.T @ V) / (i1 - i0)
        tot = C * (i1 - i0) if tot is None else tot + C * (i1 - i0)
        used += i1 - i0
    return (tot / used if used else None), used


def best_lag(C, lags, fps, topn=None):
    w = C.std(0)
    top = np.argsort(w)[::-1][:topn or max(20, len(w) // 20)]
    score = C[:, top].mean(1)
    votes = np.bincount(np.argmax(C[:, top], 0), minlength=len(lags))
    i = int(np.argmax(score))
    off = 0.0
    if 0 < i < len(score) - 1:
        y0, y1, y2 = score[i - 1], score[i], score[i + 1]
        off = 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2 + 1e-12)
    far = np.abs(lags - lags[i]) > int(round(0.2 * fps))
    return {"d": (lags[i] + off) / fps, "score": float(score[i]), "vote_frac": float(votes.max()) / len(top),
            "vote_d": lags[int(np.argmax(votes))] / fps, "curve": score,
            "peak_ratio": float(score[i] / max(score[far].max(), 1e-9))}


def measure_motion(M, A, tl, fps, T, lags, chunk=300.0, t_from=0.0, t_to=None, sure=1.10):
    """Per phone connection: one offset if the confident 5-minute chunks agree; if they don't
    (the delay wandered, e.g. after a WiFi stall), each stretch takes the nearest confident chunk."""
    t_to = t_to or T
    results = []
    for cam in tl["cams"]:
        for cs, ce in connections(cam, tl["feeds"], T):
            cs, ce = max(cs, t_from), min(ce, t_to)
            if ce - cs < 20:
                continue
            C, n = lag_curve(M, A, on_air(tl["segs"], cam, cs, ce), lags, fps)
            row = {"cam": cam, "from": round(cs, 2), "to": round(ce, 2), "on_air_min": round(n / fps / 60, 1)}
            if C is None or n < fps * 45:
                row.update(d=None, confidence="none", why="less than 45 s on air")
                results.append(row)
                continue
            b = best_lag(C, lags, fps)
            ch = []
            for s in np.arange(cs, ce, chunk):
                e = min(s + chunk, ce)
                Cc, nc = lag_curve(M, A, on_air(tl["segs"], cam, s, e), lags, fps)
                if Cc is not None and nc >= fps * 90:
                    bc = best_lag(Cc, lags, fps)
                    ch.append({"from": s, "to": e, "d": bc["d"], "sure": bc["peak_ratio"] >= sure})
            conf = [c for c in ch if c["sure"]]
            # a lone confident chunk that contradicts 3+ agreeing ones is an outlier
            if len(conf) >= 4:
                med = float(np.median([c["d"] for c in conf]))
                agree = [c for c in conf if abs(c["d"] - med) <= 0.10]
                odd = [c for c in conf if abs(c["d"] - med) > 0.10]
                if len(agree) >= 3 and all(sum(abs(o["d"] - x["d"]) <= 0.10 for x in conf) == 1 for o in odd):
                    conf = agree
            cds = [c["d"] for c in conf]
            chunks = [[round(c["from"], 1), round(c["to"], 1), round(c["d"], 3), c["sure"]] for c in ch]
            if len(cds) >= 2 and max(cds) - min(cds) <= 0.10:
                row.update(d=round(float(np.median(cds)), 3), confidence="strong",
                           why="%d confident chunks agree (%.2f..%.2f s)" % (len(cds), min(cds), max(cds)), chunks=chunks)
                results.append(row)
            elif len(cds) >= 2:
                # unsteady: every chunk takes the nearest confident chunk's value; merge equal runs
                runs = []
                for c in ch:
                    near = min(conf, key=lambda x: (abs((x["from"] + x["to"]) / 2 - (c["from"] + c["to"]) / 2), x["from"]))
                    if runs and abs(runs[-1]["d"] - near["d"]) <= 0.07:
                        runs[-1]["to"] = c["to"]
                        runs[-1]["ds"].append(near["d"])
                    else:
                        runs.append({"from": c["from"], "to": c["to"], "d": near["d"], "ds": [near["d"]]})
                runs[0]["from"], runs[-1]["to"] = cs, ce
                for r in runs:
                    results.append({"cam": cam, "from": round(r["from"], 2), "to": round(r["to"], 2),
                                    "on_air_min": None, "d": round(float(np.median(r["ds"])), 3), "confidence": "unsteady",
                                    "why": "delay wandered within this connection; chunks: " +
                                           " ".join("%+.2f%s" % (c["d"], "*" if c["sure"] else "") for c in ch),
                                    "chunks": chunks})
            else:
                ok = (b["vote_frac"] >= 0.25 and abs(b["vote_d"] - b["d"]) <= 2.0 / fps and b["peak_ratio"] >= sure)
                if ok or len(cds) == 1:
                    row.update(d=round(b["d"], 3), confidence="medium",
                               why="%.0f%% of motion cells agree, peak %.0f%% above the next" % (100 * b["vote_frac"], 100 * (b["peak_ratio"] - 1)))
                else:
                    row.update(d=None, estimate=round(b["d"], 3), confidence="weak",
                               why="no clear peak (cells agree %.0f%%, peak +%.0f%%)" % (100 * b["vote_frac"], 100 * (b["peak_ratio"] - 1)))
                row["chunks"] = chunks
                results.append(row)
    return results


def measure_tracks(rec, info, tl, window=60.0, step=30.0, max_lag=5.0):
    """Exact mode: track 1 = desk audio, track N+1 = phone N's own audio (recorded in OBS on its
    own track). The lag between them IS the picture/sound offset of that phone."""
    desk = audio_features(rec, 0)
    out = []
    fr = 1.0 / desk["hop"]
    lags = np.arange(-int(max_lag * fr), int(max_lag * fr) + 1)
    for k in range(1, info["naudio"]):
        ph = audio_features(rec, k)
        n = min(len(desk["flux"]), len(ph["flux"]))
        a, b = _hp(np.log1p(desk["flux"][:n]), 61), _hp(np.log1p(ph["flux"][:n]), 61)
        W, Sx = int(window * fr), int(step * fr)
        rows = []
        for s in range(int(max_lag * fr), n - W - int(max_lag * fr), Sx):
            x = a[s:s + W]
            x = (x - x.mean()) / (x.std() + 1e-9)
            best = (-9, 0)
            for L in lags:
                y = b[s + L:s + L + W]
                y = (y - y.mean()) / (y.std() + 1e-9)
                r = float((x * y).mean())
                if r > best[0]:
                    best = (r, L)
            rows.append((s / fr, best[1] / fr, best[0]))
        # group consecutive windows with the same delay (+-2 frames)
        runs = []
        for t, d, r in rows:
            if r < 0.2:
                continue
            if runs and abs(runs[-1]["d"] - d) <= 2.0 / FPS_DEFAULT:
                runs[-1]["to"] = t + window
                runs[-1]["ds"].append(d)
            else:
                runs.append({"from": t, "to": t + window, "d": d, "ds": [d]})
        # pin each change point: 5 s windows, which of the two delays fits better on each side
        def fit(t0, t1, d):
            i0, i1, L = int(t0 * fr), int(t1 * fr), int(round(d * fr))
            if i0 + L < 0 or i1 + L > n or i1 - i0 < 10:
                return 0.0
            x, y = a[i0:i1], b[i0 + L:i1 + L]
            return float(((x - x.mean()) * (y - y.mean())).mean() / (x.std() * y.std() + 1e-9))
        for r0, r1 in zip(runs[:-1], runs[1:]):
            lo, hi = r1["from"], r0["to"]
            if hi <= lo:
                lo, hi = r0["to"] - window, r1["from"] + window
            best = None
            for p_ in np.arange(lo, hi, 1.0):
                sc = sum(fit(t, t + 5, r0["d"]) for t in np.arange(lo, p_, 5)) + \
                     sum(fit(t, t + 5, r1["d"]) for t in np.arange(p_, hi, 5))
                if best is None or sc > best[0]:
                    best = (sc, p_)
            r0["to"] = r1["from"] = float(best[1]) if best else (r0["to"] + r1["from"]) / 2
        if runs:
            runs[0]["from"], runs[-1]["to"] = 0.0, n / fr
        for r_ in runs:
            out.append({"cam": k, "from": round(r_["from"], 2), "to": round(r_["to"], 2),
                        "d": round(float(np.median(r_["ds"])), 3), "confidence": "exact" if len(r_["ds"]) >= 2 else "medium",
                        "why": "audio track %d vs desk, %d windows" % (k + 1, len(r_["ds"]))})
    return out


def cmd_measure(a):
    info = probe(a.recording)
    fps, T = info["fps"], info["duration"]
    wd = work_dir(a.recording, a.work)
    if a.tracks:
        if info["naudio"] < 2:
            raise SystemExit("432true: --tracks needs the phones' audio on extra tracks; this file has %d." % info["naudio"])
        tl = {"cams": list(range(1, info["naudio"]))}
        res = measure_tracks(a.recording, info, tl)
    else:
        if not a.obs_log:
            raise SystemExit("432true: give --obs-log (the OBS log covering this recording).")
        if not T:
            T = live_duration(a.obs_log, a.recording)
            log("432true: recording still being written; %s so far (from the OBS log + clock)" % fmt(T))
        tl = obs_timeline(a.obs_log, a.recording, a.cam_scene, a.cam_feed, T)
        log("432true: %d camera segments, %d feed events, angles %s" % (len(tl["segs"]), len(tl["feeds"]), tl["cams"]))
        box = tuple(int(x) for x in a.box.split(",")) if a.box else None
        lags = np.arange(int(-a.max_lag * fps), int(a.max_lag * fps) + 1)
        if a.last:
            # a window only (e.g. mid-show, file still growing): read just that part, don't cache
            t_from = a.start if a.start is not None else max(T - a.last, 0.0)
            ss = max(t_from - a.max_lag - 1, 0.0)
            log("432true: reading %s .. %s" % (fmt(ss), fmt(t_from + a.last)))
            af = audio_features(a.recording, 0, ss=ss, t=t_from + a.last - ss)
            vf = motion_features(a.recording, box, ss=ss, t=t_from + a.last - ss)
            pad = int(round(ss * fps))      # place the window at its true frame numbers
            M = np.concatenate([np.zeros((pad, vf["mot"].shape[1]), np.float16), vf["mot"]])
            res = measure_motion(M, audio_at_frames(af, len(M), fps), tl, fps, len(M) / fps, lags,
                                 t_from=t_from, t_to=t_from + a.last)
        else:
            af = cached(os.path.join(wd, "audio.npz"), lambda: audio_features(a.recording))
            name = "motion_box_%s.npz" % a.box.replace(",", "_") if box else "motion.npz"
            log("432true: picture motion (cached in %s; first run reads the whole video)" % wd)
            vf = cached(os.path.join(wd, name), lambda: motion_features(a.recording, box))
            M = vf["mot"]
            res = measure_motion(M, audio_at_frames(af, len(M), fps), tl, fps, len(M) / fps, lags)
        if a.last:
            for r in res:
                r["note"] = "measured on the last %d s only" % a.last
    print("\n  angle  from        to          on-air   offset   confidence  why")
    for r in res:
        d = "  ----  " if r.get("d") is None else "%+6.2f s" % r["d"]
        oa = r.get("on_air_min")
        print("  cam%-3s %-11s %-11s %5s m  %s  %-10s  %s" % (r["cam"], fmt(r["from"]), fmt(r["to"]), "-" if oa is None else oa,
                                                             d, r["confidence"], r.get("why", "")))
    print("\n  offset > 0: the sound is EARLY on that angle (picture lags). 'fix' slides the picture.")
    print("  ---- = not enough to measure; 'fix' leaves those stretches as they are (edit the JSON to override).")
    out = a.out or os.path.join(wd, "offsets.json")
    json.dump({"recording": os.path.abspath(a.recording), "fps": fps, "offsets": res,
               "obs_log": a.obs_log and os.path.abspath(a.obs_log), "cam_scene": a.cam_scene, "cam_feed": a.cam_feed},
              open(out, "w"), indent=1)
    print("\n  saved: %s" % out)


# ----------------------------------------------------------------------------- plan
def unusable(vf, fps, min_len=0.33):
    """Black or frozen stretches (a phone feed that dropped while on air)."""
    mask = (vf["whole"] < 0.05) | (vf["luma"] < 16)
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if (j - i) / fps >= min_len:
                out.append([(i - 1) / fps, (j + 1) / fps])
            i = j
        else:
            i += 1
    merged = []
    for s, e in out:
        if merged and s - merged[-1][1] < 0.5:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    return merged


def build_plan(segs, offsets, bad, nframes, fps, fade=0.334, long_gap=10.0):
    def d_at(cam, t):
        for o in offsets:
            if o["cam"] == cam and o["from"] <= t < o["to"]:
                return o.get("d") or 0.0
        return 0.0          # not measured: leave that stretch exactly as recorded
    pieces = []
    for i, s in enumerate(segs):
        a, b = s["start"] + (fade if i > 0 else 0), s["end"]
        cuts = {a, b}
        for o in offsets:
            if o["cam"] == s["cam"]:
                cuts |= {x for x in (o["from"], o["to"]) if a < x < b}
        for x, y in bad:
            if y > a and x < b:
                cuts |= {max(a, x), min(b, y)}
        cuts = sorted(cuts)
        for p, q in zip(cuts[:-1], cuts[1:]):
            mid = (p + q) / 2
            if q - p < 0.1 or any(x <= mid < y for x, y in bad):
                continue
            d = d_at(s["cam"], mid)
            if d is None:
                continue
            pieces.append({"cam": s["cam"], "in_a": p, "in_b": q, "d": d, "out_a": p - d, "out_b": q - d})
    pieces.sort(key=lambda p: p["out_a"])
    kept = []
    for p in pieces:
        if kept and p["out_a"] < kept[-1]["out_b"]:
            q = kept[-1]
            m = min(max((p["out_a"] + q["out_b"]) / 2, q["out_a"] + 0.1), p["out_b"] - 0.1)
            q["out_b"], q["in_b"] = m, m + q["d"]
            p["out_a"], p["in_a"] = m, m + p["d"]
            if p["out_b"] - p["out_a"] < 0.1:
                continue
        kept.append(p)
    src = np.full(nframes, -1, np.int64)
    for p in kept:
        k0 = max(int(np.ceil(p["out_a"] * fps - 1e-6)), 0)
        k1 = min(int(np.ceil(p["out_b"] * fps - 1e-6)), nframes)
        if k1 <= k0:
            continue
        ks = np.arange(k0, k1)
        lo = int(np.ceil(p["in_a"] * fps - 1e-6))
        hi = max(lo, int(np.floor(p["in_b"] * fps - 1e-6)))
        src[k0:k1] = np.minimum(np.clip(np.rint(ks + p["d"] * fps).astype(np.int64), lo, hi), nframes - 1)
    holes, k = [], 0
    while k < nframes:
        if src[k] < 0:
            j = k
            while j < nframes and src[j] < 0:
                j += 1
            L = (j - k) / fps
            holes.append({"k0": k, "k1": j, "prev": int(src[k - 1]) if k > 0 else -1,
                          "next": int(src[j]) if j < nframes else -1,
                          "kind": "dissolve" if L < 0.5 else ("sting" if L < long_gap else "ad"), "sec": round(L, 3)})
            k = j
        else:
            k += 1
    return src, holes


# ----------------------------------------------------------------------------- card + render
def make_card(path, text, url, size=(1920, 1080)):
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    BG, CY = (10, 13, 18), (26, 237, 246)
    W, H = size
    c = Image.new("RGB", (W, H), BG)
    if os.path.exists(BRAND_LOGO):
        logo = Image.open(BRAND_LOGO).convert("RGB")
        lh = int(H * 0.685)
        lw = round(logo.width * lh / logo.height)
        logo = logo.resize((lw, lh), Image.LANCZOS)
        m = Image.new("L", (lw, lh), 0)
        f = 60
        ImageDraw.Draw(m).rectangle([f, f, lw - f, lh - f], fill=255)
        c.paste(logo, ((W - lw) // 2, 30), m.filter(ImageFilter.GaussianBlur(f / 2)))
    dr = ImageDraw.Draw(c)

    def font(name, size_):
        for p in ("/usr/share/fonts/truetype/lato/%s.ttf" % name, "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            if os.path.exists(p):
                return ImageFont.truetype(p, size_)
        return ImageFont.load_default()

    def spaced(y, s, fnt, fill, sp):
        ws = [dr.textlength(ch, font=fnt) for ch in s]
        x = (W - sum(ws) - sp * (len(s) - 1)) / 2
        for ch, w in zip(s, ws):
            dr.text((x, y), ch, font=fnt, fill=fill)
            x += w + sp
    if text:
        spaced(808, text, font("Lato-Light", 44), CY, 14)
    if url:
        spaced(880, url, font("Lato-Semibold", 64), (240, 244, 248), 3)
    c.save(path)


def to_yuv(png, w, h):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", png, "-vf",
                          "scale=%d:%d,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p" % (w, h),
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(out, np.uint8)


def render(rec, src, holes, card_png, out, w, h, fps, k_start=0, k_end=None, keys=None, crf=17):
    N = len(src)
    k_end = k_end or N
    FS = w * h * 3 // 2
    card = to_yuv(card_png, w, h)

    def ease(x):
        x = np.clip(x, 0, 1)
        return x * x * x * (x * (6 * x - 15) + 10)
    PRE = {"sting": int(round(0.4 * fps)), "ad": int(round(1.0 * fps))}
    alpha = np.zeros(N, np.float32)
    adref = {}
    for hl in holes:
        if hl["kind"] not in PRE:
            continue
        r = PRE[hl["kind"]]
        a0, a1 = max(hl["k0"] - r, 0), min(hl["k1"] + r, N)
        ks = np.arange(a0, hl["k0"])
        alpha[ks] = np.maximum(alpha[ks], ease((ks - a0 + 1) / (r + 1)))
        alpha[hl["k0"]:hl["k1"]] = 1.0
        ks = np.arange(hl["k1"], a1)
        alpha[ks] = np.maximum(alpha[ks], ease((a1 - ks) / (r + 1)))
        if hl["kind"] == "ad":
            for kk in range(a0, a1):
                adref[kk] = (a0, a1 - a0)
    hole_at = {}
    for hl in holes:
        for kk in range(hl["k0"], hl["k1"]):
            hole_at[kk] = hl

    first = next((int(src[k]) for k in range(k_start, k_end) if src[k] >= 0), 0)
    for hl in holes:
        if hl["k0"] < k_start < hl["k1"] and hl["prev"] >= 0:
            first = min(first, hl["prev"])
    first = max(first - 1, 0)
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", "%.4f" % (first / fps), "-i", rec, "-map", "0:v:0",
                            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], stdout=subprocess.PIPE, bufsize=FS * 4)
    st = {"idx": first - 1}
    cache = {}

    def get(j):
        if j in cache:
            return cache[j]
        if j <= st["idx"]:
            raise RuntimeError("non-monotonic source access %d <= %d" % (j, st["idx"]))
        while st["idx"] < j:
            b = dec.stdout.read(FS)
            if len(b) < FS:
                raise RuntimeError("source video ended at frame %d" % st["idx"])
            st["idx"] += 1
            cache[st["idx"]] = np.frombuffer(b, np.uint8)
            for old in [x for x in cache if x < st["idx"] - 90]:
                del cache[old]
        return cache[j]

    def blend(x, y, t):
        return (x.astype(np.float32) * (1 - t) + y.astype(np.float32) * t + 0.5).astype(np.uint8)

    ad = {"key": None, "gen": None, "i": 0, "last": card}

    def ad_frames(n):
        vf = ("scale=%d:-1,zoompan=z='1+0.05*on/%d':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=%d:s=%dx%d:fps=%g,"
              "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p") % (w * 2, n, n, w, h, fps)
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-loop", "1", "-framerate", "%g" % fps, "-i", card_png, "-vf", vf,
                              "-frames:v", str(n), "-f", "rawvideo", "-"], stdout=subprocess.PIPE, bufsize=FS * 4)
        for _ in range(n):
            b = p.stdout.read(FS)
            yield np.frombuffer(b, np.uint8) if len(b) == FS else card

    def overlay(kk):
        if kk not in adref:
            return card
        a0, n = adref[kk]
        if ad["key"] != a0:
            ad.update(key=a0, gen=ad_frames(n), i=a0 - 1)
        while ad["i"] < kk:
            ad["last"] = next(ad["gen"])
            ad["i"] += 1
        return ad["last"]

    enc = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "%dx%d" % (w, h), "-r", "%g" % fps,
           "-i", "-", "-ss", "%.4f" % (k_start / fps), "-t", "%.4f" % ((k_end - k_start) / fps), "-i", rec,
           "-map", "0:v", "-map", "1:a:0", "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
           "-x264-params", "keyint=%d:min-keyint=%d" % (2 * fps, fps),
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
           "-c:a", "copy", "-movflags", "+faststart"]
    if keys:
        enc += ["-force_key_frames", ",".join("%.4f" % k for k in keys)]
    e = subprocess.Popen(enc + [out], stdin=subprocess.PIPE)
    for k in range(k_start, k_end):
        if src[k] >= 0:
            f = get(int(src[k]))
            if alpha[k] > 0:
                f = blend(f, overlay(k), float(alpha[k]))
        else:
            hl = hole_at[k]
            if hl["kind"] == "dissolve":
                n = hl["k1"] - hl["k0"]
                A_ = get(hl["prev"]) if hl["prev"] >= 0 else card
                B_ = get(hl["next"]) if hl["next"] >= 0 else card
                f = blend(A_, B_, float(ease((k - hl["k0"] + 1) / (n + 1))))
            else:
                f = overlay(k)
        e.stdin.write(f.tobytes())
        if (k - k_start) % 9000 == 0 and k > k_start:
            log("  render: %s of %s" % (fmt((k - k_start) / fps), fmt((k_end - k_start) / fps)))
    e.stdin.close()
    e.wait()
    dec.kill()
    if e.returncode:
        raise SystemExit("432true: encoder failed")


def cmd_fix(a):
    j = json.load(open(a.offsets))
    rec = a.recording or j["recording"]
    info = probe(rec)
    fps = info["fps"]
    obs_log = a.obs_log or j.get("obs_log")
    wd = work_dir(rec, a.work)
    vf = cached(os.path.join(wd, "motion.npz"), lambda: motion_features(rec))
    nframes = len(vf["luma"])
    tl = obs_timeline(obs_log, rec, j.get("cam_scene", a.cam_scene), j.get("cam_feed", a.cam_feed), nframes / fps)
    offs = [o for o in j["offsets"] if o.get("d") is not None]
    src, holes = build_plan(tl["segs"], offs, unusable(vf, fps), nframes, fps, long_gap=a.ad_after)
    kinds = {}
    for hl in holes:
        kinds[hl["kind"]] = kinds.get(hl["kind"], 0) + 1
    log("432true: %d gaps %s, %.1f s covered" % (len(holes), kinds, sum(hl["sec"] for hl in holes)))
    card = a.card or os.path.join(wd, "card.png")
    if not a.card:
        make_card(card, a.card_text, a.card_url, (info["width"], info["height"]))
    keys = None
    if a.songs:
        keys = [round(s["start"] * fps) / fps for s in json.load(open(a.songs))]
    k0 = int(round(a.start * fps)) if a.start is not None else 0
    k1 = int(round(a.end * fps)) if a.end is not None else nframes
    json.dump({"holes": holes}, open(os.path.join(wd, "plan.json"), "w"))
    np.save(os.path.join(wd, "plan_src.npy"), src)
    render(rec, src, holes, card, a.out, info["width"], info["height"], fps, k0, k1, keys)
    print("432true: wrote %s" % a.out)


# ----------------------------------------------------------------------------- songs / split / check
def cmd_songs(a):
    wd = work_dir(a.recording, a.work)
    af = cached(os.path.join(wd, "audio.npz"), lambda: audio_features(a.recording))
    rms, per = af["rms"], int(round(1 / af["hop"]))
    n = len(rms) // per
    r = 10 * np.log10((10 ** (rms[:n * per] / 10)).reshape(n, per).mean(1))
    sub = rms[:n * per].reshape(n, 10, per // 10).mean(2)
    steady = (sub > sub.max(1, keepdims=True) - 10).mean(1)
    k = np.ones(5) / 5
    music = (np.convolve(r, k, mode="same") > a.level) & (np.convolve(steady, k, mode="same") > 0.75)
    runs, i = [], 0
    while i < n:
        if music[i]:
            j = i
            while j < n and music[j]:
                j += 1
            if runs and i - runs[-1][1] < a.bridge:
                runs[-1][1] = j
            else:
                runs.append([i, j])
            i = j
        else:
            i += 1
    runs = [x for x in runs if x[1] - x[0] >= a.min_song]
    T = probe(a.recording)["duration"]
    bounds = [0.0] + [float(min(runs[i - 1][1] + 8, runs[i][0] - 1)) for i in range(1, len(runs))] + [T]
    songs = [{"n": i + 1, "title": "%02d" % (i + 1), "start": bounds[i], "end": bounds[i + 1],
              "music_start": float(runs[i][0]), "music_end": float(runs[i][1])} for i in range(len(runs))]
    for s in songs:
        print("  %2d  %s - %s  (%.1f min)  music from %s" % (s["n"], fmt(s["start"]), fmt(s["end"]),
                                                             (s["end"] - s["start"]) / 60, fmt(s["music_start"])))
    out = a.out or os.path.join(wd, "songs.json")
    json.dump(songs, open(out, "w"), indent=1)
    print("\n  saved: %s   (edit 'title' to name the files)" % out)


def _tc(t, fps):
    f = int(round(t * fps))
    r = int(round(fps))
    return "%02d:%02d:%02d:%02d" % (f // (3600 * r), f // (60 * r) % 60, f // r % 60, f % r)


def cmd_split(a):
    songs = json.load(open(a.songs))
    fps = probe(a.video)["fps"]
    os.makedirs(a.outdir, exist_ok=True)
    for s in songs:
        title = (s.get("title") or "").strip()
        name = "%02d" % s["n"] if title in ("", "%02d" % s["n"]) else "%02d %s" % (s["n"], title)
        name = re.sub(r"[/\\:]", "-", a.prefix + name).strip()
        st, du = round(s["start"] * fps) / fps, round((s["end"] - s["start"]) * fps) / fps
        if a.mp4:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.4f" % st, "-i", a.video, "-t", "%.4f" % du,
                            "-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart",
                            os.path.join(a.outdir, name + ".mp4")], check=True)
        if a.resolve:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.4f" % st, "-i", a.video, "-t", "%.4f" % du,
                            "-map", "0:v:0", "-map", "0:a:0", "-c:v", "dnxhd", "-profile:v", "dnxhr_lb", "-pix_fmt", "yuv422p",
                            "-c:a", "pcm_s24le", "-timecode", _tc(st, fps),
                            os.path.join(a.outdir, name + ".mov")], check=True)
        print("  %s  (%s, %.1f min)" % (name, fmt(st), du / 60))


def cmd_check(a):
    """Every frame from t-before to t+after, labelled with time RELATIVE to t, so if t is the
    sound of a clap, the label on the frame where the hands meet is the offset."""
    t0 = a.at - a.before
    vf = "fps=%g," % a.fps if a.fps else ""
    crop = "crop=%s," % a.crop.replace(",", ":") if a.crop else ""
    cols = 10
    n = int((a.before + a.after) * (a.fps or 30))
    rows = (n + cols - 1) // cols
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % t0, "-i", a.recording, "-t", "%.3f" % (a.before + a.after),
                    "-vf", "%s%sscale=240:-2,drawtext=text='%%{pts\\:flt\\:%.3f}':x=2:y=2:fontsize=16:fontcolor=yellow:"
                           "box=1:boxcolor=black,tile=%dx%d" % (vf, crop, -a.before, cols, rows),
                    "-frames:v", "1", a.out], check=True)
    print("432true: wrote %s  (labels = seconds after %.3f)" % (a.out, a.at))


# ----------------------------------------------------------------------------- safety checks
def _ini(text, section, key):
    m = re.search(r"^\[%s\]\s*$(.*?)(?=^\[|\Z)" % re.escape(section), text, re.M | re.S)
    if not m:
        return None
    k = re.search(r"^%s=(.*)$" % re.escape(key), m.group(1), re.M)
    return k.group(1).strip() if k else None


def cmd_checkobs(a):
    """Read OBS's saved settings: only the desk may reach the stream track; phones on their own
    recorded tracks, never monitored. Exit 1 on any FAIL."""
    base = os.path.expanduser(a.obs_dir)
    g = open(os.path.join(base, "global.ini")).read()
    prof = re.search(r"^ProfileDir=(.*)$", g, re.M).group(1).strip()
    coll = re.search(r"^SceneCollectionFile=(.*)$", g, re.M).group(1).strip()
    ini = open(os.path.join(base, "basic", "profiles", prof, "basic.ini")).read()
    d = json.load(open(os.path.join(base, "basic", "scenes", coll + ".json")))
    out = []

    def res(level, msg):
        out.append((level, msg))
    mode = _ini(ini, "Output", "Mode") or "Simple"
    if mode != "Advanced":
        res("WARN", "Output mode is %s: only Advanced mode records separate tracks" % mode)
    st = int(_ini(ini, "AdvOut", "TrackIndex") or 1)
    rec = int(_ini(ini, "AdvOut", "RecTracks") or 1)
    sbit = 1 << (st - 1)
    res("OK" if st == 1 else "FAIL", "stream sends track %d%s" % (st, "" if st == 1 else " (must be 1, the desk track)"))
    rec_list = [i + 1 for i in range(6) if rec & (1 << i)]
    res("OK" if rec & sbit else "FAIL", "recording writes tracks %s" % rec_list)
    names = {i: _ini(ini, "AdvOut", "Track%dName" % i) for i in rec_list}
    if any(names.values()):
        res("INFO", "track names: " + ", ".join("%d=%s" % (i, n) for i, n in names.items() if n))
    by = {s["name"]: s for s in d["sources"]}
    aux = d.get("AuxAudioDevice1")
    if not aux:
        res("FAIL", "no Mic/Aux device set")
    else:
        dev = aux["settings"].get("device_id")
        res("OK" if dev == a.desk else "FAIL", "Mic/Aux device = %s%s" % (dev, "" if dev == a.desk else " (must be %s, the desk)" % a.desk))
        res("FAIL" if aux.get("muted") else "OK", "Mic/Aux is %s" % ("MUTED" if aux.get("muted") else "unmuted"))
        mx = aux.get("mixers", 255)
        res("OK" if mx & sbit else "FAIL", "desk on the stream track: %s" % ("yes" if mx & sbit else "NO"))
        if mx & rec & ~sbit:
            res("WARN", "desk is also on recorded track(s) %s (keep phone tracks phone-only)" %
                [i + 1 for i in range(6) if mx & rec & ~sbit & (1 << i)])
        res("INFO", "Mic/Aux Sync Offset %d ms" % round(aux.get("sync", 0) / 1e6))
    # everything that can make sound while a camera scene is live
    scre, fre = re.compile(a.scene_name), re.compile(a.feed_name)
    seen = set()

    def walk(name):
        if name in seen or name not in by:
            return
        seen.add(name)
        for it in by[name].get("settings", {}).get("items", []) or []:
            walk(it["name"])
    for nm in by:
        if scre.match(nm):
            walk(nm)
    cands = [(n, by[n]) for n in sorted(seen) if not scre.match(n)]
    for k in ("DesktopAudioDevice1", "DesktopAudioDevice2", "AuxAudioDevice2", "AuxAudioDevice3", "AuxAudioDevice4"):
        if d.get(k):
            cands.append((d[k]["name"] + " (global)", d[k]))
    phone_tracks = {}
    for n, s_ in cands:
        mx, muted = s_.get("mixers", 0), s_.get("muted", False)
        m = fre.match(n)
        if mx & sbit and not muted:
            res("FAIL", "%s is UNMUTED on the stream track: its sound would go out live and into the main recording" % n)
        if m:
            if muted:
                res("WARN", "%s is muted: no phone track gets recorded (the stream is fine)" % n)
            tr = [i + 1 for i in range(6) if mx & rec & ~sbit & (1 << i)]
            if not muted:
                if not tr:
                    res("WARN", "%s is on no recorded track" % n)
                elif len(tr) > 1:
                    res("WARN", "%s is on several tracks %s" % (n, tr))
                else:
                    if tr[0] in phone_tracks:
                        res("WARN", "%s shares track %d with %s" % (n, tr[0], phone_tracks[tr[0]]))
                    phone_tracks[tr[0]] = n
                    if not mx & sbit:
                        res("OK", "%s -> track %d only" % (n, tr[0]))
            if s_.get("monitoring_type", 0) != 0:
                res("FAIL", "%s has audio MONITORING on: OBS plays it out of the monitor device, which can reach the desk" % n)
            for f in s_.get("filters", []) or []:
                if f.get("id") == "async_delay_filter":
                    res("INFO", "%s Video Delay (Async) %s ms" % (n, f.get("settings", {}).get("delay_ms")))
    width = max(len(l) for l, _ in out)
    for l, msg in out:
        print("  %-*s  %s" % (width, l, msg))
    nf = sum(1 for l, _ in out if l == "FAIL")
    print("\n  %s" % ("PASS: only the desk can reach the stream." if not nf else
                       "%d FAIL: fix these in OBS before going live." % nf))
    print("  (OBS saves its settings a moment after a change. If you just changed something, wait a few seconds or restart OBS.)")
    sys.exit(1 if nf else 0)


def cmd_checktracks(a):
    """On a real (test) recording: the desk track has sound, and no phone's audio is inside it."""
    info = probe(a.recording)
    n = info["naudio"]
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                   "stream=index:stream_tags=title", "-of", "json", a.recording],
                                  capture_output=True, text=True).stdout)
    titles = [s.get("tags", {}).get("title", "") for s in j["streams"]]
    SR = 48000

    def track(k):
        return np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-ss", str(a.start), "-i", a.recording,
                                             "-t", str(a.seconds), "-map", "0:a:%d" % k, "-ac", "1", "-ar", str(SR),
                                             "-f", "f32le", "-"], capture_output=True).stdout, np.float32)
    fails = 0
    tr = [track(k) for k in range(n)]
    for k, x in enumerate(tr):
        lv = 10 * np.log10(np.mean(x.astype(np.float64) ** 2) + 1e-12)
        silent = lv < -60
        lab = "FAIL" if (k == 0 and silent) else ("WARN" if silent else "OK")
        fails += lab == "FAIL"
        print("  %-4s  track %d %-26s level %6.1f dBFS%s" % (lab, k + 1, "(%s)" % titles[k] if titles[k] else "", lv,
              "  <- SILENT" if silent else ""))
    if n < 2:
        print("  INFO  only one audio track: nothing to cross-check")

    def whiten(x):
        # flatten the long-term spectrum (and drop < 100 Hz): a digital copy then shows up as one
        # sharp spike at exactly zero offset; two different mics hearing the same room can't do that
        X = np.fft.rfft(x - x.mean())
        mag = np.abs(X)
        k = max(1, int(len(X) * 50 / (SR / 2)))           # smooth over ~50 Hz
        env = np.convolve(mag, np.ones(k) / k, mode="same") + 1e-9
        W = X / env
        W[: int(len(X) * 100 / (SR / 2))] = 0
        return W
    if n >= 2 and len(tr[0]):
        for k in range(1, n):
            m = min(len(tr[0]), len(tr[k]))
            Xw, Yw = whiten(tr[0][:m]), whiten(tr[k][:m])
            cc = np.fft.irfft(Xw * np.conj(Yw), m)
            cc /= np.sqrt((np.abs(Xw) ** 2).sum() * (np.abs(Yw) ** 2).sum()) / m + 1e-12
            L = min(int(0.5 * SR), m // 2 - 1)
            cc = np.concatenate([cc[-L:], cc[:L + 1]])
            lags = np.arange(-L, L + 1)
            r0 = np.abs(cc[np.abs(lags) <= 1]).max()
            null = cc[np.abs(lags) > int(0.001 * SR)]
            sd = 1.4826 * np.median(np.abs(null - np.median(null)))      # robust spread
            z = r0 / (sd + 1e-12)
            leak = z > 12
            fails += leak
            print("  %-4s  track %d's sound inside track 1: %s (spike %.4f, %.0fx the background)" %
                  ("FAIL" if leak else "OK", k + 1, "YES - the same audio is in both tracks (a phone in the desk/stream track, or the desk on a phone track)" if leak else "no", r0, z))
    print("\n  %s" % ("PASS" if not fails else "%d FAIL" % fails))
    sys.exit(1 if fails else 0)


# ----------------------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(prog="432true", description=__doc__.split("\n\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--work", help="cache folder (default ~/.cache/432true/<recording name>)")
    common.add_argument("--cam-scene", default=r"scene 'iPhone Cam (\d)'", help="regex for camera scene names in the OBS log")
    common.add_argument("--cam-feed", default=r"Media Source 'iPhone (\d) feed'", help="regex for the phone feed sources")

    m = sp.add_parser("measure", parents=[common], help="find each angle's offset")
    m.add_argument("recording")
    m.add_argument("--obs-log", help="OBS log that covers the recording (~/.config/obs-studio/logs/...)")
    m.add_argument("--tracks", action="store_true", help="exact mode: phones' own audio is on tracks 2,3,...")
    m.add_argument("--box", help="x,y,w,h region around the performer, for wide shots (e.g. 450,200,896,880)")
    m.add_argument("--max-lag", type=float, default=4.0, help="largest offset to look for, seconds (default 4)")
    m.add_argument("--last", type=float, help="only the last N seconds (with --start) - e.g. mid-show after a reconnect")
    m.add_argument("--start", type=float, help="start of the window for --last, seconds into the recording")
    m.add_argument("--out", help="offsets JSON (default in the cache folder)")
    m.set_defaults(fn=cmd_measure)

    f = sp.add_parser("fix", parents=[common], help="re-time the picture, fill gaps with the 432 Bleu card")
    f.add_argument("offsets", help="offsets JSON from 'measure' (edit 'd' values to override)")
    f.add_argument("--recording")
    f.add_argument("--obs-log")
    f.add_argument("--out", required=True)
    f.add_argument("--card", help="your own 1920x1080 PNG for the gaps (default: the 432 Bleu card)")
    f.add_argument("--card-text", default="LIVE CONCERTS ONLINE")
    f.add_argument("--card-url", default="432bleu.com")
    f.add_argument("--ad-after", type=float, default=10.0, help="gaps longer than this (s) get the slow-zoom ad")
    f.add_argument("--songs", help="songs JSON: put keyframes on song starts so 'split' can cut without re-encoding")
    f.add_argument("--start", type=float, help="preview: start (s)")
    f.add_argument("--end", type=float, help="preview: end (s)")
    f.set_defaults(fn=cmd_fix)

    s = sp.add_parser("songs", parents=[common], help="find song starts and ends")
    s.add_argument("recording")
    s.add_argument("--level", type=float, default=-38, help="music level threshold, dBFS (default -38)")
    s.add_argument("--bridge", type=float, default=6, help="join pauses shorter than this (s)")
    s.add_argument("--min-song", type=float, default=45, help="ignore blocks shorter than this (s)")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_songs)

    x = sp.add_parser("split", help="cut a (fixed) show into per-song files")
    x.add_argument("video")
    x.add_argument("--songs", required=True)
    x.add_argument("--outdir", required=True)
    x.add_argument("--prefix", default="")
    x.add_argument("--mp4", action="store_true", help="share copies (no re-encode; cuts on keyframes)")
    x.add_argument("--resolve", action="store_true", help="DNxHR LB + PCM .mov with timecode (free Resolve on Linux)")
    x.set_defaults(fn=cmd_split)

    c = sp.add_parser("check", help="frame sheet around a moment, for checking sync by eye")
    c.add_argument("recording")
    c.add_argument("--at", type=float, required=True, help="time of the sound (s)")
    c.add_argument("--before", type=float, default=0.5)
    c.add_argument("--after", type=float, default=2.5)
    c.add_argument("--fps", type=float, help="sample rate of the sheet (default: every frame)")
    c.add_argument("--crop", help="w,h,x,y crop of the source")
    c.add_argument("--out", default="432true-check.jpg")
    c.set_defaults(fn=cmd_check)

    o = sp.add_parser("checkobs", help="SAFETY: only the desk can reach the stream; phones on their own tracks")
    o.add_argument("--obs-dir", default="~/.config/obs-studio")
    o.add_argument("--desk", default="ui24_main", help="the desk's audio device name (default ui24_main)")
    o.add_argument("--scene-name", default=r"^iPhone Cam \d$", help="regex: camera scene names")
    o.add_argument("--feed-name", default=r"^iPhone (\d) feed$", help="regex: phone feed source names")
    o.set_defaults(fn=cmd_checkobs)

    k = sp.add_parser("checktracks", help="SAFETY: on a test recording, no phone audio inside the desk track")
    k.add_argument("recording")
    k.add_argument("--start", type=float, default=0.0)
    k.add_argument("--seconds", type=float, default=60.0)
    k.set_defaults(fn=cmd_checktracks)

    a = ap.parse_args()
    if a.cmd == "split" and not (a.mp4 or a.resolve):
        a.mp4 = a.resolve = True
    a.fn(a)


if __name__ == "__main__":
    main()
