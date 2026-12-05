# -*- coding: utf-8 -*-
"""诊断链路到预测结果的适配层（§3 第 3–5 步、§7）。

职责：把"当前状态 + 气象"翻成 v10 特征 → 调 risk_model 拿四概率 → forecast_warning.decide
出五项，并按 feature_importance × |当前值 − 训练中位数| 算 Top-3 驱动因子。

失败语义（§6.2 / §7）：集群与本地模型都不可用时返回 fallback_rules=True 的规则结果，
绝不把规则分数伪装成模型概率。
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd

from . import crops as crop_registry
from . import forecast_warning, risk_features_v10, risk_model
from . import advice_engine, cold_start, forecast_sim as fs, theta_source

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data_v9" / "labels"
WEATHER_DIR = ROOT / "data_v9" / "weather"
PARAMS_V2 = ROOT / "data_v10" / "params" / "disease_params_v2.csv"
THETA_V2 = ROOT / "data_v10" / "params" / "theta_by_class_v2.csv"
IMPORTANCE = ROOT / "models_v10" / "forecast" / "feature_importance.json"
SCHEMA = ROOT / "data_v10" / "forecast" / "features_schema.json"

_CACHE: dict = {}


def _consts() -> tuple[dict, dict, set]:
    if "const" not in _CACHE:
        # 先读 v9（24 类）再用 v10（63 类）覆盖：v10 有的类必须用 v10，v9 只作缺行回退
        const: dict = {}
        for src in (DATA / "disease_params.csv", PARAMS_V2):
            try:
                params = pd.read_csv(src)
            except Exception:      # noqa: BLE001  缺一份也不影响另一份
                continue
            for _, r in params.iterrows():
                const[str(r["class"])] = {
                    "t_min": float(r["t_min"]), "t_opt": float(r["t_opt"]),
                    "t_max": float(r["t_max"]), "rh_min": float(r["rh_min"]),
                    "incubation_days": float(r["incubation_days"]),
                }
        cal = pd.read_csv(DATA / "crop_calendar.csv")
        windows: dict = {}
        for r in cal.itertuples(index=False):
            windows.setdefault((str(r.crop), str(r.country)), []).append(
                (str(r.window_type).split("_")[0], int(r.start_mmdd), int(r.end_mmdd)))
        stages = {s for ws in windows.values() for s, _, _ in ws}
        _CACHE["const"] = (const, windows, stages)
    return _CACHE["const"]


def _importance(h: int = 14) -> dict:
    key = f"imp_{h}"
    if key not in _CACHE:
        try:
            _CACHE[key] = json.loads(IMPORTANCE.read_text(encoding="utf-8")).get(f"h{h}", {})
        except Exception:      # noqa: BLE001 模型未导出重要性时 drivers 为空，不编造
            _CACHE[key] = {}
    return _CACHE[key]


def _theta_table(path: Path) -> dict:
    try:
        df = pd.read_csv(path).set_index("class")
    except Exception:      # noqa: BLE001  缺表就空表，由调用方回退
        return {}
    return {str(k): float(v) for k, v in df["theta"].items()}


def theta_of_v2(disease: str) -> float | None:
    """v10 的 63 类 θ（唯一正式来源）。"""
    if "theta_v2" not in _CACHE:
        _CACHE["theta_v2"] = _theta_table(THETA_V2)
    return _CACHE["theta_v2"].get(disease)


def theta_of_v9(disease: str) -> float | None:
    """v9 的 24 类 θ（只作 v10 缺行时的旧类回退）。"""
    if "theta_v9" not in _CACHE:
        _CACHE["theta_v9"] = _theta_table(DATA / "theta_by_class.csv")
    return _CACHE["theta_v9"].get(disease)


def theta_of(disease: str) -> float | None:
    """θ 优先级：v10 的 63 类 → v9 的 24 类（v10 有的类必须用 v10）。"""
    return theta_of_v2(disease) if theta_of_v2(disease) is not None else theta_of_v9(disease)


def _medians() -> dict:
    if "med" not in _CACHE:
        try:
            _CACHE["med"] = json.loads(SCHEMA.read_text(encoding="utf-8")).get("median", {})
        except Exception:      # noqa: BLE001
            _CACHE["med"] = {}
    return _CACHE["med"]


def drivers_of(feats: dict, top: int = 3) -> list[dict]:
    """驱动因子：重要性 × 当前值相对训练中位数的偏离量，取前三。"""
    imp, med = _importance(), _medians()
    scored = []
    for name, w in imp.items():
        v = feats.get(name)
        if v is None:
            continue
        dev = abs(float(v) - float(med.get(name, 0.0)))
        scored.append({"name": name, "value": round(float(v), 4),
                       "contribution": round(float(w) * dev, 6)})
    scored.sort(key=lambda d: -d["contribution"])
    return scored[:top]


def is_model_failure(reason: str | None) -> bool:
    """这次兜底是不是"学习模型不可用"（只有这种才降到机理冷启动）。"""
    r = str(reason or "")
    return r.startswith(("forecast_unavailable", "features_failed"))


def _err_of(reason: str) -> str:
    """失败原因 → 对外错误码（口径见设计 §5.8，不许一律 NO_P_STAR）。"""
    r = str(reason or "")
    if r.startswith("no_weather"):
        return "NO_WEATHER"
    if r.startswith("no_params"):
        return "NO_THETA"
    if r.startswith(("forecast_unavailable", "features_failed", "crop_not_registered")):
        return "NO_MODEL"
    return "NO_P_STAR"


def _rule_fallback(reason: str, theta: float | None, s0: float | None) -> dict:
    """规则兜底：不给等级（单轴：没有 p_star 就没有判定），只说明为什么没算出来。"""
    ratio = (float(s0) / float(theta)) if (s0 is not None and theta) else 0.0
    return {
        "axis_version": forecast_warning.AXIS_VERSION, "error_code": _err_of(reason),
        "risk_index": None, "level": None, "p_star": None, "p_star_horizon": None,
        "lead_days": None, "spray_window": None,
        "curve": [], "drivers": [], "uncertain": True,
        "fallback": True, "fallback_rules": True, "reason": reason,
        "model_version": None, "model_basis": None,
        "axis_basis": {"p_star": None, "ratio": round(ratio, 4), "lead_days": None},
        "note": "预测服务不可用，本次不作风险判定",
    }


def forecast_for(*, s0: float, theta: float | None, disease: str, crop: str,
                 country: str, stage: str, weather_days: list[dict],
                 today: date | None = None, uncertain: bool = False,
                 sat_lags: tuple = (None, None, None),
                 lad: float | None = None, confidence: float | None = None) -> dict:
    """返回 §1.2 的五项 + uncertain + model_version（+ fallback 标记）。

    lad / confidence 来自识别侧（叶龄/严重度置信度），只做透传与标注，不作特征。
    """
    if s0 is None:
        return _rule_fallback("no_params", theta, s0)
    # 拒识/低置信时 progression 不给 theta，这里按病种表补上，保证 §14.4 的"降级"能落地
    theta = theta or theta_of(disease)
    if not theta:
        return _rule_fallback("no_params", theta, s0)
    # §3.0：服务侧解析国家级阈值规则。注意——特征里的 theta 必须保持训练口径（class_p75），
    # 否则 s_over_theta 会落到训练分布外；国家级阈值只在决策层（越线/适期）生效。
    ts = theta_source.resolve(country, crop, disease, float(theta), stage=stage)
    theta_dec = ts["theta"] if ts["theta_applied"] else float(theta)
    # §14.3：作物必须来自注册表，未注册直接当作参数缺失（不猜）
    try:
        spec = crop_registry.get(crop)
    except KeyError:
        return _rule_fallback(f"crop_not_registered:{crop}", theta, s0)
    const, windows, stages = _consts()
    try:
        feats = risk_features_v10.build_live_row(
            s0=s0, theta=theta, disease=disease, crop=crop, country=country,
            stage=stage, weather_days=weather_days, disease_const=const,
            cal_windows=windows, stages_all=stages, today=today, sat_lags=sat_lags)
    except Exception as exc:      # noqa: BLE001
        return _rule_fallback(f"features_failed:{type(exc).__name__}", theta, s0)

    try:
        probs = risk_model.predict_probs(feats)
    except risk_model.ForecastUnavailable as exc:
        return _rule_fallback(f"forecast_unavailable:{exc}", theta, s0)

    probs4 = {k: probs[k] for k in ("p3", "p7", "p14", "p30")}
    # 单轴 v2：四个累计概率原样交给 decide，由它单调化并以 p30 定风险、cross_day 定时间
    out = forecast_warning.decide(
        probs4, s0=s0, theta=theta_dec, today=today,
        drivers=drivers_of(feats), uncertain=uncertain)
    out.update({
        "fallback": probs["fallback"],
        "fallback_rules": False,
        "source": probs["source"], "reason": probs.get("reason"),
        "model_version": probs.get("model_version"),
        "model_basis": "learned",
        "probabilities": probs4,
        "default_horizon": spec["default_horizon"],
    })
    # §6 决策层：建议由预测驱动，每条带 trigger；lad/confidence 只透传标注
    out["lad"] = lad
    out["confidence"] = confidence
    out["path"] = "learned_warm"
    out["forecast_source"] = probs.get("forecast_source") or "learned_warm"
    out.update({k: ts[k] for k in ("theta_source", "country_rule", "theta_applied",
                                   "theta_country", "theta_country_metric",
                                   "theta_rule_ref", "theta_rule_version", "theta_note")})
    out["theta_used"] = float(theta)
    out["theta_decision"] = theta_dec
    # case 契约需要留档的 48 维特征（与训练一致：不含 fc_* 预报窗口）
    out["features"] = {k: (None if v is None else float(v))
                       for k, v in feats.items() if not k.startswith("fc_")}
    out["endpoint"] = probs.get("endpoint")
    out["advice"] = advice_engine.recommend(
        {"p_star": out.get("p_star"), "timing": out.get("timing"),
         "lead_days": out.get("lead_days"), "spray_window": out.get("spray_window"),
         "ratio": (float(s0) / float(theta_dec)) if theta_dec else None,
         "uncertain": out.get("uncertain")},
        {"disease": disease, "crop": crop, "theta": theta_dec, "s0": s0, "stage": stage})
    return out


def _param_row(disease: str) -> dict | None:
    """v2 参数表里的病种行（含 K / β / θ 的生成器口径）。"""
    key = f"p2::{disease}"
    if key not in _CACHE:
        try:
            p = pd.read_csv(PARAMS_V2).set_index("class")
            th = pd.read_csv(THETA_V2).set_index("class")
            if disease in p.index and disease in th.index:
                r = p.loc[disease]
                _CACHE[key] = {
                    "t_min": float(r["t_min"]), "t_opt": float(r["t_opt"]),
                    "t_max": float(r["t_max"]), "rh_min": float(r["rh_min"]),
                    "wet_required": bool(r["wet_required"]),
                    "r_d": float(r["r_d"]), "incubation_days": int(r["incubation_days"]),
                    "beta": float(r["beta"]),
                    "theta": float(th.loc[disease, "theta"]),
                    "K": float(th.loc[disease, "K"]),
                }
            else:
                _CACHE[key] = None
        except Exception:      # noqa: BLE001
            _CACHE[key] = None
    return _CACHE[key]


def cold_forecast_for(*, s0: float, theta: float | None, disease: str, crop: str,
                      country: str, stage: str, weather_days: list[dict],
                      today: date | None = None, n_samples: int = 200,
                      image_id: str | None = None,
                      lad: float | None = None,
                      confidence: float | None = None) -> dict:
    """§14.3 机理冷启动：观测不足 2 次时用生成器 + 蒙特卡洛，不训第二个模型。

    输出与学习路径同一套五项，另加 path="mechanistic_cold" 与区间曲线。
    """
    params = _param_row(disease)
    if not params:
        out = _rule_fallback("no_params", theta, s0)
        out.update({"path": "mechanistic_cold", "forecast_source": "mechanistic_cold"})
        return out
    theta = float(theta or params["theta"])
    # §3.0：冷启动同样解析国家级规则，但生成器里 theta 同时定 β 与越线判据，必须保持训练口径；
    # 国家级阈值只作为指标随结果返回（applied=False），不参与机理推演
    ts = theta_source.resolve(country, crop, disease, theta, stage=stage)
    theta_dec = theta
    from . import weather_now

    rows = []
    for d in weather_days or []:
        if not d.get("date"):
            continue
        day = dict(d)
        day["wet_day"] = weather_now.wet_day(d)
        rows.append(day)
    if not rows:
        out = _rule_fallback("no_weather", theta, s0)
        out.update({"path": "mechanistic_cold", "forecast_source": "mechanistic_cold"})
        return out
    w = pd.DataFrame(rows)
    w["date"] = pd.to_datetime(w["date"])
    w = w.drop_duplicates("date").set_index("date").sort_index()
    for c in ("t2m", "rh2m", "rain"):
        if c not in w:
            w[c] = float("nan")
    param = fs.DiseaseParam(**{k: params[k] for k in
                               ("t_min", "t_opt", "t_max", "rh_min",
                                "wet_required", "r_d", "incubation_days")})
    f = fs.f_vector(w, param)
    cold = cold_start.mechanistic_forecast(
        image_id=image_id or f"cold|{disease}", s0=float(s0), theta=theta,
        k=params["K"], r_d=params["r_d"],
        incubation_days=params["incubation_days"], beta=params["beta"],
        f=f, t0_pos=len(f) - 1, n_samples=n_samples)
    cold_p = {f"p{h}": cold[f"p{h}"] for h in (3, 7, 14, 30)}
    # 机理推演是"给定天气与参数的确定性情景"，不是低置信模型输出：
    # 传 uncertain=False，避免整条链路把它误判成"数据不足、无法判断"。
    out = forecast_warning.decide(
        cold_p, s0=float(s0), theta=theta, today=today,
        drivers=[{"name": "mechanistic", "value": round(cold["p14"], 4),
                  "contribution": None}], uncertain=False)
    out.update({
        "path": cold["path"], "forecast_source": "mechanistic_cold",
        # 曲线与学习路径同口径：逐日越线概率 [{day,prob}]；严重度中位线单独放 s_curve 供审计
        "curve": [{"day": i, "prob": v} for i, v in enumerate(cold["curve_prob"])],
        "curve_p10": cold["curve_prob_p10"], "curve_p90": cold["curve_prob_p90"],
        "s_curve": cold["curve"], "n_samples": cold["n_samples"],
        "probabilities": cold_p,
        "fallback": False, "fallback_rules": False,
        "source": "mechanistic", "model_version": f"sim::{fs.GEN_VERSION}",
        "note": cold["note"], "model_basis": "mechanistic",
    })
    out["lad"] = lad
    out["confidence"] = confidence
    out.update({k: ts[k] for k in ("theta_source", "country_rule", "theta_applied",
                                   "theta_country", "theta_country_metric",
                                   "theta_rule_ref", "theta_rule_version", "theta_note")})
    out["theta_used"] = theta
    out["advice"] = advice_engine.recommend(
        {"p_star": out.get("p_star"), "timing": out.get("timing"),
         "lead_days": out.get("lead_days"), "spray_window": out.get("spray_window"),
         "ratio": (float(s0) / float(theta)) if theta else None,
         "uncertain": True},
        {"disease": disease, "crop": crop, "theta": theta, "s0": s0, "stage": stage})
    # 留档用：与学习路径同一套 48 维特征（冷启动不拿它打分，只用于审计与复现）
    try:
        const, windows, stages = _consts()
        feats = risk_features_v10.build_live_row(
            s0=float(s0), theta=theta, disease=disease, crop=crop, country=country,
            stage=stage, weather_days=weather_days, disease_const=const,
            cal_windows=windows, stages_all=stages, today=today,
            sat_lags=(None, None, None))
        out["features"] = {k: (None if v is None else float(v))
                           for k, v in feats.items() if not k.startswith("fc_")}
    except Exception:      # noqa: BLE001  特征留档失败不影响冷启动结论
        out["features"] = {}
    return out
