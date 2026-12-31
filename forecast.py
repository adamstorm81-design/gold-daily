# -*- coding: utf-8 -*-
"""
v0.5 目标价 + 概率核心预测装配
================================================================
v0.5 设计理念：不再以动力分为核心，而以四个问题为核心：
  1. 未来1/3/7/30交易日，黄金分别预测到多少？
  2. 每个目标价对应多大的上涨/下跌/震荡概率？
  3. 哪些尚未发生的事件可能改变预测？
  4. 如果新事件发生，目标价会修正到多少？

动力分保留为辅助指标。每个周期装配：
  目标价(加权/中位/最可能) + 50/80/95区间 + 涨跌概率 + 情景树 + 模型结论
"""
import config as C
import scenarios as SC
import rmb_gold as RG
import math


def signal_label(score100):
    """动力分方向标签（辅助指标，v0.6.1 起不再作为预测方向）。"""
    if score100 >= 68: return "强烈看多"
    if score100 >= 56: return "偏多"
    if score100 >= 44: return "中性"
    if score100 >= 32: return "偏空"
    return "强烈看空"


def direction_label(target_change_pct, horizon):
    """v0.6.1 统一预测方向：完全由目标价相对现价的涨跌幅 + 周期中性阈值决定。
    这是核心预测方向，与动力分(signal_label)彻底分离。
    阈值见 config.DIRECTION_NEUTRAL_PCT（方向专用，独立于区间中性带）。

    v0.7.0：入参必须是【未舍入】的涨跌幅。
    历史缺陷：曾先把涨跌幅 round 到 3 位小数再判方向，
    使真实值落在 (θ−0.0005, θ+0.0005] 这类边界窗口时分类被舍入翻转
    （30 日 +0.5996% 会被舍入成 +0.600% 而误判为「震荡」，
      真实值 +0.6004% 会被舍入成 +0.600% 而误判为「震荡」而非「偏多」）。
    现在方向一律用未舍入原值判定，展示层再各自舍入。
    """
    th = C.DIRECTION_NEUTRAL_PCT.get(horizon, 0.6)
    chg = float(target_change_pct)
    if chg > th: return "偏多"
    if chg < -th: return "偏空"
    return "震荡"


def prob_direction(probs):
    """概率方向（涨/跌/震中最大者），可能与目标价方向不同，需能解释。"""
    p = probs or {}
    up, down, flat = p.get("up", 0), p.get("down", 0), p.get("flat", 0)
    if up >= down and up >= flat: return "涨"
    if down >= up and down >= flat: return "跌"
    return "震荡"


def prob_ints(probs):
    """v0.6.2：最大余数法把小数概率转成合计严格=100的整数百分比。
    后端直接给出整数，前端不再各自 toFixed(0)，从根上消除 101% 问题。
    同时返回校验信息（原始合计、归一化残差）。
    """
    keys = ["up", "down", "flat"]
    p = {k: max(0.0, float((probs or {}).get(k, 0.0))) for k in keys}
    tot = sum(p.values())
    if tot <= 0:
        return {"up": 0, "down": 0, "flat": 100}, {"raw_sum": 0.0, "normalized": True,
                                                   "ok": False, "note": "概率全为0，异常"}
    # 先归一化到1（防止上游微小误差）
    norm = {k: v / tot for k, v in p.items()}
    scaled = {k: norm[k] * 100 for k in keys}
    floors = {k: int(math.floor(scaled[k])) for k in keys}
    used = sum(floors.values())
    remain = 100 - used
    # 按小数部分从大到小分配剩余名额
    order = sorted(keys, key=lambda k: scaled[k] - floors[k], reverse=True)
    for i in range(remain):
        floors[order[i % len(order)]] += 1
    raw_sum = round(sum(p.values()), 6)
    ok = (sum(floors.values()) == 100)
    return floors, {
        "raw_sum": raw_sum,
        "normalized": abs(raw_sum - 1.0) > 1e-9,
        "int_sum": sum(floors.values()),
        "ok": ok,
        "method": "最大余数法",
        "note": ("原始概率合计=%.6f，已归一化并取整为合计100" % raw_sum)
                if ok else "概率取整异常：合计≠100",
    }


