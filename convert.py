#!/usr/bin/env python3
"""bloggie3d/convert.py — convert a video into a Sony Bloggie MHS-FS3 playable clip.

The FS3 native format (cloned from a real camera recording MA300008.MP4):
  container : MP4, major brand MSNV (compat MSNV,mp42,isom), moov before mdat
  video     : H.264 Main@L4.0, 1920x1080, 29.97 fps (30000/1001), yuv420p
              3D = side-by-side, left-eye in left 960px, right-eye in right 960px
  audio     : AAC-LC, 48 kHz, stereo
  metadata  : top-level 'PROF' uuid box + a 'USMT' uuid box in each track (Sony)
  thumbnail : MA3xxxxx.THM = 160x120 baseline JPEG
  naming    : MA3xxxxx.MP4 in MP_ROOT/101ANV01   (3D clips use the MA3 prefix)

This produces a byte-structure match to native files: it transcodes with ffmpeg,
then rewrites the ftyp brand and injects the Sony PROF/USMT boxes, fixing the
stco chunk offsets so the file stays valid.

MODES (how the 3D frame is built):
  sbs       source is ALREADY side-by-side (full- or half-width) -> fit to 1920x1080
  halfsbs   alias of sbs for half-width (anamorphic) SxS sources
  lr        two separate files (--left / --right) -> stacked side-by-side
  flat3d    a 2D source duplicated to both eyes (NO real depth; a flat image in 3D mode)
  2d        a plain 2D HD clip (uses the MAH prefix) for normal (non-3D) playback

Nothing here writes to the camera by itself; you pass an output folder. Point it at
the camera's MP_ROOT/101ANV01 to install, or at a local folder to inspect first.
"""
import argparse, os, re, struct, subprocess, sys, tempfile, datetime, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(HERE, "templates")

W, H = 1920, 1080
FPS = "30000/1001"
VRATE, VMAX, VBUF = "12M", "16M", "8M"
X264_EXTRA = ""   # extra x264 options appended to the defaults (testing / tuning)
ENCODER = "x264cli"  # default: patched x264 (bin/x264-bloggie) — the only one the FS3 decodes
                    # "x264" (stock libx264) and "vaapi" (GPU) are kept for experiments
VAAPI_DEVICE = "/dev/dri/renderD128"

# ---------- ffmpeg helpers ----------

def _run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)

def have(tool):
    return shutil.which(tool) is not None

