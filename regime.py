# -*- coding: utf-8 -*-
"""
v0.4 实时市场状态识别与预测失效保护
================================================================
解决核心问题：历史下跌趋势一直压制模型，市场已反转但模型未及时改变判断。

四个模块：
  1. 行情一致性检查：品种/单位/时间戳/报价源校验，禁止不同口径混入
  2. 短期价格优先：1/3/5日涨跌、偏离5日线、MACD柱变化率、RSI变化率、ATR变化
  3. 市场状态识别：A强势上涨/B反弹上涨/C底部反转观察/D横盘/E持续下跌/F恐慌下跌
  4. 突发行情熔断：>1%预警 / >1.5%重估 / >2%异常检查 / 突破区间则旧预测失效
"""
import datetime

import numpy as np

import config as C

# v0.7.2：熔断持续状态（同一进程内跨请求保留，用于披露持续时长）
_CIRCUIT_STATE = {"key": None, "since": None}


# ------------------------------------------------------------
# 1. 行情一致性检查
# ------------------------------------------------------------
def check_consistency(gold_rows, fx, basis, expected_symbol="XAU/USD", expected_unit="USD/oz"):
    """检查主价格数据是否口径一致，返回 (ok, checks, issues)。
    防止不同品种(人民币金/期货)、单位、时间戳混入。"""
    issues = []
    checks = {
        "symbol": expected_symbol, "unit": expected_unit,
        "source": "新浪·伦敦金现货 XAU/USD",
        "bars": len(gold_rows) if gold_rows else 0,
    }
    if not gold_rows or len(gold_rows) < 30:
        issues.append("历史K线不足30条")
        return False, checks, issues
    # 时间戳单调、无重复
    dates = [r["date"] for r in gold_rows]
    if dates != sorted(dates):
        issues.append("时间戳非升序")
    if len(set(dates)) != len(dates):
        issues.append("存在重复时间戳")
    checks["date_min"], checks["date_max"] = dates[0], dates[-1]
    # 价格量级检查：XAU/USD 现货应在合理区间（防止把人民币价/其他品种混入）
    closes = [r["close"] for r in gold_rows]
    last = closes[-1]
    if not (500 <= last <= 10000):
        issues.append("价格量级异常(%.2f)，疑似非USD/oz口径" % last)
    # 单日跳变检查：>10% 视为口径混入或脏数据（正常黄金日内极少）
    rets = np.diff(np.log(np.asarray(closes, float)))
    max_jump = float(np.max(np.abs(rets))) if len(rets) else 0
    checks["max_abs_daily_ret_pct"] = round(max_jump*100, 3)
    if max_jump > 0.10:
        issues.append(f"存在单日跳变>10%({max_jump*100:.1f}%)，疑似口径混入")
    # OHLC 逻辑检查
    bad_ohlc = sum(1 for r in gold_rows if not (r["low"] <= r["close"] <= r["high"]))
    checks["bad_ohlc_bars"] = bad_ohlc
    if bad_ohlc > 0:
        issues.append("%d条K线OHLC逻辑异常" % bad_ohlc)
    # 基差检查：期货应高于现货，差异过大说明口径错
    if basis and basis.get("diff_pct") is not None:
        if abs(basis["diff_pct"]) > 10:
            issues.append(f"期现基差>10%({basis['diff_pct']:.1f}%)，口径可疑")
    checks["fx_source"] = (fx or {}).get("source", "")
    ok = len(issues) == 0
    return ok, checks, issues


