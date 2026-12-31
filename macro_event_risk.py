# -*- coding: utf-8 -*-
"""
v0.9.34 宏观事件风险层（独立只读，不进入预测算法）
================================================================
依据用户提供的未来 30 天美国宏观数据传输分析，建立一层独立的风险评估：

- 三个已确认事件：12/23 PCE、2027/1/8 非农、2027/1/13 CPI（年份按官方日历修正）。
- 七个传导层：PCE / 就业 / CPI / 美联储预期 / 美元 / 利率 / 黄金响应。
- Surprise = Actual - Consensus，按指标单独标准化，不做简单相加。
- 事件影响方向评分：+2 / +1 / 0 / -1 / -2（规则性评分，非回测权重）。

v0.9.26 修复（严格限定范围）：
- 修复 1：1 月事件年份 2026 -> 2027，event_id 与观察节点同步；增加与官方日历一致性自检。
- 修复 2：实现事件结果映射——按 release_name + release_date + result.observation_period
  严格匹配，只接受 published 且 result.value 存在；consensus 从机构库读取；
  仅量纲一致时计算 Surprise 与方向评分，缺值/量纲不符一律 null，不臆造。

铁律：
- 本模块**不修改** forecast / probs / target / drift / 区间σ / 校准 / 30日权重。
- 不把事件评分当成"模型已获得新预测验证"；真实到期样本 0，维持未验证。
- 情景为条件推演，不编造概率；未形成一致预期的字段写 null，不臆造。
"""
import os
import json
import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(BASE, "history")
LAYER_VERSION = "v0.9.35"

# ===== 三个已确认事件（年份按官方日历快照修正）=====
# release_name / ref_period 用于与 macro_event_results.jsonl 严格匹配。
# series_id 用于确认 FRED 序列口径；comparable 表示该序列能否与 consensus 字段直接相减。
CONFIRMED_EVENTS = [
    {"event_id": "PCE_2026-12-23", "date": "2026-12-23", "name": "PCE 与核心 PCE",
     "release_name": "Personal Income and Outlays", "ref_period": "November 2026",
     "series_id": "PCEPI", "consensus_field": "core_pce_mom", "comparable": False,
     "category": "PCE", "weight_label": "短期重点", "importance": "高",
     "watch": "核心PCE月率"},
    {"event_id": "NFP_2027-01-08", "date": "2027-01-08", "name": "非农就业与失业率",
     "release_name": "Employment Situation", "ref_period": "December 2026",
     "series_id": "UNRATE", "consensus_field": "unrate", "comparable": True,
     "category": "LABOR", "weight_label": "高影响", "importance": "高",
     "watch": "非农新增 / 失业率 / 平均时薪"},
    {"event_id": "CPI_2027-01-13", "date": "2027-01-13", "name": "CPI 与核心 CPI",
     "release_name": "Consumer Price Index", "ref_period": "December 2026",
     "series_id": "CPIAUCSL", "consensus_field": "core_cpi_mom", "comparable": False,
     "category": "CPI", "weight_label": "关键节点", "importance": "很高",
     "watch": "核心CPI月率"},
]

# ===== 额外观察节点（不纳入三事件统计）=====
WATCH_NODES = [
    {"date": "2026-12-30", "name": "FOMC 会议纪要",
     "note": "非已确认三事件之一，额外观察节点：判断是否继续偏鹰派"},
    {"date": "2027-01-20", "name": "三次数据定价趋势观察",
     "note": "观察节点：三次数据的市场定价是否已形成趋势"},
    {"date": "2027-01-26", "name": "FOMC 会议", "official_ref": "FOMC",
     "note": "30 天窗口之外，市场重新定价的重要终点"},
]

# ===== 七个传导层 =====
TRANSMISSION_LAYERS = [
    {"layer": "pce", "name": "PCE 事件层", "role": "核心PCE实际值与市场预期差"},
    {"layer": "labor", "name": "就业事件层", "role": "非农、失业率、平均时薪"},
    {"layer": "cpi", "name": "CPI 事件层", "role": "CPI、核心CPI实际值与预期差"},
    {"layer": "fed", "name": "美联储预期层", "role": "1月加息概率变化"},
    {"layer": "dxy", "name": "美元传导层", "role": "DXY 变化"},
    {"layer": "rates", "name": "利率传导层", "role": "美国10年期实际收益率变化"},
    {"layer": "gold", "name": "黄金响应层", "role": "XAU 公布前后价格变化"},
]

