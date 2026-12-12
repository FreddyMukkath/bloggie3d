# The camera that could only read its own handwriting

*How I got a 2011 Sony Bloggie 3D to play full-length 3D films, after 55 test clips that froze it,
blue-screened it, or showed me my own keyboard.*

> **TL;DR:** The Sony Bloggie 3D (MHS-FS3) is a pocket camcorder from 2011 with two lenses and a
> glasses-free 3D screen. It plays its own recordings and nothing else. I rebuilt its MP4 container byte
> for byte, transplanted its own H.264 headers, and rewrote slice headers at the bit level, and it
> *still* hung on any real picture. The answer was inside the macroblocks. Its hardware decoder only
> understands the intra-prediction directions its own encoder uses: 3 of the 9 that H.264 defines for
> 4×4 blocks, and no Plane prediction at all. A 12-line patch to x264 fixed it. A 90-minute film now plays
> end to end, in 3D, on a device whose maker stopped caring about it over a decade ago. No firmware was
> modified.

---

## The patient

The Bloggie 3D was Sony's brief bet on 3D for everyone: two lenses, side-by-side 1080p 3D video, and a
small screen you can see in 3D without glasses. It has 8 GB of internal memory and no card slot. The PC
software that came on the device's own little USB drive still points at an update server that no longer
answers.

I wanted to use it as a pocket 3D TV. I'd tried years ago: convert a 3D film to MP4, copy it into the
camera's folder, rename a thumbnail to match. The camera listed the file and refused to play it. I assumed
I'd got the thumbnail wrong.

I hadn't. That was the least of the problems.

## Round 1: poking it with a stick (read-only)

The rule on my bench is **read before you write**. A camera that might treat an unknown vendor command
as "erase" doesn't get unknown vendor commands.

- **USB:** mass storage only. One connection, two drives: a 7.2 GiB `BLOGGIE` partition for recordings and
  a 300 MiB `BLOGGIE_SW` with the PC software. No MTP, no DFU.
- **SCSI:** a probe that sends only a whitelist of harmless commands. The camera answers everything it
  doesn't understand with *"invalid field in CDB"*, including opcodes that don't exist. That's polite, and
  it also means you can't use error codes to fish for hidden Sony commands. The settings pages are a fixed
  table, and none of them can be changed. Boring, in a good way.
- **Firmware:** Sony's support page for it is somehow still up. Version 1.09, 27 MB, dated June 2011. It
  splits into six sections with Ambarella headers: a 2 KB bootstrap, the **AMBOOT** bootloader (with an
  `amboot>` serial console and a "download binary image over UART" command, a lead for another day), the
  main ARM application (5.9 MB), a resource filesystem, and DSP microcode. The chip is an **Ambarella A5S**
  and the sensor a **Sony IMX072**.
- **Update mechanism:** put `MHS-FS3.bin` in the root of the drive and power-cycle the camera. It flashes
  itself, no questions asked. (Note to self: never, ever leave a `.bin` lying around on that drive.)

### A free gift: a webcam Sony never mentioned

The firmware has strings like `BULK native WEBCAM` and `ENABLE_PCCAM_STREAM=y`. Toggling the USB mode on
the camera itself made it re-enumerate with a different product ID (`054c:0514` instead of `054c:0513`)
as a **standard UVC webcam**. Linux's `uvcvideo` picked it up with no driver: MJPEG at 320×240, 640×480
and **1280×720, up to 30 fps**. That's a 720p webcam Sony never advertised, in a camera from 2011.

Nice. But I came here for movies.

## Round 2: the gauntlet

The workflow was simple and brutal: convert a clip, copy it to the camera, press play, report what
happened. Clip numbers are the camera's own file numbers. Here's a selection of what the camera did with
my files:

| Clip | What happened |
|---|---|
| 09–25 | Blue screen: **"File error."** Or stuck in the player with nothing moving. |
| 32 | Black screen. Pressing pause brings up the play menu, then a reboot is needed. |
| 34–41 | Plays about one second of colourful garbage, then hangs. Battery pull. |
| 42–46 | I filmed the screen at **240 fps** on my phone to see what that second actually contained. |
| 47 | **Plays fully!** Grey from start to finish, a buzz for audio, no errors. Our first success was a clip of literally nothing. |
| 50 | It briefly showed a **keyboard**. There's no keyboard in the clip. |

Clip 50 is my favourite bug of the year. The keyboard was *mine*, on the desk in front of the camera.
When the decoder choked, the display pipeline fell back to the live sensor feed. The camera couldn't show
me the movie, so it showed me reality.

