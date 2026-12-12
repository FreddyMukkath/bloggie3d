# Sony Bloggie 3D (MHS-FS3): working notes

My lab notes from 2026-11-29/30, lightly cleaned up. The story version is [ARTICLE.md](ARTICLE.md).
Clip numbers are the camera's own file numbers (`MA3000NN.MP4`).

USB `054c:0513`, USB 2.0 high-speed, mass storage only (Bulk-Only, SCSI). No MTP/PTP/DFU interface.

## Drives (two drives on one USB connection)
| LUN | sg | Size | Label | INQUIRY |
|---|---|---|---|---|
| 0 | sg2 | 15015936 × 512 B (7.2 GiB) | `BLOGGIE` (recordings) | `Sony MHS 1.00` + extra text `MEMORY_CARD` |
| 1 | sg3 | 614400 × 512 B (300 MiB) | `BLOGGIE_SW` (PC software, handbook, `SH_INFO`) | `Sony MHS 1.00` |

## SCSI probe (2026-11-29, `scsiprobe.py`: a read-only probe with a command whitelist)
- Works: INQUIRY, TEST UNIT READY, REQUEST SENSE, READ CAPACITY(10), MODE SENSE(6/10).
- Fails with ILLEGAL REQUEST, asc 24 ("invalid field in CDB"): VPD pages (even 00/80/83), REPORT LUNS,
  REPORT SUPPORTED OPCODES, READ BUFFER.
- It returns asc 24 even for commands it doesn't implement at all (rather than asc 20, "unknown command"), so error
  replies can't be used to find hidden Sony commands.
- The settings data is a fixed table: current, changeable, default and saved replies are byte-identical,
  pages 01 02 03 07 08 09 0A 0B 0C, and nothing can be changed. Nothing hidden there.
- `1.00` is the USB-storage interface revision, not necessarily the camera firmware version.

## Files of interest
- `BLOGGIE_SW/SH_INFO/SHARE_INFO.XML`: the camera's Share menu. The personal tag names are `==` + base64 text
  ("My Best Friend", "My Team", "Mom and Dad", "My Loved Ones"); logos are 200×42 JPEGs.
  Renaming tags / swapping logos is a low-risk mod.
- `BLOGGIE_SW/conf/Installer.ini`: update URL on sonycreativesoftware.com (dead).
- 3D stills are `.MPO`; `MA3*.MP4` are probably 3D video and `MAH*.MP4` ordinary 2D HD (ftyp `MSNV`).

## Sony firmware update page (Z0005455, 30/06/2011)
- Latest FS3/FS3K firmware: **1.09** (1.06→1.07 "file compatibility, HDMI"; 1.07→1.09 "user interface").
  File `MHS-FS3.bin`. Download needs the EULA tick-box on the Sony UK page.
- **Hidden firmware-version screen:** with the camera off, press ON/OFF, then press and hold **Movie** while the
  "bloggie" logo shows. The version appears next to the zoom bar for about 4 s.
- **Menu option:** Settings → **LUN Settings** = Single / Multiple (Single hides `BLOGGIE_SW`).
- **Update mechanism:** copy `MHS-FS3.bin` to the root of the `BLOGGIE` drive, eject, then power the camera off and
  on. It flashes automatically (about 30 s) and turns off. So the loader looks for a file on power-on: no
  Sony commands and no PC updater.
- ⚠️ Never leave a `.bin` in the `BLOGGIE` root: the camera will flash it at the next power-on.

## Firmware file (downloaded 2026-11-29)
- `MHS-FS3.bin`: 27,187,200 bytes, Last-Modified 28 Jun 2011, MD5 `9a9b5041a18c8784228630d5fc7926ee`
  (matches the server ETag), SHA-256 `c9449ed3…85eafb`. Source: Sony Imaging's download server (d-imaging.sony.co.jp).
- First look: Ambarella camera chip. The file has a section table at offset 0x80 and a USB download loader
  ("USB download Version 0.1", built 10 Jun 2011). It checks a magic number, length, CRC32, version number and
  version date, and holds a NAND partition table ("ptb"). Version string `1.09.00`; board string `SDV5095S`.

