# -*- coding: utf-8 -*-
"""Zero-PyTorch Local Silero VAD Gate (onnxruntime + numpy + in-memory ffmpeg).

Verified against snakers4/silero-vad ONNX graph contracts (zero torch, zero whisper):
  - `silero_vad.onnx` (streaming v5/v6 opset 16):
      Inputs : `input` float32 (1, 576) [64 context + 512 frame @ 16kHz],
               `state` float32 (2, 1, 128),
               `sr` int64 0-D scalar np.array(16000, dtype=np.int64)
      Outputs: `output` float32 (1, 1), `stateN` float32 (2, 1, 128)
  - Optional batched `silero_vad_16k_sequence.onnx`:
      Inputs : `input` (N, 576), `h` (1, 1, 128), `c` (1, 1, 128)
      Outputs: `speech_probs`, `hn`, `cn`

Decision contract:
  - Reject as silence/noise ONLY when `speech_ms < min_speech_ms (450)` OR `max_prob < min_max_prob (0.35)`.
  - Always `fail_open` (`status='fail_open', has_speech=True`) if `numpy` / `onnxruntime` / `ffmpeg` / model
    is unavailable, SHA-256 verification fails, or decode fails so transcription is never blocked.
"""

from __future__ import annotations

import atexit
import hashlib
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import wave
from typing import Any

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512
CONTEXT_SAMPLES = 64
FRAME_MS = 32.0
EXPECTED_ONNX_SHA256 = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"

DEFAULT_MIN_SPEECH_MS = 450.0
DEFAULT_SPEECH_THRESHOLD = 0.35

_CACHE_LOCK = threading.RLock()
_SESSIONS: dict[str, tuple[Any, str]] = {}
_VERIFIED_SHAS: dict[str, str] = {}
_DAEMONS_LOCK = threading.RLock()
_DAEMONS: dict[tuple[str, ...], "_VadDaemonClient"] = {}


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def resolve_ffmpeg_exe(explicit: str | None = None) -> str | None:
    """Locate system ffmpeg binary or fallback to pip imageio_ffmpeg."""
    if explicit:
        p = pathlib.Path(explicit)
        return str(p) if p.is_file() else shutil.which(explicit)
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and pathlib.Path(exe).is_file():
            return str(exe)
    except Exception:
        pass
    return None


def decode_audio_16k_mono(
    audio_path: str | pathlib.Path,
    *,
    ffmpeg_exe: str | None = None,
    timeout_sec: float = 30.0,
) -> tuple[Any, str]:
    """Decode .opus/.ogg/.wav/.mp3 to normalized float32 16kHz mono PCM array in memory."""
    import numpy as np  # lazy import so callers without numpy still fail-open cleanly

    p = pathlib.Path(audio_path)
    if not p.is_file():
        return None, "missing_on_disk"
    if p.stat().st_size == 0:
        return np.zeros(0, dtype=np.float32), "empty_zero_bytes"

    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as wf:
                if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == SAMPLE_RATE:
                    raw = wf.readframes(wf.getnframes())
                    arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                    return np.ascontiguousarray(arr, dtype=np.float32), "ok_native_wav"
        except Exception:
            pass

    ff = resolve_ffmpeg_exe(ffmpeg_exe)
    if not ff:
        return None, "ffmpeg_unavailable"

    cmd = [
        ff, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", str(p), "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout_sec, check=False)
    except subprocess.TimeoutExpired:
        return None, "ffmpeg_timeout"
    except OSError as exc:
        return None, f"ffmpeg_os_error:{type(exc).__name__}"

    if proc.returncode != 0:
        return None, f"ffmpeg_failed:{proc.stderr.decode('utf-8', errors='replace').strip()[:120]}"

    raw = proc.stdout
    usable = len(raw) - (len(raw) % 4)
    if usable <= 0:
        return np.zeros(0, dtype=np.float32), "decoded_empty_pcm"
    samples = np.frombuffer(raw[:usable], dtype="<f4").copy()
    samples = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)
    np.clip(samples, -1.0, 1.0, out=samples)
    return samples, "ok_ffmpeg"