# ------------------------------------------------------------
# 2. 短期价格优先机制
# ------------------------------------------------------------
def compute_short_term(gold_rows):
    """计算短期价格优先指标。正=价格向上/动量改善。"""
    closes = [r["close"] for r in gold_rows]
    a = np.asarray(closes, float)
    px = a[-1]

    def ret(n):
        return (px/a[-1-n]-1)*100 if len(a) > n else 0.0

    r1, r3, r5 = ret(1), ret(3), ret(5)
    ma5 = a[-5:].mean() if len(a) >= 5 else px
    dev_ma5 = (px/ma5-1)*100

    # MACD 柱变化率
    from engine import macd_hist  # 复用引擎函数
    h_last, h_prev = macd_hist(closes)
    macd_delta = h_last - h_prev
    # RSI 变化率（修复速度）
    from engine import rsi
    rsi_now = rsi(closes, 14)
    rsi_prev = rsi(closes[:-1], 14) if len(closes) > 15 else rsi_now
    rsi_delta = rsi_now - rsi_prev
    # ATR（14日）与变化
    highs = np.asarray([r["high"] for r in gold_rows], float)
    lows = np.asarray([r["low"] for r in gold_rows], float)
    tr = np.maximum(highs[1:]-lows[1:],
                    np.maximum(np.abs(highs[1:]-a[:-1]), np.abs(lows[1:]-a[:-1])))
    atr14 = float(np.mean(tr[-14:])) if len(tr) >= 14 else 0.0
    atr_prev = float(np.mean(tr[-28:-14])) if len(tr) >= 28 else atr14
    atr_chg = (atr14/atr_prev-1)*100 if atr_prev else 0.0

    # 短期综合分：把 1/3/5日涨跌、均线偏离、动量修复合成 [-2,2]
    # 关键：给1日/3日更高权重，让最新价格变化优先于60日趋势
    raw = r1*0.35 + r3*0.20 + r5*0.15 + dev_ma5*0.20
    # 动量修复加分（MACD柱转正、RSI修复）
    raw += (1 if macd_delta > 0 else -1) * min(abs(macd_delta)/max(atr14,1)*100, 1.0) * 0.5
    raw += (rsi_delta/10) * 0.3
    short_score = float(np.clip(raw/1.5, -2, 2))

    return {
        "r1":round(float(r1),3), "r3":round(float(r3),3), "r5":round(float(r5),3),
        "dev_ma5":round(float(dev_ma5),3), "macd_delta":round(float(macd_delta),4),
        "rsi_now":round(float(rsi_now),2), "rsi_delta":round(float(rsi_delta),2),
        "atr14":round(float(atr14),2), "atr_chg":round(float(atr_chg),2),
        "short_score":round(float(short_score),3),
    }


# ------------------------------------------------------------
# 3. 市场状态识别（六态）
# ------------------------------------------------------------
REGIME_A = "A强势上涨"
REGIME_B = "B反弹上涨"
REGIME_C = "C底部反转观察"
REGIME_D = "D横盘震荡"
REGIME_E = "E持续下跌"
REGIME_F = "F恐慌下跌"
REGIME_ALL = [REGIME_A, REGIME_B, REGIME_C, REGIME_D, REGIME_E, REGIME_F]


def identify_regime(tech_sub, short, scores):
    """识别六种市场状态。用短期优先 + 中期趋势 + 波动率。"""
    trend = tech_sub.get("trend", 0)       # 中期趋势（滞后）
    momentum = tech_sub.get("momentum", 0)
    osc = tech_sub.get("oscillator", 0)    # 超卖修复
    vol = tech_sub.get("volatility", 0)
    ss = short.get("short_score", 0)
    r1 = short.get("r1", 0)
    atr_chg = short.get("atr_chg", 0)

    # F 恐慌下跌：单日暴跌 + 波动率骤升
    if r1 <= -2.0 and atr_chg > 30:
        return REGIME_F, "单日跌幅≥2%且ATR骤升>30%，疑似流动性风险"
    # A 强势上涨：短期与中期趋势同时向上
    if trend > 0.3 and momentum > 0.2 and ss > 0.3:
        return REGIME_A, "趋势与动量同步向上，短期价格确认"
    # E 持续下跌：趋势动量共同向下，且短期未反转
    if trend < -0.3 and momentum < -0.2 and ss < 0:
        return REGIME_E, "趋势与动量共同向下，短期未见反转"
    # C 底部反转观察：超卖修复 + 短期转正 + 中期趋势仍弱
    if osc > 0.3 and ss > 0.2 and trend < 0.3:
        return REGIME_C, "超卖修复且短期价格转正，中期趋势未确认"
    # B 反弹上涨：下跌趋势中短期强反弹
    if trend < 0 and ss > 0.5:
        return REGIME_B, "中期趋势仍弱但短期强反弹"
    # D 横盘：各方向均不明确
    if abs(trend) < 0.3 and abs(ss) < 0.3:
        return REGIME_D, "趋势与短期动量均不明确"
    # 兜底：按短期方向
    if ss > 0.2: return REGIME_B, "短期偏强，反弹中"
    if ss < -0.2: return REGIME_E, "短期偏弱，下跌延续"
    return REGIME_D, "信号混杂，按震荡处理"