## Firmware teardown (1.09, 2026-11-29)
SoC = **Ambarella A5S**. Image sensor = **Sony IMX072** CMOS. Board string `SDV5095S`.
Six sections, each with a 32-byte Ambarella header (crc, ver, date=2011-06-10, len, load_addr, flag,
magic 0xA324EB90):
| # | load | size | what |
|---|---|---|---|
| 0 | 0x00000000 | 2 KB | bootstrap (bst) |
| 1 | 0xc0000000 | 148 KB | **AMBOOT bootloader** |
| 2 | 0xc00a0000 | 40 KB | small loader/kernel |
| 3 | 0xc0100000 | 5.9 MB | main application code |
| 4 | 0x00000000 | 17 MB | resource FS (57 files, table at 0x8e0, 0x80/entry) |
| 5 | 0xc29fffb0 | 2.5 MB | DSP microcode |

### Tinkering leads
- **AMBOOT serial console**: bootloader prints `amboot> ` and has commands `boot`, `hotboot`, `netboot`,
  `sn` (serial number), and "Download binary image to target memory address over UART". So UART pads on
  the PCB + interrupt boot = full console (dump/flash NAND, boot custom). This is the real way in. Baud not
  yet confirmed (`AMBOOT_UART_19200 is not set` suggests the default is not 19200).
- **USB webcam (UVC) code path present** but not a marketed FS3 feature: strings `BULK native WEBCAM`,
  `ENABLE_PCCAM_PIPE=y`, `ENABLE_PCCAM_STREAM=y`, `usb_start_encode(): usb webcam`. Possible hidden PC-cam mode,
  likely tied to the `LUN Settings` menu (`box_lun_setting.sel`). Worth testing from the menu first.
- **DSP supports more modes than the UI exposes**: 1080i50/60, 1080p24/25/30, 720p50/60, and high frame rates
  (100/120/200/240 fps strings). Exposing these would need app-code (section 3) changes — deep RE.
- Region/language is a "Destination" index, noted as encrypted ("After encryption Destination index").
- UI is editable via resource files: `strings.bin` (menu text), `bitmaps.bin`, `fonts.bin`, `Startup.pcm`
  (boot sound), startup JPEG — low-risk cosmetic mods if repacked correctly.

### Reflash safety (not done)
Loader verifies magic, length, CRC32 (Ambarella variant, not stock), version number and version date before
writing NAND. Any modified `MHS-FS3.bin` must satisfy all of these. **Do not** place a `.bin` on the BLOGGIE
drive unless intending to flash — the camera flashes it on next power-on. Dump NAND via AMBOOT first.

## UNLOCKED: hidden UVC webcam mode (confirmed 2026-11-29)
The FS3 has a working, undocumented **USB webcam** mode. Triggered on-device (via LUN Settings / the USB-mode
screen, toggled live on the camera). In this mode it re-enumerates under a **different product ID**:
- Normal: `054c:0513`, interface class 08 Mass Storage (a drive).
- Webcam: `054c:0514`, interface class 14 Video → kernel binds `uvcvideo` ("Found UVC 1.00 device MHS-FS3").
  Shows up as a standard webcam at `/dev/video2` (name "MHS-FS3"), no drivers needed.

Webcam formats (v4l2 `--list-formats-ext`): **MJPEG only**, 320×240 / 640×480 / **1280×720**, each at
**5/10/15/20/25/30 fps**. A genuine 720p30 USB webcam Sony never advertised.
**Test capture succeeded** 2026-11-29: a real 1280×720 JPEG frame
(ffmpeg `-f v4l2 -input_format mjpeg -video_size 1280x720 -i /dev/video2`). Picture is dim/noisy in low light
(small sensor, no gain control exposed) but valid — image quality controls not yet explored via `v4l2-ctl -L`.

Capture tools: `v4l-utils` + `ffmpeg`. The node was `/dev/video2` here (name "MHS-FS3").
Capture frame: `ffmpeg -f v4l2 -input_format mjpeg -video_size 1280x720 -i /dev/video2 -frames:v 1 out.jpg`
Live view: `ffplay /dev/video2` or VLC `v4l2:///dev/video2`.