# ===== 方向评分规则（规则性评分，非历史回测权重）=====
SCORE_RULES = [
    {"condition": "通胀明显低于预期", "score": 2},
    {"condition": "通胀略低于预期", "score": 1},
    {"condition": "符合预期", "score": 0},
    {"condition": "通胀略高于预期", "score": -1},
    {"condition": "通胀明显高于预期", "score": -2},
]

# ===== 情景观察阈值（规则性阈值，非机构预测、非涨跌保证）=====
BULLISH_THRESHOLDS = {"核心PCE月率": "<=0.1%", "非农新增就业": "<=50,000",
                      "失业率": ">=4.1%", "核心CPI月率": "<=0.1%"}
BEARISH_THRESHOLDS = {"核心PCE月率": ">=0.3%", "非农新增就业": ">=150,000",
                      "失业率": "<=3.9%", "核心CPI月率": ">=0.3%"}

# ===== 三情景（条件推演，不编造概率）=====
SCENARIOS = [
    {"id": "A", "name": "通胀降温、就业走弱", "direction": "偏强上涨",
     "conditions": ["核心PCE低于预期", "非农疲软失业率上升", "核心CPI继续降温",
                    "市场降低加息预期，美元与实际收益率回落"]},
    {"id": "B", "name": "数据有好有坏", "direction": "区间震荡",
     "conditions": ["PCE符合预期", "非农未明显恶化", "CPI温和回落但未明显低于预期",
                    "美联储维持偏鹰派立场"]},
    {"id": "C", "name": "通胀重新升温", "direction": "继续下跌",
     "conditions": ["PCE高于预期", "非农强劲失业率下降", "CPI核心通胀再次上升",
                    "市场强化加息预期，美元与实际收益率同时走强"]},
]

SCORE_NOTE = ("事件影响评分为建议性规则评分（+2/+1/0/-1/-2），不是历史回测得出的权重；"
              "Surprise 按指标单独标准化，不做简单相加；就业与利率数据分别评分，不重复计算。"
              "实际值仅从 result_status=published 且 result.value 存在的登记结果回填；"
              "量纲不一致（FRED 序列值 vs 月率百分点）不计算 Surprise，保持 null。"
              "本层不改变模型预测概率，真实到期样本 0，维持未验证。")
SCENARIO_NOTE = ("三个情景是条件推演，不是经过模型校准的概率预测，不编造百分比。")

_MONTHS = {"January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
           "July": 7, "August": 8, "September": 9, "October": 10, "November": 11,
           "December": 12}


def surprise(actual, consensus):
    """Surprise = Actual - Consensus。任一方缺失返回 None（不臆造）。"""
    if actual is None or consensus is None:
        return None
    try:
        return round(float(actual) - float(consensus), 6)
    except (TypeError, ValueError):
        return None


def score_inflation_surprise(actual, consensus, strong_eps=None, mild_eps=None):
    """通胀类指标方向评分。低于预期为黄金利多（正分）。

    strong_eps / mild_eps 为"明显偏离"与"略偏离"的阈值；未给定时不臆造分级，
    仅按符号给 ±1 / 0（保守口径）。
    """
    s = surprise(actual, consensus)
    if s is None:
        return {"score": None, "surprise": None, "graded": False,
                "note": "实际值或一致预期缺失，不评分"}
    if strong_eps is not None and mild_eps is not None:
        try:
            se, me = abs(float(strong_eps)), abs(float(mild_eps))
            if -s >= se:
                return {"score": 2, "surprise": s, "graded": True, "note": "明显低于预期"}
            if -s >= me:
                return {"score": 1, "surprise": s, "graded": True, "note": "略低于预期"}
            if s >= se:
                return {"score": -2, "surprise": s, "graded": True, "note": "明显高于预期"}
            if s >= me:
                return {"score": -1, "surprise": s, "graded": True, "note": "略高于预期"}
            return {"score": 0, "surprise": s, "graded": True, "note": "符合预期"}
        except (TypeError, ValueError):
            pass
    # 保守口径：只按符号，不编排"明显/略"级别
    if s < 0:
        return {"score": 1, "surprise": s, "graded": False, "note": "低于预期（未分级）"}
    if s > 0:
        return {"score": -1, "surprise": s, "graded": False, "note": "高于预期（未分级）"}
    return {"score": 0, "surprise": 0.0, "graded": False, "note": "符合预期"}


