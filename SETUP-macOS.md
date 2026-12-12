# Bloggie 3D Converter on macOS (Apple Silicon, e.g. M2 Max)

Converts a side-by-side 3D video into a clip the Sony Bloggie 3D (MHS-FS3) plays in 3D,
and writes it straight onto the camera.

## 1. One-time setup on the Mac

```bash
xcode-select --install            # compiler + make (skip if already installed)
brew install ffmpeg python-tk     # ffmpeg/ffprobe, and Tk for the GUI window
```

(If you use the python.org installer instead of Homebrew Python, Tk is already included
and you only need `brew install ffmpeg`.)

**You do not need nasm.** nasm is an x86 assembler. On Apple Silicon x264 uses its own ARM
NEON assembly, which the normal Xcode toolchain builds and x264's configure enables
automatically. You get the fast build with nothing extra.

## 2. Get the tool folder

Clone or download this repository anywhere you like, e.g. `~/bloggie3d`. It contains:

| Path | What it is |
|---|---|
| `gui.py` | the window (start this) |
| `convert.py` | the converter (also usable from the command line) |
| `h264slice.py` | H.264 slice-header rewriter used by the converter |
| `templates/` | Sony metadata boxes and SEI messages lifted from a real Bloggie recording |
| `build_x264.sh` | builds the patched encoder for this Mac |
| `src/x264-master.tar.bz2` | the exact x264 source the patch was made against |
| `bin/x264-bloggie-intra.patch` | the patch (V/H/DC intra prediction only) |
| `bin/x264-bloggie-p8x8.patch` | optional extra patch (no 16x8/8x16 inter partitions), for experiments |

No encoder binary is included: you build it in the next step.

## 3. Build the patched encoder (once, about a minute)

```bash
cd ~/bloggie3d
./build_x264.sh
```

This creates `bin/x264-bloggie-Darwin-arm64`, which the converter picks automatically.

## 4. Use it

```bash
cd ~/bloggie3d
python3 gui.py
```

* Connect the camera in normal USB (Mass Storage) mode. It mounts as `/Volumes/BLOGGIE`, and
  the output folder fills in automatically (`/Volumes/BLOGGIE/MP_ROOT/101ANV01`).
* Leave **Quality** on **Auto**: it picks the best bitrate that fits the camera's 4 GB
  per-file limit and the free space.
* For a first test, set **duration** to 60 seconds.
* Command line: `python3 convert.py film.mkv -o /Volumes/BLOGGIE/MP_ROOT/101ANV01 -q fit`

## macOS-specific notes

* **Eject before unplugging** (Finder eject, or `diskutil eject /Volumes/BLOGGIE`).
* If you copy clips onto the camera with **Finder**, macOS adds hidden `._MA3xxxxx.MP4`
  files. Clean them before ejecting: `dot_clean -m /Volumes/BLOGGIE`.
  (Files the converter writes directly don't get these.)
* Optional: stop Spotlight indexing the camera: `sudo mdutil -i off /Volumes/BLOGGIE`.
* The camera only plays 29.97 fps, so 23.976 fps films have frames repeated to fit
  (slight judder on slow pans).

## Why a special encoder at all?

The camera's hardware decoder only reconstructs the intra-prediction modes its own encoder
uses: vertical, horizontal and DC. It can't do Plane prediction or the six diagonal 4×4
directions that every normal encoder uses, so ordinary H.264 files show the live lens view or
black, then hang. The patch removes those modes from x264's search. Everything else (the
container, Sony boxes, SPS and timing messages) is made byte-compatible with a real Bloggie
recording by `convert.py`.
