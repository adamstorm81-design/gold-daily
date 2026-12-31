# -*- coding: utf-8 -*-
"""
v0.9.27 机构预测数据库（独立只读，不进入预测算法）
================================================================
九字段 schema：event_id / institution / forecast_value / consensus_value /
nowcast_value / forecast_time / actual_value / surprise / gold_response。

铁律：
- 同一 (event_id, institution, forecast_time) 只保留一条；重复写入拒绝，不静默覆盖。
- 禁止用公布前最后一次修正预测回头冒充更早日期的预测（按 forecast_time 分层）。
- 区分机构预测 / 市场一致预期(Consensus) / 官方模型 Nowcast / 市场隐含预期。
- 未给出明确值的字段写 null，不臆造；种子数据逐条标注来源与 forecast_time。

v0.9.26 修复（严格限定范围）：
- 修复 1：NFP/CPI 的 event_id 年份 2026 -> 2027（与官方日历一致）。
- 修复 3：build_audit() 改用 _load() 读取真实持久化库，只加载一次，同一份数据
  统一计算 audit / event_counts / dispersion，并标注 db_source。
- 修复 4：新增字段校验器 _validate_rec()，append_forecast 与 audit_db 共用；
  反向测试覆盖九字段全 None / 空 ID / 非法来源 / 非法时间 / 错误类型。
"""
import os
import json
import datetime
import re

BASE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(BASE, "history")
DB_PATH = os.path.join(HIST, "institution_forecast.json")
DB_VERSION = "v0.9.27"

FIELDS = ("event_id", "institution", "forecast_value", "consensus_value",
          "nowcast_value", "forecast_time", "actual_value", "surprise",
          "gold_response")

SOURCE_TYPES = {
    "institution": "机构预测（某家银行/研究机构自己的判断）",
    "consensus": "市场一致预期（多家机构汇总）",
    "nowcast": "官方模型 Nowcast（由现有数据推算，非机构调查）",
    "market_implied": "市场隐含预期（如 Kalshi / Econvitals，非投行正式调查）",
    "survey": "机构调查（如 SIFMA 年度调查，中长期看法）",
}

TRACKED_INSTITUTIONS = [
    "Goldman Sachs", "JPMorgan", "Morgan Stanley", "Bank of America",
    "Citi", "Wells Fargo", "Oxford Economics", "Cleveland Fed",
]

