"""虎皮鹦鹉叫声参考分析：切分 -> 声学特征 -> 启发式类型/状态判定。

判定规则基于公开文献对虎皮鹦鹉音节（Tu et al. 2011; van der Aa et al. 2025）
和常见叫法（联络叫、警报叫、乞食叫、鸣唱）声学特征的文字描述，仅作参考，
不构成对叫声真实含义的翻译。
"""

from .audio import ANALYSIS_SR, decode_wav, load_audio, load_wav
from .features import extract_features
from .segment import Segment, SegmentParams, segment
from .service import analyze_recording, analyze_wav_bytes

__all__ = [
    "ANALYSIS_SR",
    "Segment",
    "SegmentParams",
    "analyze_recording",
    "analyze_wav_bytes",
    "decode_wav",
    "extract_features",
    "load_audio",
    "load_wav",
    "segment",
]