def build_filter(mode):
    """Return an ffmpeg -filter_complex that outputs a 1920x1080 frame [v]."""
    if mode in ("sbs", "halfsbs"):
        # source already carries both eyes across the width: just fit to 1920x1080
        return f"[0:v]scale={W}:{H}:force_original_aspect_ratio=disable,setsar=1[v]"
    if mode == "flat3d":
        # 2D -> same image in both 960-wide halves (flat, no depth)
        return (f"[0:v]scale=960:{H}:force_original_aspect_ratio=decrease,"
                f"pad=960:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,split=2[l][r];"
                f"[l][r]hstack=inputs=2,scale={W}:{H},setsar=1[v]")
    if mode == "2d":
        return (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1[v]")
    raise ValueError(mode)

def transcode(src, out_mp4, mode, left=None, right=None, start=None, dur=None):
    vf = build_filter(mode)
    cmd = ["ffmpeg", "-hide_banner", "-y"]
    if start: cmd += ["-ss", str(start)]
    if mode == "lr":
        if not (left and right):
            raise SystemExit("lr mode needs --left and --right")
        cmd += ["-i", left, "-i", right]
        vf = (f"[0:v]scale=960:{H},setsar=1[l];[1:v]scale=960:{H},setsar=1[r];"
              f"[l][r]hstack=inputs=2,scale={W}:{H},setsar=1[v]")
        amap = ["-map", "0:a?"]
    else:
        cmd += ["-i", src]
        amap = ["-map", "0:a?"]
    if dur: cmd += ["-t", str(dur)]
    cmd += ["-filter_complex", vf, "-map", "[v]"] + amap
    # Match the FS3's native encoder (from MA300008 SPS/PPS + per-frame NAL types):
    #   Main@4.0, CABAC, no B-frames, no weighted pred, HRD/VBV + pic-timing VUI,
    #   IDR every 30 frames and a plain (non-IDR) I-frame at 15, so every 15-frame
    #   chunk starts with an I-frame. The firmware's GOP check rejects IDR-every-15
    #   ("file error"); IDR-every-30 with P at 15 is accepted but plays black.
    # x264 only makes non-IDR I-frames with open-gop, which it disables unless
    # bframes>0, so: bframes=1 with b-bias=-100 (no B-frame is ever chosen). That also
    # gives pic_order_cnt_type=0 and max_num_reorder_frames=1, like the camera.
    # chroma-qp-offset=2 cancels x264's psy -2, giving chroma_qp_index_offset=0 like
    # the camera (its decoder ignores the field -> green picture); weightb=0 gives
    # weighted_bipred_idc=0.
    x264 = ("ref=1:bframes=1:b-adapt=1:b-bias=-100:b-pyramid=none:open-gop=1:"
            "weightp=0:weightb=0:chroma-qp-offset=2:cabac=1:keyint=15:min-keyint=15:scenecut=0:"
            "nal-hrd=vbr:pic-struct=1:force-cfr=1:aud=1")
    if mode != "2d":
        x264 += ":frame-packing=3"  # side-by-side; the muxer repeats it on every frame
    if X264_EXTRA:
        x264 += ":" + X264_EXTRA    # later options override earlier ones
    # Native files carry the real recording time in mvhd/tkhd/mdhd (camera local
    # time). ffmpeg writes 0 (= 1904) without this, and the camera shows no date.
    stamp = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if ENCODER == "x264cli":
        return _transcode_x264cli(cmd, out_mp4, mode, stamp, src or left, start, dur)
    if ENCODER == "vaapi":
        # GPU (AMD VCE via VAAPI): a fixed-function encoder like the camera's own.
        # g=15 + idr_interval=1 gives IDR every 30 and a plain I-frame at 15.
        i = cmd.index("-filter_complex")
        cmd[i+1] = cmd[i+1][:-3] + f",fps={FPS},format=nv12,hwupload[v]"
        cmd[1:1] = ["-vaapi_device", VAAPI_DEVICE]
        cmd += [
            "-map_metadata", "-1", "-metadata", f"creation_time={stamp}",
            "-c:v", "h264_vaapi", "-profile:v", "main", "-level", "40", "-coder", "cabac",
            "-g", "15", "-idr_interval", "1", "-bf", "0", "-aud", "1",
            "-rc_mode", "VBR", "-b:v", VRATE, "-maxrate", VMAX, "-bufsize", VBUF,
            "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            out_mp4,
        ]
        _run(cmd)
        return
    cmd += [
        "-map_metadata", "-1", "-metadata", f"creation_time={stamp}",
        "-c:v", "libx264", "-profile:v", "main", "-level", "4.0",
        "-pix_fmt", "yuv420p", "-r", FPS, "-g", "15",
        "-force_key_frames", "expr:eq(mod(n,30),0)", "-forced-idr", "1",
        "-x264-params", x264,
        "-b:v", VRATE, "-maxrate", VMAX, "-bufsize", VBUF,
        "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        out_mp4,
    ]
    _run(cmd)

def _find_x264():
    """Patched x264 for this OS/CPU: bin/x264-bloggie-<System>-<machine> (made by
    build_x264.sh), then bin/x264-bloggie, then x264-bloggie on PATH."""
    import platform
    tag = f"{platform.system()}-{platform.machine()}"        # e.g. Darwin-arm64, Linux-x86_64
    for p in (os.path.join(HERE, "bin", f"x264-bloggie-{tag}"),
              os.path.join(HERE, "bin", "x264-bloggie"),
              shutil.which("x264-bloggie") or ""):
        if p and os.access(p, os.X_OK):
            try:
                if subprocess.run([p, "--version"], capture_output=True, timeout=10).returncode == 0:
                    return p
            except OSError:      # e.g. a Linux binary on macOS: "Exec format error"
                continue
    raise SystemExit(f"no working patched x264 for {tag}; run tools/bloggie3d/build_x264.sh first")

X264_BIN = None   # resolved on first use (see _find_x264)
TWO_PASS = False      # two-pass rate control (same size, better bit distribution, ~2x time)
AQ_STRENGTH = None    # None = aq off (proven); e.g. 0.5 = gentle adaptive quantisation (testing)
PARTITIONS = "i4x4"   # proven: P16x16 + skip; "i4x4,p8x8" needs the p8x8-patched x264 (testing)

def _probe_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 3600.0

def _transcode_x264cli(cmd, out_mp4, mode, stamp, src, start, dur):
    """Encode with the patched x264 CLI (bin/x264-bloggie): intra prediction limited to
    V/H/DC (no Plane, no diagonal 4x4) like the FS3's own encoder, whose decoder can
    reconstruct nothing else. qpfile forces the camera's frame types: IDR every 30,
    plain I at 15. Inter blocks P16x16 + skip only (camera never uses 16x8/8x16)."""
    global X264_BIN
    X264_BIN = X264_BIN or _find_x264()
    tmp = os.path.dirname(out_mp4)
    y4m_cmd = list(cmd)
    i = y4m_cmd.index("-filter_complex")
    y4m_cmd[i+1] = y4m_cmd[i+1][:-3] + f",fps={FPS},format=yuv420p[v]"
    y4m_cmd = [c for c in y4m_cmd if c != "0:a?"]
    while "-map" in y4m_cmd[y4m_cmd.index("[v]")+1:]:
        k = y4m_cmd.index("-map", y4m_cmd.index("[v]"))
        del y4m_cmd[k:k+2]
    y4m_cmd += ["-an", "-f", "yuv4mpegpipe", "-strict", "-1", "-"]

    secs = float(dur) if dur else _probe_duration(src)
    nfr = int(secs * 30000 / 1001) + 60
    qpfile = os.path.join(tmp, "frames.qp")
    with open(qpfile, "w") as f:
        for n in range(0, nfr, CHUNK_FRAMES):
            f.write(f"{n} {'I' if n % 30 == 0 else 'i'}\n")   # I = IDR, i = non-IDR I
    es = os.path.join(tmp, "video.264")
    kb = lambda s: str(int(float(s.rstrip("Mk")) * (1000 if s.endswith("M") else 1)))
    x264 = [X264_BIN, "--demuxer", "y4m", "--profile", "main", "--level", "4.0",
            "--ref", "1", "--bframes", "1", "--b-adapt", "1", "--b-bias", "-100",
            "--b-pyramid", "none", "--keyint", "30", "--min-keyint", "30", "--scenecut", "0",
            "--qpfile", qpfile, "--partitions", PARTITIONS, "--weightp", "0", "--no-weightb",
            *(["--aq-mode", "1", "--aq-strength", str(AQ_STRENGTH)] if AQ_STRENGTH else ["--aq-mode", "0"]),
            "--chroma-qp-offset", "2",
            "--bitrate", kb(VRATE), "--vbv-maxrate", kb(VMAX), "--vbv-bufsize", kb(VBUF),
            "--nal-hrd", "vbr", "--pic-struct", "--force-cfr", "--aud",
            "--fps", FPS, "--sar", "1:1", "--quiet"]
    if mode != "2d":
        x264 += ["--frame-packing", "3"]
    if X264_EXTRA:
        x264 += X264_EXTRA.split()

    def run_pass(extra, out):
        p1 = subprocess.Popen(y4m_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p2 = subprocess.run(x264 + extra + ["-o", out, "-"], stdin=p1.stdout)
        p1.stdout.close(); p1.wait()
        if p2.returncode != 0:
            raise SystemExit("x264-bloggie failed")

    if TWO_PASS:   # same file size, bits moved from easy scenes to hard ones
        stats = os.path.join(tmp, "x264.stats")
        run_pass(["--pass", "1", "--stats", stats], os.devnull)
        run_pass(["--pass", "2", "--stats", stats], es)
    else:
        run_pass([], es)
    mux = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate", FPS, "-i", es]
    if start: mux += ["-ss", str(start)]
    mux += ["-i", src, "-map", "0:v", "-map", "1:a?"]
    if dur: mux += ["-t", str(dur)]
    mux += ["-c:v", "copy", "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k",
            "-ar", "48000", "-ac", "2", "-map_metadata", "-1",
            "-metadata", f"creation_time={stamp}", "-video_track_timescale", "30000",
            "-movflags", "+faststart", out_mp4]
    _run(mux)

# ---------- MP4 box surgery: brand + Sony PROF/USMT + stco fix ----------

def _boxes(buf, start, end):
    o = start
    while o + 8 <= end:
        sz = int.from_bytes(buf[o:o+4], "big")
        typ = buf[o+4:o+8]
        if sz == 1:
            sz = int.from_bytes(buf[o+8:o+16], "big")
        if sz < 8 or o + sz > end:
            break
        yield o, sz, typ
        o += sz

def _patch_stco(moov: bytearray, delta: int):
    """Add delta to every stco/co64 entry inside moov (relative buffer)."""
    def walk(start, end):
        for o, sz, typ in _boxes(moov, start, end):
            if typ in (b"trak", b"mdia", b"minf", b"stbl"):
                walk(o+8, o+sz)
            elif typ == b"stco":
                n = int.from_bytes(moov[o+12:o+16], "big")
                p = o + 16
                for _ in range(n):
                    v = int.from_bytes(moov[p:p+4], "big") + delta
                    moov[p:p+4] = v.to_bytes(4, "big")
                    p += 4
            elif typ == b"co64":
                n = int.from_bytes(moov[o+12:o+16], "big")
                p = o + 16
                for _ in range(n):
                    v = int.from_bytes(moov[p:p+8], "big") + delta
                    moov[p:p+8] = v.to_bytes(8, "big")
                    p += 8
    walk(8, len(moov))  # start inside the moov box, at its children

_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf", b"udta"}
# boxes ffmpeg emits that the native FS3 files do not have, and a simple on-camera
# parser rejects (-> "file error" / blue screen): AAC sample-group boxes, and the
# encoder's udta tag at moov level.
_DROP_ANYWHERE = {b"sgpd", b"sbgp"}

def _tpl(name):
    return open(os.path.join(TPL, name), "rb").read()

def _fix_avcc(avcc):
    """avcC with each PPS rewritten to deblocking_filter_control_present_flag=0
    (the slice headers are rewritten to match). Unchanged for native streams."""
    c = avcc[8:]
    out = bytearray(c[:5]); nsps = c[5] & 0x1F; out.append(c[5]); p = 6
    if _TRANSPLANT:
        sps = _tpl("sps_native.bin")
        out[1:4] = sps[1:4]   # profile / compatibility / level bytes mirror the SPS
    for _ in range(nsps):
        ln = int.from_bytes(c[p:p+2], "big")
        if _TRANSPLANT:
            sps = _tpl("sps_native.bin")   # the camera's own SPS (VUI/HRD as it expects)
            out += len(sps).to_bytes(2, "big") + sps
        else:
            out += c[p:p+2] + bytes([_HS.norm_ref_idc(c[p+2])]) + c[p+3:p+2+ln]
        p += 2 + ln
    npps = c[p]; out.append(npps); p += 1
    for _ in range(npps):
        ln = int.from_bytes(c[p:p+2], "big")
        pps = _HS.rewrite_pps(c[p+2:p+2+ln]); out += len(pps).to_bytes(2, "big") + pps
        p += 2 + ln
    out += c[p:]
    return (8+len(out)).to_bytes(4, "big") + b"avcC" + bytes(out)

def _fix_stsd(box):
    """Rebuild the sample descriptions the way the FS3 writes them.
    avc1: native visual header + OUR avcC + Sony '3DDS' uuid (the 3D marker; ffmpeg
          drops it and adds pasp/btrt instead).
    mp4a: the native AAC-LC 48 kHz stereo entry verbatim (compact esds lengths;
          ffmpeg's 0x808080 padded lengths trip the camera's parser)."""
    ent = 16
    esz, et = int.from_bytes(box[ent:ent+4], "big"), box[ent+4:ent+8]
    entry = box[ent:ent+esz]
    if et == b"avc1":
        avcc = None
        for o, sz, t in _boxes(entry, 86, len(entry)):
            if t == b"avcC":
                avcc = entry[o:o+sz]
        if avcc is None:
            raise SystemExit("no avcC in video stsd")
        avcc = _fix_avcc(avcc)
        body = _tpl("avc1_header.bin")[8:] + avcc + _tpl("avc1_uuid_3DDS.bin")
        entry = (8+len(body)).to_bytes(4, "big") + b"avc1" + body
    elif et == b"mp4a":
        entry = _tpl("mp4a_entry.bin")
    payload = b"\x00\x00\x00\x00" + (1).to_bytes(4, "big") + entry
    return (8+len(payload)).to_bytes(4, "big") + b"stsd" + payload

def _fix_leaf(typ, box):
    if typ == b"stsd":
        return _fix_stsd(box)
    if typ == b"hdlr":
        kind = box[16:20].decode("latin1")
        if kind in ("vide", "soun"):
            return _tpl(f"hdlr_{kind}.bin")   # "Video/Sound Media Handler"
    if typ == b"tkhd":
        b = bytearray(box); b[9:12] = b"\x00\x00\x07"  # enabled|in_movie|in_preview
        return bytes(b)
    return box

def _rebuild(children, parent, usmt):
    """Recursively re-emit a container's child boxes, dropping the non-native ones,
    rewriting stsd/hdlr/tkhd natively and appending the Sony USMT box to each trak."""
    out = bytearray()
    for o, sz, typ in _boxes(children, 0, len(children)):
        box = children[o:o+sz]
        if typ in _DROP_ANYWHERE:
            continue
        if typ == b"udta" and parent == b"moov":
            continue
        if typ not in _CONTAINERS:
            box = _fix_leaf(typ, box)
        if typ in _CONTAINERS:
            body = _rebuild(box[8:], typ, usmt)
            if typ == b"trak":
                body += usmt
            box = (8+len(body)).to_bytes(4, "big") + typ + bytes(body)
        out += box
    return out

def sonyize(in_mp4, out_mp4):
    """Rewrite ftyp->MSNV, strip non-native boxes, inject PROF (top) + USMT (per
    trak), and fix stco offsets so the file stays valid."""
    ftyp_tpl = open(os.path.join(TPL, "ftyp_MSNV.bin"), "rb").read()
    prof = open(os.path.join(TPL, "uuid_PROF.bin"), "rb").read()
    usmt = open(os.path.join(TPL, "trak_uuid_USMT.bin"), "rb").read()
    buf = open(in_mp4, "rb").read()

    top = list(_boxes(buf, 0, len(buf)))
    kinds = [t for _, _, t in top]
    if b"ftyp" not in kinds or b"moov" not in kinds:
        raise SystemExit("unexpected MP4 layout (no ftyp/moov)")
    moov_o, moov_sz, _ = next(b for b in top if b[2] == b"moov")
    mdat_o = next(b[0] for b in top if b[2] == b"mdat")
    ftyp_o = next(b[0] for b in top if b[2] == b"ftyp")
    if not (ftyp_o < moov_o < mdat_o):
        raise SystemExit("need faststart layout ftyp<moov<mdat")

    moov = buf[moov_o:moov_o+moov_sz]
    body = _rebuild(moov[8:], b"moov", usmt)
    new_moov = bytearray((8+len(body)).to_bytes(4, "big") + b"moov" + bytes(body))

    # stco entries are absolute file offsets into mdat; the bytes before 'rest'
    # (old moov end onward) become ftyp+PROF+new_moov, so shift by that difference.
    new_pre = len(ftyp_tpl) + len(prof) + len(new_moov)
    delta = new_pre - (moov_o + moov_sz)
    _patch_stco(new_moov, delta)

    rest = buf[moov_o+moov_sz:]  # free/mdat...
    with open(out_mp4, "wb") as f:
        f.write(ftyp_tpl)
        f.write(prof)
        f.write(new_moov)
        f.write(rest)

# ---------- native-layout muxer ----------
# The FS3 player (firmware 'isodemux') checks interleave mode and GOP alignment
# (fmt_isodemux_chk_itlc_mode / chk_gop_match). A native file stores exactly ONE
# video GOP (15 frames) per chunk, followed by one chunk of the audio covering the
# same time span, alternating; mdat starts at byte 0x8000; movie timescale 90000.
# ffmpeg's interleave (many small irregular chunks) fails those checks, even with
# the camera's own streams. So we lay the file out ourselves.

MOVIE_TS = 90000
MDAT_ALIGN = 0x8000
CHUNK_FRAMES = 15

def _u32(b, o):
    return int.from_bytes(b[o:o+4], "big")

def _read_trak(buf, start, end):
    info = {"elst_mt": 0}
    def walk(s, e):
        for o, sz, t in _boxes(buf, s, e):
            if t in (b"mdia", b"minf", b"stbl", b"edts"):
                walk(o+8, o+sz)
            elif t == b"hdlr":
                info["kind"] = buf[o+16:o+20].decode("latin1")
            elif t == b"mdhd":
                info["ts"] = _u32(buf, o+28) if buf[o+8] == 1 else _u32(buf, o+20)
            elif t == b"elst":
                if _u32(buf, o+12) >= 1 and buf[o+8] == 0:
                    mt = int.from_bytes(buf[o+20:o+24], "big", signed=True)
                    info["elst_mt"] = max(mt, 0)
            elif t == b"stsz":
                fixed, n = _u32(buf, o+12), _u32(buf, o+16)
                info["sizes"] = [fixed]*n if fixed else [_u32(buf, o+20+4*i) for i in range(n)]
            elif t == b"stco":
                n = _u32(buf, o+12); info["chunks"] = [_u32(buf, o+16+4*i) for i in range(n)]
            elif t == b"co64":
                n = _u32(buf, o+12)
                info["chunks"] = [int.from_bytes(buf[o+16+8*i:o+24+8*i], "big") for i in range(n)]
            elif t == b"stsc":
                n = _u32(buf, o+12)
                info["stsc"] = [(_u32(buf, o+16+12*i), _u32(buf, o+20+12*i)) for i in range(n)]
            elif t == b"stts":
                n = _u32(buf, o+12); d = []
                for i in range(n):
                    d += [_u32(buf, o+20+8*i)] * _u32(buf, o+16+8*i)
                info["durs"] = d
            elif t == b"stss":
                n = _u32(buf, o+12); info["sync"] = [_u32(buf, o+16+4*i) for i in range(n)]
            elif t == b"ctts":
                info["has_ctts"] = True
    walk(start+8, end)
    # absolute file offset of every sample
    offs, si = [], 0
    for ci, co in enumerate(info["chunks"], start=1):
        spc = next(n for first, n in reversed(info["stsc"]) if first <= ci)
        p = co
        for _ in range(spc):
            offs.append(p); p += info["sizes"][si]; si += 1
    info["offs"] = offs
    return info

def _stsc_box(counts):
    ents, prev = [], None
    for i, c in enumerate(counts, start=1):
        if c != prev:
            ents.append((i, c, 1)); prev = c
    body = b"\x00\x00\x00\x00" + len(ents).to_bytes(4, "big") + b"".join(
        a.to_bytes(4, "big") + b.to_bytes(4, "big") + c.to_bytes(4, "big") for a, b, c in ents)
    return (8+len(body)).to_bytes(4, "big") + b"stsc" + body

def _stco_box(offsets):
    body = b"\x00\x00\x00\x00" + len(offsets).to_bytes(4, "big") + b"".join(
        o.to_bytes(4, "big") for o in offsets)
    return (8+len(body)).to_bytes(4, "big") + b"stco" + body

def _elst_box(seg_dur, media_time):
    body = (b"\x00\x00\x00\x00" + (1).to_bytes(4, "big") + seg_dur.to_bytes(4, "big")
            + media_time.to_bytes(4, "big") + (0x00010000).to_bytes(4, "big"))
    return (8+len(body)).to_bytes(4, "big") + b"elst" + body

def _stsz_box(sizes):
    body = b"\x00\x00\x00\x00" + (0).to_bytes(4, "big") + len(sizes).to_bytes(4, "big") + b"".join(
        s.to_bytes(4, "big") for s in sizes)
    return (8+len(body)).to_bytes(4, "big") + b"stsz" + body

def _stts_box(count, delta):
    body = (b"\x00\x00\x00\x00" + (1).to_bytes(4, "big") + count.to_bytes(4, "big")
            + delta.to_bytes(4, "big"))
    return (8+len(body)).to_bytes(4, "big") + b"stts" + body

def _ctts_box(count, offset):
    body = (b"\x00\x00\x00\x00" + (1).to_bytes(4, "big") + count.to_bytes(4, "big")
            + offset.to_bytes(4, "big"))
    return (8+len(body)).to_bytes(4, "big") + b"ctts" + body

def _sei_first_type(nal):
    p, t = 1, 0
    while p < len(nal) and nal[p] == 0xFF:
        t += 255; p += 1
    return t + (nal[p] if p < len(nal) else 0)

try:
    from bloggie3d import h264slice as _HS
except ImportError:  # run as a script, whatever the folder is called (also under python3 -I)
    sys.path.insert(0, HERE)
    import h264slice as _HS
_PARAMS = None   # (sps, pps) of the stream being muxed, for slice-header rewriting
_TRANSPLANT = False  # replace the stream's SPS + timing SEIs with the camera's own
_SEI_BP = None; _SEI_PT = None; _SEI_PT_BP = None

def _native_timing(idx):
    """The camera's buffering-period / pic-timing SEIs for frame idx (15-frame cycle)."""
    global _SEI_BP, _SEI_PT, _SEI_PT_BP
    if _SEI_BP is None:
        _SEI_BP = _tpl("sei_0_buffering.bin")
        _SEI_PT = [_tpl(f"sei_1_timing_{k:02d}.bin") for k in range(15)]
        _SEI_PT_BP = _tpl("sei_1_timing_bp.bin")
    k = idx % CHUNK_FRAMES
    out = []
    if k == 0:
        out.append(_SEI_BP)
    out.append(_SEI_PT[0] if idx == 0 else (_SEI_PT_BP if k == 0 else _SEI_PT[k]))
    return out

def _params_from_avcc(moov):
    i = moov.find(b"avcC")
    if i < 0:
        return None
    c = moov[i+4:]
    nsps = c[5] & 0x1F; p = 6; sps = None
    for _ in range(nsps):
        ln = int.from_bytes(c[p:p+2], "big"); sps = sps or c[p+2:p+2+ln]; p += 2 + ln
    npps = c[p]; p += 1; pps = None
    for _ in range(npps):
        ln = int.from_bytes(c[p:p+2], "big"); pps = pps or c[p+2:p+2+ln]; p += 2 + ln
    return _HS.parse_sps(sps), _HS.parse_pps(pps)

_SEI_FP = None   # native frame_packing_arrangement SEI (type 45, side-by-side)
_SEI_RP = None   # native recovery_point SEI (type 6)
_SEI_ORDER = {0: 1, 1: 2, 6: 3, 45: 4}   # buffering, pic_timing, recovery, frame packing

_RETARGET = None    # {"fn_bits": 4, "poc_bits": 4} when slices must be re-targeted
_LAST_IDR = 0

def _filter_video(sample, stereo=True, idx=None):
    """Shape each access unit like the FS3 encoder:
    AUD, SEI(0 buffering)(1 pic timing)(6 recovery)(45 frame packing, every frame),
    then the slice. Drops x264's version-string SEI (payload 5). When transplanting
    the camera's SPS, also drops in-band SPS/PPS and the source's timing/recovery
    SEIs, adds the camera's, and (if needed) re-targets frame_num / POC in every slice.
    On native data this reproduces the input byte for byte."""
    global _SEI_FP, _SEI_RP, _LAST_IDR
    if _SEI_FP is None:
        _SEI_FP, _SEI_RP = _tpl("sei_45_frame_packing.bin"), _tpl("sei_6_recovery.bin")
    raw, p = [], 0
    while p + 4 <= len(sample):
        ln = int.from_bytes(sample[p:p+4], "big"); nal = sample[p+4:p+4+ln]; p += 4 + ln
        if nal:
            raw.append(nal)
    idr = any((n[0] & 0x1F) == 5 for n in raw)
    if idr and idx is not None:
        _LAST_IDR = idx
    retarget = None
    if _RETARGET and idx is not None:
        k = idx - _LAST_IDR      # native: frame_num = k mod 16, POC lsb = 2k mod 16
        retarget = {"frame_num": k % (1 << _RETARGET["fn_bits"]), "fn_bits": _RETARGET["fn_bits"],
                    "poc_lsb": (2*k) % (1 << _RETARGET["poc_bits"]), "poc_bits": _RETARGET["poc_bits"]}
    nals, has_rp = [], False
    for nal in raw:
        t = nal[0] & 0x1F
        if t in (7, 8):
            continue              # parameter sets live in avcC only, as on the camera
        if t == 6:
            st = _sei_first_type(nal)
            if st in (5, 45):
                continue          # x264 version SEI dropped; frame packing re-added
            if _TRANSPLANT and st in (0, 1, 6):
                continue          # replaced by the camera's own SEIs below
            if st == 6:
                has_rp = True
        if t in (1, 5) and _PARAMS:
            # FS3 decoder stalls on MMCO and misreads slices when the PPS signals
            # explicit deblocking fields; rewrite headers losslessly the native way
            nal = _HS.rewrite_slice(nal, *_PARAMS, retarget=retarget)
        nals.append(nal)
    if _TRANSPLANT and idx is not None:
        nals += _native_timing(idx)
        if idx % CHUNK_FRAMES == 0:
            nals.append(_SEI_RP)  # camera: recovery point on every I-frame (0, 15, 30...)
    elif idr and not has_rp:
        nals.append(_SEI_RP)
    if stereo:
        nals.append(_SEI_FP)
    def key(n):
        t = n[0] & 0x1F
        if t == 9: return 0
        if t == 6: return _SEI_ORDER.get(_sei_first_type(n), 5)
        return 6
    nals.sort(key=key)  # stable
    # The FS3 encoder pads the last slice with 0-3 zero bytes so every access unit is a
    # multiple of 4 bytes (all native samples are); its decoder appears to rely on it.
    size = sum(4 + len(n) for n in nals)
    pad = -size % 4
    if pad:
        for j in range(len(nals) - 1, -1, -1):
            if nals[j][0] & 0x1F in (1, 5):
                nals[j] = nals[j] + b"\x00" * pad
                break
    return b"".join(len(n).to_bytes(4, "big") + n for n in nals)

def _stss_box(idrs):
    body = b"\x00\x00\x00\x00" + len(idrs).to_bytes(4, "big") + b"".join(
        i.to_bytes(4, "big") for i in idrs)
    return (8+len(body)).to_bytes(4, "big") + b"stss" + body

def _is_idr(sample):
    """AVCC (4-byte length) sample: True if its first slice NAL is IDR (type 5)."""
    p = 0
    while p + 5 <= len(sample):
        ln = int.from_bytes(sample[p:p+4], "big")
        t = sample[p+4] & 0x1F
        if t in (1, 5):
            return t == 5
        p += 4 + ln
    return False

# order the FS3 writes stbl children in (its parser may read them in sequence)
_STBL_ORDER = [b"stsd", b"stts", b"ctts", b"stsc", b"stsz", b"stco", b"co64", b"stss"]

def _to_v0(box, typ):
    """Version-1 (64-bit times/durations) mvhd/tkhd/mdhd -> the version-0 layout the
    FS3 writes. Newer ffmpeg (e.g. Homebrew 7.x on macOS) may emit version 1."""
    if box[8] != 1:
        return box
    flags = box[9:12]
    ct = int.from_bytes(box[12:20], "big") & 0xFFFFFFFF
    mt = int.from_bytes(box[20:28], "big") & 0xFFFFFFFF
    if typ == b"tkhd":
        tid, res = box[28:32], box[32:36]
        dur = min(int.from_bytes(box[36:44], "big"), 0xFFFFFFFF)
        body = (b"\x00" + flags + ct.to_bytes(4, "big") + mt.to_bytes(4, "big") + tid + res
                + dur.to_bytes(4, "big") + box[44:])
    else:  # mvhd / mdhd: timescale(4) duration(8) then the rest
        ts = box[28:32]
        dur = min(int.from_bytes(box[32:40], "big"), 0xFFFFFFFF)
        body = (b"\x00" + flags + ct.to_bytes(4, "big") + mt.to_bytes(4, "big") + ts
                + dur.to_bytes(4, "big") + box[40:])
    return (8 + len(body)).to_bytes(4, "big") + typ + body

def _native_rebuild(children, parent, ctx, kind=None):
    out = bytearray()
    items = list(_boxes(children, 0, len(children)))
    if parent == b"stbl":
        items.sort(key=lambda x: _STBL_ORDER.index(x[2]) if x[2] in _STBL_ORDER else 99)
    for o, sz, typ in items:
        box = children[o:o+sz]
        if typ in (b"mvhd", b"tkhd", b"mdhd"):
            box = _to_v0(box, typ)
        if typ in _DROP_ANYWHERE or (typ == b"udta" and parent == b"moov"):
            continue
        if typ == b"trak":
            i = box.find(b"hdlr")  # handler_type sits 12 bytes after the type field
            k = box[i+12:i+16].decode("latin1") if i >= 0 else None
            body = _native_rebuild(box[8:], typ, ctx, k) + ctx["usmt"]
            box = (8+len(body)).to_bytes(4, "big") + typ + bytes(body)
        elif typ in _CONTAINERS:
            body = _native_rebuild(box[8:], typ, ctx, kind)
            box = (8+len(body)).to_bytes(4, "big") + typ + bytes(body)
        elif typ == b"mvhd":
            b = bytearray(box)
            if b[8] != 0: raise SystemExit("mvhd v1 not supported")
            b[20:24] = MOVIE_TS.to_bytes(4, "big"); b[24:28] = ctx["mv_dur"].to_bytes(4, "big")
            box = bytes(b)
        elif typ == b"tkhd":
            b = bytearray(_fix_leaf(typ, box))
            if b[8] != 0: raise SystemExit("tkhd v1 not supported")
            b[28:32] = ctx[kind]["tk_dur"].to_bytes(4, "big")
            b[42:44] = b"\x00\x00"  # alternate_group 0 (ffmpeg sets 1 on audio)
            box = bytes(b)
        elif typ == b"elst":
            box = _elst_box(ctx[kind]["tk_dur"], ctx[kind]["mt"])
        elif typ == b"stsc":
            box = ctx[kind]["stsc"]
        elif typ in (b"stco", b"co64"):
            box = ctx[kind]["stco"]
        elif typ == b"stss" and "stss" in ctx.get(kind, {}):
            box = ctx[kind]["stss"]
        elif typ == b"stsz" and "stsz" in ctx.get(kind, {}):
            box = ctx[kind]["stsz"]
        elif typ == b"stts":
            box = ctx.get(kind, {}).get("stts", box)
            if "ctts_add" in ctx.get(kind, {}):
                box = box + ctx[kind]["ctts_add"]  # native order: stts, ctts
        elif typ == b"mdhd" and "md_dur" in ctx.get(kind, {}):
            b = bytearray(box)          # version 0 here (_to_v0 ran above)
            b[24:28] = min(ctx[kind]["md_dur"], 0xFFFFFFFF).to_bytes(4, "big")
            box = bytes(b)
        else:
            box = _fix_leaf(typ, box)
        out += box
    return out

def nativemux(in_mp4, out_mp4):
    """Re-lay an ffmpeg MP4 (H.264 + AAC) the way the FS3 records:
    ftyp MSNV, uuid PROF, moov (90 kHz, native stsd/hdlr/tkhd, USMT per trak),
    free padding, mdat at 0x8000 holding [GOP video chunk][its audio chunk]..."""
    ftyp = _tpl("ftyp_MSNV.bin"); prof = _tpl("uuid_PROF.bin"); usmt = _tpl("trak_uuid_USMT.bin")
    with open(in_mp4, "rb") as f:
        head = f.read(64*1024*1024)  # moov is at the front (faststart)
    top = list(_boxes(head, 0, len(head)))
    moov_o, moov_sz, _ = next(b for b in top if b[2] == b"moov")
    moov = head[moov_o:moov_o+moov_sz]
    traks = {}
    for o, sz, t in _boxes(moov, 8, len(moov)):
        if t == b"trak":
            ti = _read_trak(moov, o, o+sz)
            traks[ti["kind"]] = ti
    v, a = traks.get("vide"), traks.get("soun")
    if not v: raise SystemExit("no video track")
    global _PARAMS, _TRANSPLANT
    _PARAMS = _params_from_avcc(moov)
    # Some encoders (VAAPI) put a different SPS/PPS in-band than in avcC; the slices
    # follow the in-band one, so prefer it when the first sample carries it.
    with open(in_mp4, "rb") as src:
        src.seek(v["offs"][0]); s0 = src.read(v["sizes"][0])
    ib_sps = ib_pps = None; p = 0
    while p + 4 <= len(s0):
        ln = int.from_bytes(s0[p:p+4], "big"); nal = s0[p+4:p+4+ln]; p += 4 + ln
        if nal and (nal[0] & 0x1F) == 7 and ib_sps is None: ib_sps = nal
        if nal and (nal[0] & 0x1F) == 8 and ib_pps is None: ib_pps = nal
    if ib_sps and ib_pps:
        _PARAMS = (_HS.parse_sps(ib_sps), _HS.parse_pps(ib_pps))
    # Use the camera's own SPS + timing SEIs (its decoder assumes their field layout)
    # when the stream isn't already the camera's and its slices parse identically.
    nat_sps = _tpl("sps_native.bin")
    i = moov.find(b"avcC"); c = moov[i+4:]; ln = int.from_bytes(c[6:8], "big")
    own_sps = c[8:8+ln]
    global _RETARGET, _LAST_IDR
    nat = _HS.parse_sps(nat_sps); own = _PARAMS[0] if _PARAMS else None
    same_pic = own is not None and all(own[k] == nat[k] for k in
                                       ("mb_w", "mb_h", "frame_mbs_only", "profile"))
    _TRANSPLANT = own_sps != nat_sps and same_pic
    _RETARGET = ({"fn_bits": nat["log2_frame_num"], "poc_bits": nat["log2_poc_lsb"]}
                 if _TRANSPLANT and not _HS.slice_compatible(own, nat) else None)
    _LAST_IDR = 0
    if own_sps != nat_sps and not _TRANSPLANT:
        print("warning: stream picture size/profile differs from the camera's; keeping its SPS")
    # group samples like the FS3: a video chunk every 15 frames (~0.5 s), then the
    # audio whose start time falls in that span
    nfr = len(v["sizes"])
    gop_starts = list(range(0, nfr, CHUNK_FRAMES)) + [nfr]
    vt, t_end, groups, ai, at_ = 0, [], [], 0, 0
    vtimes = [0]
    for d in v["durs"]:
        vtimes.append(vtimes[-1]+d)
    for g in range(len(gop_starts)-1):
        s0, s1 = gop_starts[g], gop_starts[g+1]
        last = g == len(gop_starts)-2
        end_sec = vtimes[s1] / v["ts"]
        a0 = ai
        if a:
            while ai < len(a["sizes"]) and (last or at_ / a["ts"] < end_sec):
                at_ += a["durs"][ai]; ai += 1
        groups.append((s0, s1, a0, ai))

    # stss lists true IDR frames only (native: every 30), chunks still break at each
    # key/I-frame group (native: every 15)
    idrs = []
    with open(in_mp4, "rb") as src:
        for s0, _s1, _a0, _a1 in groups:
            src.seek(v["offs"][s0])
            if _is_idr(src.read(min(v["sizes"][s0], 65536))):
                idrs.append(s0 + 1)
    if not idrs:
        idrs = [1]

    # cleaned video sample sizes (pass 1); the data itself is re-filtered on write
    with open(in_mp4, "rb") as src:
        vsz = []
        for i in range(nfr):
            src.seek(v["offs"][i]); vsz.append(len(_filter_video(src.read(v["sizes"][i]), idx=i)))
    add_ctts = not v.get("has_ctts")
    fdur = v["durs"][0] if v["durs"] else 1001
    # The FS3 writes a perfectly constant frame duration (stts = one entry of 1001).
    # ffmpeg's rounding leaves an occasional 1002; normalise when the stream is CFR.
    srt = sorted(v["durs"]); med = srt[len(srt)//2] if srt else 1001
    cfr = bool(srt) and srt[0] >= med - 1 and srt[-1] <= med + 1
    if cfr:
        fdur = med

    # sizes of the new boxes don't depend on offsets, so build them once with dummy
    # offsets to measure, then for real
    def build(vchunks, achunks):
        ctx = {"usmt": usmt, "mv_dur": 0}
        for kind, ti, chunks, cnts in (("vide", v, vchunks, [g[1]-g[0] for g in groups]),
                                      ("soun", a, achunks, [g[3]-g[2] for g in groups if g[3] > g[2]])):
            if not ti: continue
            dur = nfr * fdur if (kind == "vide" and cfr) else sum(ti["durs"])
            tk = round(dur * MOVIE_TS / ti["ts"])
            mt = ti["elst_mt"] if kind == "vide" else 0
            ctx[kind] = {"stsc": _stsc_box(cnts), "stco": _stco_box(chunks), "tk_dur": tk, "mt": mt,
                         "md_dur": dur}
            if kind == "vide":
                if cfr:
                    ctx[kind]["stts"] = _stts_box(nfr, fdur)
                ctx[kind]["stss"] = _stss_box(idrs)
                ctx[kind]["stsz"] = _stsz_box(vsz)
                if add_ctts:  # native: every sample +1 frame, edit list skips 1 frame
                    ctx[kind]["ctts_add"] = _ctts_box(nfr, fdur)
                    ctx[kind]["mt"] = fdur
            ctx["mv_dur"] = max(ctx["mv_dur"], tk)
        body = _native_rebuild(moov[8:], b"moov", ctx)
        return (8+len(body)).to_bytes(4, "big") + b"moov" + bytes(body)

    nv = len(groups); na = sum(1 for g in groups if g[3] > g[2])
    hdr_len = len(ftyp) + len(prof) + len(build([0]*nv, [0]*na))
    mdat_at = MDAT_ALIGN
    while mdat_at - hdr_len < 8:
        mdat_at += MDAT_ALIGN
    payload = sum(vsz) + (sum(a["sizes"]) if a else 0)
    if mdat_at + 8 + payload > 0xFFFFFFFF:
        raise SystemExit("output would exceed 4 GB (FAT32 / 32-bit offsets); trim the clip")
    pos = mdat_at + 8; vch, ach = [], []
    for s0, s1, a0, a1 in groups:
        vch.append(pos); pos += sum(vsz[s0:s1])
        if a1 > a0:
            ach.append(pos); pos += sum(a["sizes"][a0:a1])
    new_moov = build(vch, ach)
    assert len(ftyp)+len(prof)+len(new_moov) == hdr_len

    with open(in_mp4, "rb") as src, open(out_mp4, "wb") as out:
        out.write(ftyp); out.write(prof); out.write(new_moov)
        free = mdat_at - hdr_len
        out.write(free.to_bytes(4, "big") + b"free" + b"\x00"*(free-8))
        out.write((8+payload).to_bytes(4, "big") + b"mdat")
        def copy(ti, i0, i1, filt=None):
            for i in range(i0, i1):
                src.seek(ti["offs"][i]); data = src.read(ti["sizes"][i])
                out.write(filt(data, idx=i) if filt else data)
        for s0, s1, a0, a1 in groups:
            copy(v, s0, s1, _filter_video)
            if a1 > a0: copy(a, a0, a1)

# ---------- thumbnail ----------

def make_thm(src_mp4, out_thm, at=0.5):
    """160x120 baseline JPEG from a representative frame (whole SbS frame scaled)."""
    tmp = out_thm + ".tmp.jpg"
    _run(["ffmpeg", "-hide_banner", "-y", "-ss", str(at), "-i", src_mp4,
          "-frames:v", "1", "-vf", "scale=160:120", "-q:v", "3", tmp],
         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.replace(tmp, out_thm)

# ---------- naming ----------

def next_name(dest_dir, prefix):
    mx = 0
    pat = re.compile(rf"^{prefix}(\d{{5}})\.MP4$", re.I)
    if os.path.isdir(dest_dir):
        for n in os.listdir(dest_dir):
            m = pat.match(n)
            if m:
                mx = max(mx, int(m.group(1)))
    return f"{prefix}{mx+1:05d}"

# ---------- orchestration ----------

# video bitrate presets (average, peak, VBV buffer). The FS3 records at ~9-12 Mbit/s.
QUALITY = {
    "high":     ("12M", "16M", "8M"),   # ~5.5 GB per hour
    "standard": ("8M",  "12M", "8M"),   # ~3.7 GB per hour
    "long":     ("4M",  "6M",  "4M"),   # ~1.9 GB per hour
}
MAX_FILE = 3_900_000_000     # FAT32 per-file limit is 4 GiB; keep a margin

def estimate_bytes(secs, vrate):
    v = float(vrate.rstrip("M")) * 1e6
    return int(secs * (v + 128e3) / 8 * 1.02)

def fit_quality(secs, budget):
    """Highest bitrate (capped at the 'high' preset) whose estimated size fits budget."""
    v = (budget / 1.02 * 8 / max(secs, 1) - 128e3) / 1e6
    v = max(1.0, min(12.0, v * 0.97))
    if v >= 12.0:
        return QUALITY["high"]
    return (f"{v:.2f}M", f"{min(16.0, v*1.5):.2f}M", f"{min(8.0, max(2.0, v)):.2f}M")

def convert(src, dest_dir, mode="sbs", left=None, right=None, start=None, dur=None,
            name=None, keep_temp=False, sony=True, progress=print, quality=None):
    """quality: "high" | "standard" | "long" | "fit" (largest that fits the 4 GB file
    limit and the free space) | None (keep the current VRATE/VMAX/VBUF)."""
    global VRATE, VMAX, VBUF
    if not have("ffmpeg"):
        raise SystemExit("ffmpeg not found (sudo apt install ffmpeg)")
    prefix = "MAH" if mode == "2d" else "MA3"
    os.makedirs(dest_dir, exist_ok=True)
    def _secs(t):   # "90", "1:30", "00:01:30.5" -> seconds
        parts = [float(x) for x in str(t).split(":")]
        return sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
    total = _probe_duration(src or left)
    secs = float(dur) if dur else max(1.0, total - (_secs(start) if start else 0.0))
    secs = min(secs, max(1.0, total - (_secs(start) if start else 0.0)))
    free = shutil.disk_usage(dest_dir).free
    if quality == "fit":
        VRATE, VMAX, VBUF = fit_quality(secs, min(MAX_FILE, int(free * 0.95)))
    elif quality:
        VRATE, VMAX, VBUF = QUALITY[quality]
    est = estimate_bytes(secs, VRATE)
    progress(f"      {secs/60:.1f} min at {VRATE}bit/s -> about {est/1e9:.2f} GB "
             f"(free on target: {free/1e9:.2f} GB)")
    if est > MAX_FILE:
        raise SystemExit(f"estimated {est/1e9:.1f} GB exceeds the camera's 4 GB per-file limit; "
                         "choose a lower quality, 'fit', or trim the clip")
    if est > free:
        raise SystemExit(f"estimated {est/1e9:.1f} GB but only {free/1e9:.1f} GB free on the target")
    name = name or next_name(dest_dir, prefix)
    out_mp4 = os.path.join(dest_dir, name + ".MP4")
    out_thm = os.path.join(dest_dir, name + ".THM")

    tmpdir = tempfile.mkdtemp(prefix="bloggie3d_")
    raw = os.path.join(tmpdir, "raw.mp4")
    try:
        progress(f"[1/3] transcoding -> {W}x{H} H.264 Main@4.0 ({mode}) ...")
        transcode(src, raw, mode, left=left, right=right, start=start, dur=dur)
        if sony:
            progress("[2/3] native FS3 layout (GOP interleave, Sony boxes) ...")
            nativemux(raw, out_mp4)
        else:
            progress("[2/3] plain MP4 (no Sony boxes) ...")
            shutil.copyfile(raw, out_mp4)
        progress("[3/3] building 160x120 thumbnail ...")
        make_thm(raw, out_thm)  # from the clean transcode (always decodable)
    finally:
        if not keep_temp:
            shutil.rmtree(tmpdir, ignore_errors=True)
    progress(f"done: {out_mp4}")
    return out_mp4, out_thm

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", nargs="?", help="input video (omit only for lr mode)")
    ap.add_argument("-o", "--out", required=True, help="output folder (e.g. the camera's MP_ROOT/101ANV01)")
    ap.add_argument("-m", "--mode", default="sbs",
                    choices=["sbs", "halfsbs", "lr", "flat3d", "2d"])
    ap.add_argument("--left"); ap.add_argument("--right")
    ap.add_argument("--start", help="trim start, e.g. 00:01:30")
    ap.add_argument("--dur", help="duration seconds (good for a short test)")
    ap.add_argument("--name", help="force output name (e.g. MA300050)")
    ap.add_argument("--keep-temp", action="store_true")
    ap.add_argument("--no-sony", action="store_true", help="skip the Sony MSNV/PROF/USMT boxes")
    ap.add_argument("-q", "--quality", default="fit", choices=["high", "standard", "long", "fit"],
                    help="bitrate preset; 'fit' = best that fits 4 GB / free space (default)")
    a = ap.parse_args()
    convert(a.source, a.out, mode=a.mode, left=a.left, right=a.right,
            start=a.start, dur=a.dur, name=a.name, keep_temp=a.keep_temp,
            sony=not a.no_sony, quality=a.quality)

if __name__ == "__main__":
    main()
