# -*- coding: utf-8 -*-
"""W7 预警规则 v3（执行补充 V9-PROG-1 §P1.4）。

纯函数，不碰数据库、不读模型；输入是当前严重度/预测/概率，输出等级+原因+建议。
阈值版本 `warn-v9-prog3`；LAD 行动阈值 中度 0.25 / 重度 0.50。
prog3 新增：相对恶化 Δ7 = future_lad[7] - current_lad（高 ≥0.10，中 ≥0.05）；
专家头判 3 只有在 sev_conf≥0.80 或 current_lad≥0.25 时才算当前重度，否则按中度复核。
"""
from __future__ import annotations

from dataclasses import dataclass, field

THRESHOLDS = {
    "moderate_lad": 0.25,
    "severe_lad": 0.50,
    "lead_time_severe_days": 3,
    "lead_time_moderate_days": 7,
    "p_high": 0.80,
    "p_medium": 0.60,
    "min_confidence": 0.60,
    "delta_high": 0.10,        # 7 天相对恶化 ≥0.10 → 高
    "delta_medium": 0.05,      # 7 天相对恶化 ≥0.05 → 中
    "sev_min_conf": 0.80,      # 专家头判 3 需 ≥此置信度才算“当前重度”
    "version": "warn-v9-prog3",
}

ADVICE = {
    ("rice", "rice_blast", "high"): "立即全田复查病斑扩展；控氮、间隙灌溉降湿；按当地登记药剂轮换用药，3 天内复评。",
    ("rice", "rice_blast", "medium"): "3 天内复查中心病株；控氮、保持浅水层；备好登记药剂。",
    ("rice", "rice_blast", "low"): "保持观察，7 天后复查；记录病斑变化。",
    ("rice", "rice_bacterial_leaf_blight", "high"): "立即排水晒田、停止串灌；清除病叶；按登记药剂防治，3 天内复评。",
    ("rice", "rice_bacterial_leaf_blight", "medium"): "3 天内复查；避免偏施氮肥与串灌；准备药剂。",
    ("rice", "rice_brown_spot", "high"): "增施钾肥、改善通风；按登记药剂防治，5 天内复评。",
    ("rice", "rice_brown_spot", "medium"): "7 天内复查；平衡施肥，避免密植。",
    ("rice", "rice_tungro", "high"): "重点防蚜虫/叶蝉传播；拔除重病株；5 天内复查。",
    ("rice", "rice_tungro", "medium"): "监测媒介昆虫密度；7 天内复查。",
    ("durian", "durian_blight", "high"): "疏枝通风、降低冠层湿度；按登记药剂防治，3 天内复评。",
    ("durian", "durian_blight", "medium"): "5 天内复查；改善排水与通风。",
    ("durian", "durian_colletotrichum", "high"): "清除病叶病果；按登记药剂防治，5 天内复评。",
    ("durian", "durian_colletotrichum", "medium"): "7 天内复查；避免叶面长时间结露。",
    ("rice", "rice_sheath_blight", "high"): "立即晒田控水、降低田间湿度；清除病株残体；按登记药剂防治，5 天内复评。",
    ("rice", "rice_sheath_blight", "medium"): "5 天内复查；浅水勤灌、避免偏施氮肥。",
    ("rice", "rice_narrow_brown_spot", "high"): "增施钾肥、避免偏氮；按登记药剂防治，5 天内复评。",
    ("rice", "rice_narrow_brown_spot", "medium"): "7 天内复查；保持通风与平衡施肥。",
    ("rice", "rice_bacterial_leaf_streak", "high"): "排水降湿、停止串灌；清除病叶；5 天内复评。",
    ("rice", "rice_bacterial_leaf_streak", "medium"): "7 天内复查；避免叶面伤口与串灌。",
    ("rice", "rice_leaf_tip_blight", "high"): "清除病叶、控氮；按登记药剂防治，5 天内复评。",
    ("rice", "rice_leaf_tip_blight", "medium"): "7 天内复查；保持田间通风。",
    ("rice", "rice_stem_borer", "high"): "查卵块与枯心苗并人工摘除；卵孵化高峰按登记药剂防治，5 天内复评。",
    ("rice", "rice_stem_borer", "medium"): "3 天内查枯心苗；设置性诱剂监测成虫。",
    ("rice", "rice_hispa", "high"): "人工摘除卷叶虫苞；按登记药剂挑治，5 天内复评。",
    ("rice", "rice_hispa", "medium"): "5 天内查虫口密度；保护天敌，避免全田用药。",
    ("coffee", "coffee_rust", "high"): "及时采摘、疏枝通风；按登记杀菌剂防治，7 天内复评。",
    ("coffee", "coffee_rust", "medium"): "7 天内复查；控氮增钾、降低冠层湿度。",
    ("banana", "banana_cordana", "high"): "清除病叶、改善通风；按登记杀菌剂防治，7 天内复评。",
    ("banana", "banana_cordana", "medium"): "7 天内复查；避免密植与叶面长期结露。",
    ("durian", "durian_algal", "high"): "疏枝通风、降低冠层湿度；按登记杀菌剂防治，7 天内复评。",
    ("durian", "durian_algal", "medium"): "7 天内复查；避免树冠过密。",
    ("durian", "durian_psyllid", "high"): "查嫩梢虫口，剪除严重受害梢；按登记药剂防治，5 天内复评。",
    ("durian", "durian_psyllid", "medium"): "5 天内查嫩梢；悬挂黄板监测。",
    ("durian", "durian_rhizoctonia", "high"): "清除病叶、降低湿度；按登记杀菌剂防治，5 天内复评。",
    ("durian", "durian_rhizoctonia", "medium"): "7 天内复查；改善排水。",
    ("durian", "durian_phomopsis", "high"): "剪除病枝病果并带出园外；按登记药剂防治，5 天内复评。",
    ("durian", "durian_phomopsis", "medium"): "7 天内复查；通风降湿。",
    ("durian", "durian_pink_disease", "high"): "刮除病部并涂药保护；疏枝通风，5 天内复评。",
    ("durian", "durian_pink_disease", "medium"): "7 天内复查；避免机械伤。",
    ("durian", "durian_root_disease", "high"): "开沟排水、检查根系；病株隔离，5 天内复评。",
    ("durian", "durian_root_disease", "medium"): "7 天内复查；控制灌溉水量。",
}
DEFAULT_ADVICE = {
    "high": "立即复查并采取防治措施，3 天内复评。",
    "medium": "7 天内复查，做好防治准备。",
    "low": "保持观察，按常规管理。",
}


