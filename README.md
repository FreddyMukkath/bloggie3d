# bloggie3d: play 3D films on a Sony Bloggie 3D (MHS-FS3)

[![checks](https://github.com/FreddyMukkath/bloggie3d/actions/workflows/checks.yml/badge.svg)](https://github.com/FreddyMukkath/bloggie3d/actions/workflows/checks.yml)

The Sony Bloggie 3D (2011) is a pocket camcorder with two lenses and a glasses-free 3D screen. It only
plays its own recordings. This converter turns a side-by-side 3D video (or a 2D one) into a clip the
camera plays in 3D, writes it straight into the camera's folder, and makes the thumbnail. A 90-minute film
plays end to end. The camera's firmware is not modified.

How it was worked out (55 rejected test clips, a byte-exact MP4 muxer, a slice-header rewriter, and a
decoder that only knows 3 of H.264's 9 intra directions): **[ARTICLE.md](ARTICLE.md)**. Lab notes,
including the camera's hidden 720p UVC webcam mode: [NOTES.md](NOTES.md).

## Why it needs its own encoder

The camera's hardware decoder can only rebuild the intra-prediction modes its own encoder uses: vertical,
horizontal and DC. Every normal encoder also uses Plane prediction and the six diagonal 4x4 directions,
so ordinary H.264 files show black or the live lens view, then hang. `bin/x264-bloggie-intra.patch`
removes those modes from x264's search (about a dozen lines in `encoder/analyse.c`). `convert.py` then
makes the container, Sony boxes, SPS and SEI messages match a real Bloggie recording.

## Setup

**Linux** (Debian/Ubuntu names):

```bash
sudo apt install ffmpeg python3-tk build-essential nasm
./build_x264.sh
```

**macOS:** see [SETUP-macOS.md](SETUP-macOS.md) (Apple Silicon needs no nasm).

`build_x264.sh` builds the patched x264 from the bundled source snapshot `src/x264-master.tar.bz2` (the
exact upstream version the patch was made against) into `bin/x264-bloggie-<OS>-<CPU>`, where
`convert.py` finds it. Nothing is installed system-wide. Without nasm on x86-64 it still builds, but about
3x slower.

## Use

Connect the camera in its normal USB (mass storage) mode, then:

```bash
python3 gui.py
```

The output folder fills in by itself when the camera is found (`MP_ROOT/101ANV01` on the `BLOGGIE`
drive). Leave **Quality** on **Auto**: it picks the best bitrate that fits the camera's 4 GB per-file
limit and its free space. For a first test, set the duration to 60 seconds.

Command line:

```bash
python3 convert.py film-sbs.mkv -o /media/$USER/BLOGGIE/MP_ROOT/101ANV01 -q fit
python3 convert.py film.mkv -o out/ --dur 60          # a 60 s test into a local folder
python3 convert.py -m lr --left l.mp4 --right r.mp4 -o out/
```

Modes (`-m`): `sbs` (already side-by-side, full or half width; the default), `halfsbs`, `lr` (two
files), `flat3d` (a 2D video on both eyes: 3D mode, no depth), `2d` (a normal 2D HD clip).
Other options: `--start 00:01:30`, `--dur <seconds>`, `--name MA300050`, `-q high|standard|long|fit`.

Notes:

- The camera plays 29.97 fps only, so 23.976 fps films get repeated frames (slight judder on slow pans).
- Copying into the camera is slow: about 1.6 MB/s, so 40 minutes for a 3.7 GB film.
- **Always eject before unplugging.**
- **Never leave a `.bin` file in the root of the `BLOGGIE` drive:** the camera flashes any `MHS-FS3.bin`
  it finds there at the next power-on.

## Files

| Path | What it is |
|---|---|
| `convert.py` | the converter (CLI); muxer and Sony boxes |
| `gui.py` | Tkinter window around it |
| `h264slice.py` | bit-level H.264 slice-header rewriter |
| `templates/` | format data taken from a real Bloggie recording: Sony `PROF`/`USMT`/`3DDS` boxes, SPS, SEI messages, a 160x120 thumbnail template |
| `build_x264.sh`, `bin/*.patch`, `src/` | the patched encoder: build script, patches, upstream x264 source |

`bin/x264-bloggie-p8x8.patch` is optional and experimental: it also stops 16x8/8x16 inter partitions so
that P8x8 can be allowed (`PARTITIONS` in `convert.py`).

## Licence

GPL-2.0-or-later (see `LICENSE`), the same as x264, which the patches modify.
`src/x264-master.tar.bz2` is x264's own source (GPL-2.0-or-later, by the x264 project; see `COPYING` and
`AUTHORS` inside it). Sony, Bloggie and the template data belong to their owners; the templates are
included only so the files match the camera's format.

Made with Claude Code (Anthropic) as a pair programmer.
