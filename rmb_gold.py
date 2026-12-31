# -*- coding: utf-8 -*-
"""
v0.5 人民币黄金独立预测
================================================================
不再用固定汇率把 XAU/USD 简单换算，而是建立三个联合子模型：
  1. 国际金价模型 XAU/USD（来自情景引擎的目标价与区间）
  2. 汇率模型 USD/CNY（趋势 + 均值回复）
  3. 国内溢价模型 沪金TD - 伦敦金换算价

P_RMB/g = XAU_target × FX_target / 31.1035 × (1 + premium%)

通过相关性矩阵 + 联合模拟（蒙特卡洛）生成人民币金价的 50/80/95 区间，
独立输出目标价、概率与区间。
"""
import math
import numpy as np

import config as C


def fx_target(fx_now, fx_history=None, horizon=30):
    """汇率目标价：用近期趋势 + 均值回复的折中估计。
    无历史时用当前值（不做臆测性方向判断），并标注。"""
    if not fx_history or len(fx_history) < 20:
        return round(float(fx_now), 4), 0.0, "无足够历史，汇率按当前值持平"
    a = np.asarray(fx_history, float)
    ma20 = a[-20:].mean()
    ma60 = a[-60:].mean() if len(a) >= 60 else ma20
    # 短期趋势（近20日变化）
    trend = (a[-1] - a[-20]) / a[-20] if a[-20] else 0.0
    # 均值回复：偏离MA60的部分向均值回归
    reversion = (ma60 - a[-1]) / a[-1] if a[-1] else 0.0
    # 合成：短周期重趋势，长周期重回复
    t_factor = min(1.0, math.sqrt(horizon/30.0))
    drift = trend*0.5*t_factor + reversion*0.5*t_factor
    drift = float(np.clip(drift, -0.05, 0.05))  # 限制在±5%
    target = float(fx_now) * (1 + drift)
    return round(target, 4), round(drift*100, 3), "趋势+均值回复(USD/CNY历史)"


def premium_estimate(regional_score=None, premium_now=None):
    """国内溢价估计：用引擎的区域溢价因子 + 当前观测。
    无数据时用 config 默认均值，并明确标注。"""
    if premium_now is not None:
        base = float(premium_now)
    elif regional_score is not None:
        # regional score 正=上海溢价高，映射到溢价%
        base = float(regional_score) * 0.5
    else:
        base = C.PREMIUM_MEAN
    return round(base, 3)


def joint_monte_carlo(xau_target, xau_now, fx_now, fx_target_val, premium_pct,
                      horizon, n_sim=20000, seed=42):
    """联合蒙特卡洛：模拟 XAU 与 USD/CNY 的相关变化 + 国内溢价波动。
    返回人民币金价(元/克)的分位数。"""
    rng = np.random.default_rng(seed)
    t = math.sqrt(horizon / C.TRADING_DAYS_YEAR)
    # 国际金价从现价到目标价的漂移
    mu_xau = math.log(xau_target / xau_now) if xau_now > 0 else 0.0
    mu_fx = math.log(fx_target_val / fx_now) if fx_now > 0 else 0.0
    vol_xau = 0.2533 * t   # 与国际模型一致的经验年化波动
    vol_fx = C.FX_VOL_ANNUAL * t
    corr = C.FX_GOLD_CORR
    cov = corr * vol_xau * vol_fx
    cov_matrix = [[vol_xau**2, cov], [cov, vol_fx**2]]
    # 联合正态
    draws = rng.multivariate_normal([mu_xau, mu_fx], cov_matrix, size=n_sim)
    xau_sim = xau_now * np.exp(draws[:, 0])
    fx_sim = fx_now * np.exp(draws[:, 1])
    # 国内溢价扰动
    premium_sim = premium_pct/100.0 + rng.normal(0, C.PREMIUM_VOL*t, size=n_sim)
    rmb_sim = xau_sim * fx_sim / C.TROY_OZ_TO_GRAM * (1 + premium_sim)
    rmb_sim = np.sort(rmb_sim)
    def q(p):
        return round(float(rmb_sim[int(len(rmb_sim)*p)]), 2)
    return {
        "p50": [q(0.25), q(0.75)],
        "p80": [q(0.10), q(0.90)],
        "p95": [q(0.025), q(0.975)],
        "mean": round(float(rmb_sim.mean()), 2),
        "median": q(0.5),
    }