def score_labor_surprise(actual, consensus, strong_eps=0.3, mild_eps=0.1):
    """就业类指标方向评分。失业率高于预期=就业走弱=黄金利多（正分）。

    strong_eps / mild_eps 单位为百分点，分级阈值同为规则性设定、非回测权重。
    """
    s = surprise(actual, consensus)
    if s is None:
        return {"score": None, "surprise": None, "graded": False,
                "note": "实际值或一致预期缺失，不评分"}
    try:
        se, me = abs(float(strong_eps)), abs(float(mild_eps))
        if s >= se:
            return {"score": 2, "surprise": s, "graded": True, "note": "失业率明显高于预期"}
        if s >= me:
            return {"score": 1, "surprise": s, "graded": True, "note": "失业率略高于预期"}
        if -s >= se:
            return {"score": -2, "surprise": s, "graded": True, "note": "失业率明显低于预期"}
        if -s >= me:
            return {"score": -1, "surprise": s, "graded": True, "note": "失业率略低于预期"}
        return {"score": 0, "surprise": s, "graded": True, "note": "失业率符合预期"}
    except (TypeError, ValueError):
        return {"score": None, "surprise": s, "graded": False, "note": "阈值无效，不评分"}


def normalize_surprises(items):
    """按指标单独标准化 Surprise；不做简单相加，返回逐项结果。

    items: [{"name":..., "actual":..., "consensus":..., "scale":...}, ...]
    scale 为标准化尺度（如 0.1 表示 0.1 个百分点）；缺失则不臆造尺度。
    """
    out = []
    for it in items or []:
        s = surprise(it.get("actual"), it.get("consensus"))
        z = None
        if s is not None and it.get("scale"):
            try:
                z = round(s / float(it["scale"]), 4)
            except (TypeError, ValueError, ZeroDivisionError):
                z = None
        out.append({"name": it.get("name"), "surprise": s, "scale": it.get("scale"),
                    "standardized": z})
    return out


def _event_ref_month(ref_period):
    """把事件统计期 'December 2026' 归一到 '2026-12'；无法解析返回 None。"""
    if not ref_period:
        return None
    parts = str(ref_period).strip().split()
    if len(parts) == 2 and parts[0] in _MONTHS and parts[1].isdigit():
        return "%s-%02d" % (parts[1], _MONTHS[parts[0]])
    return None


def _result_ref_month(observation_period):
    """把 result.observation_period '2026-12-01' 归一到 '2026-12'。"""
    if not observation_period:
        return None
    s = str(observation_period).strip()[:7]
    return s if len(s) == 7 and s[4] == "-" else None


