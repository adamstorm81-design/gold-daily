# -*- coding: utf-8 -*-
"""
v0.5 多情景价格预测引擎
================================================================
核心：不让系统只输出一个笼统的"偏空"分数，而是模拟几种可能的未来，
给出每种情景的目标价与概率，再加权得到最终预测价。

P_预测 = Σ pᵢ × Pᵢ
同时输出：中位数、最可能情景、完整概率分布、50/80/95 区间。

情景概率由 Fed 隐含预期 + 宏观状态 + 地缘代理 + 市场状态动态调整；
情景价格由 drift_bps × 期限 × 波动率环境计算。
"""
import math
import numpy as np

import config as C


def build_self_check(scenarios, probs, weighted, median, recalc_mean, recalc_median,
                     nested_ok, scen_skew, skew_label, intervals, dist_mean,
                     z95, used_sd):
    """v0.6.9：情景树自检项（模块级，可被测试用构造数据独立调用）。

    每项自检必须带【容差与量纲】：
      · 价格类（加权均值 / 中位数 / 区间半宽）用美元；
      · 概率类（四情景概率合计）必须是无量纲比例阈值；
      · 偏度类必须用【符号一致性 + 中性阈值】，绝不能用美元；
      · 布尔类（区间嵌套）不涉及数值容差。

    量纲错误是真实发生过的缺陷类型：把"概率之和 = 1"的容差写成"±0.01 美元"
    属于单位错误，必须在本层就被拦住。
    """
    return [
        {"name": "四情景概率合计=1", "pass": abs(sum(probs.values()) - 1.0) < 1e-6,
         "value": round(sum(probs.values()), 6),
         "tolerance": "±1e-6（无量纲：概率之和为 1，不带货币单位）",
         "tolerance_note": "概率是纯比例量，容差必须无量纲。"},
        {"name": "加权均值可由情景复算", "pass": abs(recalc_mean - weighted) < 0.01,
         "value": round(recalc_mean, 4),
         "tolerance": "±0.01 美元（复算均值与记录均值之差）",
         "tolerance_note": "量纲为美元/盎司。"},
        {"name": "离散中位数可由累计概率复算", "pass": abs((recalc_median or 0) - median) < 0.01,
         "value": recalc_median,
         "tolerance": "±0.01 美元（复算中位数与记录中位数之差）",
         "tolerance_note": "量纲为美元/盎司。"},
        {"name": "区间嵌套 50⊂80⊂95", "pass": bool(nested_ok), "value": nested_ok,
         "tolerance": "布尔（区间端点必须逐个满足包含关系）",
         "tolerance_note": "布尔判定，不涉及数值容差。"},
        {"name": "偏度符号与文字一致", "pass": (
            (scen_skew < -0.05 and "左偏" in skew_label) or
            (scen_skew > 0.05 and "右偏" in skew_label) or
            (abs(scen_skew) <= 0.05 and "对称" in skew_label)),
         "value": round(scen_skew, 3),
         "tolerance": "符号一致性 + 中性阈值 ±0.05（无量纲：偏度是标准化矩）",
         "tolerance_note": ("偏度是标准化矩，必须用【符号 + 中性阈值 0.05】判定，"
                             "绝不能用美元作容差；|偏度|≤0.05 记为对称。")},
        {"name": "区间半宽=z×σ", "pass": abs(
            (intervals["p95"][1] - dist_mean) - z95 * used_sd) < 0.05,
         "value": round(intervals["p95"][1] - dist_mean, 2),
         "tolerance": "±0.05 美元（半宽与 z×σ 之差）",
         "tolerance_note": "量纲为美元/盎司。"},
    ]


