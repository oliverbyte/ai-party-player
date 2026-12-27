"""Measures the tempo of a song from its 30 second preview, for songs whose tempo no database knows."""

import asyncio
import shutil
import tempfile
from pathlib import Path

import numpy as np

RATE, HOP, WINDOW = 22050, 256, 1024
TEMPOS = np.arange(50, 220, 0.25)
USUAL = 122  # half and double tempo fit the beat as well, the one closer to this wins


def decoder(source: Path, target: Path) -> list[str] | None:
    """The command that turns the preview into raw samples, None if there is no program for it."""
    if tool := shutil.which("ffmpeg"):
        return [tool, "-v", "error", "-y", "-i", str(source), "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", str(target)]
    if tool := shutil.which("afconvert"):  # part of macOS
        return [tool, "-f", "WAVE", "-d", f"LEI16@{RATE}", "-c", "1", str(source), str(target)]
    return None


async def measure(audio: bytes) -> float | None:
    """The tempo of an audio file in BPM, None if it cannot be read or has no clear beat."""
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "preview.m4a", Path(folder) / "preview.wav"
        command = decoder(source, target)
        if not command:
            return None
        source.write_bytes(audio)
        job = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(job.wait(), 10)
        except TimeoutError:
            job.kill()
            await job.wait()
            return None
        if job.returncode or not target.exists():
            return None
        data = target.read_bytes()
    samples = data[data.index(b"data") + 8 :]
    return await asyncio.to_thread(tempo, np.frombuffer(samples[: len(samples) // 2 * 2], np.int16) / 32768)


def tempo(sound: np.ndarray) -> float | None:
    """How often the loudness of all pitches jumps at regular intervals."""
    if len(sound) < RATE * 10 or not np.any(sound):
        return None
    frames = np.lib.stride_tricks.sliding_window_view(sound, WINDOW)[::HOP] * np.hanning(WINDOW)
    power, pitch = np.abs(np.fft.rfft(frames, axis=1)), np.fft.rfftfreq(WINDOW, 1 / RATE)
    edges = np.geomspace(40, 10000, 31)
    bands = np.stack([power[:, (pitch >= a) & (pitch < max(b, a + 22))].sum(1) for a, b in zip(edges, edges[1:], strict=False)], 1)
    jumps = np.maximum(np.diff(np.log1p(100 * bands / bands.max()), axis=0), 0).mean(1)
    around = int(RATE / HOP / 2)
    jumps = np.maximum(jumps - np.convolve(jumps, np.ones(around) / around, "same"), 0)
    # Autocorrelation: how similar the rhythm is to itself some time later.
    n = len(jumps)
    spectrum = np.abs(np.fft.rfft(jumps - jumps.mean(), 2 * n)) ** 2
    alike = np.fft.irfft(spectrum)[:n] / (n - np.arange(n))
    if alike[0] <= 0:
        return None
    beat = 60 * RATE / HOP / TEMPOS
    fit = sum(w * np.interp(beat * k, np.arange(n), alike / alike[0]) for k, w in ((1, 1), (2, 1), (3, 0.5), (4, 1), (8, 0.7)))
    fit *= np.exp(-0.5 * (np.log2(TEMPOS / USUAL) / 0.9) ** 2)
    best = int(np.argmax(fit))
    return float(TEMPOS[best]) if fit[best] > 0.2 else None
