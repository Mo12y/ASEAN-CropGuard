# -*- coding: utf-8 -*-
"""§4.1 标签生成器 v4 的流行病学内核（唯一实现）。

职责：给定一个病种 × 站点的逐日气象，推进
    s(t+1) = s(t) + r_d·s(t)·(1 − s(t)/K)·f(W_{t−incubation}) · dt + ε
并输出逐日样本行。Spark 作业（scripts/v10/s10_generate.py）与本机调试都调用这里，
不允许在作业脚本里另写一份推进公式。

四条硬规则（FORECAST_IMPL_PLAN §4.1）：
1. K / r_d / p_event / w_f_mean / inoculum / management / seed 只进入生成过程，
   输出列固定为 OUTPUT_COLS，特征阶段拿不到它们。
2. 事件标签由 time_to_event 派生：event_h = 1 ⇔ tte ≤ h。
3. 参数出处：r_d / incubation_days / t_min / t_opt / t_max / rh_min / wet_required
   来自 data_v9/labels/disease_params.csv；K 与 θ 来自 theta_by_class.csv；
   σ、inoculum、management 无表可依，出处写入 generator_notes.md。
4. 随机数种子由 (seed, class, site) 派生，与分区数无关，重复生成结果一致。
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass

import numpy as np
import pandas as pd

GEN_VERSION = "sim_v4"
HORIZONS = (3, 7, 14, 30)
EPISODE_DAYS = 90
LABEL_TAIL_DAYS = 30
EPISODES_PER_PAIR = 10
# 生成期中允许的最早/最晚日期（与 v9 标签口径一致）
MIN_DATE = pd.Timestamp("2013-01-01")
MAX_DATE = pd.Timestamp("2025-11-30")

OUTPUT_COLS = [
    "object_id", "t", "s_t", "theta", "crop", "disease", "country",
    "w_t2m", "w_rh2m", "w_rain", "stage",
    "event_3", "event_7", "event_14", "event_30",
    "time_to_event", "censor", "seed", "generator_version",
]
# 规则 1：任何情况下不许出现在输出里的生成器内部量
FORBIDDEN = frozenset({"K", "r_d", "p_event", "w_f_mean", "inoculum",
                       "management", "eps", "sigma", "rd_eff",
                       "beta", "beta_d", "initial_infection"})
# §14.1 初侵染项：令 f=1、s=0 时，s 在 T_primary 天内达到 0.25θ
INITIAL_INFECTION_FRACTION = 0.25


@dataclass(frozen=True)
class DiseaseParam:
    """病种参数的只读视图，字段名与 disease_params.csv 一致。"""
    t_min: float
    t_opt: float
    t_max: float
    rh_min: float
    wet_required: bool
    r_d: float
    incubation_days: int
    # §14.1 初侵染率（/天）；缺省按 theta 与 incubation_days 推
    beta: float | None = None


def t_primary_days(incubation_days: int) -> int:
    """初侵染标定窗口 T_primary（天）：潜伏期分档 7 / 10 / 14。"""
    if incubation_days <= 5:
        return 7
    if incubation_days <= 8:
        return 10
    return 14


def beta_of(theta: float, incubation_days: int) -> float:
    """β = 0.25θ / T_primary；数量级与 §14.1 的检查一致。"""
    return INITIAL_INFECTION_FRACTION * float(theta) / t_primary_days(incubation_days)



def f_vector(w: pd.DataFrame, p: DiseaseParam) -> np.ndarray:
    """逐日适宜度；与 cropguard/early2/progression.f_day 同定义（测试对拍保证）。"""
    t = pd.to_numeric(w["t2m"], errors="coerce").to_numpy(dtype=float)
    rh = pd.to_numeric(w["rh2m"], errors="coerce").to_numpy(dtype=float)
    rain = pd.to_numeric(w["rain"], errors="coerce").to_numpy(dtype=float)
    if "wet_day" in w:
        wet = pd.array(w["wet_day"], dtype="boolean").fillna(False).to_numpy(dtype=bool)
    else:
        # 与 weather_now.wet_day 同义：日降水达到 1 mm 记为湿润日
        wet = np.nan_to_num(rain, nan=0.0) >= 1.0
    ft = np.where(t <= p.t_min, 0.0, np.where(
        t >= p.t_max, 0.0, np.where(
            t <= p.t_opt, (t - p.t_min) / max(p.t_opt - p.t_min, 1e-6),
            (p.t_max - t) / max(p.t_max - p.t_opt, 1e-6))))
    ft = np.clip(np.nan_to_num(ft, nan=0.0), 0.0, 1.0)
    frh = np.clip(np.nan_to_num(rh / max(p.rh_min, 1e-6), nan=0.0), 0.0, 1.0)
    fwet = np.ones_like(ft) if not p.wet_required else wet.astype(float)
    frain = np.clip(np.nan_to_num(rain / 10.0, nan=0.0), 0.0, 1.0)
    return np.clip((ft + frh + fwet + frain) / 4.0, 0.0, 1.0)


def sigma_of(k: float) -> float:
    """ε ~ N(0, (0.01·K)^2)。出处见 generator_notes.md §3。"""
    return 0.01 * float(k)


def _in_window(md: int, start: int, end: int) -> bool:
    return start <= md <= end if start <= end else (md >= start or md <= end)


def stage_series(dates: pd.DatetimeIndex,
                 windows: list[tuple[str, int, int]]) -> np.ndarray:
    """逐日物候阶段；窗口都未覆盖则 off_season。窗口顺序与 crop_calendar 一致。"""
    md = dates.month * 100 + dates.day
    out = np.full(len(dates), "off_season", dtype=object)
    for name, s, e in windows:
        mask = np.array([_in_window(int(x), s, e) for x in md])
        todo = mask & (out == "off_season")
        out[todo] = name
    return out


def _episode_starts(dates: pd.DatetimeIndex, stage: np.ndarray,
                    episode_days: int, tail: int) -> np.ndarray:
    """可作起点、且其后 episode+tail 天都还有气象与物候归属的日索引。"""
    need = episode_days + tail
    usable = len(dates) - need - 1
    if usable <= 0:
        return np.empty(0, dtype=int)
    in_season = stage[:usable] != "off_season"
    return np.flatnonzero(in_season)


def generate_pair(disease: str, crop: str, site: str, country: str,
                  weather: pd.DataFrame, p: DiseaseParam, theta: float, k: float,
                  windows: list[tuple[str, int, int]], s0_pool: np.ndarray,
                  seed: int, episodes: int = EPISODES_PER_PAIR) -> pd.DataFrame:
    """单个 病种×站点 的逐日样本。

    weather 需按 date 升序、索引为 date，含 t2m/rh2m/rain/wet_day。
    返回列固定为 OUTPUT_COLS（空表也带列）。
    """
    if len(weather) <= EPISODE_DAYS + LABEL_TAIL_DAYS + 1 or len(s0_pool) < 10:
        return pd.DataFrame(columns=OUTPUT_COLS)
    # 集群读 parquet 时 date 可能是 date32（object 索引），统一成 DatetimeIndex
    if not isinstance(weather.index, pd.DatetimeIndex):
        weather = weather.copy()
        weather.index = pd.DatetimeIndex(pd.to_datetime(weather.index))

    pair_seed = zlib.crc32(f"{disease}|{site}|{seed}".encode()) & 0xFFFFFFFF
    rng = np.random.default_rng(pair_seed)

    f = f_vector(weather, p)
    stages = stage_series(weather.index, windows)
    starts = _episode_starts(weather.index, stages, EPISODE_DAYS, LABEL_TAIL_DAYS)
    if len(starts) == 0:
        return pd.DataFrame(columns=OUTPUT_COLS)
    picks = rng.choice(starts, size=min(episodes, len(starts)), replace=False)

    t_arr = pd.to_numeric(weather["t2m"], errors="coerce").to_numpy(dtype=float)
    rh_arr = pd.to_numeric(weather["rh2m"], errors="coerce").to_numpy(dtype=float)
    rain_arr = np.nan_to_num(
        pd.to_numeric(weather["rain"], errors="coerce").to_numpy(dtype=float), nan=0.0)
    sigma = sigma_of(k)
    incub = max(int(p.incubation_days), 0)
    rows: list[dict] = []

    for st in np.sort(picks):
        st = int(st)
        # 潜变量：只影响生成，不进特征
        inoculum = float(rng.lognormal(mean=0.0, sigma=0.25))
        management = float(rng.beta(2.0, 2.0))
        rd = p.r_d * inoculum * (1.0 - 0.5 * management)
        s0 = float(np.clip(rng.choice(s0_pool), 0.01 * theta, 0.85 * theta))

        span = EPISODE_DAYS + LABEL_TAIL_DAYS
        # 潜育期：症状跟随 incubation_days 之前的适宜度（延迟队列）
        src = np.arange(st - incub, st - incub + span)
        f_eff = np.where(src >= 0, f[np.clip(src, 0, len(f) - 1)], 0.0) if incub else f[st:st + span]
        f_eff = np.asarray(f_eff, dtype=float)

        s = s0
        curve = np.empty(span + 1)
        curve[0] = s
        for i, fv in enumerate(f_eff):
            s = s + rd * fv * s * (1.0 - s / max(k, 1e-6)) + rng.normal(0.0, sigma)
            s = float(np.clip(s, 0.0, 0.999))
            curve[i + 1] = s

        # 首次越过 θ 的日偏移（相对起点）；episode 内未越过则继续在 tail 里找
        over = np.flatnonzero(curve[1:] >= theta)
        tte_all = int(over[0]) + 1 if len(over) else None
        object_id = f"{disease}|{site}|{weather.index[st].date().isoformat()}"

        for d in range(EPISODE_DAYS):
            s_t = float(curve[d])
            if s_t >= theta:
                # 规则 5（与观测口径一致）：起点已越线的行不算预测起点
                continue
            tte = None if tte_all is None or tte_all < d + 1 else tte_all - d
            row = {
                "object_id": object_id,
                "t": weather.index[st + d].date().isoformat(),
                "s_t": round(s_t, 6),
                "theta": round(float(theta), 6),
                "crop": crop,
                "disease": disease,
                "country": country,
                "w_t2m": None if not np.isfinite(t_arr[st + d]) else round(float(t_arr[st + d]), 4),
                "w_rh2m": None if not np.isfinite(rh_arr[st + d]) else round(float(rh_arr[st + d]), 4),
                "w_rain": round(float(rain_arr[st + d]), 4),
                "stage": str(stages[st + d]),
                "time_to_event": tte,
                "censor": int(tte is None),
                "seed": seed,
                "generator_version": GEN_VERSION,
            }
            for h in HORIZONS:
                row[f"event_{h}"] = int(tte is not None and tte <= h)
            rows.append(row)

    if not rows:
        return pd.DataFrame(columns=OUTPUT_COLS)
    out = pd.DataFrame(rows)[OUTPUT_COLS]
    # 可空整型：null 表示 30 天内未越线（右删失），不能变成 0
    out["time_to_event"] = pd.array(out["time_to_event"], dtype="Int64")
    return out


def assert_no_forbidden(df: pd.DataFrame) -> None:
    bad = FORBIDDEN & set(df.columns)
    if bad:
        raise AssertionError(f"生成器内部量泄漏进输出：{sorted(bad)}")


# ---------------------------------------------------------------------------
# §14.2 逐图条件化：从该图自己的 s0 出发，用站点真实日气象推 days 天
# ---------------------------------------------------------------------------
def image_seed(image_id: str) -> int:
    """确定性种子：只由 image_id 决定，重复生成逐元素相等。"""
    return zlib.crc32(str(image_id).encode("utf-8")) & 0xFFFFFFFF


def simulate_image_curve(*, image_id: str, s0: float, theta: float, k: float,
                         r_d: float, incubation_days: int, beta: float,
                         f: np.ndarray, t0_pos: int,
                         days: int = LABEL_TAIL_DAYS,
                         seed: int | None = None) -> tuple[np.ndarray, dict]:
    """单图 0..days 天的严重度轨迹。

    f 是该站点逐日适宜度（f_vector 的结果），t0_pos 是 t0 在 f 里的位置。
    第 d 天用 f[t0_pos + d - 1 - incubation_days]（潜育期延迟队列），越界取 0。
    seed 缺省由 image_id 派生（确定性）；冷启动蒙特卡洛显式传不同 seed。
    """
    n = len(f)
    sigma = sigma_of(k)
    seed = image_seed(image_id) if seed is None else int(seed)
    rng = np.random.default_rng(seed)
    curve = np.empty(days + 1, dtype=float)
    curve[0] = float(s0)
    gap = 0
    inc = max(int(incubation_days), 0)
    # 上界：正常为 0.999K；起点已高于上界的行（s0 > K，start_above_theta）按 s0 放行，
    # 否则第 0 天等于 s0 与 0 ≤ s < 0.999K 无法同时成立
    upper = max(0.999 * float(k), float(s0))
    for d in range(1, days + 1):
        src = t0_pos + d - 1 - inc
        if 0 <= src < n:
            fv = float(f[src])
        else:
            fv = 0.0
            gap += 1
        prev = curve[d - 1]
        cap = 1.0 - prev / max(k, 1e-6)
        s = (prev + r_d * fv * prev * cap + beta * fv * cap
             + rng.normal(0.0, sigma))
        curve[d] = float(np.clip(s, 0.0, upper))
    meta = {"beta": float(beta), "sigma": float(sigma), "seed": seed,
            "weather_gap_days": gap}
    return curve, meta


def labels_from_curve(curve: np.ndarray, theta: float,
                      horizons: tuple[int, ...] = HORIZONS) -> dict:
    """event_h = 1 ⇔ [1..h] 内首次 ≥ θ；30 天未越线记 censor=1。"""
    over = np.flatnonzero(curve[1:] >= theta)
    tte = int(over[0]) + 1 if len(over) else None
    out = {f"event_{h}": int(tte is not None and tte <= h) for h in horizons}
    out["time_to_event"] = tte
    out["censor"] = int(tte is None)
    return out


def assert_curve(curve: np.ndarray, s0: float, k: float) -> None:
    """§14.2 断言：首行等于 s0、无 NaN、0 ≤ s ≤ max(0.999K, s0)。

    上界对起点已越界的行（s0 > K）放宽到 s0，否则"首行等于 s0"与上界自相矛盾。
    """
    if abs(float(curve[0]) - float(s0)) >= 1e-9:
        raise AssertionError(f"轨迹首行 {curve[0]} != s0 {s0}")
    if not np.isfinite(curve).all():
        raise AssertionError("轨迹含 NaN/Inf")
    upper = max(0.999 * float(k), float(s0))
    if curve.min() < 0.0 or curve.max() > upper + 1e-12:
        raise AssertionError(f"轨迹越界：[{curve.min()}, {curve.max()}] 上界 {upper}")


def assert_label_consistency(df: pd.DataFrame) -> None:
    """规则 2：event_h 必须由 time_to_event 派生，不允许独立赋值。"""
    tte = df["time_to_event"]
    for h in HORIZONS:
        expect = (tte.notna() & (tte <= h)).astype(int)
        if not (expect.values == df[f"event_{h}"].values).all():
            raise AssertionError(f"event_{h} 与 time_to_event 不一致")
