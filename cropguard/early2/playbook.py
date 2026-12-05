# -*- coding: utf-8 -*-
"""病种田间管理要点（确定性数据层）。

只做三件事，不产生新证据：
  1) 从 data_v9/labels/disease_params.csv 读潜伏期/适温/湿度/传播条件；
  2) 从 disease_advice 与 kb_entry 读已有的干预与栽培文本，按"养护/防治"拆开；
  3) 把 risk 里已经算好的数值（越线概率、环境适宜度、越线日、复查日）翻成
     用户能直接执行的条目。

不写解释性段落，不生成药剂剂量，不补造来源。
"""
from __future__ import annotations

from . import progression, rules

CROP_ZH = {"rice": "水稻", "coffee": "咖啡", "banana": "香蕉", "durian": "榴莲"}
# 复合症在识别侧合并，参数与建议沿用其风险映射病种
ALIAS = {"durian_phomopsis_complex": "durian_phomopsis"}

# 养护与防治的分句关键字：含前者归“防治”，否则归“养护”
_CONTROL_WORDS = ("药剂", "用药", "喷雾", "喷施", "防治", "杀菌", "杀虫", "轮换")
_CARE_WORDS = ("控氮", "钾肥", "施肥", "密植", "通风", "排水", "灌溉", "病叶", "病残",
               "清除", "疏枝", "降湿", "浅水", "晒田", "排水")

# LLM 条目质量闸门：挡掉免责话术、元话语与解释句，只要可执行动作
_BAN = ("以当地", "植保部门", "仅供参考", "不自行", "无法确认", "本分析", "建议咨询",
        "不能替代", "以专家", "需结合", "实地确认", "不确定", "未提供", "依据不足",
        "建议结合", "不构成", "以实际", "应结合", "需注意")
_ACT = ("浇", "排", "通", "控", "清", "查", "喷", "施", "记", "复", "减", "停",
        "保", "观", "测", "剪", "疏", "换", "晒", "覆", "补", "调", "采", "收", "开沟")


def _ok_items(items, n_max: int = 4) -> list[str]:
    out = []
    for x in items or []:
        s = str(x).strip().rstrip("。")
        if not s or len(s) > 40:
            continue
        if any(w in s for w in _BAN):
            continue
        if not any(w in s for w in _ACT):
            continue
        out.append(s)
    return out[:n_max]


def _num(v):
    try:
        n = float(v)
        return n if n == n else None
    except (TypeError, ValueError):
        return None


def params_of(class_name: str | None):
    """病种参数；缺失返回 None（不猜）。"""
    class_name = ALIAS.get(class_name or "", class_name)
    if not class_name:
        return None
    try:
        tbl, _ = progression._load()
        if class_name not in tbl.index:
            return None
        row = tbl.loc[class_name]
    except Exception:  # noqa: BLE001
        return None
    inc = _num(row.get("incubation_days"))
    return {
        "class": class_name,
        "crop": str(row.get("crop") or ""),
        "t_min": _num(row.get("t_min")),
        "t_opt": _num(row.get("t_opt")),
        "t_max": _num(row.get("t_max")),
        "rh_min": _num(row.get("rh_min")),
        "wet_required": bool(row.get("wet_required")),
        "wet_hours": _num(row.get("wet_min_hours")) or 0,
        "incubation_days": int(inc) if inc else None,
        "evidence": str(row.get("evidence") or ""),
        "source": str(row.get("source") or ""),
    }


def cycle_text(p: dict | None) -> str:
    """发病周期一行话：潜伏期 + 适温 + 湿度条件。"""
    if not p:
        return ""
    bits = []
    if p["incubation_days"]:
        bits.append(f"潜伏期 {p['incubation_days']} 天（侵染到显症）")
    if p["t_min"] is not None and p["t_max"] is not None:
        opt = f"，最适 {p['t_opt']:g}℃" if p["t_opt"] is not None else ""
        bits.append(f"适温 {p['t_min']:g}–{p['t_max']:g}℃{opt}")
    if p["rh_min"] is not None:
        wet = (f"，叶面湿润 ≥{p['wet_hours']:g} 小时" if p["wet_required"] and p["wet_hours"]
               else "")
        bits.append(f"相对湿度 ≥{p['rh_min']:g}%{wet}")
    return "；".join(bits)


