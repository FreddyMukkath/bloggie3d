#!/usr/bin/env python3
"""Bloggie 3D Converter — a small Tkinter GUI over convert.py.

Pick a video, choose how the 3D frame is built, pick where to put it (the camera's
MP_ROOT/101ANV01 is auto-detected), and it produces a Bloggie-playable MA3xxxxx.MP4
plus its MA3xxxxx.THM thumbnail.

Run:  python3 tools/bloggie3d/gui.py
(needs python3-tk and ffmpeg; both present on this workbench.)
"""
import os, sys, glob, queue, threading, traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import convert as C  # works whatever the folder is called

QUALITIES = [
    ("Auto — best that fits (4 GB file limit / free space)", "fit"),
    ("High — 12 Mbit/s, about 5.5 GB per hour", "high"),
    ("Standard — 8 Mbit/s, about 3.7 GB per hour", "standard"),
    ("Long — 4 Mbit/s, about 1.9 GB per hour", "long"),
]

MODES = [
    ("Side-by-side 3D source (already L|R)", "sbs"),
    ("Half-width SbS (anamorphic) source",   "halfsbs"),
    ("Two files: left + right",              "lr"),
    ("2D movie -> flat (same in both eyes)", "flat3d"),
    ("Plain 2D HD (non-3D, MAH prefix)",     "2d"),
]