# ===== 种子数据：严格来自用户材料，逐条标注来源与 forecast_time =====
# 未给出明确值的字段写 None，不臆造。年份按官方日历修正为 2027。
SEED = [
    # 12/23 PCE
    {"event_id": "PCE_2026-12-23", "institution": "Market Consensus", "source_type": "consensus",
     "forecast_value": {"pce_mom": 0.1, "core_pce_mom": 0.2, "core_pce_yoy": 3.3},
     "consensus_value": {"pce_mom": 0.1, "core_pce_mom": 0.2, "core_pce_yoy": 3.3},
     "nowcast_value": None, "forecast_time": "2026-12-21", "actual_value": None,
     "surprise": None, "gold_response": None, "source_note": "市场Consensus（材料给出）"},
    {"event_id": "PCE_2026-12-23", "institution": "U.S. Bank", "source_type": "institution",
     "forecast_value": {"pce_mom": 0.1, "core_pce_mom": 0.3, "core_pce_yoy": 3.4,
                        "pce_spend_mom": 0.4},
     "consensus_value": {"pce_mom": 0.1, "core_pce_mom": 0.2, "core_pce_yoy": 3.3,
                         "pce_spend_mom": 0.3},
     "nowcast_value": None, "forecast_time": "2026-12-21", "actual_value": None,
     "surprise": None, "gold_response": None, "source_note": "U.S. Bank（材料给出）"},
    {"event_id": "PCE_2026-12-23", "institution": "Cleveland Fed", "source_type": "nowcast",
     "forecast_value": {"pce_mom": 0.06, "core_pce_mom": 0.25, "core_pce_yoy": 3.36},
     "consensus_value": {"pce_mom": 0.1, "core_pce_mom": 0.2, "core_pce_yoy": 3.3},
     "nowcast_value": {"pce_mom": 0.06, "core_pce_mom": 0.25, "core_pce_yoy": 3.36},
     "forecast_time": "2026-12-21", "actual_value": None, "surprise": None,
     "gold_response": None, "source_note": "Cleveland Fed Nowcast（材料给出）"},
    {"event_id": "PCE_2026-12-23", "institution": "Oxford Economics", "source_type": "institution",
     "forecast_value": {"core_pce_yoy": "偏高（定性）", "pce_mom": None, "core_pce_mom": None},
     "consensus_value": None, "nowcast_value": None, "forecast_time": "2026-12-21",
     "actual_value": None, "surprise": None, "gold_response": None,
     "source_note": "Oxford Economics（材料称核心通胀未明显缓解，未给明确月率）"},
    # 1/8 非农（年份修正 2027）
    {"event_id": "NFP_2027-01-08", "institution": "Continuum Economics", "source_type": "institution",
     "forecast_value": {"nfp": 125000, "unrate": 4.0, "wage_mom": 0.3},
     "consensus_value": None, "nowcast_value": None, "forecast_time": "2026-12-21",
     "actual_value": None, "surprise": None, "gold_response": None,
     "source_note": "Continuum Economics（材料给出）"},
    {"event_id": "NFP_2027-01-08", "institution": "Kalshi", "source_type": "market_implied",
     "forecast_value": {"nfp_low": 75000, "nfp_high": 100000, "unrate": 4.0, "wage_mom": None},
     "consensus_value": None, "nowcast_value": None, "forecast_time": "2026-12-21",
     "actual_value": None, "surprise": None, "gold_response": None,
     "source_note": "Kalshi 市场隐含中位区间（材料给出，非投行正式调查）"},
    {"event_id": "NFP_2027-01-08", "institution": "Econvitals", "source_type": "market_implied",
     "forecast_value": {"nfp": 76000, "unrate": 4.04, "wage_mom": None},
     "consensus_value": None, "nowcast_value": None, "forecast_time": "2026-12-21",
     "actual_value": None, "surprise": None, "gold_response": None,
     "source_note": "Econvitals 市场隐含数据（材料给出，约值）"},
    # 1/13 CPI（年份修正 2027）
    {"event_id": "CPI_2027-01-13", "institution": "Cleveland Fed", "source_type": "nowcast",
     "forecast_value": {"cpi_mom": 0.05, "cpi_yoy": 3.44, "core_cpi_mom": 0.24,
                        "core_cpi_yoy": 2.93},
     "consensus_value": None,
     "nowcast_value": {"cpi_mom": 0.05, "cpi_yoy": 3.44, "core_cpi_mom": 0.24,
                       "core_cpi_yoy": 2.93},
     "forecast_time": "2026-12-16", "actual_value": None, "surprise": None,
     "gold_response": None, "source_note": "Cleveland Fed Nowcast（材料标注截至12/16）"},
    {"event_id": "CPI_2027-01-13", "institution": "Kalshi", "source_type": "market_implied",
     "forecast_value": {"cpi_mom": 0.0, "cpi_yoy": 3.3, "core_cpi_mom": 0.2,
                        "core_cpi_yoy": 2.9},
     "consensus_value": None, "nowcast_value": None, "forecast_time": "2026-12-21",
     "actual_value": None, "surprise": None, "gold_response": None,
     "source_note": "Kalshi 市场隐含中位数（材料给出）"},
    {"event_id": "CPI_2027-01-13", "institution": "Investment Bank Consensus",
     "source_type": "consensus", "forecast_value": None, "consensus_value": None,
     "nowcast_value": None, "forecast_time": "2026-12-21", "actual_value": None,
     "surprise": None, "gold_response": None,
     "source_note": "材料称截至12/21多数投行尚未发布正式12月CPI预测，故为 null（未臆造）"},
    # SIFMA 中长期调查
    {"event_id": "SIFMA_SURVEY_2026", "institution": "SIFMA Survey", "source_type": "survey",
     "forecast_value": {"gdp_2026": 2.5, "gdp_2027": 2.2, "core_pce_2026": 3.2,
                        "core_pce_2027": 2.5, "core_cpi_2026": 2.8, "core_cpi_2027": 2.6},
     "consensus_value": None, "nowcast_value": None, "forecast_time": "2026-12-03",
     "actual_value": None, "surprise": None, "gold_response": None,
     "source_note": "SIFMA 2026年末经济调查（材料给出，40+机构，中长期看法）"},
]


