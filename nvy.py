#!/usr/bin/env python3
"""nVy - Instant Replay para cualquier GPU (NVENC, AMD AMF, Intel QuickSync o CPU)."""

import json
import math
import os
import platform
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import keyboard

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None
try:
    import pystray
except ImportError:
    pystray = None

APP = "nVy"
SYSTEM = platform.system()
NOWIN = subprocess.CREATE_NO_WINDOW if SYSTEM == "Windows" else 0
SEG = 2  # segundos por segmento del búfer

BG, PANEL, FG, MUTED, ACCENT = "#121212", "#1c1c1c", "#e6e6e6", "#8a8a8a", "#76b900"

DEFAULTS = {
    "seconds": 30, "fps": 30, "mbps": 8, "encoder": "auto",
    "hotkey": "f9", "autorec": True, "detected": None, "capture": "auto", "no_dd": False,
    "folder": str(Path.home() / "Videos" / "nVy"),
}


# ------------------------------ utilidades ------------------------------
def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """Carpeta donde PyInstaller descomprime los recursos del .exe portable."""
    return Path(getattr(sys, "_MEIPASS", app_dir()))


def find_ffmpeg():
    name = "ffmpeg.exe" if SYSTEM == "Windows" else "ffmpeg"
    for base in (resource_dir(), app_dir()):
        if (base / name).exists():
            return str(base / name)
    return shutil.which("ffmpeg")


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home() / ".config"))
    return base / APP / "config.json"


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(config_path().read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


def save_config(cfg: dict):
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def enc_args(name: str, mbps: int) -> list:
    b = f"{mbps}M"
    return {
        "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-b:v", b],
        "h264_amf": ["-c:v", "h264_amf", "-quality", "speed", "-b:v", b],
        "h264_qsv": ["-c:v", "h264_qsv", "-b:v", b],
        "libx264": ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23"],
    }[name]


def load_logo(size: int):
    """Logo de nVy (logo.png), sin modificar; solo se escala."""
    try:
        img = Image.open(resource_dir() / "logo.png").convert("RGB")
        return img.resize((size, size), Image.LANCZOS)
    except Exception:
        return None


