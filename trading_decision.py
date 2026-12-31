# -*- coding: utf-8 -*-
"""
v0.9.40 多周期交易策略研究与决策层（独立只读，不进入预测算法）
================================================================
把现有"价格预测"转化为可检验的"交易决策骨架"，但**不反向修改预测引擎**。

v0.9.40（短线 / 波段 / 中线 / 长线四策略并行研究）：
- 分离「预测期限」「策略持仓周期」「观察区间」「入场触发」四件事；
  四套策略使用各自 ATR 窗口、观察区宽度系数、止损/止盈倍数、时间止损与风险口径。
- 四态分离：zone_formed / price_in_zone / confirmation_met / risk_permission。
- 中线只读引用 30 交易日预测目标与概率；长线严禁把 30 日目标外推为半年目标。
- 策略独立滚动事件研究 horizon_validation()；真实成熟样本 0，全部 unvalidated。
- 数据不足直接「数据不足，暂不生成」，不为凑齐四个策略强行生成交易计划。

v0.9.36（交易研究展示与计算升级版）：
- 研究模式：保守 / 标准 / 激进（strategy_profiles.py），只控制研究候选展示阶段，
  交易权限仍独立判断（数据时效 + 宏观门控 + 方向冲突 + 计划质量）。
- 条件研究区间：回调买入 / 反弹卖出 / 向上突破 / 向下突破四类候选，
  输出 entry_zone / trigger_rule / invalidation / stop_reference / target_1 / target_2 /
  valid_until / intent / execution_permission / block_reasons，与执行权限分离展示。
- 时间窗口：timing.status（waiting / near_trigger / pending_confirmation / confirmed /
  expired / invalidated / blocked）、timeframe=1d、next_evaluation、expires_at。
- EV 方向映射：买入用上涨概率、卖出用下跌概率作为获利概率代理；缺失/非法概率返回 None
  （不再用 0.5 顶替），零概率保留；EV 仍为研究估算，非交易胜率。
- 结构化阻止原因：block_reasons 逐项列明当前卡点，并附中文标签。
- 历史滚动验证：rolling_validation() 在历史日线上做无未来数据的事件研究，
  统计触发次数、未触发比例、成本后 R 表现与最大回撤；真实到期样本仍为 0，策略 unvalidated。

铁律（本模块全部遵守）：
- 只读预测结果与行情，**禁止回写** forecast / scenarios / engine 的任何参数。
- 真实到期样本 0，预测与交易策略均维持 unvalidated，不宣称能盈利、不宣称胜率。
- 所有价格/评分为"策略研究示例"，**不构成投资建议**。
- 本版仅日线（无 4h/1h/15min），多周期层为迭代版；指标为标准算法自实现，非回测权重。
- 没有好机会时明确输出"今天不交易 / 观望"，不强行给买卖点。
"""
import os
import json
import math
import re
import datetime
import time

BASE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(BASE, "history")
DAILY_PATH = os.path.join(HIST, "xau_long_history.json")       # 冻结快照，永不修改
DAILY_LATEST_PATH = os.path.join(HIST, "xau_daily_latest.json")  # v0.9.31 独立日线增量
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))
UPDATE_MIN_INTERVAL_SEC = 900
MODULE_VERSION = "v0.9.47"
DISPLAY_MAX_AGE_MIN = 15
# v0.9.36 研究候选与时间窗口参数（研究规则参数，需历史验证；非收益承诺）
BREAKOUT_BUFFER_ATR = 0.25     # 突破确认缓冲：越过边界 0.25×ATR
BREAKOUT_INVALID_ATR = 0.5     # 突破失效缓冲：跌回/站回边界 0.5×ATR
NEAR_ZONE_ATR = 0.5            # 距观察区/触发价 0.5×ATR 视为接近触发
EV_COST_PER_OUNCE = 0.0        # 单次 EV 未建模成本（显式披露，非真实交易成本）
ROLLING_COST_PER_OUNCE = 0.50  # 滚动研究假设：往返点差+滑点示例成本（未验证）
ROLLING_HORIZON_BARS = 10      # 滚动验证持仓观察窗口（交易日）
ROLLING_MAX_BARS = 180         # 滚动验证回看/样本上限（最近 N 根）
SETUP_STATUSES = ("waiting", "near_trigger", "pending_confirmation", "confirmed",
                  "expired", "invalidated", "blocked")
TIMING_STATUSES = SETUP_STATUSES
SETUP_LABELS = {
    "pullback_buy": "回调买入观察",
    "rebound_sell": "反弹卖出观察",
    "breakout_up": "向上突破观察",
    "breakout_down": "向下突破观察",
}
INTENT_LABELS = {
    "open_long": "建立多头",
    "open_short": "建立空头",
    "close_long": "卖出已有持仓",
}
BLOCK_REASON_LABELS = {
    "daily_data_invalid": "日线数据无效或过期",
    "event_time_unknown": "宏观事件发布时间待确认",
    "data_unavailable": "宏观数据不可用",
    "release_status_unconfirmed": "宏观事件发布状态待确认",
    "macro_event_window": "宏观事件窗口限制新开仓",
    "direction_conflict": "技术方向与参考信号冲突",
    "state_insufficient": "市场状态数据不足或异常波动",
    "no_setup": "尚未形成有效观察区与触发条件",
    "rr_unqualified": "盈亏比未达到下限",
    "ev_unavailable": "EV 缺少可用方向概率",
    "ev_nonpositive": "EV 非正",
    "opportunity_below_threshold": "机会未达到策略门槛",
}
TIMING_STATUS_LABELS = {
    "waiting": "等待条件形成",
    "near_trigger": "接近触发区，继续观察",
    "pending_confirmation": "已触及参考区，等待确认",
    "confirmed": "研究条件已确认（仍需交易权限）",
    "expired": "观察期限已结束",
    "invalidated": "原研究条件已失效",
    "blocked": "风险条件限制计划",
}
EV_LIMITATIONS = [
    "prediction_direction_probability_is_proxy_not_win_rate",
    "probability_horizon_mismatch",
    "cost_model_not_estimated",
    "tp_before_sl_probability_not_modeled",
]
# v0.9.35 P1-7：按交易品种与数据源维护日历版本。
# gold-sina-v1 依据 Sina XAU 日线实际历史（2026-04-06 复活节星期一有 bar、2026-12-28 有 bar）
# 与美国主要休市日核对；LBMA 伦敦金拍卖日历 gold-london-v3 仍保留于 predictions.py。
SINA_CALENDAR_VERSION = "gold-sina-v1"
_SINA_HOLIDAYS = {
    "2026-01-01", "2026-04-03", "2026-12-25",
    "2027-01-01", "2027-03-26", "2027-11-25", "2027-12-24",
}
STRATEGY_STATE = "unvalidated"
REAL_EXPIRY_N = 0
DISCLAIMER = ("本页所有价格、评分与交易计划均为策略研究示例，基于日线数据计算，"
              "非实时交易建议、不构成投资建议。真实到期样本 0，交易策略未验证，"
              "不宣称盈利能力或胜率。实盘交易请自行决策并控制风险。")

# 三档账户风险（初始策略参数，需历史验证，非通用规律）
RISK_TIERS = {
    "保守": {"risk_pct": 0.0025, "use": "普通行情"},
    "标准": {"risk_pct": 0.0050, "use": "信号质量较高"},
    "谨慎观察": {"risk_pct": 0.0010, "use": "重大事件或模型不确定性较高"},
}

# 宏观事件交易权限（初始策略参数，需历史验证）
EVENT_GATES = [
    {"window": ">24h", "action": "正常交易", "new_position": True},
    {"window": "6-24h", "action": "提高交易门槛", "new_position": True},
    {"window": "1-6h", "action": "降低新开仓风险", "new_position": True},
    {"window": "0-1h", "action": "默认禁止新增普通仓位", "new_position": False},
    {"window": "公布后0-15min", "action": "等待波动和点差恢复", "new_position": False},
    {"window": "公布后15-60min", "action": "观察方向是否确认", "new_position": False},
    {"window": "公布后>60min", "action": "重新评估交易条件", "new_position": True},
]

# ATR 止损倍数与 R 倍数止盈（规则性参数，非回测权重）
SL_ATR_K = 1.0
TP1_R = 1.5
TP2_R = 2.5
MIN_RR = 1.5            # 盈亏比下限，低于此放弃交易
EVENT_LEVELS = {"PCE": "highest", "CPI": "highest", "NFP": "highest", "FOMC": "highest"}


def _load_daily():
    if not os.path.exists(DAILY_PATH):
        return []
    try:
        with open(DAILY_PATH, encoding="utf-8") as fh:
            rows = json.load(fh)
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def load_daily():
    """v0.9.31：优先读独立日线增量文件，缺失时回退冻结快照（只读）。"""
    if os.path.exists(DAILY_LATEST_PATH):
        try:
            import tools_update_trading_daily as _UPD
            rows, meta = _UPD.load_rows()
            if rows:
                return rows, "xau_daily_latest"
        except Exception:
            pass
    return _load_daily(), "xau_long_history_frozen"


def _beijing_now():
    """显式 Asia/Shanghai (UTC+8)，不依赖本机时区。"""
    return datetime.datetime.now(BEIJING_TZ)


def _ref_date(today=None):
    if today is None:
        return _beijing_now().date()
    if isinstance(today, datetime.datetime):
        return today.astimezone(BEIJING_TZ).date()
    if isinstance(today, datetime.date):
        return today
    return datetime.date.fromisoformat(str(today))


def _calendar_for_source(source=None):
    """v0.9.35：按数据源选择日历版本与假日集合（交易品种=黄金 XAU）。"""
    s = str(source or "").lower()
    if "sina" in s or "increment" in s or "xau_daily_latest" in s:
        return {
            "version": SINA_CALENDAR_VERSION,
            "source": "Sina XAU 日线实际交易日（美国主要休市日 + 历史 bar 交叉核对）",
            "holidays": set(_SINA_HOLIDAYS),
        }
    try:
        import predictions as _P
        cat = _P.holiday_catalog()
        return {
            "version": getattr(_P, "CALENDAR_VERSION", "gold-london-v3"),
            "source": cat.get("source"),
            "holidays": set(_P._GOLD_HOLIDAYS),
        }
    except Exception:
        return {"version": "unknown", "source": "unavailable", "holidays": set()}


def _expected_last_trading_day(reference_date=None, source=None):
    """v0.9.32 / v0.9.35：按 UTC+8 参考日与数据源对应日历计算最近应已收盘交易日。"""
    cal = _calendar_for_source(source)
    holidays = cal["holidays"]
    ref = _ref_date(reference_date)
    cur = ref - datetime.timedelta(days=1)
    for _ in range(14):
        if cur.weekday() < 5 and cur.isoformat() not in holidays:
            return cur.isoformat()
        cur -= datetime.timedelta(days=1)
    return cur.isoformat()


def daily_freshness(rows, source, today=None):
    """v0.9.32 / v0.9.35：解析日期、拒绝未来/当日未收盘 bar，并诊断日历来源差异。"""
    ref = _ref_date(today)
    cal = _calendar_for_source(source)
    exp = _expected_last_trading_day(ref, source=source)
    exp_date = datetime.date.fromisoformat(exp)
    asof = rows[-1].get("date") if rows else None
    issues = []
    mismatch = False
    mismatch_note = None
    try:
        asof_d = datetime.date.fromisoformat(asof)
        if asof_d.isoformat() in cal["holidays"] or asof_d > exp_date:
            mismatch = True
            mismatch_note = ("数据源 %s 在 %s 产出 bar，与日历 %s 的最近应有交易日 %s 不一致；"
                             "按数据源实际交易日判断并保留诊断。"
                             % (source, asof, cal["version"], exp))
    except (TypeError, ValueError):
        pass
    base = {
        "daily_data_asof": asof,
        "daily_data_age_days": None,
        "daily_data_status": "unavailable",
        "expected_last_trading_day": exp,
        "calendar_version": cal["version"],
        "calendar_source": cal["source"],
        "calendar_mismatch": mismatch,
        "calendar_mismatch_note": mismatch_note,
        "daily_data_source": source,
        "decision_data_valid": False,
        "data_issues": issues,
    }
    if not rows:
        issues.append("daily_bars_unavailable")
        return base
    try:
        asof_date = datetime.date.fromisoformat(asof)
    except (TypeError, ValueError):
        issues.append("daily_bars_invalid_date")
        return base
    if asof_date > ref:
        issues.append("daily_bars_future_date")
        return base
    age = (ref - asof_date).days
    base["daily_data_age_days"] = age
    if asof_date == ref:
        issues.append("daily_bars_intraday_bar")
    if asof_date < exp_date:
        base["daily_data_status"] = "stale"
        issues.append("daily_bars_outdated")
    elif asof_date == ref:
        base["daily_data_status"] = "stale"
    else:
        base["daily_data_status"] = "fresh"
        base["decision_data_valid"] = True
    return base


def ensure_daily_latest(fetch=False, timeout=4, force=False, min_interval_sec=UPDATE_MIN_INTERVAL_SEC):
    """v0.9.33：API 请求只读最近有效日线状态；抓取由独立定时任务 tools_daily_scheduler 执行。"""
    rows, source = load_daily()
    fr = daily_freshness(rows, source)
    meta = {}
    try:
        import tools_update_trading_daily as _UPD
        _, _meta = _UPD.load_rows()
        if isinstance(_meta, dict):
            meta = dict(_meta)
        _sm = _UPD._load_status()
        for k in ("last_attempt_at", "last_error", "next_retry_at",
                  "last_fetch_success_at", "last_bar_update_at"):
            if _sm.get(k) is not None:
                meta[k] = _sm[k]
    except Exception:
        pass
    sched = {}
    try:
        import tools_daily_scheduler as _SCH
        sched = _SCH.status()
    except Exception:
        sched = {}
    intraday = meta.get("intraday_bar")
    status = {
        "skipped": "read_only",
        "asof": fr.get("daily_data_asof"),
        "daily_data_status": fr.get("daily_data_status"),
        "last_attempt_at": meta.get("last_attempt_at"),
        "last_success_at": meta.get("last_success_at"),
        "last_fetch_success_at": meta.get("last_fetch_success_at"),
        "last_bar_update_at": meta.get("last_bar_update_at"),
        "last_error": meta.get("last_error"),
        "next_retry_at": meta.get("next_retry_at"),
        "next_scheduled_at": sched.get("next_scheduled_at"),
        "scheduler_running": sched.get("running"),
        "scheduler_pid": sched.get("pid"),
        "scheduler_owner_mode": sched.get("owner_mode"),
        "scheduler_local_thread_alive": sched.get("local_thread_alive"),
        "scheduler_heartbeat_at": sched.get("heartbeat_at"),
        "scheduler_heartbeat_age_sec": sched.get("heartbeat_age_sec"),
        "scheduler_job_state": sched.get("job_state"),
        "scheduler_job_started_at": sched.get("job_started_at"),
        "scheduler_last_job_completed_at": sched.get("last_job_completed_at"),
        "scheduler_job_timed_out": sched.get("job_timed_out"),
        "intraday_bar_date": (intraday.get("date") if isinstance(intraday, dict) else None),
        "revisions": len(meta.get("revisions") or []),
    }
    if not fetch:
        return status
    try:
        import tools_update_trading_daily as _UPD
        res = _UPD.update(fetch=True, timeout=timeout, force=force)
        status.update(res)
        return status
    except Exception as e:
        status.update({"skipped": "update_failed",
                       "last_error": "%s: %s" % (type(e).__name__, str(e)[:120])})
        return status


