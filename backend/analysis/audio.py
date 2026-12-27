"""WAV 读取与重采样，统一成单声道 float32。"""

import io
import wave
from math import gcd

import numpy as np
from scipy.signal import resample_poly

ANALYSIS_SR = 22050


def to_mono_float(raw: bytes, channels: int, width: int) -> np.ndarray:
    if width == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float32) / 8388608.0
    elif width == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"不支持的 WAV 位深: {width * 8} bit")
    if channels > 1:
        x = x[: len(x) // channels * channels].reshape(-1, channels).mean(axis=1)
    return x.astype(np.float32)


def resample(x: np.ndarray, sr: int, target_sr: int = ANALYSIS_SR) -> np.ndarray:
    if sr == target_sr:
        return x.astype(np.float32)
    g = gcd(sr, target_sr)
    return resample_poly(x, target_sr // g, sr // g).astype(np.float32)


def decode_wav(data: bytes, target_sr: int = ANALYSIS_SR) -> tuple[np.ndarray, int]:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            channels = w.getnchannels()
            width = w.getsampwidth()
            sr = w.getframerate()
            raw = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise ValueError("不是有效的 WAV 文件") from e
    return resample(to_mono_float(raw, channels, width), sr, target_sr), target_sr


def decode_pcm16(
    raw: bytes, sr: int, channels: int, target_sr: int = ANALYSIS_SR
) -> tuple[np.ndarray, int]:
    x = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        x = x[: len(x) // channels * channels].reshape(-1, channels).mean(axis=1)
    else:
        x = x.reshape(-1)
    if x.size == 0:
        return x.astype(np.float32), int(target_sr)
    return resample(x, sr, target_sr), target_sr


def load_wav(path: str, target_sr: int = ANALYSIS_SR) -> tuple[np.ndarray, int]:
    with open(path, "rb") as f:
        return decode_wav(f.read(), target_sr)


def load_audio(path: str, target_sr: int = ANALYSIS_SR) -> tuple[np.ndarray, int]:
    if path.lower().endswith(".flac"):
        from audio_storage import read_sndfile_pcm16

        raw, sr, channels = read_sndfile_pcm16(path)
        return decode_pcm16(raw, sr, channels, target_sr)
    return load_wav(path, target_sr)