# ------------------------------------------------------------
# 4. 突发行情熔断
# ------------------------------------------------------------
def _circuit_key(level, actions):
    return (level, "|".join(actions or []))


def circuit_disclosure(circuit, recalc_at=None):
    """v0.7.2：熔断披露——原因、持续状态、解除条件、重算时间。"""
    circuit = circuit or {}
    lv = circuit.get("level") or "normal"
    reasons = list(circuit.get("actions") or [])
    if circuit.get("invalidated") and not any("突破" in str(x) for x in reasons):
        reasons.append("价格突破原预测区间：旧预测失效")
    release = []
    if lv in ("watch", "review"):
        release = ["单日涨跌幅回落至 1.0% 以下", "行情口径一致性复核通过"]
    elif lv in ("anomaly", "pause", "invalid"):
        release = ["单日涨跌幅回落至 1.5% 以下且动量不再反向",
                   "重新计算通过行情一致性检查", "新方向结论完成回读核对"]
    else:
        release = ["当前未触发熔断，无待解除条件"]
    return {
        "level": lv,
        "triggered": lv != "normal" or bool(circuit.get("invalidated")),
        "reason": reasons or ["未触发突发行情熔断"],
        "since": circuit.get("since"),
        "duration_minutes": circuit.get("duration_minutes"),
        "persistent": bool(circuit.get("persistent")),
        "release_conditions": release,
        "recalc_at": recalc_at,
        "note": ("熔断只说明旧方向不能沿用；重新计算完成并通过对账后，"
                 "新结果会明确标注计算时间，不会冒充上一版正式预测。"),
    }


def market_direction_layers(short, regime_name, official, circuit, recalc_at=None):
    """v0.7.2：把短期反弹 / 中期趋势 / 正式预测方向三层严格分开。"""
    short = short or {}
    r1, r3, ss = short.get("r1"), short.get("r3"), short.get("short_score")
    try:
        up_short = float(r1 or 0) > 0 or float(ss or 0) > 0.3
    except (TypeError, ValueError):
        up_short = False
    short_label = ("短期反弹（1–5日，未确认趋势）" if up_short
                   else "短期走弱（1–5日，未确认趋势）")
    regime_txt = str(regime_name or "")
    # v0.7.7 P1：状态B措辞改为「反弹修复（中期趋势仍弱）」，避免误解为趋势反转确认。
    # 内部 key 不变（config 权重/情景树按原 key 匹配），仅展示层替换。
    _medium_display = {
        "B反弹上涨": "B反弹修复（中期趋势仍弱）",
    }
    medium_label = _medium_display.get(regime_txt, regime_txt) or "中期趋势未识别"
    official_dir = (official or {}).get("direction") if isinstance(official, dict) else None
    return {
        "short_term_rebound": {
            "label": short_label,
            "r1_pct": r1, "r3_pct": r3, "short_score": ss,
            "note": "短期指标只描述最近 1–5 个交易日，不等于中期趋势反转。",
        },
        "medium_trend": {
            "label": medium_label,
            "note": "中期趋势由趋势/动量/波动率综合识别，具有滞后性。",
        },
        "official_prediction": {
            "label": str(official_dir or "—"),
            "note": "正式预测方向来自已保存的 30 日记录；实时试算不得冒充正式方向。",
        },
        "circuit": circuit_disclosure(circuit, recalc_at),
        "distinction_note": ("三层含义不同：短期反弹 ≠ 中期趋势确认 ≠ 正式预测方向；"
                             "任何一层都不能替代另一层对外展示。"),
    }