def _detect_session_mode(sess: Any) -> str:
    in_names = {i.name for i in sess.get_inputs()}
    if {"input", "state", "sr"} <= in_names:
        return "streaming"
    if {"input", "h", "c"} <= in_names:
        return "sequence"
    raise ValueError(f"Unsupported Silero ONNX inputs: {sorted(in_names)}")


def _get_onnx_session(
    model_path: pathlib.Path,
    *,
    verify_sha256: bool = True,
    expected_sha256: str | None = EXPECTED_ONNX_SHA256,
) -> tuple[Any, str]:
    key = str(model_path.resolve())
    with _CACHE_LOCK:
        if key in _SESSIONS:
            return _SESSIONS[key]
        if verify_sha256 and expected_sha256:
            digest = _VERIFIED_SHAS.get(key) or _sha256_file(model_path)
            if digest.lower() != expected_sha256.lower():
                raise ValueError(f"onnx_sha256_mismatch:{digest[:12]}")
            _VERIFIED_SHAS[key] = digest

        import onnxruntime as ort  # type: ignore

        try:
            ort.set_default_logger_severity(3)
        except Exception:
            pass
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 3
        providers = ["CPUExecutionProvider"] if "CPUExecutionProvider" in ort.get_available_providers() else None
        sess = ort.InferenceSession(key, sess_options=opts, providers=providers)
        mode = _detect_session_mode(sess)
        _SESSIONS[key] = (sess, mode)
        return sess, mode


