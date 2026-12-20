#!/usr/bin/env python3
"""nVy - clipea con un atajo.

Presionas tu atajo: nVy graba N segundos de pantalla + el audio del PC (música, juego, o ambos
a la vez), reproduce un sonido, y al terminar el tiempo guarda el mp4 solo. Funciona en segundo
plano (bandeja del sistema). Codificador automático: NVENC, AMD AMF, Intel QuickSync o CPU.
"""

import hashlib
import io
import json
import math
import os
import platform
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import wave
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import keyboard

PYAUDIO_ERR = ""
try:
    import pyaudiowpatch as pyaudio
except Exception as _e:
    pyaudio = None
    PYAUDIO_ERR = str(_e)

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
SOUND_MAX = 3  # segundos máximos del sonido de clip

BG, PANEL, FG, MUTED, ACCENT = "#121212", "#1c1c1c", "#e6e6e6", "#8a8a8a", "#76b900"

DEFAULTS = {
    "hotkey": "f9", "seconds": 30, "fps": 30, "mbps": 8,
    "audio": True, "audio_delay": 400, "clip_sound": "",
    "folder": str(Path.home() / "Videos" / "nVy"),
    "encoder": "auto", "capture": "auto", "detected": None, "no_dd": False,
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
    return Path(os.environ.get("APPDATA", Path.home() / ".config")) / APP / "config.json"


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
    try:
        img = Image.open(resource_dir() / "logo.png").convert("RGB")
        return img.resize((size, size), Image.LANCZOS)
    except Exception:
        return None


# --------------------------------- sonidos ---------------------------------
_TONES = {}


def tone_wav(name: str) -> bytes:
    """Sonidos de respaldo generados por código (no hace falta ningún archivo)."""
    if name not in _TONES:
        notes = {"start": [(660, 0.08), (990, 0.14)], "end": [(990, 0.08), (660, 0.14)]}[name]
        rate, frames = 44100, bytearray()
        for freq, dur in notes:
            n = int(rate * dur)
            for i in range(n):
                env = min(1.0, i / (rate * 0.01), (n - i) / (rate * 0.03))
                frames += struct.pack("<h", int(32767 * 0.35 * env * math.sin(2 * math.pi * freq * i / rate)))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        _TONES[name] = buf.getvalue()
    return _TONES[name]


def wav_seconds(f) -> float:
    with wave.open(f, "rb") as w:
        return w.getnframes() / float(w.getframerate())


def default_sound() -> str:
    """Sonido que viene con nVy: un archivo 'sonido.*' junto al .exe o dentro de él."""
    for base in (app_dir(), resource_dir()):
        for ext in (".wav", ".mp3", ".ogg", ".m4a", ".aac", ".flac"):
            f = base / f"sonido{ext}"
            if f.is_file():
                return str(f)
    return ""


def custom_wav(src: str):
    """Deja el sonido elegido como .wav de máximo SOUND_MAX s (convierte mp3/ogg/m4a con ffmpeg)."""
    if not src:
        return None
    p = Path(src)
    if not p.is_file():
        return None
    try:
        if p.suffix.lower() == ".wav" and wav_seconds(str(p)) <= SOUND_MAX + 0.5:
            return str(p)
    except Exception:
        pass
    ff = find_ffmpeg()
    if not ff:
        return None
    key = hashlib.md5(f"{p}|{p.stat().st_mtime_ns}".encode()).hexdigest()[:10]
    out = config_path().parent / f"sonido_{key}.wav"
    try:
        if not out.exists() or out.stat().st_size == 0:
            out.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(p),
                            "-t", str(SOUND_MAX), "-vn", "-ac", "2", "-ar", "44100", str(out)],
                           capture_output=True, timeout=30, creationflags=NOWIN)
        return str(out) if out.exists() and out.stat().st_size > 0 else None
    except Exception:
        return None


def _play(src, from_memory: bool):
    if SYSTEM != "Windows":
        return
    try:
        import winsound
        winsound.PlaySound(src, winsound.SND_MEMORY if from_memory else winsound.SND_FILENAME)
    except Exception:
        pass


def play_clip_sound(cfg) -> float:
    """Suena el sonido de clip (el elegido, el sonido.* incluido o uno de respaldo).
    No bloquea. Devuelve cuánto dura, en segundos."""
    wav = custom_wav(cfg.get("clip_sound") or default_sound())
    data = None if wav else tone_wav("start")
    try:
        dur = wav_seconds(io.BytesIO(data) if data else wav)
    except Exception:
        dur = 0.6
    threading.Thread(target=_play, args=(data or wav, data is not None), daemon=True).start()
    return dur