def check_circuit_breaker(short, old_prediction, regime):
    """突发行情分级熔断。返回 (level, actions, invalidated)。"""
    r1 = abs(short.get("r1", 0))
    ss = short.get("short_score", 0)
    r3 = short.get("r3", 0)
    actions = []
    invalidated = False
    level = "normal"  # normal/watch/review/anomaly/invalid/pause

    if r1 >= 1.0:
        level = "watch"
        actions.append("单日涨跌≥1.0%：短期预警")
    if r1 >= 1.5:
        level = "review"
        actions.append("单日涨跌≥1.5%：重新评估市场状态")
    if r1 >= 2.0:
        level = "anomaly"
        actions.append("单日涨跌≥2.0%：触发模型异常检查，暂停沿用旧方向")
        # 突发+动量反转 -> 暂停
        if (r1 > 0 and ss > 0.3) or (r1 < 0 and ss < -0.3):
            level = "pause"
            actions.append("突发行情伴随动量反转：暂停旧方向判断，等待新信号")

    # 突破原预测区间 -> 旧预测失效
    if old_prediction:
        band = old_prediction.get("band") or []
        spot = old_prediction.get("spot_now")
        if band and len(band) == 2 and spot:
            if spot > band[1] or spot < band[0]:
                invalidated = True
                level = "invalid" if level == "normal" else level
                actions.append("价格突破原预测区间：旧预测标记失效")
        # 原方向与短期价格明显相反 -> 需重估
        old_dir = old_prediction.get("direction", "")
        if old_dir and r1 >= 1.5:
            if ("看空" in old_dir and short.get("r1",0) > 0) or \
               ("看多" in old_dir and short.get("r1",0) < 0):
                actions.append("原方向与突发价格变化相反：强制重算")

    # v0.7.2：同一熔断状态跨请求保留起止时间，才能披露"持续状态"
    _key = _circuit_key(level, actions)
    if _CIRCUIT_STATE.get("key") != _key:
        _CIRCUIT_STATE["key"] = _key
        _CIRCUIT_STATE["since"] = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        _mins = int((datetime.datetime.now()
                     - datetime.datetime.fromisoformat(_CIRCUIT_STATE["since"])).total_seconds() // 60)
    except Exception:
        _mins = None
    return {
        "level": level,
        "r1_pct": short.get("r1",0),
        "actions": actions,
        "invalidated": invalidated,
        "regime": regime,
        "need_recalc": level in ("review","anomaly","pause","invalid"),
        "pause_old_signal": level in ("pause","invalid"),
        # v0.7.2 新增
        "since": _CIRCUIT_STATE.get("since"),
        "duration_minutes": _mins,
        "persistent": bool(_mins is not None and _mins >= 5 and level != "normal"),
        "reason": actions or ["未触发突发行情熔断"],
        "release_conditions": (["单日涨跌幅回落至 1.0% 以下", "行情口径一致性复核通过"]
                               if level in ("watch", "review") else
                               ["单日涨跌幅回落至 1.5% 以下且动量不再反向",
                                "重新计算通过行情一致性检查"]
                               if level != "normal" else ["当前未触发熔断"]),
    }


# ------------------------------------------------------------
# 5. 预测状态（五态）
# ------------------------------------------------------------
PRED_OK = "正常"
PRED_WATCH = "观察"
PRED_DEGRADED = "降级"
PRED_INVALID = "失效"
PRED_PAUSE = "暂停判断"


# ------------------------------------------------------------
# 6. v0.7.1 P1：方向结论展示三态
# ------------------------------------------------------------
# 评审问题：突发行情触发「暂停判断」时，同一页仍给出 30 日目标价与方向概率，
#          读者无法分辨「暂停的是旧预测」还是「这是重新算出来的新预测」。
# 三态：
#   ① old_prediction_paused 旧预测暂停 —— 原方向不再适合直接沿用
#   ② new_market_observing  新行情观察中 —— 数据正在重新评估，暂不出可执行结论
#   ③ new_prediction_ready  新预测已生成 —— 重新计算通过行情一致性检查，可展示方向结论
DIR_STATE_PAUSED = "old_prediction_paused"
DIR_STATE_OBSERVING = "new_market_observing"
DIR_STATE_READY = "new_prediction_ready"
DIR_STATE_NORMAL = "normal"

DIR_STATE_LABEL = {
    DIR_STATE_PAUSED: "旧预测暂停",
    DIR_STATE_OBSERVING: "新行情观察中",
    DIR_STATE_READY: "新预测已生成",
    DIR_STATE_NORMAL: "正常",
}


def direction_display_state(circuit, pred_status, consistency_ok,
                             recalc_ok=True, generated_at=None):
    """判定方向结论的展示状态。

    关键区分：
      · 熔断触发 = 旧方向不可沿用（不等于不能给出新试算）；
      · 一致性检查通过 + 重新计算完成 = 新预测可用。
    """
    circuit = circuit or {}
    lv = circuit.get("level", "normal")
    invalidated = bool(circuit.get("invalidated"))
    actions = circuit.get("actions") or []
    if lv == "pause" or invalidated:
        state = DIR_STATE_PAUSED
        note = ("突发行情触发暂停判断。当前目标价和概率为实时试算结果，仅供观察，"
                "不代表已经确认的新趋势。等待后续行情稳定后再恢复方向判断。")
    elif circuit.get("need_recalc") and not consistency_ok:
        state = DIR_STATE_OBSERVING
        note = ("行情口径一致性未通过，新行情正在重新评估中，暂不输出可执行的方向结论；"
                "当前数值仅为试算。")
    elif circuit.get("need_recalc"):
        state = DIR_STATE_READY
        note = ("已按新行情完成重新计算，并通过行情一致性检查；"
                "下列目标价与概率属于重新计算后的新预测。")
    else:
        state = DIR_STATE_NORMAL
        note = "未触发突发行情熔断，方向结论为常规实时计算结果。"
    return {
        "state": state,
        "label": DIR_STATE_LABEL.get(state, state),
        "note": note,
        "circuit_level": lv,
        "circuit_actions": actions,
        "need_recalc": bool(circuit.get("need_recalc")),
        "pause_old_signal": bool(circuit.get("pause_old_signal")),
        "consistency_ok": bool(consistency_ok),
        "recalc_ok": bool(recalc_ok),
        "generated_at": generated_at,
        "direction_conclusion_allowed": state in (DIR_STATE_NORMAL, DIR_STATE_READY),
        "display_as_official": state in (DIR_STATE_NORMAL, DIR_STATE_READY),
        "three_state_note": ("三态含义：旧预测暂停＝原方向不可沿用；新行情观察中＝数据正在重估、"
                             "暂不出可执行结论；新预测已生成＝重算完成且通过一致性检查。"),
    }


def prediction_status(circuit, monitor, consistency_ok):
    """综合判定预测状态：正常/观察/降级/失效/暂停判断。"""
    if not consistency_ok:
        return PRED_PAUSE, "行情口径不一致，暂停判断"
    lv = circuit.get("level", "normal")
    if lv == "pause":
        return PRED_PAUSE, "突发行情+动量反转，暂停旧方向"
    if lv == "invalid" or circuit.get("invalidated"):
        return PRED_INVALID, "价格突破原预测区间，旧预测失效"
    if lv == "anomaly":
        return PRED_DEGRADED, "单日异常波动，模型降级"
    if lv in ("review","watch"):
        return PRED_WATCH, "短期价格突变，进入观察"
    if monitor.get("status") == "degraded":
        return PRED_DEGRADED, "历史回测表现不足，模型降级"
    return PRED_OK, "正常运行"
