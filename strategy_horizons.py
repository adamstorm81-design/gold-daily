# -*- coding: utf-8 -*-
"""
v0.9.40 多周期交易策略档案（独立只读，不进入预测算法）
================================================================
把「预测期限」「策略持仓周期」「观察区间」「入场触发」四件事分开：
- 短线 scalp 1~3 交易日、波段 swing 5~10 交易日、
  中线 mid 20~60 交易日、长线 long 60~250 交易日。
- 四种策略各自拥有 ATR 窗口、观察区宽度系数、止损/止盈倍数、时间止损与
  宏观风险口径，禁止共用同一套 ATR 倍数与同一观察区间。
- 中线只读引用 30 交易日预测作为参考锚点；长线严禁把 30 日目标外推为半年目标。
- 本模块只提供结构与规则参数，不修改预测引擎、不接真实下单、不宣称收益能力。
"""
import datetime

HORIZON_VERSION = "v0.9.47"
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))

# 策略研究/建议持仓期限只是设计口径，不代表当前数据足以支持所有期限的可靠预测
STRATEGY_HORIZONS = {
    "scalp": {
        "key": "scalp", "label": "短线", "order": 1,
        "research_days": "1～3 交易日", "holding_bars": 3,
        "focus": "短期波动 · 回调 / 反弹 / 短期突破",
        "data_basis": "日线 + 短期 ATR(7) + 近期支撑阻力（无小时线，属降级近似）",
        "atr_window": 7, "zone_atr_k": 0.85, "stop_atr_k": 0.9,
        "tp1_r": 1.2, "tp2_r": 1.8, "min_rr": 1.2, "time_stop_bars": 3,
        "macro_risk": "事件窗口（短期敏感）",
        "use_30d_forecast": False, "allow_30d_extrapolation": False,
        "min_bars": 60,
        "note": "本版无小时线，短线以日线+短期ATR降级近似；止损紧凑、时间止损较短。",
    },
    "swing": {
        "key": "swing", "label": "波段", "order": 2,
        "research_days": "5～10 交易日", "holding_bars": 10,
        "focus": "一轮趋势波动 · 趋势回调 / 反转确认 / 突破回踩",
        "data_basis": "日线趋势、均线、ATR(14)、近期结构高低点",
        "atr_window": 14, "zone_atr_k": 1.35, "stop_atr_k": 1.5,
        "tp1_r": 1.5, "tp2_r": 2.4, "min_rr": 1.5, "time_stop_bars": 10,
        "macro_risk": "事件窗口（避免短期噪声洗出）",
        "use_30d_forecast": False, "allow_30d_extrapolation": False,
        "min_bars": 80,
        "note": "结构止损与分批止盈；与短线使用不同 ATR 窗口与区间宽度。",
    },
    "mid": {
        "key": "mid", "label": "中线", "order": 3,
        "research_days": "20～60 交易日", "holding_bars": 40,
        "focus": "宏观与趋势行情 · 趋势跟随 / 较大级别回调布局",
        "data_basis": "只读 30 交易日预测、30 日 ATR、20～60 日波动范围、周线结构（日线5根聚合近似）",
        "atr_window": 30, "zone_atr_k": 2.2, "stop_atr_k": 2.5,
        "tp1_r": 2.0, "tp2_r": 3.0, "min_rr": 1.8, "time_stop_bars": 40,
        "macro_risk": "宏观趋势与事件风险",
        "use_30d_forecast": True, "allow_30d_extrapolation": False,
        "min_bars": 100,
        "note": "真正只读引用30日预测目标与概率；但30日目标不是成交价，也不保证到达。",
    },
    "long": {
        "key": "long", "label": "长线", "order": 4,
        "research_days": "60～250 交易日", "holding_bars": 120,
        "focus": "中长期配置 · 长期分批建仓 / 趋势持有 / 动态再平衡",
        "data_basis": "90 日波动分布、月线结构（日线20根聚合近似）、宏观趋势（长期数据源待接入）",
        "atr_window": 90, "zone_atr_k": 3.4, "stop_atr_k": 4.0,
        "tp1_r": 2.5, "tp2_r": 4.0, "min_rr": 2.0, "time_stop_bars": 120,
        "macro_risk": "长期宏观环境与配置回撤",
        "use_30d_forecast": False, "allow_30d_extrapolation": False,
        "min_bars": 120,
        "note": "严禁把30日预测目标简单外推为半年目标；长期估值与宏观因子数据不足时直接不生成。",
    },
}