class _StreamingVadRunner:
    """Incremental Silero VAD runner keeping RAM O(1) and enabling early-exit once min_speech_ms is met."""

    def __init__(
        self,
        sess: Any,
        mode: str,
        *,
        threshold: float = DEFAULT_SPEECH_THRESHOLD,
        min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
    ):
        import numpy as np

        self.np = np
        self.sess = sess
        self.mode = mode
        self.threshold = float(threshold)
        self.min_speech_ms = float(min_speech_ms)
        self.speech_chunks = 0
        self.max_prob = 0.0
        self.n_chunks = 0
        self.total_samples = 0
        self.early_exit = False
        self._buf = np.zeros(0, dtype=np.float32)

        if self.mode == "streaming":
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
            self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)
            self._sr_arr = np.array(SAMPLE_RATE, dtype=np.int64)
            self._out_names = [o.name for o in sess.get_outputs()][:2] or None
        else:
            self._prev_ctx = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)
            self._h = np.zeros((1, 1, 128), dtype=np.float32)
            self._c = np.zeros((1, 1, 128), dtype=np.float32)

    def _score_frame(self, frame_1d: Any) -> float:
        np = self.np
        if self.mode == "streaming":
            chunk = frame_1d.reshape(1, FRAME_SAMPLES)
            x = np.concatenate([self._context, chunk], axis=1)
            outs = self.sess.run(self._out_names, {"input": x, "state": self._state, "sr": self._sr_arr})
            prob = float(np.asarray(outs[0]).reshape(-1)[0])
            self._state = np.asarray(outs[1], dtype=np.float32)
            self._context = x[:, -CONTEXT_SAMPLES:].copy()
            return prob

        win = np.concatenate([self._prev_ctx, frame_1d]).reshape(1, CONTEXT_SAMPLES + FRAME_SAMPLES).astype(np.float32)
        self._prev_ctx = win[0, -CONTEXT_SAMPLES:].copy()
        outs = self.sess.run(None, {"input": win, "h": self._h, "c": self._c})
        prob = float(np.asarray(outs[0]).reshape(-1)[0])
        if len(outs) >= 3:
            self._h = np.asarray(outs[1], dtype=np.float32)
            self._c = np.asarray(outs[2], dtype=np.float32)
        return prob

    def _record_prob(self, prob: float) -> bool:
        self.n_chunks += 1
        if prob > self.max_prob:
            self.max_prob = prob
        if prob >= self.threshold:
            self.speech_chunks += 1
        if (self.speech_chunks * FRAME_MS) >= self.min_speech_ms and self.max_prob >= self.threshold:
            self.early_exit = True
        return self.early_exit

    def feed(self, samples_1d: Any) -> bool:
        """Feed mono float32 16kHz samples; returns True immediately if speech threshold reached."""
        if self.early_exit:
            return True
        np = self.np
        arr = np.ascontiguousarray(samples_1d, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return False
        self.total_samples += int(arr.size)
        if self._buf.size:
            arr = np.concatenate([self._buf, arr])
        usable = (arr.size // FRAME_SAMPLES) * FRAME_SAMPLES
        for offset in range(0, usable, FRAME_SAMPLES):
            prob = self._score_frame(arr[offset : offset + FRAME_SAMPLES])
            if self._record_prob(prob):
                self._buf = np.zeros(0, dtype=np.float32)
                return True
        self._buf = arr[usable:].copy() if usable < arr.size else np.zeros(0, dtype=np.float32)
        return False

    def finish(self) -> dict[str, Any]:
        """Flush trailing partial frame (if not early-exited) and return decision dict."""
        np = self.np
        if not self.early_exit and self._buf.size > 0:
            padded = np.zeros(FRAME_SAMPLES, dtype=np.float32)
            padded[: self._buf.size] = self._buf
            self._buf = np.zeros(0, dtype=np.float32)
            self._record_prob(self._score_frame(padded))

        if self.total_samples == 0:
            return {
                "status": "ok",
                "has_speech": False,
                "speech_ms": 0.0,
                "max_prob": 0.0,
                "n_chunks": 0,
                "duration_ms": 0.0,
                "early_exit": False,
                "reason": "empty_audio_samples",
            }
        speech_ms = round(self.speech_chunks * FRAME_MS, 2)
        max_prob = round(self.max_prob, 4)
        duration_ms = round((self.total_samples / SAMPLE_RATE) * 1000.0, 2)
        has_speech = bool(speech_ms >= self.min_speech_ms and max_prob >= self.threshold)
        reason = "speech_detected" if has_speech else f"no_speech(speech_ms={speech_ms}<{self.min_speech_ms} or max_prob={max_prob}<{self.threshold})"
        return {
            "status": "ok",
            "has_speech": has_speech,
            "speech_ms": speech_ms,
            "max_prob": max_prob,
            "n_chunks": self.n_chunks,
            "duration_ms": duration_ms,
            "early_exit": self.early_exit,
            "reason": reason,
        }


def _resolve_onnx_session(model_path: str | pathlib.Path | None) -> tuple[Any | None, str | None, str | None]:
    """Load/verify Silero ONNX session before spawning ffmpeg so missing/tampered models fail-open fast."""
    mp = pathlib.Path(model_path) if model_path else (pathlib.Path(__file__).resolve().parent / "models" / "silero_vad.onnx")
    if not mp.is_file():
        return None, None, "model_missing"
    sess, mode = _get_onnx_session(mp)
    return sess, mode, None


def run_vad_on_samples(
    samples_1d: Any,
    *,
    session: Any | None = None,
    model_path: str | pathlib.Path | None = None,
    threshold: float = DEFAULT_SPEECH_THRESHOLD,
    min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
) -> dict[str, Any]:
    """Run Silero ONNX inference on float32 16kHz mono samples (supports injected mock Session for unit tests)."""
    import numpy as np

    samples = np.ascontiguousarray(samples_1d, dtype=np.float32).reshape(-1)
    duration_ms = round((samples.size / SAMPLE_RATE) * 1000.0, 2)
    if samples.size == 0:
        return {
            "status": "ok",
            "has_speech": False,
            "speech_ms": 0.0,
            "max_prob": 0.0,
            "n_chunks": 0,
            "duration_ms": 0.0,
            "early_exit": False,
            "reason": "empty_audio_samples",
        }

    if session is not None:
        sess, mode = session, _detect_session_mode(session)
    else:
        sess, mode, err_reason = _resolve_onnx_session(model_path)
        if sess is None:
            return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "n_chunks": 0, "duration_ms": duration_ms, "reason": err_reason}

    if mode == "streaming":
        runner = _StreamingVadRunner(sess, mode, threshold=threshold, min_speech_ms=min_speech_ms)
        step = FRAME_SAMPLES * 32
        for off in range(0, samples.size, step):
            if runner.feed(samples[off : off + step]):
                break
        return runner.finish()

    n_chunks = int(np.ceil(samples.size / FRAME_SAMPLES))
    padded = np.zeros(n_chunks * FRAME_SAMPLES, dtype=np.float32)
    padded[: samples.size] = samples
    windows = []
    prev_ctx = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)
    for idx in range(n_chunks):
        chunk = padded[idx * FRAME_SAMPLES : (idx + 1) * FRAME_SAMPLES]
        win = np.concatenate([prev_ctx, chunk])
        windows.append(win)
        prev_ctx = win[-CONTEXT_SAMPLES:]
    batch = np.stack(windows, axis=0).astype(np.float32)
    h0 = np.zeros((1, 1, 128), dtype=np.float32)
    c0 = np.zeros((1, 1, 128), dtype=np.float32)
    outs = sess.run(None, {"input": batch, "h": h0, "c": c0})
    probs = [float(p) for p in np.asarray(outs[0]).reshape(-1)]
    return evaluate_vad_probabilities(probs, threshold=threshold, min_speech_ms=min_speech_ms, duration_ms=duration_ms)