Each round taught us something real about the format. Every one of these fixes was necessary, and none
of them was enough:

**The container.** Native Bloggie files are very particular:
- `ftyp` brand `MSNV`, Sony's `PROF` uuid box at the top level, and a `USMT` uuid box in every track.
- A `3DDS` uuid inside the `avc1` sample entry. This is what lights up the little "3D" badge in the gallery.
- A compact `esds`, `moov` at exactly `0xb0`, and `mdat` at exactly `0x8000`, padded with a `free` box.
- Video stored in 15-frame chunks interleaved with their audio.
- A 90 kHz movie timescale and version-0 headers. (macOS's ffmpeg writes version-1 headers, which taught
  us this the hard way.)
- The gallery showed no date for my clips because the MP4 timestamps were zero, and MP4 counts time from
  1 January 1904.

**The stream.**
- An IDR frame every 30 frames, with a *non*-IDR I-frame at 15. Put an IDR at frame 15 and it breaks.
  Put a P-frame at the start of a chunk and you get black.
- No memory-management commands. The DSP microcode literally asserts `!mm_ctrl`.
- A full NAL + VCL HRD in the SPS.
- Buffering-period, picture-timing, recovery-point and frame-packing SEIs on every frame, in the
  camera's order.
- Access units padded to 4 bytes, `idr_pic_id` always 0, a 4-bit `frame_num`.

To get there I ended up with a **bit-level slice-header rewriter** in Python. It strips emulation-
prevention bytes, parses each slice header, rewrites `frame_num`, POC and `idr_pic_id`, drops MMCO and
deblocking fields, then re-escapes the slice, for both CABAC and CAVLC streams. Eventually we simply
transplanted the camera's own SPS byte for byte and made the slices fit it.

**The control experiments** are what finally split the problem in half:

| Input | Result |
|---|---|
| The camera's own footage, through our muxer | ✅ plays |
| A flat grey clip from x264 | ✅ plays |
| Real pictures from x264 | ❌ hangs |
| Real pictures from the GPU's hardware H.264 encoder (VAAPI) | ❌ hangs, even a single keyframe |

So the container is fine and the headers are fine. Whatever the camera hates lives *inside the pixels*.

## Round 3: asking the firmware (with Python, not eyeballs)

Reading 5.9 MB of ARM by hand is a great way to lose a month. So I wrote `fwmap.py` on top of
**capstone**. It finds interesting strings, finds every `ADR` and literal-pool load that points at them,
walks back to the enclosing function, and lists that function's callers. Ask it about `chk_gop_match` and
you get the demuxer's GOP-structure check; ask about `mm_ctrl` and you land in the DSP's assertions.

It told us a lot about what the firmware *checks*: GOP shape, interlace mode, POC type, and
`bytes_consumed % 32`. It said almost nothing about what the decoder *can't do*. The reconstruction path
logs exactly one thing: `VDEC::Recon failed`.

A dead end, but a useful one. It cleared every suspect we could still think of.

## Round 4: the breakthrough

New plan: stop guessing, and measure what the camera itself does.

I patched **ffmpeg 6.1.1**'s CABAC decoder to log every macroblock: its type, partitioning, intra-
prediction modes and QP delta. Then I ran it over the camera's own recordings and over ours.

The camera's own footage uses:
- **Inter:** P16x16, P8x8 and skip. Never 16×8 or 8×16.
- **Intra 16×16:** vertical, horizontal and DC. **Never Plane.**
- **Intra 4×4:** vertical, horizontal and DC. **Never any of the six diagonal directions.**
- **Chroma:** DC, horizontal and vertical. **Never Plane.**

Every normal encoder uses Plane and the diagonals all the time, because they're cheap ways to code skies
and edges. Both x264 and the GPU encoder were full of them.