## Feasibility: "3D movie player from a USB stick in the port" (assessed 2026-11-29)
**USB-host route: not feasible.** The USB port + firmware are device-only. No host/OTG/EHCI/OHCI/VBUS
strings anywhere (sec1 only has device-side "talk to Host"; sec3 host-search hits were all SDRAM/board-name
noise). To read a stick plugged INTO the camera you'd need (a) a hardware mod providing VBUS 5V + OTG wiring
(a battery camera doesn't output VBUS on that port) AND (b) a USB-host + MSC-initiator + FAT mount stack that
simply isn't in the firmware — major RE/dev, high brick risk. Flashing alone can't "enable" what isn't built.

**But it's already a 3D player from internal memory.** Confirmed decode path: H.264/AVC + AAC, MP4 demux,
**3D Side-By-Side** display on the glasses-free panel (parallax_adjust) and HDMI 3D (SBS only). So the realistic
"3D movie player", needing **zero flashing**:
- Transcode any 3D clip to the FS3's own format: H.264 SBS MP4, AAC audio, Sony MSNV container, DCF naming
  (`MP_ROOT/101ANV01/MAH0xxxx.MP4` + matching `.THM`), copied to the BLOGGIE drive in mass-storage mode.
- Play like its own recordings, in 3D. The "medium" is the internal memory loaded over USB, not a port stick.
- Limits: only its decoder's profiles/resolutions (≈720p-class SBS); SBS halves per-eye horizontal res. Test 1 file.

## 3D player converter (built 2026-11-29)
`convert.py` (CLI) + `gui.py` (Tkinter GUI). Turns a video into a Bloggie-playable
MA3xxxxx.MP4 + MA3xxxxx.THM by cloning MA300008's exact format:
- transcode (ffmpeg) to H.264 Main@L4.0, 1920x1080, 29.97fps, yuv420p + AAC-LC 48k stereo, faststart;
- rewrite ftyp->MSNV and inject the real Sony PROF (top) + USMT (per-trak) uuid boxes, fixing stco offsets
  (`templates/`, lifted from MA300008);
- make a 160x120 JPEG THM; auto-number MA3xxxxx (MAH for 2D mode); auto-detect the camera mount.
Modes: sbs | halfsbs | lr (two files) | flat3d (2D duplicated, no depth) | 2d (MAH).
Validated on host: output decodes cleanly, SbS preserved, structure matches native. Test clip written to
camera as MA300009.MP4 (synthetic "BLOGGIE 3D TEST" with parallax).

**FINALISED encoder settings (default in convert.py)** — first camera test froze because the A5S hardware
decoder rejects fancy H.264. Native MA300008 SPS/PPS = Main@L4.0, CABAC, **ref=1, bframes=0, GOP=15,
weighted_pred=0**, I-P-P-P only. convert.py now uses exactly that
(`-x264-params ref=1:bframes=0:weightp=0:cabac=1:keyint=15:min-keyint=15:scenecut=0:aud=0 -g 15`).
Re-verified on-camera MA300009 matches native bit-fields. GUI defaults: mode=sbs, output auto-set to the
detected camera folder.

**Likely cause of my earlier failure (years ago):** missing Sony PROF/USMT/MSNV metadata + probably High profile
(firmware has an "Unsupported Profile" check) and/or "bitrate out of spec"; NOT the 2GB size and not the THM.

## 3D player investigation — status 2026-11-29 (clips 09–63)
Container/stream now matches native exactly: native GOP-interleaved layout (15-frame
chunks, mdat@0x8000, 90 kHz, native stsd w/ 3DDS, hdlr/tkhd/elst/ctts/stss), real timestamps, camera's own
SPS transplanted + PPS normalised (no deblock fields, chroma offset 0), MMCO stripped, idr_pic_id 0,
nal_ref_idc 1, frame_num/POC retargeted (GPU), camera's own SEI 0/1/6/45 per frame, frames padded to 4 B.
Proven on camera: native streams through our muxer play (26, 58); a grey x264 clip plays fully (47).
**Still failing:** any real picture content from x264 or AMD VCE (VAAPI) — even a single GPU IDR (57) — the
DSP's hardware recon fails (live lens view / black, then hang). Macroblock-type stats: camera uses P16x16,
P8x8, skip, I16x16, I4x4 only (never 16x8/8x16); GPU uses a strict subset and still fails ⇒ the DSP only
handles the intra coding its own encoder emits (prediction modes / residual details not identified).
Firmware evidence (`fwmap.py`, a capstone string-to-function mapper, on sec3 @0xc0100000; DSP ucode strings in sec5): isodemux parses slice
headers (chk_gop_match: 1 I + (M-1) B in first M frames; chk_itlc_mode), DSP asserts `!mm_ctrl`, POC type
subset, pic_struct, bytes_consumed%32; recon block logs only "VDEC::Recon failed".
AVI: gallery lists .AVI (no 3D badge); H.264-in-AVI = file error; MJPEG 1080p AVI crashes/powers off player.
**Intra-mode finding (patched ffmpeg 6.1.1 per-MB logger, not included):** the camera's I-slices use
ONLY V/H/DC for I16x16, ONLY V/H/DC for I4x4 (never the 6 diagonal modes), ONLY DC/H/V chroma (never
Plane); mb QP deltas within ±7. x264 and AMD VCE use Plane + all 9 I4x4 modes ⇒ the DSP recon can't
reconstruct them. Fix: patched x264 (`bin/x264-bloggie-intra.patch`)
with those mode tables trimmed; converter ENCODER="x264cli" pipes y4m into it, qpfile forces IDR@30 /
non-IDR I@15 (min-keyint 30), partitions i4x4 (inter = P16x16 + skip), aq off. Output verified: modes
V/H/DC only, NAL-type pattern identical to native, SPS/PPS identical, headers identical except QP.
**RESULT 2026-11-29: clips 64 (blinds), 65 (gradient), 66 (still) PLAY on the camera** — first converted
footage to decode. (65's "orange box" was never in the test source: drawbox ignored the moving x.)
Converter defaults now: ENCODER="x264cli", quality "fit" (≤12 Mbit/s, sized to the 4 GB FAT32 file
limit and free space; GUI has a Quality menu). Speed: with nasm installed (2026-11-29) x264-bloggie is rebuilt
with assembly: a 4 s 1080p clip converts in 4.7 s (was 13 s) ≈ real time, so a 2 h film ≈ 2 h. Mode
restriction re-verified on the asm build (0 plane/diagonal modes in ~800k MBs). Clip 67 (asm build) confirmed
playing on the camera 2026-11-30.


**Portability (2026-11-30):** `build_x264.sh` builds the patched x264 for the current OS/CPU from the bundled
source snapshot (src/x264-master.tar.bz2, sha256 b5989ad7…) → bin/x264-bloggie-<System>-<machine>; convert.py picks it automatically.
macOS guide: [SETUP-macOS.md](SETUP-macOS.md). Camera detected at /Volumes/BLOGGIE on macOS.
First full film (90 min, 23.976 fps) converting with quality=fit ≈5.4 Mbit/s ≈3.8 GB.


**First full film evaluated (2026-11-30, MA300068, 90.2 min):**
- Encode ~60 fps (2x real time); writing 3.73 GB to the camera ran at ~1.6 MB/s (~40 min, the camera's flash).
- File complete after an unclean disconnect (boxes end exactly at EOF; full decode: 0 errors). FAT reported
  "not properly unmounted" - always eject before unplugging.
- Quality vs source (aligned, 1080p): SSIM 0.957-0.993, PSNR 37-48 dB at 5.36 Mbit/s (quality=fit).
- A/V: constant +21 ms audio offset (AAC priming) across the whole film, no drift.
- Format: 2.85 M sampled MBs, 0 plane/diagonal modes; SPS/PPS identical to camera; native NAL pattern.
- Bugs found and fixed: last ~10 s of audio lost (ffmpeg -shortest, removed); occasional 1002-tick frame
  (stts now a single 1001 entry like the camera); size estimate ignored --start.

## Quirk
- A read of LUN 1 timed out after 30 seconds and the camera reset its USB connection (17:18). It recovered by itself.

## Still possible
1. Reverse-engineer a Sony Bloggie firmware updater offline (Ghidra) to learn the private SCSI commands. Don't
   send unknown Sony commands blind: some may start a firmware update or erase.
2. Teardown: UART pads, read the NAND/SPI chip with a programmer.