def play_end_sound():
    threading.Thread(target=_play, args=(tone_wav("end"), True), daemon=True).start()


# --------------------------- audio del sistema ---------------------------
def audio_missing_reason() -> str:
    """Por qué no se puede grabar el audio del PC (vacío si se puede)."""
    if SYSTEM != "Windows":
        return "el audio del PC solo funciona en Windows"
    if pyaudio is None:
        return ("esta compilación no trae la librería de audio (PyAudioWPatch)"
                + (f": {PYAUDIO_ERR}" if PYAUDIO_ERR else ""))
    return ""


def audio_check():
    """Comprueba si se puede capturar el audio del PC. Devuelve (ok, texto)."""
    why = audio_missing_reason()
    if why:
        return False, why
    loop = LoopbackAudio()
    try:
        loop.open()
        return True, loop.dev_name
    except Exception as e:
        return False, str(e)
    finally:
        loop.close()


class LoopbackAudio:
    """Captura lo que suena en el PC (WASAPI loopback: Spotify, juego, todo mezclado) y lo
    entrega a ffmpeg como PCM. Si no suena nada, rellena con silencio para mantener la sincronía."""

    def __init__(self):
        self.pa = None
        self.stream = None
        self.rate = 48000
        self.ch = 2
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.running = False
        self.thread = None
        self.mute_until = 0.0
        self.dev_name = ""

    def open(self):
        pa = pyaudio.PyAudio()
        try:
            try:
                dev = pa.get_default_wasapi_loopback()
            except Exception:
                api = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
                dev = pa.get_device_info_by_index(api["defaultOutputDevice"])
                if not dev.get("isLoopbackDevice"):
                    for lb in pa.get_loopback_device_info_generator():
                        if dev["name"] in lb["name"]:
                            dev = lb
                            break
                    else:
                        raise RuntimeError("no encontré la salida de audio para capturar")
            self.rate = int(dev["defaultSampleRate"])
            self.ch = max(1, int(dev["maxInputChannels"]))
            self.dev_name = dev["name"]
            self.stream = pa.open(format=pyaudio.paInt16, channels=self.ch, rate=self.rate,
                                  input=True, input_device_index=dev["index"],
                                  frames_per_buffer=1024, stream_callback=self._cb)
            self.pa = pa
        except Exception:
            pa.terminate()
            raise

    def _cb(self, data, frames, t, status):
        with self.lock:
            self.buf += data
        return (None, pyaudio.paContinue)

    def pump(self, sink, mute_until=0.0):
        """Empieza a mandar audio a `sink`. Hasta `mute_until` (perf_counter) manda silencio,
        para que el sonido del clip no quede dentro de la grabación."""
        self.unpump()
        self.mute_until = mute_until
        with self.lock:
            self.buf.clear()
        self.running = True
        self.thread = threading.Thread(target=self._run, args=(sink,), daemon=True)
        self.thread.start()

    def unpump(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=0.5)
            self.thread = None

    def _run(self, sink):
        fb = self.ch * 2
        t0 = time.perf_counter()
        written = 0
        while self.running:
            time.sleep(0.01)
            need = int((time.perf_counter() - t0) * self.rate) - written
            if need <= 0:
                continue
            with self.lock:
                avail = len(self.buf) // fb
                limit = self.rate // 4  # no acumular más de 0.25 s de retraso
                if avail > limit:
                    del self.buf[: (avail - limit) * fb]
                    avail = limit
                take = min(avail, need)
                chunk = bytes(self.buf[: take * fb])
                del self.buf[: take * fb]
            if take == 0:
                if need < self.rate // 10:
                    continue
                take = need - self.rate // 30  # nada suena: rellena con silencio
                chunk = bytes(take * fb)
            if self.mute_until and time.perf_counter() < self.mute_until:
                chunk = bytes(len(chunk))
            try:
                sink.write(chunk)
                sink.flush()
            except Exception:
                break
            written += take

    def close(self):
        self.unpump()
        try:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
        except Exception:
            pass
        try:
            if self.pa:
                self.pa.terminate()
        except Exception:
            pass
        self.stream = self.pa = None