# ------------------------------- grabador -------------------------------
class Recorder:
    def __init__(self):
        self.proc = None
        self.dir = None
        self.encoder = ""
        self.capture = ""
        self.keep = 0
        self.cfg = {}
        self.ffmpeg = ""
        self.stop_evt = threading.Event()
        self.save_lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _works(self, ffmpeg, name, mbps) -> bool:
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
               *enc_args(name, mbps), "-pix_fmt", "yuv420p", "-f", "null", "-"]
        try:
            return subprocess.run(cmd, capture_output=True, timeout=15,
                                  creationflags=NOWIN).returncode == 0
        except Exception:
            return False

    @staticmethod
    def _encoders(wanted, cached) -> list:
        if wanted != "auto":
            return [wanted]
        order = ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]
        if cached in order:  # el que funcionó la última vez va primero
            order.remove(cached)
            order.insert(0, cached)
        return order

    @staticmethod
    def _captures(wanted="auto", no_dd=False) -> list:
        if SYSTEM == "Windows":
            if wanted in ("ddagrab", "gdigrab"):
                return [wanted]
            # ddagrab captura por GPU (menos CPU); gdigrab es el respaldo.
            return ["gdigrab"] if no_dd else ["ddagrab", "gdigrab"]
        if SYSTEM == "Linux":
            return ["x11grab"]
        raise RuntimeError("Sistema no soportado (solo Windows y Linux/X11).")

    def _cmd(self, cfg, enc, cap, out_dir) -> list:
        fps = cfg["fps"]
        vf, pix = [], ["-pix_fmt", "yuv420p"]
        if cap == "ddagrab":
            src = ["-f", "lavfi", "-i", f"ddagrab=framerate={fps}"]
            pix = []
            vf = {
                "h264_nvenc": [],
                "h264_amf": [],
                "h264_qsv": ["-vf", "hwmap=derive_device=qsv,format=qsv"],
                "libx264": ["-vf", "hwdownload,format=bgra,format=yuv420p"],
            }[enc]
        elif cap == "gdigrab":
            src = ["-f", "gdigrab", "-framerate", str(fps), "-i", "desktop"]
        else:
            src = ["-f", "x11grab", "-framerate", str(fps),
                   "-i", os.environ.get("DISPLAY", ":0.0")]
        return [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                *src, *vf, *enc_args(enc, cfg["mbps"]), *pix,
                "-g", str(fps * SEG),
                "-force_key_frames", f"expr:gte(t,n_forced*{SEG})",
                "-f", "segment", "-segment_time", str(SEG), "-reset_timestamps", "1",
                str(out_dir / "seg_%06d.mkv")]

    @staticmethod
    def _started(proc, d: Path, timeout=12.0) -> bool:
        """Arrancó bien solo si ffmpeg sigue vivo y ya cerró un segmento completo
        (el primer archivo se crea al instante aunque la captura falle)."""
        end = time.time() + timeout
        while time.time() < end:
            if proc.poll() is not None:
                return False
            if (d / "seg_000001.mkv").exists():
                return True
            time.sleep(0.2)
        return False

    def log_tail(self) -> str:
        try:
            return (self.dir / "ffmpeg.log").read_text(errors="ignore")[-250:].strip()
        except Exception:
            return ""

    def start(self, cfg: dict, cached=None):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("No encuentro ffmpeg dentro de nVy.")
        self.ffmpeg = ffmpeg
        self.cfg = dict(cfg)
        self.keep = math.ceil(cfg["seconds"] / SEG)
        err = ""
        for enc in self._encoders(cfg["encoder"], cached):
            if cfg["encoder"] == "auto" and not self._works(ffmpeg, enc, cfg["mbps"]):
                continue
            for cap in self._captures(cfg.get("capture", "auto"), cfg.get("no_dd", False)):
                d = Path(tempfile.mkdtemp(prefix="nvy_"))
                log_path = d / "ffmpeg.log"
                with open(log_path, "wb") as log:
                    proc = subprocess.Popen(self._cmd(cfg, enc, cap, d),
                                            stdin=subprocess.PIPE, stdout=log,
                                            stderr=log, creationflags=NOWIN)
                if self._started(proc, d):
                    self.proc, self.dir = proc, d
                    self.encoder, self.capture = enc, cap
                    self.stop_evt.clear()
                    threading.Thread(target=self._cleaner, daemon=True).start()
                    return
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:
                    pass
                err = log_path.read_text(errors="ignore")[-300:]
                shutil.rmtree(d, ignore_errors=True)
        raise RuntimeError("No se pudo iniciar la captura.\n" + err)

    def _segments(self) -> list:
        return sorted(self.dir.glob("seg_*.mkv")) if self.dir else []

    def _cleaner(self):
        while not self.stop_evt.is_set():
            time.sleep(1)
            if self.save_lock.locked():
                continue
            segs = self._segments()
            for old in segs[: max(0, len(segs) - (self.keep + 3))]:
                try:
                    old.unlink()
                except OSError:
                    pass

    def save(self) -> Path:
        if not self.running():
            raise RuntimeError("No hay grabación activa.")
        if not self.save_lock.acquire(blocking=False):
            raise RuntimeError("Ya se está guardando un clip.")
        try:
            segs = self._segments()[:-1][-self.keep:]
            if not segs:
                raise RuntimeError("Aún no hay suficiente video grabado.")
            out_dir = Path(self.cfg["folder"])
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / f"nVy_{datetime.now():%Y%m%d_%H%M%S}.mp4"
            lst = self.dir / "concat.txt"
            lst.write_text("".join(f"file '{x.as_posix()}'\n" for x in segs), encoding="utf-8")
            r = subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                                "-f", "concat", "-safe", "0", "-i", str(lst),
                                "-c", "copy", str(out)],
                               capture_output=True, text=True, creationflags=NOWIN)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip() or "Error al unir los segmentos.")
            return out
        finally:
            self.save_lock.release()

    def stop(self):
        self.stop_evt.set()
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(b"q")
                self.proc.stdin.flush()
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        self.proc = None
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None


