"""启发式音节类型与行为状态判定。

规则依据公开文献对虎皮鹦鹉叫声的声学描述整理（Tu et al. 2011 的音节分类、
van der Aa et al. 2025 的分段与类型体系，以及联络叫/警报叫/乞食叫/鸣唱的常见描述）。
没有使用人工标注训练集，输出仅为参考。
"""

from collections import Counter
import math

ELEMENT_TYPES = {
    "click": {"label": "点击音", "desc": "极短 (<25ms) 的脉冲"},
    "noisy": {"label": "噪声音", "desc": "宽带、粗糙、谐波结构弱"},
    "short_harmonic": {"label": "短谐波音", "desc": "音调明确的短音 (<90ms)"},
    "long_harmonic": {"label": "长谐波音", "desc": "音调明确的较长音 (>=90ms)"},
    "complex_phrase": {"label": "复合短语", "desc": "多个子音或明显的频率调制"},
    "alarm": {"label": "警报样音节", "desc": "响度高、调幅深、刺耳急促"},
    "other": {"label": "其他声音", "desc": "主频偏低，更像人声或环境低频声"},
}

STATE_LABELS = {
    "alarm": "警觉/警报",
    "begging": "乞食/索求",
    "contact": "联络叫",
    "chatter": "鸣唱/碎碎念",
    "flap": "扑翅/振翅",
    "other": "其他声音/无法判断",
    "calm": "安静/低活动",
}

# 只有这四种状态算作一次鸟叫；calm 表示低活动/噪声，不计入叫声统计与录音保存
BIRD_CALL_STATES = ("alarm", "begging", "contact", "chatter")
BIRD_CALL_STATE_SET = frozenset(BIRD_CALL_STATES)
# 扑翅声单独保存录音和统计，但不计入鸟叫次数
RECORDABLE_STATES = BIRD_CALL_STATE_SET | {"flap"}