# ------------------------------- grabador -------------------------------
class Recorder:
    def __init__(self):
        self.ffmpeg = ""
        self.encoder = ""
        self.capture = ""
        self.audio_ok = False
        self.audio_note = ""
        self.log = Path(tempfile.gettempdir()) / "nvy_clip.log"

    def _works(self, name, mbps) -> bool:
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error",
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
            return ["gdigrab"] if no_dd else ["ddagrab", "gdigrab"]  # ddagrab usa la GPU
        if SYSTEM == "Linux":
            return ["x11grab"]
        raise RuntimeError("Sistema no soportado (solo Windows y Linux/X11).")

    def _cmd(self, cfg, enc, cap, out, audio=None) -> list:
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
            src = ["-f", "x11grab", "-framerate", str(fps), "-i", os.environ.get("DISPLAY", ":0.0")]
        a_in, a_out, maps = [], [], []
        if audio:
            a_in = ["-thread_queue_size", "1024", "-f", "s16le",
                    "-ar", str(audio.rate), "-ac", str(audio.ch), "-i", "pipe:0"]
            af = "aresample=async=1000"
            delay = int(cfg.get("audio_delay", 0))
            if delay > 0:
                af += f",adelay={delay}:all=1"
            a_out = ["-c:a", "aac", "-b:a", "160k", "-ac", "2", "-af", af]
            maps = ["-map", "0:v:0", "-map", "1:a:0"]
        return [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                *src, *a_in, *vf, *maps, *enc_args(enc, cfg["mbps"]), *pix, *a_out,
                "-g", str(fps * 2),
                "-t", str(cfg["seconds"]), "-movflags", "+faststart", str(out)]

    @staticmethod
    def _alive(proc, wait=3.0) -> bool:
        """True si ffmpeg arrancó bien: sigue vivo pasados `wait` s o ya terminó sin error."""
        try:
            return proc.wait(timeout=wait) == 0
        except subprocess.TimeoutExpired:
            return True

    def _launch(self, cfg, loop, out, mute_until):
        """Prueba audio/codificador/captura hasta que ffmpeg arranque. -> (proc, enc, cap, audio)"""
        wanted, cached = cfg.get("encoder", "auto"), cfg.get("detected")
        err = ""
        for use_audio in ([True, False] if loop else [False]):
            for i, enc in enumerate(self._encoders(wanted, cached)):
                # el primero (el que ya funcionó) va sin probar para no demorar el clip
                if wanted == "auto" and i > 0 and not self._works(enc, cfg["mbps"]):
                    continue
                for cap in self._captures(cfg.get("capture", "auto"), cfg.get("no_dd", False)):
                    with open(self.log, "wb") as log:
                        proc = subprocess.Popen(
                            self._cmd(cfg, enc, cap, out, loop if use_audio else None),
                            stdin=subprocess.PIPE, stdout=log, stderr=log, creationflags=NOWIN)
                    if use_audio:
                        loop.pump(proc.stdin, mute_until)
                    if self._alive(proc):
                        return proc, enc, cap, use_audio
                    if use_audio:
                        loop.unpump()
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                    err = self.log.read_text(errors="ignore")[-300:]
                    try:
                        out.unlink()
                    except OSError:
                        pass
            if use_audio:
                self.audio_note = "no se pudo unir el audio al video"
        raise RuntimeError("No se pudo iniciar la captura.\n" + err)

    def record(self, cfg: dict, mute_until: float = 0.0) -> Path:
        """Graba cfg['seconds'] segundos y guarda el mp4. Bloquea hasta terminar."""
        self.ffmpeg = find_ffmpeg()
        if not self.ffmpeg:
            raise RuntimeError("No encuentro ffmpeg dentro de nVy.")
        self.encoder = self.capture = self.audio_note = ""
        self.audio_ok = False
        out_dir = Path(cfg["folder"])
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"nVy_{datetime.now():%Y%m%d_%H%M%S}.mp4"

        loop = None
        if cfg.get("audio", True):
            why = audio_missing_reason()
            if why:
                self.audio_note = why
            else:
                try:
                    loop = LoopbackAudio()
                    loop.open()
                except Exception as e:
                    loop = None
                    self.audio_note = str(e)
        proc = None
        try:
            proc, self.encoder, self.capture, self.audio_ok = self._launch(cfg, loop, out, mute_until)
            try:
                proc.wait(timeout=cfg["seconds"] + 30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        finally:
            if loop:
                loop.close()
            if proc is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
        if proc.returncode != 0 or not out.exists() or out.stat().st_size < 2048:
            try:
                err = self.log.read_text(errors="ignore")[-300:].strip()
            except Exception:
                err = ""
            raise RuntimeError("El clip no se guardó bien.\n" + err)
        return out


# --------------------------------- ventana ---------------------------------
class App:
    def __init__(self):
        self.cfg = load_config()
        self.rec = Recorder()
        self.q = queue.Queue()
        self.busy = False
        self.audio_state = None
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
        threading.Thread(target=custom_wav, args=(self.cfg["clip_sound"] or default_sound(),),
                         daemon=True).start()
        threading.Thread(target=self._check_audio, daemon=True).start()

    # ---- UI ----
    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure("TCombobox", fieldbackground=PANEL, background=PANEL,
                    foreground=FG, arrowcolor=ACCENT, bordercolor=PANEL)
        s.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
        s.configure("TSpinbox", fieldbackground=PANEL, background=PANEL,
                    foreground=FG, arrowcolor=ACCENT, bordercolor=PANEL)

    def _btn(self, parent, text, cmd, primary=False):
        return tk.Button(parent, text=text, command=cmd, relief="flat", cursor="hand2",
                         bg=ACCENT if primary else PANEL, fg=BG if primary else FG,
                         activebackground="#8fd400" if primary else "#2a2a2a",
                         activeforeground=BG if primary else FG,
                         font=("Segoe UI", 10, "bold"), pady=9, bd=0)

    def _small_btn(self, parent, text, cmd):
        return tk.Button(parent, text=text, command=cmd, bg=PANEL, fg=ACCENT, relief="flat",
                         bd=0, padx=8, cursor="hand2", activebackground="#2a2a2a",
                         activeforeground=ACCENT, font=("Segoe UI", 9, "bold"))

    def _build(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=22, pady=(20, 6))
        if self.logo_img:
            tk.Label(head, image=self.logo_img, bg=BG).pack(side="left", padx=(0, 10))
        for ch, col in (("n", FG), ("V", ACCENT), ("y", FG)):
            tk.Label(head, text=ch, fg=col, bg=BG, font=("Segoe UI", 26, "bold")).pack(side="left")
        tk.Label(head, text="  CLIPS CON UN ATAJO", fg=MUTED, bg=BG,
                 font=("Segoe UI", 9, "bold")).pack(side="left", pady=(12, 0))

        card = tk.Frame(self.root, bg=PANEL)
        card.pack(fill="x", padx=22, pady=8)
        self.status = tk.Label(card, text=self._ready_text(), fg=MUTED, bg=PANEL,
                               font=("Segoe UI", 11, "bold"), anchor="w")
        self.status.pack(fill="x", padx=14, pady=(12, 2))
        self.note = tk.Label(card, text=self._idle_note(), fg=MUTED, bg=PANEL,
                             font=("Segoe UI", 9), anchor="w", wraplength=350, justify="left")
        self.note.pack(fill="x", padx=14, pady=(0, 12))

        tk.Label(self.root, text="AJUSTES", fg=MUTED, bg=BG,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=22, pady=(10, 4))
        box = tk.Frame(self.root, bg=BG)
        box.pack(fill="x", padx=22)

        self.v_key = tk.StringVar(value=self.cfg["hotkey"])
        self.v_sec = tk.IntVar(value=self.cfg["seconds"])
        self.v_fps = tk.StringVar(value=str(self.cfg["fps"]))
        self.v_mbps = tk.IntVar(value=self.cfg["mbps"])
        self.v_delay = tk.IntVar(value=self.cfg["audio_delay"])
        self.v_audio = tk.BooleanVar(value=self.cfg["audio"])
        self.v_snd = tk.StringVar(value=self.cfg["clip_sound"])
        self.v_sndname = tk.StringVar(value=self._snd_label(self.cfg["clip_sound"]))
        self.v_dir = tk.StringVar(value=self.cfg["folder"])

        rows = [
            ("Atajo para clipear", self._key_row(box)),
            ("Duración del clip (s)", ttk.Spinbox(box, from_=5, to=300, textvariable=self.v_sec, width=12)),
            ("Sonido del clip", self._sound_row(box)),
            ("FPS", ttk.Combobox(box, textvariable=self.v_fps, values=["24", "30", "60"],
                                 state="readonly", width=10)),
            ("Calidad (Mbps)", ttk.Spinbox(box, from_=2, to=50, textvariable=self.v_mbps, width=12)),
            ("Sincronía audio (ms)", ttk.Spinbox(box, from_=0, to=3000, increment=50,
                                                 textvariable=self.v_delay, width=12)),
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

        tk.Checkbutton(self.root, text="Grabar el sonido del PC (música, juegos, o ambos)",
                       variable=self.v_audio, bg=BG, fg=FG, selectcolor=PANEL,
                       activebackground=BG, activeforeground=FG,
                       font=("Segoe UI", 9)).pack(anchor="w", padx=18, pady=(8, 0))
        self._btn(self.root, "Abrir carpeta de clips", self.open_folder).pack(
            fill="x", padx=22, pady=(10, 3))
        self._btn(self.root, "Guardar ajustes", self.apply_settings, primary=True).pack(
            fill="x", padx=22, pady=(3, 14))
        self.root.update_idletasks()
        self.root.geometry(f"420x{self.root.winfo_reqheight() + 8}")

    def _key_row(self, parent):
        fr = tk.Frame(parent, bg=BG)
        tk.Entry(fr, textvariable=self.v_key, state="readonly", width=11,
                 readonlybackground=PANEL, fg=FG, relief="flat",
                 justify="center").pack(side="left", ipady=2)
        self.key_btn = self._small_btn(fr, "Cambiar", self.capture_hotkey)
        self.key_btn.pack(side="left", padx=(6, 0))
        return fr

    def _sound_row(self, parent):
        fr = tk.Frame(parent, bg=BG)
        tk.Entry(fr, textvariable=self.v_sndname, state="readonly", width=10,
                 readonlybackground=PANEL, fg=FG, relief="flat",
                 justify="center").pack(side="left", ipady=2)
        self._small_btn(fr, "Elegir", self.pick_sound).pack(side="left", padx=(6, 0))
        self._small_btn(fr, "✕", self.clear_sound).pack(side="left", padx=(6, 0))
        return fr

    @staticmethod
    def _snd_label(path: str) -> str:
        if path:
            return Path(path).name
        d = default_sound()
        return Path(d).name if d else "predeterminado"

    def _ready_text(self) -> str:
        return f"●  Listo · {self.cfg['hotkey'].upper()} para clipear"

    def _idle_note(self) -> str:
        txt = (f"{self.cfg['hotkey'].upper()} graba {self.cfg['seconds']} s y lo guarda solo. "
               "Puedes cerrar la ventana: nVy sigue en la bandeja.")
        if not self.cfg.get("audio", True):
            txt += "\nAudio del PC: desactivado en ajustes."
        elif self.audio_state is not None:
            ok, info = self.audio_state
            txt += f"\nAudio del PC: OK ({info})" if ok else f"\n⚠ SIN audio del PC: {info}"
        return txt

    # ---- acciones ----
    def _collect(self) -> dict:
        return {
            **self.cfg,
            "seconds": max(5, min(300, int(self.v_sec.get()))),
            "fps": int(self.v_fps.get()),
            "mbps": max(2, int(self.v_mbps.get())),
            "audio": bool(self.v_audio.get()),
            "audio_delay": max(0, int(self.v_delay.get())),
            "folder": self.v_dir.get().strip() or DEFAULTS["folder"],
            "clip_sound": self.v_snd.get().strip(),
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

    def pick_sound(self):
        f = filedialog.askopenfilename(
            title="Sonido del clip",
            filetypes=[("Audio", "*.wav *.mp3 *.ogg *.m4a *.aac *.flac"), ("Todos", "*.*")])
        if f:
            self.v_snd.set(f)
            self.v_sndname.set(self._snd_label(f))
            threading.Thread(target=play_clip_sound, args=({"clip_sound": f},), daemon=True).start()
            self.note.config(text=f"Sonido elegido (se usan los primeros {SOUND_MAX} s). "
                                  "Pulsa Guardar ajustes.")

    def clear_sound(self):
        self.v_snd.set("")
        self.v_sndname.set(self._snd_label(""))

    def apply_settings(self):
        try:
            self.cfg = self._collect()
        except Exception:
            messagebox.showerror(APP, "Revisa los valores de los ajustes.")
            return
        save_config(self.cfg)
        threading.Thread(target=custom_wav, args=(self.cfg["clip_sound"] or default_sound(),),
                         daemon=True).start()
        threading.Thread(target=self._check_audio, daemon=True).start()
        self.q.put(("note", "Ajustes guardados."))
        self.status.config(text=self._ready_text())

    def _check_audio(self):
        self.q.put(("audio", audio_check() if self.cfg.get("audio", True) else None))

    # ---- atajo ----
    def capture_hotkey(self):
        """Escucha la próxima combinación de teclas (F8, Ctrl+Shift+R, Alt+Ñ...)."""
        self.key_btn.config(state="disabled")
        self.v_key.set("pulsa teclas…")
        self._unbind()  # evita que se dispare un atajo mientras eliges

        def run():
            try:
                self.q.put(("hotkey", keyboard.read_hotkey(suppress=False)))
            except Exception as e:
                self.q.put(("hotkey_fail", str(e)))
        threading.Thread(target=run, daemon=True).start()

    def _unbind(self):
        if self.hk is not None:
            try:
                keyboard.remove_hotkey(self.hk)
            except Exception:
                pass
            self.hk = None

    def _bind_hotkey(self):
        self._unbind()
        try:
            self.hk = keyboard.add_hotkey(self.cfg["hotkey"], self.clip)
        except Exception as e:
            self.q.put(("note", f"Atajo inválido ({self.cfg['hotkey']}): {e}"))

    # ---- clipear: presionas, graba N segundos y guarda solo ----
    def clip(self):
        if self.busy:
            self.q.put(("note", "Ya estoy grabando un clip…"))
            return
        self.busy = True
        threading.Thread(target=self._job, daemon=True).start()

    def _job(self):
        self.q.put(("status", f"●  Grabando clip · {self.cfg['seconds']} s", ACCENT))
        self.q.put(("note", "Grabando… se guardará solo al terminar."))
        try:
            t0 = time.perf_counter()
            dur = play_clip_sound(self.cfg)  # suena ya, pero se silencia dentro de la grabación
            path = self.rec.record(self.cfg, t0 + dur + 0.2)
            if self.cfg.get("encoder", "auto") == "auto" and self.cfg.get("detected") != self.rec.encoder:
                self.cfg["detected"] = self.rec.encoder
                save_config(self.cfg)
            play_end_sound()
            if self.rec.audio_ok:
                aud = "con audio"
            elif not self.cfg.get("audio", True):
                aud = "SIN audio (desactivado en ajustes)"
            else:
                aud = "SIN AUDIO: " + (self.rec.audio_note or "no se pudo capturar el sonido del PC")
            self.q.put(("saved", str(path), aud))
        except Exception as e:
            msg = str(e)
            if self.rec.capture == "ddagrab" and self.cfg.get("capture", "auto") == "auto":
                self.cfg["no_dd"] = True
                save_config(self.cfg)
                msg += "\nProbaré otra forma de captura en el próximo clip."
            self.q.put(("error", msg))
        finally:
            self.busy = False

    # ---- bandeja ----
    def _make_tray(self):
        if not pystray or Image is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Mostrar nVy", lambda: self.q.put(("show",)), default=True),
            pystray.MenuItem("Salir", lambda: self.q.put(("quit",))),
        )
        self.tray = pystray.Icon(APP, load_logo(64) or Image.new("RGB", (64, 64), BG), APP, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def _notify(self, msg: str):
        if self.tray:
            try:
                self.tray.notify(msg[:200], APP)
            except Exception:
                pass

    def _on_close(self):
        if self.tray:
            self.root.withdraw()
        else:
            self.root.iconify()

    def _quit(self):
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
                elif k == "note":
                    self.note.config(text=m[1])
                elif k == "saved":
                    self.status.config(text=self._ready_text(), fg=MUTED)
                    self.note.config(text=f"Clip guardado ({m[2]}): {m[1]}")
                    if m[2].startswith("SIN"):
                        self._notify(f"Clip guardado {m[2]}")
                elif k == "error":
                    self.status.config(text=self._ready_text(), fg=MUTED)
                    self.note.config(text=m[1])
                    self._notify(m[1])
                elif k == "audio":
                    self.audio_state = m[1]
                    if not self.busy:
                        self.note.config(text=self._idle_note())
                elif k == "hotkey":
                    self.cfg["hotkey"] = m[1]
                    save_config(self.cfg)
                    self.v_key.set(m[1])
                    self._bind_hotkey()
                    self.key_btn.config(state="normal")
                    self.note.config(text=f"Atajo guardado: {m[1].upper()}")
                    if not self.busy:
                        self.status.config(text=self._ready_text(), fg=MUTED)
                elif k == "hotkey_fail":
                    self.v_key.set(self.cfg["hotkey"])
                    self._bind_hotkey()
                    self.key_btn.config(state="normal")
                    self.note.config(text="No se pudo leer el atajo: " + m[1])
                elif k == "show":
                    self.root.deiconify()
                    self.root.lift()
                elif k == "quit":
                    self._quit()
                    return
        except queue.Empty:
            pass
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