def _conclusion(target, spot, probs, regime, scen, reversal):
    """生成模型结论文字（基于真实计算，不套模板）。"""
    chg = (target/spot - 1)*100
    up, down, flat = probs.get("up",0), probs.get("down",0), probs.get("flat",0)
    ml = scen["most_likely"]
    if up > down and up > flat:
        lean = "概率侧倾向上涨"
    elif down > up and down > flat:
        lean = "概率侧倾向下跌"
    else:
        lean = "概率侧震荡为主"
    parts = [f"{lean}；情景加权中枢{'上移' if chg>=0 else '下移'}{abs(chg):.2f}%，"
             f"最可能情景为「{ml['name']}」(概率{ml['prob']:.0%})。"]
    # v0.6.3：中枢方向与概率方向可能背离，必须显式解释，不能拼成自相矛盾的句子
    if (down > up and chg > 0) or (up > down and chg < 0):
        parts.append("中枢方向与概率方向不一致：中枢是情景加权的结果，"
                     "概率是涨/跌/震荡的面积分布；当低价尾部情景权重较大时，"
                     "中枢上移但下跌概率仍可能更高，二者不可互相替代。")
    if regime and "反转" in regime:
        parts.append("短期价格动量修复与反转信号是主要依据，但中期趋势尚未确认。")
    elif regime and "恐慌" in regime:
        parts.append("市场处于异常波动状态，普通趋势模型可信度下降，需关注流动性风险。")
    elif regime and "下跌" in regime:
        parts.append("趋势与动量共同向下，美元与实际利率仍是主要压力来源。")
    if reversal and reversal.get("count",0) >= 2:
        parts.append(f"反转预警触发{reversal['count']}项，注意下跌趋势可能减弱（迹象非确认）。")
    parts.append("仍需关注美联储政策路径及实际利率变化；"
                 "情景概率由模型估计的政策情景、宏观因子与市场状态共同计算，"
                 "并非市场交易隐含概率。")
    return "".join(parts)


