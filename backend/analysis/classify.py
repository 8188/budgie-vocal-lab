"""启发式音节类型与行为状态判定。

规则依据公开文献对虎皮鹦鹉叫声的声学描述整理（Tu et al. 2011 的音节分类、
van der Aa et al. 2025 的分段与类型体系，以及联络叫/警报叫/乞食叫/鸣唱的常见描述）。
没有使用人工标注训练集，输出仅为参考。
"""

from collections import Counter

ELEMENT_TYPES = {
    "click": {"label": "点击音", "desc": "极短 (<25ms) 的脉冲"},
    "noisy": {"label": "噪声音", "desc": "宽带、粗糙、谐波结构弱"},
    "short_harmonic": {"label": "短谐波音", "desc": "音调明确的短音 (<90ms)"},
    "long_harmonic": {"label": "长谐波音", "desc": "音调明确的较长音 (>=90ms)"},
    "complex_phrase": {"label": "复合短语", "desc": "多个子音或明显的频率调制"},
    "alarm": {"label": "警报样音节", "desc": "响度高、调幅深、刺耳急促"},
}

STATE_LABELS = {
    "alarm": "警觉/警报",
    "begging": "乞食/索求",
    "contact": "联络叫",
    "chatter": "愉悦/鸣唱",
    "calm": "安静/低活动",
}

STATE_DESC = {
    "alarm": "高响度、刺耳急促的音节，通常对应受惊、警告或强烈不满。",
    "begging": "粗糙、调幅明显且反复出现的短叫，幼鸟索食或向同伴/主人索取时常见。",
    "contact": "单声、音调明确且带频率起伏的叫声，用于呼唤同伴或确认位置。",
    "chatter": "多种短音节和复合短语密集串联，是放松、自娱自乐时的碎碎念或鸣唱。",
    "calm": "声音稀疏、音量低，基本处于安静或低活动状态。",
}

DISCLAIMER = "结果由声学特征规则推断，仅作参考，不代表对叫声含义的确定翻译。"


def classify_element(f: dict) -> tuple[str, float, str]:
    """按声学特征判定音节类型，返回 (type, confidence, reason)。"""
    dur = f["duration_ms"]
    flat = f["flatness"]
    fm = f["fm_span_ratio"]
    onsets = f["onset_count"]

    if dur < 25:
        return "click", 0.7, "时长 <25ms 的极短脉冲"

    if (
        90 <= dur <= 600
        and f["rel_db"] >= -6
        and f["am_depth_db"] >= 15
        and f["dominant_hz"] >= 1700
        and onsets <= 4
        and f["rise_ratio"] <= 0.5
        and (fm >= 0.3 or flat >= 0.08 or (f["am_rate_hz"] >= 8 and f["am_depth_db"] >= 18))
    ):
        return "alarm", 0.68, "响度高、调幅深、主频高且急促"

    if flat >= 0.10:
        conf = min(0.85, 0.55 + (flat - 0.10) * 2.0)
        return "noisy", round(conf, 2), f"频谱平坦度 {flat:.2f}，宽带粗糙"

    if dur >= 90:
        if onsets <= 2 and fm < 0.35:
            conf = 0.75 if flat < 0.01 else 0.65
            return "long_harmonic", conf, "音调稳定、时长达 90ms 以上"
        conf = min(0.85, 0.6 + 0.05 * (onsets - 3) + (0.1 if fm >= 0.5 else 0.0))
        return "complex_phrase", round(conf, 2), f"{onsets} 个包络峰、频率起伏 {fm:.2f}"

    if onsets <= 2 and fm < 0.35:
        conf = 0.75 if flat < 0.01 else 0.62
        return "short_harmonic", conf, "音调明确的短音"

    return "complex_phrase", 0.6, "短时但含多个子音或明显调频"


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, v))


def _is_contact_like(f: dict) -> bool:
    return (
        f["flatness"] < 0.08
        and 60 <= f["duration_ms"] <= 450
        and f["onset_count"] <= 2
        and 1100 <= f["dominant_hz"] <= 4800
        and f["rel_db"] >= -14
        and f["fm_span_ratio"] >= 0.08
    )


def _is_begging_like(f: dict) -> bool:
    return (
        60 <= f["duration_ms"] <= 500
        and f["dominant_hz"] >= 900
        and f["rel_db"] >= -12
        and (f["flatness"] >= 0.10 or f["am_depth_db"] >= 15)
        and (f["onset_count"] >= 3 or f["am_rate_hz"] >= 8)
    )


def segment_flags(f: dict, element_type: str) -> dict:
    return {
        "contact_like": _is_contact_like(f),
        "begging_like": _is_begging_like(f),
        "alarm_like": element_type == "alarm",
    }


def score_states(segments: list[dict], window_s: float) -> dict:
    """segments 需已含 type/features 及 flags。返回各状态得分与说明。"""
    n = len(segments)
    window_s = max(window_s, 0.1)
    if n == 0:
        return {
            "scores": {"alarm": 0.0, "begging": 0.0, "contact": 0.0, "chatter": 0.0, "calm": 0.9},
            "winning": "calm",
        }

    types = Counter(s["type"] for s in segments)
    active_s = sum(s["duration_ms"] for s in segments) / 1000.0 / window_s
    density = n / window_s
    alarm_frac = sum(s["flags"]["alarm_like"] for s in segments) / n
    begging_frac = sum(s["flags"]["begging_like"] for s in segments) / n
    contact_frac = sum(s["flags"]["contact_like"] for s in segments) / n
    loud_frac = sum(s["features"]["rel_db"] >= -4 for s in segments) / n
    diversity = len({t for t in types if t != "alarm"}) / 4.0
    warble_s = sum(s["duration_ms"] for s in segments if s["type"] != "alarm") / 1000.0 / window_s

    scores = {}
    scores["alarm"] = _clamp01(1.15 * alarm_frac + 0.25 * loud_frac) if alarm_frac > 0 else 0.0
    scores["begging"] = _clamp01(1.1 * begging_frac + 0.1 * min(1.0, density / 3.0)) if begging_frac > 0 else 0.0
    scores["contact"] = (
        _clamp01(0.9 * contact_frac + 0.15 * (1 - min(1.0, n / 8.0))) if contact_frac > 0 else 0.0
    )
    scores["chatter"] = _clamp01(
        (0.4 * min(1.0, diversity) + 0.35 * min(1.0, density / 2.0) + 0.25 * min(1.0, warble_s * 1.5))
        * (1 - 0.5 * max(alarm_frac, begging_frac))
    )
    scores["calm"] = _clamp01(0.75 - 0.2 * n - 0.8 * active_s) if n <= 2 else 0.0

    return {"scores": {k: round(float(v), 3) for k, v in scores.items()}, "winning": max(scores, key=scores.get)}


def explain_state(state: str, segments: list[dict], window_s: float) -> str:
    if not segments:
        return "窗口内未检测到有效叫声片段。"
    types = Counter(s["type"] for s in segments)
    type_text = "、".join(f"{ELEMENT_TYPES[t]['label']}×{c}" for t, c in types.most_common())
    n = len(segments)
    secs = sum(s["duration_ms"] for s in segments) / 1000.0
    base = f"检测到 {n} 个片段，共 {secs:.2f}s，类型分布：{type_text}"
    if state == "calm":
        return base + "；片段稀疏、活跃度低。"
    loud = sum(1 for s in segments if s["features"]["rel_db"] >= -4)
    return base + f"；其中较响亮片段 {loud} 个，平均密度 {n / max(window_s, 0.1):.1f} 段/秒。"
