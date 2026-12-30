#!/usr/bin/env python3
"""
MP5 Studio Desktop — Native Windows GUI Recorder, Converter & CBF Player
Supports MP5\\x02 (CBF Video + CBF Linear-Interpolated Audio) and reads MP5\\x01.
"""

import ctypes
import ctypes.wintypes
import io
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
import cv2
import numpy as np
import sounddevice as sd
from PIL import Image, ImageGrab, ImageTk

MAGIC_V1 = b"MP5\x01"
MAGIC_V2 = b"MP5\x02"
HEADER_FMT = "<4sHHII B 7s"   # 24 bytes LE
HEADER_SIZE = struct.calcsize(HEADER_FMT)
FRAME_HDR_FMT = "<ffBI"       # ts_ms (f32), dt_ms (f32), hint (u8), len (u32) = 13 bytes
FRAME_HDR_SIZE = struct.calcsize(FRAME_HDR_FMT)
AUDIO_HDR_FMT = "<IBI"        # sample_rate (u32), channels (u8), byte_len (u32) = 9 bytes
AUDIO_HDR_SIZE = struct.calcsize(AUDIO_HDR_FMT)
FLAG_CBF = 0x01
FLAG_CUTS = 0x02
FLAG_AUDIO = 0x04


def list_open_windows():
    """Return list of (label, (left, top, right, bottom)) for visible Windows app windows."""
    user32 = ctypes.windll.user32
    found = [("Full Screen", None)]
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in ("Program Manager", "Settings", "Microsoft Text Input Application"):
            return True
        rect = ctypes.wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        if rect.right - rect.left < 120 or rect.bottom - rect.top < 80:
            return True
        short = (title[:38] + "...") if len(title) > 41 else title
        found.append((short, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def encode_mp5_file(
    path: Path,
    width: int,
    height: int,
    duration_ms: float,
    frames: list,
    audio_pcm: bytes = b"",
    sample_rate: int = 44100,
    channels: int = 1,
    cbf_flag: bool = True,
):
    has_audio = len(audio_pcm) > 0
    flags = (FLAG_CBF | FLAG_CUTS) if cbf_flag else 0x00
    if has_audio:
        flags |= FLAG_AUDIO
    magic = MAGIC_V2 if has_audio else MAGIC_V1
    with path.open("wb") as f:
        f.write(struct.pack(HEADER_FMT, magic, width, height, max(0, int(round(duration_ms))), len(frames), flags, b"\x00" * 7))
        for ts, dt, hint, payload in frames:
            f.write(struct.pack(FRAME_HDR_FMT, float(ts), float(dt), int(hint) & 0xFF, len(payload)))
            f.write(payload)
        if has_audio:
            f.write(struct.pack(AUDIO_HDR_FMT, int(sample_rate), int(channels), len(audio_pcm)))
            f.write(audio_pcm)


def decode_mp5_file(path: Path):
    data = path.read_bytes()
    if len(data) < HEADER_SIZE:
        raise ValueError("File too small for MP5 header.")
    magic, width, height, duration_ms, frame_count, flags, _ = struct.unpack_from(HEADER_FMT, data, 0)
    if magic not in (MAGIC_V1, MAGIC_V2):
        raise ValueError("Invalid MP5\\x01 / MP5\\x02 magic header.")

    frames = []
    off = HEADER_SIZE
    for _ in range(frame_count):
        if off + FRAME_HDR_SIZE > len(data):
            break
        ts, dt, hint, plen = struct.unpack_from(FRAME_HDR_FMT, data, off)
        off += FRAME_HDR_SIZE
        if off + plen > len(data):
            break
        payload = data[off : off + plen]
        off += plen
        bgr = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
        if bgr is not None:
            frames.append((ts, dt, hint, cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))

    audio = None
    if (flags & FLAG_AUDIO) and off + AUDIO_HDR_SIZE <= len(data):
        sr, ch, alen = struct.unpack_from(AUDIO_HDR_FMT, data, off)
        off += AUDIO_HDR_SIZE
        if off + alen <= len(data) and alen > 0:
            pcm_bytes = data[off : off + alen]
            samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                samples = samples.reshape(-1, ch)
            else:
                samples = samples.reshape(-1, 1)
            audio = {"sr": sr, "ch": ch, "samples": samples, "raw": pcm_bytes}

    return width, height, duration_ms, flags, frames, audio


def extract_audio_ffmpeg(video_path: str, target_sr: int = 44100):
    ff = shutil.which("ffmpeg")
    if not ff:
        return b"", target_sr, 1
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = Path(tf.name)
    try:
        subprocess.run(
            [ff, "-y", "-i", video_path, "-vn", "-acodec", "pcm_s16le", "-ar", str(target_sr), "-ac", "1", str(wav_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        if not wav_path.exists() or wav_path.stat().st_size <= 44:
            return b"", target_sr, 1
        with wave.open(str(wav_path), "rb") as wf:
            return wf.readframes(wf.getnframes()), wf.getframerate(), wf.getnchannels()
    except Exception:
        return b"", target_sr, 1
    finally:
        wav_path.unlink(missing_ok=True)


class MP5StudioApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title("MP5 Studio — CBF Audio + Video (MP5\\x02)")
        self.geometry("1060x730")
        self.minsize(900, 620)

        # Recorder state
        self.rec_running = False
        self.rec_thread = None
        self.rec_frames = []
        self.rec_audio_pcm = b""
        self.rec_audio_sr = 44100
        self.rec_audio_ch = 1
        self._mic_chunks = []
        self._mic_stream = None
        self.rec_w = 960
        self.rec_h = 540
        self.rec_dur_ms = 0.0
        self.rec_bytes = HEADER_SIZE
        self.rec_cuts = 0
        self._preview_tk = None

        # Player state
        self.pl_frames = []
        self.pl_audio = None  # { sr, ch, samples (N, ch) float32 }
        self.pl_audio_pos = 0.0
        self._out_stream = None
        self._audio_lock = threading.Lock()
        self.pl_w = 960
        self.pl_h = 540
        self.pl_dur_ms = 0.0
        self.pl_playing = False
        self.pl_head_ms = 0.0
        self.pl_last_t = time.perf_counter()
        self.pl_cbf = True
        self._player_tk = None

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(14, self._player_tick)

    def _on_close(self):
        self.rec_running = False
        self._stop_audio_streams()
        self.destroy()

    def _stop_audio_streams(self):
        if self._mic_stream:
            try:
                self._mic_stream.stop()
                self._mic_stream.close()
            except Exception:
                pass
            self._mic_stream = None
        if self._out_stream:
            try:
                self._out_stream.stop()
                self._out_stream.close()
            except Exception:
                pass
            self._out_stream = None

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(12, 4))
        ctk.CTkLabel(hdr, text="MP5 STUDIO", font=ctk.CTkFont(size=24, weight="bold"), text_color="#38bdf8").pack(side="left")
        ctk.CTkLabel(hdr, text="  Clip Between Frames — Audio + Video  •  MP5\\x02", text_color="#94a3b8").pack(side="left", pady=(4, 0))

        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(4, 14))
        self.tab_rec = self.tabs.add("Recorder")
        self.tab_play = self.tabs.add("CBF Player")

        self._build_recorder_tab()
        self._build_player_tab()

    # ---------- Recorder Tab ----------
    def _build_recorder_tab(self):
        ctrl = ctk.CTkFrame(self.tab_rec)
        ctrl.pack(fill="x", padx=8, pady=8)

        self.btn_rec = ctk.CTkButton(ctrl, text="● Record Screen", fg_color="#0284c7", hover_color="#0369a1", command=self.start_recording)
        self.btn_rec.pack(side="left", padx=6, pady=8)
        self.btn_stop = ctk.CTkButton(ctrl, text="■ Stop", fg_color="#dc2626", hover_color="#b91c1c", state="disabled", command=self.stop_recording)
        self.btn_stop.pack(side="left", padx=4, pady=8)
        self.btn_import = ctk.CTkButton(ctrl, text="Import Video", width=105, command=self.import_video)
        self.btn_import.pack(side="left", padx=4, pady=8)
        self.btn_img = ctk.CTkButton(ctrl, text="+ Image", width=76, command=self.import_image)
        self.btn_img.pack(side="left", padx=3, pady=8)
        self.btn_txt = ctk.CTkButton(ctrl, text="+ Text", width=68, command=self.add_text_slide)
        self.btn_txt.pack(side="left", padx=3, pady=8)
        self.btn_save = ctk.CTkButton(ctrl, text="Save .mp5", width=88, state="disabled", command=self.save_mp5)
        self.btn_save.pack(side="left", padx=4, pady=8)
        self.btn_send = ctk.CTkButton(ctrl, text="Player →", width=80, state="disabled", command=self.send_to_player)
        self.btn_send.pack(side="left", padx=4, pady=8)
        self.rec_status = ctk.CTkLabel(ctrl, text="IDLE", text_color="#94a3b8", font=ctk.CTkFont(weight="bold"))
        self.rec_status.pack(side="right", padx=12)

        opts = ctk.CTkFrame(self.tab_rec)
        opts.pack(fill="x", padx=8, pady=(0, 8))

        ctk.CTkLabel(opts, text="App:").pack(side="left", padx=(8, 3), pady=6)
        self._win_map = dict(list_open_windows())
        self.win_var = ctk.StringVar(value="Full Screen")
        self.win_menu = ctk.CTkOptionMenu(opts, values=list(self._win_map.keys()), variable=self.win_var, width=155)
        self.win_menu.pack(side="left", padx=3)
        ctk.CTkButton(opts, text="↻", width=30, command=self._refresh_windows).pack(side="left", padx=(0, 6))

        ctk.CTkLabel(opts, text="Res:").pack(side="left", padx=(4, 3), pady=6)
        self.res_var = ctk.StringVar(value="960x540")
        ctk.CTkOptionMenu(opts, values=["640x360", "960x540", "1280x720"], variable=self.res_var, width=102).pack(side="left", padx=3)

        ctk.CTkLabel(opts, text="FPS:").pack(side="left", padx=(6, 3))
        self.fps_var = ctk.StringVar(value="60")
        ctk.CTkOptionMenu(opts, values=["30", "60", "120", "Uncapped"], variable=self.fps_var, width=90).pack(side="left", padx=3)

        self.mic_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opts, text="Mic", variable=self.mic_var, width=56).pack(side="left", padx=8)

        ctk.CTkLabel(opts, text="Q:").pack(side="left", padx=(4, 2))
        self.qual_var = ctk.IntVar(value=80)
        ctk.CTkSlider(opts, from_=40, to=100, variable=self.qual_var, width=100).pack(side="left", padx=3)
        self.qual_lbl = ctk.CTkLabel(opts, text="80", width=28)
        self.qual_lbl.pack(side="left", padx=(0, 6))
        self.qual_var.trace_add("write", lambda *_: self.qual_lbl.configure(text=str(self.qual_var.get())))

        self.rec_preview_lbl = ctk.CTkLabel(self.tab_rec, text="Click 'Record Screen' or 'Import Video + Audio → .mp5' to begin", fg_color="#07090e", corner_radius=8)
        self.rec_preview_lbl.pack(fill="both", expand=True, padx=8, pady=4)

        stats = ctk.CTkFrame(self.tab_rec)
        stats.pack(fill="x", padx=8, pady=(6, 4))
        self.st_frames = ctk.CTkLabel(stats, text="Frames: 0")
        self.st_dur = ctk.CTkLabel(stats, text="Duration: 0.00s")
        self.st_dt = ctk.CTkLabel(stats, text="Avg dt: 0.0ms")
        self.st_audio = ctk.CTkLabel(stats, text="Audio: 0.0 KB")
        self.st_size = ctk.CTkLabel(stats, text="Total: 0.0 KB")
        for w in (self.st_frames, self.st_dur, self.st_dt, self.st_audio, self.st_size):
            w.pack(side="left", expand=True, pady=6)

    def _refresh_windows(self):
        self._win_map = dict(list_open_windows())
        vals = list(self._win_map.keys())
        self.win_menu.configure(values=vals)
        if self.win_var.get() not in self._win_map:
            self.win_var.set("Full Screen")

    def import_image(self):
        path = filedialog.askopenfilename(filetypes=[("Images", "*.png *.jpg *.jpeg *.webp *.bmp"), ("All files", "*.*")])
        if not path:
            return
        w, h = map(int, self.res_var.get().split("x"))
        self.rec_w, self.rec_h = w, h
        im = Image.open(path).convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="WEBP", quality=self.qual_var.get(), method=1)
        payload = buf.getvalue()
        ts_ms = (self.rec_dur_ms + 1000.0) if self.rec_frames else 0.0
        dt_ms = 1000.0 if self.rec_frames else 0.0
        self.rec_frames.append((ts_ms, dt_ms, 1, payload))
        self.rec_dur_ms = ts_ms
        self.rec_bytes += FRAME_HDR_SIZE + len(payload)
        self.rec_cuts += 1
        self._update_rec_ui(im.copy())
        self._finish_recording_ui()

    def add_text_slide(self):
        dlg = ctk.CTkInputDialog(text="Enter text for slide frame:", title="Add Text Frame")
        txt = dlg.get_input()
        if not txt:
            return
        w, h = map(int, self.res_var.get().split("x"))
        self.rec_w, self.rec_h = w, h
        canvas = np.full((h, w, 3), (15, 19, 30), dtype=np.uint8)
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = max(0.8, min(2.2, w / 480.0))
        thick = max(2, int(scale * 2))
        (tw, th), _ = cv2.getTextSize(txt, font, scale, thick)
        cv2.putText(canvas, txt, ((w - tw) // 2, (h + th) // 2), font, scale, (240, 245, 255), thick, cv2.LINE_AA)
        im = Image.fromarray(canvas)
        buf = io.BytesIO()
        im.save(buf, format="WEBP", quality=self.qual_var.get(), method=1)
        payload = buf.getvalue()
        ts_ms = (self.rec_dur_ms + 1500.0) if self.rec_frames else 0.0
        dt_ms = 1500.0 if self.rec_frames else 0.0
        self.rec_frames.append((ts_ms, dt_ms, 1, payload))
        self.rec_dur_ms = ts_ms
        self.rec_bytes += FRAME_HDR_SIZE + len(payload)
        self.rec_cuts += 1
        self._update_rec_ui(im.copy())
        self._finish_recording_ui()

    def start_recording(self):
        if self.rec_running:
            return
        w, h = map(int, self.res_var.get().split("x"))
        self.rec_w, self.rec_h = w, h
        self.rec_frames = []
        self.rec_audio_pcm = b""
        self.rec_audio_sr = 44100
        self.rec_audio_ch = 1
        self._mic_chunks = []
        self.rec_dur_ms = 0.0
        self.rec_bytes = HEADER_SIZE
        self.rec_cuts = 0
        self.rec_running = True

        if self.mic_var.get():
            try:
                def mic_cb(indata, frames, time_info, status):
                    if self.rec_running:
                        self._mic_chunks.append(bytes(indata))
                self._mic_stream = sd.RawInputStream(samplerate=44100, channels=1, dtype="int16", callback=mic_cb)
                self._mic_stream.start()
            except Exception:
                self._mic_stream = None

        self.btn_rec.configure(state="disabled")
        self.btn_import.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.btn_save.configure(state="disabled")
        self.btn_send.configure(state="disabled")
        self.rec_status.configure(text="RECORDING A/V" if self._mic_stream else "RECORDING", text_color="#f87171")

        self.rec_thread = threading.Thread(target=self._record_loop, args=(w, h, self.qual_var.get(), self.fps_var.get()), daemon=True)
        self.rec_thread.start()

    def stop_recording(self):
        self.rec_running = False
        if self._mic_stream:
            try:
                self._mic_stream.stop()
                self._mic_stream.close()
            except Exception:
                pass
            self._mic_stream = None
            self.rec_audio_pcm = b"".join(self._mic_chunks)

    def _record_loop(self, w: int, h: int, quality: int, fps_str: str):
        min_interval = 0.0 if fps_str == "Uncapped" else (1.0 / int(fps_str))
        t0 = time.perf_counter()
        last_t = t0
        prev_thumb = None
        last_ui = 0.0

        while self.rec_running:
            now = time.perf_counter()
            if min_interval > 0 and (now - last_t) < min_interval and self.rec_frames:
                time.sleep(0.001)
                continue

            ts_ms = (now - t0) * 1000.0
            dt_ms = 0.0 if not self.rec_frames else max(0.1, (now - last_t) * 1000.0)
            last_t = now

            bbox = self._win_map.get(self.win_var.get())
            shot = ImageGrab.grab(bbox=bbox).resize((w, h), Image.Resampling.BILINEAR)
            thumb = np.asarray(shot.resize((32, 18)), dtype=np.int16)
            hint = 0
            if prev_thumb is not None and float(np.mean(np.abs(thumb - prev_thumb))) > 42.0:
                hint = 1
                self.rec_cuts += 1
            prev_thumb = thumb

            buf = io.BytesIO()
            shot.save(buf, format="WEBP", quality=quality, method=1)
            payload = buf.getvalue()
            self.rec_frames.append((ts_ms, dt_ms, hint, payload))
            self.rec_dur_ms = ts_ms
            self.rec_bytes += FRAME_HDR_SIZE + len(payload)

            if (now - last_ui) > 0.08:
                last_ui = now
                self.after(0, self._update_rec_ui, shot.copy())

        self.after(0, self._finish_recording_ui)

    def import_video(self):
        path = filedialog.askopenfilename(filetypes=[("Video files", "*.mp4 *.mkv *.mov *.avi *.webm"), ("All files", "*.*")])
        if not path:
            return
        w, h = map(int, self.res_var.get().split("x"))
        self.rec_w, self.rec_h = w, h
        self.rec_frames = []
        self.rec_audio_pcm = b""
        self.rec_bytes = HEADER_SIZE
        self.rec_cuts = 0
        self.rec_running = True
        self.btn_rec.configure(state="disabled")
        self.btn_import.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.rec_status.configure(text="CONVERTING A/V...", text_color="#fbbf24")
        threading.Thread(target=self._convert_video_thread, args=(path, w, h, self.qual_var.get()), daemon=True).start()

    def _convert_video_thread(self, path: str, w: int, h: int, quality: int):
        pcm, sr, ch = extract_audio_ffmpeg(path, 44100)
        self.rec_audio_pcm, self.rec_audio_sr, self.rec_audio_ch = pcm, sr, ch

        cap = cv2.VideoCapture(path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 60.0
        prev_thumb = None
        idx = 0
        last_ui = 0.0
        while self.rec_running:
            ok, bgr = cap.read()
            if not ok:
                break
            ts_ms = (idx / fps) * 1000.0
            dt_ms = 0.0 if idx == 0 else (1000.0 / fps)
            rgb = cv2.cvtColor(cv2.resize(bgr, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
            im = Image.fromarray(rgb)

            thumb = np.asarray(im.resize((32, 18)), dtype=np.int16)
            hint = 0
            if prev_thumb is not None and float(np.mean(np.abs(thumb - prev_thumb))) > 42.0:
                hint = 1
                self.rec_cuts += 1
            prev_thumb = thumb

            buf = io.BytesIO()
            im.save(buf, format="WEBP", quality=quality, method=1)
            payload = buf.getvalue()
            self.rec_frames.append((ts_ms, dt_ms, hint, payload))
            self.rec_dur_ms = ts_ms
            self.rec_bytes += FRAME_HDR_SIZE + len(payload)
            idx += 1

            now = time.perf_counter()
            if (now - last_ui) > 0.12:
                last_ui = now
                self.after(0, self._update_rec_ui, im.copy())

        cap.release()
        self.rec_running = False
        self.after(0, self._finish_recording_ui)

    def _update_rec_ui(self, pil_img: Image.Image):
        lw = max(320, self.rec_preview_lbl.winfo_width() - 16)
        lh = max(180, self.rec_preview_lbl.winfo_height() - 16)
        pil_img.thumbnail((lw, lh))
        self._preview_tk = ImageTk.PhotoImage(pil_img)
        self.rec_preview_lbl.configure(image=self._preview_tk, text="")
        n = len(self.rec_frames)
        avg_dt = (self.rec_dur_ms / (n - 1)) if n > 1 else 0.0
        a_bytes = len(self.rec_audio_pcm) if self.rec_audio_pcm else sum(len(c) for c in self._mic_chunks)
        self.st_frames.configure(text=f"Frames: {n}")
        self.st_dur.configure(text=f"Duration: {self.rec_dur_ms / 1000:.2f}s")
        self.st_dt.configure(text=f"Avg dt: {avg_dt:.1f}ms")
        self.st_audio.configure(text=f"Audio: {a_bytes / 1024:.1f} KB")
        self.st_size.configure(text=f"Total: {(self.rec_bytes + a_bytes) / 1024:.1f} KB")

    def _finish_recording_ui(self):
        self.btn_rec.configure(state="normal")
        self.btn_import.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        has = len(self.rec_frames) > 0
        self.btn_save.configure(state="normal" if has else "disabled")
        self.btn_send.configure(state="normal" if has else "disabled")
        a_kb = len(self.rec_audio_pcm) / 1024
        self.st_audio.configure(text=f"Audio: {a_kb:.1f} KB")
        self.st_size.configure(text=f"Total: {(self.rec_bytes + len(self.rec_audio_pcm)) / 1024:.1f} KB")
        self.rec_status.configure(text="READY (A/V)" if (has and a_kb > 0) else ("READY" if has else "IDLE"), text_color="#34d399" if has else "#94a3b8")

    def save_mp5(self):
        if not self.rec_frames:
            return
        out = filedialog.asksaveasfilename(defaultextension=".mp5", filetypes=[("MP5 Video", "*.mp5")])
        if not out:
            return
        p = Path(out)
        encode_mp5_file(p, self.rec_w, self.rec_h, self.rec_dur_ms, self.rec_frames, self.rec_audio_pcm, self.rec_audio_sr, self.rec_audio_ch, True)
        messagebox.showinfo("Saved", f"Saved {p.name} ({p.stat().st_size / 1024:.1f} KB, {len(self.rec_frames)} frames, audio={len(self.rec_audio_pcm)/1024:.1f} KB)")

    def send_to_player(self):
        if not self.rec_frames:
            return
        decoded = []
        for ts, dt, hint, payload in self.rec_frames:
            bgr = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
            if bgr is not None:
                decoded.append((ts, dt, hint, cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))
        audio = None
        if self.rec_audio_pcm:
            samples = np.frombuffer(self.rec_audio_pcm, dtype=np.int16).astype(np.float32) / 32768.0
            audio = {"sr": self.rec_audio_sr, "ch": self.rec_audio_ch, "samples": samples.reshape(-1, self.rec_audio_ch)}
        self._load_player_frames(self.rec_w, self.rec_h, self.rec_dur_ms, decoded, audio, "Unsaved recording")
        self.tabs.set("CBF Player")

    # ---------- Player Tab (CBF Video + CBF Linear-Interpolated Audio) ----------
    def _build_player_tab(self):
        ctrl = ctk.CTkFrame(self.tab_play)
        ctrl.pack(fill="x", padx=8, pady=8)

        ctk.CTkButton(ctrl, text="Open .mp5", command=self.open_mp5).pack(side="left", padx=6, pady=8)
        self.btn_play = ctk.CTkButton(ctrl, text="Play", fg_color="#0284c7", state="disabled", command=self.toggle_play)
        self.btn_play.pack(side="left", padx=4)
        self.btn_cbf = ctk.CTkButton(ctrl, text="CBF A/V: ON", fg_color="#059669", hover_color="#047857", command=self.toggle_cbf)
        self.btn_cbf.pack(side="left", padx=6)

        ctk.CTkLabel(ctrl, text="Speed:").pack(side="left", padx=(10, 4))
        self.speed_var = ctk.StringVar(value="1.0x")
        ctk.CTkOptionMenu(ctrl, values=["0.1x", "0.25x", "0.5x", "1.0x", "1.5x", "2.0x"], variable=self.speed_var, width=82).pack(side="left", padx=4)

        self.loop_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(ctrl, text="Loop", variable=self.loop_var, width=60).pack(side="left", padx=8)

        self.pl_status = ctk.CTkLabel(ctrl, text="NO FILE", text_color="#94a3b8", font=ctk.CTkFont(weight="bold"))
        self.pl_status.pack(side="right", padx=12)

        self.pl_canvas_lbl = ctk.CTkLabel(self.tab_play, text="Open an .mp5 file or record one in the Recorder tab", fg_color="#07090e", corner_radius=8)
        self.pl_canvas_lbl.pack(fill="both", expand=True, padx=8, pady=4)

        self.seek_slider = ctk.CTkSlider(self.tab_play, from_=0, to=100, command=self._on_seek)
        self.seek_slider.set(0)
        self.seek_slider.pack(fill="x", padx=10, pady=(6, 2))

        pstats = ctk.CTkFrame(self.tab_play)
        pstats.pack(fill="x", padx=8, pady=(4, 4))
        self.ps_time = ctk.CTkLabel(pstats, text="0.00 / 0.00s")
        self.ps_fps = ctk.CTkLabel(pstats, text="Render: -- Hz")
        self.ps_u = ctk.CTkLabel(pstats, text="CBF u: --")
        self.ps_audio = ctk.CTkLabel(pstats, text="Audio: none")
        self.ps_res = ctk.CTkLabel(pstats, text="Header: --")
        for w in (self.ps_time, self.ps_fps, self.ps_u, self.ps_audio, self.ps_res):
            w.pack(side="left", expand=True, pady=6)

    def open_mp5(self):
        p = filedialog.askopenfilename(filetypes=[("MP5 Video", "*.mp5"), ("All files", "*.*")])
        if not p:
            return
        try:
            w, h, dur, _, frames, audio = decode_mp5_file(Path(p))
            self._load_player_frames(w, h, dur, frames, audio, Path(p).name)
        except Exception as exc:
            messagebox.showerror("Invalid MP5", str(exc))

    def _start_audio_output(self):
        if self._out_stream:
            try:
                self._out_stream.stop()
                self._out_stream.close()
            except Exception:
                pass
            self._out_stream = None
        if not self.pl_audio:
            return
        sr = self.pl_audio["sr"]
        ch = self.pl_audio["ch"]
        samples = self.pl_audio["samples"]
        n_samp = len(samples)

        def out_cb(outdata, frame_count, time_info, status):
            if not self.pl_playing or n_samp < 2:
                outdata.fill(0)
                return
            spd = float(self.speed_var.get().replace("x", ""))
            with self._audio_lock:
                start_pos = (self.pl_head_ms / 1000.0) * sr
            positions = start_pos + np.arange(frame_count, dtype=np.float64) * spd
            if self.loop_var.get():
                positions = np.mod(positions, n_samp - 1)
            else:
                positions = np.clip(positions, 0, n_samp - 1)

            if self.pl_cbf:
                # True CBF audio: continuous linear interpolation between adjacent samples!
                idx0 = positions.astype(np.int64)
                frac = (positions - idx0).astype(np.float32)[:, None]
                idx1 = np.minimum(idx0 + 1, n_samp - 1)
                outdata[:] = samples[idx0] * (1.0 - frac) + samples[idx1] * frac
            else:
                # Discrete nearest-sample playback (CBF OFF comparison!)
                idx = np.clip(np.round(positions).astype(np.int64), 0, n_samp - 1)
                outdata[:] = samples[idx]

        try:
            self._out_stream = sd.OutputStream(samplerate=sr, channels=ch, dtype="float32", callback=out_cb, blocksize=512)
            self._out_stream.start()
        except Exception:
            self._out_stream = None

    def _load_player_frames(self, w, h, dur, frames, audio, label):
        if not frames:
            messagebox.showwarning("Empty", "No decodable frames in MP5 file.")
            return
        self.pl_w, self.pl_h = w, h
        self.pl_dur_ms = max(1.0, float(dur or frames[-1][0]))
        self.pl_frames = frames
        self.pl_audio = audio
        self.pl_head_ms = 0.0
        self.pl_playing = True
        self.pl_last_t = time.perf_counter()
        self.seek_slider.configure(to=self.pl_dur_ms)
        self.seek_slider.set(0)
        self.btn_play.configure(state="normal", text="Pause")
        tag = f"{label} ({len(frames)}f" + (f", {audio['sr']}Hz)" if audio else ")")
        self.pl_status.configure(text=tag, text_color="#34d399")
        self.ps_res.configure(text=f"Header: {w}x{h}")
        self.ps_audio.configure(text=f"Audio: {audio['sr']}Hz" if audio else "Audio: none")
        self._start_audio_output()

    def toggle_play(self):
        self.pl_playing = not self.pl_playing
        self.btn_play.configure(text="Pause" if self.pl_playing else "Play")
        self.pl_last_t = time.perf_counter()

    def toggle_cbf(self):
        self.pl_cbf = not self.pl_cbf
        self.btn_cbf.configure(text="CBF A/V: ON" if self.pl_cbf else "CBF A/V: OFF", fg_color="#059669" if self.pl_cbf else "#475569")

    def _on_seek(self, val):
        with self._audio_lock:
            self.pl_head_ms = float(val)

    def _player_tick(self):
        now = time.perf_counter()
        dt_ms = max(0.5, (now - self.pl_last_t) * 1000.0)
        self.pl_last_t = now

        if self.pl_frames:
            spd = float(self.speed_var.get().replace("x", ""))
            if self.pl_playing:
                with self._audio_lock:
                    self.pl_head_ms += dt_ms * spd
                    if self.pl_head_ms >= self.pl_dur_ms:
                        if self.loop_var.get():
                            self.pl_head_ms %= self.pl_dur_ms
                        else:
                            self.pl_head_ms = self.pl_dur_ms
                            self.pl_playing = False
                            self.btn_play.configure(text="Play")
                    head = self.pl_head_ms
                self.seek_slider.set(head)
            else:
                head = self.pl_head_ms

            frames = self.pl_frames
            lo, hi = 0, len(frames) - 1
            while lo < hi - 1:
                mid = (lo + hi) >> 1
                if frames[mid][0] <= head:
                    lo = mid
                else:
                    hi = mid

            tsA, _, _, imgA = frames[lo]
            tsB, _, hintB, imgB = frames[hi]
            span = max(0.001, tsB - tsA)
            u = max(0.0, min(1.0, (head - tsA) / span))
            do_blend = self.pl_cbf and (hi != lo) and (hintB == 0) and (u > 0.001)

            out_rgb = cv2.addWeighted(imgA, 1.0 - u, imgB, u, 0) if do_blend else imgA
            pil = Image.fromarray(out_rgb)
            lw = max(320, self.pl_canvas_lbl.winfo_width() - 16)
            lh = max(180, self.pl_canvas_lbl.winfo_height() - 16)
            pil.thumbnail((lw, lh))
            self._player_tk = ImageTk.PhotoImage(pil)
            self.pl_canvas_lbl.configure(image=self._player_tk, text="")

            self.ps_time.configure(text=f"{head / 1000:.2f} / {self.pl_dur_ms / 1000:.2f}s")
            self.ps_fps.configure(text=f"Render: {int(round(1000.0 / dt_ms))} Hz")
            self.ps_u.configure(text=f"CBF u: {u:.2f}" if do_blend else ("CBF: CUT" if self.pl_cbf else "CBF: OFF"))

        self.after(12, self._player_tick)


if __name__ == "__main__":
    app = MP5StudioApp()
    app.mainloop()