def advice_for(crop: str, disease: str, level: str, table: dict | None = None) -> str:
    t = table or ADVICE
    return t.get((crop, disease, level)) or DEFAULT_ADVICE.get(level, "")


@dataclass
class WarnInput:
    crop: str
    disease: str
    current_lad: float | None
    current_level: int | None          # 0/1/3；不可评估为 None
    future_lad: dict[int, float] = field(default_factory=dict)   # {3:..,5:..,7:..}
    p_deteriorate_7d: float | None = None
    confidence: float = 0.0
    severity_confidence: float = 1.0   # 专家头判 3 的置信度；旧调用方缺省按 1.0
    evidence_level: str = "conditional"
    usable: bool = True                # 健康/虫害/低置信/OOD/预测失败 → False
    unusable_reason: str = ""


def lead_time(future_lad: dict[int, float], threshold: float) -> int:
    """预测首次 ≥ threshold 的最早天数（1..7）；当前已越线返回 0；7 天内不越线返回 8。"""
    for d in sorted(future_lad):
        if future_lad[d] >= threshold:
            return d
    return 8


def decide(x: WarnInput, th: dict | None = None) -> dict:
    t = th or THRESHOLDS
    cur = x.current_lad if x.current_lad is not None else 0.0
    f7 = x.future_lad.get(7)
    p7 = x.p_deteriorate_7d
    delta7 = (f7 - cur) if f7 is not None else None

    if not x.usable:
        return {"level": "none", "reason": f"证据不足：{x.unusable_reason or '不满足预警条件'}",
                "advice": "", "lead_time_days": None, "current_level": x.current_level,
                "evidence_level": x.evidence_level, "threshold_version": t["version"]}

    if x.confidence < t["min_confidence"]:
        return {"level": "none",
                "reason": f"证据不足：置信度 {x.confidence:.2f} < 最小阈值 {t['min_confidence']:.2f}",
                "advice": "", "lead_time_days": None, "current_level": x.current_level,
                "evidence_level": x.evidence_level, "threshold_version": t["version"]}

    # 当前已重度：LAD 越线；或专家头判 3 且置信度足够（prog3 收严）或 LAD 已进中度带（≥0.25）佐证
    severe_by_lad = cur >= t["severe_lad"]
    severe_by_head = (x.current_level == 3 and
                      (x.severity_confidence >= t["sev_min_conf"] or cur >= t["moderate_lad"]))
    if severe_by_lad or severe_by_head:
        src = "LAD" if severe_by_lad else "专家分级"
        if not severe_by_head:
            conf_bit = ""
        elif x.severity_confidence >= t["sev_min_conf"]:
            conf_bit = f"，置信度 {x.severity_confidence:.2f}"
        else:
            conf_bit = f"，LAD {cur:.2f} ≥ 中度带 {t['moderate_lad']:.2f} 佐证"
        return {"level": "high",
                "reason": (f"当前已重度（{src}）：等级 {x.current_level}，LAD {cur:.2f}"
                           f"（重度阈值 {t['severe_lad']:.2f}）{conf_bit}"),
                "advice": advice_for(x.crop, x.disease, "high"),
                "lead_time_days": 0, "current_level": x.current_level,
                "evidence_level": x.evidence_level, "threshold_version": t["version"]}

    lt_sev = lead_time(x.future_lad, t["severe_lad"]) if x.future_lad else 8
    lt_mod = lead_time(x.future_lad, t["moderate_lad"]) if x.future_lad else 8
    head_review = x.current_level == 3 and x.severity_confidence < t["sev_min_conf"]

    high_bits = [f"当前 {x.current_level} 级（LAD {cur:.2f}）"]
    if delta7 is not None and delta7 >= t["delta_high"]:
        high_bits.append(f"7 天条件推演 {f7:.2f}，较当前上升 {delta7:.2f} ≥ {t['delta_high']:.2f}")
    if p7 is not None and p7 >= t["p_high"]:
        high_bits.append(f"P(恶化)={p7:.2f} ≥ {t['p_high']:.2f}")
    if lt_sev <= t["lead_time_severe_days"]:
        high_bits.append(f"预计 {lt_sev} 天后达重度（阈值 {t['severe_lad']:.2f}）")
    if len(high_bits) > 1:
        high_bits.append(f"证据 {x.evidence_level}")
        return {"level": "high", "reason": "；".join(high_bits),
                "advice": advice_for(x.crop, x.disease, "high"),
                "lead_time_days": int(lt_sev if lt_sev <= 7 else 8),
                "current_level": x.current_level,
                "evidence_level": x.evidence_level, "threshold_version": t["version"]}

    med_bits = [f"当前 {x.current_level} 级（LAD {cur:.2f}）"]
    if delta7 is not None and delta7 >= t["delta_medium"]:
        med_bits.append(f"7 天条件推演 {f7:.2f}，较当前上升 {delta7:.2f} ≥ {t['delta_medium']:.2f}")
    if p7 is not None and p7 >= t["p_medium"]:
        med_bits.append(f"P(恶化)={p7:.2f} ≥ {t['p_medium']:.2f}")
    if lt_mod <= t["lead_time_moderate_days"]:
        med_bits.append(f"预计 {lt_mod} 天后达中度（阈值 {t['moderate_lad']:.2f}）")
    if head_review:
        med_bits.append(f"专家头判 3 但置信度 {x.severity_confidence:.2f} < "
                        f"{t['sev_min_conf']:.2f}，按中度复核")
    if len(med_bits) > 1:
        med_bits.append(f"证据 {x.evidence_level}")
        return {"level": "medium", "reason": "；".join(med_bits),
                "advice": advice_for(x.crop, x.disease, "medium"),
                "lead_time_days": int(lt_mod if lt_mod <= 7 else 8),
                "current_level": x.current_level,
                "evidence_level": x.evidence_level, "threshold_version": t["version"]}

    bits = [f"当前 {x.current_level} 级（LAD {cur:.2f}）"]
    if f7 is not None:
        bits.append(f"7 天条件推演 {f7:.2f} < 中度阈值 {t['moderate_lad']:.2f}")
    if delta7 is not None:
        bits.append(f"相对变化 {delta7:+.2f} < 中度恶化线 {t['delta_medium']:.2f}")
    bits.append("进展缓慢")
    bits.append(f"证据 {x.evidence_level}")
    return {"level": "low", "reason": "；".join(bits),
            "advice": advice_for(x.crop, x.disease, "low"),
            "lead_time_days": int(lt_mod if lt_mod <= 7 else 8),
            "current_level": x.current_level,
            "evidence_level": x.evidence_level, "threshold_version": t["version"]}