# --------------------------------- GUI ----------------------------------
class App:
    def __init__(self):
        self.cfg = load_config()
        self.rec = Recorder()
        self.q = queue.Queue()
        self.active = False
        self.hk = None
        self.tray = None

        self.root = tk.Tk()
        self.root.title(APP)
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        self.logo_img = self.win_icon = None
        pil_logo = load_logo(44)
        if pil_logo is not None and ImageTk is not None:
            self.logo_img = ImageTk.PhotoImage(pil_logo)
            self.win_icon = ImageTk.PhotoImage(load_logo(64))
            self.root.iconphoto(True, self.win_icon)
        self._style()
        self._build()
        self._bind_hotkey()
        self._make_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(250, self._poll)
        if self.cfg["autorec"]:
            self.root.after(400, self.toggle)

    # ---- UI ----
    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure("TCombobox", fieldbackground=PANEL, background=PANEL,
                    foreground=FG, arrowcolor=ACCENT, bordercolor=PANEL)
        s.map("TCombobox", fieldbackground=[("readonly", PANEL)],
              foreground=[("readonly", FG)])
        s.configure("TSpinbox", fieldbackground=PANEL, background=PANEL,
                    foreground=FG, arrowcolor=ACCENT, bordercolor=PANEL)

    def _btn(self, parent, text, cmd, primary=False):
        return tk.Button(parent, text=text, command=cmd, relief="flat", cursor="hand2",
                         bg=ACCENT if primary else PANEL, fg=BG if primary else FG,
                         activebackground="#8fd400" if primary else "#2a2a2a",
                         activeforeground=BG if primary else FG,
                         font=("Segoe UI", 10, "bold"), pady=9, bd=0)

    def _build(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=22, pady=(20, 6))
        if self.logo_img:
            tk.Label(head, image=self.logo_img, bg=BG).pack(side="left", padx=(0, 10))
        tk.Label(head, text="n", fg=FG, bg=BG, font=("Segoe UI", 26, "bold")).pack(side="left")
        tk.Label(head, text="V", fg=ACCENT, bg=BG, font=("Segoe UI", 26, "bold")).pack(side="left")
        tk.Label(head, text="y", fg=FG, bg=BG, font=("Segoe UI", 26, "bold")).pack(side="left")
        tk.Label(head, text="  INSTANT REPLAY", fg=MUTED, bg=BG,
                 font=("Segoe UI", 9, "bold")).pack(side="left", pady=(12, 0))

        card = tk.Frame(self.root, bg=PANEL)
        card.pack(fill="x", padx=22, pady=8)
        self.status = tk.Label(card, text="●  Detenido", fg=MUTED, bg=PANEL,
                               font=("Segoe UI", 11, "bold"), anchor="w")
        self.status.pack(fill="x", padx=14, pady=(12, 2))
        self.note = tk.Label(card, text="Listo.", fg=MUTED, bg=PANEL,
                             font=("Segoe UI", 9), anchor="w", wraplength=350, justify="left")
        self.note.pack(fill="x", padx=14, pady=(0, 12))

        self.toggle_btn = self._btn(self.root, "Iniciar grabación", self.toggle, primary=True)
        self.toggle_btn.pack(fill="x", padx=22, pady=(4, 6))
        self._btn(self.root, "Guardar clip ahora", self.save_clip).pack(fill="x", padx=22, pady=3)
        self._btn(self.root, "Abrir carpeta de clips", self.open_folder).pack(fill="x", padx=22, pady=3)

        tk.Label(self.root, text="AJUSTES", fg=MUTED, bg=BG,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=22, pady=(14, 4))
        box = tk.Frame(self.root, bg=BG)
        box.pack(fill="x", padx=22)

        self.v_sec = tk.IntVar(value=self.cfg["seconds"])
        self.v_fps = tk.StringVar(value=str(self.cfg["fps"]))
        self.v_mbps = tk.IntVar(value=self.cfg["mbps"])
        self.v_enc = tk.StringVar(value=self.cfg["encoder"])
        self.v_cap = tk.StringVar(value=self.cfg.get("capture", "auto"))
        self.v_key = tk.StringVar(value=self.cfg["hotkey"])
        self.v_dir = tk.StringVar(value=self.cfg["folder"])
        self.v_auto = tk.BooleanVar(value=self.cfg["autorec"])

        rows = [
            ("Segundos del clip", ttk.Spinbox(box, from_=5, to=300, textvariable=self.v_sec, width=12)),
            ("FPS", ttk.Combobox(box, textvariable=self.v_fps, values=["24", "30", "60"],
                                 state="readonly", width=10)),
            ("Calidad (Mbps)", ttk.Spinbox(box, from_=2, to=50, textvariable=self.v_mbps, width=12)),
            ("Codificador", ttk.Combobox(box, textvariable=self.v_enc, state="readonly", width=10,
                                         values=["auto", "h264_nvenc", "h264_amf", "h264_qsv", "libx264"])),
            ("Captura", ttk.Combobox(box, textvariable=self.v_cap, state="readonly", width=10,
                                     values=["auto", "ddagrab", "gdigrab"])),
            ("Atajo", self._hotkey_row(box)),
        ]
        for i, (label, w) in enumerate(rows):
            tk.Label(box, text=label, fg=FG, bg=BG, font=("Segoe UI", 9)).grid(
                row=i, column=0, sticky="w", pady=4)
            w.grid(row=i, column=1, sticky="e", pady=4)
        box.columnconfigure(0, weight=1)

        fr = tk.Frame(self.root, bg=BG)
        fr.pack(fill="x", padx=22, pady=(6, 0))
        tk.Entry(fr, textvariable=self.v_dir, bg=PANEL, fg=FG, relief="flat",
                 insertbackground=FG).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(fr, text="…", command=self.pick_folder, bg=PANEL, fg=FG, relief="flat",
                  bd=0, padx=10).pack(side="left", padx=(6, 0))

        tk.Checkbutton(self.root, text="Empezar a grabar al abrir nVy", variable=self.v_auto,
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG, font=("Segoe UI", 9)).pack(anchor="w", padx=18, pady=(8, 0))
        self._btn(self.root, "Guardar ajustes", self.apply_settings).pack(fill="x", padx=22, pady=10)
        self.root.update_idletasks()
        self.root.geometry(f"420x{self.root.winfo_reqheight() + 8}")

    # ---- acciones ----
    def _collect(self) -> dict:
        return {
            "seconds": max(5, int(self.v_sec.get())), "fps": int(self.v_fps.get()),
            "mbps": max(2, int(self.v_mbps.get())), "encoder": self.v_enc.get(),
            "hotkey": self.v_key.get().strip().lower() or "f9",
            "folder": self.v_dir.get().strip() or DEFAULTS["folder"],
            "autorec": bool(self.v_auto.get()),
            "detected": self.cfg.get("detected"),
            "capture": self.v_cap.get(),
            "no_dd": False if self.v_cap.get() != self.cfg.get("capture") else self.cfg.get("no_dd", False),
        }

    def pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.v_dir.get())
        if d:
            self.v_dir.set(d)

    def open_folder(self):
        p = Path(self.cfg["folder"])
        p.mkdir(parents=True, exist_ok=True)
        if SYSTEM == "Windows":
            os.startfile(p)
        else:
            subprocess.Popen(["xdg-open", str(p)])

    def apply_settings(self):
        try:
            self.cfg = self._collect()
        except Exception:
            messagebox.showerror(APP, "Revisa los valores de los ajustes.")
            return
        save_config(self.cfg)
        self._bind_hotkey()
        self.q.put(("note", "Ajustes guardados."))
        if self.active:
            self._stop()
            self.root.after(300, self.toggle)

    def _hotkey_row(self, parent):
        fr = tk.Frame(parent, bg=BG)
        self.key_entry = tk.Entry(fr, textvariable=self.v_key, state="readonly", width=11,
                                  readonlybackground=PANEL, fg=FG, relief="flat",
                                  justify="center")
        self.key_entry.pack(side="left", ipady=2)
        self.key_btn = tk.Button(fr, text="Cambiar", command=self.capture_hotkey,
                                 bg=PANEL, fg=ACCENT, relief="flat", bd=0, padx=8,
                                 cursor="hand2", activebackground="#2a2a2a",
                                 activeforeground=ACCENT, font=("Segoe UI", 9, "bold"))
        self.key_btn.pack(side="left", padx=(6, 0))
        return fr

    def capture_hotkey(self):
        """Escucha la próxima combinación de teclas (Alt+Ñ, Ctrl+Shift+R, F8...)."""
        self.key_btn.config(state="disabled")
        self.v_key.set("pulsa teclas…")
        if self.hk is not None:  # evita que el atajo viejo se dispare mientras eliges
            try:
                keyboard.remove_hotkey(self.hk)
            except Exception:
                pass
            self.hk = None

        def run():
            try:
                combo = keyboard.read_hotkey(suppress=False)
                self.q.put(("hotkey", combo))
            except Exception as e:
                self.q.put(("hotkey_fail", str(e)))
        threading.Thread(target=run, daemon=True).start()

    def _bind_hotkey(self):
        try:
            if self.hk is not None:
                keyboard.remove_hotkey(self.hk)
            self.hk = keyboard.add_hotkey(self.cfg["hotkey"], self.save_clip)
        except Exception as e:
            self.hk = None
            self.q.put(("note", f"Atajo inválido: {e}"))

    def toggle(self):
        if self.active:
            self._stop()
        else:
            self.toggle_btn.config(state="disabled")
            threading.Thread(target=self._start, daemon=True).start()

    def _start(self):
        self.q.put(("status", "●  Iniciando…", MUTED))
        try:
            self.rec.start(self.cfg, self.cfg.get("detected"))
            self.active = True
            if self.cfg["encoder"] == "auto" and self.cfg.get("detected") != self.rec.encoder:
                self.cfg["detected"] = self.rec.encoder
                save_config(self.cfg)
            self.q.put(("status", f"●  Grabando · {self.rec.encoder} · {self.rec.capture}", ACCENT))
            self.q.put(("btn", "Detener grabación"))
            self.q.put(("note", f"Atajo {self.cfg['hotkey'].upper()} guarda los últimos {self.cfg['seconds']} s."))
        except Exception as e:
            self.active = False
            self.q.put(("status", "●  Detenido", MUTED))
            self.q.put(("btn", "Iniciar grabación"))
            self.q.put(("error", str(e)))

    def _stop(self):
        self.active = False
        self.rec.stop()
        self.status.config(text="●  Detenido", fg=MUTED)
        self.toggle_btn.config(text="Iniciar grabación", state="normal")

    def save_clip(self):
        def run():
            try:
                p = self.rec.save()
                self.q.put(("saved", str(p)))
            except Exception as e:
                self.q.put(("note", str(e)))
        threading.Thread(target=run, daemon=True).start()

    # ---- bandeja ----
    def _make_tray(self):
        if not pystray or Image is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Mostrar nVy", lambda: self.q.put(("show",)), default=True),
            pystray.MenuItem("Guardar clip", lambda: self.q.put(("save",))),
            pystray.MenuItem("Salir", lambda: self.q.put(("quit",))),
        )
        self.tray = pystray.Icon(APP, load_logo(64) or Image.new('RGB', (64, 64), BG), APP, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def _on_close(self):
        if self.tray:
            self.root.withdraw()
        else:
            self.root.iconify()

    def _quit(self):
        self.rec.stop()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    # ---- cola de eventos (hilos -> Tk) ----
    def _poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                k = m[0]
                if k == "status":
                    self.status.config(text=m[1], fg=m[2])
                elif k == "btn":
                    self.toggle_btn.config(text=m[1], state="normal")
                elif k == "note":
                    self.note.config(text=m[1])
                elif k == "error":
                    messagebox.showerror(APP, m[1])
                elif k == "saved":
                    self.note.config(text=f"Clip guardado: {m[1]}")
                    if SYSTEM == "Windows":
                        import winsound
                        threading.Thread(target=winsound.Beep, args=(1000, 150), daemon=True).start()
                elif k == "show":
                    self.root.deiconify()
                    self.root.lift()
                elif k == "hotkey":
                    self.v_key.set(m[1])
                    self.cfg["hotkey"] = m[1]
                    save_config(self.cfg)
                    self._bind_hotkey()
                    self.key_btn.config(state="normal")
                    self.note.config(text=f"Atajo guardado: {m[1].upper()}")
                elif k == "hotkey_fail":
                    self.v_key.set(self.cfg["hotkey"])
                    self._bind_hotkey()
                    self.key_btn.config(state="normal")
                    self.note.config(text="No se pudo leer el atajo: " + m[1])
                elif k == "save":
                    self.save_clip()
                elif k == "quit":
                    self._quit()
                    return
        except queue.Empty:
            pass
        if self.active and not self.rec.running():
            self.active = False
            err = self.rec.log_tail()
            was_dd = self.rec.capture == "ddagrab"
            self.rec.stop()
            self.status.config(text="●  Detenido", fg=MUTED)
            self.toggle_btn.config(text="Iniciar grabación", state="normal")
            if was_dd and self.cfg.get("capture", "auto") == "auto":
                self.cfg["no_dd"] = True
                save_config(self.cfg)
                self.note.config(text="Cambiando a captura compatible…")
                self.root.after(600, self.toggle)
            else:
                self.note.config(text="La captura se detuvo inesperadamente. " + err)
        self.root.after(250, self._poll)

    def run(self):
        self.root.mainloop()


def single_instance():
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 47633))
        sock.listen(1)
        return sock
    except OSError:
        return None


if __name__ == "__main__":
    lock = single_instance()
    if lock is None:
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(APP, "nVy ya está abierto. Búscalo en la bandeja del sistema.")
        sys.exit(0)
    App().run()