def _official_snapshot():
    p = os.path.join(HIST, "macro_calendar", "official_snapshot.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def check_event_dates_against_official():
    """确认事件日期/名称与官方日历快照一致（防年份写错）。

    v0.9.27 P2-1：除三个 CONFIRMED_EVENTS 外，把 WATCH_NODES 中带 official_ref
    标记、且有官方日历依据的节点（2027-01-26 FOMC 会议）也纳入一致性检查。
    内部观察节点（2027-01-20 定价趋势观察、2026-12-30 FOMC 会议纪要）无官方
    日历依据，不强制出现在快照中。
    """
    snap = _official_snapshot()
    if not snap:
        return {"ok": False, "issues": ["official_snapshot_missing"], "checked": 0}
    official = set()
    official_dates = set()
    for e in snap.get("events") or []:
        official.add((e.get("date"), str(e.get("name") or "").upper()))
        official_dates.add(e.get("date"))
    issues = []
    for ev in CONFIRMED_EVENTS:
        key = (ev.get("date"), str(ev.get("release_name") or "").upper())
        if key not in official:
            issues.append("%s@%s" % (ev.get("event_id"), ev.get("date")))
    watch_checked = 0
    for w in WATCH_NODES:
        if not w.get("official_ref"):
            continue
        watch_checked += 1
        if w.get("date") not in official_dates:
            issues.append("watch@%s" % w.get("date"))
    return {"ok": not issues, "issues": issues,
            "checked": len(CONFIRMED_EVENTS) + watch_checked,
            "watch_checked": watch_checked}


def _coverage_from_official(now=None):
    """基于官方日历快照显式声明的覆盖区间与必填事件计算有效期（v0.9.35 P1-4）。

    覆盖区间 valid_from / valid_until_exclusive / verified_at / required_events 由
    official_snapshot.json 的 coverage 字段直接给出；已登记事件日期范围只用于交叉核验，
    不再用来推导覆盖范围。缺少显式 coverage 声明时 fail-closed（不声称完整）。
    """
    snap = _official_snapshot()
    dc = check_event_dates_against_official()
    cov_decl = (snap or {}).get("coverage")
    if not isinstance(cov_decl, dict):
        cov_decl = {}
    start = cov_decl.get("valid_from")
    end_excl = cov_decl.get("valid_until_exclusive")
    verified_at = cov_decl.get("verified_at") or (snap or {}).get("built_at")
    required = list(cov_decl.get("required_events") or [])
    end = None
    if end_excl:
        try:
            end = (datetime.date.fromisoformat(end_excl) - datetime.timedelta(days=1)).isoformat()
        except ValueError:
            end_excl = None
            end = None
    source_verified = bool(snap and dc.get("ok") is True and snap.get("built_at")
                           and start and end_excl and verified_at and required)
    ref = now or datetime.datetime.now()
    if isinstance(ref, datetime.datetime) and ref.tzinfo is not None:
        ref = ref.astimezone(datetime.timezone(datetime.timedelta(hours=8))).replace(tzinfo=None)
    decision_date = ref.date().isoformat() if isinstance(ref, datetime.datetime) else str(ref)[:10]
    try:
        in_valid_window = bool(start and end_excl and start <= decision_date < end_excl)
    except TypeError:
        in_valid_window = False
    missing = list(dc.get("issues") or [])
    if not isinstance(cov_decl, dict) or not cov_decl:
        missing.append("official_coverage_missing")
    else:
        ids = {e.get("event_id") for e in CONFIRMED_EVENTS}
        for rid in required:
            if rid not in ids:
                missing.append("required_event_missing:%s" % rid)
        for e in CONFIRMED_EVENTS:
            d = e.get("date")
            if start and end_excl and not (start <= d < end_excl):
                missing.append("event_out_of_coverage:%s" % e.get("event_id"))
    cov = {
        "start": start,
        "end": end,
        "valid_from": start,
        "valid_until_exclusive": end_excl,
        "decision_date": decision_date,
        "in_valid_window": in_valid_window,
        "source_verified": source_verified,
        "source_verified_at": verified_at if source_verified else None,
        "missing_required_events": missing,
        "required_events": required,
        "coverage_source": cov_decl.get("source"),
        "timezone": "Asia/Shanghai (UTC+8)",
        "events": len(CONFIRMED_EVENTS),
        "watch_nodes": len(WATCH_NODES),
        "source": "官方日历快照 coverage 显式声明 + CONFIRMED_EVENTS 交叉核验",
        "end_exclusive_note": "valid_until_exclusive 为半开终点；有效条件 start <= decision_date < valid_until_exclusive",
    }
    cov["complete"] = bool(source_verified and in_valid_window and not missing)
    return cov


def _consensus_for(event_id, field, db=None):
    """从机构库按 event_id 取 consensus  record 的对应字段；缺失返回 None。"""
    try:
        if db is None:
            import institution_forecast as IF
            db = IF._load()
        for r in (db.get("records") or []):
            if r.get("event_id") != event_id or r.get("source_type") != "consensus":
                continue
            cv = r.get("consensus_value") or {}
            if isinstance(cv, dict) and field in cv:
                return cv[field]
    except Exception:
        pass
    return None


def _match_results(event, results):
    """严格匹配某事件的已发布结果：release_name + release_date + 统计期 + 序列口径。"""
    matched = []
    for r in results or []:
        if str(r.get("release_name") or "").upper() != str(event.get("release_name") or "").upper():
            continue
        if r.get("release_date") != event.get("date"):
            continue
        if r.get("result_status") != "published":
            continue
        res = r.get("result") or {}
        if not isinstance(res, dict) or res.get("value") is None:
            continue
        # 统计期必须一致：事件 ref_period 与 result.observation_period 都要求存在且相等
        ref_m = _event_ref_month(event.get("ref_period"))
        obs_m = _result_ref_month(res.get("observation_period"))
        if not ref_m or not obs_m or ref_m != obs_m:
            continue
        # 序列口径必须严格相等：每个事件都定义了 series_id，缺失或不等一律拒绝
        # （v0.9.27 P1-2：原逻辑只在双方都存在且不等时拒绝，缺失 series_id 会误放行）
        if res.get("series_id") != event.get("series_id"):
            continue
        matched.append((r, res))
    return matched


def _score_for_event(event, actual, consensus):
    """仅量纲一致才计算 Surprise 与方向评分；否则返回 None + 原因。"""
    if actual is None or consensus is None:
        return {"surprise": None, "direction_score": None,
                "note": "实际值或一致预期缺失，不评分"}
    if not event.get("comparable"):
        return {"surprise": None, "direction_score": None,
                "note": "量纲不一致（FRED序列值 vs 月率百分点），不臆造Surprise"}
    if event.get("category") == "LABOR":
        r = score_labor_surprise(actual, consensus)
    else:
        r = score_inflation_surprise(actual, consensus)
    return {"surprise": r.get("surprise"), "direction_score": r.get("score"),
            "note": r.get("note")}


def build_risk_layer(event_results=None, institution_db=None, now=None):
    """装配完整宏观事件风险层（只读快照，不落盘、不进 forecast）。

    event_results: 已登记事件结果列表（来自 payload["macro_event_results"]）；
                   仅用 published 且 result.value 存在的记录回填 actual，
                   严格按 release_name + release_date + 统计期 + 序列匹配。
    institution_db: 可选的机构库 dict；不传则内部从 institution_forecast 读取。
    now: 决策时间（v0.9.34），用于校验覆盖有效期；默认当前时间。
    """
    results = event_results or []
    events = []
    for e in CONFIRMED_EVENTS:
        item = dict(e)
        item["actual"] = None
        item["consensus"] = None
        item["surprise"] = None
        item["direction_score"] = None
        item["surprise_note"] = "未公布 / 未登记"
        item["result_meta"] = None
        item["status"] = "pending"
        matched = _match_results(e, results)
        if matched:
            r, res = matched[-1]
            item["actual"] = res.get("value")
            item["result_meta"] = {
                "series_id": res.get("series_id"),
                "observation_period": res.get("observation_period"),
                "observed_at": res.get("observed_at"),
                "release_date": r.get("release_date"),
                "ref_period": r.get("ref_period"),
                "source": r.get("source"),
            }
            item["status"] = "published"
            cons = _consensus_for(e["event_id"], e.get("consensus_field"), institution_db)
            item["consensus"] = cons
            sc = _score_for_event(e, item["actual"], cons)
            item["surprise"] = sc["surprise"]
            item["direction_score"] = sc["direction_score"]
            item["surprise_note"] = sc["note"]
        events.append(item)

    _gen_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cov = _coverage_from_official(now)
    complete = cov.pop("complete")
    data_status = ("complete" if complete
                   else "out_of_coverage" if not cov.get("in_valid_window")
                   else "incomplete")
    return {
        "layer_version": LAYER_VERSION,
        "generated_at": _gen_at,
        "source_verified_at": cov.get("source_verified_at"),
        "data_status": data_status,
        "data_updated_at": cov.get("source_verified_at"),
        "coverage": cov,
        "coverage_complete": complete,
        "confirmed_events": events,
        "watch_nodes": WATCH_NODES,
        "transmission_layers": TRANSMISSION_LAYERS,
        "score_rules": SCORE_RULES,
        "bullish_thresholds": BULLISH_THRESHOLDS,
        "bearish_thresholds": BEARISH_THRESHOLDS,
        "scenarios": SCENARIOS,
        "observe_windows": ["公布后30分钟", "公布后2小时", "收盘"],
        "real_expiry_n": 0,
        "validation_state": "unvalidated",
        "score_note": SCORE_NOTE,
        "scenario_note": SCENARIO_NOTE,
        "algorithm_untouched": True,
        "official_date_check": check_event_dates_against_official(),
    }


def audit_risk_layer(layer=None, now=None):
    """自检：结构完整、评分规则闭合、事件日期与官方一致、覆盖有效期与来源核验、口径诚实。"""
    d = layer or build_risk_layer(now=now)
    issues = []
    if len(d.get("confirmed_events") or []) != 3:
        issues.append("confirmed_events_count")
    if len(d.get("watch_nodes") or []) != 3:
        issues.append("watch_nodes_count")
    if len(d.get("transmission_layers") or []) != 7:
        issues.append("transmission_layers_count")
    scores = sorted(x.get("score") for x in (d.get("score_rules") or []))
    if scores != [-2, -1, 0, 1, 2]:
        issues.append("score_rules_not_closed")
    if d.get("data_status") != "complete" or d.get("coverage_complete") is not True:
        issues.append("coverage_not_complete")
    cov = d.get("coverage")
    if not (isinstance(cov, dict) and cov.get("start") and cov.get("end")
            and cov.get("valid_from") and cov.get("valid_until_exclusive")):
        issues.append("coverage_fields_missing")
    if isinstance(cov, dict) and cov.get("in_valid_window") is not True:
        issues.append("coverage_out_of_window")
    if isinstance(cov, dict) and cov.get("source_verified") is not True:
        issues.append("source_not_verified")
    if not d.get("source_verified_at") or not d.get("generated_at"):
        issues.append("source_verified_at_missing")
    if d.get("algorithm_untouched") is not True:
        issues.append("algorithm_touched")
    if d.get("real_expiry_n") != 0 or d.get("validation_state") != "unvalidated":
        issues.append("validation_state_dishonest")
    dc = d.get("official_date_check") or {}
    if dc.get("ok") is not True:
        issues.append("event_date_official_mismatch")
    return {"ok": not issues, "issues": issues,
            "events": len(d.get("confirmed_events") or []),
            "layers": len(d.get("transmission_layers") or []),
            "official_date_check": dc,
            "source_verified_at": d.get("source_verified_at"),
            "generated_at": d.get("generated_at"),
            "data_status": d.get("data_status"),
            "version": LAYER_VERSION}


def self_test_cases():
    """v0.9.26 事件映射自检用例（供 self_test 汇总，不并入 aggregate）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok), "expected": expected, "actual": actual})

    dc = check_event_dates_against_official()
    add("确认事件日期与官方快照一致", dc.get("ok") is True, "3 events matched", dc)

    # published + 统计期/序列一致 -> 回填 actual
    mock_nfp = [{"release_name": "Employment Situation", "release_date": "2027-01-08",
                 "ref_period": "December 2026", "result_status": "published",
                 "source": "BLS", "result": {"series_id": "UNRATE", "value": 4.2,
                                             "observation_period": "2026-12-01",
                                             "observed_at": "2027-01-08 08:30"}}]
    mock_db = {"records": [{"event_id": "NFP_2027-01-08", "source_type": "consensus",
                            "consensus_value": {"unrate": 4.0}}]}
    layer = build_risk_layer(event_results=mock_nfp, institution_db=mock_db)
    nfp = layer["confirmed_events"][1]
    add("事件结果映射回填actual", nfp.get("actual") == 4.2 and nfp.get("status") == "published",
        4.2, {"actual": nfp.get("actual"), "status": nfp.get("status")})
    add("量纲一致计算Surprise", nfp.get("consensus") == 4.0 and nfp.get("surprise") == 0.2,
        {"consensus": 4.0, "surprise": 0.2},
        {"consensus": nfp.get("consensus"), "surprise": nfp.get("surprise")})
    add("就业方向与通胀反向", nfp.get("direction_score") == 1, 1,
        {"score": nfp.get("direction_score"), "note": nfp.get("surprise_note")})

    # 统计期不符：不得用其他期顶替
    bad_period = [{"release_name": "Employment Situation", "release_date": "2027-01-08",
                   "ref_period": "December 2026", "result_status": "published",
                   "result": {"series_id": "UNRATE", "value": 5.5,
                              "observation_period": "2026-10-01"}}]
    l2 = build_risk_layer(event_results=bad_period, institution_db=mock_db)
    add("统计期不符不回填", l2["confirmed_events"][1].get("actual") is None, None,
        l2["confirmed_events"][1].get("actual"))

    # published_value_unavailable -> 不回填
    unavailable = [{"release_name": "Consumer Price Index", "release_date": "2027-01-13",
                    "ref_period": "December 2026", "result_status": "published_value_unavailable",
                    "result": None}]
    l3 = build_risk_layer(event_results=unavailable, institution_db=mock_db)
    add("值不可用不回填", l3["confirmed_events"][2].get("actual") is None, None,
        l3["confirmed_events"][2].get("actual"))

    # 量纲不一致（PCE 指数 vs 月率）-> actual 回填但 surprise 保持 None
    mock_pce = [{"release_name": "Personal Income and Outlays", "release_date": "2026-12-23",
                 "ref_period": "November 2026", "result_status": "published",
                 "result": {"series_id": "PCEPI", "value": 132.703,
                            "observation_period": "2026-11-01"}}]
    pce_db = {"records": [{"event_id": "PCE_2026-12-23", "source_type": "consensus",
                           "consensus_value": {"core_pce_mom": 0.2}}]}
    l4 = build_risk_layer(event_results=mock_pce, institution_db=pce_db)
    pce = l4["confirmed_events"][0]
    add("量纲不一致不臆造Surprise",
        pce.get("actual") == 132.703 and pce.get("surprise") is None,
        {"actual": 132.703, "surprise": None},
        {"actual": pce.get("actual"), "surprise": pce.get("surprise"),
         "note": pce.get("surprise_note")})

    # v0.9.27 P1-2：series_id 严格相等
    _base_nfp = {"release_name": "Employment Situation", "release_date": "2027-01-08",
                 "ref_period": "December 2026", "result_status": "published",
                 "result": {"series_id": "UNRATE", "value": 4.2,
                            "observation_period": "2026-12-01"}}
    _good = dict(_base_nfp)
    _wrong = dict(_base_nfp)
    _wrong["result"] = dict(_base_nfp["result"])
    _wrong["result"]["series_id"] = "CPIAUCSL"
    _missing = dict(_base_nfp)
    _missing["result"] = {k: v for k, v in _base_nfp["result"].items() if k != "series_id"}
    add("series_id正确序列通过",
        len(_match_results(CONFIRMED_EVENTS[1], [_good])) == 1, 1,
        len(_match_results(CONFIRMED_EVENTS[1], [_good])))
    add("series_id错误序列拒绝",
        len(_match_results(CONFIRMED_EVENTS[1], [_wrong])) == 0, 0,
        len(_match_results(CONFIRMED_EVENTS[1], [_wrong])))
    add("series_id缺失拒绝",
        len(_match_results(CONFIRMED_EVENTS[1], [_missing])) == 0, 0,
        len(_match_results(CONFIRMED_EVENTS[1], [_missing])))

    # v0.9.27 P1-3：生命周期回归——第二次请求（record_event_results 返回空）仍显示已发布结果
    # 模拟：第一次把 PCE 结果写入持久化日志，第二次 record_event_results 返回空列表，
    # 但风险层读的是持久化日志 _all_res（此处用 mock_pce 代表），实际值不得丢失。
    _all_res_persisted = list(mock_pce)  # 已持久化的全部结果（跨请求稳定）
    _first_new = list(mock_pce)          # 第一次请求的新增记录
    _second_new = []                     # 第二次请求：event_key 已存在，新增为空
    lf = build_risk_layer(event_results=_first_new, institution_db=pce_db)
    ls = build_risk_layer(event_results=_second_new, institution_db=pce_db)  # 缺陷版：读新增
    lf2 = build_risk_layer(event_results=_all_res_persisted, institution_db=pce_db)  # 修复版：读持久化
    add("首次请求显示已发布结果",
        lf["confirmed_events"][0].get("actual") == 132.703, 132.703,
        lf["confirmed_events"][0].get("actual"))
    add("二次请求读新增会丢失(缺陷复现)",
        ls["confirmed_events"][0].get("actual") is None, None,
        ls["confirmed_events"][0].get("actual"))
    add("二次请求读持久化不丢失(修复验证)",
        lf2["confirmed_events"][0].get("actual") == 132.703, 132.703,
        lf2["confirmed_events"][0].get("actual"))

    # v0.9.27 P2-1：FOMC 官方观察节点纳入日期一致性审计
    add("FOMC观察节点纳入官方检查",
        dc.get("watch_checked") == 1 and dc.get("checked") == 4,
        {"watch_checked": 1, "checked": 4},
        {"watch_checked": dc.get("watch_checked"), "checked": dc.get("checked")})

    # v0.9.34 P0：覆盖有效期与来源核验时间分离
    _cover_now = build_risk_layer()
    _snap = _official_snapshot() or {}
    _cov = _cover_now.get("coverage") or {}
    add("覆盖期内来源核验通过",
        _cover_now.get("coverage_complete") is True
        and _cover_now.get("data_status") == "complete"
        and _cov.get("source_verified") is True
        and _cov.get("in_valid_window") is True
        and _cov.get("valid_from") == "2026-12-23"
        and _cov.get("valid_until_exclusive") == "2027-01-14",
        {"complete": True, "window": "2026-12-23 ~ 2027-01-14"},
        {"data_status": _cover_now.get("data_status"),
         "valid_from": _cov.get("valid_from"),
         "valid_until_exclusive": _cov.get("valid_until_exclusive")})
    add("来源核验时间与生成时间分离",
        _cover_now.get("source_verified_at") == _snap.get("built_at")
        and bool(_cover_now.get("generated_at")),
        _snap.get("built_at"),
        {"source_verified_at": _cover_now.get("source_verified_at"),
         "generated_at": _cover_now.get("generated_at")})
    _after = build_risk_layer(now=datetime.datetime(2027, 1, 14, 12, 0))
    _acov = _after.get("coverage") or {}
    add("覆盖期结束后不声称完整",
        _after.get("coverage_complete") is False
        and _after.get("data_status") == "out_of_coverage"
        and _acov.get("in_valid_window") is False
        and _acov.get("source_verified") is True,
        {"coverage_complete": False, "data_status": "out_of_coverage"},
        {"coverage_complete": _after.get("coverage_complete"),
         "data_status": _after.get("data_status"),
         "in_valid_window": _acov.get("in_valid_window")})

    # v0.9.35 P1-4：覆盖区间与必填事件由官方快照显式提供，不由事件日期推导
    _decl = _snap.get("coverage") or {}
    add("覆盖区间来自官方快照显式声明",
        bool(_decl) and _cov.get("valid_from") == _decl.get("valid_from")
        and _cov.get("valid_until_exclusive") == _decl.get("valid_until_exclusive")
        and _cov.get("required_events") == _decl.get("required_events"),
        {"valid_from": _decl.get("valid_from"),
         "valid_until_exclusive": _decl.get("valid_until_exclusive")},
        {"valid_from": _cov.get("valid_from"),
         "valid_until_exclusive": _cov.get("valid_until_exclusive")})
    _orig_snap = globals()["_official_snapshot"]
    globals()["_official_snapshot"] = lambda: {k: v for k, v in _snap.items() if k != "coverage"}
    try:
        _no_decl = _coverage_from_official()
    finally:
        globals()["_official_snapshot"] = _orig_snap
    add("缺少显式覆盖声明时保守拒绝",
        _no_decl.get("complete") is False
        and "official_coverage_missing" in (_no_decl.get("missing_required_events") or []),
        {"complete": False, "missing": "official_coverage_missing"},
        {"complete": _no_decl.get("complete"),
         "missing": _no_decl.get("missing_required_events")})
    return cases
