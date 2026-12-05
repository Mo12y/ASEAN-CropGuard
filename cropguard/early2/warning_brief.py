# -*- coding: utf-8 -*-
"""Deterministic base-warning brief.

No LLM, no new evidence. It only turns the existing risk fields into
a user-facing answer: what may happen, why, what to do now, when to review.
"""
from __future__ import annotations


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _reason(risk):
    return {
        'no_s0': '该作物暂无严重度模型',
        'no_params': '缺少该病种的环境参数',
        'no_threshold': '该病种缺少关注阈值',
        'unknown_class': '该病种暂不支持未来推演',
        'weather_unavailable': '天气数据不可用',
        'stale_weather': '天气数据与拍摄日期不匹配',
        'historical_capture': '照片拍摄日期较早，不能套用当前天气',
        'image_quality': '图片分辨率不足',
    }.get((risk or {}).get('reason'), (risk or {}).get('reason') or '依据不足')


def _state(record, risk):
    cls = record.get('disease_class') or ''
    if (record.get('triage') or '') == 'reject':
        return 'S0'
    if record.get('state_band') == 'healthy' or '_healthy' in cls:
        return 'S1'
    if not risk or not risk.get('ok'):
        return 'S6'
    s0, th = _num(risk.get('s0')), _num(risk.get('theta'))
    if s0 is not None and th is not None and s0 >= th - 1e-9:
        return 'S2'
    if risk.get('level_basis') == 'state_only' or not risk.get('s_curve'):
        return 'S5'
    if risk.get('crossed') is True:
        return 'S3'
    if risk.get('crossed') is False:
        return 'S4'
    return 'S7'


def _headline(state, risk):
    day = risk.get('day')
    if state == 'S0':
        return '识别结果不可信，先重新拍摄'
    if state == 'S1':
        return '未检出目标病害'
    if state == 'S2':
        return '当前已达到关注阈值'
    if state == 'S3':
        return f'预计第 {day} 天接近关注阈值' if day else '预计未来接近关注阈值'
    if state == 'S4':
        return '未来窗口内未预测越线'
    if state == 'S5':
        return '只能判断当前状态，未来暂不可推演'
    if state == 'S7':
        return '推演结果不完整'
    return '数据不足，暂无法判断未来'


def _why(record, risk, state):
    risk = risk or {}
    s0, th = _num(risk.get('s0')), _num(risk.get('theta'))
    if state in ('S0', 'S1'):
        return '本次图片未形成可用的病害风险结论。'
    if state == 'S6':
        return f"本次无法判断未来：{_reason(risk)}。"
    bits = []
    if s0 is not None:
        bits.append(f'当前严重度 {s0:.2f}')
    if th is not None:
        bits.append(f'关注阈值 {th:.2f}')
    if state == 'S2':
        bits.append('当前值已达到阈值')
    elif state == 'S3':
        bits.append('按现有条件推演，未来可能越线')
    elif state == 'S4':
        bits.append('完整窗口内未出现越线')
    elif state == 'S5':
        bits.append('缺少可用气象序列，只保留当前状态')
    if risk.get('capture_lag_days') and risk.get('capture_lag_days') > 30:
        bits.append(f"照片比当前早 {int(risk['capture_lag_days'])} 天")
    return '；'.join(bits) + '。' if bits else f'本次无法判断未来：{_reason(risk)}。'


def _actions(state):
    return {
        'S0': ['重新拍摄清晰、正面的叶片照片', '避免逆光、模糊或距离过远', '重新识别后再判断'],
        'S1': ['按常规巡田节奏观察', '发现新症状时再拍近照'],
        'S2': ['复核病斑是否向周围叶鞘或植株扩展', '拍同部位照片，记录病斑数量和面积', '联系当地植保人员确认是否需要处理'],
        'S3': ['在预计越线日前安排一次田间复核', '重点观察新病斑和扩展方向', '按复查日期重拍同部位照片'],
        'S4': ['按建议复查日期观察，不因未越线放松', '重点看新病斑、扩展速度和植株长势', '发现明显变化时提前复查'],
        'S5': ['补拍近期、清晰、同部位照片', '补充拍摄日期、地点和天气信息', '数据补齐前只按当前状态处理'],
        'S6': ['先补数据：近期照片、日期和地点', '不要把无法判断当成低风险', '数据补齐后重新识别'],
        'S7': ['重新计算或补拍后再判断', '不要使用不完整推演做决定'],
    }.get(state, ['补充近期照片和田间信息', '数据补齐后重新评估'])


def _limits(risk, state):
    out = []
    if state not in ('S0', 'S1'):
        out.append('关注阈值来自训练严重度 P75，不是田间防治标准。')
    if (risk or {}).get('capture_lag_days') and risk['capture_lag_days'] > 30:
        out.append('历史照片不能代表当前田间状况。')
    w = (risk or {}).get('weather') or {}
    if w.get('forecast_days') is not None and w.get('extended_days'):
        out.append(f"30 天中 {w.get('forecast_days')} 天为预报，{w.get('extended_days')} 天为均值延伸。")
    if state in ('S5', 'S6'):
        out.append('数据不足不等于低风险。')
    return out[:3]


def _early(risk: dict | None) -> list[str]:
    """§4：简报要带"预计 X 天、窗口 Y"两行；没有模型结果就明说，不拿规则天数冒充。"""
    fc = (risk or {}).get('forecast') or {}
    if not fc or fc.get('fallback_rules'):
        return []
    out = []
    if fc.get('lead_days'):
        out.append(f"预警提前期 {fc['lead_days']} 天")
    win = fc.get('spray_window') or []
    if len(win) == 2:
        out.append(f"防治窗口 {win[0]} 至 {win[1]}")
    elif not fc.get('lead_days'):
        out.append("未来 30 天无防治窗口")
    return out


def build(record: dict, risk: dict | None) -> dict:
    """Return a compact, frontend-ready warning brief."""
    state = _state(record, risk)
    why = _why(record, risk, state)
    early = _early(risk)
    if early:
        why = (why or '').rstrip('。') + '；' + '，'.join(early) + '。'
    return {
        'state': state,
        'headline': _headline(state, risk or {}),
        'why': why,
        'early': early,
        'actions': _actions(state),
        'review': {
            'days': record.get('review_days'),
            'due': record.get('review_due'),
            'basis': 'system_rule' if record.get('review_days') else 'pending',
        },
        'limits': _limits(risk or {}, state),
        'certainty': {'S2': 'prediction_available', 'S3': 'prediction_available',
                      'S4': 'prediction_available', 'S5': 'state_only',
                      'S6': 'insufficient', 'S0': 'untrusted', 'S1': 'healthy',
                      'S7': 'incomplete'}.get(state, 'unknown'),
    }