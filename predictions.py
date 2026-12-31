# -*- coding: utf-8 -*-
"""
v0.4 预测历史不可覆盖 + 失效记录
================================================================
每次预测追加保存到 history/predictions.jsonl（只追加不覆盖），
记录生成时间/金价/方向/中枢/区间/有效期，后续回填实际行情与失效状态。
原预测不被新预测覆盖，保证历史回测的真实性。
"""
import os
import json
import datetime
import threading
import hashlib

# v0.7.1 影子模块修正：本文件位于 _patched/ 时，数据目录必须指向原模块所在目录
_HERE = os.path.dirname(os.path.abspath(__file__))
BASE = (os.path.dirname(_HERE)
        if os.path.basename(_HERE) == "_patched" else _HERE)
HIST = os.path.join(BASE, "history")
PRED_JSONL = os.path.join(HIST, "predictions.jsonl")
# v0.6.5：被去重拦下的触发写入这里——它们是"发生过的事件"，但不是正式预测版本，
# 不能参与回测样本，也不能被当成一次新预测。
TRIGGER_LOG = os.path.join(HIST, "trigger_log.jsonl")
TRIGGER_LOG_MAX = 2000      # 超过则裁剪，只保留最近 N 条，避免无限膨胀
# v0.6.8：不可变账本（记录每条历史预测的不可覆盖字段摘要，用于事后核对"历史是否被改写"）
LEDGER_PATH = os.path.join(HIST, "immutability_ledger.json")
# v0.9.22 P1：结果真值独立账本（与预测本体账本分离，互不覆盖）。
RESULT_TRUTH_LEDGER = os.path.join(HIST, "result_truth_ledger.json")
_RT_GENESIS = "0" * 64
_RT_FIELDS = ("prediction_uid", "prediction_id", "revision", "action", "old_price",
              "new_price", "old_return_pct", "new_return_pct", "old_source",
              "new_source", "old_at", "new_at", "reason")
# v0.9.24 P0：记录级唯一身份所需的最小必需字段（prediction_uid 兼容旧账本缺失）。
_RT_REQUIRED = ("prediction_id", "revision", "action", "previous_digest", "current_digest")
# v0.9.24 P1：可注入的原子替换函数，便于反向测试模拟磁盘 OSError。
_RT_REPLACE = os.replace
# v0.9.23 P1：账本损坏必须 fail-closed，不得伪装成空账本。
RESULT_TRUTH_PENDING = os.path.join(HIST, "result_truth_pending.json")


class ResultTruthLedgerError(RuntimeError):
    """结果真值账本不可读或结构损坏；调用方必须停止写入并保留原文件。"""