def spread_of(record: dict, risk: dict | None) -> dict:
    """扩散可能性：以系统给出的未来风险等级为主，附环境适宜度/越线概率数值。"""
    risk = risk or {}
    state_only = (risk.get("level_basis") == "state_only"
                  or (risk.get("capture_lag_days") or 0) > 30)
    prob = record.get("risk_prob")
    if prob is None:
        prob = risk.get("risk_prob")
    band = record.get("risk_band_model") or risk.get("risk_band_model")
    if state_only:
        prob, band = None, None
    f_mean = _num(risk.get("f_mean"))
    level = risk.get("level") if not state_only else None
    if level in ("low", "medium", "high"):
        if f_mean is not None:
            return {"level": level, "value": f_mean, "basis": "环境适宜度"}
        if prob is not None and _num(prob) is not None:
            return {"level": level, "value": _num(prob), "basis": "30 天越线概率"}
        return {"level": level, "value": None, "basis": ""}
    if prob is not None:
        p = _num(prob)
        if p is None:
            return {"level": "unknown", "value": None, "basis": ""}
        lv = band if band in ("low", "medium", "high") else (
            "high" if p >= 0.6 else "medium" if p >= 0.3 else "low")
        return {"level": lv, "value": p, "basis": "30 天越线概率"}
    if f_mean is not None and risk.get("level_basis") == "state+env":
        try:
            hi = float(progression.validate()["env_f_high"])
        except Exception:  # noqa: BLE001
            hi = 0.7
        lv = "high" if f_mean >= hi else "medium" if f_mean >= hi - 0.2 else "low"
        return {"level": lv, "value": f_mean, "basis": "环境适宜度"}
    return {"level": "unknown", "value": None, "basis": ""}


def _split(text: str) -> list[str]:
    out = []
    for part in str(text or "").replace("；", "。").replace(";", "。").split("。"):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _advice(crop: str | None, class_code: str | None, level: str | None) -> list[str]:
    class_code = ALIAS.get(class_code or "", class_code)
    if not (class_code and level):
        return []
    try:
        from .schema import connect
        with connect() as c:
            row = c.execute("SELECT advice FROM disease_advice WHERE disease=? AND level=?",
                            (class_code, level)).fetchone()
        if not row:
            row = c.execute("SELECT advice FROM disease_advice WHERE disease=? ORDER BY "
                            "CASE level WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END LIMIT 1",
                            (class_code,)).fetchone()
        return _split(row["advice"]) if row else []
    except Exception:  # noqa: BLE001
        return []