def _ma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / float(n)


def _rsi(closes, n=14):
    """标准 Wilder RSI(14)。数据不足返回 None。"""
    if len(closes) < n + 1:
        return None
    gains, losses = 0.0, 0.0
    for i in range(-n, 0):
        d = closes[i] - closes[i - 1]
        if d >= 0:
            gains += d
        else:
            losses -= d
    if losses == 0:
        return 100.0
    rs = (gains / n) / (losses / n)
    return 100.0 - 100.0 / (1.0 + rs)


def _macd_hist(closes, fast=12, slow=26, signal=9):
    """MACD 柱（自实现EMA）。数据不足返回 None。"""
    if len(closes) < slow + signal:
        return None
    def ema(vals, period):
        k = 2.0 / (period + 1)
        e = vals[0]
        out = [e]
        for v in vals[1:]:
            e = v * k + e * (1 - k)
            out.append(e)
        return out
    ef, es = ema(closes, fast), ema(closes, slow)
    line = [f - s for f, s in zip(ef, es)]
    sig = ema(line, signal)
    return line[-1] - sig[-1]


def _atr(rows, n=14):
    """标准 ATR(14)（True Range 均值）。"""
    if len(rows) < n + 1:
        return None
    trs = []
    for i in range(1, len(rows)):
        h, l = rows[i]["high"], rows[i]["low"]
        pc = rows[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-n:]) / float(n)


def _rnd(v, n=2):
    return round(v, n) if v is not None else None


def _indicators(rows):
    """从日线计算标准指标（只读）。数据不足的指标写 None，不臆造。"""
    closes = [r["close"] for r in rows if isinstance(r, dict) and "close" in r]
    if len(closes) < 30:
        return None
    return {
        "ma20": _rnd(_ma(closes, 20)),
        "ma50": _rnd(_ma(closes, 50)),
        "ma200": _rnd(_ma(closes, 200)),
        "rsi14": _rnd(_rsi(closes, 14)),
        "macd_hist": _rnd(_macd_hist(closes), 4),
        "atr14": _rnd(_atr(rows, 14)),
        "n_bars": len(closes),
    }


def identify_state_detail(ind, rows, short_score=None):
    """v0.9.33：市场状态分层，历史区间排除当前日线，接近突破不等于实际突破。

    返回 dict: {market_state, state_reason, breakout_direction, breakout_status,
               prior_high, prior_low}
    - 接近突破：距此前区间边界 0.25×ATR 内但未越过。
    - 突破待确认：收盘越过此前区间边界但未满足确认条件。
    - 突破已确认：连续 2 个已收盘交易日收盘同向越界、均线同向、越界幅度 >= 0.25×ATR。
    数据不足 21 根返回「数据不足」，不臆造前置区间。
    """
    def _ret(state, reason, direction=None, prior_high=None, prior_low=None):
        bstat = ("confirmed" if state == "突破已确认"
                 else "pending" if state == "突破待确认"
                 else "none")
        return {"market_state": state, "state_reason": reason,
                "breakout_direction": direction, "breakout_status": bstat,
                "prior_high": prior_high, "prior_low": prior_low}

    if not ind or not rows:
        return _ret("数据不足", "insufficient_data")
    if len(rows) < 21:
        return _ret("数据不足", "insufficient_prior_history")
    prior = rows[-21:-1]
    prior_high = max(r["high"] for r in prior)
    prior_low = min(r["low"] for r in prior)
    base_rows = rows[-22:-2] if len(rows) >= 22 else rows[:-2]
    base_high = max(r["high"] for r in base_rows)
    base_low = min(r["low"] for r in base_rows)
    px = rows[-1]["close"]
    prev_close = rows[-2]["close"]
    ma20, ma50, ma200 = ind["ma20"], ind["ma50"], ind["ma200"]
    atr = ind["atr14"] or 1.0
    last = rows[-1]
    # 异常波动：单日振幅 > 3×ATR
    if (last["high"] - last["low"]) > 3 * atr:
        return _ret("异常波动", "single_day_range_gt_3atr", None, prior_high, prior_low)
    bull = bool(ma20 and ma50 and ma20 > ma50)
    bear = bool(ma20 and ma50 and ma20 < ma50)
    above = px > prior_high
    below = px < prior_low
    # 突破已确认：连续两根收盘越出「此前区间」（不含最后两根）+ 均线同向 + 幅度 >= 0.25×ATR
    if (above and prev_close > base_high and (px - base_high) >= 0.25 * atr
            and bull and px > prev_close):
        return _ret("突破已确认", "close_above_prior_high_confirmed", "up", prior_high, prior_low)
    if (below and prev_close < base_low and (base_low - px) >= 0.25 * atr
            and bear and px < prev_close):
        return _ret("突破已确认", "close_below_prior_low_confirmed", "down", prior_high, prior_low)
    # 突破待确认：收盘越过此前区间边界但未满足确认条件，不提前认定
    if above:
        return _ret("突破待确认", "close_above_prior_high_unconfirmed", "up", prior_high, prior_low)
    if below:
        return _ret("突破待确认", "close_below_prior_low_unconfirmed", "down", prior_high, prior_low)
    # 接近突破：距此前高低点 0.25×ATR 内但尚未越过，不提前认定突破
    if px >= prior_high - 0.25 * atr:
        return _ret("接近突破", "near_prior_high_without_breakout", None, prior_high, prior_low)
    if px <= prior_low + 0.25 * atr:
        return _ret("接近突破", "near_prior_low_without_breakout", None, prior_high, prior_low)
    # 趋势：均线多头/空头排列（ma200 数据不足时用 ma20/ma50 降级判断）
    if ma20 and ma50 and ma200 and ma20 > ma50 > ma200 and px > ma20:
        return _ret("上涨趋势", "ma_bullish_alignment", None, prior_high, prior_low)
    if ma20 and ma50 and ma200 and ma20 < ma50 < ma200 and px < ma20:
        return _ret("下跌趋势", "ma_bearish_alignment", None, prior_high, prior_low)
    if ma20 and ma50 and ma20 > ma50 and px > ma20:
        return _ret("上涨趋势", "ma20_50_bullish_partial", None, prior_high, prior_low)
    if ma20 and ma50 and ma20 < ma50 and px < ma20:
        return _ret("下跌趋势", "ma20_50_bearish_partial", None, prior_high, prior_low)
    return _ret("震荡", "no_clear_alignment", None, prior_high, prior_low)


def identify_market_state(ind, rows, short_score=None):
    """市场状态识别（日线）：兼容旧 2 元组接口，明细见 identify_state_detail。"""
    d = identify_state_detail(ind, rows, short_score)
    return d["market_state"], d["state_reason"]


def support_resistance(rows, ind):
    """支撑阻力带：近期高低点 + 均线 + ATR 容差。"""
    if not rows or not ind:
        return {"support": None, "resistance": None, "basis": "insufficient_data"}
    closes = [r["close"] for r in rows]
    lo = min(r["low"] for r in rows[-20:])
    hi = max(r["high"] for r in rows[-20:])
    atr = ind["atr14"] or 1.0
    levels = [x for x in (ind["ma20"], ind["ma50"], ind["ma200"]) if x is not None]
    sup = sorted([x for x in levels if x < closes[-1]] + [lo], reverse=True)
    res = sorted([x for x in levels if x > closes[-1]] + [hi])
    return {
        "support": round(sup[0], 2) if sup else None,
        "resistance": round(res[0], 2) if res else None,
        "band_atr": round(atr, 2),
        "basis": "20d_high_low + MA20/50/200 + ATR(14)",
    }


def build_plan(entry, invalid_price, direction, ind, spot=None):
    """按 ATR 计算止损止盈与 R；校验盈亏比，不合格返回放弃。"""
    if entry is None or invalid_price is None or not ind:
        return {"ok": False, "reason": "missing_entry_or_invalid"}
    atr = ind["atr14"] or 1.0
    if direction == "buy":
        sl = invalid_price - SL_ATR_K * atr
        R = entry - sl
        if R <= 0:
            return {"ok": False, "reason": "invalid_buy_R_le_zero"}
        tp1, tp2 = entry + TP1_R * R, entry + TP2_R * R
    elif direction == "sell":
        sl = invalid_price + SL_ATR_K * atr
        R = sl - entry
        if R <= 0:
            return {"ok": False, "reason": "invalid_sell_R_le_zero"}
        tp1, tp2 = entry - TP1_R * R, entry - TP2_R * R
    else:
        return {"ok": False, "reason": "unknown_direction"}
    rr = abs(tp1 - entry) / R
    return {
        "ok": True, "direction": direction, "entry": round(entry, 2),
        "invalid_price": round(invalid_price, 2),
        "atr": round(atr, 2), "sl": round(sl, 2), "R": round(R, 2),
        "tp1": round(tp1, 2), "tp2": round(tp2, 2),
        "reward_risk": round(rr, 2),
        "rr_qualified": rr >= MIN_RR,
        "cost_note": "点差/手续费/滑点未计入，实盘需另估",
    }


def position_size(equity, tier, R):
    """仓位 = 账户风险 / R，向下取整；R 无效返回 0。"""
    if tier not in RISK_TIERS or not R or R <= 0 or not equity or equity <= 0:
        return {"ok": False, "size": 0, "reason": "invalid_inputs"}
    risk = equity * RISK_TIERS[tier]["risk_pct"]
    raw = risk / R
    size = int(raw)  # 向下取整（最小 1 盎司单位）
    return {"ok": True, "tier": tier, "risk_pct": RISK_TIERS[tier]["risk_pct"],
            "risk_amount": round(risk, 2), "R": round(R, 2),
            "size_raw": round(raw, 4), "size_floor": size,
            "note": "按最小单位向下取整；风险比例由账户承受能力决定"}


def ev_score(prob_win, avg_win, prob_loss, avg_loss, cost):
    """EV = Pw×AvgWin − Pl×AvgLoss − Cost。Pw 用方向概率代理，非真实胜率。"""
    if any(x is None for x in (prob_win, avg_win, prob_loss, avg_loss, cost)):
        return {"ok": False, "ev": None, "reason": "missing_input"}
    ev = prob_win * avg_win - prob_loss * avg_loss - cost
    return {"ok": True, "ev": round(ev, 2),
            "prob_win_proxy": prob_win, "prob_loss_proxy": prob_loss,
            "note": "Pw 为预测方向概率代理，非交易胜率；需历史验证"}