def find_camera_dir():
    """The camera's movie folder: Linux /media/<user>/BLOGGIE/..., macOS /Volumes/BLOGGIE/..."""
    cands = glob.glob("/Volumes/BLOGGIE*/MP_ROOT/101ANV01")
    for base in ("/media", "/run/media", "/mnt"):
        cands += glob.glob(f"{base}/*/BLOGGIE/MP_ROOT/101ANV01") + \
                 glob.glob(f"{base}/*/*/BLOGGIE/MP_ROOT/101ANV01")
    for p in cands:
        if os.path.isdir(p):
            return p
    return ""

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Bloggie 3D Converter — MHS-FS3")
        self.geometry("680x560")
        self.minsize(620, 520)
        self.q = queue.Queue()
        self.src = tk.StringVar()
        self.left = tk.StringVar()
        self.right = tk.StringVar()
        self.mode = tk.StringVar(value="sbs")
        self.dest = tk.StringVar(value=find_camera_dir())
        self.start = tk.StringVar()
        self.dur = tk.StringVar()
        self.quality = tk.StringVar(value=QUALITIES[0][0])
        self.busy = False
        self._build()
        self.after(100, self._drain)

    def _build(self):
        pad = dict(padx=8, pady=4)
        frm = ttk.Frame(self); frm.pack(fill="both", expand=True, padx=10, pady=10)

        # source
        ttk.Label(frm, text="Input video", font=("", 10, "bold")).grid(row=0, column=0, sticky="w", **pad)
        e = ttk.Entry(frm, textvariable=self.src); e.grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse…", command=self._pick_src).grid(row=0, column=2, **pad)

        # two-file L/R (for lr mode)
        self.lr_frame = ttk.Frame(frm)
        self.lr_frame.grid(row=1, column=0, columnspan=3, sticky="ew")
        ttk.Label(self.lr_frame, text="Left").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(self.lr_frame, textvariable=self.left).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(self.lr_frame, text="…", width=3, command=lambda: self._pick_into(self.left)).grid(row=0, column=2, **pad)
        ttk.Label(self.lr_frame, text="Right").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(self.lr_frame, textvariable=self.right).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(self.lr_frame, text="…", width=3, command=lambda: self._pick_into(self.right)).grid(row=1, column=2, **pad)
        self.lr_frame.columnconfigure(1, weight=1)

        # mode
        ttk.Label(frm, text="3D build mode", font=("", 10, "bold")).grid(row=2, column=0, sticky="nw", **pad)
        mframe = ttk.Frame(frm); mframe.grid(row=2, column=1, columnspan=2, sticky="ew", **pad)
        for i, (label, val) in enumerate(MODES):
            ttk.Radiobutton(mframe, text=label, variable=self.mode, value=val,
                            command=self._on_mode).grid(row=i, column=0, sticky="w")

        # trim
        tframe = ttk.Frame(frm); tframe.grid(row=3, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Label(tframe, text="Trim (optional):  start").grid(row=0, column=0, sticky="w")
        ttk.Entry(tframe, textvariable=self.start, width=10).grid(row=0, column=1, padx=4)
        ttk.Label(tframe, text="duration (s)").grid(row=0, column=2, sticky="w")
        ttk.Entry(tframe, textvariable=self.dur, width=8).grid(row=0, column=3, padx=4)
        ttk.Label(tframe, text="(leave blank for the whole clip)").grid(row=0, column=4, sticky="w", padx=6)
        ttk.Label(tframe, text="Quality:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(tframe, textvariable=self.quality, state="readonly", width=46,
                     values=[q[0] for q in QUALITIES]).grid(row=1, column=1, columnspan=4, sticky="w", padx=4, pady=(6, 0))

        # dest
        ttk.Label(frm, text="Output folder", font=("", 10, "bold")).grid(row=4, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.dest).grid(row=4, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse…", command=self._pick_dest).grid(row=4, column=2, **pad)
        self.cam_lbl = ttk.Label(frm, text="", foreground="#176")
        self.cam_lbl.grid(row=5, column=1, columnspan=2, sticky="w", padx=8)

        # run
        self.run_btn = ttk.Button(frm, text="Convert  ▶", command=self._run)
        self.run_btn.grid(row=6, column=0, columnspan=3, pady=8)
        self.prog = ttk.Progressbar(frm, mode="indeterminate")
        self.prog.grid(row=7, column=0, columnspan=3, sticky="ew", **pad)

        # log
        ttk.Label(frm, text="Log").grid(row=8, column=0, sticky="w", **pad)
        self.log = tk.Text(frm, height=10, wrap="word", state="disabled",
                           bg="#111", fg="#cec", font=("monospace", 9))
        self.log.grid(row=9, column=0, columnspan=3, sticky="nsew", **pad)

        frm.columnconfigure(1, weight=1)
        frm.rowconfigure(9, weight=1)
        self._on_mode()
        self._refresh_cam()

    # ---- helpers ----
    def _pick_src(self): self._pick_into(self.src)
    def _pick_into(self, var):
        f = filedialog.askopenfilename(title="Choose a video",
              filetypes=[("Video", "*.mp4 *.mov *.mkv *.avi *.m4v *.webm *.ts *.wmv"), ("All", "*.*")])
        if f: var.set(f)
    def _pick_dest(self):
        d = filedialog.askdirectory(title="Choose output folder")
        if d: self.dest.set(d); self._refresh_cam()
    def _on_mode(self):
        self.lr_frame.grid() if self.mode.get() == "lr" else self.lr_frame.grid_remove()
    def _refresh_cam(self):
        d = self.dest.get()
        if d and "BLOGGIE" in d and d.endswith("101ANV01"):
            self.cam_lbl.config(text="✓ camera detected — files will install straight onto the Bloggie")
        elif d:
            self.cam_lbl.config(text="(a plain folder — copy the pair onto the camera later)")
        else:
            self.cam_lbl.config(text="")

    def _logline(self, s):
        self.log.config(state="normal"); self.log.insert("end", s + "\n")
        self.log.see("end"); self.log.config(state="disabled")

    def _run(self):
        if self.busy: return
        mode = self.mode.get()
        dest = self.dest.get().strip()
        if not dest:
            messagebox.showerror("Missing", "Choose an output folder."); return
        if mode == "lr":
            if not (self.left.get() and self.right.get()):
                messagebox.showerror("Missing", "lr mode needs both Left and Right files."); return
            src = None
        else:
            if not self.src.get():
                messagebox.showerror("Missing", "Choose an input video."); return
            src = self.src.get()
        if "BLOGGIE" in dest:
            if not messagebox.askyesno("Write to camera",
                 "This will add a new clip directly onto the camera's memory.\n"
                 "(It only adds a file; it never deletes or flashes anything.)\nProceed?"):
                return
        self.busy = True; self.run_btn.config(state="disabled"); self.prog.start(12)
        args = dict(src=src, dest_dir=dest, mode=mode,
                    left=self.left.get() or None, right=self.right.get() or None,
                    start=self.start.get() or None, dur=self.dur.get() or None,
                    quality=dict(QUALITIES)[self.quality.get()])
        threading.Thread(target=self._work, kwargs=args, daemon=True).start()

    def _work(self, **kw):
        try:
            out, thm = C.convert(progress=lambda s: self.q.put(("log", s)), **kw)
            self.q.put(("done", (out, thm)))
        except SystemExit as e:   # convert() reports problems (size, missing tools) this way
            self.q.put(("err", f"{e}\n"))
        except Exception:
            self.q.put(("err", traceback.format_exc()))

    def _drain(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log": self._logline(payload)
                elif kind == "done":
                    out, thm = payload
                    self._logline(f"✓ created {os.path.basename(out)} + {os.path.basename(thm)}")
                    self._finish(); messagebox.showinfo("Done",
                        f"Created:\n{out}\n{thm}\n\nSafely eject the camera, then play it on the Bloggie.")
                elif kind == "err":
                    self._logline("ERROR:\n" + payload); self._finish()
                    messagebox.showerror("Conversion failed", payload.strip().splitlines()[-1])
        except queue.Empty:
            pass
        self.after(120, self._drain)

    def _finish(self):
        self.busy = False; self.run_btn.config(state="normal"); self.prog.stop()

if __name__ == "__main__":
    App().mainloop()
