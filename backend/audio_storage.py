from __future__ import annotations

import ctypes
import ctypes.util
import os

SF_FORMAT_FLAC = 0x170000
SF_FORMAT_PCM_16 = 0x0002
SFM_READ = 0x10
SFM_WRITE = 0x20


class _SFInfo(ctypes.Structure):
    _fields_ = [
        ("frames", ctypes.c_int64),
        ("samplerate", ctypes.c_int),
        ("channels", ctypes.c_int),
        ("format", ctypes.c_int),
        ("sections", ctypes.c_int),
        ("seekable", ctypes.c_int),
    ]


_lib = None
_lib_checked = False


def _load_lib():
    global _lib, _lib_checked
    if _lib_checked:
        return _lib
    _lib_checked = True
    try:
        name = ctypes.util.find_library("sndfile")
        if not name:
            return None
        lib = ctypes.CDLL(name)
        lib.sf_open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(_SFInfo)]
        lib.sf_open.restype = ctypes.c_void_p
        lib.sf_write_short.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_longlong]
        lib.sf_write_short.restype = ctypes.c_longlong
        lib.sf_read_short.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_longlong]
        lib.sf_read_short.restype = ctypes.c_longlong
        lib.sf_close.argtypes = [ctypes.c_void_p]
        lib.sf_close.restype = ctypes.c_int
        lib.sf_strerror.argtypes = [ctypes.c_void_p]
        lib.sf_strerror.restype = ctypes.c_char_p
        _lib = lib
    except OSError:
        _lib = None
    return _lib


def libsndfile_available() -> bool:
    return _load_lib() is not None


def read_sndfile_pcm16(path: str) -> tuple[bytes, int, int]:
    """用系统 libsndfile 读取 FLAC 等格式，返回 int16 PCM、采样率和声道数。"""
    lib = _load_lib()
    if lib is None:
        raise RuntimeError("libsndfile 不可用，无法读取 FLAC")
    info = _SFInfo()
    handle = lib.sf_open(os.fsencode(path), SFM_READ, ctypes.byref(info))
    if not handle:
        err = lib.sf_strerror(handle)
        raise OSError(f"无法读取音频: {err.decode('utf-8', 'replace') if err else '未知错误'}")
    try:
        channels = int(info.channels)
        sr = int(info.samplerate)
        total = int(info.frames) * channels
        if channels <= 0 or sr <= 0 or total <= 0:
            return b"", sr, channels
        buf = (ctypes.c_int16 * total)()
        count = lib.sf_read_short(handle, buf, total)
        if count < 0:
            err = lib.sf_strerror(handle)
            raise OSError(f"读取音频失败: {err.decode('utf-8', 'replace') if err else '未知错误'}")
        return ctypes.string_at(buf, int(count) * ctypes.sizeof(ctypes.c_int16)), sr, channels
    finally:
        lib.sf_close(handle)


def write_flac(path: str, pcm: bytes, sr: int, channels: int = 1) -> None:
    """用系统 libsndfile 把单声道 int16 PCM 写成 FLAC（16 bit）。"""
    lib = _load_lib()
    if lib is None:
        raise RuntimeError("libsndfile 不可用，无法写入 FLAC")
    if channels != 1:
        raise ValueError("仅支持单声道录音")
    frames = len(pcm) // 2
    if frames <= 0:
        raise ValueError("PCM 为空")
    info = _SFInfo(
        frames=frames,
        samplerate=int(sr),
        channels=1,
        format=SF_FORMAT_FLAC | SF_FORMAT_PCM_16,
        sections=0,
        seekable=0,
    )
    handle = lib.sf_open(os.fsencode(path), SFM_WRITE, ctypes.byref(info))
    if not handle:
        err = lib.sf_strerror(handle)
        raise OSError(f"无法写入 FLAC: {err.decode('utf-8', 'replace') if err else '未知错误'}")
    try:
        buf = (ctypes.c_int16 * frames).from_buffer_copy(pcm[: frames * 2])
        written = lib.sf_write_short(handle, buf, frames)
        if written != frames:
            err = lib.sf_strerror(handle)
            raise OSError(f"FLAC 写入不完整: {written}/{frames} {err.decode('utf-8', 'replace') if err else ''}")
    finally:
        close_rc = lib.sf_close(handle)
    if close_rc != 0:
        raise OSError(f"关闭 FLAC 文件失败: {close_rc}")
    try:
        check_size = os.path.getsize(path)
    except OSError as e:
        raise OSError("FLAC 文件写入后不存在") from e
    if check_size <= 0:
        raise OSError("FLAC 文件写入为空")
    check_pcm, check_sr, check_ch = read_sndfile_pcm16(path)
    if check_ch != 1 or check_sr != int(sr) or len(check_pcm) // 2 != frames:
        raise OSError(f"FLAC 文件校验失败：{len(check_pcm) // 2}/{frames} 帧")