HORIZON_ORDER = ["scalp", "swing", "mid", "long"]

# 四态分离：观察区 / 价格位置 / 确认条件 / 风险权限互不混同
STATE_FIELDS = ("zone_formed", "price_in_zone", "confirmation_met", "risk_permission")

STRATEGY_STATUS_LABELS = {
    "insufficient_data": "数据不足，暂不生成",
    "no_opportunity": "当前周期无机会",
    "waiting": "观察区等待形成",
    "near_trigger": "接近观察区，继续观察",
    "price_in_zone": "价格已进入观察区，等待确认",
    "pending_confirmation": "价格已入区，确认条件未满足",
    "confirmed": "研究条件已确认（仍需交易权限）",
    "invalidated": "结构失效",
    "expired": "观察期限已结束",
    "risk_blocked": "风险限制不允许新开仓",
}

BLOCK_REASON_EXTRA = {
    "horizon_data_insufficient": "该周期历史/结构数据不足，暂不生成策略",
    "no_ev_probability": "缺少该期限方向概率，EV 未知，仅研究候选",
    "forecast_horizon_mismatch": "预测概率期限与策略持仓期限不匹配",
    "long_30d_extrapolation_forbidden": "长线禁止外推30日预测目标",
    "time_stop_active": "已接近时间止损观察窗口",
}

PROFILE_NOTE = ("四种策略独立计算观察区、入场触发、止损止盈、时间止损、R:R、EV 与风险闸门；"
                "研究模式只影响候选展示，绝不绕过风险权限；真实成熟样本 0，全部策略未验证。")


def get_horizon(key):
    return STRATEGY_HORIZONS.get(key) or {}


def horizon_list():
    return [dict(STRATEGY_HORIZONS[k]) for k in HORIZON_ORDER]


def status_label(status):
    return STRATEGY_STATUS_LABELS.get(status, status)


def self_test_cases():
    """纳入 trading_decision_suite 的自检（结构/隔离/不外推）。"""
    return [
        ("v0940_h1", "四策略键与顺序固定",
         HORIZON_ORDER == ["scalp", "swing", "mid", "long"]
         and set(STRATEGY_HORIZONS) == set(HORIZON_ORDER)),
        ("v0940_h2", "四策略ATR窗口与区间系数互不相同",
         len({STRATEGY_HORIZONS[k]["atr_window"] for k in HORIZON_ORDER}) == 4
         and len({STRATEGY_HORIZONS[k]["zone_atr_k"] for k in HORIZON_ORDER}) == 4
         and len({STRATEGY_HORIZONS[k]["stop_atr_k"] for k in HORIZON_ORDER}) == 4),
        ("v0940_h3", "仅中线只读引用30日预测",
         sum(1 for k in HORIZON_ORDER if STRATEGY_HORIZONS[k]["use_30d_forecast"]) == 1
         and STRATEGY_HORIZONS["mid"]["use_30d_forecast"] is True),
        ("v0940_h4", "禁止将30日目标外推至长线",
         all(STRATEGY_HORIZONS[k]["allow_30d_extrapolation"] is False for k in HORIZON_ORDER)),
        ("v0940_h5", "四态分离字段齐全",
         set(STATE_FIELDS) == {"zone_formed", "price_in_zone", "confirmation_met", "risk_permission"}),
        ("v0940_h6", "研究期限按短/波/中/长递增",
         [STRATEGY_HORIZONS[k]["holding_bars"] for k in HORIZON_ORDER] == [3, 10, 40, 120]),
    ]