def _scenario_probabilities(events, regime, short):
    """动态计算四种宏观情景的概率（合计100%）。
    基准 = 默认概率；根据 Fed 隐含、市场状态、短期动量调整。

    v0.6.1 防重复计算说明：
    - 「事件概率」= Fed 加息/降息/维持(event.probs)，是单一事件的概率。
    - 「情景概率」= 鹰派/鸽派/平稳/地缘，是一组联合市场状态的概率。
    - 鸽派情景≠降息事件：降息、声明偏鸽、CPI低于预期、实际利率下降、美元走弱
      是同一因果链的不同环节，这里只通过 Fed 隐含概率映射一次(系数0.8)，
      不再单独叠加"实际利率下降"或"美元走弱"因子，避免重复计权。
    """
    probs = {s["key"]: s["default_prob"] for s in C.MACRO_SCENARIOS}
    fed = (events or {}).get("fed", {}) or {}
    fp = fed.get("probs", {})
    # Fed 隐含 → 鹰派/鸽派情景概率（唯一一次映射，因果链不重复）
    if fp:
        hawk = fp.get("hawkish", 0.15)
        dove = fp.get("dovish", 0.40)
        base_hawk = C.FED_SCENARIOS[0]["default_prob"]
        base_dove = C.FED_SCENARIOS[2]["default_prob"]
        probs["hawkish"] += (hawk - base_hawk) * 0.8
        probs["dovish"] += (dove - base_dove) * 0.8
    # 市场状态微调：底部反转/反弹→鸽派情景加权；恐慌→地缘情景加权
    if regime in ("A强势上涨","B反弹上涨","C底部反转观察"):
        probs["dovish"] += 0.05
        probs["hawkish"] -= 0.03
    if regime == "F恐慌下跌":
        probs["geopolitical"] += 0.10
        probs["stable"] -= 0.10
    # 短期强动量→平稳情景降权（趋势延续）
    ss = (short or {}).get("short_score", 0)
    if abs(ss) > 1.0:
        probs["stable"] -= 0.04
        probs["dovish" if ss>0 else "hawkish"] += 0.04
    # 归一化 + 下限保护
    probs = {k: max(0.05, float(v)) for k, v in probs.items()}
    tot = sum(probs.values())
    out = {k: round(v/tot, 4) for k, v in probs.items()}
    # v0.6.1：修正 round 残差，保证四情景概率精确合计1
    resid = round(1.0 - sum(out.values()), 4)
    if abs(resid) >= 1e-6:
        mk = max(out, key=out.get)
        out[mk] = round(out[mk] + resid, 4)
    return out


def _scenario_price(spot, scenario, horizon, vol_annual, score100):
    """计算单情景目标价。
    drift = drift_bps × 期限因子 × 波动率调整 × 方向分微调。
    """
    drift_bps = scenario["drift_bps"]
    # v0.9.16 P0-2：drift_bps 定义为「30交易日累计预期收益」，期限缩放应为线性 h/30。
    # 旧版用 sqrt(h/30) 会把短期漂移放大（1日 0.1826 而非 0.0333），
    # 且把「预期收益」误按「波动率」的平方根规则处理。波动率口径仍在下方用 sqrt(h/252)，
    # 两者不可混用：预期收益线性缩放，波动率平方根缩放。
    t_factor = horizon / 30.0
    # 波动率调整：以 25% 年化为基准
    vol_adj = (vol_annual / 0.25) if vol_annual > 0 else 1.0
    vol_adj = max(0.6, min(1.8, vol_adj))
    # 方向分微调：让情景价与主模型方向一致（但不反向）
    dir_adj = 1.0 + ((score100 - 50) / 50) * 0.25 * (1 if drift_bps>0 else -1)
    drift_pct = (drift_bps/10000.0) * t_factor * vol_adj * C.SCENARIO_DRIFT_SCALE * dir_adj
    target = spot * (1 + drift_pct)
    return round(float(target), 2), round(float(drift_pct*100), 3)