STATE_DESC = {
    "alarm": "高响度、刺耳急促的音节，通常对应受惊、警告或强烈不满。",
    "begging": "粗糙、调幅明显且反复出现的短叫，幼鸟索食或向同伴/主人索取时常见。",
    "contact": "单声、音调明确且带频率起伏的叫声，用于呼唤同伴或确认位置。",
    "chatter": "多种短音节和复合短语密集串联，是放松、自娱自乐时的碎碎念或鸣唱。",
    "flap": "规律重复的宽带扑动声，更像翅膀扑腾或羽毛抖动，不计入鸟叫。",
    "other": "未呈现典型的虎皮鹦鹉叫声特征（主频偏低或音节组合单一），可能是人声、环境声或其他声响。",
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

    # 虎皮鹦鹉叫声主频多在 1kHz 以上，人声与环境低频声集中在 1kHz 以下
    if f["dominant_hz"] < 1000:
        return "other", 0.65, f"主频 {f['dominant_hz']:.0f}Hz 偏低，更像人声或环境声"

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


def _bird_spectrum(f: dict) -> bool:
    """虎皮鹦鹉叫声的能量集中在 2.4~6kHz，低频人声、视频人声、汽车喇叭和金属/器皿噪声在这一项上明显不同。"""
    dom = f.get("dominant_hz", 0)
    flat = f.get("flatness", 0.0)
    if "bird_band_ratio" not in f:
        return 2350 <= dom <= 6000 and flat <= 0.20
    main_band = (
        f.get("bird_band_ratio", 0.0) >= 0.78
        and f.get("low_band_ratio", 1.0) <= 0.22
        and f.get("vhigh_ratio", 0.0) <= 0.12
        and 2350 <= dom <= 6000
        and flat <= 0.24
    )
    # 柔和叫声混入少量低频环境声时能量比会略低于主阈值，但谐波和调频仍像鸟叫
    mixed_band = (
        f.get("bird_band_ratio", 0.0) >= 0.68
        and f.get("low_band_ratio", 1.0) <= 0.32
        and f.get("vhigh_ratio", 0.0) <= 0.12
        and 2350 <= dom <= 5500
        and flat <= 0.22
        and f.get("harmonicity", 0.0) >= 0.60
        and f.get("fm_span_ratio", 0.0) >= 0.25
    )
    return main_band or mixed_band


def _chirp_spectrum_plausible(f: dict) -> bool:
    """高通瞬态检测结果也要通过声学合理性检查，避免人声、撞击的低频段仅因重叠就被放行。"""
    dom = f.get("dominant_hz", 0.0)
    flat = f.get("flatness", 1.0)
    harm = f.get("harmonicity", 0.0)
    fm = f.get("fm_span_ratio", 0.0)
    vhigh = f.get("vhigh_ratio", 0.0)
    flux = f.get("spectral_flux")
    if dom < 1800 or flat > 0.30 or fm < 0.05:
        return False
    if flux is not None and float(flux) < 0.68:
        return False
    if vhigh > 0.22:
        return False
    # 频带很宽但谐波弱、频谱起伏明显的粗糙叫声（常见于扑翅/高声背景下的短叫）
    if vhigh > 0.16:
        return (
            harm <= 0.45
            and flat >= 0.14
            and f.get("bird_band_ratio", 0.0) >= 0.70
        )
    if f.get("bird_band_ratio", 0.0) >= 0.55 or f.get("low_band_ratio", 1.0) <= 0.45:
        return True
    # 持续低频嗡声/人声背景下，主频仍明显在鸟叫频段、谐波和调频清晰的短叫
    return 3000 <= dom <= 4900 and harm >= 0.75 and fm >= 0.25


def crisp_call_similarity(f: dict) -> float:
    """与“一声清脆虎皮叫”的典型特征模板比较，返回 0~1 相似度；用于预标注置信度，不单独放行。"""
    dom = f.get("dominant_hz", 0.0)
    dur = f.get("duration_ms", 0.0)
    if dom <= 0 or dur <= 0:
        return 0.0

    def term(value: float, center: float, scale: float) -> float:
        z = (value - center) / scale
        return math.exp(-0.5 * z * z)

    score = (
        0.26 * term(dom, 3144.0, 650.0)
        + 0.18 * term(f.get("flatness", 1.0), 0.12, 0.09)
        + 0.14 * term(f.get("harmonicity", 0.0), 0.71, 0.22)
        + 0.14 * term(f.get("fm_span_ratio", 0.0), 0.27, 0.22)
        + 0.14 * term(f.get("bird_band_ratio", 0.0), 0.85, 0.16)
        + 0.08 * term(f.get("vhigh_ratio", 1.0), 0.02, 0.05)
        + 0.06 * term(math.log(max(dur, 1.0)), math.log(210.0), 0.55)
    )
    return round(max(0.0, min(1.0, score)), 3)


def _is_cluck_like(f: dict) -> bool:
    """短促、偏噪的“咯咯”样音节；不按能量占比卡死，避免持续低频环境声把主频仍在 2.35kHz 以上的叫声排除。"""
    dur = f.get("duration_ms", 0.0)
    dom = f.get("dominant_hz", 0)
    flat = f.get("flatness", 1.0)
    harm = f.get("harmonicity", 0.0)
    fm = f.get("fm_span_ratio", 0.0)
    vhigh = f.get("vhigh_ratio", 0.0)
    if not (40 <= dur <= 1000 and 2100 <= dom <= 4800 and flat <= 0.30 and harm >= 0.42 and vhigh <= 0.16):
        return False
    if 0.10 <= fm <= 1.8 and dom >= 2350:
        return True
    # 低频嗡声更重、主频略低的粗糙调频叫，用明显调频和更高谐波性与器皿噪声区分
    return (
        2100 <= dom < 2350
        and 0.10 <= flat <= 0.27
        and 0.45 <= fm <= 1.8
        and harm >= 0.50
        and f.get("bird_band_ratio", 0.0) >= 0.60
        and f.get("low_band_ratio", 1.0) <= 0.36
    )


def _is_contact_like(f: dict) -> bool:
    return (
        f["flatness"] <= 0.20
        and f.get("harmonicity", 0.0) >= 0.42
        and 35 <= f["duration_ms"] <= 500
        and f["onset_count"] <= 3
        and 1200 <= f["dominant_hz"] <= 5500
        and f["rel_db"] >= -18
        and f["fm_span_ratio"] >= 0.06
    )


def _is_begging_like(f: dict) -> bool:
    dur = f["duration_ms"]
    return (
        60 <= dur <= 500
        and 1200 <= f["dominant_hz"] <= 5500
        and f["rel_db"] >= -16
        and 0.08 <= f["flatness"] <= 0.34
        and f.get("harmonicity", 0.0) >= 0.40
        and (dur >= 70 or f["onset_count"] >= 3)
        and (
            f["onset_count"] >= 2
            or f["am_rate_hz"] >= 8
            or f["am_depth_db"] >= 6
        )
    )


FULL_BAND_SUPPORT_DOMINANT_HZ = 1500.0

FRAME_FLUX_MIN = 0.88
FRAME_FLAT_P25_MAX = 0.09
FRAME_CONC15_MIN = 0.40
LEGACY_FLAT_P25_MAX = 0.08
LEGACY_CONC15_MIN = 0.32
LEGACY_BIRD_BAND_MIN = 0.55


def _frame_chirp_quality_ok(f: dict, synthetic: bool = False) -> bool:
    """逐帧频谱形态检查：真实鸟叫应在发声帧保留窄带主峰且频谱变化快，撞击/人声/手机声更平坦弥散。"""
    if "frame_flat_p25" not in f and "frame_conc15" not in f:
        return True
    if synthetic:
        # 高通合成段丢失了原始低频背景，必须靠逐帧窄带主峰和高频谱变化排除撞击/人声残留
        flux = f.get("spectral_flux")
        if flux is not None and float(flux) < FRAME_FLUX_MIN:
            return False
        if float(f.get("frame_flat_p25", 0.0)) > FRAME_FLAT_P25_MAX:
            return False
        if float(f.get("frame_conc15", 1.0)) < FRAME_CONC15_MIN:
            return False
        return True
    if float(f.get("duration_ms", 0.0)) < 25.0:
        return False
    if float(f.get("bird_band_ratio", 0.0)) < LEGACY_BIRD_BAND_MIN:
        return False
    if float(f.get("frame_flat_p25", 0.0)) > LEGACY_FLAT_P25_MAX:
        return False
    if float(f.get("frame_conc15", 1.0)) < LEGACY_CONC15_MIN:
        return False
    return True


def full_band_supports_bird(feat: dict, orig_feat: dict) -> bool:
    """高通合成段需有原始全频段支持，避免低频人声/嗡声的高频残留被当成鸟叫。"""
    orig_peak = orig_feat.get("peak_db")
    if orig_peak is not None and float(orig_peak) < -36.0:
        return False
    orig_flux = orig_feat.get("spectral_flux")
    if orig_flux is not None and float(orig_flux) < 0.72:
        return False
    feat_flux = feat.get("spectral_flux")
    if feat_flux is not None and float(feat_flux) < 0.68:
        return False
    if (
        float(feat.get("dominant_hz", 0.0)) > 4900.0
        and float(feat.get("fm_span_ratio", 0.0)) < 0.05
    ):
        return False
    if float(orig_feat.get("dominant_hz", 0.0)) >= FULL_BAND_SUPPORT_DOMINANT_HZ:
        return True
    return (
        float(feat.get("flatness", 0.0)) >= 0.06
        and float(feat.get("fm_span_ratio", 0.0)) >= 0.45
        and float(orig_feat.get("flatness", 0.0)) >= 0.055
        and float(feat.get("harmonicity", 0.0)) <= 0.62
    )


def segment_flags(f: dict, element_type: str, chirp_like: bool = False, synthetic: bool = False) -> dict:
    if not _frame_chirp_quality_ok(f, synthetic=synthetic):
        return {
            "bird_like": False,
            "contact_like": False,
            "begging_like": False,
            "alarm_like": False,
            "cluck_like": False,
            "chirp_like": False,
        }
    cluck_like = element_type != "other" and _is_cluck_like(f)
    # 高通瞬态鸣叫检测用于找回被背景声压住的短促音节，但若片段本身是低频人声/撞击，
    # 不能仅凭时间重叠或 chirp_like 强行判成鸟叫。
    chirp_ok = bool(chirp_like) and element_type != "other" and _chirp_spectrum_plausible(f)
    bird_like = element_type != "other" and (_bird_spectrum(f) or chirp_ok)
    if not bird_like:
        return {
            "bird_like": False,
            "contact_like": False,
            "begging_like": False,
            "alarm_like": False,
            "cluck_like": False,
            "chirp_like": False,
        }
    return {
        "bird_like": True,
        "contact_like": _is_contact_like(f) or cluck_like or (chirp_ok and element_type != "alarm"),
        "begging_like": _is_begging_like(f),
        "alarm_like": element_type == "alarm",
        "cluck_like": cluck_like,
        "chirp_like": chirp_ok,
    }


def _segment_is_bird(seg: dict) -> bool:
    flags = seg.get("flags")
    if isinstance(flags, dict) and "bird_like" in flags:
        return bool(flags["bird_like"])
    return seg.get("type") != "other"


def score_states(segments: list[dict], window_s: float) -> dict:
    """segments 需已含 type/features 及 flags。返回各状态得分与说明。"""
    window_s = max(window_s, 0.1)
    if not segments:
        return {
            "scores": {"alarm": 0.0, "begging": 0.0, "contact": 0.0, "chatter": 0.0, "other": 0.0, "calm": 0.9},
            "winning": "calm",
        }
    # 包络尾部/背景里的弱片段不参与主判定，避免安静录音被背景片段稀释；
    # 但高通检测到的鸟叫即使被大声背景压住也必须保留。
    significant = [
        s
        for s in segments
        if s["features"].get("rel_db", 0.0) >= -18.0 or s.get("flags", {}).get("chirp_like")
    ]
    segments = significant or segments
    n = len(segments)

    others = [s for s in segments if not _segment_is_bird(s)]
    birds = [s for s in segments if _segment_is_bird(s)]
    chirp_present = any(s.get("flags", {}).get("chirp_like") for s in segments)
    other_frac = len(others) / n
    if chirp_present:
        # 夹杂鸟叫时按鸟叫统计，背景人声/视频声不能把整体拉回“其他声音”
        other_frac *= 0.25
    nb = len(birds)

    scores = {"alarm": 0.0, "begging": 0.0, "contact": 0.0, "chatter": 0.0, "other": 0.0, "calm": 0.0}
    chatter_allowed = False
    if nb:
        types = Counter(s["type"] for s in birds)
        active_s = sum(s["duration_ms"] for s in birds) / 1000.0 / window_s
        density = nb / window_s
        alarm_segs = [s for s in birds if s["flags"].get("alarm_like")]
        begging_segs = [s for s in birds if s["flags"].get("begging_like")]
        contact_segs = [s for s in birds if s["flags"].get("contact_like")]
        alarm_frac = len(alarm_segs) / nb
        begging_frac = len(begging_segs) / nb
        contact_frac = len(contact_segs) / nb
        loud_frac = sum(s["features"]["rel_db"] >= -4 for s in birds) / nb
        non_alarm_types = len({t for t in types if t != "alarm"})
        diversity = non_alarm_types / 4.0
        warble_s = sum(s["duration_ms"] for s in birds if s["type"] != "alarm") / 1000.0 / window_s

        scores["alarm"] = _clamp01(1.15 * alarm_frac + 0.25 * loud_frac) if alarm_frac > 0 else 0.0
        # 单段噪声的一次短促调幅不算乞食；需要多次乞食样音节，或单段内明显重复的脉冲
        strong_single = (
            len(begging_segs) == 1
            and begging_segs[0]["duration_ms"] >= 100
            and (
                begging_segs[0]["features"].get("onset_count", 1) >= 3
                or (
                    begging_segs[0]["features"].get("am_rate_hz", 0.0) >= 8
                    and begging_segs[0]["features"].get("am_depth_db", 0.0) >= 8
                )
            )
            and begging_segs[0]["features"].get("harmonicity", 0.0) >= 0.42
        )
        begging_ok = len(begging_segs) >= 2 or strong_single
        scores["begging"] = (
            _clamp01(1.1 * begging_frac + 0.1 * min(1.0, density / 3.0)) if begging_ok else 0.0
        )
        scores["contact"] = (
            _clamp01(0.9 * contact_frac + 0.15 * (1 - min(1.0, nb / 8.0))) if contact_frac > 0 else 0.0
        )
        # 鸣唱/碎碎念需要正面证据：足够多的音节且至少两种类型，避免任何响声都落入该状态
        chatter_allowed = nb >= 3 and non_alarm_types >= 2
        if chatter_allowed:
            scores["chatter"] = _clamp01(
                (0.4 * min(1.0, diversity) + 0.35 * min(1.0, density / 2.0) + 0.25 * min(1.0, warble_s * 1.5))
                * (1 - 0.5 * max(alarm_frac, begging_frac))
                * (1 - other_frac)
            )
        # calm 不再作为有效判定：只有 1~2 个弱音节时按“其他声音”处理，避免环境噪声被当成鸟叫
        scores["calm"] = 0.0

    fallback = 0.0 if chatter_allowed else 0.35
    scores["other"] = _clamp01(max(0.9 * other_frac, fallback))

    winning = max(scores, key=scores.get)
    if winning in BIRD_CALL_STATE_SET and (
        scores[winning] < 0.38 or scores[winning] - scores["other"] < 0.04
    ):
        scores["other"] = round(min(1.0, scores[winning] + 0.01), 3)
        winning = max(scores, key=scores.get)

    return {"scores": {k: round(float(v), 3) for k, v in scores.items()}, "winning": winning}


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
    if state == "other":
        return base + "；不符合典型虎皮鹦鹉叫声特征，可能为人声或环境声。"
    if state == "flap":
        return base + "；呈规律重复的宽带扑动声，更像扑翅或羽毛抖动。"
    loud = sum(1 for s in segments if s["features"]["rel_db"] >= -4)
    return base + f"；其中较响亮片段 {loud} 个，平均密度 {n / max(window_s, 0.1):.1f} 段/秒。"