def evaluate_vad_probabilities(
    probs: list[float],
    *,
    threshold: float = DEFAULT_SPEECH_THRESHOLD,
    min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
    duration_ms: float = 0.0,
) -> dict[str, Any]:
    """Pure threshold evaluation so decision rules are deterministically unit-testable without deps."""
    # Sums total active 32ms speech frames across the clip rather than requiring one contiguous span.
    speech_chunks = sum(1 for p in probs if float(p) >= float(threshold))
    speech_ms = round(speech_chunks * FRAME_MS, 2)
    max_prob = round(max((float(p) for p in probs), default=0.0), 4)
    has_speech = bool(speech_ms >= float(min_speech_ms) and max_prob >= float(threshold))
    reason = "speech_detected" if has_speech else f"no_speech(speech_ms={speech_ms}<{min_speech_ms} or max_prob={max_prob}<{threshold})"
    return {
        "status": "ok",
        "has_speech": has_speech,
        "speech_ms": speech_ms,
        "max_prob": max_prob,
        "n_chunks": len(probs),
        "duration_ms": duration_ms or round(len(probs) * FRAME_MS, 2),
        "reason": reason,
    }


def _stream_wav_native(wav_source: str | pathlib.Path | io.BytesIO, runner: _StreamingVadRunner) -> tuple[dict[str, Any] | None, bool]:
    """Stream native 16kHz mono 16-bit PCM WAV in ~1s slices without loading full file into RAM."""
    np = runner.np
    try:
        src: Any = str(wav_source) if isinstance(wav_source, pathlib.Path) else wav_source
        with wave.open(src, "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != SAMPLE_RATE:
                return None, False
            batch_frames = FRAME_SAMPLES * 32
            while True:
                raw = wf.readframes(batch_frames)
                if not raw:
                    break
                arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                if runner.feed(arr):
                    break
            res = runner.finish()
            res["decode_status"] = "ok_native_wav_early_exit" if res.get("early_exit") else "ok_native_wav"
            return res, True
    except Exception:
        if isinstance(wav_source, io.BytesIO):
            wav_source.seek(0)
        return None, False


def _stream_ffmpeg_vad(
    input_arg: str,
    *,
    input_bytes: bytes | None = None,
    ffmpeg_exe: str | None = None,
    runner: _StreamingVadRunner,
    timeout_sec: float = 30.0,
) -> tuple[dict[str, Any] | None, str]:
    """Stream PCM chunks from ffmpeg Popen pipe:1 and terminate early once speech is confirmed."""
    ff = resolve_ffmpeg_exe(ffmpeg_exe)
    if not ff:
        return None, "ffmpeg_unavailable"

    np = runner.np
    cmd = [ff]
    if input_bytes is None:
        cmd.append("-nostdin")
    cmd.extend([
        "-hide_banner", "-loglevel", "error",
        "-i", input_arg, "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ])
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        return None, f"ffmpeg_os_error:{type(exc).__name__}"

    stderr_chunks: list[bytes] = []
    timed_out = False

    def _on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        try:
            proc.kill()
        except Exception:
            pass

    def _drain_stderr() -> None:
        total = 0
        assert proc.stderr is not None
        while True:
            chunk = proc.stderr.read(1024)
            if not chunk:
                break
            if total < 2048:
                stderr_chunks.append(chunk[: 2048 - total])
                total += len(chunk)

    def _feed_stdin() -> None:
        assert proc.stdin is not None
        view = memoryview(input_bytes or b"")
        try:
            for pos in range(0, len(view), 65536):
                if proc.poll() is not None or runner.early_exit or timed_out:
                    break
                proc.stdin.write(view[pos : pos + 65536])
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    timer = threading.Timer(float(timeout_sec), _on_timeout)
    timer.daemon = True
    timer.start()
    err_t = threading.Thread(target=_drain_stderr, daemon=True)
    err_t.start()
    in_t = None
    if input_bytes is not None:
        in_t = threading.Thread(target=_feed_stdin, daemon=True)
        in_t.start()

    leftover = b""
    read_bytes = FRAME_SAMPLES * 32 * 4  # 65,536 bytes (~1s float32 @ 16kHz)
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(read_bytes)
            if not chunk:
                break
            buf = leftover + chunk if leftover else chunk
            usable = len(buf) - (len(buf) % 4)
            leftover = buf[usable:]
            if usable <= 0:
                continue
            samples = np.frombuffer(buf[:usable], dtype="<f4").copy()
            samples = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)
            np.clip(samples, -1.0, 1.0, out=samples)
            if runner.feed(samples):
                break
    finally:
        if runner.early_exit and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            rc = proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                rc = proc.wait(timeout=1.0)
            except Exception:
                rc = -1
        finally:
            timer.cancel()
        if in_t is not None:
            in_t.join(timeout=1.0)
        err_t.join(timeout=1.0)

    if runner.early_exit:
        res = runner.finish()
        res["decode_status"] = "ok_ffmpeg_early_exit"
        return res, res["decode_status"]
    if timed_out:
        return None, "ffmpeg_timeout"
    if rc != 0:
        err_txt = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()[:120]
        return None, f"ffmpeg_failed:{err_txt}"

    res = runner.finish()
    res["decode_status"] = "ok_ffmpeg" if runner.total_samples > 0 else "decoded_empty_pcm"
    return res, res["decode_status"]


def check_voice_file(
    audio_path: str | pathlib.Path,
    *,
    model_path: str | pathlib.Path | None = None,
    ffmpeg_exe: str | None = None,
    threshold: float = DEFAULT_SPEECH_THRESHOLD,
    min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
) -> dict[str, Any]:
    """
    Safe Pre-API VAD gate entry point (streams chunks with early-exit to keep RAM O(1)):
      - Returns status='ok', has_speech=False ONLY when audio decodes and VAD confirms silence/noise.
      - Always fails open (status='fail_open', has_speech=True) when runtime libs/ffmpeg/model are absent or tampered.
    """
    p = pathlib.Path(audio_path)
    if not p.is_file():
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": "file_not_found"}

    try:
        sess, mode, err_reason = _resolve_onnx_session(model_path)
    except Exception as exc:
        msg = str(exc) if "sha256" in str(exc).lower() else f"vad_fail_open:{type(exc).__name__}"
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": msg}
    if sess is None:
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": err_reason}

    if p.stat().st_size == 0:
        return {"status": "ok", "has_speech": False, "speech_ms": 0.0, "max_prob": 0.0, "n_chunks": 0, "duration_ms": 0.0, "reason": "empty_zero_bytes", "decode_status": "empty_zero_bytes"}

    try:
        runner = _StreamingVadRunner(sess, mode, threshold=threshold, min_speech_ms=min_speech_ms)
    except Exception as exc:
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"vad_fail_open:{type(exc).__name__}"}

    if p.suffix.lower() == ".wav":
        wav_res, ok_wav = _stream_wav_native(p, runner)
        if ok_wav and wav_res is not None:
            return wav_res

    res, dec_status = _stream_ffmpeg_vad(str(p), ffmpeg_exe=ffmpeg_exe, runner=runner)
    if res is None:
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": dec_status}
    return res


def _resolve_launcher(launcher: list[str]) -> list[str]:
    cleaned = [str(x) for x in (launcher or []) if str(x).strip()]
    if not cleaned:
        return []
    head = cleaned[0]
    if pathlib.Path(head).is_file() or shutil.which(head):
        return cleaned
    # Cross-platform fallback only for default Windows `py -3.12` launcher when running on POSIX
    if head == "py" and len(cleaned) >= 2 and cleaned[1] == "-3.12":
        for alt in ("python3.12", "python3"):
            if shutil.which(alt):
                return [alt]
    return cleaned


class _VadDaemonClient:
    """Persistent stdio JSONL worker for Python 3.12 Silero VAD so ONNX sessions stay warm across voices."""

    def __init__(self, launcher: list[str]) -> None:
        self.launcher = launcher
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None

    def _start_locked(self) -> None:
        cmd = [*self.launcher, "-X", "utf8", str(pathlib.Path(__file__).resolve()), "--daemon-stdio"]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        self._proc = subprocess.Popen(cmd, **popen_kwargs)

    @staticmethod
    def _kill_proc_tree(proc: subprocess.Popen[str]) -> None:
        try:
            if proc.poll() is not None:
                return
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                    proc.wait(timeout=2.0)
            except Exception:
                pass
            try:
                if proc.poll() is None:
                    self._kill_proc_tree(proc)
                    proc.wait(timeout=2.0)
            except Exception:
                pass
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass

    def check(self, payload: dict[str, Any], *, timeout_sec: float) -> dict[str, Any]:
        with self._lock:
            for attempt in range(2):
                if self._proc is not None and self._proc.poll() is not None:
                    self.close()
                if self._proc is None:
                    self._start_locked()
                proc = self._proc
                assert proc is not None and proc.stdin is not None and proc.stdout is not None
                timed_out = False

                def _on_timeout() -> None:
                    nonlocal timed_out
                    timed_out = True
                    self._kill_proc_tree(proc)

                timer = threading.Timer(float(timeout_sec), _on_timeout)
                timer.daemon = True
                timer.start()
                try:
                    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    if not line.strip():
                        raise RuntimeError("daemon_empty_response")
                    parsed = json.loads(line.strip())
                    if not isinstance(parsed, dict):
                        raise ValueError("daemon_non_dict")
                    parsed.setdefault("has_speech", True)
                    parsed["runtime"] = "subprocess_daemon"
                    return parsed
                except Exception:
                    self.close()
                    if timed_out:
                        raise subprocess.TimeoutExpired(self.launcher, float(timeout_sec))
                    if attempt == 0:
                        continue
                    raise
                finally:
                    timer.cancel()
        raise RuntimeError("daemon_unreachable")


def shutdown_vad_daemons() -> None:
    """Terminate all cached persistent VAD daemon subprocesses cleanly."""
    with _DAEMONS_LOCK:
        clients = list(_DAEMONS.values())
        _DAEMONS.clear()
    for client in clients:
        client.close()


atexit.register(shutdown_vad_daemons)


def check_voice_file_via_subprocess(
    audio_path: str | pathlib.Path,
    *,
    launcher: list[str],
    model_path: str | pathlib.Path | None = None,
    threshold: float = DEFAULT_SPEECH_THRESHOLD,
    min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
    timeout_sec: float = 60.0,
    use_daemon: bool = True,
) -> dict[str, Any]:
    """Run Silero VAD check in an isolated Python subprocess/daemon (fail-open on any runtime error)."""
    resolved = _resolve_launcher(launcher)
    if not resolved:
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": "empty_launcher", "runtime": "subprocess"}

    if use_daemon:
        key = tuple(resolved)
        with _DAEMONS_LOCK:
            client = _DAEMONS.get(key)
            if client is None:
                client = _VadDaemonClient(resolved)
                _DAEMONS[key] = client
        try:
            return client.check(
                {
                    "audio": str(audio_path),
                    "model_path": str(model_path) if model_path is not None and str(model_path).strip() else None,
                    "threshold": float(threshold),
                    "min_speech_ms": float(min_speech_ms),
                },
                timeout_sec=float(timeout_sec),
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "error",
                "has_speech": True,
                "speech_ms": 0.0,
                "max_prob": 0.0,
                "reason": "daemon_timeout",
                "runtime": "subprocess_daemon",
            }
        except Exception:
            # Clean fallback to one-shot subprocess invocation below
            pass

    cmd: list[str] = [
        *resolved,
        "-X",
        "utf8",
        str(pathlib.Path(__file__).resolve()),
        str(audio_path),
        "--threshold",
        str(float(threshold)),
        "--min-speech-ms",
        str(float(min_speech_ms)),
    ]
    if model_path is not None and str(model_path).strip():
        cmd.extend(["--model-path", str(model_path)])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(timeout_sec),
        )
    except subprocess.TimeoutExpired:
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": "subprocess_timeout", "runtime": "subprocess"}
    except Exception as exc:
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"subprocess_launch_err:{type(exc).__name__}", "runtime": "subprocess"}

    if proc.returncode != 0:
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"subprocess_exit_{proc.returncode}", "runtime": "subprocess"}

    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": "subprocess_empty_stdout", "runtime": "subprocess"}

    try:
        parsed = json.loads(lines[-1])
    except Exception as exc:
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"subprocess_bad_json:{type(exc).__name__}", "runtime": "subprocess"}

    if not isinstance(parsed, dict):
        return {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": "subprocess_non_dict", "runtime": "subprocess"}

    parsed.setdefault("has_speech", True)
    parsed["runtime"] = "subprocess"
    return parsed


def check_voice_file_auto(
    audio_path: str | pathlib.Path,
    *,
    runtime: str = "auto",
    launcher: list[str] | None = None,
    model_path: str | pathlib.Path | None = None,
    threshold: float = DEFAULT_SPEECH_THRESHOLD,
    min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
    timeout_sec: float = 60.0,
) -> dict[str, Any]:
    """Run Silero VAD directly in-process when onnxruntime+numpy exist (Python 3.12 default) or fall back to subprocess."""
    import importlib.util as _iu

    mode = str(runtime or "auto").strip().lower()
    has_ort = _iu.find_spec("onnxruntime") is not None and _iu.find_spec("numpy") is not None
    if mode == "inprocess" or (mode == "auto" and has_ort):
        res = check_voice_file(
            audio_path,
            model_path=model_path,
            threshold=threshold,
            min_speech_ms=min_speech_ms,
        )
        res.setdefault("runtime", "inprocess")
        return res
    return check_voice_file_via_subprocess(
        audio_path,
        launcher=launcher or ["py", "-3.12"],
        model_path=model_path,
        threshold=threshold,
        min_speech_ms=min_speech_ms,
        timeout_sec=timeout_sec,
    )


_MIME_TO_EXT = {
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/mpeg": ".mp3",
    "audio/mpeg3": ".mp3",
    "audio/x-mpeg-3": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/webm": ".webm",
    "audio/aac": ".aac",
    "audio/x-aac": ".aac",
    "audio/amr": ".amr",
    "audio/3gpp": ".3gp",
    "audio/flac": ".flac",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
}


def check_voice_bytes(
    audio_bytes: bytes,
    mime_type: str = "audio/ogg",
    *,
    model_path: str | pathlib.Path | None = None,
    ffmpeg_exe: str | None = None,
    threshold: float = DEFAULT_SPEECH_THRESHOLD,
    min_speech_ms: float = DEFAULT_MIN_SPEECH_MS,
) -> dict[str, Any]:
    """Run Silero VAD directly from in-memory bytes via pipe:0, falling back to temp file only if container requires seek."""
    try:
        sess, mode, err_reason = _resolve_onnx_session(model_path)
    except Exception as exc:
        msg = str(exc) if "sha256" in str(exc).lower() else f"bytes_fail_open:{type(exc).__name__}"
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": msg}
    if sess is None:
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": err_reason}

    raw_bytes = audio_bytes or b""
    if not raw_bytes:
        return {"status": "ok", "has_speech": False, "speech_ms": 0.0, "max_prob": 0.0, "n_chunks": 0, "duration_ms": 0.0, "reason": "empty_zero_bytes", "decode_status": "empty_zero_bytes"}

    try:
        runner = _StreamingVadRunner(sess, mode, threshold=threshold, min_speech_ms=min_speech_ms)
    except Exception as exc:
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"bytes_fail_open:{type(exc).__name__}"}

    base_mime = str(mime_type or "audio/ogg").split(";", 1)[0].strip().lower()
    if raw_bytes[:4] == b"RIFF" or base_mime in ("audio/wav", "audio/x-wav"):
        wav_res, ok_wav = _stream_wav_native(io.BytesIO(raw_bytes), runner)
        if ok_wav and wav_res is not None:
            return wav_res

    res, dec_status = _stream_ffmpeg_vad("pipe:0", input_bytes=raw_bytes, ffmpeg_exe=ffmpeg_exe, runner=runner)
    if res is not None:
        return res

    # Seekable containers (e.g. mov/m4a with trailing moov atom) can fail over pipe:0; fall back safely to temp file.
    if not dec_status.startswith("ffmpeg_failed"):
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": dec_status}

    suffix = _MIME_TO_EXT.get(base_mime, ".ogg")
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
            tf.write(raw_bytes)
            tmp_path = pathlib.Path(tf.name)
        return check_voice_file(
            tmp_path,
            model_path=model_path,
            ffmpeg_exe=ffmpeg_exe,
            threshold=threshold,
            min_speech_ms=min_speech_ms,
        )
    except Exception as exc:
        return {"status": "fail_open", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"bytes_fail_open:{type(exc).__name__}"}
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


