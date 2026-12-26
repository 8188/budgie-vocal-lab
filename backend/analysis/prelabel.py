"""自动预标注：给出分类建议和置信度，概率分散的片段留下明确提示供人工确认。"""

from __future__ import annotations

from .classify import BIRD_CALL_STATES, STATE_LABELS, crisp_call_similarity

AUTO_LABEL_THRESHOLD = 0.82
MIN_MARGIN = 0.12
MIN_STATE_CONF = 0.48
CRISP_SIM_THRESHOLD = 0.72


def _significant_segments(segments: list[dict]) -> list[dict]:
    if not segments:
        return []
    sig = [
        s
        for s in segments
        if isinstance(s.get("features"), dict)
        and float(s["features"].get("rel_db", 0.0)) >= -18.0
    ]
    return sig or [s for s in segments if isinstance(s.get("features"), dict)]


def _best_crisp_similarity(segments: list[dict]) -> float:
    sims = [crisp_call_similarity(s["features"]) for s in segments]
    return max(sims) if sims else 0.0


def build_prelabel(
    summary: dict,
    segments: list[dict] | None = None,
    flap: dict | None = None,
) -> dict:
    scores = {
        k: float(v)
        for k, v in (summary.get("scores") or {}).items()
        if isinstance(v, (int, float))
    }
    state = str(summary.get("state") or "other")
    state_conf = float(summary.get("state_confidence") or 0.0)
    sig = _significant_segments(segments or [])
    sim = _best_crisp_similarity(sig)

    ranked = sorted(
        ((k, v) for k, v in scores.items() if k != "calm"),
        key=lambda kv: kv[1],
        reverse=True,
    )
    if ranked:
        top_state, top_score = ranked[0]
        second_state, second_score = ranked[1] if len(ranked) > 1 else ("", 0.0)
    else:
        top_state, top_score, second_state, second_score = state, 0.0, "", 0.0
    margin = max(0.0, top_score - second_score)
    margin_norm = min(1.0, margin / 0.20)
    state_norm = min(1.0, state_conf / 0.85)

    reasons: list[str] = []
    if margin < MIN_MARGIN:
        top_name = STATE_LABELS.get(top_state, top_state)
        second_name = STATE_LABELS.get(second_state, second_state) if second_state else "其他"
        reasons.append(
            f"判断概率较分散（{top_name} {top_score:.2f} / {second_name} {second_score:.2f}）"
        )
    if state_conf < MIN_STATE_CONF:
        reasons.append(f"状态置信偏低（{state_conf:.2f}）")

    if state in BIRD_CALL_STATES:
        label = "budgie"
        conf = 0.45 * sim + 0.35 * margin_norm + 0.20 * state_norm
        if sim < 0.55:
            reasons.append(f"与典型清脆虎皮叫相似度较低（{sim:.0%}）")
        elif sim < CRISP_SIM_THRESHOLD:
            reasons.append(f"与典型清脆虎皮叫相似度一般（{sim:.0%}）")
        detail = f"预标注：虎皮鹦鹉（{STATE_LABELS.get(state, state)}，置信 {conf:.0%}，与典型清脆叫相似度 {sim:.0%}）"
    elif state == "flap":
        label = "budgie"
        flap_score = float((flap or {}).get("score") or scores.get("flap", 0.0) or state_conf)
        conf = 0.70 * min(1.0, flap_score / 0.85) + 0.30 * margin_norm
        if flap_score < 0.70:
            reasons.append(f"扑翅特征不够强（{flap_score:.2f}）")
        detail = f"预标注：虎皮活动-扑翅/振翅（置信 {conf:.0%}，不计入鸟叫次数）"
    else:
        label = "not_bird"
        conf = (
            0.35 * (1.0 - min(1.0, sim))
            + 0.40 * margin_norm
            + 0.25 * state_norm
        )
        if sim >= CRISP_SIM_THRESHOLD:
            reasons.append(f"存在与鸟叫较相似的片段（相似度 {sim:.0%}）")
        detail = f"预标注：非鸟叫（{STATE_LABELS.get(state, state)}，置信 {conf:.0%}）"

    conf = round(max(0.05, min(0.98, conf)), 2)
    uncertain = bool(reasons) or conf < AUTO_LABEL_THRESHOLD
    note = detail
    if reasons:
        note += "；" + "；".join(reasons) + "，建议人工确认"
    return {
        "prelabel_label": label,
        "prelabel_confidence": conf,
        "prelabel_state": state,
        "prelabel_note": note,
        "prelabel_uncertain": uncertain,
    }