My best guess (the firmware doesn't say so outright) is that the decode path was only ever validated
against one encoder: the one in the same chip, which only ever writes V/H/DC. The box says Main Profile,
Level 4.0. In practice it means "Main Profile, the parts Sony used". The camera can only read its own
handwriting.

The fix is almost insultingly small. x264 has tables listing which intra modes it may try for each
neighbour situation. Delete Plane and the diagonals:

```diff
-    {I_PRED_16x16_V, I_PRED_16x16_H, I_PRED_16x16_DC, I_PRED_16x16_P, -1},
+    {I_PRED_16x16_V, I_PRED_16x16_H, I_PRED_16x16_DC, -1, -1}, /* Bloggie: no Plane */
 ...
-        {I_PRED_4x4_DC, I_PRED_4x4_H, I_PRED_4x4_V, I_PRED_4x4_DDL, I_PRED_4x4_DDR,
-         I_PRED_4x4_VR, I_PRED_4x4_HD, I_PRED_4x4_VL, I_PRED_4x4_HU, -1},
+        {I_PRED_4x4_DC, I_PRED_4x4_H, I_PRED_4x4_V, -1, -1, -1, -1, -1, -1, -1},
```

That's about a dozen lines in `encoder/analyse.c`. Then I limited inter partitions to P16x16 and skip,
forced the exact frame-type cadence with a qpfile (`0 I`, `15 i`, `30 I`, …), piped frames in from
ffmpeg, and ran everything through the native muxer.

**Clip 64**, a pan across some window blinds: **it plays.** So did 65 (a gradient) and 66 (a still).
After 55 failures, the camera played real converted footage for the first time.

## Round 5: a whole film

A 90-minute film brings new problems:

- **FAT32 caps a file at 4 GB.** To fit 90 minutes in one file, the converter's "fit" mode picks
  **5.36 Mbit/s**, about half of what the camera records at.
- **Speed.** With x264's assembly enabled, encoding runs at about 60 fps (2× real time) on a 2017 iMac.
  Copying 3.73 GB *into* the camera takes about **40 minutes**: its flash writes at roughly 1.6 MB/s.
- **It plays all the way through.** In 3D, glasses-free. Against the source: SSIM 0.957–0.993 and PSNR
  37–48 dB. Audio sits a constant 21 ms late (AAC priming) with zero drift over 90 minutes.

It isn't perfect. You see grain now and then, and I could measure where it comes from: **keyframe
pulsing**. The camera needs an I-frame every 15 frames. x264 made each one extra sharp, then let quality
sag by **2.9 dB** over the next 14 frames, so noise came and went twice a second. Switching to
`--ipratio 1.1 --no-mbtree` plus two-pass encoding cut the swing to **1.26 dB**, with the same average
quality and the same file size. All four comparison clips play on the camera.

Is it Blu-ray? No. It's a 5 Mbit/s film with a third of H.264's intra toolbox removed, on a tiny
screen from 2011. It's also a working 3D film player made out of a discontinued camcorder, and I'll take
that.

## What I learned

1. **A bit-exact container is necessary, but it isn't enough.** We matched the native files box for box
   and SEI for SEI, and still failed for weeks.
2. **Embedded decoders often support only what their sibling encoder emits.** If a device refuses your
   files, don't trust the profile and level it advertises. Profile the device's *own* output at the
   macroblock level, and encode to that subset.
3. **Control experiments beat clever theories.** "Native stream through my muxer" and "grey clip" each
   eliminated half the search space in a single test.
4. **Read-only first.** This camera flashes any `.bin` you leave on it. We never wrote firmware, never
   sent an unknown command, and the camera is completely unmodified.
5. **Film the screen at 240 fps.** One second of garbage holds a surprising amount of information.

## How this was actually done

I did this with Claude (Anthropic's model, running in Claude Code) as a pair on my Linux workbench, and
I want to be straight about who did what. Claude wrote the SCSI probe, the capstone firmware mapper, the
native muxer, the slice-header rewriter, the ffmpeg macroblock logger and the x264 patch. It also did the
measuring: SSIM, QP traces, mode statistics. I did everything that needs hands and eyes: pressing play
about 60 times, describing exactly what the screen did, filming at 240 fps, pulling batteries, and
deciding what risks were acceptable. (Answer: none that involve flashing.)

It was wrong a lot. For the first dozen rounds every theory was a container theory. But the loop was
cheap: convert, copy, press play, report. Wrong guesses cost minutes, not days, and the macroblock logger
came from finally deciding to measure instead of guess.

## Try it

The converter is a small Python tool with a Tk GUI. It finds the camera when it's plugged in, numbers
the clip the way the camera expects (`MA3xxxxx.MP4`), and writes the 160×120 `.THM` thumbnail next to it.
It handles side-by-side, half-SBS, separate left/right files, and plain 2D. It runs on Linux and macOS.
On Apple Silicon the patched x264 builds with its NEON assembly; no nasm needed.

It is this repository: see [README.md](README.md).

Still on the list: the AMBOOT serial console and a NAND dump, the DSP's unused 720p60/1080p60 and
high-frame-rate modes, and P8x8 partitions for a bit more quality.

If you have one of these in a drawer, it's a 3D movie player now. Please don't put a `.bin` on it.