def should_skip_silence_bytes(audio_bytes: bytes, mime_type: str = "audio/ogg", *, config: Any = None) -> tuple[bool, dict[str, Any] | None]:
    """Shared Pre-API VAD guard for Telegram and Web paths; respects test isolation and fails open on errors."""
    cfg = config
    if cfg is None:
        from config import Config as cfg
    if not getattr(cfg, "VAD_GATE_ENABLED", True):
        return False, None
    if ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules) and not getattr(cfg, "VAD_ALLOW_IN_TESTS", False):
        return False, None
    try:
        res = check_voice_bytes(
            audio_bytes,
            mime_type=mime_type,
            model_path=getattr(cfg, "VAD_MODEL_FILE", None),
            threshold=float(getattr(cfg, "VAD_THRESHOLD", DEFAULT_SPEECH_THRESHOLD)),
            min_speech_ms=float(getattr(cfg, "VAD_MIN_SPEECH_MS", DEFAULT_MIN_SPEECH_MS)),
        )
        return bool(res.get("status") == "ok" and not res.get("has_speech", True)), res
    except Exception:
        return False, None


def _json_default(val: Any) -> Any:
    if hasattr(val, "__float__"):
        return float(val)
    return str(val)


def _run_daemon_stdio() -> int:
    for raw_line in sys.stdin:
        text = raw_line.strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except Exception as exc:
            print(json.dumps({"status": "error", "has_speech": True, "reason": f"bad_req:{type(exc).__name__}"}, ensure_ascii=False), flush=True)
            continue
        if isinstance(req, dict) and req.get("cmd") == "quit":
            break
        try:
            res = check_voice_file(
                req.get("audio", ""),
                model_path=req.get("model_path"),
                threshold=float(req.get("threshold", DEFAULT_SPEECH_THRESHOLD)),
                min_speech_ms=float(req.get("min_speech_ms", DEFAULT_MIN_SPEECH_MS)),
            )
        except Exception as exc:
            res = {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"cli_error:{type(exc).__name__}"}
        print(json.dumps(res, ensure_ascii=False, default=_json_default), flush=True)
    return 0


def _cli_main() -> int:
    import argparse

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Run Silero VAD gate on an audio file or persistent stdio daemon.")
    parser.add_argument("audio", nargs="?", default="", help="Path to audio file (.opus/.ogg/.wav/.mp3)")
    parser.add_argument("--daemon-stdio", action="store_true", help="Serve persistent JSONL requests over stdin/stdout")
    parser.add_argument("--model-path", default=None, help="Optional path to silero_vad.onnx")
    parser.add_argument("--threshold", type=float, default=DEFAULT_SPEECH_THRESHOLD)
    parser.add_argument("--min-speech-ms", type=float, default=DEFAULT_MIN_SPEECH_MS)
    args = parser.parse_args()

    if args.daemon_stdio:
        return _run_daemon_stdio()

    try:
        res = check_voice_file(
            args.audio,
            model_path=args.model_path,
            threshold=args.threshold,
            min_speech_ms=args.min_speech_ms,
        )
    except Exception as exc:
        res = {"status": "error", "has_speech": True, "speech_ms": 0.0, "max_prob": 0.0, "reason": f"cli_error:{type(exc).__name__}"}
    print(json.dumps(res, ensure_ascii=False, default=_json_default))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