def _default_db():
    return {"version": DB_VERSION,
            "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "fields": list(FIELDS), "source_types": SOURCE_TYPES,
            "tracked_institutions": TRACKED_INSTITUTIONS,
            "records": [dict(x) for x in SEED]}


def _load():
    if not os.path.exists(DB_PATH):
        return _default_db()
    try:
        with open(DB_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception as e:
        raise RuntimeError("institution_db_unreadable: %s" % str(e)[:120])
    if not isinstance(d, dict) or not isinstance(d.get("records"), list):
        raise RuntimeError("institution_db_invalid_structure")
    return d


def _key_of(rec):
    return (rec.get("event_id"), rec.get("institution"), rec.get("forecast_time"))


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TZ_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?([+-]\d{2}:?\d{2}|Z)$")


def _valid_time(v):
    """forecast_time：有效 YYYY-MM-DD 或带时区的 ISO 时间。

    v0.9.27 P2-2：带时区时间改用真实日期时间解析，不再只靠正则——
    拒绝 2026-99-99T99:99+99:99 / 2026-12-22T25:61:99+99:99 这类非法时间。
    """
    if not isinstance(v, str) or not v.strip():
        return False
    if _DATE_RE.match(v):
        try:
            datetime.date.fromisoformat(v)
            return True
        except ValueError:
            return False
    if _TZ_RE.match(v):
        try:
            s = v.strip().replace("Z", "+00:00")
            dt = datetime.datetime.fromisoformat(s)
            return dt.tzinfo is not None
        except ValueError:
            return False
    return False


def _value_ok(v):
    """预测值字段：必须是 dict 或明确 None。"""
    return v is None or isinstance(v, dict)


def _validate_rec(rec):
    """v0.9.26 P2：字段校验器。返回问题列表（空表示合法）。"""
    issues = []
    if not isinstance(rec, dict):
        return ["record_not_dict"]
    miss = [f for f in FIELDS if f not in rec]
    if miss:
        return ["missing_fields:%s" % ",".join(miss)]
    # 关键标识字段必须非空字符串
    for k in ("event_id", "institution", "forecast_time"):
        if not isinstance(rec.get(k), str) or not rec.get(k).strip():
            issues.append("empty_or_invalid_%s" % k)
    # 预测值必须是约定结构
    for k in ("forecast_value", "consensus_value", "nowcast_value"):
        if not _value_ok(rec.get(k)):
            issues.append("bad_type_%s" % k)
    # actual_value / gold_response：dict 或 None；surprise：数值或 None
    for k in ("actual_value", "gold_response"):
        if not _value_ok(rec.get(k)):
            issues.append("bad_type_%s" % k)
    sv = rec.get("surprise")
    # v0.9.27 P2-3：bool 是 int 子类，必须显式排除，surprise=True 不得通过
    if sv is not None and (isinstance(sv, bool) or not isinstance(sv, (int, float))):
        issues.append("bad_type_surprise")
    # 来源类型必须属于五种合法来源
    if rec.get("source_type") not in SOURCE_TYPES:
        issues.append("invalid_source_type")
    # forecast_time 必须是有效日期或带时区时间
    if isinstance(rec.get("forecast_time"), str) and not _valid_time(rec["forecast_time"]):
        issues.append("invalid_forecast_time")
    # 九字段全 None（关键字段为空）必须拒绝——已由上面 key 字段覆盖，这里显式标注
    if all(rec.get(f) is None for f in FIELDS):
        issues.append("all_fields_none")
    return issues


def append_forecast(rec):
    """追加一条预测；同一 (event_id, institution, forecast_time) 拒绝覆盖。"""
    if not isinstance(rec, dict):
        return {"ok": False, "error": "record_not_dict"}
    issues = _validate_rec(rec)
    if issues:
        return {"ok": False, "error": "invalid_fields", "issues": issues}
    d = _load()
    k = _key_of(rec)
    for old in d["records"]:
        if _key_of(old) == k:
            return {"ok": False, "error": "duplicate_version_rejected",
                    "key": [k[0], k[1], k[2]]}
    d["records"].append(dict(rec))
    d["generated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(DB_PATH, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=2)
    return {"ok": True, "appended": 1, "total": len(d["records"])}


def query(event_id=None, institution=None, db=None):
    """按 event_id / institution 查询（两者可组合）。db 可选，避免重复 IO。"""
    d = db if db is not None else _load()
    out = []
    for r in d["records"]:
        if event_id and r.get("event_id") != event_id:
            continue
        if institution and r.get("institution") != institution:
            continue
        out.append(dict(r))
    return out


def dispersion(event_id, db=None):
    """机构预测分歧度：列出机构预测与 consensus 的逐字段差异（不臆造缺值）。"""
    rows = query(event_id=event_id, db=db)
    consensus = None
    for r in rows:
        if r.get("source_type") == "consensus" and r.get("consensus_value"):
            consensus = r.get("consensus_value")
            break
    out = []
    for r in rows:
        if r.get("source_type") not in ("institution", "nowcast", "market_implied"):
            continue
        fv = r.get("forecast_value") or {}
        diffs = {}
        if consensus:
            for k, v in fv.items():
                c = consensus.get(k)
                if isinstance(v, (int, float)) and isinstance(c, (int, float)):
                    diffs[k] = round(float(v) - float(c), 6)
        out.append({"institution": r.get("institution"),
                    "source_type": r.get("source_type"),
                    "forecast_time": r.get("forecast_time"),
                    "diffs_vs_consensus": diffs or None})
    return {"event_id": event_id, "consensus": consensus, "rows": out}


def audit_db(db=None):
    """自检：schema 完整、版本不可覆盖、种子不臆造、来源分层、字段合法。"""
    d = db or _default_db()
    issues = []
    recs = d.get("records") or []
    for i, r in enumerate(recs):
        vi = _validate_rec(r)
        if vi:
            issues.append("record_%d_invalid:%s" % (i, ",".join(vi)))
    keys = [_key_of(r) for r in recs]
    if len(keys) != len(set(keys)):
        issues.append("duplicate_version_in_db")
    types = set(r.get("source_type") for r in recs)
    for need in ("institution", "consensus", "nowcast", "market_implied", "survey"):
        if need not in types:
            issues.append("source_type_missing_%s" % need)
    # CPI 投行 consensus 必须为 null（材料明确未形成）
    cpi_ib = [r for r in recs if r.get("event_id") == "CPI_2027-01-13"
              and r.get("institution") == "Investment Bank Consensus"]
    if not cpi_ib or cpi_ib[0].get("forecast_value") is not None:
        issues.append("cpi_consensus_fabricated")
    return {"ok": not issues, "issues": issues, "records": len(recs),
            "events": len(set(r.get("event_id") for r in recs)),
            "version": DB_VERSION}


def build_audit():
    """线上/验收共用的只读审计快照：只加载一次真实库，同一份数据统一计算，不改库。"""
    d = _load()
    db_source = "persisted" if os.path.exists(DB_PATH) else "seed"
    recs = d.get("records") or []
    eids = sorted(set(r["event_id"] for r in recs))
    event_counts = {eid: sum(1 for r in recs if r.get("event_id") == eid) for eid in eids}
    return {"db_audit": audit_db(d),
            "db_source": db_source,
            "event_counts": event_counts,
            "dispersion_pce": dispersion("PCE_2026-12-23", db=d),
            "dispersion_cpi": dispersion("CPI_2027-01-13", db=d),
            "algorithm_untouched": True,
            "version": DB_VERSION}


def self_test_cases():
    """v0.9.26 机构库校验/审计自检用例（供 self_test 汇总）。"""
    import tempfile as _TF
    import shutil as _SH
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok), "expected": expected, "actual": actual})

    def _base_rec():
        r = {k: None for k in FIELDS}
        r.update({"event_id": "E", "institution": "I", "forecast_time": "2026-12-21",
                  "source_type": "institution", "forecast_value": {"x": 1}})
        return r

    # 字段校验反向测试
    valid = _base_rec()
    add("合法记录通过校验", _validate_rec(valid) == [], [], _validate_rec(valid))
    all_none = {k: None for k in FIELDS}
    add("九字段全None拒绝", "all_fields_none" in _validate_rec(all_none)
        or any("empty_or_invalid" in x for x in _validate_rec(all_none)),
        "rejected", _validate_rec(all_none))
    r = _base_rec(); r["event_id"] = ""
    add("空event_id拒绝", "empty_or_invalid_event_id" in _validate_rec(r), "rejected", _validate_rec(r))
    r = _base_rec(); r["source_type"] = "rumor"
    add("非法source_type拒绝", "invalid_source_type" in _validate_rec(r), "rejected", _validate_rec(r))
    r = _base_rec(); r["forecast_time"] = "not-a-date"
    add("非法forecast_time拒绝", "invalid_forecast_time" in _validate_rec(r), "rejected", _validate_rec(r))
    r = _base_rec(); r["forecast_value"] = "0.2"
    add("预测值类型错误拒绝", "bad_type_forecast_value" in _validate_rec(r), "rejected", _validate_rec(r))
    # v0.9.27 P2-2：非法日期时间解析（正则会通过，真实解析必须拒绝）
    for _bad_t in ("2026-99-99T99:99+99:99", "2026-12-22T25:61:99+99:99"):
        add("非法时间拒绝_" + _bad_t, _valid_time(_bad_t) is False, False, _valid_time(_bad_t))
    add("合法带时区时间通过", _valid_time("2026-12-22T10:30:00+08:00") is True, True,
        _valid_time("2026-12-22T10:30:00+08:00"))
    # v0.9.27 P2-3：bool 不是合法 surprise 值
    r = _base_rec(); r["surprise"] = True
    add("surprise布尔值拒绝", "bad_type_surprise" in _validate_rec(r), "rejected", _validate_rec(r))

    # 追加 + 重复拒绝 + 审计读取真实持久化库（临时目录，改全局 DB_PATH 后恢复）
    d = _TF.mkdtemp(prefix="v0926_inst_")
    try:
        global DB_PATH
        _orig = DB_PATH
        DB_PATH = os.path.join(d, "inst.json")
        try:
            a1 = append_forecast(valid)
            a2 = append_forecast(valid)
            add("合法记录可追加且重复被拒",
                a1.get("ok") is True and a2.get("ok") is False
                and a2.get("error") == "duplicate_version_rejected",
                "first ok, duplicate rejected", {"first": a1.get("ok"), "second": a2.get("error")})
            # 审计读取真实持久化库：写入一条 marker，build_audit 必须看到
            marker = _base_rec(); marker["event_id"] = "PERSIST_MARKER"; marker["institution"] = "M"
            append_forecast(marker)
            au = build_audit()
            add("审计读取真实持久化库",
                au.get("db_source") == "persisted"
                and au.get("event_counts", {}).get("PERSIST_MARKER") == 1,
                {"db_source": "persisted", "PERSIST_MARKER": 1},
                {"db_source": au.get("db_source"),
                 "PERSIST_MARKER": au.get("event_counts", {}).get("PERSIST_MARKER")})
        finally:
            DB_PATH = _orig
    finally:
        _SH.rmtree(d, ignore_errors=True)
    return cases