def build_scenarios(spot, horizon, vol_annual, score100, events, regime, short,
                    calib=None):
    """构建情景树并加权得到最终预测。"""
    probs = _scenario_probabilities(events, regime, short)
    scenarios = []
    for s in C.MACRO_SCENARIOS:
        target, drift_pct = _scenario_price(spot, s, horizon, vol_annual, score100)
        scenarios.append({
            "key": s["key"], "name": s["name"], "desc": s["desc"],
            "prob": probs[s["key"]], "target": target, "drift_pct": drift_pct,
        })
    # 加权目标价 P = Σ pᵢ Pᵢ
    weighted = sum(sc["prob"] * sc["target"] for sc in scenarios)
    # 中位数（按目标价排序后取累积概率50%处）
    ordered = sorted(scenarios, key=lambda x: x["target"])
    cum = 0.0
    median = ordered[-1]["target"]
    for sc in ordered:
        cum += sc["prob"]
        if cum >= 0.5:
            median = sc["target"]
            break
    # 最可能情景
    most_likely = max(scenarios, key=lambda x: x["prob"])
    # v0.6.2：披露前二情景差距，避免"鸽派30% / 平稳30%"取整并列却被说成唯一最可能
    _ranked = sorted(scenarios, key=lambda x: x["prob"], reverse=True)
    _gap = float(_ranked[0]["prob"] - _ranked[1]["prob"])
    most_likely_info = {
        "key": most_likely["key"], "name": most_likely["name"],
        "target": most_likely["target"], "prob": most_likely["prob"],
        "runner_up_name": _ranked[1]["name"], "runner_up_prob": _ranked[1]["prob"],
        "prob_gap": round(_gap, 4),
        "near_tie": _gap < 0.02,   # 差距<2pp 视为近似并列
        "tie_note": (("近似并列：%s %.1f%% 与 %s %.1f%% 仅差 %.1f 个百分点，"
                      "不宜称为唯一最可能情景" %
                      (_ranked[0]["name"], _ranked[0]["prob"]*100,
                       _ranked[1]["name"], _ranked[1]["prob"]*100, _gap*100))
                     if _gap < 0.02 else ""),
    }
    # ===== v0.6.1 数学验收：分布一致性 =====
    # 情景只有4个离散点，其标准差无法表达真实尾部，不能直接用它生成"95%区间"。
    # 区间标准差必须以「交易日口径的理论波动率σ」为下限，并叠加历史回放校准的z值。
    targets = np.array([sc["target"] for sc in scenarios], float)
    prob_arr = np.array([sc["prob"] for sc in scenarios], float)
    dist_mean = float(np.dot(targets, prob_arr))       # 区间中心 = 加权均值
    dist_var = float(np.dot(prob_arr, (targets - dist_mean)**2))
    scenario_sd = math.sqrt(max(dist_var, 1e-8))       # 情景4点的实际标准差
    # 理论波动率标准差（交易日口径 √t），这是收益分布的合理σ下限，不再×0.5
    theo_sd = spot * vol_annual * math.sqrt(horizon/C.TRADING_DAYS_YEAR) if vol_annual else 0.0
    used_sd = max(scenario_sd, theo_sd)
    # z值：优先用历史回放校准值（覆盖80/95），50%用理论值并明确标注
    calib_h = (calib or {}).get("by_horizon_z", {}).get("h%d" % horizon, {}) if calib else {}
    z80 = float(calib_h.get("z80", 1.2816))
    z95 = float(calib_h.get("z95", 1.6449))
    z50 = 0.6745
    z_source = "历史回放覆盖校准" if calib_h else "理论正态(未校准)"

    def quantile(z):
        return round(dist_mean + z * used_sd, 2)

    intervals = {
        "p50": [quantile(-z50), quantile(z50)],
        "p80": [quantile(-z80), quantile(z80)],
        "p95": [quantile(-z95), quantile(z95)],
    }
    # ===== v0.6.2：区间可核查性 =====
    # 1) 情景4点的实际统计量（离散点，仅描述情景树本身，不用于生成区间）
    ret = (targets - spot) / spot
    scen_mean_ret = float(np.dot(prob_arr, ret))
    scen_var_ret = float(np.dot(prob_arr, (ret - scen_mean_ret) ** 2))
    scen_sd_ret = math.sqrt(max(scen_var_ret, 1e-12))
    scen_skew = (float(np.dot(prob_arr, ((ret - scen_mean_ret) / scen_sd_ret) ** 3))
                 if scen_sd_ret > 0 else 0.0)
    # 2) 区间是「终点价格区间」的均值±z×σ，不是经验分位数，必须说清楚
    # v0.7.0：σ 来源必须并列披露，不能只给最终采用值。
    # 情景树只有 4 个离散点，其标准差无法表达真实尾部；
    # 区间用的是理论波动率标准差；两者取大者，规则与理由一并写明。
    _sigma_chosen = "theoretical" if theo_sd >= scenario_sd else "scenario"
    sigma_provenance = {
        "scenario_sd_usd": round(scenario_sd, 2),
        "scenario_sd_pct": round(scenario_sd / spot * 100, 2) if spot else None,
        "scenario_sd_note": ("情景树 4 个离散点的加权标准差。"
                             "离散点太少，只能描述情景树本身，无法表达真实尾部，"
                             "因此不单独用于生成区间。"),
        "theoretical_sd_usd": round(theo_sd, 2),
        "theoretical_sd_pct": round(theo_sd / spot * 100, 2) if spot else None,
        "theoretical_sd_note": ("按年化波动率 × √(期限/交易日数) 折算的理论标准差"
                                "（σ=vol_annual×√(h/252)）。它本身也是一种波动率估计，"
                                "并非统计上必然成立的标准差下限。"),
        "used_sd_usd": round(used_sd, 2),
        "used_sd_pct": round(used_sd / spot * 100, 2) if spot else None,
        "selection_rule": ("σ_used = max(情景树标准差, 理论波动率标准差)"
                           "——保守区间构造参数，不是统计保证的波动率下限"),
        "chosen": _sigma_chosen,
        "chosen_reason": (
            "理论波动率标准差更大，采用理论波动率口径；该规则属模型设计选择，"
            "尚未经真实到期样本验证" if _sigma_chosen == "theoretical"
            else "情景树标准差更大，采用情景树口径；该规则属模型设计选择，"
                 "尚未经真实到期样本验证"),
        "rule_risk_note": ("取两者较大值只保证区间不因情景点过少而过窄，"
                           "并不保证覆盖真实分布；若真实波动率低于两个估计值，"
                           "区间仍会偏宽。该规则属启发式保守控制，不是统计保证。"),
        "ratio_used_over_scenario": (round(used_sd / scenario_sd, 2)
                                     if scenario_sd else None),
        "note": ("区间 = 均值 ± z×σ，σ 取上述较大者。"
                 "两个口径的差别必须并列看见——"
                 "区间宽度主要来自理论波动率口径，不是情景树本身给出的宽度。"
                 "真实到期样本为 0 时，本区间【未经验证】，"
                 "不得把回放覆盖率当作真实未来覆盖率。"),
        "skew_note": ("情景点偏度是情景树的诊断指标；最终区间是以均值为中心的对称区间，"
                      "并未按偏度做尾部修正——95% 区间不等于已经做过偏度调整。"),
    }
    interval_stats = {
        "model": "均值 ± z×σ（参数化区间，非情景点经验分位数）",
        "center": round(dist_mean, 2),
        "sigma_usd": round(used_sd, 2),
        "sigma_pct": round(used_sd / spot * 100, 2) if spot else None,
        "sigma_provenance": sigma_provenance,
        "z_def": {
            "p50": {"z": round(z50, 4), "def": "50% 中央区间 = 均值 ± 0.6745σ（理论正态）"},
            "p80": {"z": round(z80, 4), "def": "80% 中央区间 = 均值 ± z80×σ（z80 由历史回放覆盖率校准）"},
            "p95": {"z": round(z95, 4), "def": "95% 中央区间 = 均值 ± z95×σ（z95 由历史回放覆盖率校准）"},
        },
        "center_vs_spot_pct": round((dist_mean / spot - 1) * 100, 3) if spot else None,
        "center_vs_target_pct": round((dist_mean / weighted - 1) * 100, 3) if weighted else None,
        "scope": "终点价格区间（第%d个交易日收盘价），非期间最高/最低价" % horizon,
    }
    # 3) 嵌套校验：50% 必须含于 80%，80% 必须含于 95%
    nested_ok = (intervals["p95"][0] <= intervals["p80"][0] <= intervals["p50"][0]
                 <= intervals["p50"][1] <= intervals["p80"][1] <= intervals["p95"][1])
    # 一致性诊断：各区间实际是几个σ（供前端验收展示）
    consistency = {
        "scenario_sd_pct": round(scenario_sd/spot*100, 2),
        "theoretical_sd_pct": round(theo_sd/spot*100, 2),
        "used_sd_pct": round(used_sd/spot*100, 2),
        "sigma_provenance": sigma_provenance,
        "z50": z50, "z80": round(z80, 3), "z95": round(z95, 3),
        "z_source": z_source,
        "center": "加权均值(目标价)",
        "p95_halfwidth_sigma": round(z95, 3),  # 95%区间半宽应=z95个σ
        "nested_ok": bool(nested_ok),
        "nested_note": ("50%⊂80%⊂95% 嵌套校验：" + ("通过" if nested_ok else "未通过(计算异常)")),
        "interval_stats": interval_stats,
        "scenario_points": {
            "mean": round(float(dist_mean), 2),
            "sd_usd": round(scenario_sd, 2),
            "sd_pct": round(scenario_sd / spot * 100, 2) if spot else None,
            "skew": round(scen_skew, 3),
            # v0.6.3：偏度解释必须由偏度符号自动生成，不得用"均值vs中位数"倒推
            "skew_label": ("左偏(负偏)：左侧尾部更长，低价情景拉低尾部" if scen_skew < -0.05
                           else "右偏(正偏)：右侧尾部更长，高价情景拉高尾部" if scen_skew > 0.05
                           else "近似对称"),
            "skew_explain": ("偏度=Σpᵢ((xᵢ-μ)/σ)³。均值高于离散中位数并不必然对应右偏："
                             "4个离散点、概率不均时，少数低价情景高权重会造成负偏度，"
                             "同时拉低中位数。以偏度符号为准，不以均值-中位数关系判断。"),
            "note": ("以上为4个离散情景点的加权统计量，仅描述情景树；"
                     "区间σ取理论波动率，故可能远大于该离散点标准差。"),
        },
        "coverage_note": ("区间=均值±z×σ；z80/z95由历史回放覆盖率校准，"
                          "50%用理论正态z(未单独校准)。σ取理论波动率与情景分布较大者。"
                          "这是回放拟合结果，未经真实未来样本验证。"),
    }
    # ===== v0.6.3：自动一致性测试（可复算）=====
    _recalc_mean = sum(sc["prob"] * sc["target"] for sc in scenarios)
    _recalc_median = None
    _c = 0.0
    for sc in sorted(scenarios, key=lambda x: x["target"]):
        _c += sc["prob"]
        if _c >= 0.5:
            _recalc_median = sc["target"]
            break
    # v0.6.9：每项自检带自己的【容差与量纲】——
    #   价格类（加权均值/中位数/区间半宽）用美元；
    #   概率类（四情景概率合计）必须是无量纲比例阈值；
    #   偏度类必须用【符号一致性 + 中性阈值】，绝不能用美元。
    # v0.6.9：抽成模块级函数，便于用【构造数据】独立测试容差量纲
    self_check = build_self_check(
        scenarios=scenarios, probs=probs, weighted=weighted, median=median,
        recalc_mean=_recalc_mean, recalc_median=_recalc_median,
        nested_ok=nested_ok, scen_skew=scen_skew,
        skew_label=consistency["scenario_points"]["skew_label"],
        intervals=intervals, dist_mean=dist_mean, z95=z95, used_sd=used_sd)
    return {
        "scenarios": scenarios,
        "weighted_target": round(float(weighted), 2),
        "median": round(float(median), 2),
        "most_likely": most_likely_info,
        "prob_sum": round(sum(probs.values()), 4),
        "self_check": self_check,
        "distribution": {
            "mean": round(dist_mean, 2),                 # 连续分布均值（=加权均值）
            "median": round(float(dist_mean), 2),        # 兼容字段：连续分布中位数=均值
            "sd": round(used_sd, 2),
            # v0.6.3：四种"中心"口径彻底分开，各自单独命名
            "scenario_median": round(float(median), 2),
            "scenario_median_def": "离散情景加权中位数：4个情景点按概率累积首次≥50%处的价格",
            "scenario_median_raw": round(float(median), 4),
            "dist_median": round(float(dist_mean), 2),
            "dist_median_def": "连续参数化分布中位数；区间对称构造，故等于中心均值",
            "dist_mean": round(float(dist_mean), 2),
            "dist_mean_def": "连续参数化分布均值=情景加权均值",
            "mean_median_diff": round(float(dist_mean) - float(median), 2),
            "mean_median_note": ("差值=连续分布均值 − 离散情景中位数，两者口径不同："
                                 "前者是概率加权平均，后者是离散情景点分位；"
                                 "差值符号不能用来判断偏度，偏度看 scenario_points.skew。"),
            "skew": round(scen_skew, 3),
            "skew_label": ("左偏(负偏)" if scen_skew < -0.05 else "右偏(正偏)" if scen_skew > 0.05 else "近似对称"),
        },
        "consistency": consistency,   # v0.6.1：分布一致性诊断
        "intervals": intervals,
        "regime": regime,
        # v0.6.1：明确区分两类概率，避免把"鸽派情景31%"误读为"降息概率31%"
        "probability_note": ("情景概率=鹰派/鸽派/平稳/地缘等联合市场状态的概率；"
                             "不等同于单一事件概率(如美联储降息)。降息→实际利率下降→美元走弱"
                             "属同一因果链，仅通过Fed模型估计映射一次，不重复叠加。"),
        "note": "概率由Fed隐含预期+市场状态动态计算；情景价含波动率调整；"
                "区间为情景分布推导，须经历史回测校准覆盖率。",
    }