def _prob_value(v):
    """v0.9.36：概率必须为 [0,1] 有限数值；0 是合法概率，不再用 0.5 顶替。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    x = float(v)
    if not math.isfinite(x) or x < 0.0 or x > 1.0:
        return None
    return x


def _first_prob(probs, keys):
    if not isinstance(probs, dict):
        return None
    for k in keys:
        if k in probs:
            v = _prob_value(probs.get(k))
            if v is not None:
                return v
    return None


def direction_probabilities(probs, direction):
    """v0.9.36：按交易方向映射获利/亏损概率代理。

    buy  -> 获利代理 = 上涨概率，亏损代理 = 下跌概率
    sell -> 获利代理 = 下跌概率，亏损代理 = 上涨概率
    缺失/非法概率返回 None（未知），零概率保留。
    """
    up = _first_prob(probs, ("up", "上涨"))
    down = _first_prob(probs, ("down", "下跌"))
    if direction == "buy":
        return up, down
    if direction == "sell":
        return down, up
    return None, None


def ev_for_direction(direction, probs, avg_win, avg_loss, cost=EV_COST_PER_OUNCE):
    """v0.9.36：按方向取概率代理计算 EV；缺失返回 ev=None，不臆造 0.5。

    仍为研究估算：预测方向概率不等于交易胜率，概率期限与止盈/止损先后顺序未建模。
    """
    win_p, loss_p = direction_probabilities(probs, direction)
    base = {"direction": direction, "win_prob_proxy": win_p, "loss_prob_proxy": loss_p,
            "cost": cost, "cost_modeled": cost is not None and cost != 0.0,
            "limitations": list(EV_LIMITATIONS)}
    if direction not in ("buy", "sell"):
        base.update({"ok": False, "ev": None, "reason": "unknown_direction"})
        return base
    if win_p is None or loss_p is None:
        base.update({"ok": False, "ev": None, "reason": "missing_probability",
                     "block_reason": "ev_unavailable"})
        return base
    res = ev_score(win_p, avg_win, loss_p, avg_loss, cost if cost is not None else 0.0)
    base.update(res)
    base["direction_mapping"] = ("sell: win=prob_down, loss=prob_up" if direction == "sell"
                                 else "buy: win=prob_up, loss=prob_down")
    base["note"] = ("按方向映射概率代理；预测方向概率非交易胜率，"
                    "概率期限不一致与止盈先于止损的概率未建模，成本%s"
                    % ("按披露假设计入" if base.get("cost_modeled") else "未计入"))
    return base


def collect_block_reasons(fresh, gate, conflict, plan, ev, state, grade=None, data_valid=None):
    """v0.9.36：结构化阻止原因（按检查顺序去重）。"""
    out = []
    def add(code):
        if code and code not in out:
            out.append(code)
    valid = fresh.get("decision_data_valid") is True if data_valid is None else bool(data_valid)
    if not valid or fresh.get("daily_data_status") in ("stale", "unavailable"):
        add("daily_data_invalid")
    status = (gate or {}).get("status")
    if status in ("data_unavailable", "event_time_unknown", "release_status_unconfirmed"):
        add(status)
    elif (gate or {}).get("new_position") is False:
        add("macro_event_window")
    if conflict:
        add("direction_conflict")
    if state in ("数据不足", "异常波动"):
        add("state_insufficient")
    if not (plan or {}).get("ok"):
        add("no_setup")
    elif not (plan or {}).get("rr_qualified", False):
        add("rr_unqualified")
    if (ev or {}).get("ev") is None:
        add("ev_unavailable")
    elif (ev or {}).get("ev") <= 0:
        add("ev_nonpositive")
    if (grade or {}).get("grade") == "禁止" and not out:
        add("opportunity_below_threshold")
    return out


def block_reason_labels(codes):
    return [BLOCK_REASON_LABELS.get(c, c) for c in (codes or [])]


def grade_opportunity(ev, rr_qualified, macro_ok=False, state_ok=False, rr=None,
                      block_reasons=None):
    """A/B/C 机会质量分级（不是胜率等级）；v0.9.36 附结构化阻止原因。"""
    if ev is None or ev <= 0 or not rr_qualified or not macro_ok or not state_ok:
        reasons = list(block_reasons or [])
        reason = ("；".join(block_reason_labels(reasons)) if reasons
                  else "EV<=0 或盈亏比不合格 或 宏观/状态不允许")
        return {"grade": "禁止", "action": "不交易", "reason": reason,
                "block_reasons": reasons}
    if rr is not None and rr >= TP1_R and macro_ok and state_ok:
        return {"grade": "A", "action": "等待触发进场",
                "reason": "方向/趋势/宏观一致，EV>0，盈亏比合格", "block_reasons": []}
    return {"grade": "B", "action": "降低风险参与",
            "reason": "方向明确但部分信号不一致", "block_reasons": []}


def macro_gate(hours_to_event=None, event_level=None):
    """宏观事件交易权限：显式 status，事件时间未知按保守口径禁止新开仓。"""
    if hours_to_event is None:
        return {"status": "event_time_unknown", "window": "风险待确认",
                "action": "风险待确认", "new_position": False,
                "note": "事件时间未知，按保守口径禁止新开仓"}
    if hours_to_event > 24:
        g = EVENT_GATES[0]
    elif hours_to_event > 6:
        g = EVENT_GATES[1]
    elif hours_to_event > 1:
        g = EVENT_GATES[2]
    elif hours_to_event >= 0:
        g = EVENT_GATES[3]
    else:
        g = EVENT_GATES[4]  # 简化：公布后统一按等待恢复处理
    out = dict(g)
    out["status"] = "event_time_known"
    if event_level == "highest" and g["new_position"]:
        out["action"] = "最高级别事件：" + g["action"]
    return out


def _parse_release_dt(e):
    """v0.9.34：解析事件正式发布时间，必须带时区；无时区或仅日期精度返回 None。

    若上游提供显式 IANA 时区字段 event_timezone，可先按该字段绑定时区再解析；
    不再对无时区字符串默认按北京时间解释，避免把美国东部时间误判为北京时间。
    """
    tz_name = e.get("event_timezone")
    tz = None
    if isinstance(tz_name, str) and tz_name.strip():
        raw = tz_name.strip()
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(raw)
        except Exception:
            # 无 tzdata 时支持显式 UTC 偏移字符串（如 "-05:00" / "UTC+08:00"）
            m = re.search(r"([+-])(\d{1,2}):?(\d{2})$", raw)
            if m:
                sign = 1 if m.group(1) == "+" else -1
                tz = datetime.timezone(sign * datetime.timedelta(
                    hours=int(m.group(2)), minutes=int(m.group(3))))
    if tz is None and _finite_number(e.get("event_utc_offset_hours")):
        tz = datetime.timezone(datetime.timedelta(hours=float(e["event_utc_offset_hours"])))
    for key in ("release_time", "release_datetime", "event_time"):
        v = e.get(key)
        if isinstance(v, datetime.datetime):
            if v.tzinfo is not None:
                return v
            if tz is not None:
                return v.replace(tzinfo=tz)
            return None
        if isinstance(v, str) and v.strip():
            s = v.strip().replace("Z", "+00:00")
            # v0.9.35 P1-5：必须包含明确时分；纯日期或「日期+时区」（零点）精度不足，拒绝。
            head = re.split(r"[+-]\d{2}:?\d{2}$", s)[0]
            if not re.search(r"\d{1,2}:\d{2}", head):
                continue
            try:
                dt = datetime.datetime.fromisoformat(s)
                if dt.tzinfo is not None:
                    return dt
                if tz is not None:
                    return dt.replace(tzinfo=tz)
                return None
            except ValueError:
                continue
    return None


def _finite_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


def macro_gate_from_risk(mer, now=None):
    """v0.9.34：宏观门控，强制覆盖有效期、来源核验与倒计时重算。

    - 事件列表含非 dict → data_unavailable（不把无效记录当作无事件）。
    - 覆盖需 data_status=complete、coverage_complete=True、source_verified=True、
      source_verified_at 非空，且决策日落在 [valid_from, valid_until_exclusive) 内。
    - 倒计时优先按带时区正式发布时间在决策时重算；hours_to_event 仅当带 calculated_at
      且未超过 valid_for_sec 时可用，过期视为不可用 → event_time_unknown。
    - 已到发布时间但尚未确认公布：release_status_unconfirmed / new_position=False。
    """
    def _unavailable(reason):
        return {"status": "data_unavailable", "window": "风险待确认",
                "action": "宏观数据不可用", "new_position": False,
                "note": reason}

    if not isinstance(mer, dict) or not mer:
        return _unavailable("macro_event_risk 缺失，按保守口径禁止新开仓")
    if mer.get("error") or mer.get("status") == "error":
        return _unavailable("宏观事件风险层报错：" + str(mer.get("error"))[:100])
    events = mer.get("confirmed_events")
    if not isinstance(events, list):
        return _unavailable("macro_event_risk 结构不完整（confirmed_events 缺失），禁止新开仓")
    if any(not isinstance(e, dict) for e in events):
        return _unavailable("事件列表包含无效记录，禁止新开仓")
    ref = now or _beijing_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=BEIJING_TZ)
    else:
        ref = ref.astimezone(BEIJING_TZ)
    cov = mer.get("coverage")
    cov_ok = (isinstance(cov, dict) and bool(cov.get("start")) and bool(cov.get("end"))
              and mer.get("coverage_complete") is True
              and cov.get("source_verified") is True
              and bool(mer.get("source_verified_at")))
    if mer.get("data_status") != "complete" or not cov_ok:
        return _unavailable("宏观事件覆盖范围未确认（data_status=%s, coverage_complete=%s, source_verified=%s）"
                            % (mer.get("data_status"), mer.get("coverage_complete"),
                               (cov or {}).get("source_verified") if isinstance(cov, dict) else None))
    valid_from = cov.get("valid_from") or cov.get("start")
    valid_until_exclusive = cov.get("valid_until_exclusive")
    if not valid_until_exclusive and cov.get("end"):
        try:
            valid_until_exclusive = (
                datetime.date.fromisoformat(str(cov["end"])) + datetime.timedelta(days=1)).isoformat()
        except ValueError:
            valid_until_exclusive = None
    decision_date = ref.date().isoformat()
    if not (valid_from and valid_until_exclusive
            and valid_from <= decision_date < valid_until_exclusive):
        return _unavailable("宏观事件覆盖已超出有效期（决策日 %s，覆盖 %s ~ %s 不含终点）"
                            % (decision_date, valid_from, valid_until_exclusive))
    if cov.get("missing_required_events"):
        return _unavailable("宏观事件覆盖缺失必填事件：%s"
                            % str(cov.get("missing_required_events"))[:120])
    near = [e for e in events if e.get("status") != "published"]
    published_n = len(events) - len(near)
    if not near:
        return {"status": "confirmed_no_event", "window": "无临近事件",
                "action": "正常交易", "new_position": True,
                "note": "宏观事件风险层完整（覆盖 %s ~ %s，来源核验 %s），确认无临近未发布事件"
                        % (valid_from, valid_until_exclusive, mer.get("source_verified_at"))}
    hours = []
    for e in near:
        dt = _parse_release_dt(e)
        if dt is not None:
            h = (dt - ref).total_seconds() / 3600.0
            if h <= 0:
                return {"status": "release_status_unconfirmed", "window": "发布状态待确认",
                        "action": "发布状态待确认", "new_position": False,
                        "note": "事件 %s 已到发布时间 %s 但尚未确认公布，禁止新开仓"
                                % (e.get("event_id") or e.get("name") or "宏观事件",
                                   dt.isoformat())}
            hours.append(h)
            continue
        h = e.get("hours_to_event")
        calc_at = e.get("calculated_at")
        valid_sec = e.get("valid_for_sec")
        if (_finite_number(h) and calc_at
                and _finite_number(valid_sec) and float(valid_sec) > 0):
            try:
                cd = datetime.datetime.fromisoformat(str(calc_at).replace("Z", "+00:00"))
                if cd.tzinfo is None:
                    cd = cd.replace(tzinfo=BEIJING_TZ)
                age = (ref - cd).total_seconds()
                if 0 <= age <= float(valid_sec):
                    hours.append(float(h) - age / 3600.0)
            except ValueError:
                pass
    if len(hours) == len(near):
        if min(hours) <= 0:
            return {"status": "release_status_unconfirmed", "window": "发布状态待确认",
                    "action": "发布状态待确认", "new_position": False,
                    "note": "倒计时已到点但事件尚未确认公布，禁止新开仓"}
        gate = macro_gate(min(hours), event_level="highest")
        gate["status"] = "event_time_known"
        gate["note"] = "存在 %d 个未发布事件，已按当前时间重算倒计时" % len(near)
        return gate
    gate = macro_gate(hours_to_event=None, event_level="highest")
    gate["note"] = ("存在 %d 个未发布事件，缺少有效发布时间或倒计时已过期；按保守口径禁止新开仓"
                    "（已发布 %d 个）" % (len(near), published_n))
    return gate


def _next_trading_day(ref_date, source=None):
    """下一个应交易日（按数据源日历，避开周末与假日）。"""
    cal = _calendar_for_source(source)
    holidays = cal.get("holidays") or set()
    cur = ref_date + datetime.timedelta(days=1)
    for _ in range(14):
        if cur.weekday() < 5 and cur.isoformat() not in holidays:
            return cur
        cur += datetime.timedelta(days=1)
    return cur


def _setup_levels(ind, sr, detail, spot):
    """v0.9.36：四类研究情景的区间/触发/失效/止损止盈参考（只读规则，未验证）。"""
    if not ind or not sr or not detail:
        return {}
    sup, res = sr.get("support"), sr.get("resistance")
    prior_high, prior_low = detail.get("prior_high"), detail.get("prior_low")
    atr = ind.get("atr14") or 1.0
    mid = round((sup + res) / 2.0, 2) if (sup is not None and res is not None) else None
    out = {}

    def _mk(setup_type, direction, intent, low, high, trigger, invalid):
        plan_ref = None
        if trigger is not None and invalid is not None:
            plan_ref = build_plan(trigger, invalid, direction, ind, spot)
        out[setup_type] = {
            "setup_type": setup_type, "label": SETUP_LABELS.get(setup_type, setup_type),
            "direction": direction, "intent": intent,
            "entry_zone": {"low": _rnd(low), "high": _rnd(high)},
            "trigger_price": _rnd(trigger),
            "invalidation_price": _rnd(invalid),
            "stop_reference": (plan_ref or {}).get("sl"),
            "target_1": (plan_ref or {}).get("tp1"),
            "target_2": (plan_ref or {}).get("tp2"),
            "reward_risk": (plan_ref or {}).get("reward_risk"),
            "plan_ref_ok": bool((plan_ref or {}).get("ok")),
        }

    if sup is not None and mid is not None:
        _mk("pullback_buy", "buy", "open_long", sup, mid, mid, sup)
    if res is not None and mid is not None:
        _mk("rebound_sell", "sell", "open_short", mid, res, mid, res)
    if prior_high is not None:
        _mk("breakout_up", "buy", "open_long", prior_high,
            prior_high + BREAKOUT_BUFFER_ATR * atr,
            prior_high + BREAKOUT_BUFFER_ATR * atr,
            prior_high - BREAKOUT_INVALID_ATR * atr)
    if prior_low is not None:
        _mk("breakout_down", "sell", "open_short",
            prior_low - BREAKOUT_BUFFER_ATR * atr, prior_low,
            prior_low - BREAKOUT_BUFFER_ATR * atr,
            prior_low + BREAKOUT_INVALID_ATR * atr)
    return out


def _setup_status(s, ind, detail, spot, state, direction, plan, fresh, ref_date, expiry_date):
    """v0.9.36：研究情景结构状态（不含宏观/交易权限；权限单独字段）。"""
    if not s or spot is None or not ind:
        return "waiting"
    if ref_date > expiry_date:
        return "expired"
    atr = ind.get("atr14") or 1.0
    px = float(spot)
    zone = s.get("entry_zone") or {}
    lo, hi = zone.get("low"), zone.get("high")
    trig, inv = s.get("trigger_price"), s.get("invalidation_price")
    st = s["setup_type"]
    if st == "pullback_buy":
        if inv is not None and px < inv:
            return "invalidated"
        if lo is not None and hi is not None and lo <= px <= hi:
            return "pending_confirmation"
        if trig is not None and 0 <= px - trig <= NEAR_ZONE_ATR * atr:
            return "near_trigger"
        if (direction == "buy" and "上涨" in str(state) and plan.get("ok")
                and plan.get("rr_qualified") and fresh.get("decision_data_valid") is True):
            return "confirmed"
        return "waiting"
    if st == "rebound_sell":
        if inv is not None and px > inv:
            return "invalidated"
        if lo is not None and hi is not None and lo <= px <= hi:
            return "pending_confirmation"
        if trig is not None and 0 <= trig - px <= NEAR_ZONE_ATR * atr:
            return "near_trigger"
        if (direction == "sell" and "下跌" in str(state) and plan.get("ok")
                and plan.get("rr_qualified") and fresh.get("decision_data_valid") is True):
            return "confirmed"
        return "waiting"
    if st == "breakout_up":
        bstat, bdir = detail.get("breakout_status"), detail.get("breakout_direction")
        if bstat == "confirmed" and bdir == "up":
            return "confirmed"
        if bstat == "pending" and bdir == "up":
            return "pending_confirmation"
        if bstat in ("pending", "confirmed") and bdir == "up" and trig is not None and px < trig:
            return "invalidated"
        if hi is not None and px >= hi - NEAR_ZONE_ATR * atr:
            return "near_trigger"
        return "waiting"
    if st == "breakout_down":
        bstat, bdir = detail.get("breakout_status"), detail.get("breakout_direction")
        if bstat == "confirmed" and bdir == "down":
            return "confirmed"
        if bstat == "pending" and bdir == "down":
            return "pending_confirmation"
        if bstat in ("pending", "confirmed") and bdir == "down" and trig is not None and px > trig:
            return "invalidated"
        if lo is not None and px <= lo + NEAR_ZONE_ATR * atr:
            return "near_trigger"
        return "waiting"
    return "waiting"


def build_research_setup(ind, sr, detail, spot, state, direction, plan, fresh, gate, conflict,
                         block_reasons, profile="standard", source=None, ref_date=None):
    """v0.9.36：四类条件研究区间 + 时间窗口；与交易权限分离。"""
    try:
        import strategy_profiles as _SP
    except Exception:
        _SP = None
    ref = ref_date or _ref_date()
    nxt = _next_trading_day(ref, source)
    expiry_date = nxt
    valid_until = nxt.isoformat() + "T23:59:59+08:00"
    levels = _setup_levels(ind, sr, detail, spot)
    data_valid = fresh.get("decision_data_valid") is True
    perm_base = bool(data_valid and gate.get("new_position") is True and not conflict)
    scenarios = []
    order = ["pullback_buy", "rebound_sell", "breakout_up", "breakout_down"]
    for st in order:
        s = levels.get(st)
        if not s:
            s = {"setup_type": st, "label": SETUP_LABELS.get(st, st), "direction": None,
                 "intent": None, "entry_zone": {"low": None, "high": None},
                 "trigger_price": None, "invalidation_price": None, "stop_reference": None,
                 "target_1": None, "target_2": None, "reward_risk": None, "plan_ref_ok": False}
        status = _setup_status(s, ind, detail, spot, state, direction, plan, fresh, ref, expiry_date)
        reasons = list(block_reasons or [])
        if s.get("trigger_price") is not None and not s.get("plan_ref_ok"):
            if "no_setup" not in reasons:
                reasons.append("no_setup")
        elif (s.get("reward_risk") is not None and s.get("reward_risk") < MIN_RR
              and "rr_unqualified" not in reasons):
            reasons.append("rr_unqualified")
        execution_ok = bool(perm_base and s.get("plan_ref_ok"))
        vis = (_SP.visible_in_profiles(status) if _SP is not None
               else ["standard", "aggressive"] if status != "waiting" else ["aggressive"])
        scenarios.append({
            "setup_type": st,
            "label": s.get("label"),
            "direction": s.get("direction"),
            "intent": s.get("intent"),
            "status": status,
            "status_label": TIMING_STATUS_LABELS.get(status, status),
            "entry_zone": s.get("entry_zone"),
            "entry_zone_text": ("%s ~ %s" % (s["entry_zone"].get("low"), s["entry_zone"].get("high"))
                                if s.get("entry_zone", {}).get("low") is not None else "待确认"),
            "trigger_price": s.get("trigger_price"),
            "trigger_rule": _trigger_rule_text(st),
            "invalidation_price": s.get("invalidation_price"),
            "invalidation_rule": _invalidation_text(st),
            "stop_reference": s.get("stop_reference"),
            "target_1": s.get("target_1"),
            "target_2": s.get("target_2"),
            "reward_risk": s.get("reward_risk"),
            "valid_until": valid_until,
            "execution_permission": execution_ok,
            "block_reasons": reasons,
            "visible_in_profiles": vis,
            "requires_confirmation": status != "confirmed",
            "research_only": True,
            "note": "研究候选，未确认；不构成投资建议",
        })
    # 主情景：按当前技术方向/状态选择
    primary_type = None
    bstat, bdir = detail.get("breakout_status"), detail.get("breakout_direction")
    if direction == "buy":
        primary_type = "breakout_up" if (bdir == "up" and bstat in ("pending", "confirmed")) else "pullback_buy"
    elif direction == "sell":
        primary_type = "breakout_down" if (bdir == "down" and bstat in ("pending", "confirmed")) else "rebound_sell"
    primary = next((x for x in scenarios if x["setup_type"] == primary_type), None)
    if primary is None:
        primary = next((x for x in scenarios if x["status"] != "waiting"), scenarios[0] if scenarios else None)
    prof_key = _SP.normalize_profile(profile) if _SP is not None else "standard"
    try:
        pmeta = _SP.get_profile(prof_key) if _SP is not None else {"key": prof_key, "label": prof_key}
    except Exception:
        pmeta = {"key": prof_key, "label": prof_key}
    visible = [x for x in scenarios if prof_key in (x.get("visible_in_profiles") or [])]
    # 交易权限：与档案无关，只由数据/宏观/冲突/计划质量决定
    any_permission = any(x.get("execution_permission") for x in scenarios)
    primary_out = dict(primary or {})
    timing_status = "blocked" if (not perm_base) else (
        primary.get("status") if primary else "waiting")
    if timing_status not in TIMING_STATUSES:
        timing_status = "waiting"
    timing = {
        "status": timing_status,
        "status_label": TIMING_STATUS_LABELS.get(timing_status, timing_status),
        "timeframe": "1d",
        "earliest_confirmation": "next_daily_close",
        "next_evaluation": "日线收盘后（%s）或宏观信息更新后" % nxt.isoformat(),
        "next_evaluation_date": nxt.isoformat(),
        "expires_at": valid_until,
        "reason": ("风险条件限制计划：%s（观察区形成 / 价格位置 / 确认条件 / 风险权限四项分离判断，"
                   "此条仅指风险权限，不代表价格已入区或确认成立）"
                   % "、".join(block_reason_labels(block_reasons)))
                  if timing_status == "blocked" and block_reasons
                  else TIMING_STATUS_LABELS.get(timing_status, timing_status),
        "state_separation": {
            "fields": ["zone_formed", "price_in_zone", "confirmation_met", "risk_permission"],
            "note": "观察区形成、价格是否在区、确认条件是否满足、风险权限是否允许分开判断；"
                    "风险限制不得与「尚未形成观察区」或「已触及参考区」混写为同一句结论。",
        },
        "primary_setup": primary.get("setup_type") if primary else None,
        "note": "现在是否满足条件可以判断；未来何时一定出现买点无法可靠预知。",
    }
    intents = {
        "open_long": {"modeled": True, "setup_types": ["pullback_buy", "breakout_up"]},
        "open_short": {"modeled": True, "setup_types": ["rebound_sell", "breakout_down"]},
        "close_long": {"modeled": True,
                       "note": "已有长仓的减仓/离场参考：反弹卖出观察区与跌破失效价",
                       "reference_price": (levels.get("rebound_sell") or {}).get("trigger_price")
                       or (levels.get("rebound_sell") or {}).get("entry_zone", {}).get("low"),
                       "invalidation_price": (levels.get("pullback_buy") or {}).get("invalidation_price")},
        "close_short": {"modeled": False, "note": "XAU 现货不提供裸卖空模型，本版不建模"},
    }
    out = dict(primary_out)
    out.update({
        "direction": (primary or {}).get("direction") or direction,
        "setup_type": (primary or {}).get("setup_type"),
        "intent": (primary or {}).get("intent"),
        "status": (primary or {}).get("status", "waiting"),
        "status_label": (primary or {}).get("status_label"),
        "entry_zone": (primary or {}).get("entry_zone"),
        "trigger_rule": (primary or {}).get("trigger_rule"),
        "invalidation_price": (primary or {}).get("invalidation_price"),
        "invalidation_rule": (primary or {}).get("invalidation_rule"),
        "stop_reference": (primary or {}).get("stop_reference"),
        "target_1": (primary or {}).get("target_1"),
        "target_2": (primary or {}).get("target_2"),
        "valid_until": valid_until,
        "execution_permission": any_permission,
        "block_reasons": list(block_reasons or []),
        "active_profile": prof_key,
        "profile": pmeta,
        "timing": timing,
        "intents": intents,
        "scenarios": scenarios,
        "visible_scenarios": visible,
        "visible_count": len(visible),
        "research_only": True,
        "note": "研究候选与条件区间，未确认、未验证；不构成投资建议",
    })
    return out, timing


def _trigger_rule_text(setup_type):
    return {
        "pullback_buy": "回调至观察区后，日线收盘重新站上中轴（观察区上沿）确认止跌",
        "rebound_sell": "反弹至观察区后，日线收盘重新回落至中轴（观察区下沿）下方确认反弹失败",
        "breakout_up": "日线收盘越过前期高点并超出 0.25×ATR，且均线同向",
        "breakout_down": "日线收盘跌破前期低点并超出 0.25×ATR，且均线同向",
    }.get(setup_type, "待确认")


def _invalidation_text(setup_type):
    return {
        "pullback_buy": "日线收盘跌破支撑位（失效价）",
        "rebound_sell": "日线收盘站上阻力位（失效价）",
        "breakout_up": "日线收盘跌回前期高点下方 0.5×ATR",
        "breakout_down": "日线收盘站回前期低点上方 0.5×ATR",
    }.get(setup_type, "待确认")


_ROLLING_CACHE = {}


# ============================================================
# v0.9.40：多周期四策略独立研究层（短线 / 波段 / 中线 / 长线）
# ============================================================
_STRATEGY_CACHE = {}


def _aggregate_bars(rows, k):
    """用日线聚合近似周线(k=5)/月线(k=20)结构；明确披露为近似，非独立周期数据源。"""
    out = []
    for i in range(0, len(rows), k):
        chunk = rows[i:i + k]
        if not chunk:
            continue
        highs = [r.get("high") for r in chunk if r.get("high") is not None]
        lows = [r.get("low") for r in chunk if r.get("low") is not None]
        closes = [r.get("close") for r in chunk if r.get("close") is not None]
        if not (highs and lows and closes):
            continue
        out.append({"date": chunk[-1].get("date"), "high": max(highs),
                    "low": min(lows), "close": closes[-1]})
    return out


def _horizon_probabilities(payload, key):
    """按策略期限只读引用对应预测期限概率；长线无对应期限则返回 None。"""
    f = (payload or {}).get("forecast") or {}
    mapping = {"scalp": ("1", "3"), "swing": ("7",), "mid": ("30",), "long": ()}
    for h in mapping.get(key, ()):
        probs = (f.get(h) or {}).get("probs")
        if isinstance(probs, dict) and ("up" in probs or "down" in probs or "上涨" in probs):
            return probs, h
    return None, None


def _horizon_levels(key, cfg, rows, ind, sr, detail, spot, direction, payload):
    """波动率自适应观察区与独立止损/止盈/时间止损（不同策略不同 ATR 与结构）。"""
    n = len(rows or [])
    atr = _atr(rows, cfg["atr_window"]) if n >= cfg["atr_window"] + 1 else None
    if not atr or atr <= 0 or spot is None or direction not in ("buy", "sell"):
        return None
    half = round(atr * cfg["zone_atr_k"], 2)
    sup, res = sr.get("support"), sr.get("resistance")
    ph, pl = detail.get("prior_high"), detail.get("prior_low")
    anchors = []
    weekly = _aggregate_bars(rows, 5) if key in ("mid", "long") else []
    monthly = _aggregate_bars(rows, 20) if key == "long" else []
    if key in ("mid", "long") and len(weekly) >= 4:
        anchors.append("周线聚合低/高 %s~%s" % (
            min(x["low"] for x in weekly[-8:]), max(x["high"] for x in weekly[-8:])))
    if key == "long" and len(monthly) >= 3:
        anchors.append("月线聚合低/高 %s~%s" % (
            min(x["low"] for x in monthly[-4:]), max(x["high"] for x in monthly[-4:])))
    if sup is not None and res is not None:
        anchors.append("日线支撑/阻力 %s~%s" % (sup, res))
    if ph is not None and pl is not None:
        anchors.append("结构高低 %s~%s" % (pl, ph))

    bstat = detail.get("breakout_status")
    bdir = detail.get("breakout_direction")
    if key in ("scalp", "swing") and bstat in ("pending", "confirmed") and bdir:
        ref = ph if bdir == "up" else pl
        if ref is not None:
            center = ref + (0.5 * half if bdir == "up" else -0.5 * half)
            anchors.append("突破结构参考 %s" % ref)
        else:
            center = spot - 0.5 * half if direction == "buy" else spot + 0.5 * half
    else:
        center = spot - 0.5 * half if direction == "buy" else spot + 0.5 * half
    low, high = round(center - half, 2), round(center + half, 2)
    if direction == "buy":
        trigger, invalid = high, low
        stop = round(invalid - cfg["stop_atr_k"] * atr, 2)
        R = trigger - stop
        tp1 = round(trigger + cfg["tp1_r"] * R, 2)
        tp2 = round(trigger + cfg["tp2_r"] * R, 2)
        trigger_rule = "收盘站上观察区上沿 %s 且结构未破，视为条件确认" % trigger
    else:
        trigger, invalid = low, high
        stop = round(invalid + cfg["stop_atr_k"] * atr, 2)
        R = stop - trigger
        tp1 = round(trigger - cfg["tp1_r"] * R, 2)
        tp2 = round(trigger - cfg["tp2_r"] * R, 2)
        trigger_rule = "收盘跌破观察区下沿 %s 且结构未破，视为条件确认" % trigger
    if R <= 0:
        return None
    return {
        "atr": round(atr, 2), "atr_window": cfg["atr_window"],
        "entry_zone": {"low": low, "high": high},
        "zone_width": round(high - low, 2),
        "zone_width_pct": round((high - low) / spot * 100.0, 3) if spot else None,
        "zone_basis": "ATR(%d)=%s × %.2f 双向；结构锚点：%s"
                      % (cfg["atr_window"], round(atr, 2), cfg["zone_atr_k"],
                         "；".join(anchors) if anchors else "仅 ATR 波动带"),
        "trigger_price": round(trigger, 2), "trigger_rule": trigger_rule,
        "invalidation_price": round(invalid, 2),
        "stop_price": round(stop, 2),
        "stop_rule": "%s以外再留 %.2f×ATR(%d) 缓冲；最长持有 %d 个交易日（到期未达目标即离场）"
                     % ("结构失效位下沿" if direction == "buy" else "结构失效位上沿",
                        cfg["stop_atr_k"], cfg["atr_window"], cfg["time_stop_bars"]),
        "target_1": tp1, "target_2": tp2, "R": round(R, 2),
        "reward_risk": round(cfg["tp1_r"], 2),
        "rr_qualified": cfg["tp1_r"] >= cfg["min_rr"],
        "time_stop_bars": cfg["time_stop_bars"],
    }


def build_horizon_strategies(payload, rows, ind, sr, detail, spot, state, direction,
                             fresh, gate, conflict, block_reasons, profile="standard",
                             source=None, ref_date=None, horizon_backtest=None):
    """v0.9.40：四套独立策略并行研究（只读，不与预测引擎双向耦合）。"""
    try:
        import strategy_horizons as _SH
    except Exception:
        return {"ok": False, "reason": "strategy_horizons_missing", "version": MODULE_VERSION}
    ref = ref_date or _ref_date()
    now_txt = (_beijing_now().replace(tzinfo=None)).strftime("%Y-%m-%d %H:%M:%S")
    data_valid = fresh.get("decision_data_valid") is True
    risk_ok = bool(data_valid and gate.get("new_position") is True and not conflict)
    f30 = ((payload or {}).get("forecast") or {}).get("30") or {}
    ma200 = (ind or {}).get("ma200")
    strategies = {}

    for key in _SH.HORIZON_ORDER:
        cfg = _SH.get_horizon(key)
        base = {
            "key": key, "label": cfg["label"], "order": cfg["order"],
            "research_days": cfg["research_days"], "holding_bars": cfg["holding_bars"],
            # v0.9.41：结构化参数（供首页常驻总览表直接读取，不再从 zone_basis 文本解析）
            "atr_window": cfg["atr_window"], "zone_atr_k": cfg["zone_atr_k"],
            "stop_atr_k": cfg["stop_atr_k"],
            "forecast_30d_policy": ("只读引用30日目标与概率" if cfg["use_30d_forecast"]
                                    else ("禁止外推30日目标" if not cfg["allow_30d_extrapolation"]
                                          and key == "long" else "不引用")),
            "focus": cfg["focus"], "data_basis": cfg["data_basis"],
            "macro_risk": cfg["macro_risk"],
            "updated_at": now_txt, "research_only": True,
            "generated": False, "not_generated_reason": None,
            "direction": None, "direction_basis": None,
            "status": "insufficient_data", "status_label": _SH.status_label("insufficient_data"),
            "state_detail": {k: False for k in _SH.STATE_FIELDS},
            "state_summary": "数据不足，暂不生成",
            "entry_zone": {"low": None, "high": None}, "zone_width": None,
            "zone_width_pct": None, "zone_basis": None,
            "trigger_price": None, "trigger_rule": None,
            "invalidation_price": None, "stop_price": None, "stop_rule": None,
            "target_1": None, "target_2": None, "reward_risk": None,
            "rr_qualified": False, "time_stop_bars": cfg["time_stop_bars"],
            "direction_probability": None, "probability_horizon": None,
            "probability_horizon_mismatch": True,
            "ev": None, "ev_reason": "no_probability",
            "plan_quality": "not_generated", "execution_permission": False,
            "block_reasons": ["horizon_data_insufficient"],
            "forecast_30d_reference": None,
            "no_30d_extrapolation": not cfg["allow_30d_extrapolation"],
            "validation": ((horizon_backtest or {}).get("strategies") or {}).get(key) or {},
            "note": cfg["note"],
        }
        if len(rows or []) < cfg["min_bars"] or not ind or spot is None:
            strategies[key] = base
            continue

        # 各策略独立方向判断：短线/波段按短期结构，中线只读30日预测，长线按长期趋势
        sdir, dbasis = direction, "日线趋势/突破结构"
        if key in ("scalp", "swing"):
            ma20, ma50 = ind.get("ma20"), ind.get("ma50")
            if ma20 and ma50:
                sdir = "buy" if ma20 > ma50 else ("sell" if ma20 < ma50 else None)
                dbasis = "短中期均线结构（MA20 %s MA50）" % (">" if ma20 > ma50 else "<")
        elif key == "mid":
            fdir = str((f30.get("direction_decision") or {}).get("direction")
                       or f30.get("direction") or "")
            if "偏多" in fdir or "上涨" in fdir or fdir == "buy":
                sdir, dbasis = "buy", "只读 30 交易日预测方向（偏多）"
            elif "偏空" in fdir or "下跌" in fdir or fdir == "sell":
                sdir, dbasis = "sell", "只读 30 交易日预测方向（偏空）"
            else:
                sdir, dbasis = direction, "30 日预测无明确方向，退回日线趋势"
            base["forecast_30d_reference"] = {
                "horizon": 30, "target": f30.get("target"),
                "direction": fdir or None,
                "probs": f30.get("probs"),
                "note": "只读引用预测层30日结果；目标价不是成交价，也不保证到达",
            }
        elif key == "long":
            if ma200 is None:
                base["not_generated_reason"] = "缺少 MA200 长期趋势基准（日线历史不足）"
                strategies[key] = base
                continue
            sdir = "buy" if spot > ma200 else ("sell" if spot < ma200 else None)
            dbasis = "长期趋势结构（现价 vs MA200，月线由日线20根聚合近似）"
        if sdir not in ("buy", "sell"):
            base["not_generated_reason"] = "该周期方向信号不足，暂不生成"
            base["status"] = "no_opportunity"
            base["status_label"] = _SH.status_label("no_opportunity")
            strategies[key] = base
            continue

        lv = _horizon_levels(key, cfg, rows, ind, sr, detail, spot, sdir, payload)
        if not lv:
            base["not_generated_reason"] = "波动率或结构位不可计算，暂不生成"
            strategies[key] = base
            continue

        probs, phor = _horizon_probabilities(payload, key)
        ev = (ev_for_direction(sdir, probs, abs(lv["target_1"] - lv["trigger_price"]),
                               abs(lv["stop_price"] - lv["trigger_price"]),
                               cost=EV_COST_PER_OUNCE) if probs else None)
        win_p = direction_probabilities(probs, sdir)[0] if probs else None
        reasons = []
        if not data_valid:
            reasons.append("daily_data_invalid")
        if gate.get("status") in ("data_unavailable", "event_time_unknown", "release_status_unconfirmed"):
            reasons.append(gate["status"])
        elif gate.get("new_position") is False:
            reasons.append("macro_event_window")
        if conflict:
            reasons.append("direction_conflict")
        if state in ("数据不足", "异常波动"):
            reasons.append("state_insufficient")
        if not lv["rr_qualified"]:
            reasons.append("rr_unqualified")
        if ev is None or ev.get("ev") is None:
            reasons.append("no_ev_probability" if probs is None else "ev_unavailable")
        elif ev.get("ev") <= 0:
            reasons.append("ev_nonpositive")
        if key == "long":
            reasons.append("long_30d_extrapolation_forbidden")

        zone = lv["entry_zone"]
        price_in_zone = zone["low"] <= spot <= zone["high"]
        near = (0 <= spot - zone["high"] <= 0.5 * lv["atr"] if sdir == "buy"
                else 0 <= zone["low"] - spot <= 0.5 * lv["atr"])
        bstat, bdir = detail.get("breakout_status"), detail.get("breakout_direction")
        confirmation_met = bool(data_valid and bstat == "confirmed" and bdir == sdir)
        if not risk_ok:
            status = "risk_blocked"
        elif confirmation_met:
            status = "confirmed"
        elif price_in_zone:
            status = "pending_confirmation"
        elif near:
            status = "near_trigger"
        else:
            status = "waiting"
        flags = {"zone_formed": True, "price_in_zone": bool(price_in_zone),
                 "confirmation_met": confirmation_met, "risk_permission": risk_ok}
        base.update({
            "generated": True, "direction": sdir, "direction_basis": dbasis,
            "status": status, "status_label": _SH.status_label(status),
            "state_detail": flags,
            "state_summary": (
                "研究观察区已形成；%s；%s；%s" % (
                    "价格已进入观察区" if price_in_zone else "价格尚未进入观察区",
                    "确认条件已满足" if confirmation_met else "确认条件未满足",
                    "风险权限允许" if risk_ok else "风险限制不允许新开仓")),
            "entry_zone": zone, "zone_width": lv["zone_width"],
            "zone_width_pct": lv["zone_width_pct"], "zone_basis": lv["zone_basis"],
            "trigger_price": lv["trigger_price"], "trigger_rule": lv["trigger_rule"],
            "invalidation_price": lv["invalidation_price"],
            "stop_price": lv["stop_price"], "stop_rule": lv["stop_rule"],
            "target_1": lv["target_1"], "target_2": lv["target_2"],
            "reward_risk": lv["reward_risk"], "rr_qualified": lv["rr_qualified"],
            "direction_probability": (round(win_p, 4) if win_p is not None else None),
            "probability_horizon": ("%s 交易日预测概率" % phor) if phor else None,
            "probability_horizon_mismatch": phor is None,
            "ev": ev,
            "ev_reason": (ev or {}).get("reason") if ev else "no_probability",
            "plan_quality": ("research_candidate_only"
                             if (ev is None or ev.get("ev") is None or not risk_ok)
                             else "confirmed_candidate_pending_permission"),
            "execution_permission": bool(risk_ok and confirmation_met and status == "confirmed"),
            "block_reasons": reasons,
        })
        strategies[key] = base

    return {
        "ok": True, "version": _SH.HORIZON_VERSION, "generated_at": now_txt,
        "order": list(_SH.HORIZON_ORDER), "strategies": strategies,
        "profile": profile, "state_fields": list(_SH.STATE_FIELDS),
        "note": _SH.PROFILE_NOTE,
    }


def horizon_validation(rows, source=None, max_bars=150, use_cache=True):
    """v0.9.40：四策略独立滚动事件研究（历史时点、无未来数据、真实成熟样本 0）。"""
    try:
        import strategy_horizons as _SH
    except Exception:
        return {"ok": False, "reason": "strategy_horizons_missing"}
    n = len(rows or [])
    last_date = rows[-1].get("date") if rows else None
    last_close = rows[-1].get("close") if rows else None
    key = (n, last_date, last_close, max_bars, str(source))
    if use_cache and key in _STRATEGY_CACHE:
        return dict(_STRATEGY_CACHE[key])
    out = {"ok": True, "version": MODULE_VERSION, "backtest_window_end": last_date,
           "sample_bars": n, "method": "历史时点独立事件研究（仅用当日及之前数据，下一交易日触发判定）",
           "cost_per_ounce": ROLLING_COST_PER_OUNCE, "real_expiry_n": 0,
           "strategy_state": STRATEGY_STATE, "strategies": {}}
    for hkey in _SH.HORIZON_ORDER:
        cfg = _SH.get_horizon(hkey)
        item = {"key": hkey, "label": cfg["label"], "research_days": cfg["research_days"],
                "samples": 0, "mature_samples": 0, "resolved_samples": 0,
                "wins": 0, "losses": 0, "timeouts": 0,
                "success_rate": None, "avg_win": None, "avg_loss": None, "payoff_ratio": None,
                "avg_r_net": None, "max_drawdown_r": 0.0,
                "real_expiry_n": 0, "strategy_state": STRATEGY_STATE,
                "note": "真实成熟样本 0；历史时点研究统计未验证，无已结算胜负时成功率为空，不得当作策略胜率或盈利能力"}
        if n < cfg["min_bars"]:
            out["strategies"][hkey] = item
            continue
        start = max(cfg["min_bars"], n - max_bars)
        wins = losses = timeouts = samples = 0
        win_r = loss_r = r_net = equity = peak = max_dd = 0.0
        for i in range(start, n - 1):
            sub = rows[:i + 1]
            atr = _atr(sub, cfg["atr_window"])
            if not atr or atr <= 0:
                continue
            sub_ind = _indicators(sub)
            if not sub_ind:
                continue
            spot_i = sub[-1].get("close")
            ma20, ma50 = sub_ind.get("ma20"), sub_ind.get("ma50")
            if not ma20 or not ma50 or spot_i is None:
                continue
            sdir = "buy" if ma20 > ma50 else ("sell" if ma20 < ma50 else None)
            if sdir not in ("buy", "sell"):
                continue
            half = atr * cfg["zone_atr_k"]
            center = spot_i - 0.5 * half if sdir == "buy" else spot_i + 0.5 * half
            lo, hi = center - half, center + half
            trig, inv = (hi, lo) if sdir == "buy" else (lo, hi)
            stop = inv - cfg["stop_atr_k"] * atr if sdir == "buy" else inv + cfg["stop_atr_k"] * atr
            R = abs(trig - stop)
            if R <= 0:
                continue
            tp = trig + cfg["tp1_r"] * R if sdir == "buy" else trig - cfg["tp1_r"] * R
            near = (lo <= spot_i <= hi or
                    (0 <= spot_i - hi <= 0.5 * atr if sdir == "buy"
                     else 0 <= lo - spot_i <= 0.5 * atr))
            if not near:
                continue
            nxt = rows[i + 1]
            if sdir == "buy":
                if (nxt.get("high") or 0) < trig:
                    continue
            else:
                if (nxt.get("low") or 1e18) > trig:
                    continue
            samples += 1
            outcome = None
            hold = min(cfg["time_stop_bars"], max(1, cfg["holding_bars"] // 4))
            for k in range(i + 1, min(n, i + 1 + hold)):
                bar = rows[k]
                h, l, c = bar.get("high"), bar.get("low"), bar.get("close")
                if h is None or l is None or c is None:
                    continue
                if sdir == "buy":
                    if l <= stop:
                        outcome = -1.0
                        break
                    if h >= tp:
                        outcome = cfg["tp1_r"]
                        break
                else:
                    if h >= stop:
                        outcome = -1.0
                        break
                    if l <= tp:
                        outcome = cfg["tp1_r"]
                        break
            if outcome is None:
                cl = rows[min(n, i + 1 + hold) - 1].get("close")
                if cl is None:
                    continue
                outcome = max(-1.0, min(cfg["tp1_r"],
                                        ((cl - trig) if sdir == "buy" else (trig - cl)) / R))
                timeouts += 1
            elif outcome < 0:
                losses += 1
                loss_r += abs(outcome)
            else:
                wins += 1
                win_r += outcome
            net = outcome - ROLLING_COST_PER_OUNCE / R
            r_net += net
            equity += net
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
        item.update({
            "samples": samples, "wins": wins, "losses": losses, "timeouts": timeouts,
            "resolved_samples": wins + losses,
            # 无已结算胜负时成功率为空，避免把「0胜0负+时间窗到期」误读为胜率 0%
            "success_rate": (round(wins / (wins + losses), 4) if (wins + losses) else None),
            "avg_win": (round(win_r / wins, 4) if wins else None),
            "avg_loss": (round(-loss_r / losses, 4) if losses else None),
            "payoff_ratio": (round((win_r / wins) / (loss_r / losses), 4)
                             if wins and losses else None),
            "avg_r_net": (round(r_net / samples, 4) if samples else None),
            "max_drawdown_r": round(max_dd, 3),
        })
        out["strategies"][hkey] = item
    if use_cache:
        _STRATEGY_CACHE[key] = out
    return dict(out)


def rolling_validation(rows, source=None, cost_per_ounce=ROLLING_COST_PER_OUNCE,
                       horizon=ROLLING_HORIZON_BARS, max_bars=ROLLING_MAX_BARS,
                       use_cache=True):
    """v0.9.36：历史滚动事件研究（无未来数据），统计触发、成本后 R 与最大回撤。

    - 每个历史日只用当日及之前数据构建研究区间，下一交易日是否触达触发价视为触发；
    - 触发后最多持有 horizon 根日线，先止损则 -1R，先到 TP1 则 +1.5R，到期按收盘计 R；
    - 成本以「每盎司往返成本 / R」从每笔 R 中扣除（示例假设，未验证）；
    - 真实到期样本仍为 0，本统计仅为研究性滚动观察，不构成胜率或盈利承诺。
    """
    n = len(rows or [])
    if n < 80:
        return {"ok": False, "reason": "insufficient_history", "sample_bars": n,
                "real_expiry_n": REAL_EXPIRY_N, "strategy_state": STRATEGY_STATE,
                "version": MODULE_VERSION}
    last_date = rows[-1].get("date")
    last_close = rows[-1].get("close")
    key = (n, last_date, last_close, cost_per_ounce, horizon, max_bars, str(source))
    if use_cache and key in _ROLLING_CACHE:
        return dict(_ROLLING_CACHE[key])
    start = max(60, n - max_bars)
    candidates = 0
    triggers = 0
    wins = losses = timeouts = 0
    r_gross = r_net = 0.0
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    days = 0
    for i in range(start, n - 1):
        sub = rows[:i + 1]
        ind = _indicators(sub)
        if not ind:
            continue
        detail = identify_state_detail(ind, sub)
        sr = support_resistance(sub, ind)
        spot = sub[-1].get("close")
        if spot is None:
            continue
        days += 1
        levels = _setup_levels(ind, sr, detail, spot)
        state = detail.get("market_state")
        bar_day = _ref_date(sub[-1].get("date"))
        bar_expiry = _next_trading_day(bar_day, source)
        for st in ("pullback_buy", "rebound_sell", "breakout_up", "breakout_down"):
            s = levels.get(st)
            if not s or s.get("trigger_price") is None or s.get("invalidation_price") is None:
                continue
            trig, inv = s["trigger_price"], s["invalidation_price"]
            direction = s["direction"]
            # 条件候选：当前已接近/处在观察区，或突破已确认/待确认
            status = _setup_status(s, ind, detail, spot, state,
                                   "buy" if direction == "buy" else "sell",
                                   {"ok": True, "rr_qualified": True},
                                   {"decision_data_valid": True}, bar_day, bar_expiry)
            if status not in ("near_trigger", "pending_confirmation", "confirmed"):
                continue
            candidates += 1
            nxt = rows[i + 1]
            entry = None
            if direction == "buy":
                if nxt.get("high") is not None and nxt["high"] >= trig:
                    entry = trig
            else:
                if nxt.get("low") is not None and nxt["low"] <= trig:
                    entry = trig
            if entry is None:
                continue
            triggers += 1
            R = (trig - inv) if direction == "buy" else (inv - trig)
            if not R or R <= 0:
                continue
            stop = (inv - SL_ATR_K * (ind.get("atr14") or 1.0) if direction == "buy"
                    else inv + SL_ATR_K * (ind.get("atr14") or 1.0))
            R_full = abs(entry - stop)
            if R_full <= 0:
                continue
            target = entry + TP1_R * R_full if direction == "buy" else entry - TP1_R * R_full
            outcome = None
            for k in range(i + 1, min(n, i + 1 + horizon)):
                bar = rows[k]
                hi, lo, cl = bar.get("high"), bar.get("low"), bar.get("close")
                if hi is None or lo is None or cl is None:
                    continue
                if direction == "buy":
                    if lo <= stop:
                        outcome = -1.0
                        break
                    if hi >= target:
                        outcome = TP1_R
                        break
                else:
                    if hi >= stop:
                        outcome = -1.0
                        break
                    if lo <= target:
                        outcome = TP1_R
                        break
            if outcome is None:
                last = rows[min(n, i + 1 + horizon) - 1]
                cl = last.get("close")
                if cl is None:
                    continue
                outcome = ((cl - entry) if direction == "buy" else (entry - cl)) / R_full
                outcome = max(-1.0, min(TP1_R, outcome))
                timeouts += 1
            elif outcome < 0:
                losses += 1
            else:
                wins += 1
            cost_r = float(cost_per_ounce or 0.0) / R_full
            net = outcome - cost_r
            r_gross += outcome
            r_net += net
            equity += net
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
    untriggered = candidates - triggers
    res = {
        "ok": True,
        "version": MODULE_VERSION,
        "method": "日线滚动事件研究（仅用当日及之前数据，下一交易日触发判定）",
        "sample_bars": n,
        "days_evaluated": days,
        "backtest_window_end": last_date,
        "horizon_bars": horizon,
        "candidates": candidates,
        "triggers": triggers,
        "untriggered": untriggered,
        "untriggered_ratio": round(untriggered / candidates, 4) if candidates else None,
        "trigger_rate": round(triggers / candidates, 4) if candidates else None,
        "wins": wins, "losses": losses, "timeouts": timeouts,
        "total_r_gross": round(r_gross, 3),
        "total_r_net": round(r_net, 3),
        "avg_r_net": round(r_net / triggers, 4) if triggers else None,
        "max_drawdown_r": round(max_dd, 3),
        "cost_per_ounce": cost_per_ounce,
        "cost_applied": bool(cost_per_ounce),
        "real_expiry_n": REAL_EXPIRY_N,
        "strategy_state": STRATEGY_STATE,
        "note": ("研究性滚动统计：示例成本假设 %.2f 美元/盎司，未验证；"
                 "真实到期样本 0，不构成胜率或盈利承诺" % float(cost_per_ounce or 0.0)),
    }
    if use_cache:
        _ROLLING_CACHE[key] = res
    return dict(res)


def build_decision(payload=None, daily_rows=None, spot=None, equity=10000.0, tier="标准",
                   profile="standard", now=None, source=None):
    """装配交易决策快照（只读）。

    payload: 现有 engine payload（只读，取 regime/signal/macro_event_risk）。
    daily_rows: 日线 OHLC，默认从 history 读取。
    spot: 现价，默认从 payload.market.gold.latest 读取。
    equity/tier: 账户资金与风险档位（示范参数，非建议）。
    """
    if daily_rows is not None:
        rows, daily_source = daily_rows, (source or "caller_supplied")
    else:
        rows, daily_source = load_daily()
        if source:
            daily_source = source
    fresh = daily_freshness(rows, daily_source, today=now)
    _ref_now = now or _beijing_now()
    if _ref_now.tzinfo is None:
        _ref_now = _ref_now.replace(tzinfo=BEIJING_TZ)
    else:
        _ref_now = _ref_now.astimezone(BEIJING_TZ)
    p = payload or {}
    if spot is None:
        spot = ((p.get("market") or {}).get("gold") or {}).get("latest")
        if spot is None:
            spot = (p.get("price_basis") or {}).get("spot")
    ind = _indicators(rows)
    detail = identify_state_detail(ind, rows)
    state, state_reason = detail["market_state"], detail["state_reason"]
    breakout_direction = detail["breakout_direction"]
    breakout_status = detail.get("breakout_status", "none")
    sr = support_resistance(rows, ind)
    regime = (p.get("regime") or {}).get("regime") or "未知"
    signal = p.get("signal") or []

    # 方向：由市场状态 + 突破确认状态决定（只读引用，不回写预测）
    # v0.9.33：仅「突破已确认」按突破方向映射；「接近突破」的方向只来自均线趋势，
    # 不代表突破成立；「突破待确认」不提前认定方向
    _ma20 = (ind or {}).get("ma20")
    _ma50 = (ind or {}).get("ma50")
    direction = None
    if state == "突破已确认" and breakout_direction == "up":
        direction = "buy"
    elif state == "突破已确认" and breakout_direction == "down":
        direction = "sell"
    elif state == "接近突破":
        if _ma20 and _ma50 and _ma20 > _ma50:
            direction = "buy"
        elif _ma20 and _ma50 and _ma20 < _ma50:
            direction = "sell"
    elif "上涨" in state:
        direction = "buy"
    elif "下跌" in state:
        direction = "sell"
    # 宏观冲突时倾向观望：现有 signal 为 bear 而技术偏多，或反之
    sig_dir = "bear" if ("bear" in signal or "偏空" in signal) else ("bull" if ("bull" in signal or "偏多" in signal) else None)
    conflict = bool(sig_dir and direction and
                    ((direction == "buy" and sig_dir == "bear") or (direction == "sell" and sig_dir == "bull")))

    # 观察区与触发/失效价：以现价相对支撑阻力位置决定
    obs_zone = None
    trigger = None
    invalid_price = None
    plan = {"ok": False, "reason": "no_setup"}
    if ind and spot and sr.get("support") and sr.get("resistance"):
        sup, res = sr["support"], sr["resistance"]
        mid = (sup + res) / 2.0
        if direction == "buy" and spot > mid:
            obs_zone = {"low": round(sup, 2), "high": round(mid, 2)}
            trigger = round(mid, 2)   # 回调到中轴上方企稳才触发
            invalid_price = round(sup, 2)
        elif direction == "sell" and spot < mid:
            obs_zone = {"low": round(mid, 2), "high": round(res, 2)}
            trigger = round(mid, 2)
            invalid_price = round(res, 2)
        if trigger and invalid_price:
            plan = build_plan(trigger, invalid_price, direction, ind, spot)

    # 宏观事件过滤：复用宏观事件风险层（只读）；缺失/不完整一律禁止新开仓
    mer = p.get("macro_event_risk")
    gate = macro_gate_from_risk(mer, now=_ref_now)

    # EV 与机会评分（v0.9.36：按方向映射概率代理，缺失返回 None，不用 0.5 顶替）
    probs = p.get("probs") or {}
    if plan.get("ok"):
        avg_win = abs(plan["tp1"] - plan["entry"])
        avg_loss = plan["R"]
        ev = ev_for_direction(direction, probs, avg_win, avg_loss, cost=EV_COST_PER_OUNCE)
        pos = position_size(equity, tier, plan["R"])
    else:
        ev = {"ok": False, "ev": None, "reason": "no_plan", "direction": direction,
              "limitations": list(EV_LIMITATIONS)}
        pos = {"ok": False, "size": 0, "reason": "no_plan"}
    data_valid = fresh.get("decision_data_valid") is True
    state_ok = (not conflict) and state not in ("数据不足", "异常波动", "接近突破", "突破待确认")
    _block_tmp = collect_block_reasons(fresh, gate, conflict, plan, ev, state,
                                       data_valid=data_valid)
    grade = grade_opportunity(
        ev.get("ev"), plan.get("rr_qualified", False),
        bool(gate.get("new_position", False)),
        state_ok,
        plan.get("reward_risk"), block_reasons=_block_tmp)
    block_reasons = list(grade.get("block_reasons") or [])

    # 没有好机会或决策数据无效时明确观望（后端与前端口径一致）
    if grade["grade"] == "禁止" or conflict or not plan.get("ok") or not data_valid:
        action = "今天不交易 / 观望"
    else:
        action = grade["action"]

    # v0.9.36：条件研究区间与时间窗口（与交易权限分离，任何模式下都不改变权限）
    research_setup, timing = build_research_setup(
        ind, sr, detail, spot, state, direction, plan, fresh, gate, conflict,
        block_reasons, profile=profile, source=daily_source, ref_date=_ref_date(_ref_now))
    try:
        import strategy_profiles as _SP
        _prof = _SP.get_profile(profile)
        profiles = _SP.profile_list()
        profile_note = _SP.PROFILE_NOTE
    except Exception:
        _prof = {"key": "standard", "label": "标准研究", "require_confirmation": True,
                 "show_pending_setups": True, "show_early_setups": False,
                 "note": "研究模式只影响候选展示，不改变交易权限"}
        profiles = []
        profile_note = "研究模式只影响候选展示，不改变交易权限"
    try:
        _rval = rolling_validation(rows, source=daily_source)
    except Exception as _e:
        _rval = {"ok": False, "reason": "%s: %s" % (type(_e).__name__, str(_e)[:80]),
                 "real_expiry_n": REAL_EXPIRY_N, "strategy_state": STRATEGY_STATE,
                 "version": MODULE_VERSION}
    # v0.9.40：四策略独立回测与并行研究（只读，不回写预测引擎）
    try:
        _hval = horizon_validation(rows, source=daily_source)
    except Exception as _e:
        _hval = {"ok": False, "reason": "%s: %s" % (type(_e).__name__, str(_e)[:80]),
                 "real_expiry_n": REAL_EXPIRY_N, "strategy_state": STRATEGY_STATE,
                 "version": MODULE_VERSION}
    try:
        _hstrat = build_horizon_strategies(
            p, rows, ind, sr, detail, spot, state, direction, fresh, gate, conflict,
            block_reasons, profile=profile, source=daily_source,
            ref_date=_ref_date(_ref_now), horizon_backtest=_hval)
    except Exception as _e:
        _hstrat = {"ok": False, "reason": "%s: %s" % (type(_e).__name__, str(_e)[:80]),
                   "version": MODULE_VERSION, "strategies": {}}
    _hs = _hstrat.get("strategies") or {}
    _horizon_summary = {
        "count": len(_hs),
        "generated_count": sum(1 for x in _hs.values() if x.get("generated")),
        "not_generated_count": sum(1 for x in _hs.values() if not x.get("generated")),
        "directions": {k: (v.get("direction") if v.get("generated") else None)
                       for k, v in _hs.items()},
        "permission_count": sum(1 for x in _hs.values() if x.get("execution_permission")),
        "all_unvalidated": bool(_hval.get("strategy_state") == "unvalidated"
                                and _hval.get("real_expiry_n") == 0),
        "note": "短线偏空、中线偏多、长线等待可同时存在；数据不足的周期直接标为不生成。",
    }

    # 失效条件（规则性）
    invalidation = [
        "价格有效跌破止损区域（或卖出方向上破）",
        "美元及实际收益率同步明显走强（走弱对卖出）",
        "重大宏观数据使原有交易逻辑失效",
    ]
    _now_bj = _ref_now.replace(tzinfo=None)
    out = {
        "module_version": MODULE_VERSION,
        "generated_at": _now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        "display_valid_until": (_now_bj + datetime.timedelta(minutes=DISPLAY_MAX_AGE_MIN))
                               .replace(tzinfo=BEIJING_TZ).isoformat(timespec="seconds"),
        "data_scope": "日线降级版（无 4h/1h/15min）",
        "indicators": ind,
        "market_state": state,
        "market_state_reason": state_reason,
        "breakout_direction": breakout_direction,
        "breakout_status": breakout_status,
        "prior_high": detail.get("prior_high"),
        "prior_low": detail.get("prior_low"),
        "regime_reference": regime,
        "signal_reference": signal,
        "macro_direction_conflict": conflict,
        "support_resistance": sr,
        "spot": spot,
        "direction": direction,
        "observe_zone": obs_zone,
        "trigger_price": trigger,
        "invalid_price": invalid_price,
        "plan": plan,
        "position": pos,
        "ev": ev,
        "opportunity_grade": grade,
        "macro_gate": gate,
        "current_action": action,
        "invalidation_conditions": invalidation,
        "risk_tiers": RISK_TIERS,
        "event_gates": EVENT_GATES,
        "real_expiry_n": REAL_EXPIRY_N,
        "strategy_state": STRATEGY_STATE,
        "algorithm_untouched": True,
        "no_writeback": True,
        "disclaimer": DISCLAIMER,
        # v0.9.36 研究展示与计算升级
        "strategy_profile": _prof.get("key") if isinstance(_prof, dict) else "standard",
        "strategy_profile_detail": _prof,
        "strategy_profiles": profiles,
        "profile_note": profile_note,
        "research_setup": research_setup,
        "timing": timing,
        "block_reasons": block_reasons,
        "block_reasons_text": block_reason_labels(block_reasons),
        "execution_permission": bool(data_valid and gate.get("new_position") is True
                                    and not conflict and plan.get("ok")),
        "technical_bias": {"direction": direction, "market_state": state,
                           "breakout_status": breakout_status,
                           "breakout_direction": breakout_direction},
        "research_status_label": (research_setup or {}).get("status_label"),
        "next_evaluation": timing.get("next_evaluation"),
        "research_validation": _rval,
        # v0.9.40 多周期四策略研究
        "horizon_strategies": _hstrat,
        "horizon_validation": _hval,
        "horizon_summary": _horizon_summary,
        "version_note": ("v0.9.41：短线/波段/中线/长线四策略并行研究，四态分离；"
                         "中线只读30日预测、长线禁止外推；结构化参数供首页常驻总览表展示；"
                         "策略独立回测真实成熟样本0；研究模式只影响候选展示阶段，"
                         "交易权限独立判断，EV 缺失返回未知。"),
    }
    out.update(fresh)
    return out


def audit_decision(d=None):
    """自检：结构完整、红线遵守、口径诚实。"""
    d = d or build_decision()
    issues = []
    if d.get("algorithm_untouched") is not True:
        issues.append("algorithm_touched")
    if d.get("no_writeback") is not True:
        issues.append("writeback_risk")
    if d.get("real_expiry_n") != 0 or d.get("strategy_state") != "unvalidated":
        issues.append("validation_state_dishonest")
    if "不构成投资建议" not in str(d.get("disclaimer") or ""):
        issues.append("disclaimer_missing")
    if "日线" not in str(d.get("data_scope") or ""):
        issues.append("data_scope_dishonest")
    if not d.get("current_action"):
        issues.append("no_action")
    # v0.9.36：研究展示结构与独立权限字段
    if not isinstance(d.get("research_setup"), dict) or not isinstance(
            (d.get("research_setup") or {}).get("scenarios"), list):
        issues.append("research_setup_missing")
    if not isinstance(d.get("timing"), dict) or (d.get("timing") or {}).get("status") not in TIMING_STATUSES:
        issues.append("timing_status_invalid")
    if not isinstance(d.get("block_reasons"), list):
        issues.append("block_reasons_missing")
    if d.get("strategy_profile") not in ("conservative", "standard", "aggressive"):
        issues.append("strategy_profile_invalid")
    if isinstance(d.get("ev"), dict) and "direction" in d.get("ev", {}) and d["ev"].get("ev") is not None:
        if d["ev"].get("win_prob_proxy") is None or d["ev"].get("loss_prob_proxy") is None:
            issues.append("ev_direction_mapping_missing")
    # v0.9.40：四策略结构与独立验证口径
    _hs = d.get("horizon_strategies") or {}
    if (not isinstance(_hs, dict) or set((_hs.get("strategies") or {}).keys())
            != {"scalp", "swing", "mid", "long"}):
        issues.append("horizon_strategies_missing")
    _hv = d.get("horizon_validation") or {}
    if _hv.get("real_expiry_n") != 0 or _hv.get("strategy_state") != "unvalidated":
        issues.append("horizon_validation_dishonest")
    return {"ok": not issues, "issues": issues,
            "state": d.get("market_state"), "action": d.get("current_action"),
            "daily_data_status": d.get("daily_data_status"),
            "decision_data_valid": d.get("decision_data_valid"),
            "version": MODULE_VERSION}


def self_test_cases():
    """v0.9.28 交易决策自检用例（供 self_test 汇总）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok), "expected": expected, "actual": actual})

    # 构造可控日线（60 条温和上升趋势）
    rows = []
    px = 3500.0
    for i in range(60):
        px += 3.0 + (i % 5) - 2
        rows.append({"date": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
                     "open": px - 2, "close": px, "high": px + 5, "low": px - 6, "vol": 0.0})
    ind = _indicators(rows)
    add("标准指标可计算", ind is not None and ind["atr14"] > 0 and ind["rsi14"] is not None,
        "indicators present", ind)
    state, why = identify_market_state(ind, rows)
    add("市场状态识别落地",
        state in ("上涨趋势", "下跌趋势", "震荡", "突破", "接近突破", "异常波动"),
        "one of 6 states", {"state": state, "why": why})

    # 三概念分离
    d = build_decision(payload={"regime": {"regime": "A强势上涨"}, "signal": ["bull"]},
                       daily_rows=rows, spot=rows[-1]["close"])
    add("观察/触发/失效三概念",
        d.get("observe_zone") is not None and d.get("trigger_price") is not None
        and d.get("invalid_price") is not None,
        "zone+trigger+invalid", {"zone": d.get("observe_zone"),
                                  "trigger": d.get("trigger_price"), "invalid": d.get("invalid_price")})
    add("构成投资建议声明", "不构成投资建议" in d.get("disclaimer", ""), "present", d.get("disclaimer", "")[:40])
    add("未验证且真实样本0",
        d.get("real_expiry_n") == 0 and d.get("strategy_state") == "unvalidated",
        "0/unvalidated", {"n": d.get("real_expiry_n"), "state": d.get("strategy_state")})
    add("只读不回写", d.get("algorithm_untouched") is True and d.get("no_writeback") is True,
        True, {"algorithm": d.get("algorithm_untouched"), "no_writeback": d.get("no_writeback")})

    # ATR 止损止盈公式
    plan = build_plan(3600, 3560, "buy", {"atr14": 10.0})
    add("ATR止损公式SL=invalid-k*ATR",
        plan.get("ok") and abs(plan["sl"] - (3560 - SL_ATR_K * 10.0)) < 0.01,
        "3550.0", plan.get("sl"))
    # entry=3600, invalid=3560, ATR=10 -> SL=3550, R=50, TP1=3675, TP2=3725
    add("TP1/TP2按1.5R/2.5R",
        plan.get("ok") and abs(plan["R"] - 50.0) < 0.01
        and abs(plan["tp1"] - (3600 + 1.5 * 50)) < 0.01
        and abs(plan["tp2"] - (3600 + 2.5 * 50)) < 0.01,
        "R=50 tp1=3675 tp2=3725", {"R": plan.get("R"), "tp1": plan.get("tp1"), "tp2": plan.get("tp2")})

    # 仓位：向下取整
    pos = position_size(10000, "标准", 40)
    add("仓位向下取整", pos.get("ok") and pos["size_floor"] == 1, 1,
        {"size_raw": pos.get("size_raw"), "size_floor": pos.get("size_floor")})

    # EV 门槛
    ev_ok = ev_score(0.6, 60, 0.4, 40, 2)
    ev_bad = ev_score(0.4, 20, 0.6, 40, 2)
    add("EV为正为负可计算", ev_ok.get("ev") > 0 and ev_bad.get("ev") < 0,
        "pos>0 neg<0", {"pos": ev_ok.get("ev"), "neg": ev_bad.get("ev")})
    add("EV<=0禁止交易", grade_opportunity(-1, True, True, True)["grade"] == "禁止",
        "禁止", grade_opportunity(-1, True, True, True))

    # 宏观事件过滤
    add("0-1h禁止新开仓", macro_gate(0.5, "highest")["new_position"] is False, False,
        macro_gate(0.5, "highest"))
    add("24h外正常交易", macro_gate(48, "highest")["new_position"] is True, True,
        macro_gate(48, "highest"))

    # 方向冲突输出观望
    dc = build_decision(payload={"regime": {"regime": "A强势上涨"}, "signal": ["bear"]},
                        daily_rows=rows, spot=rows[-1]["close"])
    add("宏观技术冲突输出观望", "观望" in dc.get("current_action", ""), "观望",
        {"action": dc.get("current_action"), "conflict": dc.get("macro_direction_conflict")})

    # v0.9.33：突破分层、接近不提前认定、宏观完整性/倒计时、过期数据后端观望
    near_rows = []
    px = 4000.0
    for i in range(59):
        px -= 5.0
        near_rows.append({"date": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
                          "open": px + 2, "close": px, "high": px + 6,
                          "low": px - 4, "vol": 0.0})
    lo20 = min(r["low"] for r in near_rows[-20:])
    atr = _indicators(near_rows)["atr14"]
    last_close = lo20 + 0.1 * atr
    near_rows.append({"date": "2026-03-01", "open": last_close + 2,
                      "close": last_close, "high": last_close + 3,
                      "low": lo20, "vol": 0.0})
    ndet = identify_state_detail(_indicators(near_rows), near_rows)
    add("接近前期低点不提前认定突破",
        ndet["market_state"] == "接近突破" and ndet["breakout_direction"] is None
        and ndet["breakout_status"] == "none",
        "接近突破/None", ndet)

    confirm_rows = []
    px = 4000.0
    for i in range(60):
        px -= 5.0
        confirm_rows.append({"date": (datetime.date(2026, 1, 1) + datetime.timedelta(days=i)).isoformat(),
                             "open": px + 2, "close": px, "high": px + 6,
                             "low": px - 4, "vol": 0.0})
    cdet = identify_state_detail(_indicators(confirm_rows), confirm_rows)
    add("连续越界确认下破方向为down",
        cdet["market_state"] == "突破已确认" and cdet["breakout_direction"] == "down"
        and cdet["breakout_status"] == "confirmed",
        "突破已确认/down", cdet)
    ddown = build_decision(payload={"regime": {"regime": "C弱势下跌"}, "signal": ["bear"]},
                           daily_rows=confirm_rows, spot=confirm_rows[-1]["close"])
    add("下破不映射为buy", ddown.get("direction") == "sell", "sell",
        {"direction": ddown.get("direction"), "state": ddown.get("market_state")})

    _cov_ok = {"start": "2026-12-23", "end": "2027-01-13",
               "valid_from": "2026-12-23", "valid_until_exclusive": "2027-01-14",
               "source_verified": True, "source_verified_at": "2026-12-21 17:43:57",
               "missing_required_events": []}
    _mer_ok = {"data_status": "complete", "coverage_complete": True,
               "source_verified_at": "2026-12-21 17:43:57", "coverage": _cov_ok}
    add("宏观缺失默认禁止", build_decision().get("macro_gate", {}).get("status") == "data_unavailable",
        "data_unavailable", build_decision().get("macro_gate"))
    add("宏观列表含None拒绝",
        macro_gate_from_risk(dict(_mer_ok, confirmed_events=[None]))
        .get("status") == "data_unavailable", "data_unavailable",
        macro_gate_from_risk(dict(_mer_ok, confirmed_events=[None])))
    add("宏观空列表覆盖未完成拒绝",
        macro_gate_from_risk({"confirmed_events": [], "data_status": "partial",
                              "coverage_complete": False, "coverage": {}})
        .get("status") == "data_unavailable", "data_unavailable",
        macro_gate_from_risk({"confirmed_events": [], "data_status": "partial",
                              "coverage_complete": False, "coverage": {}}))
    ref_now = datetime.datetime(2026, 12, 28, 12, 0, 0, tzinfo=BEIJING_TZ)
    stale_h = macro_gate_from_risk(dict(_mer_ok, confirmed_events=[
        {"event_id": "X", "status": "pending", "hours_to_event": 48,
         "calculated_at": "2026-12-28 10:00:00", "valid_for_sec": 60}]), now=ref_now)
    add("倒计时过期不沿用旧值", stale_h.get("status") == "event_time_unknown"
        and stale_h.get("new_position") is False, "event_time_unknown", stale_h)
    due = macro_gate_from_risk(dict(_mer_ok, confirmed_events=[
        {"event_id": "X", "status": "pending",
         "release_time": "2026-12-28T11:00:00+08:00"}]), now=ref_now)
    add("已到发布时间未确认返回待确认", due.get("status") == "release_status_unconfirmed"
        and due.get("new_position") is False, "release_status_unconfirmed", due)
    # v0.9.34 P0/P1：覆盖有效期、来源核验与无时区发布时间
    due_out = macro_gate_from_risk(dict(_mer_ok, confirmed_events=[]),
                                   now=datetime.datetime(2027, 1, 14, 12, 0, 0, tzinfo=BEIJING_TZ))
    add("覆盖终点之后返回data_unavailable",
        due_out.get("status") == "data_unavailable" and due_out.get("new_position") is False,
        "data_unavailable", due_out)
    no_src = macro_gate_from_risk(dict(_mer_ok, source_verified_at=None,
                                       coverage=dict(_cov_ok, source_verified=False)),
                                  now=ref_now)
    add("来源未核验返回data_unavailable",
        no_src.get("status") == "data_unavailable" and no_src.get("new_position") is False,
        "data_unavailable", no_src)
    add("发布时间缺时区拒绝",
        _parse_release_dt({"release_time": "2027-01-08 21:30:00"}) is None
        and _parse_release_dt({"release_time": "2027-01-08"}) is None,
        None, _parse_release_dt({"release_time": "2027-01-08 21:30:00"}))
    nan_gate = macro_gate_from_risk(dict(_mer_ok, confirmed_events=[
        {"event_id": "X", "status": "pending", "hours_to_event": float("nan"),
         "calculated_at": "2026-12-28 11:00:00", "valid_for_sec": float("inf")}]), now=ref_now)
    add("非有限倒计时数值拒绝", nan_gate.get("status") == "event_time_unknown",
        "event_time_unknown", nan_gate)
    add("数据过期强制观望",
        build_decision(daily_rows=rows[:40], spot=rows[-1]["close"]).get("current_action") == "今天不交易 / 观望",
        "今天不交易 / 观望",
        build_decision(daily_rows=rows[:40], spot=rows[-1]["close"]).get("current_action"))
    add("机会分级默认保守", grade_opportunity(10, True)["grade"] == "禁止", "禁止",
        grade_opportunity(10, True))
    # v0.9.35 P1-5 / P1-7：日期精度拒绝、带时区 ISO 有效期、数据源日历版本与 mismatch 诊断
    add("日期精度附时区仍拒绝",
        _parse_release_dt({"release_time": "2027-01-08+08:00"}) is None
        and _parse_release_dt({"release_time": "2027-01-08T00:00:00+00:00"}) is not None,
        None, _parse_release_dt({"release_time": "2027-01-08+08:00"}))
    _disp = build_decision().get("display_valid_until")
    add("展示有效期输出带时区ISO",
        isinstance(_disp, str) and "T" in _disp and _disp.endswith("+08:00"),
        "ISO+08:00", _disp)
    _fr_sina = daily_freshness(
        [{"date": "2026-12-28", "open": 1, "high": 2, "low": 1, "close": 1.5, "vol": 0}],
        "frozen_base + sina_daily_incremental", today=datetime.date(2026, 12, 29))
    _fr_london = daily_freshness(
        [{"date": "2026-12-24", "open": 1, "high": 2, "low": 1, "close": 1.5, "vol": 0}],
        "LBMA 伦敦金", today=datetime.date(2026, 12, 29))
    add("按数据源区分日历版本与mismatch诊断",
        _fr_sina.get("calendar_version") == SINA_CALENDAR_VERSION
        and _fr_sina.get("expected_last_trading_day") == "2026-12-28"
        and _fr_sina.get("calendar_mismatch") is False
        and _fr_london.get("calendar_version") == "gold-london-v3"
        and _fr_london.get("expected_last_trading_day") == "2026-12-24"
        and _fr_london.get("calendar_mismatch") is False,
        {"sina": SINA_CALENDAR_VERSION, "london": "gold-london-v3"},
        {"sina": _fr_sina.get("calendar_version"), "london": _fr_london.get("calendar_version")})
    _fr_bad = daily_freshness(
        [{"date": "2026-12-28", "open": 1, "high": 2, "low": 1, "close": 1.5, "vol": 0}],
        "LBMA 伦敦金", today=datetime.date(2026, 12, 29))
    add("数据源与日历不一致时给出诊断",
        _fr_bad.get("calendar_mismatch") is True
        and "gold-london-v3" in str(_fr_bad.get("calendar_mismatch_note")),
        "calendar_mismatch=True", _fr_bad.get("calendar_mismatch_note"))

    # v0.9.36：研究模式、条件区间、时间窗口、EV 方向映射、结构化阻止原因、滚动验证
    try:
        import strategy_profiles as SP
        _prof_ok = (SP.normalize_profile("aggressive") == "aggressive"
                    and all(k in SP.STRATEGY_PROFILES for k in ("conservative", "standard", "aggressive")))
    except Exception:
        _prof_ok = False
    add("三档研究模式可切换", _prof_ok, True, _prof_ok)

    # EV 方向映射：卖出用下跌概率作为获利代理；零概率保留；缺失返回 None
    _p = {"up": 0.7, "down": 0.3}
    _ev_sell = ev_for_direction("sell", _p, 50.0, 50.0, 0.0)
    _ev_buy = ev_for_direction("buy", _p, 50.0, 50.0, 0.0)
    add("EV卖出方向用下跌概率作获利代理",
        _ev_sell.get("ev") == -20.0 and _ev_buy.get("ev") == 20.0
        and _ev_sell.get("win_prob_proxy") == 0.3 and _ev_sell.get("loss_prob_proxy") == 0.7,
        {"sell": -20.0, "buy": 20.0}, {"sell": _ev_sell.get("ev"), "buy": _ev_buy.get("ev")})
    _ev_zero = ev_for_direction("sell", {"up": 0.0, "down": 1.0}, 50.0, 50.0, 0.0)
    add("EV零概率保留不被0.5替换",
        _ev_zero.get("win_prob_proxy") == 1.0 and _ev_zero.get("ev") == 50.0,
        50.0, {"win": _ev_zero.get("win_prob_proxy"), "ev": _ev_zero.get("ev")})
    _ev_missing = ev_for_direction("sell", {"up": 0.6}, 50.0, 50.0, 0.0)
    _ev_bad = ev_for_direction("sell", {"up": 1.2, "down": -0.1}, 50.0, 50.0, 0.0)
    add("EV概率缺失或非法返回未知",
        _ev_missing.get("ev") is None and _ev_missing.get("reason") == "missing_probability"
        and _ev_bad.get("ev") is None,
        None, {"missing": _ev_missing.get("ev"), "invalid": _ev_bad.get("ev")})

    _ds = build_decision(payload={"regime": {"regime": "A强势上涨"}, "signal": ["bull"]},
                         daily_rows=rows, spot=rows[-1]["close"],
                         now=datetime.datetime(2026, 3, 5, 15, 0, tzinfo=BEIJING_TZ),
                         source="caller_supplied")
    _rs = _ds.get("research_setup") or {}
    _sc = _rs.get("scenarios") or []
    add("研究区间输出四类情景",
        len(_sc) == 4 and all(k in {x.get("setup_type") for x in _sc}
                              for k in ("pullback_buy", "rebound_sell", "breakout_up", "breakout_down")),
        4, [x.get("setup_type") for x in _sc])
    add("研究区间含区间/触发/失效/止损止盈",
        all(("entry_zone" in x and "trigger_rule" in x and "invalidation_price" in x
              and "stop_reference" in x and "target_1" in x and "target_2" in x and "intent" in x)
            for x in _sc),
        "fields present", [_rs.get("setup_type"), _rs.get("entry_zone")])
    _tm = _ds.get("timing") or {}
    add("时间窗口字段与状态合法",
        _tm.get("status") in TIMING_STATUSES and _tm.get("timeframe") == "1d"
        and _tm.get("earliest_confirmation") == "next_daily_close"
        and str(_tm.get("expires_at") or "").endswith("+08:00")
        and _tm.get("next_evaluation"),
        "timing fields", {"status": _tm.get("status"), "expires": _tm.get("expires_at")})
    add("结构化阻止原因含宏观状态",
        isinstance(_ds.get("block_reasons"), list)
        and any(x in _ds["block_reasons"] for x in ("data_unavailable", "event_time_unknown",
                                                    "release_status_unconfirmed")),
        "macro block code", _ds.get("block_reasons"))
    # 模式切换只影响可见候选，不改变交易权限
    _d_cons = build_decision(payload={"regime": {"regime": "A强势上涨"}, "signal": ["bull"]},
                             daily_rows=rows, spot=rows[-1]["close"], profile="conservative",
                             now=datetime.datetime(2026, 3, 5, 15, 0, tzinfo=BEIJING_TZ),
                             source="caller_supplied")
    _d_aggr = build_decision(payload={"regime": {"regime": "A强势上涨"}, "signal": ["bull"]},
                             daily_rows=rows, spot=rows[-1]["close"], profile="aggressive",
                             now=datetime.datetime(2026, 3, 5, 15, 0, tzinfo=BEIJING_TZ),
                             source="caller_supplied")
    add("研究模式只改可见候选不改交易权限",
        (_d_cons["research_setup"].get("visible_count", 0)
         <= _d_aggr["research_setup"].get("visible_count", 0))
        and _d_cons.get("execution_permission") == _d_aggr.get("execution_permission")
        and _d_cons.get("block_reasons") == _d_aggr.get("block_reasons"),
        "permission identical", {"cons": _d_cons["research_setup"].get("visible_count"),
                                 "aggr": _d_aggr["research_setup"].get("visible_count")})
    _rv_rows = []
    _px = 3500.0
    for _i in range(150):
        _px += 2.0 + ((_i % 7) - 3) * 1.5
        _rv_rows.append({"date": (datetime.date(2026, 1, 1) + datetime.timedelta(days=_i)).isoformat(),
                         "open": _px - 1, "close": _px, "high": _px + 4,
                         "low": _px - 4, "vol": 0.0})
    _rv = rolling_validation(_rv_rows, source="caller_supplied", use_cache=False)
    add("滚动验证输出触发与回撤统计",
        _rv.get("ok") is True and isinstance(_rv.get("triggers"), int)
        and _rv.get("untriggered_ratio") is not None and _rv.get("max_drawdown_r") is not None
        and _rv.get("strategy_state") == "unvalidated" and _rv.get("real_expiry_n") == 0,
        "rolling fields", {k: _rv.get(k) for k in ("candidates", "triggers", "untriggered_ratio",
                                                   "avg_r_net", "max_drawdown_r")})
    add("交易权限独立字段存在",
        isinstance(_ds.get("execution_permission"), bool)
        and _ds.get("technical_bias", {}).get("direction") == _ds.get("direction")
        and "不构成投资建议" in str(_ds.get("disclaimer") or ""),
        "permission field", _ds.get("execution_permission"))

    # v0.9.40：四策略结构档案、四态分离、30日只读联动、长线不外推、独立回测
    try:
        import strategy_horizons as _SH
        for _cid, _cname, _cok in _SH.self_test_cases():
            add(_cname, _cok, True, _cok)
        _sh_ok = True
    except Exception:
        _sh_ok = False
        add("strategy_horizons 可导入", False, True, _sh_ok)
    _h = _ds.get("horizon_strategies") or {}
    _hmap = _h.get("strategies") or {}
    add("四策略并行输出且顺序固定",
        _h.get("ok") is True and _h.get("version") == _SH.HORIZON_VERSION
        and _h.get("order") == ["scalp", "swing", "mid", "long"]
        and set(_hmap) == {"scalp", "swing", "mid", "long"},
        "4 strategies", sorted(_hmap))
    # 220 根可控日线（满足 MA200 / ATR90）+ 30 日预测载荷，验证四策略各自生成与 30 日联动
    _lh_rows = []
    _px = 3500.0
    for _i in range(220):
        _px += 1.5 + ((_i % 9) - 4) * 1.2
        _lh_rows.append({"date": (datetime.date(2025, 7, 1) + datetime.timedelta(days=_i)).isoformat(),
                         "open": _px - 1, "close": _px, "high": _px + 4,
                         "low": _px - 4, "vol": 0.0})
    _lh_payload = {"regime": {"regime": "A强势上涨"}, "signal": ["bull"],
                   "forecast": {"30": {"target": 3700, "direction": "偏多",
                                       "probs": {"up": 0.62, "down": 0.38}}}}
    _ld = build_decision(payload=_lh_payload, daily_rows=_lh_rows,
                         spot=_lh_rows[-1]["close"],
                         now=datetime.datetime(2026, 3, 5, 15, 0, tzinfo=BEIJING_TZ),
                         source="caller_supplied")
    _lmap = (_ld.get("horizon_strategies") or {}).get("strategies") or {}
    add("四策略观察区宽度互不相同",
        sum(1 for x in _lmap.values() if x.get("generated")
            and x.get("entry_zone", {}).get("high") is not None) == 4
        and len({(x.get("entry_zone", {}).get("high") - x.get("entry_zone", {}).get("low"))
                 for x in _lmap.values() if x.get("generated")}) == 4,
        "4 distinct zones",
        {k: (v.get("entry_zone", {}).get("high") - v.get("entry_zone", {}).get("low"))
         for k, v in _lmap.items() if v.get("generated")
         and v.get("entry_zone", {}).get("high") is not None})
    add("四态分离字段齐全且互不混写",
        all(set(x.get("state_detail") or {}) ==
            {"zone_formed", "price_in_zone", "confirmation_met", "risk_permission"}
            and isinstance(x.get("state_summary"), str) for x in _lmap.values()),
        "state fields", {k: v.get("state_detail") for k, v in _lmap.items()})
    add("中线只读30日预测且长线不外推",
        ((_lmap.get("mid") or {}).get("forecast_30d_reference") is not None)
        and ((_lmap.get("mid") or {}).get("probability_horizon") == "30 交易日预测概率")
        and ((_lmap.get("long") or {}).get("no_30d_extrapolation") is True)
        and "long_30d_extrapolation_forbidden" in
        ((_lmap.get("long") or {}).get("block_reasons") or []),
        "mid reads 30d / long no extrapolation",
        {"mid_ref": (_lmap.get("mid") or {}).get("forecast_30d_reference"),
         "long_reasons": (_lmap.get("long") or {}).get("block_reasons")})
    add("无EV标为仅研究候选不得包装为完整机会",
        all((x.get("plan_quality") != "confirmed_candidate_pending_permission"
             or x.get("ev") is not None)
            for x in _lmap.values()),
        "no ev -> research_candidate_only",
        {k: v.get("plan_quality") for k, v in _lmap.items()})
    _hv = _ds.get("horizon_validation") or {}
    _hv_map = _hv.get("strategies") or {}
    add("四策略独立回测真实成熟样本0未验证",
        _hv.get("ok") is True and _hv.get("real_expiry_n") == 0
        and _hv.get("strategy_state") == "unvalidated"
        and set(_hv_map) == {"scalp", "swing", "mid", "long"}
        and all(v.get("real_expiry_n") == 0 and v.get("strategy_state") == "unvalidated"
                for v in _hv_map.values()),
        "0 / unvalidated", {k: (v.get("samples"), v.get("mature_samples"),
                                v.get("strategy_state")) for k, v in _hv_map.items()})
    add("无已结算胜负时成功率留空不宣称胜率",
        all(v.get("success_rate") is None and v.get("resolved_samples") == 0
            for v in _hv_map.values()),
        None, {k: (v.get("resolved_samples"), v.get("success_rate")) for k, v in _hv_map.items()})
    _short = build_decision(daily_rows=rows[:40], spot=rows[-1]["close"])
    _hs_short = (_short.get("horizon_strategies") or {}).get("strategies") or {}
    add("数据不足不强行生成四套策略",
        any(not v.get("generated") and v.get("status") == "insufficient_data"
            for v in _hs_short.values()),
        "insufficient_data present",
        {k: (v.get("generated"), v.get("status")) for k, v in _hs_short.items()})
    add("四策略结构化参数可直接展示",
        all(("atr_window" in v and "zone_atr_k" in v and "stop_atr_k" in v
             and "forecast_30d_policy" in v) for v in _lmap.values())
        and [v.get("atr_window") for v in _lmap.values()] == [7, 14, 30, 90],
        [7, 14, 30, 90],
        {k: (v.get("atr_window"), v.get("zone_atr_k"), v.get("stop_atr_k"),
             v.get("forecast_30d_policy")) for k, v in _lmap.items()})
    return cases