def build(record: dict, risk: dict | None, kb_rows: list[dict] | None = None,
          brief: dict | None = None, llm_extra: dict | None = None) -> dict:
    """返回概览卡片与智能分析共用的结构化条目。

    llm_extra 只用于替换条目文案（care/control/watch），数值与阈值仍来自系统。
    """
    risk = risk or {}
    p = params_of(record.get("disease_class"))
    level = risk.get("level") or ""
    weather = risk.get("weather") or {}
    kb_rows = kb_rows or []
    preventive = " ".join(str(x.get("prevention") or "") for x in kb_rows)

    # ---- 养护：参数 + 栽培文本
    care: list[str] = []
    t_mean = _num(weather.get("t_mean"))
    wet_days = _num(weather.get("wet_days"))
    window = _num(weather.get("window_days"))
    if p and t_mean is not None:
        if p["t_max"] is not None and t_mean > p["t_max"]:
            care.append(f"当前窗口均温 {t_mean:g}℃ 高于发病适温上限 {p['t_max']:g}℃，保持冠层通风即可")
        elif p["t_min"] is not None and t_mean < p["t_min"]:
            care.append(f"当前窗口均温 {t_mean:g}℃ 低于发病适温下限 {p['t_min']:g}℃，注意保温排湿")
        elif p["t_opt"] is not None:
            care.append(f"当前窗口均温 {t_mean:g}℃ 处于发病适温区（最适 {p['t_opt']:g}℃），保持冠层通风")
    if p and p["rh_min"] is not None and window:
        wet_txt = f"{int(wet_days)}/{int(window)} 天" if wet_days is not None else "多日"
        if wet_days is not None and window and wet_days / max(window, 1) >= 0.6:
            care.append(f"湿润日 {wet_txt} 达侵染湿度（≥{p['rh_min']:g}%），开沟排水、避免串灌")
        else:
            care.append(f"保持冠层相对湿度低于 {p['rh_min']:g}%，雨后及时排湿")
    if p and p["wet_required"] and p["wet_hours"]:
        care.append(f"改早晚灌溉、停叶面喷淋，把叶面连续湿润压到 {p['wet_hours']:g} 小时以内")
    for part in _split(preventive):
        if any(w in part for w in _CARE_WORDS) and not any(w in part for w in _CONTROL_WORDS):
            care.append(part.replace("发病初期", "").strip() or part)
    care = list(dict.fromkeys(care))[:4]

    # ---- 早期干预：分级建议优先，其次通用建议表，最后才用预警 brief 的动作
    # 严重度分级里没有 severe 这一档：severe 必须按 high 取防治建议，否则会掉进
    # "补齐照片"兜底，出现"已越线要立即处理"却让用户重拍的自相矛盾。
    adv_level = "high" if level == "severe" else level
    control = _advice(record.get("crop"), record.get("disease_class"), adv_level)
    if not control and adv_level:
        control = _split(rules.advice_for(
            record.get("crop") or "", ALIAS.get(record.get("disease_class") or "",
                                                record.get("disease_class") or ""), adv_level))
    if not control and brief:
        control = [x for x in (brief.get("actions") or []) if x]
    if not control and (risk.get("crossed") or level == "severe"):
        # 已越线/高风险但知识库缺条目：给可执行的通用防治，绝不退回"补数据"
        control = ["清除病叶并带出田外销毁，减少再侵染源",
                   "按登记药剂防治，先小面积试喷，3 天后复查"]
    if not control:
        # 无等级时不能把不确定说成轻微
        control = ["补齐近期清晰照片与拍摄地点", "数据补齐后重新识别再决定处理"]
    control = list(dict.fromkeys([x for x in control if x]))[:5]

    # ---- 持续观察：复查日 + 阈值节点 + 固定观察项
    watch: list[str] = []
    due, days = record.get("review_due"), record.get("review_days")
    if due:
        watch.append(f"{due} 复查" + (f"（第 {int(days)} 天）" if days else ""))
    if risk.get("crossed") and risk.get("day"):
        watch.append(f"第 {risk['day']} 天为阈值节点，前一天加做一次田间复核")
    watch.append("同部位复拍，记录病斑数量与面积占比变化")
    watch.append("查看新叶、叶鞘是否出现新病斑，记录扩展方向")
    if record.get("state_band") in ("mild", "moderate"):
        watch.append("病斑连片或单株显症加重时，提前复查")
    watch = list(dict.fromkeys(watch))[:4]

    # LLM 只替换文案条目；数量、字段与数值仍由系统给出。
    # 过闸失败（少于 2 条可执行动作）就整段保留模板，避免免责话术上屏。
    ex = llm_extra or {}
    llm_care = _ok_items(ex.get("care"), 4)
    llm_control = _ok_items(ex.get("control"), 5)
    llm_watch = _ok_items(ex.get("watch"), 4)
    if len(llm_care) >= 2:
        care = llm_care
    if len(llm_control) >= 2:
        control = llm_control
    if len(llm_watch) >= 2:
        # 与干预条目重复的观察项去掉，避免同一句话出现两次
        dedup = [x for x in llm_watch if x not in llm_control and x not in llm_care]
        watch = dedup if len(dedup) >= 2 else llm_watch

    return {
        "cycle": {"text": cycle_text(p), "incubation_days": (p or {}).get("incubation_days"),
                  "t_min": (p or {}).get("t_min"), "t_opt": (p or {}).get("t_opt"),
                  "t_max": (p or {}).get("t_max"), "rh_min": (p or {}).get("rh_min"),
                  "wet_hours": (p or {}).get("wet_hours"),
                  "source": (p or {}).get("source") or ""},
        "spread": spread_of(record, risk),
        "care": care,
        "control": control,
        "watch": watch,
        "threshold": {
            "theta": risk.get("theta"), "s0": risk.get("s0"),
            "crossed": risk.get("crossed"), "day": risk.get("day"),
            "horizon": risk.get("projection_horizon_days") or (
                max(0, len(risk.get("s_curve") or []) - 1) if risk.get("s_curve") else None),
            "start": risk.get("projection_start"),
        },
    }


def cycle(class_name: str | None) -> dict:
    """概览卡片用的精简发病周期。"""
    p = params_of(class_name)
    return {"text": cycle_text(p), "incubation_days": (p or {}).get("incubation_days"),
            "source": (p or {}).get("source") or ""}