def build_forecast(spot, vol_annual, score100, probs, events, regime, short,
                   calib, fx_now, fx_history=None, regional_score=None,
                   premium_now=None, reversal=None, score_by_h=None):
    """装配全部周期的预测（以目标价与概率为核心）。

    v0.9.16 P0-1：新增 score_by_h（可选）。提供时每个期限用自身动力分构建情景树；
    未提供时回退到单一 score100，保持向后兼容（旧调用/孤立测试不受影响）。
    """
    forecasts = {}
    for h in C.HORIZONS:
        h_score = (score_by_h or {}).get(str(h), score100)
        scen = SC.build_scenarios(spot, h, vol_annual, h_score, events, regime, short, calib)
        target = scen["weighted_target"]
        # 把情景分布的 50/80/95 区间作为主区间（替换人为设定的目标宽度）
        # 但仍保留旧的"目标区间"作为交易参考，标注口径不同
        dist_int = scen["intervals"]
        trad_width = C.TARGET_BAND_WIDTH.get(h, 50+h*2)
        half = trad_width/2.0
        trade_band = [round(target-half,2), round(target+half,2)]
        # 人民币黄金独立预测
        rmb = RG.build_rmb_forecast(target, spot, fx_now, fx_history,
                                    regional_score, premium_now, h)
        h_probs = probs.get(str(h)) or probs.get(h) or {}
        # v0.7.0：方向判定必须用【未舍入】的涨跌幅。
        # 展示值 target_change_pct 仍为 3 位小数，但分类以 raw 为准，
        # 避免临界值被舍入翻转（例：30 日 +0.5996% vs 阈值 +0.6%）。
        chg_raw = (target / spot - 1) * 100
        chg_pct = round(chg_raw, 3)
        direction = direction_label(chg_raw, h)   # v0.6.1：核心方向=目标价方向
        # 方向判定与展示值的差异必须留痕，供页面复核
        dir_th = C.DIRECTION_NEUTRAL_PCT.get(h, 0.6)
        _dir_margin = abs(chg_raw) - dir_th
        dir_decision = {
            "direction": direction,
            "threshold_pct": dir_th,
            "change_pct_raw": chg_raw,
            "change_pct_displayed": chg_pct,
            "margin_to_threshold_pct": round(_dir_margin, 6),
            # v0.7.0：与「情景树余量」统一用 pp 口径（百分点），便于横向比较
            "margin_to_threshold_pp": round(_dir_margin, 6),
            "margin_sign": ("inside" if _dir_margin <= 0 else "outside"),
            "rounded_value_could_flip": (
                abs(round(chg_raw, 3) - chg_raw) > 0
                and (abs(round(chg_raw, 3) - dir_th) <= 1e-9
                     or abs(round(chg_raw, 3) + dir_th) <= 1e-9)),
            "note": ("方向由未舍入原值 %s%% 判定（阈值 ±%s%%）；"
                     "页面展示值 %s%% 是同一原值的 3 位小数。"
                     % (round(chg_raw, 6), dir_th, chg_pct)),
        }
        p_dir = prob_direction(h_probs)
        # v0.6.2：后端直接给出合计严格100的整数概率 + 校验信息
        p_int, p_check = prob_ints(h_probs)
        # 方向一致性解释：概率方向与目标价方向可能不同，必须能解释
        if direction == "震荡":
            dir_why = (f"预期涨跌{chg_pct:+.2f}%在方向中性阈值±{dir_th}%内，判为震荡。"
                       f"（按未舍入原值 {chg_raw:+.4f}% 判定，距阈值 {abs(_dir_margin):.4f}pp）")
        elif p_dir == "震荡" or direction in ("偏多","偏空") and \
             ((direction=="偏多" and p_dir=="涨") or (direction=="偏空" and p_dir=="跌")):
            dir_why = f"目标价{direction}，概率侧亦为{p_dir}，方向一致。"
        else:
            dir_why = (f"目标价{direction}，但概率侧最大为「{p_dir}」，两者不同源于："
                       "目标价是情景加权的中枢，概率是涨跌震荡的面积分布；"
                       "中枢上移但大幅震荡或尾部风险未消失时会出现这种分歧。")
        forecasts[str(h)] = {
            "horizon":h, "horizon_unit":"交易日",
            "spot":round(spot,2),
            "target":target,
            "target_change_pct":chg_pct,
            "target_change_pct_raw": chg_raw,
            "direction_decision": dir_decision,
            "median":scen["median"],
            "most_likely":scen["most_likely"],
            "intervals":{
                "p50":dist_int["p50"], "p80":dist_int["p80"], "p95":dist_int["p95"],
                "trade_band":trade_band, "trade_band_width":trad_width,
            },
            "probs":h_probs,
            "probs_int":p_int,             # v0.6.2：合计严格100的整数概率
            "probs_check":p_check,         # v0.6.2：概率合计校验
            "scenarios":scen["scenarios"],
            "prob_sum":scen["prob_sum"],
            "distribution":scen["distribution"],
            "self_check":scen.get("self_check",[]),   # v0.6.3：情景树/区间自动一致性测试
            "consistency":scen.get("consistency",{}),  # v0.6.1：分布一致性诊断
            "rmb_gold":rmb,
            "score100":round(h_score,1),   # v0.9.16：本期限独立动力分（不再是30日主分）
            "score100_global":round(score100,1),  # 30日主分（对照用）
            "signal":direction,             # v0.6.1：核心方向（目标价口径），供历史记录固化
            "score_signal":signal_label(score100),  # 动力分标签（辅助，独立显示）
            "prob_direction":p_dir,         # 概率方向（独立显示）
            "direction_why":dir_why,        # 方向一致性解释
            "conclusion":_conclusion(target, spot, h_probs, regime, scen, reversal),
        }
    return forecasts