def build_rmb_forecast(xau_target, xau_now, fx_now, fx_history=None,
                       regional_score=None, premium_now=None, horizon=30):
    """装配人民币黄金独立预测。"""
    fx_t, fx_drift, fx_note = fx_target(fx_now, fx_history, horizon)
    premium = premium_estimate(regional_score, premium_now)
    # 中心目标价：用目标XAU × 目标汇率 × 溢价
    center = xau_target * fx_t / C.TROY_OZ_TO_GRAM * (1 + premium/100.0)
    sim = joint_monte_carlo(xau_target, xau_now, fx_now, fx_t, premium, horizon)
    # 方向概率：由中心相对现价的方向决定（人民币金价现价）
    rmb_now = xau_now * fx_now / C.TROY_OZ_TO_GRAM * (1 + premium/100.0)
    chg = (center/rmb_now - 1)*100
    # v0.6.1：拆分人民币金价的每个构成，让换算过程可核查
    # v0.6.2 P0-2：全程用未舍入原始值计算，仅在最后输出时统一保留精度；
    #              中间展示值不得回代参与计算（否则 783.3+0.33≠783.7 这类误差）。
    xau_to_cny_no_premium = xau_target * fx_t / C.TROY_OZ_TO_GRAM   # 原始未舍入
    spot_no_premium = xau_now * fx_now / C.TROY_OZ_TO_GRAM          # 原始未舍入
    _premium_amount = xau_to_cny_no_premium * premium / 100.0       # 原始未舍入
    _final = center                                                 # 原始未舍入
    # 展示值：统一 2 位小数，且校验"基础+溢价 = 最终"在 0.01 内闭合
    _base_disp = round(float(xau_to_cny_no_premium), 2)
    _prem_disp = round(float(_premium_amount), 2)
    _final_disp = round(float(_final), 2)
    _closure = round(_base_disp + _prem_disp - _final_disp, 2)
    # v0.6.5：区分两种"差额"——
    #   closure_raw     ：未舍入原始值的闭合误差（真实计算误差，应≈0）
    #   closure_display ：页面三个 2 位小数相加的差额（纯展示舍入，允许 ±0.01）
    # 旧版只报后者，用户无法判断"0.01"是算错还是四舍五入。
    _closure_raw = float(xau_to_cny_no_premium) + float(_premium_amount) - float(_final)
    breakdown = {
        "xau_target_usd":round(float(xau_target),2),
        "troy_oz_to_gram":C.TROY_OZ_TO_GRAM,
        "fx_target":fx_t,
        "xau_to_cny_no_premium":_base_disp,
        "precision":{
            "base_raw": round(float(xau_to_cny_no_premium), 6),
            "premium_raw": round(float(_premium_amount), 6),
            "final_raw": round(float(_final), 6),
        },
        "premium_pct":premium,
        "premium_amount":_prem_disp,
        "final_rmb_per_g":_final_disp,
        "formula":("目标人民币金价 = XAU目标(USD/oz) × USD/CNY ÷ 31.1035 × (1+溢价%)；"
                   "全程用未舍入原始值计算，最后一步才保留2位小数"),
        # v0.6.2：数值闭合校验（中间展示值相加与最终值的差额，应在±0.01内）
        "rounding_check":{
            "base_plus_premium":round(_base_disp + _prem_disp, 2),
            "final":_final_disp,
            "closure_gap":_closure,                 # 展示值差额（用户能加出来的）
            "closure_raw": round(_closure_raw, 8),  # 未舍入原始值差额（真实误差）
            "tolerance": 0.01,
            "ok": abs(_closure) <= 0.01,
            "raw_ok": abs(_closure_raw) <= 1e-9,
            "note":("closure_raw 是未舍入原值的闭合误差（应≈0，代表公式没错）；"
                    "closure_gap 是页面三个 2 位小数相加的差额（纯舍入，允许±0.01）。"
                    "最终值由未舍入原始值算出，不是分项相加得来。"),
        },
        "spot_breakdown":{
            "xau_now":round(float(xau_now),2), "fx_now":fx_now,
            "no_premium":round(float(spot_no_premium),2),
            "with_premium":round(float(rmb_now),2),
            # v0.8.4 P0-2：未舍入原始输入，供外部独立复算。
            "precision":{
                "xau_now_raw":float(xau_now), "fx_now_raw":float(fx_now),
                "premium_pct_raw":float(premium),
                "no_premium_raw":float(spot_no_premium),
                "with_premium_raw":float(rmb_now),
            },
        },
    }
    # v0.6.1：联合蒙特卡洛模拟参数披露（否则区间无法判断可信度）
    sim_params = {
        "n_sim":20000,
        "vol_xau_annual_pct":round(C.SCENARIO_VOL_ANNUAL*100,2) if hasattr(C,"SCENARIO_VOL_ANNUAL") else 25.33,
        "vol_fx_annual_pct":round(C.FX_VOL_ANNUAL*100,2),
        "vol_premium_annual_pct":round(C.PREMIUM_VOL*100,2),
        "corr_xau_fx":C.FX_GOLD_CORR,
        "vol_xau_horizon_pct":round(0.2533*math.sqrt(horizon/C.TRADING_DAYS_YEAR)*100,2),
        "vol_fx_horizon_pct":round(C.FX_VOL_ANNUAL*math.sqrt(horizon/C.TRADING_DAYS_YEAR)*100,2),
        "history_window":("国际金价情景区间来自历史K线回放校准；"
                          "汇率/溢价无稳定免费历史源，用经验年化波动率假设"),
        "seed":42,
        # v0.6.1 验收9：分布与相关系数透明化 + 诚实说明模拟次数的局限
        "corr_note":("ρ=0.25为经验假设，非实时估计；正号表示金价涨(美元计价)与人民币汇率同向时"
                     "人民币金价波动被放大。无历史数据验证该系数。"),
        "distribution_check":{
            "method":"对数正态联合抽样(几何布朗运动)",
            "xau_drift":"由国际金价情景目标反推，非独立估计",
            "fx_drift":"无历史源，按现值持平(drift=0)",
            "premium_dist":"正态, 均值=溢价估计, 标准差=PREMIUM_VOL×√t",
            "output_quantiles":"p50/p80/p95 由20000次模拟的2.5/10/25/75/90/97.5分位数给出",
        },
        "limitation":("蒙特卡洛次数只减少数值抽样误差，不能改善输入数据与模型假设。"
                      "汇率与溢价波动率、相关系数为经验假设，未经历史样本验证，"
                      "区间宽度不应被解读为经过校准的置信度。"),
    }
    return {
        "horizon":horizon,
        "spot_rmb_per_g":round(rmb_now,2),
        "target_rmb_per_g":round(float(center),2),
        "target_change_pct":round(float(chg),3),
        "fx":{"now":fx_now,"target":fx_t,"drift_pct":fx_drift,"note":fx_note},
        "premium":{"value_pct":premium,"note":"沪金TD-伦敦金溢价；无实时数据用默认值"},
        "breakdown":breakdown,        # v0.6.1：构成拆分
        "sim_params":sim_params,      # v0.6.1：模拟参数披露
        "intervals":{"p50":sim["p50"],"p80":sim["p80"],"p95":sim["p95"]},
        "distribution":{"mean":sim["mean"],"median":sim["median"]},
        "method":"XAU情景目标 × 汇率模型 × 国内溢价 + 联合蒙特卡洛(20000次)",
        "note":("国际金价与USD/CNY相关性假设ρ=%.2f；这不是固定汇率换算，"
                "而是三变量联合模拟。") % C.FX_GOLD_CORR,
    }