def simulate(fed_tone, inflation, geopolitics, horizon, spot, vol_annual,
             score100, events, regime, short):
    """「如果……那么黄金会到多少？」交互模拟器。
    用户在前端改变未来假设，实时返回新的加权目标价。
    fed_tone: hawkish/hold/dovish
    inflation: high/expected/low
    geopolitics: escalate/status/ceasefire
    """
    # 基于假设覆盖 Fed 概率
    sim_events = dict(events) if events else {}
    sim_fed = dict((events or {}).get("fed", {}) or {})
    tone_map = {
        "hawkish": {"hawkish":0.55,"hold":0.35,"dovish":0.10},
        "hold":    {"hawkish":0.15,"hold":0.65,"dovish":0.20},
        "dovish":  {"hawkish":0.05,"hold":0.25,"dovish":0.70},
    }
    sim_fed["probs"] = tone_map.get(fed_tone, sim_fed.get("probs", {}))
    sim_events["fed"] = sim_fed
    # 通胀/地缘假设 → 通过 regime 微调近似
    sim_regime = regime
    if inflation == "high" and fed_tone != "dovish":
        sim_regime = "E持续下跌"   # 高通胀→实际利率压力
    elif inflation == "low":
        sim_regime = "B反弹上涨"
    if geopolitics == "escalate":
        sim_regime = "F恐慌下跌"
    elif geopolitics == "ceasefire":
        sim_regime = "A强势上涨" if fed_tone == "dovish" else "D横盘震荡"
    result = build_scenarios(spot, horizon, vol_annual, score100,
                            sim_events, sim_regime, short)
    return {
        "assumptions": {"fed_tone":fed_tone, "inflation":inflation,
                        "geopolitics":geopolitics, "horizon":horizon},
        "weighted_target": result["weighted_target"],
        "median": result["median"],
        "intervals": result["intervals"],
        "scenarios": result["scenarios"],
        "regime": sim_regime,
    }