def _rt_write_pending(info):
    """best-effort 记录待补账状态；写失败不影响主流程，但 reconcile 会再试。"""
    try:
        os.makedirs(os.path.dirname(RESULT_TRUTH_PENDING), exist_ok=True)
        with open(RESULT_TRUTH_PENDING, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _rt_read_pending():
    if not os.path.exists(RESULT_TRUTH_PENDING):
        return None
    try:
        with open(RESULT_TRUTH_PENDING, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"error": "pending_file_corrupt"}


def _rt_clear_pending():
    try:
        if os.path.exists(RESULT_TRUTH_PENDING):
            os.remove(RESULT_TRUTH_PENDING)
    except Exception:
        pass
# v0.9.0：2026-12-09 美联储实际决议（已发生事实，已联网核实，来源可追溯）。
# 这是"观测记录"，不进入 predictions.jsonl，不作为预测样本，不参与打分主链。
FED_DECISION_2026_12_09 = {
    "event_key": "2026-12-09|FOMC|decision_hike_25bp",
    "decision": "hike_25bp",
    "decision_cn": "加息25基点",
    "target_range_pct": [4.00, 4.25],
    "vote": "12-0",
    "chair": "Kevin Warsh",
    "chair_cn": "凯文·沃什",
    "chair_note": "用户审核文本写作'鲍威尔(Warsh)'为笔误；现任主席为 Kevin Warsh。",
    "meeting_start_date": "2026-12-08",
    "meeting_end_date": "2026-12-09",
    "meeting_date": "2026-12-09",
    "statement_release_date": "2026-12-09",
    "statement_release_time_et": "14:00",
    "statement_release_time_beijing": "2026-12-10 03:00",
    "statement_release_time_source": "美联储官网 FOMC 声明（用户审核指出官方注明美东14:00）；冬令时EST=UTC-5，换算北京次日03:00",
    "press_conference_time": None,
    "time_status": "partially_verified",
    "is_second_hike_since_sep": True,
    "met_expectation": True,
    "dot_plot_2026_median_pct": 4.1,
    "dot_plot_2027_median_pct": 4.6,
    "dot_plot_2027_prev_pct": 4.1,
    "dot_plot_note": "2027年底预测中值较9月上调50bp（4.1%→4.6%）",
    "statement_tone": "经济活动强劲扩张、通胀仍高",
    "chair_tone": "通胀过高但不认为通胀形势恶化；金融条件已收紧 → 相对点阵图偏温和",
    "verified_at": "2026-12-10",
    "verified_sources": [
        "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        "央视新闻 2026-12-10 美联储宣布加息25个基点",
        "新华财经 2026-12-10 美联储宣布加息25个基点 上调利率预测",
        "汇通财经/新浪财经/24K99 2026-12-10 黄金先跌后涨行情",
    ],
    "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "is_forecast": False,
    "written_to_predictions": False,
}


def fed_decision_impact():
    """v0.9.0 P0-1：返回已核实决议记录（只读），不触碰 predictions.jsonl。"""
    return dict(FED_DECISION_2026_12_09)


# v0.9.1：2026-12-10 CPI（BLS 官方日历，美东 08:30 = 北京 21:30）。
# 本任务书写于北京时间 13:47，事件尚未发布；以下只有事件边界与回填字段清单，
# 没有任何实际值、预期差或市场反应。发布后按 event_key 追加观测，不回写历史预测。
CPI_EVENT_2026_12_10 = {
    "event_key": "2026-12-10|BLS|CPI|November_2026",
    "release_name": "Consumer Price Index",
    "release_name_cn": "美国消费者物价指数（CPI）",
    "release_date": "2026-12-10",
    "release_time_et": "08:30 AM",
    "release_time_beijing": "2026-12-10 21:30",
    "timezone_note": "美东冬令时 EST=UTC-5；北京 UTC+8；相差 13 小时。date 是发布日期，ref_period 是统计期，二者不可互换。",
    "ref_period": "November 2026",
    "source": "BLS",
    "status": "pending_release",
    "expectation_placeholder": {
        "headline_cpi_yoy_expected": None,
        "core_cpi_yoy_expected": None,
        "headline_cpi_mom_expected": None,
        "note": "预期值未从官方日历取得；不填数字，不编造市场一致预期。",
    },
    "backfill_fields": [
        {"field": "headline_cpi_actual_yoy", "status": "pending_backfill", "note": "总体CPI同比实际值"},
        {"field": "headline_cpi_surprise_yoy_bp", "status": "pending_backfill", "note": "总体CPI同比实际−预期（基点）；只比较同一口径"},
        {"field": "core_cpi_actual_yoy", "status": "pending_backfill", "note": "核心CPI同比实际值"},
        {"field": "core_cpi_surprise_yoy_bp", "status": "pending_backfill", "note": "核心CPI同比实际−预期（基点）"},
        {"field": "headline_cpi_actual_mom", "status": "pending_backfill", "note": "总体CPI环比实际值；不能只看同比"},
        {"field": "us2y_reaction_bp_1h", "status": "pending_backfill", "note": "2年期美债收益率发布后1小时变化（基点）"},
        {"field": "real_rate_10y_reaction_bp_1h", "status": "pending_backfill", "note": "10年期TIPS实际利率发布后1小时变化（基点）"},
        {"field": "dxy_reaction_pct_1h_4h_close", "status": "pending_backfill", "note": "DXY 发布后1h/4h/收盘表现"},
        {"field": "gold_reaction_pct_1h_4h_close", "status": "pending_backfill", "note": "黄金发布后1h/4h/收盘表现"},
        {"field": "source_and_timestamp", "status": "pending_backfill", "note": "每项反应的数据来源与北京时间"},
    ],
    "actual_values": None,
    "market_reaction": None,
    "data_policy": (
        "数据未发布，不得填值；发布后按同一 event_key 追加事件观测，"
        "不回写任何历史正式预测或锁定快照。CPI 高于预期不直接等同黄金必跌，"
        "须同时看核心CPI、环比、2Y、10Y实际利率、DXY 与黄金分时反应。"
    ),
    "is_forecast": False,
    "written_to_predictions": False,
    "prediction_rewrite": False,
}


def cpi_event_status():
    """v0.9.1 P1-4：只读返回 CPI 待发布状态与回填字段清单。

    只读取本地官方日历快照，不联网、不猜测实际值、不写 predictions.jsonl。
    """
    import copy as _copy
    d = _copy.deepcopy(CPI_EVENT_2026_12_10)
    try:
        path = os.path.join(HIST, "macro_calendar", "official_snapshot.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                snap = json.load(fh)
            for ev in snap.get("events") or []:
                if (ev.get("date") == d["release_date"]
                        and "Consumer Price Index" in str(ev.get("name") or "")):
                    d["calendar_event"] = dict(ev)
                    d["ref_period"] = ev.get("ref_period") or d["ref_period"]
                    d["source_url"] = ev.get("source_url")
                    d["snapshot_built_at"] = snap.get("built_at")
                    prov = snap.get("provenance") or {}
                    d["snapshot_version"] = prov.get("snapshot_version")
                    break
            for s in snap.get("sources") or []:
                if s.get("source") == "BLS":
                    d["calendar_fetch_time"] = s.get("fetched_at")
                    d["calendar_source_status"] = s.get("status")
                    break
    except Exception as e:
        d["calendar_read_error"] = str(e)[:200]
    return d


def record_fed_decision_event():
    """v0.9.0 P0-1：把已发生决议追加到事件结果日志（去重、不覆盖、不写预测）。

    返回 (new_rows, total)：新增行数与当前事件日志总行数。
    """
    import io as _io
    d = dict(FED_DECISION_2026_12_09)
    path = os.path.join(HIST, "macro_event_results.jsonl")
    existing = set()
    rows = []
    if os.path.exists(path):
        with _io.open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    existing.add(r.get("event_key"))
                    rows.append(r)
                except Exception:
                    pass
    if d["event_key"] in existing:
        return 0, len(rows)
    row = {
        "event_key": d["event_key"],
        "release_name": "FOMC",
        "release_label": "FOMC 利率决议（已发生）",
        "release_date": d["statement_release_date"],
        "published_at": d["statement_release_date"],
        "meeting_start_date": d["meeting_start_date"],
        "meeting_end_date": d["meeting_end_date"],
        "statement_release_date": d["statement_release_date"],
        "statement_release_time_et": d["statement_release_time_et"],
        "statement_release_time_beijing": d["statement_release_time_beijing"],
        "press_conference_time": d["press_conference_time"],
        "date_semantics": "statement_release_date",
        "source": "FOMC/federalreserve.gov + 央视/新华财经（已联网核实）",
        "source_url": d["source_url"],
        "recorded_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "result": {
            "decision": d["decision"],
            "decision_cn": d["decision_cn"],
            "target_range_pct": d["target_range_pct"],
            "vote": d["vote"],
            "chair": d["chair"],
            "dot_plot_2026_median_pct": d["dot_plot_2026_median_pct"],
            "dot_plot_2027_median_pct": d["dot_plot_2027_median_pct"],
            "dot_plot_2027_prev_pct": d["dot_plot_2027_prev_pct"],
        },
        "result_status": "decision_observed_actual",
        "is_forecast": False,
        "written_to_predictions": False,
        "data_update": {"before": None, "after": d["target_range_pct"],
                        "data_status": "actual_decision_observed",
                        "note": "已发生决议结果，来源见 source_url；未回写任何预测快照。"},
        "prediction_change": {"before": None, "after": None, "status": "no_rewrite",
                              "note": "决议只追加事件登记，不改写历史正式预测。"},
        "note": ("本条为已发生事实观测（2026-12-09 加息25bp），经联网核实；"
                 "仅登记事件结果，不作为预测样本，不进入打分主链。"),
    }
    with _io.open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return 1, len(rows) + 1


# v0.9.2 P2-6：真实到期结果只追加独立文件，绝不改写 predictions.jsonl。
MATURITY_RESULTS_PATH = os.path.join(HIST, "maturity_results.jsonl")


def maturity_results_path():
    """v0.9.2：真实到期结果追加文件路径。"""
    return MATURITY_RESULTS_PATH


def append_maturity_results(recs=None, today=None):
    """把已到期正式预测的实际价格追加到独立账本（幂等、不回写预测）。

    返回 (new_rows, total_rows)。没有可用实际价格时留空，不猜测。
    """
    import io as _io
    today = today or datetime.date.today().isoformat()
    path = maturity_results_path()
    existing = set()
    total = 0
    if os.path.exists(path):
        with _io.open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    existing.add(r.get("idempotency_key"))
                    total += 1
                except Exception:
                    pass
    new_rows = []
    for r in (recs if recs is not None else load_predictions()):
        if not r.get("id") or not r.get("valid_until"):
            continue
        if str(r.get("valid_until"))[:10] > str(today)[:10]:
            continue
        ap = r.get("actual_price")
        if ap is None:
            continue
        basis = r.get("price_basis") or "未声明"
        key = "%s|%s|%s" % (r.get("id"), r.get("valid_until"), basis)
        if key in existing:
            continue
        row = {
            "idempotency_key": key,
            "prediction_id": r.get("id"),
            "snapshot_id": r.get("snapshot_id"),
            "horizon": r.get("horizon"),
            "valid_until": r.get("valid_until"),
            "actual_price": ap,
            "actual_return_pct": r.get("actual_return_pct"),
            "price_basis": basis,
            "source": "formal_prediction_record",
            "filled_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "note": "真实到期结果独立追加；不回写 predictions.jsonl。",
        }
        new_rows.append(row)
        existing.add(key)
    if new_rows:
        with _io.open(path, "a", encoding="utf-8") as fh:
            for row in new_rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(new_rows), total + len(new_rows)
# 写盘与测试共用一把锁：测试会临时改写 PRED_JSONL，若与真实写入交错会写串文件
_IO_LOCK = threading.RLock()

# 预测有效期（交易日）：超过此期限自动过期
VALID_TRADING_DAYS = {1:2, 3:5, 7:12, 30:45}

# v0.6.3：到期日计算口径版本。任何口径变更必须升版本号，
# 便于识别"同一天同期限却不同到期日"是口径变更而非计算错误。
# v0.6.7：升到 v2 —— 补齐节礼日（Boxing Day）及其补休日。
#   v1 遗漏了 2026-12-28 / 2027-12-28（12/26 落在周末时的英国银行假日补休），
#   导致跨圣诞的 30 日到期日少算 1 天。旧版本保留，供历史记录按原口径复算。
# v0.6.8：升到 v3 —— 补全 LBMA 伦敦金休市安排（2026–2028）：
#   · 显式登记"落在周末的节日"本身（圣诞/节礼日/元旦），
#     之前只登记了补休日，假期清单本身不完整；
#   · 补 2028 年全部休市日：元旦补休(01-03)、耶稣受难日(04-14)、
#     复活节星期一(04-17)、圣诞节(12-25)、节礼日(12-26)；
#   · v1/v2 一律冻结不改，历史记录仍按各自版本复算。
CALENDAR_VERSION = "gold-london-v3"

# 假期目录：每个版本一份冻结清单，含日期、名称、来源、年份。
# 修改任何一版都会被历史记录复算检出，所以旧版本只增不改。
GOLD_HOLIDAY_CATALOG = {
    "gold-london-v1": {
        "source": "LBMA 伦敦金休市安排（早期近似表）",
        "frozen": True,
        "holidays": [
            {"date": "2026-01-01", "name": "元旦", "year": 2026},
            {"date": "2026-04-03", "name": "耶稣受难日", "year": 2026},
            {"date": "2026-04-06", "name": "复活节星期一", "year": 2026},
            {"date": "2026-12-25", "name": "圣诞节", "year": 2026},
            {"date": "2027-01-01", "name": "元旦", "year": 2027},
            {"date": "2027-03-26", "name": "耶稣受难日", "year": 2027},
            {"date": "2027-03-29", "name": "复活节星期一", "year": 2027},
            {"date": "2027-12-27", "name": "圣诞节补休（12-25为周六）", "year": 2027},
        ],
    },
    "gold-london-v2": {
        "source": "LBMA 伦敦金休市安排 + 英国银行假日（England & Wales）",
        "frozen": True,
        "holidays": [
            {"date": "2026-01-01", "name": "元旦", "year": 2026},
            {"date": "2026-04-03", "name": "耶稣受难日", "year": 2026},
            {"date": "2026-04-06", "name": "复活节星期一", "year": 2026},
            {"date": "2026-12-25", "name": "圣诞节", "year": 2026},
            {"date": "2026-12-28", "name": "节礼日补休（12-26为周六）", "year": 2026},
            {"date": "2027-01-01", "name": "元旦", "year": 2027},
            {"date": "2027-03-26", "name": "耶稣受难日", "year": 2027},
            {"date": "2027-03-29", "name": "复活节星期一", "year": 2027},
            {"date": "2027-12-27", "name": "圣诞节补休（12-25为周六）", "year": 2027},
            {"date": "2027-12-28", "name": "节礼日补休（12-26为周日）", "year": 2027},
        ],
    },
    "gold-london-v3": {
        "source": ("LBMA 伦敦金休市安排（LBMA Precious Metals Auction 休市日）"
                   " + 英国银行假日 England & Wales（含落在周末的补休日）"),
        "frozen": False,
        "covered_years": [2026, 2027, 2028],
        "rule": ("LBMA 伦敦金市在元旦、耶稣受难日、复活节星期一、圣诞节、节礼日休市；"
                 "节日落在周六/周日时按英国银行假日规则顺延至下一个工作日；"
                 "五月银行假日与夏季银行假日不闭市（LBMA 金市照常拍卖），故不在清单内。"),
        "holidays": [
            {"date": "2026-01-01", "name": "元旦", "year": 2026,
             "note": "英国银行假日；LBMA 休市"},
            {"date": "2026-04-03", "name": "耶稣受难日", "year": 2026,
             "note": "复活节前两天（Good Friday）；LBMA 休市"},
            {"date": "2026-04-06", "name": "复活节星期一", "year": 2026,
             "note": "复活节后第一个周一；LBMA 休市"},
            {"date": "2026-12-25", "name": "圣诞节", "year": 2026,
             "note": "周五，实际休市日"},
            {"date": "2026-12-26", "name": "节礼日", "year": 2026,
             "note": "周六（本身非交易日），登记以保持清单完整"},
            {"date": "2026-12-28", "name": "节礼日补休", "year": 2026,
             "note": "12-26 为周六，英国银行假日顺延至周一 12-28"},
            {"date": "2027-01-01", "name": "元旦", "year": 2027,
             "note": "周五，实际休市日"},
            {"date": "2027-03-26", "name": "耶稣受难日", "year": 2027,
             "note": "复活节前两天（Good Friday）；LBMA 休市"},
            {"date": "2027-03-29", "name": "复活节星期一", "year": 2027,
             "note": "复活节后第一个周一；LBMA 休市"},
            {"date": "2027-12-25", "name": "圣诞节", "year": 2027,
             "note": "周六（本身非交易日），登记以保持清单完整"},
            {"date": "2027-12-26", "name": "节礼日", "year": 2027,
             "note": "周日（本身非交易日），登记以保持清单完整"},
            {"date": "2027-12-27", "name": "圣诞节补休", "year": 2027,
             "note": "12-25 为周六，圣诞补休顺延至周一 12-27"},
            {"date": "2027-12-28", "name": "节礼日补休", "year": 2027,
             "note": "12-26 为周日，节礼日补休顺延至周二 12-28"},
            {"date": "2028-01-01", "name": "元旦", "year": 2028,
             "note": "周六（本身非交易日），登记以保持清单完整"},
            {"date": "2028-01-03", "name": "元旦补休", "year": 2028,
             "note": "01-01 为周六，英国银行假日顺延至周一 01-03"},
            {"date": "2028-04-14", "name": "耶稣受难日", "year": 2028,
             "note": "复活节 2028-04-16，前两天；LBMA 休市"},
            {"date": "2028-04-17", "name": "复活节星期一", "year": 2028,
             "note": "复活节后第一个周一；LBMA 休市"},
            {"date": "2028-12-25", "name": "圣诞节", "year": 2028,
             "note": "周一，实际休市日"},
            {"date": "2028-12-26", "name": "节礼日", "year": 2028,
             "note": "周二，实际休市日"},
        ],
    },
}
_GOLD_HOLIDAY_SETS = {v: {h["date"] for h in m["holidays"]}
                      for v, m in GOLD_HOLIDAY_CATALOG.items()}
# 兼容旧引用：默认取当前版本
_GOLD_HOLIDAYS = _GOLD_HOLIDAY_SETS[CALENDAR_VERSION]


def holiday_catalog(version=None):
    """返回某版本的假期清单（含名称/来源/年份），供页面与测试使用。"""
    v = version or CALENDAR_VERSION
    meta = GOLD_HOLIDAY_CATALOG.get(v) or {}
    return {"version": v, "source": meta.get("source"),
            "frozen": bool(meta.get("frozen")),
            "rule": meta.get("rule"),
            "covered_years": meta.get("covered_years"),
            "holidays": list(meta.get("holidays") or [])}


def calendar_diff_report(start_date, n, version_a="gold-london-v1",
                          version_b=None):
    """v0.6.8：同一日期 + 同一期限，在两个日历版本下的到期日差异 + 休市原因。

    返回：
      a/b        两个版本的到期日
      differ     是否不同
      diff_days  两个版本分别落在"多出来的休市日"上时，列出差在哪几天
      reason     差异原因（哪些休市日只在一个版本里）
    """
    version_b = version_b or CALENDAR_VERSION
    try:
        start = start_date if isinstance(start_date, datetime.date) else \
            datetime.date.fromisoformat(str(start_date))
    except Exception:
        return {"error": "start_date 需为 YYYY-MM-DD 或 date 对象"}
    out = {"start": start.isoformat(), "n": n,
           "version_a": version_a, "version_b": version_b}
    try:
        da, _ = add_trading_days_gold(start, n, version=version_a)
        db, _ = add_trading_days_gold(start, n, version=version_b)
    except Exception as e:
        out["error"] = str(e)[:100]
        return out
    out["a"] = da.isoformat()
    out["b"] = db.isoformat()
    out["differ"] = (da != db)
    hs_a = _GOLD_HOLIDAY_SETS.get(version_a) or set()
    hs_b = _GOLD_HOLIDAY_SETS.get(version_b) or set()
    only_b = sorted(hs_b - hs_a)
    only_a = sorted(hs_a - hs_b)
    names_b = {h["date"]: h["name"] for h in (GOLD_HOLIDAY_CATALOG.get(version_b, {})
                                               .get("holidays") or [])}
    names_a = {h["date"]: h["name"] for h in (GOLD_HOLIDAY_CATALOG.get(version_a, {})
                                               .get("holidays") or [])}
    # 只有【工作日】的休市日才会真正消耗掉一个交易日；
    # 落在周六/周日的节日本身不占交易日，只影响清单完整性（v3 显式登记）。
    hi = max(da, db)

    def _in_window(ds):
        d = datetime.date.fromisoformat(ds)
        return start < d <= hi and d.weekday() < 5

    rel_b = [x for x in only_b if _in_window(x)]
    rel_a = [x for x in only_a if _in_window(x)]
    weekend_only = [x for x in (only_b + only_a)
                    if start < datetime.date.fromisoformat(x) <= hi
                    and datetime.date.fromisoformat(x).weekday() >= 5]
    diff_days = [{"date": x, "name": names_b.get(x, ""), "in_version": version_b} for x in rel_b]
    out["diff_days"] = diff_days
    out["diff_days_a_only"] = [{"date": x, "name": names_a.get(x, ""),
                                 "in_version": version_a} for x in rel_a]
    out["weekend_only_additions"] = weekend_only
    out["only_in_b"] = [{"date": d, "name": names_b.get(d, "")} for d in only_b]
    out["only_in_a"] = [{"date": d, "name": names_a.get(d, "")} for d in only_a]
    if diff_days:
        out["reason"] = ("；".join("%s %s（仅 %s 有，落在计数窗口内，多消耗 1 个交易日）"
                                   % (x["date"], x["name"], version_b) for x in diff_days))
        if rel_a:
            out["reason"] += ("；另有 %s（仅 %s 有）" % (
                "、".join("%s %s" % (x, names_a.get(x, "")) for x in rel_a), version_a))
    elif rel_a:
        out["reason"] = "；".join("%s %s（仅 %s 有）" % (x, names_a.get(x, ""), version_a)
                                  for x in rel_a)
    elif out["differ"]:
        out["reason"] = "两个版本到期日不同，但差异休市日不在本窗口内（见 only_in_b/only_in_a）"
    else:
        out["reason"] = "两版本在本窗口内到期日相同"
    out["note"] = ("版本差异来自假期清单不同；同一份历史记录必须用它写入时的版本复算，"
                   "不得用当前版本改写旧记录。")
    return out


def add_trading_days_gold(start_date, n, version=None):
    """v0.6.3：按【黄金现货】交易日历计算第 n 个交易日。
    同一 (start_date, n, version) 必然得到同一结果，保证同日同期限到期日一致。

    v0.6.5：修复护栏过窄导致的静默错日（n=1 时 n*4 步不够跨连续休市）。
    v0.6.7：支持按【指定日历版本】复算——历史记录必须用它写入时的版本，
    否则补齐节礼日后会把旧记录判成"算错"。"""
    v = version or CALENDAR_VERSION
    holidays = _GOLD_HOLIDAY_SETS.get(v)
    if holidays is None:
        raise ValueError("未知的交易日历版本：%s" % v)
    d = start_date
    added = 0
    guard = 0
    limit = n * 4 + 10
    while added < n and guard < limit:
        guard += 1
        d += datetime.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        if d.isoformat() in holidays:
            continue
        added += 1
    if added < n:
        raise ValueError("交易日历计算失败：%s 起第 %d 个交易日超出护栏(%d 步)"
                         % (start_date.isoformat(), n, limit))
    return d, "第%d个黄金现货交易日(周一至周五,剔除%s休市日)" % (n, v)


def add_trading_days(start_date, n):
    """v0.6.1 数学验收：用交易日历算第n个交易日到期日。
    跳过周末 + 美国主要节假日（2026年）；不依赖第三方日历库。
    返回 (到期日date, 说明)。
    """
    # 2026-2027 美国市场节假日（NYSE），用于近似；正式回测应对接官方交易日历
    # v0.6.2 修复：30 交易日会跨年，原表只有 2026，导致 2027-01-01/01-18 未跳过、到期日偏早2天
    holidays_2026 = {
        "2026-01-01","2026-01-19","2026-02-16","2026-04-03","2026-05-25",
        "2026-06-19","2026-07-03","2026-09-07","2026-11-26","2026-12-25",
    }
    holidays_2027 = {
        "2027-01-01",  # New Year's Day
        "2027-01-18",  # Martin Luther King Jr. Day
        "2027-02-15",  # Presidents' Day
        "2027-04-02",  # Good Friday
        "2027-05-31",  # Memorial Day
        "2027-06-18",  # Juneteenth (observed)
        "2027-07-05",  # Independence Day (observed, 7/4 为周日)
        "2027-09-06",  # Labor Day
        "2027-11-25",  # Thanksgiving
        "2027-12-24",  # Christmas (observed)
    }
    holidays = holidays_2026 | holidays_2027
    d = start_date
    added = 0
    guard = 0
    while added < n and guard < n*3:
        guard += 1
        d += datetime.timedelta(days=1)
        if d.weekday() >= 5:      # 周末
            continue
        if d.isoformat() in holidays:
            continue
        added += 1
    return d, "第%d个交易日(跳过周末+2026-2027美股节假日近似)" % n


def ensure():
    os.makedirs(HIST, exist_ok=True)


# ===== v0.7.1 P0-1：保存链路诊断 =====
# 评审要求：failed_exception 必须能定位到「失败发生在哪一步」，
# 并明确「是否发生了部分写入、能否回滚、写入前后文件摘要」。
SAVE_DIAG = {}
# v0.7.2：本次保存判定（四类互斥状态 + 唯一未写入原因）
SAVE_DECISION = {}


def _record_decision(payload, prev, do_record, reason):
    """把 should_record 的结果归类为四类互斥状态，绝不混合多个可能原因。"""
    f = ((payload or {}).get("forecast") or {}).get("30") or {}
    prev = prev or {}
    t, pt = f.get("target"), prev.get("target") or prev.get("center")
    try:
        target_pct = abs((float(t) - float(pt)) / float(pt) * 100) if (t and pt) else None
    except (TypeError, ValueError, ZeroDivisionError):
        target_pct = None
    pn, po = f.get("probs") or {}, prev.get("probs") or {}
    try:
        prob_delta = max(abs(float(pn.get(k, 0)) - float(po.get(k, 0)))
                         for k in ("up", "down", "flat"))
    except (TypeError, ValueError):
        prob_delta = 0.0
    target_hit = target_pct is not None and target_pct >= TARGET_DELTA_PCT * 100
    prob_hit = prob_delta >= PROB_DELTA
    trigger = "target" if target_hit else ("probability" if prob_hit else None)
    dedupe = str(reason).startswith("预测指纹相同") or str(reason).startswith("同一事件")
    cooldown = str(reason).startswith("冷却期内")
    try:
        elapsed = ((datetime.datetime.now()
                    - datetime.datetime.fromisoformat(prev["generated_at"])).total_seconds() / 60
                   if prev.get("generated_at") else None)
    except Exception:
        elapsed = None

    if dedupe:
        category, unique_reason = "dedupe_block", reason
        # 去重命中意味着结果未变，不存在"阈值已触发"这回事
        trigger, target_hit, prob_hit = None, False, False
    elif cooldown:
        category = "cooldown_block"
        unique_reason = ("已触发，等待冷却期结束" if (target_hit or prob_hit) else reason)
    elif str(reason).startswith("大幅变化") or str(reason).startswith("目标价相对变化"):
        category, unique_reason = "target_threshold", None
    elif str(reason).startswith("概率变化"):
        category, unique_reason = "probability_threshold", None
    elif str(reason).startswith("无实质变化"):
        category, unique_reason = "no_material_change", reason
    elif do_record:
        category, unique_reason = "event_exempt", None
    else:
        category, unique_reason = "other_block", reason

    decision = {
        "category": category,
        "reason_code": (
            "major_event_cooldown_bypass"
            if category == "event_exempt" and elapsed is not None and elapsed < COOLDOWN_MINUTES
            else {
                "target_threshold": "target_threshold",
                "probability_threshold": "probability_threshold",
                "cooldown_block": "cooldown_block",
                "dedupe_block": "dedupe_block",
                "no_material_change": "no_material_change",
                "event_exempt": "event_exempt",
            }.get(category, "other_block")
        ),
        "should_record": bool(do_record),
        "reason": reason,
        "trigger_type": trigger,
        "threshold_triggered": bool(target_hit or prob_hit),
        "trigger_detail": (("目标价相对变化 %.3f%% ≥ 阈值 %.1f%%"
                            % (target_pct, TARGET_DELTA_PCT * 100)) if target_hit else
                           ("概率最大变化 %.3f ≥ 阈值 %.3f"
                            % (prob_delta, PROB_DELTA)) if prob_hit else None),
        "cooldown": {
            "active": cooldown,
            "would_block": bool(elapsed is not None and elapsed < COOLDOWN_MINUTES),
            "elapsed_minutes": round(elapsed, 1) if elapsed is not None else None,
            "required_minutes": COOLDOWN_MINUTES,
        },
        "dedupe": {"matched": dedupe, "reason": reason if dedupe else None},
        "unique_non_write_reason": (None if do_record else unique_reason),
        "recheck_after_cooldown": ({
            "rule": "冷却期结束后用当时最新行情重新评估 should_record；阈值仍触发且去重不命中才写入，否则不补写",
            "will_recheck": bool(cooldown),
            "current_trigger_type": trigger,
            "recheck_note": ("本次仅暂缓、不改写历史；下次刷新重新计算，达到阈值才写入" if cooldown else None),
        }),
        "label": ({
            "target_threshold": "目标价阈值触发，已写入",
            "probability_threshold": "概率阈值触发，已写入",
            "cooldown_block": unique_reason or "等待冷却期结束",
            "dedupe_block": "去重拦截：" + str(reason),
            "no_material_change": "未达阈值，未写入",
            "event_exempt": "重大事件豁免冷却，已写入",
        }.get(category) or reason),
    }
    SAVE_DECISION.clear()
    SAVE_DECISION.update(decision)
    return decision


def _apply_decision_to_diag(decision):
    """在含 global SAVE_DIAG 的函数之外更新诊断，避免重复 global 声明。"""
    global SAVE_DIAG
    if not SAVE_DIAG:
        return
    SAVE_DIAG["save_decision"] = dict(decision)
    SAVE_DIAG["unique_non_write_reason"] = decision.get("unique_non_write_reason")
    if not decision.get("should_record"):
        SAVE_DIAG["note"] = decision.get("unique_non_write_reason") or decision.get("reason")


def _file_sha256(path):
    """文件 SHA-256（十六进制）；文件不存在或读取失败返回 None。"""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def _count_jsonl_lines(path):
    """统计 JSONL 文件里的非空行数；读不到返回 None。"""
    try:
        n = 0
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    n += 1
        return n
    except Exception:
        return None


MODEL_VERSION = "v0.9.47"

# v0.6.8：唯一不可变快照 ID。
# 每次【实时计算】生成一个 snapshot_id；正式保存时写进记录，
# 之后的"保存后回读核对""预测验证""历史完整性检查"都引用同一个 ID，
# 从而保证"页面展示的"与"历史里存的"是同一批计算结果。
# v0.7.2：最近一次快照的创建时间（与预测生成时间、正式写入时间分开）
LAST_SNAPSHOT_CREATED_AT = None


def make_snapshot_id():
    """生成唯一快照 ID，并显式留档创建时间（跨进程唯一）。"""
    global LAST_SNAPSHOT_CREATED_AT
    import uuid as _uuid
    now = datetime.datetime.now()
    LAST_SNAPSHOT_CREATED_AT = now.isoformat(timespec="seconds")
    ts = now.strftime("%Y%m%dT%H%M%S")
    return "snap-%s-%s" % (ts, _uuid.uuid4().hex[:8])


def snapshot_key(rec, seen=None):
    """记录的不可变账本键：id + 同 id 出现序号（历史存在重复 id，不能只用 id）。"""
    rid = rec.get("id") or ""
    n = (seen or {}).get(rid, 0)
    return "%s#%d" % (rid, n)


def build_ledger(recs):
    """由记录列表生成 {账本键: 不可覆盖字段摘要}。"""
    seen = {}
    out = {}
    for r in recs:
        k = snapshot_key(r, seen)
        seen[r.get("id") or ""] = seen.get(r.get("id") or "", 0) + 1
        out[k] = _locked_digest(r)
    return out


def load_immutability_ledger():
    """读取不可变账本（v0.6.8 起建立；更早的历史没有账本，无法追溯判定）。"""
    p = LEDGER_PATH
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return data
        except Exception:
            pass
    return {"entries": {}, "started_at": None, "note": "账本尚未建立"}


def save_immutability_ledger(ledger, recs):
    """把不可变账本落盘。

    v0.6.8 修正：账本采用【只增不减】的合并语义——
      * 已有键绝不覆盖（万一历史被改写，旧的摘要必须保留下来作为证据，
        不能被新算出的值悄悄覆盖掉）；
      * 新键追加，覆盖范围只增不减；
      * 这样即使调用方误传了子集记录（例如测试套件写到了真实账本），
        账本覆盖率也不会被削小。
    """
    ledger = dict(ledger or {})
    old_entries = dict(ledger.get("entries") or {})
    new_entries = build_ledger(recs)
    merged = dict(old_entries)
    for k, v in new_entries.items():
        if k not in merged:
            merged[k] = v
    ledger["entries"] = merged
    ledger["started_at"] = ledger.get("started_at") or datetime.datetime.now().isoformat(timespec="seconds")
    ledger["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    ledger["baseline_established_at"] = ledger["started_at"]
    ledger["note"] = ("自 v0.6.8 起记录每条历史预测的不可覆盖字段摘要；"
                      "摘要不一致即视为历史被改写。"
                      "【基准建立时间】= %s；本账本只能证明该时间之后写入的历史完整性，"
                      "此前历史无账本，不可追溯判定，不得声称历史全部可验证。"
                      "账本只增不减：已有键不会被覆盖。"
                      % ledger["started_at"])
    ensure()
    p = LEDGER_PATH
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(ledger, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return ledger


def verify_immutability(recs=None, ledger=None):
    """核对历史记录与账本：返回逐项统计 + ok 总判定。

    ok=True 的含义：账本覆盖到的记录摘要全部一致（无篡改），
    且账本里登记的键在历史文件中都还在（历史未被删除）。
    untracked = 历史里有、但账本尚未登记的条数（账本建立前的历史属正常情况）。
    """
    recs = load_predictions() if recs is None else recs
    ledger = load_immutability_ledger() if ledger is None else ledger
    entries = (ledger or {}).get("entries") or {}
    cur = build_ledger(recs)
    mismatched, untracked = [], 0
    for k, dig in cur.items():
        if k in entries:
            if entries[k] != dig:
                mismatched.append(k)
        else:
            untracked += 1
    missing = [k for k in entries if k not in cur]
    baseline = (ledger or {}).get("baseline_established_at") or (ledger or {}).get("started_at")
    return {"ok": (not mismatched) and (not missing),
            "tracked": len(cur) - untracked, "untracked": untracked,
            "mismatched": mismatched, "missing_in_file": missing,
            "ledger_started_at": (ledger or {}).get("started_at"),
            "baseline_established_at": baseline,
            "ledger_updated_at": (ledger or {}).get("updated_at"),
            "ledger_entries": len(entries),
            "scope_statement": (
                "账本基准建立时间 = %s。"
                "本核对【只能证明该时间之后写入的历史记录未被改写/删除】；"
                "此前历史无账本，不可追溯判定，不在证明范围内。"
                % (baseline or "未建立")),
            "note": ("untracked>0 属正常：v0.6.8 建账本之前的历史无法追溯判定，"
                     "从建账本起的新记录才是被持续监控的部分。")}


# v0.6.1 数学验收：版本生成阈值——相对变化+冷却机制
TARGET_DELTA_PCT = 0.003    # 30日目标价相对变化≥0.3%才生成新版本
PROB_DELTA = 0.05           # 涨跌概率变化≥5个百分点才生成新版本
COOLDOWN_MINUTES = 20       # 冷却期：20分钟内即使有变化也不重复生成（除非重大事件）
# v0.6.2：豁免冷却的情形（熔断/方向变/新数据）也必须满足最小间隔，
# 否则一次熔断会在几秒内刷出多条同价记录（12/01 09:09:53/54/58 实测）。
MIN_EXEMPT_INTERVAL_SEC = 60
# v0.6.3：大幅变化（目标价≥1%）应允许突破冷却，否则真实行情变化会被压在冷却期外
BIG_MOVE_PCT = 0.01


def prediction_fingerprint(target, probs, direction, horizon, calendar_start):
    """v0.6.3：预测指纹。同一交易日+同一期限+同一目标价/概率/方向 => 同一指纹。
    用于阻止同一触发事件在短时间内重复写入版本（评审要求）。"""
    import hashlib
    p = probs or {}
    raw = "%s|%s|%.2f|%s|%s" % (
        calendar_start or "", horizon, float(target or 0),
        ",".join("%.4f" % float(p.get(k, 0)) for k in ("up", "down", "flat")),
        direction or "")
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


def prediction_event_id(calendar_start, horizon, trigger_reason, direction):
    """v0.6.4：事件ID。同一交易日的同一类触发（如同一次熔断、同一方向切换）
    只对应一个事件，事件ID相同即视为"同一次预测事件"，不应重复入库。
    与指纹的区别：指纹看结果是否相同，事件ID看是否由同一事件触发。"""
    import hashlib
    import re as _re
    # 去掉原因里的时间/数值抖动，只保留事件类型，避免同一熔断因措辞微差被当成两个事件
    kind = _re.sub(r"[0-9.]+", "#", str(trigger_reason or ""))[:40]
    raw = "%s|%s|%s|%s" % (calendar_start or "", horizon, kind, direction or "")
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


# v0.6.4：版本一经写入即不可覆盖的字段（用于写入前自校验）
# v0.6.8：新增 snapshot_id / snapshot_lock —— 快照身份与被锁定的字段集合同样不可改写。
LOCKED_FIELDS = ("generated_at", "spot", "target", "probs", "intervals",
                 "valid_until", "calendar_start", "calendar_version", "fingerprint",
                 "snapshot_id", "snapshot_lock")

# v0.7.0：方向判定证据也必须锁定。
# 方向由未舍入原值判定，原值与判定过程一旦落盘就不可再改，
# 否则事后无法复核当初的分类是否正确（舍入翻转正是这类隐患）。
#
# 兼容性说明：不能直接把这两个字段塞进 LOCKED_FIELDS——
# 账本里存的是按 LOCKED_FIELDS 算出的摘要，改基会连带改变【全部历史记录】的摘要，
# 使既有账本条目全部判为「被篡改」。因此改为版本化的补充基：
# LOCKED_FIELDS_V2 包含旧基 + 新增字段，而摘要计算时【只取记录里实际存在的字段】。
#   · 老记录没有新字段 → 摘要与 v0.6.8 基线完全一致 → 账本继续有效；
#   · 新记录有新字段 → 新字段一并纳入摘要，被改动即被检出；
#   · 若把新记录里的新字段删掉，摘要同样变化 → 同样被检出。
LOCKED_FIELDS_V2 = LOCKED_FIELDS + ("target_change_pct_raw", "direction_decision")


def _locked_digest(rec):
    """把不可覆盖字段做成摘要，用于写盘前确认没有被改动。

    v0.7.0：基线扩展为 LOCKED_FIELDS_V2（旧基 + 方向判定证据），
    但【旧基部分保持完全一致的取值口径】（缺失键照样写成 None），
    只有新增的两个字段才按「记录里实际存在才纳入」处理。
    这样老记录的摘要与 v0.6.8 基线逐字节一致 → 既有不可变账本继续有效；
    新记录则把方向判定证据一并锁定（改动或删除都会被检出）。
    """
    import hashlib
    basis = {k: rec.get(k) for k in LOCKED_FIELDS}
    for k in LOCKED_FIELDS_V2[len(LOCKED_FIELDS):]:
        if k in rec:
            basis[k] = rec.get(k)
    return hashlib.md5(json.dumps(basis, sort_keys=True, ensure_ascii=False,
                                  default=str).encode("utf-8")).hexdigest()


def _write_all(recs, before_digests=None):
    """重写整份历史文件（仅用于刷新计数/到期回填）。
    v0.6.4：写盘前逐个核对不可覆盖字段，任何一条被改动就中止写入并保留原文件，
    从机制上保证"版本永久不可覆盖"，而不是靠约定。
    注意：摘要按【数组下标】对齐而不是按 id —— 历史里存在同一秒写入导致的
    重复 id（2026-11-30T14-06-22 有 4 条），按 id 比对会误判成"被篡改"。"""
    if before_digests:
        if len(before_digests) != len(recs):
            raise RuntimeError("拒绝写入：记录数量变化（%d → %d），只允许追加" % (len(before_digests), len(recs)))
        for i, r in enumerate(recs):
            if _locked_digest(r) != before_digests[i]:
                raise RuntimeError("拒绝写入：第 %d 条记录(%s)的不可覆盖字段被修改" % (i, r.get("id")))
    tmp = PRED_JSONL + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, PRED_JSONL)


# ===== v0.9.22 P1：结果真值独立摘要链 =====
def _rt_record_valid(rec):
    """v0.9.24 P2：逐条结构校验；null / 缺必需字段 / 类型错误均返回 False。"""
    return (isinstance(rec, dict)
            and all(rec.get(k) is not None for k in _RT_REQUIRED)
            and isinstance(rec.get("revision"), int)
            and isinstance(rec.get("previous_digest"), str)
            and isinstance(rec.get("current_digest"), str))


def _rt_prediction_uid(rec, index=None):
    """v0.9.24 P0：记录级稳定唯一身份（锁定字段摘要 + 历史序号）。

    不修改原始预测记录。同一秒内两条 spot 不同的重复 id 预测会得到不同摘要，
    从而得到不同 uid；index 为 append-only 历史行序号，提供额外稳定性。
    """
    _base = (rec.get("id") or rec.get("snapshot_id") or "")
    _seq = "" if index is None else str(index)
    _dig = _locked_digest(rec)
    return hashlib.sha256(("%s|%s|%s" % (_base, _seq, _dig)).encode("utf-8")).hexdigest()[:16]


def _rt_content_equal(expected, actual):
    """v0.9.24 P1：按 _RT_FIELDS 的 canonical 口径比对完整真值内容。"""
    _a = dict(expected)
    _b = dict(actual)
    # 兼容 v0.9.22/0.9.23 旧账本记录（无 prediction_uid）。
    if not _b.get("prediction_uid"):
        _b["prediction_uid"] = _a.get("prediction_uid")
    return _rt_canonical(_a) == _rt_canonical(_b)


def _rt_default_ledger():
    return {"version": "v0.9.24", "records": [],
            "head": {"count": 0, "digest": _RT_GENESIS}}


def _rt_canonical(entry):
    return json.dumps({k: entry.get(k) for k in _RT_FIELDS},
                      ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _rt_digest(previous_digest, entry):
    h = hashlib.sha256()
    h.update((previous_digest or _RT_GENESIS).encode("utf-8"))
    h.update(b"|")
    h.update(_rt_canonical(entry).encode("utf-8"))
    return h.hexdigest()


def _rt_load():
    """文件不存在 -> 初始化空账本；文件存在但损坏 -> fail-closed 抛错。

    v0.9.23 P1：绝不把损坏账本伪装成空账本，否则 verify 会误报 ok=true/records=0，
    _rt_append 还会在空账本基础上重写、丢失原有真值历史。
    """
    if not os.path.exists(RESULT_TRUTH_LEDGER):
        return _rt_default_ledger()
    try:
        with open(RESULT_TRUTH_LEDGER, encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception as e:
        raise ResultTruthLedgerError("ledger_unreadable: %s" % str(e)[:120])
    if (not isinstance(d, dict) or not isinstance(d.get("records"), list)
            or not isinstance(d.get("head"), dict)
            or "count" not in (d.get("head") or {})
            or "digest" not in (d.get("head") or {})):
        raise ResultTruthLedgerError("ledger_invalid_structure")
    # v0.9.24 P2：逐条结构校验，损坏必须明确报告，不得留到 verify 抛裸 AttributeError。
    for _i, _r in enumerate(d["records"]):
        if not _rt_record_valid(_r):
            raise ResultTruthLedgerError("ledger_record_invalid_at_%d" % _i)
    return d


def _rt_append(entries):
    """把本次结果真值写入追加到独立账本；records 只增不改，原子写盘。"""
    if not entries:
        return _rt_load()
    # v0.9.23 P1：追加前先校验现有链；账本损坏或链断裂一律拒绝，保留原文件。
    d = _rt_load()
    _pre = verify_result_truth_chain(d)
    if not _pre.get("ok"):
        raise ResultTruthLedgerError("chain_invalid_before_append: %s"
                                     % ",".join(_pre.get("issues") or []))
    prev = (d.get("head") or {}).get("digest") or _RT_GENESIS
    for _e in entries:
        rec = dict(_e)
        rec["previous_digest"] = prev
        rec["current_digest"] = _rt_digest(prev, rec)
        prev = rec["current_digest"]
        d["records"].append(rec)
    d["version"] = "v0.9.24"
    d["head"] = {"count": len(d["records"]), "digest": prev}
    tmp = RESULT_TRUTH_LEDGER + ".tmp"
    # v0.9.24 P1：普通文件系统异常也必须进入失败处理，转换成统一异常由调用方写 pending。
    try:
        os.makedirs(os.path.dirname(RESULT_TRUTH_LEDGER), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
        _RT_REPLACE(tmp, RESULT_TRUTH_LEDGER)
    except OSError as e:
        raise ResultTruthLedgerError("ledger_write_failed: %s" % str(e)[:120])
    return d


def verify_result_truth_chain(ledger=None):
    """校验结果真值摘要链：删除/修改/重排/末条删除/revision跳号均须检出。

    可注入 ledger 做纯函数反向测试；不注入时读真实独立账本。
    """
    if ledger is None:
        try:
            d = _rt_load()
        except ResultTruthLedgerError as e:
            return {"ok": False, "records": 0, "error": str(e),
                    "issues": ["ledger_unreadable"], "version": "v0.9.24",
                    "pending": _rt_read_pending()}
    else:
        d = ledger
    issues = []
    records = d.get("records") or []
    # v0.9.24 P2：注入的 ledger 同样逐条校验，null/缺字段返回规范损坏结果。
    for _i, _r in enumerate(records):
        if not _rt_record_valid(_r):
            return {"ok": False, "records": len(records),
                    "issues": ["ledger_record_invalid_at_%d" % _i],
                    "version": d.get("version") or "v0.9.24",
                    "pending": _rt_read_pending()}
    prev = _RT_GENESIS
    seen = set()
    revisions = {}
    for i, rec in enumerate(records):
        if rec.get("previous_digest") != prev:
            issues.append("chain_break_at_%d" % i)
        calc = _rt_digest(rec.get("previous_digest") or _RT_GENESIS, rec)
        if calc != rec.get("current_digest"):
            issues.append("digest_mismatch_at_%d" % i)
        # v0.9.24 P0：重复 id 的两条预测以 uid 区分，避免误判重复 revision。
        _pid = rec.get("prediction_uid") or rec.get("prediction_id")
        _key = (_pid, rec.get("revision"))
        if _key in seen:
            issues.append("duplicate_revision_at_%d" % i)
        seen.add(_key)
        try:
            _rev_i = int(rec.get("revision"))
        except (TypeError, ValueError):
            _rev_i = -1
        _last = revisions.get(_pid)
        if _last is not None and _rev_i != _last + 1:
            issues.append("revision_gap_at_%d" % i)
        revisions[_pid] = _rev_i
        prev = rec.get("current_digest") or prev
    _head = d.get("head") or {}
    if _head.get("count") != len(records):
        issues.append("head_count_mismatch")
    if _head.get("digest") != prev:
        issues.append("head_digest_mismatch")
    return {"ok": not issues, "records": len(records),
            "head_digest": prev, "issues": issues,
            "version": d.get("version") or "v0.9.24",
            "pending": _rt_read_pending()}


def _rt_expected_from_predictions():
    """从正式预测记录重建期望条目（prediction_uid, revision -> entry）。

    v0.9.24 P0：历史含 4 组重复 id，改用 (uid, revision) 作唯一键，
    两条不同预测不再被合并成同一条目。
    """
    _expected = {}
    for _idx, r in enumerate(load_predictions()):
        if r.get("actual_price") is None:
            continue
        _uid = _rt_prediction_uid(r, _idx)
        _pid = r.get("id") or r.get("snapshot_id")
        _hist = list(r.get("actual_history") or [])
        _init = next((x for x in _hist if x.get("action") == "initial"), None)
        if _init:
            _expected[(_uid, 0)] = {
                "prediction_uid": _uid, "prediction_id": _pid, "revision": 0,
                "action": "initial", "old_price": None, "new_price": _init.get("price"),
                "old_return_pct": None, "new_return_pct": _init.get("return_pct"),
                "old_source": None, "new_source": _init.get("source"),
                "old_at": None, "new_at": _init.get("at"),
                "reason": "initial_backfill",
            }
        for x in _hist:
            if x.get("action") != "correction":
                continue
            try:
                _rev = int(x.get("revision") or 0)
            except (TypeError, ValueError):
                continue
            _expected[(_uid, _rev)] = {
                "prediction_uid": _uid, "prediction_id": _pid, "revision": _rev,
                "action": "correction", "old_price": x.get("old_price"),
                "new_price": x.get("new_price"),
                "old_return_pct": x.get("old_return_pct"),
                "new_return_pct": x.get("new_return_pct"),
                "old_source": x.get("old_source"), "new_source": x.get("new_source"),
                "old_at": x.get("old_at"), "new_at": x.get("new_at"),
                "reason": x.get("reason") or "explicit allow_correction",
            }
    return _expected


def reconcile_result_truth_ledger():
    """对比 predictions.jsonl 与独立账本：缺失补齐、内容冲突/孤立记录 fail-closed。

    v0.9.24 P0/P1：以 (prediction_uid, revision) 为唯一键；除缺失外还比对完整真值
    内容并检查孤立记录。内容不一致不覆盖旧账本、不自动补账，保留原始证据。
    """
    _pending = _rt_read_pending()
    try:
        d = _rt_load()
        _v = verify_result_truth_chain(d)
    except ResultTruthLedgerError as e:
        return {"ok": False, "error": str(e), "repaired": 0,
                "missing": [], "conflicts": [], "orphans": [], "pending": _pending}
    if not _v.get("ok"):
        return {"ok": False, "error": "chain_invalid_before_reconcile",
                "issues": _v.get("issues"), "repaired": 0,
                "missing": [], "conflicts": [], "orphans": [], "pending": _pending}
    _expected = _rt_expected_from_predictions()
    _have = {}
    for x in (d.get("records") or []):
        _k = (x.get("prediction_uid") or x.get("prediction_id"), x.get("revision"))
        _have[_k] = x
    _missing = sorted([k for k in _expected if k not in _have],
                      key=lambda x: (str(x[0]), x[1]))
    _conflicts = []
    for k in _expected:
        if k in _have and not _rt_content_equal(_expected[k], _have[k]):
            _conflicts.append({"key": [k[0], k[1]],
                               "expected": _rt_canonical(_expected[k]),
                               "actual": _rt_canonical(_have[k])})
    _orphans = []
    for k in _have:
        if k not in _expected:
            _orphans.append({"key": [k[0], k[1]], "actual": _rt_canonical(_have[k])})
    if _conflicts or _orphans:
        # v0.9.24 P1：内容不一致/孤立记录不得覆盖，保留证据并停止自动恢复。
        _rt_write_pending({"at": datetime.datetime.now().isoformat(timespec="seconds"),
                           "reason": "reconcile_conflict_or_orphan",
                           "conflicts": _conflicts[:20], "orphans": _orphans[:20]})
        return {"ok": False, "error": "content_conflict_or_orphan", "repaired": 0,
                "missing": [list(k) for k in _missing], "conflicts": _conflicts,
                "orphans": _orphans, "pending": _rt_read_pending()}
    if _missing:
        _entries = [_expected[k] for k in _missing]
        try:
            _rt_append(_entries)
        except ResultTruthLedgerError as e:
            _rt_write_pending({"at": datetime.datetime.now().isoformat(timespec="seconds"),
                               "reason": "reconcile_append_failed", "error": str(e)[:200]})
            return {"ok": False, "error": str(e), "repaired": 0,
                    "missing": [list(k) for k in _missing], "conflicts": [],
                    "orphans": [], "pending": _rt_read_pending()}
        _rt_clear_pending()
        return {"ok": True, "repaired": len(_entries),
                "missing": [list(k) for k in _missing], "conflicts": [],
                "orphans": [], "pending": None}
    if _pending:
        _rt_clear_pending()
    return {"ok": True, "repaired": 0, "missing": [], "conflicts": [],
            "orphans": [], "pending": None}


def mark_duplicates(recs):
    """v0.6.4：在【内存中】标记重复事件版本，绝不改写/删除历史记录。
    判定：同一 (horizon, calendar_start) 下，指纹相同或
          (目标价、整数概率、方向) 完全相同，且生成时间相差 ≤ 10 分钟。
    返回 {id: 首次出现的那条 id}。"""
    first = {}
    dup = {}
    for r in recs:
        key = (r.get("horizon"),
               r.get("calendar_start") or str(r.get("generated_at"))[:10],
               r.get("fingerprint") or prediction_fingerprint(
                   r.get("target"), r.get("probs"), r.get("direction"),
                   r.get("horizon"), r.get("calendar_start") or str(r.get("generated_at"))[:10]))
        if key in first:
            a, b = first[key], r
            try:
                gap = abs((datetime.datetime.fromisoformat(b.get("generated_at"))
                           - datetime.datetime.fromisoformat(a.get("generated_at"))).total_seconds())
            except Exception:
                gap = None
            if gap is None or gap <= 600:
                dup[r.get("id")] = a.get("id")
                continue
        first[key] = r
    return dup


def _snapshot(payload):
    """完整数据快照（供回测复现，剔除过大字段）。
    v0.6.4：补充原始行情尾部（最近30根收盘）与数据时点，
    使"当时的输入"可在事后被独立复核，而不只是记录一个汇总分。"""
    md = payload.get("market") or {}
    tail = payload.get("gold_tail") or []
    gold = (md.get("gold") or {})
    rows = gold.get("rows") or []
    return {
        "market": payload.get("market"),
        "fx": payload.get("fx"),
        "basis": payload.get("basis"),
        "tech": payload.get("tech"),
        "short_term": payload.get("short_term"),
        "score100": payload.get("score100"),
        "calib_source": (payload.get("calib") or {}).get("source"),
        "calib_status": (payload.get("calibration_status") or {}).get("status_code"),
        # v0.6.4：原始行情快照（尾部30根 + 最新日期 + 年化波动）
        "gold_closes_tail": [(r.get("close") if isinstance(r, dict) else r) for r in (tail or rows[-30:])],
        "gold_last_date": ((rows[-1].get("date") if rows else None)
                           or (tail[-1].get("date") if tail else None)),
        "vol_annual_pct": payload.get("vol"),
        "realtime": payload.get("realtime"),
        "params_version": payload.get("params_version"),
        "calendar_version": (payload.get("calendar") or {}).get("version"),
    }


def _normalize_probs_final(probs):
    """v0.8.7：正式保存前统一归一化，返回未舍入三分类概率。"""
    d = {"up": 0.0, "down": 0.0, "flat": 0.0}
    for k in d:
        try:
            d[k] = max(0.0, float((probs or {}).get(k) or 0.0))
        except Exception:
            d[k] = 0.0
    s = sum(d.values())
    if s <= 0:
        return {"up": 0.0, "down": 0.0, "flat": 1.0}
    return {k: d[k] / s for k in d}


def _largest_remainder_int_final(probs, total=100):
    """v0.8.7：由最终未舍入 probs 用最大余数法生成整数展示。"""
    d = _normalize_probs_final(probs)
    raw = {k: d[k] * total for k in d}
    fl = {k: int(v) for k, v in raw.items()}
    rem = total - sum(fl.values())
    for k in sorted(raw, key=lambda k: raw[k] - fl[k], reverse=True)[:max(0, rem)]:
        fl[k] += 1
    return fl


def should_record(payload, prev=None, force=False):
    """v0.6.1 数学验收：版本生成阈值 + 冷却机制。
    返回 (是否记录, 原因)。
    - 首条 / 用户强制 → 必记
    - 重大事件(熔断/方向改变/新宏观数据) → 忽略冷却，立即记
    - 普通变化 → 须同时满足：过冷却期 + 目标价相对变化≥0.3% 或 概率变化≥5pp
    """
    if force:
        return True, "用户强制重新预测"
    if prev is None:
        return True, "首条预测"

    # —— v0.6.3：预测指纹去重（同一结果不得重复入库）——
    _f30 = payload["forecast"]["30"]
    _start = datetime.date.today().isoformat()
    _fp = prediction_fingerprint(_f30.get("target"), _f30.get("probs"),
                                 _f30.get("signal"), 30, _start)
    # v0.6.4：旧记录没有 fingerprint 字段时，用其自身字段现算再比，
    # 否则"上一条是旧版记录"会让去重完全失效（12/01 09:09 三条同价即此原因）。
    _prev_fp = prev.get("fingerprint") or prediction_fingerprint(
        prev.get("target") or prev.get("center"), prev.get("probs"),
        prev.get("direction"), 30,
        prev.get("calendar_start") or str(prev.get("generated_at"))[:10])
    if _prev_fp == _fp:
        return False, "预测指纹相同(目标价/概率/方向均未变，合并刷新)"

    # —— 公共前置：距上一条不足最小间隔，且无实质变化 → 一律不记 ——
    # v0.6.2：防止熔断/方向判定抖动在数秒内刷出多条同价版本
    gen_prev = prev.get("generated_at")
    _mins = None
    if gen_prev:
        try:
            _mins = (datetime.datetime.now() - datetime.datetime.fromisoformat(gen_prev)).total_seconds()/60
        except Exception:
            _mins = None

    def _material_change():
        """目标价相对变化≥0.3% 或 概率变化≥5pp 才算实质变化。"""
        f_ = payload["forecast"]["30"]
        t_ = f_.get("target")
        pt_ = prev.get("target") or prev.get("center")
        if t_ and pt_ and abs(t_ - pt_)/abs(pt_) >= TARGET_DELTA_PCT:
            return True
        pn = f_.get("probs") or {}
        po = prev.get("probs") or {}
        return any(abs(pn.get(k, 0) - po.get(k, 0)) >= PROB_DELTA for k in ("up", "down", "flat"))

    # —— 重大事件：可豁免冷却，但仍需过最小间隔或确有实质变化 ——
    cb = (payload.get("circuit_breaker") or {}).get("level")
    event_reason = None
    if cb and cb not in ("normal", "none", ""):
        event_reason = "突发行情熔断 %s" % cb
    f = payload["forecast"]["30"]
    if not event_reason and f.get("signal") != prev.get("direction"):
        event_reason = "预测方向改变"
    if not event_reason:
        new_ev = [e["key"] for e in (payload.get("events", {}).get("macro", []))
                  if e.get("real_data")]
        old_ev = (prev.get("revision") or {}).get("new_events") or []
        if [e for e in new_ev if e not in old_ev]:
            event_reason = "重大宏观数据公布"

    if event_reason:
        # v0.6.4：同一事件（事件ID相同）即使数值有微差，也不生成新版本。
        _evid = prediction_event_id(_start, 30, event_reason, f.get("signal"))
        if prev.get("event_id") == _evid and not _material_change():
            return False, "同一事件(事件ID %s)且无实质变化，合并刷新" % _evid
        # 距上条 <60 秒且无实质变化 → 合并为刷新，不新增版本
        if _mins is not None and _mins * 60 < MIN_EXEMPT_INTERVAL_SEC and not _material_change():
            return False, "%s但距上条< %d秒且无实质变化(合并刷新)" % (event_reason, MIN_EXEMPT_INTERVAL_SEC)
        return True, event_reason

    # —— 冷却期检查（普通变化必须过冷却；大幅变化可突破）——
    if _mins is not None and _mins < COOLDOWN_MINUTES:
        _t = f.get("target"); _pt = prev.get("target") or prev.get("center")
        if _t and _pt and abs(_t - _pt)/abs(_pt) >= BIG_MOVE_PCT:
            return True, "大幅变化 %.2f%%（突破冷却）" % ((_t-_pt)/abs(_pt)*100)
        return False, "冷却期内(%d<%d分钟)" % (int(_mins), COOLDOWN_MINUTES)

    # —— 普通变化阈值 ——
    target = f["target"]
    prev_target = prev.get("target") or prev.get("center")
    if prev_target and abs(target - prev_target)/abs(prev_target) >= TARGET_DELTA_PCT:
        return True, "目标价相对变化 %.2f%%" % ((target-prev_target)/abs(prev_target)*100)
    p_now = f.get("probs") or {}
    p_old = prev.get("probs") or {}
    for k in ("up", "down", "flat"):
        if abs(p_now.get(k, 0) - p_old.get(k, 0)) >= PROB_DELTA:
            return True, "概率变化 %s ≥5pp" % k
    return False, "无实质变化(普通行情刷新)"


def append_prediction(payload):
    # v0.7.1 P0-1k：进入保存流程先把诊断块重置为「未新增正式版本」。
    # 否则在「未达改版条件 / 冷却期 / 指纹去重命中」这些提前返回的分支里，
    # SAVE_DIAG 会残留上一次（很可能是嵌套自检里临时文件）的诊断，
    # 页面就会出现「save_status=not_saved 但 save_stage=saved」的自相矛盾，
    # 而且那个条数来自与真实历史无关的临时文件。
    global SAVE_DIAG, SAVE_DECISION
    SAVE_DECISION.clear()
    SAVE_DIAG = {
        "save_stage": "not_recorded",
        "expected_record_count": len((payload or {}).get("horizons") or []),
        "actual_record_count": 0,
        "history_records_before": None,
        "history_records_after": None,
        "rollback_status": "not_needed",
        "snapshot_hash_before": None,
        "snapshot_hash_after": None,
        "exception_type": None,
        "exception_message": None,
        "partial_write": False,
        "atomic_write": True,
        "note": "本次未新增正式版本；唯一原因见 save_decision.unique_non_write_reason。",
    }
    """追加一条预测快照（不覆盖历史）。v0.5：记录版本、修改原因、完整快照。
    v0.6.1：无实质变化的普通刷新不生成新版本。返回 records（空列表=未记录）。
    v0.6.4：起始交易日只取一次（跨零点运行也不会出现两个到期日）；
            记录事件ID/日历序号；标 immutable，写盘前校验不可覆盖字段。
    v0.6.5：被指纹/事件去重拦下的触发写入 trigger_log，与正式版本严格分开统计。"""
    with _IO_LOCK:
        return _append_prediction_locked(payload)


def _append_prediction_locked(payload):
    ensure()
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    # v0.6.4：全函数只取一次"今天"，所有周期/指纹/日历起点共用，杜绝跨零点分叉
    _today = datetime.date.today()
    spot = payload["forecast"]["30"]["spot"]
    prev = get_latest(30)  # 修改前的30日预测
    do_record, reason = should_record(payload, prev)
    decision = _record_decision(payload, prev, do_record, reason)
    _apply_decision_to_diag(decision)
    if not do_record:
        # v0.6.5：真正的"重复事件"要留痕（可审计），但绝不能混进正式样本。
        # 只记录指纹/事件ID命中的情况；普通行情刷新的冷却期不记，避免日志被秒级刷新灌满。
        if reason.startswith("预测指纹相同") or reason.startswith("同一事件"):
            _log_trigger(payload, reason, prev)
        # 更新上一条的"最后刷新时间"，但不新增版本
        if prev:
            try:
                recs = load_predictions()
                before = [_locked_digest(r) for r in recs]   # 按数组下标对齐，兼容重复id的历史记录
                for r in recs:
                    if r.get("id") == prev.get("id"):
                        r["last_refreshed_at"] = ts
                        r["refresh_count"] = int(r.get("refresh_count", 0)) + 1
                _write_all(recs, before)   # v0.6.4：只允许改刷新计数
            except Exception:
                pass
        return []
    records = []
    for h in payload["horizons"]:
        f = payload["forecast"][str(h)]
        ints = f["intervals"]
        _fprobs = _normalize_probs_final(f.get("probs"))
        _fprobs_int = _largest_remainder_int_final(_fprobs)
        _vu, _vu_basis = add_trading_days_gold(_today, h)
        _fp_h = prediction_fingerprint(f.get("target"), _fprobs,
                                       f.get("signal"), h, _today.isoformat())
        # v0.6.4：历史里已出现同一秒写入导致 id 相同（2026-11-30T14-06-22 撞了 4 条），
        # 追加 4 位随机后缀保证 id 唯一；旧 id 保持原样不改写。
        import uuid as _uuid
        # v0.6.8：快照身份 + 被锁定的字段集合
        _snap_id = payload.get("snapshot_id") or make_snapshot_id()
        _f30 = payload.get("forecast", {}).get("30") or {}
        _fmeta30 = _f30.get("meta") or {}
        _snapshot_lock = {
            "spot_at_save": spot,
            "target": f.get("target"),
            "probs": _fprobs,
            "probs_int": _fprobs_int,
            "intervals": {"p50": ints["p50"], "p80": ints["p80"], "p95": ints["p95"]},
            "valid_until": _vu.isoformat(),
            "calendar_start": _today.isoformat(),
            "calendar_version": CALENDAR_VERSION,
            "params_version": payload.get("params_version"),
            "code_version": MODEL_VERSION,
            "data_updated_at": (payload.get("data_updated_at")
                                 or (payload.get("realtime") or {}).get("time")),
            "score100": f.get("score100"),
            # v0.6.8：该周期概率计算实际使用的动力分（可独立复算模型方向概率）
            "probs_score100": f.get("probs_score100"),
            "fingerprint": _fp_h,
        }
        rec = {
            "id": "%s_h%s_%s" % (ts.replace(":","-"), h, _uuid.uuid4().hex[:4]),
            "record_id": "%s_h%s_%s" % (ts.replace(":","-"), h, _uuid.uuid4().hex[:4]),
            # v0.9.12：新记录归组字段（旧历史不改写，只读映射兼容）。
            "forecast_event_id": payload.get("forecast_event_id") or _snap_id,
            "parent_event_id": payload.get("parent_event_id"),
            "version": MODEL_VERSION,
            # v0.9.14：新记录版本追溯（旧历史只读兼容，不覆盖/重算/替换）。
            "parameter_version": payload.get("params_version"),
            "probability_model_version": payload.get("probability_model_version") or MODEL_VERSION,
            "scenario_model_version": payload.get("scenario_model_version") or MODEL_VERSION,
            # v0.6.8：唯一不可变快照 ID（同一次正式预测的 4 个周期共用一个）
            "snapshot_id": _snap_id,
            "snapshot_lock": _snapshot_lock,
            "generated_at": ts,
            # v0.7.2：快照创建 / 预测生成 / 正式写入三个时间分开留档
            "snapshot_created_at": payload.get("snapshot_created_at"),
            "forecast_generated_at": payload.get("forecast_generated_at"),
            "formal_written_at": ts,
            "horizon": h, "horizon_unit": "交易日",
            "spot": spot,
            # ===== v0.5 核心字段 =====
            "target": f["target"],
            "target_change_pct": f["target_change_pct"],
            # v0.7.0：同时固化【未舍入原值】与方向判定证据。
            # 方向一律由未舍入原值判定（forecast.direction_decision），
            # 这里把原值与判定留痕，未来到期复盘时能复核当初的判定过程，
            # 也能看出「展示值四舍五入后是否可能翻转分类」。
            "target_change_pct_raw": f.get("target_change_pct_raw"),
            "direction_decision": f.get("direction_decision"),
            "median": f["median"],
            "most_likely": f["most_likely"],
            "intervals": {"p50":ints["p50"],"p80":ints["p80"],"p95":ints["p95"]},
            "probs": _fprobs,
            "probs_int": _fprobs_int,
            "scenarios": f["scenarios"],
            "conclusion": f["conclusion"],
            "rmb_target": f["rmb_gold"]["target_rmb_per_g"],
            "rmb_intervals": f["rmb_gold"]["intervals"],
            # 辅助
            "direction": f["signal"], "score100": f["score100"],
            # v0.6.8：该周期概率计算实际使用的动力分（与 score100=30日动力分 并存，不改旧语义）
            "probs_score100": f.get("probs_score100"),
            "regime": payload.get("regime", {}).get("regime"),
            "market_status": payload.get("prediction_status", {}).get("status"),
            "model_confidence": payload.get("confidence_factor"),
            # ===== 修改溯源（v0.6.1：四类原因分开记录）=====
            "revision": {
                "is_revision": bool(prev),
                "prev_id": prev.get("id") if prev else None,
                "prev_version": prev.get("version","v0.4") if prev else None,
                "prev_target": (prev.get("target") or prev.get("center")) if prev else None,
                "prev_probs": prev.get("probs") if prev else None,
                "target_change": (f["target"]-(prev.get("target") or prev.get("center")))
                                 if prev and (prev.get("target") or prev.get("center")) else None,
                "price_change_pct": round((spot/prev["spot"]-1)*100,3) if prev and prev.get("spot") else None,
                # 1) 预测触发原因（市场层面：为何重算）
                "trigger_reason": reason,
                # 2) 模型状态变化（样本不足/降级/数据缺失）——不是市场原因
                "model_state": {
                    "market_status": payload.get("prediction_status",{}).get("status"),
                    "model_status": payload.get("model_status"),
                    "confidence": payload.get("confidence_factor"),
                    "is_degraded": payload.get("model_status") in ("degraded","watch","invalid"),
                },
                # 3) 预测修正原因（目标价/概率/区间具体变了什么）
                "revision_reason": {
                    "target_changed": bool(prev and (prev.get("target") or prev.get("center")) and
                                           abs(f["target"]-(prev.get("target") or prev.get("center")))>=1),
                    "probs_changed": bool(prev and any(
                        abs((f.get("probs") or {}).get(k,0)-(prev.get("probs") or {}).get(k,0))>=0.02
                        for k in ("up","down","flat"))),
                    "interval_changed": bool(prev and prev.get("intervals",{}).get("p80") !=
                                             (ints.get("p80") if isinstance(ints,dict) else None)),
                },
                # 4) 预测失效原因（熔断/突破边界）
                "invalidation_reason": (payload.get("circuit_breaker",{}).get("level")
                                        if payload.get("circuit_breaker",{}).get("level") in
                                        ("anomaly","invalid","pause") else None),
                # 兼容旧字段
                "trigger": reason,
                "new_events": [e["key"] for e in payload.get("events",{}).get("macro",[])
                               if e.get("real_data")] if payload.get("events") else [],
                "reason": payload.get("primary_conclusion",""),
            },
            "snapshot": _snapshot(payload),
            # ===== v0.6.3/0.6.4：到期日与日历口径 =====
            "valid_until": _vu.isoformat(),
            "valid_trading_days": h,                 # 有效交易日序号=期限
            "maturity_basis": _vu_basis,
            "calendar_version": CALENDAR_VERSION,
            "calendar_start": _today.isoformat(),
            "calendar_source": "伦敦金现货交易日历（周一至周五，剔除全球休市日）",
            # ===== v0.6.4：去重标识 =====
            "fingerprint": _fp_h,                    # 结果指纹（数值相同则相同）
            "event_id": prediction_event_id(_today.isoformat(), h, reason, f.get("signal")),
            # ===== v0.6.4：版本不可覆盖声明 =====
            "immutable": True,
            "immutable_fields": list(LOCKED_FIELDS_V2),
            "price_basis": ("到期日伦敦金现货 17:00 伦敦时间收盘价（口径预先定义，到期后不得改选价格）；"
                            "缺失时取最近有效交易日同一时点"),
            # v0.6.3：模型代码/参数/数据时点快照，保证可复现
            "code_version": MODEL_VERSION,
            "params_version": (payload.get("params_version") or None),
            "data_time": (payload.get("realtime") or {}).get("time") if isinstance(payload.get("realtime"), dict) else None,
            "data_date": (payload.get("realtime") or {}).get("date") if isinstance(payload.get("realtime"), dict) else None,
            "price_source": "新浪·伦敦金现货 XAU/USD",
            # v0.6.8：因子快照 + 数据更新时间 + 概率口径标记
            "factor_snapshot": {
                "score100": f.get("score100"),
                "weighted_z": f.get("weighted_z"),
                "coverage_pct": _fmeta30.get("coverage_pct"),
                "active_count": _fmeta30.get("active_count"),
                "real_data_pct": _fmeta30.get("real_data_coverage_pct"),
                "contribs": [{"key": c.get("key"), "name": c.get("name"),
                              "contrib": c.get("contrib"), "eff_weight": c.get("eff_weight"),
                              "grade": c.get("grade")}
                             for c in (f.get("contribs") or [])],
            },
            "data_updated_at": (payload.get("data_updated_at")
                                or (payload.get("realtime") or {}).get("time")
                                or (payload.get("realtime") or {}).get("date")),
            # 正式预测记录里的概率 = 模型方向概率（compute_probs 口径）。
            # 情景树隐含方向分布不写入记录，也不进入回测/Brier/校准。
            "prob_set": "model",
            "prob_set_label": "模型方向概率",
            "data_sources": {
                "gold": "新浪·伦敦金现货 XAU/USD",
                "fx": (payload.get("fx") or {}).get("source"),
                "calib_source": (payload.get("calib") or {}).get("source"),
                "calib_status": (payload.get("calibration_status") or {}).get("status_code"),
            },
            "spot_at_save": spot,
            "snapshot_digest": (payload.get("payload_digest") or None),
            "actual_price": None, "actual_return_pct": None,
            "invalidated": False, "invalid_reason": None, "filled_at": None,
        }
        records.append(rec)
    # ===== v0.7.1 P0-1：原子写入 + 阶段化诊断 =====
    # 评审要求：失败必须能定位到阶段、说明是否部分写入、能否回滚；
    # 且「四周期只写入一部分」这种不完整事件组绝不能留在历史里。
    # 做法：不再直接 append 历史文件，而是把「既有全部记录 + 本次新记录」
    #       整体写入临时文件，校验条数后再原子 replace 覆盖历史文件。
    #       replace 是原子操作 → 要么全量写成功，要么历史文件完全没被改动。
    global SAVE_DIAG
    diag = {
        "save_stage": "record_write",
        "expected_record_count": len(records),
        "actual_record_count": 0,
        "history_records_before": 0,
        "history_records_after": 0,
        "rollback_status": "not_needed",
        "snapshot_hash_before": None,
        "snapshot_hash_after": None,
        "exception_type": None,
        "exception_message": None,
        "partial_write": False,
        "atomic_write": True,
        "note": "",
    }
    SAVE_DIAG = diag
    tmp = PRED_JSONL + ".tmp"
    try:
        existing = load_predictions()
        diag["history_records_before"] = len(existing)
        diag["snapshot_hash_before"] = _file_sha256(PRED_JSONL)
        all_recs = list(existing) + list(records)
        diag["save_stage"] = "record_write"
        with open(tmp, "w", encoding="utf-8") as fh:
            for r in all_recs:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except Exception:
                pass
        diag["save_stage"] = "flush"
        written = _count_jsonl_lines(tmp)
        if written is not None and written != len(all_recs):
            raise RuntimeError("拒绝替换：临时文件条数不符（期望 %d，实际 %d）"
                               % (len(all_recs), written))
        diag["save_stage"] = "replace"
        os.replace(tmp, PRED_JSONL)
        diag["actual_record_count"] = len(records)
        diag["history_records_after"] = _count_jsonl_lines(PRED_JSONL) or len(all_recs)
        diag["snapshot_hash_after"] = _file_sha256(PRED_JSONL)
        diag["save_stage"] = "saved"
        diag["rollback_status"] = "not_needed"
        diag["note"] = ("本次写入为原子替换：先把「既有记录 + 本次四周期记录」写满临时文件并"
                        "校验条数，再整体替换历史文件，因此不存在「只写入部分周期」的中间态；"
                        "替换失败时历史文件保持原样。")
    except Exception as e:
        # 回滚：丢弃临时文件，历史文件未被触碰（不存在部分写入）
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        diag["rollback_status"] = "rolled_back_no_partial_write"
        diag["partial_write"] = False
        diag["actual_record_count"] = 0
        try:
            diag["history_records_after"] = _count_jsonl_lines(PRED_JSONL) or 0
        except Exception:
            pass
        diag["exception_type"] = type(e).__name__
        diag["exception_message"] = str(e)[:300]
        if not diag.get("note"):
            diag["note"] = ("本次未写入任何正式预测版本；历史文件保持原样，"
                            "不存在部分写入的不完整事件组。")
        raise
    # v0.6.8：把新记录的不可覆盖摘要写入不可变账本（历史只增不改）
    try:
        save_immutability_ledger(load_immutability_ledger(), load_predictions())
    except Exception:
        pass
    return records


def _log_trigger(payload, reason, prev):
    """v0.6.5：把被去重拦下的触发写入独立日志。
    这些日志证明"同一事件被触发过 N 次但只保存 1 个版本"，
    它们不是预测版本，不参与任何准确率/覆盖率统计。"""
    try:
        ensure()
        f = payload["forecast"]["30"]
        rec = {
            "logged_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "reason": reason,
            "target": f.get("target"),
            "probs": f.get("probs_int") or f.get("probs"),
            "direction": f.get("signal"),
            "fingerprint": prediction_fingerprint(
                f.get("target"), f.get("probs"), f.get("signal"), 30,
                datetime.date.today().isoformat()),
            "prev_id": (prev or {}).get("id"),
            "prev_generated_at": (prev or {}).get("generated_at"),
            "counted_as_sample": False,
            "note": "重复触发日志：同一事件/同一指纹，未生成正式预测版本，不计入独立样本",
        }
        with open(TRIGGER_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _trim_trigger_log()
    except Exception:
        pass


def _trim_trigger_log():
    """日志裁剪：只保留最近 TRIGGER_LOG_MAX 条，防止长期运行无限增长。"""
    try:
        if not os.path.exists(TRIGGER_LOG):
            return
        with open(TRIGGER_LOG, encoding="utf-8") as fh:
            lines = [ln for ln in fh if ln.strip()]
        if len(lines) <= TRIGGER_LOG_MAX:
            return
        keep = lines[-TRIGGER_LOG_MAX:]
        tmp = TRIGGER_LOG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(keep)
        os.replace(tmp, TRIGGER_LOG)
    except Exception:
        pass


def duplicate_event_reconciliation():
    """v0.8.9 P0-2：167 条重复事件版本与 528 条正式记录逐条映射（只读）。

    不删除、不覆盖历史；三个概念互斥：
      - 重复事件版本：mark_duplicates 标记的记录（528 子集）
      - 重复 ID 撞车：同一 id 出现多次
      - 重复触发日志：trigger_log.jsonl 中 counted_as_sample=false 的条目
    """
    import collections as _C
    recs = load_predictions()
    dup_events = set(mark_duplicates(recs).keys())
    id_counter = _C.Counter(r.get("id") for r in recs)
    dup_ids = {k for k, v in id_counter.items() if v > 1}

    # 事件组归组与 engine._group_events 完全同口径：
    # 按 (generated_at, 物理顺序分轮) 归组，每组含 h1/h3/h7/h30 → 528 条 = 132 组。
    by_ts = _C.defaultdict(list)
    for idx, r in enumerate(recs):
        ts = r.get("generated_at") or r.get("id")
        by_ts[ts].append((idx, r))
    grp_key_of_id = {}
    groups = {}
    for ts, items in by_ts.items():
        by_h = _C.defaultdict(list)
        for idx, r in items:
            by_h[r.get("horizon")].append(r)
        maxn = max((len(v) for v in by_h.values()), default=0)
        for k in range(maxn):
            gk = "grp@%s#%d" % (ts, k)
            members = []
            for h in sorted(by_h.keys(), key=lambda x: (x is None, x)):
                if k < len(by_h[h]):
                    members.append(by_h[h][k])
            groups[gk] = members
            for m in members:
                grp_key_of_id[id(m)] = gk

    rows = []
    for r in recs:
        if r.get("id") not in dup_events:
            continue
        gk = grp_key_of_id.get(id(r), "grp@%s#" % (r.get("generated_at") or ""))
        grp = groups.get(gk, [])
        kind = ("duplicate_id_collision" if r.get("id") in dup_ids
                else "duplicate_event_version")
        rows.append({
            "id": r.get("id"),
            "prediction_date": (r.get("generated_at") or "")[:10],
            "horizon": r.get("horizon"),
            "event_group_key": gk,
            "event_group_size": len(grp),
            "in_formal_528": True,
            "counted_as_independent_event": False,
            "category": kind,
        })

    # 触发日志：只读，单独分类，不计入正式记录。
    trigger_rows = []
    try:
        for line in open(TRIGGER_LOG, encoding="utf-8"):
            if not line.strip():
                continue
            d = json.loads(line)
            if d.get("counted_as_sample") is False:
                trigger_rows.append({
                    "id": d.get("id"),
                    "reason": d.get("reason") or d.get("skip_reason"),
                    "counted_as_sample": False,
                })
    except Exception:
        pass

    total = len(recs)
    n_groups = len(groups)
    clean_groups = sum(1 for k, g in groups.items()
                       if not any(r.get("id") in dup_events for r in g))
    dup_id_records = sum(id_counter[k] for k in dup_ids)
    dup_group_keys = {r["event_group_key"] for r in rows}
    return {
        "records_total": total,
        "duplicate_event_version_rows": rows,
        "duplicate_event_version_count": len(rows),
        "duplicate_id_groups": len(dup_ids),
        "duplicate_id_records": dup_id_records,
        "duplicate_trigger_log_rows": trigger_rows,
        "duplicate_trigger_log_count": len(trigger_rows),
        "event_groups_total": n_groups,
        "independent_event_count_after_dedup": n_groups,
        "event_groups_with_duplicate_versions": len(dup_group_keys),
        "clean_event_groups": clean_groups,
        "mutually_exclusive_note": ("重复事件版本(528子集)、重复ID撞车(记录)、重复触发日志(独立jsonl) "
                                    "三者概念互斥；前两者按物理记录计，后者不计入正式记录。"),
        "readonly_note": "只读审计，不删除、不覆盖历史 528 条正式预测。",
    }


def load_trigger_log():
    ensure()
    if not os.path.exists(TRIGGER_LOG):
        return []
    out = []
    with open(TRIGGER_LOG, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def count_formal_samples(horizon=30, recs=None):
    """v0.6.5：正式样本数 = 不同指纹的预测版本数。
    重复事件版本（同指纹）即便历史上被写下多条，也只算 1 个样本。"""
    recs = recs if recs is not None else load_predictions()
    fps = set()
    for r in recs:
        if r.get("horizon") != horizon:
            continue
        fp = r.get("fingerprint") or prediction_fingerprint(
            r.get("target") or r.get("center"), r.get("probs"), r.get("direction"),
            horizon, r.get("calendar_start") or str(r.get("generated_at"))[:10])
        fps.add(fp)
    return len(fps)


def append_prediction_unlocked_for_test(payload):
    """仅供自动化测试调用：绕过 _IO_LOCK 的外层包装，直接跑写入逻辑。"""
    return _append_prediction_locked(payload)


def load_predictions():
    ensure()
    if not os.path.exists(PRED_JSONL):
        return []
    out = []
    with open(PRED_JSONL, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try: out.append(json.loads(line))
                except Exception: pass
    return out


def get_latest_filled(horizon=30):
    """取最近一条已到期/已回填的预测，用于失效检查。"""
    recs = [r for r in load_predictions()
            if r.get("horizon") == horizon and r.get("actual_price") is not None]
    return recs[-1] if recs else None


def get_latest(horizon=30, recs=None):
    """取最近一条预测（含未到期），用于熔断对比。

    v0.7.2：可传入统一历史快照，避免同一轮计算里各模块各读一次文件。
    """
    _all = recs if recs is not None else load_predictions()
    _sub = [r for r in _all if r.get("horizon") == horizon]
    return _sub[-1] if _sub else None


def get_recent_revisions(limit=20, horizon=30, recs=None):
    """v0.5：返回最近的预测修正记录（精简版，供前端展示）。

    只保留展示所需字段，避免把完整 scenarios/snapshot 大对象塞进页面 payload。
    v0.6.2 P0-3：
      - 按时间【倒序】返回（最新在前），前端不再取到最旧的10条；
      - 补齐生成时现货价/目标收益率/概率/区间/到期日/快照摘要，使方向可复核。
    """
    _all = recs if recs is not None else load_predictions()
    recs = [r for r in _all if r.get("horizon") == horizon]
    # v0.6.4：在内存里标记"重复事件版本"，不改写文件、不删除历史
    # v0.7.2：与展示列表共用同一份快照，不再二次读文件
    _dup = mark_duplicates(_all)
    recs = recs[-limit:]
    recs = list(reversed(recs))          # v0.6.2：最新在前
    out = []
    for r in recs:
        rev = r.get("revision") or {}
        snap = r.get("snapshot") or {}
        _ver = r.get("version", "v0.4")
        _spot = r.get("spot")
        _tgt = r.get("target") or r.get("center")
        # v0.6.2 P0-3：v0.6.1 起 direction=目标价口径；更早版本是动力分口径，不能直接比较。
        # 旧记录绝不改写，但披露口径 + 给出按目标价复核的方向，供用户自行核对。
        _recalc = None
        if _spot and _tgt:
            _chg = (_tgt / _spot - 1) * 100
            _recalc = "偏多" if _chg > 0.6 else ("偏空" if _chg < -0.6 else "震荡")
        _mismatch = bool(_recalc and r.get("direction") in ("偏多","偏空","震荡")
                         and r.get("direction") != _recalc)
        # 口径标签以"实际是否一致"为准，避免 v0.6.1 过渡版记录被标"目标价口径"却提示用动力分
        if not _mismatch:
            _basis = "目标价口径"
        elif str(_ver) >= "v0.6.2":
            _basis = "目标价口径(数据异常)"
        else:
            _basis = "动力分口径(旧版)"
        # v0.6.2：旧记录到期日多为自然日口径（如2027-01-31为周日），按交易日历重算供核对。
        # 只做展示与评估参考，不改写已存的 valid_until（历史不可篡改）。
        # v0.6.4：原阈值 >5 天过于宽松，01-13 与 01-14 差 1 天完全不会提示——
        #          正是评审看到的"同一天两个到期日却没有任何标记"。改为 ≥1 天即提示。
        _vuc, _flag = None, None
        try:
            _gen = datetime.date.fromisoformat(str(r.get("generated_at"))[:10])
            # v0.6.7：按记录写入时的日历版本复算，避免补齐节礼日后把旧记录误判为算错
            _vuc = add_trading_days_gold(_gen, int(r.get("horizon") or 30),
                                         version=r.get("calendar_version"))[0].isoformat()
            _stored = r.get("valid_until")
            if _stored:
                _diff = abs((datetime.date.fromisoformat(_vuc)
                             - datetime.date.fromisoformat(_stored)).days)
                if _diff >= 1:
                    _flag = ("历史到期日 %s（旧口径/未记录日历），按当前黄金交易日历应为 %s，差 %d 天；"
                             "原值保留不改写" % (_stored, _vuc, _diff))
        except Exception:
            pass
        out.append({
            "id": r.get("id"),
            "generated_at": r.get("generated_at"),
            "last_refreshed_at": r.get("last_refreshed_at"),
            "refresh_count": r.get("refresh_count", 0),
            "version": _ver,
            "horizon": r.get("horizon"),
            # v0.6.4：记录口径归属，供前端分区展示
            "record_scope": ("新口径（含日历版本/起始日/指纹/事件ID/不可覆盖声明）"
                             if r.get("calendar_version") and r.get("fingerprint")
                             else "历史旧口径（未记录日历/指纹，保留不改写）"),
            "is_legacy_calendar": not bool(r.get("calendar_version")),
            "calendar_start": r.get("calendar_start"),
            "valid_trading_days": r.get("valid_trading_days") or r.get("horizon"),
            # v0.6.4：重复事件版本标记（只标记，不删除）
            "is_duplicate_of": _dup.get(r.get("id")),
            "duplicate_note": ("与 %s 为同一次预测事件（同目标价/概率/方向且间隔≤10分钟），"
                               "标记为重复事件版本，不计入独立样本" % _dup.get(r.get("id"))
                               if _dup.get(r.get("id")) else ""),
            "event_id": r.get("event_id"),
            "immutable": bool(r.get("immutable")),
            "spot": _spot,                               # 生成时现货价（复核方向必需）
            "target": _tgt,
            "target_change_pct": r.get("target_change_pct"),
            "median": r.get("median"),
            "direction": r.get("direction"),
            "direction_basis": _basis,                   # v0.6.2：方向口径披露
            "direction_recalc": _recalc,                 # v0.6.2：按目标价重算的方向
            "direction_mismatch": _mismatch,
            "direction_mismatch_why": ("旧版方向由动力分决定，v0.6.1 起才改为目标价口径；"
                                       "旧记录原样保留不改写" if _mismatch else ""),
            "valid_until_calc": _vuc,                    # v0.6.2：按交易日历重算的到期日
            "maturity_flag": _flag,                      # v0.6.2：旧到期日口径提示
            "calendar_version": r.get("calendar_version") or "旧口径(未记录)",
            "code_version": r.get("code_version") or r.get("version"),
            "params_version": r.get("params_version"),
            "fingerprint": r.get("fingerprint"),
            "probs": r.get("probs"),
            "intervals": r.get("intervals"),             # v0.6.2：50/80/95区间
            "regime": r.get("regime"),
            "market_status": r.get("market_status"),
            "most_likely": (r.get("most_likely") or {}).get("name")
                           if isinstance(r.get("most_likely"), dict) else r.get("most_likely"),
            "revision": {
                "is_revision": bool(rev.get("is_revision")),
                "prev_target": rev.get("prev_target"),
                "target_change": rev.get("target_change"),
                "price_change_pct": rev.get("price_change_pct"),
                "trigger": rev.get("trigger"),
                "trigger_reason": rev.get("trigger_reason"),
                "new_events": rev.get("new_events"),
                "reason": rev.get("reason"),
            },
            "actual_price": r.get("actual_price"),
            "invalidated": bool(r.get("invalidated")),
            # v0.6.1：是否已到期（未到期不计入准确率）
            "matured": r.get("actual_price") is not None,
            "valid_until": r.get("valid_until"),
            "maturity_basis": r.get("maturity_basis"),
            # v0.6.2：数据快照摘要（证明输入未被事后修改）
            "snapshot_digest": {
                "score100": snap.get("score100"),
                "calib_source": snap.get("calib_source"),
                "has_market": bool(snap.get("market")),
                "has_fx": bool(snap.get("fx")),
            },
        })
    return out


def get_matured_results(horizon=30, limit=50, recs=None):
    """v0.6.1：只返回已到期且回填实际价格的预测成绩（正式回测样本）。
    未到期预测绝不进入准确率统计。v0.7.2：支持外部统一历史快照。"""
    _all = recs if recs is not None else load_predictions()
    recs = [r for r in _all
            if r.get("horizon") == horizon and r.get("actual_price") is not None]
    recs = recs[-limit:]
    out = []
    for r in recs:
        out.append({
            "id": r.get("id"), "generated_at": r.get("generated_at"),
            "valid_until": r.get("valid_until"), "filled_at": r.get("filled_at"),
            "spot": r.get("spot"), "target": r.get("target") or r.get("center"),
            "target_change_pct": r.get("target_change_pct"),
            "actual_price": r.get("actual_price"),
            "actual_return_pct": r.get("actual_return_pct"),
            "direction": r.get("direction"),
            "probs": r.get("probs"),
            "intervals": r.get("intervals"),
            "invalidated": bool(r.get("invalidated")),
            "invalid_reason": r.get("invalid_reason"),
            "error_usd": (round(r["actual_price"]-(r.get("target") or r.get("center")),2)
                          if r.get("actual_price") and (r.get("target") or r.get("center")) else None),
        })
    return out


def update_with_actual(spot_now, date_str=None, source=None,
                       now_iso=None, allow_correction=False):
    """用当前真实价格回填所有未回填预测，判断是否突破区间/失效。

    v0.9.20 P1：结果数据（actual_price/actual_return_pct）是预测准确率验证
    的真值基石，建立独立写入审计：来源、精确写入时间、更正次数、append-only 更正历史。
    默认 allow_correction=False 保持"已回填不覆盖"语义；仅显式开启时留痕更正。
    v0.9.21 P1：更正记录保存完整新旧值/新旧来源/新旧时间与 revision，
    更正后当前真值字段也必须同步更新为本次新值。
    """
    ensure()
    # v0.9.23 P1：写入前先补账；账本损坏或链无效则 fail-closed，拒绝继续写入。
    _recon = reconcile_result_truth_ledger()
    if not _recon.get("ok"):
        raise ResultTruthLedgerError("refuse_write: result truth ledger inconsistent: %s"
                                     % (_recon.get("error") or _recon.get("issues")))
    date_str = date_str or datetime.date.today().isoformat()
    now_iso = now_iso or datetime.datetime.now().isoformat(timespec="seconds")
    source = source or "real_price_backfill(unspecified_source)"
    recs = load_predictions()
    # v0.6.4：先把锁定字段摘要记下来，写完再核对，确保回填没有顺手动到预测本体
    before = [_locked_digest(r) for r in recs]   # 按数组下标对齐，兼容重复id的历史记录
    changed = 0
    # v0.9.22 P1：本次写入的结果真值条目，_write_all 成功后再追加独立账本。
    # v0.9.24 P0：记录级 uid 依赖历史序号，enumerate 与 expected 重建口径一致。
    _rt_entries = []
    for _idx, r in enumerate(recs):
        if r.get("actual_price") is not None:
            # v0.9.21 P1：显式更正必须留下完整新旧值、来源、时间与版次。
            if not allow_correction:
                continue
            _new_pct = round((spot_now/r["spot"]-1)*100, 3) if r.get("spot") else 0.0
            _rev = int(r.get("actual_revision") or 0) + 1
            _hist = list(r.get("actual_history") or [])
            _hist.append({
                "action": "correction", "revision": _rev,
                "old_price": r.get("actual_price"), "new_price": spot_now,
                "old_return_pct": r.get("actual_return_pct"), "new_return_pct": _new_pct,
                "old_source": r.get("actual_price_source"), "new_source": source,
                "old_at": r.get("actual_filled_at"), "new_at": now_iso,
                "reason": "explicit allow_correction",
            })
            r["actual_history"] = _hist
            r["actual_revision"] = _rev
            _rt_entries.append({
                "prediction_uid": _rt_prediction_uid(r, _idx),
                "prediction_id": r.get("id") or r.get("snapshot_id"),
                "revision": _rev, "action": "correction",
                "old_price": _hist[-1].get("old_price"),
                "new_price": spot_now,
                "old_return_pct": _hist[-1].get("old_return_pct"),
                "new_return_pct": _new_pct,
                "old_source": _hist[-1].get("old_source"),
                "new_source": source,
                "old_at": _hist[-1].get("old_at"),
                "new_at": now_iso,
                "reason": "explicit allow_correction",
            })
        # 仅回填已过有效期的预测，避免用未来价格污染
        if date_str < r.get("valid_until","9999"):
            continue
        # v0.6.1 验收10：固化原始方向，回填绝不修改 direction/target/probs
        # 旧预测（即使当时判偏空）是模型真实判断，必须原样保留供回测
        r.setdefault("locked_direction", r.get("direction"))
        r.setdefault("locked_target", r.get("target") or r.get("center"))
        r["actual_price"] = spot_now
        r["actual_return_pct"] = round((spot_now/r["spot"]-1)*100, 3) if r.get("spot") else 0.0
        # v0.9.21 P1：更正后必须写新来源/新时间，setdefault 会保留旧值。
        # v0.9.22 P1：更正分支已经记过账本，这里只在首次回填时记 initial。
        _rt_is_initial = not r.get("actual_history")
        if r.get("actual_history") is None:
            r["actual_history"] = []
        if not r.get("actual_history"):
            r["actual_revision"] = 0
            r["actual_history"].append({"action": "initial", "revision": 0,
                                        "price": spot_now,
                                        "return_pct": r["actual_return_pct"],
                                        "source": source, "at": now_iso})
        r["actual_price_source"] = source
        r["actual_filled_at"] = now_iso
        if _rt_is_initial:
            _rt_entries.append({
                "prediction_uid": _rt_prediction_uid(r, _idx),
                "prediction_id": r.get("id") or r.get("snapshot_id"),
                "revision": 0, "action": "initial",
                "old_price": None, "new_price": spot_now,
                "old_return_pct": None, "new_return_pct": r["actual_return_pct"],
                "old_source": None, "new_source": source,
                "old_at": None, "new_at": now_iso,
                "reason": "initial_backfill",
            })
        band = (r.get("intervals",{}).get("p80") if isinstance(r.get("intervals"),dict) else None) \
               or r.get("band") or []
        if band and len(band)==2 and (spot_now>band[1] or spot_now<band[0]):
            r["invalidated"] = True
            r["invalid_reason"] = "实际价格突破预测区间"
        r["filled_at"] = date_str
        changed += 1
    if changed:
        # v0.6.4：_write_all 会逐条比对锁定字段，被改动则中止写入
        _write_all(recs, before)
        # v0.9.22 P1：预测本体写盘成功后，结果真值才记入独立摘要链。
        # v0.9.23 P1：追加失败时记录待补账状态，下次运行由 reconcile 自动补齐。
        try:
            _rt_append(_rt_entries)
        except ResultTruthLedgerError as e:
            # v0.9.24 P1：_rt_append 已把普通 OSError 转为该异常，统一在此留 pending。
            _rt_write_pending({
                "at": now_iso,
                "reason": "rt_append_failed_after_prediction_write",
                "error": str(e)[:200],
                "entries": list(_rt_entries),
            })
            raise
    return changed


def check_old_prediction(spot_now, horizon=30):
    """检查最近一条旧预测相对当前价格是否已失效（供熔断使用）。
    兼容 v0.4(band/center) 与 v0.5(target/intervals) 两种记录。"""
    rec = get_latest(horizon)
    if not rec:
        return None
    # v0.5 用 p80 区间；v0.4 用 band
    band = (rec.get("intervals",{}).get("p80") if isinstance(rec.get("intervals"),dict) else None) \
           or rec.get("band") or []
    center = rec.get("target") or rec.get("center")
    invalid = bool(band and len(band)==2 and (spot_now>band[1] or spot_now<band[0]))
    return {
        "id": rec.get("id"), "generated_at": rec.get("generated_at"),
        "direction": rec.get("direction"), "band": band,
        "center": center, "spot_then": rec.get("spot"),
        "spot_now": spot_now, "invalidated": invalid,
        "change_pct": round((spot_now/rec["spot"]-1)*100, 3) if rec.get("spot") else 0.0,
        "version": rec.get("version","v0.4"),
    }


def status():
    recs = load_predictions()
    print("预测记录数:", len(recs))
    if recs:
        print("最新:", recs[-1].get("generated_at"), recs[-1].get("direction"),
              "区间", recs[-1].get("band"))
        print("已失效:", sum(1 for r in recs if r.get("invalidated")))


if __name__ == "__main__":
    status()
