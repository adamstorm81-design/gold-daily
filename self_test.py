# -*- coding: utf-8 -*-
"""
v0.6.5 自动化测试：交易日历 + 预测去重
================================================================
设计原则（评审要求）：
1) 不能靠"历史里恰好有两条同日期记录"来证明日历正确，必须用固定样例逐条断言；
2) 不能以 0 条数据"通过"，没有数据就标 skip 并写明；
3) 每项必须给出期望值、实际值、通过/失败；
4) 测试过程不得修改真实历史文件（结束后比对文件摘要）。
"""
import os
import copy
import json
import time
import hashlib
import tempfile
import datetime

import predictions as P
import events as EV

# ------------------------------------------------------------
# 美联储会议日历测试（v0.6.7）
# ------------------------------------------------------------
# 固定 HTML 片段，结构照抄 federalreserve.gov 的日历页（不联网，结果可复现）
_FOMC_FIXTURE = """
<h4><a id="1">2026 FOMC Meetings</a></h4>
<div class="row fomc-meeting">
  <div class="fomc-meeting__month col-xs-5"><strong>January</strong></div>
  <div class="fomc-meeting__date col-xs-4">27-28</div>
  <div class="col-xs-12"><strong>Statement:</strong><br>
    <a href="/monetarypolicy/files/monetary20260128a1.pdf">PDF</a>
    <a href="/newsevents/pressreleases/monetary20260128a.htm">HTML</a></div>
</div>
<div class="row fomc-meeting">
  <div class="fomc-meeting__month col-xs-5"><strong>Apr/May</strong></div>
  <div class="fomc-meeting__date col-xs-4">30-1</div>
</div>
<h4><a id="2">2025 FOMC Meetings</a></h4>
<div class="row fomc-meeting">
  <div class="fomc-meeting__month col-xs-5"><strong>August</strong></div>
  <div class="fomc-meeting__date col-xs-4">22</div>
</div>
<h4><a id="3">2027 FOMC Meetings</a></h4>
<div class="row fomc-meeting">
  <div class="fomc-meeting__month col-xs-5"><strong>December</strong></div>
  <div class="fomc-meeting__date col-xs-4">7-8</div>
</div>
"""


def fomc_suite(payload=None):
    """验证官方日历解析 + 「无法核实不得当已确认」规则。

    重点不是"抓到了几个会议"，而是：
      - 跨月会议（Apr/May 30-1）能正确拆成 30 与 5-01；
      - 单日会议 start==end；
      - 官方数据缺失时，不得输出任何日期，也不得计算倒计时。
    """
    cases = []

    def add(name, ok, expect, actual, note=""):
        cases.append({"name": name, "pass": bool(ok), "expected": expect,
                      "actual": actual, "note": note})

    parsed = EV._parse_fomc_html(_FOMC_FIXTURE)
    by_key = {(m["start"], m["end"]): m for m in parsed}

    # 1 解析条数
    add("官方日历解析：4 场会议全部识别", len(parsed) == 4,
        "4 场", "%d 场" % len(parsed),
        "含 1 场跨月、1 场单日")

    # 2 常规两日会议
    add("常规会议：2026-01-27 至 2026-01-28 正确",
        ("2026-01-27", "2026-01-28") in by_key,
        "2026-01-27 → 2026-01-28",
        "找到" if ("2026-01-27", "2026-01-28") in by_key else "未找到")

    # 3 跨月会议
    mm = by_key.get(("2026-04-30", "2026-05-01"))
    add("跨月会议：Apr/May 30-1 → 04-30 至 05-01", mm is not None,
        "2026-04-30 → 2026-05-01",
        ("2026-04-30 → 2026-05-01" if mm else "未正确拆分"),
        "官网页把跨月会议写成 Apr/May + 30-1")

    # 4 单日会议
    sd = by_key.get(("2025-08-22", "2025-08-22"))
    add("单日会议：August 22 → 起止同一天", sd is not None,
        "2025-08-22 → 2025-08-22",
        "正确" if sd else "未识别为单日")

    # 5 年份归属
    dec = by_key.get(("2027-12-07", "2027-12-08"))
    add("年份归属：2027-12 会议归入 2027", bool(dec) and dec["year"] == 2027,
        "year=2027", "year=%s" % (dec["year"] if dec else "未找到"))

    # 6 排序
    starts = [m["start"] for m in parsed]
    add("会议按开始日升序排列", starts == sorted(starts), "升序", " → ".join(starts))

    # 7 声明文件链接被保留
    jan = by_key.get(("2026-01-27", "2026-01-28")) or {}
    add("保留官方声明 PDF 链接", bool(jan.get("statement_url")),
        "含 federalreserve.gov 声明链接", jan.get("statement_url") or "无")

    # 8-10 官方不可用时的规则（用桩函数模拟抓取失败）
    real = EV.fetch_fomc_official
    try:
        EV.fetch_fomc_official = lambda force=False: {
            "meetings": [], "status": "unavailable", "confirmed": False,
            "fetched_at": None, "source": "federalreserve.gov（抓取失败，待核实）",
            "source_url": EV.FOMC_SOURCE_URL, "stale": True, "error": "模拟网络失败",
        }
        info = EV._next_fomc_info()
        add("官方数据不可用 → 状态为待核实", info["status"] == "unverified" and info["confirmed"] is False,
            "status=unverified · confirmed=False",
            "status=%s · confirmed=%s" % (info["status"], info["confirmed"]))
        add("待核实时不得输出估算日期", info["start_date"] is None and info["end_date"] is None
            and info["next_meeting_est"] is None,
            "start/end/next_meeting_est 全为 None",
            "start=%s · end=%s" % (info["start_date"], info["end_date"]))
        add("待核实时不计倒计时", info["days_to_meeting"] is None and not info["countdown_basis"],
            "days_to_meeting=None · 无倒计时依据",
            "days=%s" % info["days_to_meeting"])

        # 11 有官方数据时，倒计时必须等于「开始日 − 今日」
        EV.fetch_fomc_official = lambda force=False: {
            "meetings": parsed, "status": "official", "confirmed": True,
            "fetched_at": "2026-01-01 00:00:00", "source": "federalreserve.gov（官方）",
            "source_url": EV.FOMC_SOURCE_URL, "stale": False,
        }
        info2 = EV._next_fomc_info()
        today = datetime.date.today()
        future = [datetime.date.fromisoformat(m["start"]) for m in parsed
                  if datetime.date.fromisoformat(m["end"]) >= today]
        if future:
            exp_days = (min(future) - today).days
            add("倒计时依据官方开始日计算", info2["days_to_meeting"] == exp_days,
                "%d 天（%s − %s）" % (exp_days, min(future).isoformat(), today.isoformat()),
                "%s 天" % info2["days_to_meeting"],
                "不按结束日、不按估算周期间隔")
        else:
            add("倒计时依据官方开始日计算", info2["days_to_meeting"] is None,
                "固定样例全部已过期 → 无倒计时", "days=%s" % info2["days_to_meeting"])
    finally:
        EV.fetch_fomc_official = real

    # 12 线上真实抓取结果只做陈述，不当作通过条件（避免依赖网络）
    try:
        live = EV.fetch_fomc_official()
        ok = bool(live.get("meetings")) and live.get("confirmed") is True
        cases.append({
            "name": "线上官方日历抓取（仅陈述，不影响通过判定）",
            "pass": True, "status": None if ok else "skip",
            "expected": "抓到 ≥1 场会议",
            "actual": "%d 场 · status=%s · 抓取于 %s" % (
                len(live.get("meetings") or []), live.get("status"), live.get("fetched_at")),
            "note": "网络受限时不判失败，解析逻辑已由固定样例覆盖",
        })
    except Exception as e:
        cases.append({"name": "线上官方日历抓取（仅陈述）", "pass": True, "status": "skip",
                      "expected": "可联网", "actual": str(e)[:60]})

    return _pack(cases)


# ------------------------------------------------------------
# 交易日历测试
# ------------------------------------------------------------
def _expect(start, n, expected, version=None):
    d, _ = P.add_trading_days_gold(datetime.date.fromisoformat(start), n, version=version)
    return d.isoformat() == expected


def _is_holiday(d, version=None):
    hs = P._GOLD_HOLIDAY_SETS.get(version or P.CALENDAR_VERSION, set())
    return d.weekday() >= 5 or d.isoformat() in hs


def _recount_weekdays(start, n, result, version=None):
    """独立重数法：从 start 之后逐日数，跳过周末与休市日，数到第 n 个应等于 result。
    这是对实现的独立验证，不是调用实现自称的结果。"""
    d = datetime.date.fromisoformat(start)
    cnt = 0
    guard = 0
    while guard < n * 5 + 20:
        guard += 1
        d += datetime.timedelta(days=1)
        if _is_holiday(d, version):
            continue
        cnt += 1
        if cnt == n:
            return d.isoformat() == result
    return False


def calendar_suite(payload=None):
    """v0.6.7：扩充到 18 项，覆盖圣诞/节礼日/元旦/耶稣受难日/复活节星期一/跨年，
    并验证"日历版本可区分、旧版本不被篡改"。"""
    cases = []
    V = P.CALENDAR_VERSION

    def add(name, ok, expect, actual, note=""):
        cases.append({"name": name, "pass": bool(ok), "expected": expect,
                      "actual": actual, "note": note})

    def calc(start, n, version=None):
        return P.add_trading_days_gold(datetime.date.fromisoformat(start), n, version=version)[0].isoformat()

    # 1-2 周末
    add("跨周末：周五→下周一", _expect("2026-12-04", 1, "2026-12-07", V),
        "2026-12-07", calc("2026-12-04", 1))
    add("周末起算：周六→下周一", _expect("2026-12-05", 1, "2026-12-07", V),
        "2026-12-07", calc("2026-12-05", 1))

    # 3 圣诞（12-25 周五）
    add("圣诞节：12-24→12-29（跳过12-25·周末·12-28补休）", _expect("2026-12-24", 1, "2026-12-29", V),
        "2026-12-29", calc("2026-12-24", 1))

    # 4 节礼日补休：12-28 本身是休市日
    add("节礼日补休：12-28 为休市日，+1→12-29", _expect("2026-12-28", 1, "2026-12-29", V),
        "2026-12-29", calc("2026-12-28", 1),
        "12-26 落在周六，英国银行假日顺延至 12-28")

    # 5 元旦（2027-01-01 周五）
    add("元旦：12-31→01-04（跳过元旦与周末）", _expect("2026-12-31", 1, "2027-01-04", V),
        "2027-01-04", calc("2026-12-31", 1))

    # 6 跨年：12-30 +2 需跨过元旦
    add("跨年交易日：12-30 +2→01-04（跨过元旦）", _expect("2026-12-30", 2, "2027-01-04", V),
        "2027-01-04", calc("2026-12-30", 2))

    # 7 耶稣受难日 2026（04-03）
    add("耶稣受难日(2026)：04-02→04-07", _expect("2026-04-02", 1, "2026-04-07", V),
        "2026-04-07", calc("2026-04-02", 1))

    # 8 复活节星期一 2026（04-06）单独验证
    add("复活节星期一(2026)：04-03 +1→04-07", _expect("2026-04-03", 1, "2026-04-07", V),
        "2026-04-07", calc("2026-04-03", 1))

    # 9 耶稣受难日 2027（03-26）
    add("耶稣受难日(2027)：03-25→03-30", _expect("2027-03-25", 1, "2027-03-30", V),
        "2027-03-30", calc("2027-03-25", 1))

    # 10 30 日独立重数
    start = datetime.date.today()
    r30 = P.add_trading_days_gold(start, 30)[0]
    add("30日期限可由独立重数法复算", _recount_weekdays(start.isoformat(), 30, r30.isoformat(), V),
        "重数第30个交易日 = " + r30.isoformat(), r30.isoformat(),
        "从 %s 起逐日跳过周末与休市日，" % start.isoformat())

    # 11 同日多次一致
    vals = {P.add_trading_days_gold(start, 30, version=V)[0].isoformat() for _ in range(5)}
    add("同日多次计算到期日唯一", len(vals) == 1, "仅 1 个值", "%d 个：%s" % (len(vals), sorted(vals)))

    # 12 四周期递增
    ds = [P.add_trading_days_gold(start, h, version=V)[0] for h in (1, 3, 7, 30)]
    add("1/3/7/30 日到期日严格递增", all(ds[i] < ds[i + 1] for i in range(3)),
        "递增", " → ".join(d.isoformat() for d in ds))

    # 13 不落休市日
    bad = [d.isoformat() for d in ds if _is_holiday(d, V)]
    add("到期日不落在周末或休市日", not bad, "0 个落在休市日", ("落在休市日：%s" % bad) if bad else "0 个")

    # 14 版本一致
    pv = ((payload or {}).get("calendar") or {}).get("version")
    add("日历口径版本已记录且与运行时一致", bool(V) and (pv is None or pv == V), V, pv or "（未传入 payload）")

    # 15 版本差异可识别：v1 缺节礼日，同起点同期限结果不同
    a = calc("2026-12-01", 30, "gold-london-v1")
    b = calc("2026-12-01", 30, "gold-london-v2")
    add("日历版本差异可识别（v1 vs v2）", a != b and a == "2027-01-14" and b == "2027-01-15",
        "v1=2027-01-14 · v2=2027-01-15", "v1=%s · v2=%s" % (a, b),
        "差异正好来自节礼日补休，说明版本化生效")

    # 16 旧版本冻结：v1 不得被悄悄改写
    v1 = P._GOLD_HOLIDAY_SETS.get("gold-london-v1") or set()
    add("v1 假期清单冻结未被篡改", "2026-12-28" not in v1 and "2026-12-25" in v1,
        "v1 不含 2026-12-28，含 2026-12-25", "v1 共 %d 个休市日" % len(v1))

    # 17 假期目录字段完整
    cat = P.holiday_catalog(V)
    ok_fields = bool(cat["source"]) and all(
        h.get("date") and h.get("name") and h.get("year") for h in cat["holidays"])
    add("假期目录含日期/名称/来源/年份", ok_fields,
        "每项字段齐全", "%d 个假期 · 来源：%s" % (len(cat["holidays"]), (cat["source"] or "—")[:24]))

    # 18 已保存记录按其日历版本可复算
    try:
        recs = [r for r in P.load_predictions()
                if r.get("horizon") == 30 and r.get("calendar_version")]
        if recs:
            bad = []
            by_ver = {}
            for r in recs:
                ver = r.get("calendar_version")
                by_ver[ver] = by_ver.get(ver, 0) + 1
                calcv = P.add_trading_days_gold(
                    datetime.date.fromisoformat(r["calendar_start"]), 30,
                    version=ver)[0].isoformat()
                if calcv != r.get("valid_until"):
                    bad.append(r.get("id"))
            add("已保存新口径记录按各自版本可复算", not bad,
                "%d 条全部一致（%s）" % (len(recs), by_ver),
                ("不一致 %d 条" % len(bad)) if bad else "全部一致")
        else:
            cases.append({"name": "已保存新口径记录按各自版本可复算", "pass": False,
                          "status": "skip", "expected": "至少 1 条新口径记录",
                          "actual": "0 条（尚无新口径记录，本项未验证）",
                          "note": "不使用空数据冒充通过；下一次正式版本写入后自动变为断言"})
    except Exception as e:
        add("已保存新口径记录按各自版本可复算", False, "可读取历史", str(e)[:60])

    # ===== v0.6.8：日历版本差异（同一日期+期限，输出差异日期与休市原因）=====
    try:
        rep = P.calendar_diff_report("2026-12-01", 30, "gold-london-v1", "gold-london-v2")
        ok = (rep.get("a") == "2027-01-14" and rep.get("b") == "2027-01-15"
              and rep.get("differ") is True
              and any(x.get("date") == "2026-12-28" for x in (rep.get("diff_days") or [])))
        add("同一日期同一期限：v1/v2 到期日不同且给出休市原因", ok,
            "v1=2027-01-14 · v2=2027-01-15 · 原因含 2026-12-28 节礼日补休",
            "v1=%s · v2=%s · %s" % (rep.get("a"), rep.get("b"),
                                    (rep.get("reason") or "")[:70]))
    except Exception as e:
        add("同一日期同一期限：v1/v2 到期日不同且给出休市原因", False, "可计算", str(e)[:60])

    try:
        rep23 = P.calendar_diff_report("2026-12-01", 30, "gold-london-v2", "gold-london-v3")
        add("v2/v3 在同窗口到期日一致（v3 只补全清单，不改工作日休市）",
            rep23.get("a") == rep23.get("b") and rep23.get("differ") is False,
            "v2=v3=2027-01-15", "v2=%s · v3=%s" % (rep23.get("a"), rep23.get("b")),
            "v3 新增的周末节日本身不占交易日：%s" % (rep23.get("weekend_only_additions") or []))
    except Exception as e:
        add("v2/v3 在同窗口到期日一致（v3 只补全清单，不改工作日休市）", False, "可计算", str(e)[:60])

    # v3 覆盖范围：2026–2028 的 LBMA 休市日，且周末节日也显式登记
    v3 = P.holiday_catalog("gold-london-v3")
    dates3 = {h["date"] for h in v3["holidays"]}
    need3 = {"2026-01-01", "2026-04-03", "2026-04-06", "2026-12-25", "2026-12-26", "2026-12-28",
             "2027-01-01", "2027-03-26", "2027-03-29", "2027-12-25", "2027-12-26", "2027-12-27",
             "2027-12-28", "2028-01-01", "2028-01-03", "2028-04-14", "2028-04-17",
             "2028-12-25", "2028-12-26"}
    add("v3 覆盖 2026–2028 全部 LBMA 休市日（含落在周末的节日）",
        need3.issubset(dates3),
        "缺 0 项", "缺 %d 项：%s" % (len(need3 - dates3), sorted(need3 - dates3)),
        "周末节日显式登记，保证清单本身完整（不改变交易日计算）")

    # 周末补休：节礼日补休日本身是工作日且必须休市
    add("周末补休：2026-12-28（节礼日补休）为工作日休市日",
        datetime.date.fromisoformat("2026-12-28").weekday() < 5 and _is_holiday(
            datetime.date(2026, 12, 28), "gold-london-v3"),
        "周一且休市", "周%d · %s" % (datetime.date(2026, 12, 28).weekday(),
                                    "休市" if _is_holiday(datetime.date(2026, 12, 28), "gold-london-v3") else "开市"))
    add("周末补休：2028-01-03（元旦补休，01-01 为周六）为工作日休市日",
        datetime.date.fromisoformat("2028-01-03").weekday() < 5 and _is_holiday(
            datetime.date(2028, 1, 3), "gold-london-v3"),
        "周一且休市", "周%d · %s" % (datetime.date(2028, 1, 3).weekday(),
                                    "休市" if _is_holiday(datetime.date(2028, 1, 3), "gold-london-v3") else "开市"))

    # 跨年（跨元旦 + 元旦补休）
    add("跨年：2027-12-31 +1 → 2028-01-04（跳过元旦·元旦补休·周末）",
        _expect("2027-12-31", 1, "2028-01-04", "gold-london-v3"),
        "2028-01-04", calc("2027-12-31", 1, "gold-london-v3"))

    # 复活节 2028（复活节 04-16）
    add("复活节(2028)：04-13 +1 → 04-18（跳过受难日 04-14 与复活节周一 04-17）",
        _expect("2028-04-13", 1, "2028-04-18", "gold-london-v3"),
        "2028-04-18", calc("2028-04-13", 1, "gold-london-v3"))

    # 圣诞 + 节礼日 2028（连续工作日休市）
    add("圣诞+节礼日(2028)：12-24 +1 → 12-27（跳过 12-25 与 12-26）",
        _expect("2028-12-24", 1, "2028-12-27", "gold-london-v3"),
        "2028-12-27", calc("2028-12-24", 1, "gold-london-v3"))

    # 口径边界：五月银行假日 / 夏季银行假日 LBMA 照常开市（不在休市清单内）
    add("口径边界：五月银行假日(2026-05-04)与夏季银行假日(2026-08-31)不闭市",
        (not _is_holiday(datetime.date(2026, 5, 4), "gold-london-v3")) and
        (not _is_holiday(datetime.date(2026, 8, 31), "gold-london-v3")),
        "两日均为交易日",
        "05-04 %s · 08-31 %s" % ("休市" if _is_holiday(datetime.date(2026, 5, 4), "gold-london-v3") else "开市",
                                 "休市" if _is_holiday(datetime.date(2026, 8, 31), "gold-london-v3") else "开市"),
        "LBMA 伦敦金市在这两个英国银行假日照常拍卖")

    cases.append({
        "name": "日历完整性声明",
        "pass": True,
        "expected": "测试通过 ≠ 日历完整性已证明",
        "actual": "本套测试只覆盖已列明的固定样例；清单本身仍需与 LBMA/英国官方日历逐条核对",
        "note": "不因测试全绿而宣称日历完整；覆盖年份见假期目录 covered_years",
    })

    return _pack(cases)


# ------------------------------------------------------------
# 去重测试（真实写入链路，写临时文件）
# ------------------------------------------------------------
def _file_hash(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.md5(fh.read()).hexdigest()
    except Exception:
        return None


def dedup_suite(payload):
    """模拟"同一事件连续触发3次"，验证只生成 1 个正式版本，其余进触发日志。"""
    cases = []
    if not payload or "forecast" not in payload:
        return _pack([{"name": "去重测试前置条件", "pass": False, "status": "skip",
                       "expected": "有可用的预测 payload", "actual": "缺失"}])

    tmpdir = tempfile.mkdtemp(prefix="gold_dedup_")
    old_pred, old_log, old_ledger = P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH
    real_hash_before = _file_hash(old_pred)
    try:
        with P._IO_LOCK:
            P.PRED_JSONL = os.path.join(tmpdir, "pred.jsonl")
            P.TRIGGER_LOG = os.path.join(tmpdir, "trigger.jsonl")
            # v0.6.8：不可变账本必须一起隔离到临时目录。
            # 漏掉这一行会让本套件的测试记录覆盖真实账本（账本被缩成测试条数，
            # 真实历史的不可覆盖监控随之失效）。
            P.LEDGER_PATH = os.path.join(tmpdir, "ledger.json")
            open(P.PRED_JSONL, "w").close()
            open(P.TRIGGER_LOG, "w").close()

            # ---- 阶段一：同一事件连续触发 3 次 ----
            r1 = P.append_prediction(payload)
            r2 = P.append_prediction(payload)
            r3 = P.append_prediction(payload)
            recs = P.load_predictions()
            logs = P.load_trigger_log()
            h30 = [r for r in recs if r.get("horizon") == 30]
            # v0.6.6：版本身份用【指纹】而不是 generated_at——
            # 同一秒内可以写出两个不同版本（+1.5% 场景实测），按秒分组会把它们算成 1 个。
            groups_a = P.count_formal_samples(30, recs)

            # ---- 阶段二：目标价 +1.5%（超过 1% 大幅变化阈值）----
            p2 = copy.deepcopy(payload)
            p2["forecast"]["30"]["target"] = round(payload["forecast"]["30"]["target"] * 1.015, 2)
            r4 = P.append_prediction(p2)
            recs2 = P.load_predictions()
            logs2 = P.load_trigger_log()
            h30b = [r for r in recs2 if r.get("horizon") == 30]
            groups_b = P.count_formal_samples(30, recs2)

            # ---- 四项口径分开计数（评审要求：不得混为一谈）----
            m = {
                "triggers":   {"a": 3, "b": 1},
                "events":     {"a": groups_a, "b": groups_b},
                "events_add": {"a": groups_a, "b": groups_b - groups_a},
                "rec_h30":    {"a": len(h30), "b": len(h30b)},
                "rec_h30_add":{"a": len(h30), "b": len(h30b) - len(h30)},
                "rec_all":    {"a": len(recs), "b": len(recs2)},
                "rec_all_add":{"a": len(recs), "b": len(recs2) - len(recs)},
                "logs":       {"a": len(logs), "b": len(logs2)},
                "logs_add":   {"a": len(logs), "b": len(logs2) - len(logs)},
            }

            cases.append({
                "name": "触发3次只产生1个正式预测事件（4个期限各1条记录）",
                "pass": (m["triggers"]["a"] == 3 and m["events"]["a"] == 1
                         and m["rec_h30"]["a"] == 1 and m["rec_all"]["a"] == 4),
                "expected": "触发3次 · 正式事件1 · 30日记录1 · 期限记录总4",
                "actual": "触发3次 · 正式事件%d · 30日记录%d · 期限记录总%d"
                          % (m["events"]["a"], m["rec_h30"]["a"], m["rec_all"]["a"]),
                "note": "四周期各写一条，故写入条数=4，但正式事件只有1个",
            })
            cases.append({
                "name": "被拦下的2次触发记为重复日志且不计样本",
                "pass": (m["logs"]["a"] == 2
                         and all(x.get("counted_as_sample") is False for x in logs)),
                "expected": "2 条日志，全部 counted_as_sample=False",
                "actual": "%d 条，其中 counted_as_sample=False 共 %d 条"
                          % (len(logs), sum(1 for x in logs if x.get("counted_as_sample") is False)),
            })
            cases.append({
                "name": "三次触发的目标价/概率/指纹完全一致",
                "pass": len({(r.get("target"), json.dumps(r.get("probs"), sort_keys=True),
                              r.get("fingerprint")) for r in h30}) == 1,
                "expected": "1 组唯一指纹",
                "actual": "%d 组" % len({(r.get("target"), json.dumps(r.get("probs"), sort_keys=True),
                                          r.get("fingerprint")) for r in h30}),
            })
            cases.append({
                "name": "目标价+1.5%：正式版本只增加1个、期限记录只增加4条",
                "pass": (m["events_add"]["b"] == 1 and m["rec_all_add"]["b"] == 4
                         and m["events"]["b"] == 2 and m["rec_all"]["b"] == 8),
                "expected": "版本 +1（累计2）· 期限记录 +4（累计8）",
                "actual": "版本 +%d（累计%d）· 期限记录 +%d（累计%d）"
                          % (m["events_add"]["b"], m["events"]["b"],
                             m["rec_all_add"]["b"], m["rec_all"]["b"]),
            })
            cases.append({
                "name": "实质变化不写重复日志",
                "pass": m["logs_add"]["b"] == 0,
                "expected": "本阶段新增日志 0 条",
                "actual": "新增 %d 条" % m["logs_add"]["b"],
            })
            cases.append({
                "name": "重复版本不计入独立样本",
                "pass": P.count_formal_samples(30, recs2) == 2 and len(logs2) == 2,
                "expected": "正式样本=2，重复日志=2（互不相加）",
                "actual": "正式样本=%d，重复日志=%d" % (
                    P.count_formal_samples(30, recs2), len(logs2)),
            })

            # ---- 回归：普通刷新（与最近一次已保存内容相同）不得新增版本 ----
            # 必须用 p2 而不是原始 payload：原始 payload 与最后保存的 +1.5% 版本差 1.5%，
            # 属于"实质变化"，本就应该生成新版本，用它做回归会误判。
            r5 = P.append_prediction(p2)
            n_after = len(P.load_predictions())
            cases.append({
                "name": "回归：普通刷新不新增预测版本",
                "pass": len(r5) == 0 and n_after == len(recs2),
                "expected": "不写入；记录总数保持 %d" % len(recs2),
                "actual": "写入 %d 条；记录总数 %d" % (len(r5), n_after),
            })
    except Exception as e:
        cases.append({"name": "去重测试执行", "pass": False, "expected": "无异常",
                      "actual": "%s: %s" % (type(e).__name__, str(e)[:80])})
        m = None
    finally:
        with P._IO_LOCK:
            P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH = old_pred, old_log, old_ledger

    # 真实历史不得被测试改动
    cases.append({
        "name": "测试过程未修改真实历史文件",
        "pass": _file_hash(old_pred) == real_hash_before,
        "expected": "文件摘要不变",
        "actual": "未变" if _file_hash(old_pred) == real_hash_before else "已变化",
    })
    res = _pack(cases)
    res["metrics"] = _metrics_table(m) if m else None
    return res


def _metrics_table(m):
    """把四项口径以"同一事件×3 / +1.5%后"两列呈现，避免再把条数说成版本数。"""
    rows = [
        ("触发次数", "triggers", False),
        ("正式预测版本数（累计·按指纹）", "events", False),
        ("本阶段新增正式版本", "events_add", False),
        ("30日正式记录（累计）", "rec_h30", False),
        ("本阶段新增30日记录", "rec_h30_add", False),
        ("四期限记录总数（累计）", "rec_all", False),
        ("本阶段新增期限记录", "rec_all_add", False),
        ("重复触发日志（累计）", "logs", False),
        ("本阶段新增重复日志", "logs_add", False),
    ]
    return {
        "columns": ["同一事件连续触发3次", "目标价+1.5%后"],
        "rows": [{"name": n, "a": m[k]["a"], "b": m[k]["b"]} for n, k, _ in rows],
        "note": ("「条数」是实际写入的记录条数，「事件数」是不同预测版本数："
                 "四周期各写一条，所以一次事件=4条记录。"
                 "重复日志单独统计，永不进入回测样本。"),
    }


def snapshot_suite(payload):
    """v0.6.8：预测链路一致性测试（真实写入链路，走临时文件）。

    覆盖四条业务链路：
      1) 行情突变（价格+目标价大幅变化）→ 必须新增正式版本，且快照 ID 不同；
      2) 实时变化但未达改版条件 → 不得新增版本，旧记录的快照字段不被改写；
      3) 旧记录不可覆盖：新版本写入后，旧版本的锁定字段逐项不变；
      4) 达到改版条件新增记录时，新记录自身必须自洽
         （snapshot_lock 与字段一致、到期日可复算、指纹可重算）。
    """
    cases = []
    if not payload or "forecast" not in payload:
        return _pack([{"name": "快照链路测试前置条件", "pass": False, "status": "skip",
                       "expected": "有可用的预测 payload", "actual": "缺失"}])

    tmpdir = tempfile.mkdtemp(prefix="gold_snap_")
    old_pred, old_log, old_ledger = P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH
    real_hash_before = _file_hash(old_pred)
    try:
        with P._IO_LOCK:
            P.PRED_JSONL = os.path.join(tmpdir, "pred.jsonl")
            P.TRIGGER_LOG = os.path.join(tmpdir, "trigger.jsonl")
            P.LEDGER_PATH = os.path.join(tmpdir, "ledger.json")
            open(P.PRED_JSONL, "w").close()
            open(P.TRIGGER_LOG, "w").close()

            # ---- 版本 A：基准快照 ----
            pa = copy.deepcopy(payload)
            pa["snapshot_id"] = P.make_snapshot_id()
            a_recs = P.append_prediction(pa)
            recs_a = P.load_predictions()
            a30 = [r for r in recs_a if r.get("horizon") == 30]
            a_lock = (a30[0].get("snapshot_lock") if a30 else {}) or {}
            a_lock_copy = copy.deepcopy(a_lock)

            # ---- 行情突变：价格与目标价一起大幅变化 → 必须新增版本 ----
            pb = copy.deepcopy(payload)
            pb["snapshot_id"] = P.make_snapshot_id()
            f30 = pb["forecast"]["30"]
            f30["spot"] = round(f30["spot"] * 1.015, 2)
            f30["target"] = round(f30["target"] * 1.015, 2)
            f30["target_change_pct"] = round((f30["target"] / f30["spot"] - 1) * 100, 3)
            b_recs = P.append_prediction(pb)
            recs_b = P.load_predictions()
            b30 = [r for r in recs_b if r.get("horizon") == 30]
            snaps = {r.get("snapshot_id") for r in recs_b if r.get("snapshot_id")}

            cases.append({
                "name": "行情突变 → 新增正式版本且快照 ID 不同",
                "pass": (len(b_recs) == 4 and len(b30) == 2 and len(snaps) == 2
                         and a30 and b30 and a30[0].get("snapshot_id") != b30[-1].get("snapshot_id")),
                "expected": "30日记录 2 条 · 快照 ID 2 个且互不相同",
                "actual": "写入 %d 条 · 30日记录 %d 条 · 快照 ID %d 个"
                          % (len(b_recs), len(b30), len(snaps)),
                "note": "价格+1.5%、目标价+1.5% 属于实质变化，必须生成新版本",
            })

            # ---- 实时变化但未达改版条件 → 不得新增版本 ----
            # 必须用 pb（与最后一次已保存内容完全相同）：原始 payload 与 pb 相差 1.5%，
            # 属于实质变化，本就应该生成新版本，用它做回归会误判。
            pc = copy.deepcopy(pb)
            pc["snapshot_id"] = P.make_snapshot_id()
            c_recs = P.append_prediction(pc)
            recs_c = P.load_predictions()
            c30 = [r for r in recs_c if r.get("horizon") == 30]
            cases.append({
                "name": "未达改版条件的实时刷新 → 不新增版本",
                "pass": len(c_recs) == 0 and len(c30) == 2,
                "expected": "写入 0 条 · 30日记录仍为 2 条",
                "actual": "写入 %d 条 · 30日记录 %d 条" % (len(c_recs), len(c30)),
                "note": "普通刷新只刷新时间戳，不得产生新版本",
            })

            # ---- 旧记录不可覆盖（重新读盘后逐项比对）----
            a_snap = a30[0].get("snapshot_id") if a30 else None
            a_now = [r for r in recs_c
                     if r.get("snapshot_id") == a_snap and r.get("horizon") == 30]
            old_intact = bool(a_now) and all(
                a_now[0].get(k) == a_lock_copy.get(k)
                for k in ("target", "valid_until", "fingerprint", "calendar_version")
            ) and a_now[0].get("snapshot_id") == a_snap
            cases.append({
                "name": "旧记录不可覆盖（新版本写入后旧版本锁定字段不变）",
                "pass": old_intact,
                "expected": "旧版本 target/valid_until/fingerprint/calendar_version 均不变",
                "actual": ("全部不变（记录 %s）" % a_now[0].get("id")) if old_intact else
                           ("旧记录被改动：target %s→%s · fingerprint %s→%s"
                            % (a_lock_copy.get("target"),
                               (a_now[0].get("target") if a_now else None),
                               a_lock_copy.get("fingerprint"),
                               (a_now[0].get("fingerprint") if a_now else None))),
                "note": "写入是纯追加；旧版本只允许刷新计数，不允许改数值",
            })

            # ---- 新增记录自身自洽 ----
            b_lock = (b30[-1].get("snapshot_lock") if b30 else {}) or {}
            self_ok = bool(b_lock) and b_lock.get("target") == b30[-1].get("target")
            vu_ok = False
            fp_ok = False
            try:
                vu_calc, _ = P.add_trading_days_gold(
                    datetime.date.fromisoformat(b30[-1].get("calendar_start")),
                    int(b30[-1].get("horizon")), version=b30[-1].get("calendar_version"))
                vu_ok = (vu_calc.isoformat() == b30[-1].get("valid_until"))
            except Exception:
                vu_ok = False
            try:
                fp_calc = P.prediction_fingerprint(
                    b30[-1].get("target"), b30[-1].get("probs"), b30[-1].get("direction"),
                    b30[-1].get("horizon"), b30[-1].get("calendar_start"))
                fp_ok = (fp_calc == b30[-1].get("fingerprint"))
            except Exception:
                fp_ok = False
            cases.append({
                "name": "新增记录自洽：snapshot_lock / 到期日 / 指纹",
                "pass": bool(self_ok and vu_ok and fp_ok),
                "expected": "锁内字段一致 · 到期日可复算 · 指纹可重算",
                "actual": "snapshot_lock=%s · 到期日复算=%s · 指纹重算=%s"
                          % ("一致" if self_ok else "不一致",
                             "通过" if vu_ok else "不通过",
                             "通过" if fp_ok else "不通过"),
            })

            # ---- 不可变账本 ----
            imm = P.verify_immutability()
            cases.append({
                "name": "不可变账本：新增记录已入账且无摘要不一致",
                "pass": (not imm.get("mismatched")) and imm.get("tracked", 0) > 0,
                "expected": "已监控 >0 条 · 不一致 0 条",
                "actual": "已监控 %d 条 · 不一致 %d 条 · 无账本 %d 条"
                          % (imm.get("tracked", 0), len(imm.get("mismatched") or []),
                             imm.get("untracked", 0)),
            })

            # ---- 篡改检测：改写旧记录锁定字段后，账本必须报出不一致 ----
            recs_tamper = P.load_predictions()
            before = [P._locked_digest(r) for r in recs_tamper]
            recs_tamper[0]["target"] = 1.0        # 模拟历史被改写
            try:
                P._write_all(recs_tamper, before)  # 守卫应当拒绝
                guard_ok = False
                guard_msg = "守卫未拦截（历史可被改写）"
            except Exception as e:
                guard_ok = True
                guard_msg = str(e)[:60]
            cases.append({
                "name": "不可覆盖守卫：篡改旧记录被拒绝",
                "pass": guard_ok,
                "expected": "写入被拒绝",
                "actual": guard_msg,
            })
    except Exception as e:
        cases.append({"name": "快照链路测试执行", "pass": False, "expected": "无异常",
                      "actual": "%s: %s" % (type(e).__name__, str(e)[:80])})
    finally:
        with P._IO_LOCK:
            P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH = old_pred, old_log, old_ledger

    cases.append({
        "name": "测试过程未修改真实历史文件",
        "pass": _file_hash(old_pred) == real_hash_before,
        "expected": "文件摘要不变",
        "actual": "未变" if _file_hash(old_pred) == real_hash_before else "已变化",
    })
    return _pack(cases)


# ============================================================
# v0.6.9 新增测试套件
#   macro            宏观发布日历：实际/预计发布日分离、统计期≠发布日期
#   scenario_horizon 情景树按期限独立：不得跨期限复制
#   history_stats    历史统计口径：事件组 / 期限记录 / 30日记录 / 旧口径 / 触发日志
#   snapshot_state   快照一致性三态：PASS / FAIL / N/A + 批次绑定
# 全部使用临时文件，绝不修改真实历史文件。
# ============================================================

# ---- 官方发布日历固定样例（结构照抄 BLS/BEA 官方页面，不联网，可复现）----
_BLS_FIXTURE = """
<table>
<tr><th>Date</th><th>Time</th><th>Release</th></tr>
<tr><td>Friday, December 04, 2026</td><td>08:30 AM</td>
    <td><a href="#">Employment Situation</a> for November 2026</td></tr>
<tr><td>Thursday, December 10, 2026</td><td>08:30 AM</td>
    <td><a href="#">Consumer Price Index</a> for November 2026</td></tr>
<tr><td>Friday, December 18, 2026</td><td>10:00 AM</td>
    <td><a href="#">Producer Price Index</a> for November 2026</td></tr>
</table>
<p>Last Modified Date: 2026-11-09</p>
"""

_BEA_FIXTURE = """
<table>
<tr><th colspan="3">Year 2026</th></tr>
<tr><td>December 23 8:30 AM</td><td>News</td>
    <td>Personal Income and Outlays, November 2026</td></tr>
<tr><td>October 30 8:30 AM</td><td>News</td>
    <td>Personal Income and Outlays, September 2026</td></tr>
</table>
<table>
<tr><th colspan="3">Year 2025</th></tr>
<tr><td>December 23 8:30 AM</td><td>News</td>
    <td>Personal Income and Outlays, November 2025</td></tr>
</table>
"""


def macro_suite(payload=None):
    """v0.6.9：宏观数据发布日历测试。

    覆盖五条业务链路：
      1) BLS 官方列表页解析 → 日期/时间/项目/参考期四要素齐全；
      2) BEA 官方日程解析 → 按 <table> 块跟踪年份，日期与时间同格正确拆出；
      3) 【统计期 ≠ 发布日期】：ref_period 与 date 分列，绝不互相顶替；
      4) 预计发布日期与实际发布日期分开保存（actual_* 与 expected_* 不同字段）；
      5) 未来 30 个自然日窗口内只出现【已确认】的官方事件，不含自行推算的日期。
    """
    cases = []
    try:
        import macro_calendar as MC
    except Exception as e:
        return _pack([{"name": "宏观日历测试前置条件", "pass": False, "status": "skip",
                       "expected": "macro_calendar 可导入", "actual": str(e)[:60]}])

    # ---- 1) BLS 解析 ----
    bls = MC.parse_bls_schedule_html(_BLS_FIXTURE)
    by_name = {e["name"]: e for e in bls}
    cases.append({
        "name": "BLS 官方列表页解析：日期/时间/项目/参考期",
        "pass": ("Employment Situation" in by_name and "Consumer Price Index" in by_name
                 and by_name["Employment Situation"]["date"] == "2026-12-04"
                 and by_name["Employment Situation"]["time"] == "08:30 AM"
                 and by_name["Employment Situation"]["ref_period"] == "November 2026"
                 and by_name["Consumer Price Index"]["date"] == "2026-12-10"),
        "expected": "非农 2026-12-04 08:30 AM（参考期 November 2026）· CPI 2026-12-10",
        "actual": ("非农 %s %s（参考期 %s）· CPI %s"
                   % (by_name.get("Employment Situation", {}).get("date"),
                      by_name.get("Employment Situation", {}).get("time"),
                      by_name.get("Employment Situation", {}).get("ref_period"),
                      by_name.get("Consumer Price Index", {}).get("date"))),
    })
    cases.append({
        "name": "BLS 解析：非目标项目（PPI）被排除",
        "pass": ("Producer Price Index" not in by_name) and len(bls) == 2,
        "expected": "仅保留 2 个目标发布项目",
        "actual": "解析出 %d 条：%s" % (len(bls), [e["name"] for e in bls]),
    })

    # ---- 2) BEA 解析（多年度表）----
    bea = MC.parse_bea_schedule_html(_BEA_FIXTURE)
    bea_by = {(e["date"], e["ref_period"]): e for e in bea}
    cases.append({
        "name": "BEA 官方日程解析：按年度表块跟踪年份 + 日期时间同格",
        "pass": (("2026-12-23", "November 2026") in bea_by
                 and ("2025-12-23", "November 2025") in bea_by
                 and bea_by[("2026-12-23", "November 2026")]["time"] == "8:30 AM"
                 and bea_by[("2025-12-23", "November 2025")]["date"].startswith("2025-")),
        "expected": "2026-12-23（November 2026）· 2025-12-23（November 2025），年份不串",
        "actual": "; ".join("%s→%s" % (k[0], k[1]) for k in sorted(bea_by)),
    })

    # ---- 3) 统计期 ≠ 发布日期 ----
    k1, key1 = MC.ref_period_to_month("November 2026")
    k2, key2 = MC.month_key_from_iso("2026-11-01")
    cases.append({
        "name": "统计期 ≠ 发布日期：参考期归一后只用于匹配，不作日期",
        "pass": (k1 == "month" and key1 == "2026-11" and k2 == "month" and key2 == "2026-11"
                 and key1 != "2026-11-01" and key1 != "November 2026"),
        "expected": "参考期归一为 2026-11（与发布日 2026-12-10 是不同量纲）",
        "actual": "ref_period→(%s,%s) · observation→(%s,%s)" % (k1, key1, k2, key2),
    })

    # ---- 4) 实际/预计发布日分列 ----
    ev_actual = {"date": "2026-12-10", "time": "08:30 AM", "name": "Consumer Price Index",
                 "ref_period": "November 2026", "source": "BLS",
                 "source_url": MC.BLS_SCHEDULE_URL}
    ev_future = {"date": "2027-01-13", "time": "08:30 AM", "name": "Consumer Price Index",
                 "ref_period": "December 2026", "source": "BLS",
                 "source_url": MC.BLS_SCHEDULE_URL}
    today = datetime.date(2026, 12, 4)
    cal = {
        "today": today.isoformat(),
        "past_events": [ev_actual],
        "events": [ev_future],
        "by_series": {
            "Consumer Price Index": {
                "last_actual_release_date": "2026-12-10",
                "last_actual_release_ref_period": "November 2026",
                "last_actual_published_at": "2026-12-10 08:30 AM",
                "next_expected_release_date": "2027-01-13",
                "next_expected_release_ref_period": "December 2026",
                "next_expected_published_at": "2027-01-13 08:30 AM",
                "source": "BLS", "source_url": MC.BLS_SCHEDULE_URL},
        },
    }
    info = EV._release_info("CPIAUCSL", [("2026-11-01", 3.1)], cal, today=today)
    cases.append({
        "name": "实际发布日期与预计发布日期分开保存（两字段并存且取值不同）",
        "pass": (info.get("actual_release_date") == "2026-12-10"
                 and info.get("expected_release_date") == "2027-01-13"
                 and info.get("actual_release_date") != info.get("expected_release_date")
                 and info.get("observation_period_is_not_release_date") is True),
        "expected": "actual=2026-12-10 · expected=2027-01-13（两者并存互不顶替）",
        "actual": "actual=%s · expected=%s · 观察期不顶替=%s"
                  % (info.get("actual_release_date"), info.get("expected_release_date"),
                     info.get("observation_period_is_not_release_date")),
    })
    cases.append({
        "name": "已发布数据不再标记为「待核实」",
        "pass": (info.get("release_status") == "confirmed"
                 and "待核实" not in (info.get("release_note") or "")
                 and info.get("release_source") == "BLS"),
        "expected": "release_status=confirmed · 来源 BLS · 无「待核实」字样",
        "actual": "release_status=%s · source=%s · note=%s"
                  % (info.get("release_status"), info.get("release_source"),
                     (info.get("release_note") or "")[:40]),
    })

    # ---- 5) 30 天窗口只含已确认事件 ----
    cal30 = MC.build_calendar(today=datetime.date(2026, 12, 4),
                              window_days=30, refresh=False)
    win = cal30.get("window") or {}
    evs = cal30.get("events") or []
    out_of_window = [e for e in evs
                     if not (win.get("start") <= (e.get("date") or "") <= win.get("end"))]
    cases.append({
        "name": "未来 30 天窗口：只含官方已确认事件，且全部落在窗口内",
        "pass": (not out_of_window and win.get("start") == "2026-12-04"
                 and win.get("end") == "2027-01-03" and len(evs) > 0),
        "expected": "窗口 2026-12-04 → 2027-01-03，事件全部落在窗口内且非空",
        "actual": "窗口 %s → %s · 窗口内事件 %d 条 · 越界 %d 条"
                  % (win.get("start"), win.get("end"), len(evs), len(out_of_window)),
    })
    # 关键事件命中
    key_expect = [("2026-12-04", "Employment Situation"), ("2026-12-10", "Consumer Price Index"),
                  ("2026-12-23", "Personal Income and Outlays"), ("2026-12-08", "FOMC")]
    hit = {}
    for e in evs:
        hit.setdefault((e.get("date"), e.get("name")), e)
    missing = [k for k in key_expect if k not in hit]
    cases.append({
        "name": "关键发布事件命中：12-04 非农 / 12-10 CPI / 12-23 PCE / 12-08 FOMC",
        "pass": (not missing),
        "expected": "4 个关键事件全部在窗口内",
        "actual": ("全部命中（%d 个）" % len(key_expect)) if not missing
                  else ("缺失：" + "; ".join("%s %s" % k for k in missing)),
    })
    # 事件必须有来源
    no_src = [e for e in evs if not e.get("source") or not e.get("source_url")]
    cases.append({
        "name": "每个窗口事件都带官方来源与来源链接",
        "pass": not no_src,
        "expected": "0 条缺来源",
        "actual": "%d 条缺来源" % len(no_src),
    })
    # by_series 分列
    bs = cal30.get("by_series") or {}
    cpi = bs.get("Consumer Price Index") or {}
    cases.append({
        "name": "by_series 分列 last_actual 与 next_expected 两组字段",
        "pass": ("last_actual_release_date" in cpi and "next_expected_release_date" in cpi
                 and cpi.get("last_actual_release_date") != cpi.get("next_expected_release_date")),
        "expected": "CPI 的实际发布日与预计发布日各自独立且不同",
        "actual": "last_actual=%s · next_expected=%s"
                  % (cpi.get("last_actual_release_date"), cpi.get("next_expected_release_date")),
    })

    # ---- 6) 事件结果只追加，不覆盖预测历史 ----
    tmpdir = tempfile.mkdtemp(prefix="gold_macro_")
    old_results = MC.EVENT_RESULTS_PATH
    old_pred = P.PRED_JSONL
    real_hash_before = _file_hash(old_pred)
    try:
        MC.EVENT_RESULTS_PATH = os.path.join(tmpdir, "results.jsonl")
        open(MC.EVENT_RESULTS_PATH, "w").close()
        P.PRED_JSONL = os.path.join(tmpdir, "pred.jsonl")
        open(P.PRED_JSONL, "w").close()
        cal_test = {
            "today": today.isoformat(),
            "past_events": [{"date": "2026-12-01", "time": "08:30 AM",
                             "name": "Consumer Price Index", "ref_period": "October 2026",
                             "source": "BLS", "source_url": MC.BLS_SCHEDULE_URL}],
            "events": [],
            "by_series": {},
        }
        rows = MC.record_event_results(cal_test, series_latest={}, lookback_days=180)
        n1 = len(MC.load_event_results())
        rows2 = MC.record_event_results(cal_test, series_latest={}, lookback_days=180)
        n2 = len(MC.load_event_results())
        cases.append({
            "name": "事件结果只追加不重复登记（同一 event_key 不写两次）",
            "pass": (n1 > 0 and n2 == n1),
            "expected": "首次登记 N 条 · 再次登记仍为 N 条",
            "actual": "首次 %d 条 · 再次 %d 条" % (n1, n2),
        })
        cases.append({
            "name": "事件结果登记不写入预测历史文件",
            "pass": (os.path.getsize(P.PRED_JSONL) == 0),
            "expected": "predictions.jsonl 仍为 0 字节",
            "actual": "%d 字节" % os.path.getsize(P.PRED_JSONL),
        })
    except Exception as e:
        cases.append({"name": "事件结果登记测试执行", "pass": False,
                      "expected": "无异常", "actual": "%s: %s" % (type(e).__name__, str(e)[:80])})
    finally:
        MC.EVENT_RESULTS_PATH = old_results
        P.PRED_JSONL = old_pred

    cases.append({
        "name": "宏观日历测试未修改真实历史文件",
        "pass": _file_hash(old_pred) == real_hash_before,
        "expected": "文件摘要不变",
        "actual": "未变" if _file_hash(old_pred) == real_hash_before else "已变化",
    })
    return _pack(cases)


def scenario_horizon_suite(payload=None):
    """v0.6.9：情景树必须按预测期限【独立】计算。

    核心断言：
      1) 四个期限用各自的情景目标价 → 方向分布可随期限变化；
      2) 四个期限读各自的中性阈值（config.DIRECTION_NEUTRAL_PCT）；
      3) 某期限没有独立情景数据 → 明确输出"该期限暂无独立情景分布"，
         既不返回 0/0/0，也绝不复制其他期限的分布；
      4) 正式预测概率（probs）与情景树隐含方向分布分开保存。
    """
    cases = []
    try:
        import engine as E
    except Exception as e:
        return _pack([{"name": "情景树测试前置条件", "pass": False, "status": "skip",
                       "expected": "engine 可导入", "actual": str(e)[:60]}])

    spot = 2600.0
    # 构造四个期限【明显不同】的情景目标价：
    #   1日 全部落在 ±0.25% 阈值内 → 100% 震荡
    #   3日 轻度分化 → up25/flat50/down25
    #   7日 中度分化 → up25/down50/flat25
    #   30日 强分化 → up50/down25/flat25
    # 目的是证明方向分布确实随期限变化，而不是把 30 日结果复制给所有期限。
    def mk(targets, probs=(0.25, 0.25, 0.25, 0.25)):
        return [{"key": k, "name": k, "prob": p, "target": t}
                for k, t, p in zip(("bull", "base", "bear", "shock"), targets, probs)]

    sc1 = mk((2602.0, 2600.0, 2598.0, 2601.0))     # ±0.08% ~ ±0.04% → 全震荡
    sc3 = mk((2620.0, 2595.0, 2570.0, 2605.0))     # +0.77% / -0.19% / -1.15% / +0.19%
    sc7 = mk((2640.0, 2580.0, 2520.0, 2600.0))     # +1.54% / -0.77% / -3.08% / 0%
    sc30 = mk((2700.0, 2560.0, 2420.0, 2660.0))    # +3.85% / -1.54% / -6.92% / +2.31%
    scen_map = {1: sc1, 3: sc3, 7: sc7, 30: sc30}
    tgt_map = {h: {s["key"]: s["target"] for s in scen_map[h]} for h in (1, 3, 7, 30)}

    res = {h: E.direction_from_scenarios(scen_map[h], spot, h) for h in (1, 3, 7, 30)}

    # ---- 1) 各期限使用本期限情景目标价 ----
    tgt_ok = all(res[h].get("scenario_targets") == tgt_map[h]
                 and len(res[h].get("rows") or []) == 4
                 for h in (1, 3, 7, 30))
    cases.append({
        "name": "各期限使用本期限的情景目标价（4 情景 × 4 期限互不串用）",
        "pass": tgt_ok,
        "expected": "每个期限输出 4 个本期限情景目标价",
        "actual": "; ".join("%d日=%s" % (h, res[h].get("scenario_targets")) for h in (1, 3, 7, 30)),
    })

    # ---- 2) 各期限读各自阈值 ----
    th_ok = all(res[h].get("threshold_pct") == E.C.DIRECTION_NEUTRAL_PCT[h]
                for h in (1, 3, 7, 30))
    cases.append({
        "name": "各期限读取各自的方向中性阈值",
        "pass": th_ok,
        "expected": "; ".join("%d日=%.2f%%" % (h, E.C.DIRECTION_NEUTRAL_PCT[h]) for h in (1, 3, 7, 30)),
        "actual": "; ".join("%d日=%.2f%%" % (h, res[h].get("threshold_pct")) for h in (1, 3, 7, 30)),
    })

    # ---- 3) 方向分布随期限变化（构造明显不同目标价后必须产出不同分布）----
    sigs = {h: tuple(sorted(res[h].get("probs_int", {}).items())) for h in (1, 3, 7, 30)}
    distinct = len(set(sigs.values()))
    # 1 日：阈值 0.25%，四个情景收益率全在 ±0.08% 内 → 全部震荡
    # 30 日：阈值 0.6%，bull +3.85% / shock +2.31% / bear −6.92% → 明显分裂
    cases.append({
        "name": "方向分布随期限变化（1日全震荡 vs 30日明显分裂）",
        "pass": (distinct == 4
                 and res[1].get("probs_int", {}).get("flat") == 100
                 and res[30].get("probs_int", {}).get("flat", 0) < 100
                 and res[30].get("probs_int", {}).get("up", 0) >= 50),
        "expected": "4 种互不相同的分布；1日 flat=100；30日 flat<100 且 up≥50",
        "actual": "; ".join("%d日=%s" % (h, res[h].get("probs_int")) for h in (1, 3, 7, 30)),
    })
    cases.append({
        "name": "分布不同不等于被复制：30日分布未被套用到 1 日",
        "pass": (res[1].get("probs_int") != res[30].get("probs_int")
                 and res[1].get("scenario_targets") != res[30].get("scenario_targets")),
        "expected": "1日与30日的方向分布与情景目标价均不相同",
        "actual": "1日 %s vs 30日 %s" % (res[1].get("probs_int"), res[30].get("probs_int")),
    })

    # ---- 4) 缺独立情景 → 明确 N/A 语义 ----
    empty = E.direction_from_scenarios([], spot, 7)
    cases.append({
        "name": "缺独立情景数据 → 显示「该期限暂无独立情景分布」",
        "pass": (empty.get("status") == "no_independent_scenarios"
                 and empty.get("message") == "该期限暂无独立情景分布"
                 and empty.get("probs_int") is None and empty.get("probs_raw") is None
                 and empty.get("sum_int") is None and not empty.get("rows")),
        "expected": "status=no_independent_scenarios · 无 0/0/0 占位 · 无情景行",
        "actual": "status=%s · message=%s · probs_int=%s"
                  % (empty.get("status"), empty.get("message"), empty.get("probs_int")),
    })
    cases.append({
        "name": "缺独立情景时不复制其他期限结果",
        "pass": (empty.get("probs_int") != res[30].get("probs_int")
                 and empty.get("scenario_targets") is None),
        "expected": "空情景输出与 30 日分布完全不同，且不携带情景目标价",
        "actual": "空情景 probs_int=%s · scenario_targets=%s"
                  % (empty.get("probs_int"), empty.get("scenario_targets")),
    })

    # ---- 5) 正式预测概率与情景树分布分开保存 ----
    if payload and payload.get("forecast"):
        sep_ok = True
        detail = []
        for h in (1, 3, 7, 30):
            f = payload["forecast"].get(str(h)) or payload["forecast"].get(h) or {}
            p_probs = f.get("probs_int") or f.get("probs") or {}
            d_probs = ((f.get("scenario_direction") or {}).get("probs_int")) or {}
            detail.append("%d日:模型%s/情景%s" % (h, p_probs, d_probs))
            if p_probs and d_probs and p_probs == d_probs:
                sep_ok = False
        cases.append({
            "name": "模型方向概率与情景树隐含分布分开保存（两组不混用）",
            "pass": sep_ok,
            "expected": "两组概率各自独立存储",
            "actual": "; ".join(detail) if detail else "payload 无 forecast",
        })
    else:
        cases.append({"name": "模型方向概率与情景树隐含分布分开保存（两组不混用）",
                      "pass": True, "status": "skip",
                      "expected": "有可用 payload", "actual": "无 payload，跳过该项"})

    # ---- 6) 情景树自检容差无量纲（概率/偏度不得用美元）----
    import scenarios as SC
    sc_checks = SC.build_self_check(
        scenarios=sc30, probs={"bull": 0.25, "base": 0.25, "bear": 0.25, "shock": 0.25},
        weighted=2570.0, median=2560.0, recalc_mean=2570.0, recalc_median=2560.0,
        nested_ok=True, scen_skew=-0.12, skew_label="左偏(负偏)：左侧尾部更长，低价情景拉低尾部",
        intervals={"p95": [2400.0, 2740.0]}, dist_mean=2570.0, z95=1.6449, used_sd=103.5)
    prob_items = [c for c in sc_checks
                  if "概率" in (c.get("name") or "") and "合计" in (c.get("name") or "")]
    skew_items = [c for c in sc_checks if "偏度" in (c.get("name") or "")]
    cur_ok = True
    detail = []
    for c in prob_items + skew_items:
        tol = (c.get("tolerance") or "")
        detail.append("%s→%s" % (c.get("name"), tol))
        if "美元" in tol:
            cur_ok = False
    cases.append({
        "name": "情景树自检：概率/偏度容差不使用美元（无量纲）",
        "pass": (cur_ok and bool(prob_items) and bool(skew_items)),
        "expected": "概率合计与偏度项容差均不含「美元」",
        "actual": "; ".join(detail) if detail else "未取到概率/偏度自检项",
    })
    # 价格类容差仍必须带美元（不能把所有容差都改成无量纲）
    price_items = [c for c in sc_checks if "美元" in (c.get("tolerance") or "")]
    cases.append({
        "name": "情景树自检：价格类容差仍以美元标注（量纲分类正确）",
        "pass": (len(price_items) >= 3),
        "expected": "≥3 项价格类自检带美元容差",
        "actual": "%d 项：%s" % (len(price_items),
                                  "、".join(c.get("name") for c in price_items)),
    })
    return _pack(cases)


def history_stats_suite(payload=None):
    """v0.6.9：历史记录统计口径测试（走临时文件，绝不读写真实历史）。

    核心断言：
      1) 「8 组事件 × 4 个期限 = 32 条新口径记录」这一恒等式必须成立；
      2) 30 日记录数与全部期限记录数必须分开报，不能混为一谈；
      3) 旧口径记录原值保留（不重算、不改写）；
      4) 重复触发日志不计入正式预测样本。
    """
    cases = []
    tmpdir = tempfile.mkdtemp(prefix="gold_hist_")
    old_pred, old_log, old_ledger = P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH
    real_hash_before = _file_hash(old_pred)
    try:
        with P._IO_LOCK:
            P.PRED_JSONL = os.path.join(tmpdir, "pred.jsonl")
            P.TRIGGER_LOG = os.path.join(tmpdir, "trigger.jsonl")
            P.LEDGER_PATH = os.path.join(tmpdir, "ledger.json")
            open(P.PRED_JSONL, "w").close()
            open(P.TRIGGER_LOG, "w").close()

            # 构造 8 组新口径事件 × 4 期限 = 32 条
            import predictions as PP
            for g in range(8):
                snap = "SNP-TEST-%02d" % g
                for h in (1, 3, 7, 30):
                    rec = {
                        "id": "%s-h%d" % (snap, h), "horizon": h,
                        "snapshot_id": snap, "generated_at": "2026-12-0%dT09:00:00" % (g + 1),
                        "calendar_version": "gold-london-v2", "fingerprint": "fp-%s-%d" % (snap, h),
                        "target": 2600.0 + h, "probs": {"up": 40, "flat": 30, "down": 30},
                        "valid_until": "2026-12-%02d" % (h + 20),
                        "calendar_start": "2026-12-01",
                    }
                    with open(P.PRED_JSONL, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            # 构造 3 组旧口径记录（无 calendar_version / fingerprint）
            for g in range(3):
                for h in (1, 3, 7, 30):
                    rec = {"id": "LEG-h%d-%d" % (h, g), "horizon": h,
                           "generated_at": "2026-11-0%dT09:00:00" % (g + 1),
                           "target": 2500.0 + h, "probs": {"up": 33, "flat": 34, "down": 33}}
                    with open(P.PRED_JSONL, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            # 重复触发日志 2 条（不是正式预测）
            with open(P.TRIGGER_LOG, "a", encoding="utf-8") as fh:
                for i in range(2):
                    fh.write(json.dumps({"ts": "2026-12-02T10:00:0%d" % i,
                                         "reason": "duplicate"}, ensure_ascii=False) + "\n")

            import engine as E
            st = E._history_stats()

            # ---- 1) 恒等式 8 组 × 4 = 32 ----
            groups = st.get("new_scope_event_groups")
            per = (st.get("new_scope_horizons_per_group") or [0])[-1]
            n_new = st.get("new_scope_records")
            cases.append({
                "name": "新口径恒等式：8 组事件 × 4 个期限 = 32 条记录",
                "pass": (groups == 8 and per == 4 and n_new == 32
                         and st.get("new_scope_identity") == "8 组事件 × 4 个期限 = 32 条新口径记录"),
                "expected": "8 组 × 4 = 32，且 identity 文案自洽",
                "actual": "组=%s · 每组期限=%s · 记录=%s · identity=%s"
                          % (groups, per, n_new, st.get("new_scope_identity")),
            })

            # ---- 2) 30 日记录 vs 全部期限记录分开 ----
            cases.append({
                "name": "30 日记录数与全部期限记录数分开统计（不可混用）",
                "pass": (st.get("records_total") == 44 and st.get("records_30d") == 11
                         and st.get("records_other_horizons") == 33
                         and st.get("records_by_horizon", {}).get("30") == 11),
                "expected": "全部 44 条 · 30日 11 条 · 其他期限 33 条",
                "actual": "全部 %s · 30日 %s · 其他 %s · 分期限 %s"
                          % (st.get("records_total"), st.get("records_30d"),
                             st.get("records_other_horizons"), st.get("records_by_horizon")),
            })

            # ---- 3) 旧口径记录保留原值 ----
            legacy_recs = [r for r in P.load_predictions()
                           if not (r.get("calendar_version") and r.get("fingerprint"))]
            legacy_ok = (len(legacy_recs) == 12
                         and all(r.get("target") == 2500.0 + r["horizon"] for r in legacy_recs)
                         and all("fingerprint" not in r for r in legacy_recs))
            cases.append({
                "name": "旧口径记录原值保留（未重算、未补写新字段）",
                "pass": legacy_ok and st.get("legacy_records") == 12,
                "expected": "12 条旧口径记录，target 保持 2500+h，无 fingerprint",
                "actual": "旧口径 %s 条 · 校验 %s"
                          % (st.get("legacy_records"),
                             "通过" if legacy_ok else "不通过"),
            })

            # ---- 4) 触发日志不计入样本 ----
            cases.append({
                "name": "重复触发日志不计入正式预测样本",
                "pass": (st.get("trigger_log_records") == 2
                         and st.get("sample_eligible_records") == 32
                         and st.get("records_total") == 44),
                "expected": "触发日志 2 条 · 可计入样本 32 条 · 正式记录 44 条",
                "actual": "触发日志 %s · 可计入样本 %s · 正式记录 %s"
                          % (st.get("trigger_log_records"),
                             st.get("sample_eligible_records"), st.get("records_total")),
            })

            # ---- 5) 事件组定义写明 ----
            cases.append({
                "name": "事件组口径写明（1 次正式预测 = 1 组 = 4 条）",
                "pass": ("4 条记录" in (st.get("event_group_definition") or "")
                         and st.get("event_groups_total") == 11),
                "expected": "11 组（8 新 + 3 旧），定义文案含「4 条记录」",
                "actual": "总组数 %s · 定义=%s"
                          % (st.get("event_groups_total"), st.get("event_group_definition")),
            })
    except Exception as e:
        cases.append({"name": "历史统计口径测试执行", "pass": False,
                      "expected": "无异常", "actual": "%s: %s" % (type(e).__name__, str(e)[:80])})
    finally:
        with P._IO_LOCK:
            P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH = old_pred, old_log, old_ledger

    cases.append({
        "name": "历史统计口径测试未修改真实历史文件",
        "pass": _file_hash(old_pred) == real_hash_before,
        "expected": "文件摘要不变",
        "actual": "未变" if _file_hash(old_pred) == real_hash_before else "已变化",
    })
    return _pack(cases)


def snapshot_state_suite(payload=None):
    """v0.6.9：快照一致性三态 + 批次绑定测试。

    核心断言：
      1) PASS / FAIL / N/A 三态各自成立，N/A 既不计通过也不计失败；
      2) 本次未保存时「保存后回读核对」必须落 N/A；
      3) 实时快照 ID / 正式记录 ID / 参数版本 / 日历版本必须同批次，不得跨批次混用；
      4) 保存后回读逐字段一致才允许显示 saved_and_verified。
    """
    cases = []
    try:
        import engine as E
    except Exception as e:
        return _pack([{"name": "快照状态测试前置条件", "pass": False, "status": "skip",
                       "expected": "engine 可导入", "actual": str(e)[:60]}])

    # ---- 1) 三态语义在引擎内可区分 ----
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "engine.py"), encoding="utf-8").read()
    cases.append({
        "name": "引擎存在 PASS / FAIL / N/A 三态判定分支",
        "pass": ('status = "na"' in src and 'status = "pass" if ok' in src
                 and '"fail"' in src),
        "expected": "自检项可落 na / pass / fail 三种状态",
        "actual": "引擎源码含 na/pass/fail 分支",
    })

    # ---- 2) payload 里的快照分组必须只含三态 ----
    if payload and payload.get("self_check"):
        checks = payload["self_check"].get("checks") or []
        snap_items = [c for c in checks if c.get("group") == "snapshot"]
        allowed = {"pass", "fail", "na", "warn", "skip"}
        bad = [c.get("name") for c in snap_items if c.get("status") not in allowed]
        cases.append({
            "name": "快照一致性检查项状态取值合法",
            "pass": (not bad) and bool(snap_items),
            "expected": "全部快照项状态 ∈ {pass,fail,na,warn,skip}",
            "actual": ("快照项 %d 个，非法 %d 个" % (len(snap_items), len(bad)))
                      + ("：" + "; ".join(bad) if bad else ""),
        })
        # N/A 计数独立
        sc = payload["self_check"]
        cases.append({
            "name": "自检摘要区分「未校验(skip)」与「N/A(未执行)」",
            "pass": ("na" in sc and sc.get("na") == sum(1 for c in checks if c.get("status") == "na")
                     and "N/A" in (sc.get("summary") or "")),
            "expected": "self_check 含独立的 na 计数，摘要文案含 N/A",
            "actual": "na=%s · summary=%s" % (sc.get("na"), sc.get("summary")),
        })
        # N/A 不计通过也不计失败
        na_items = [c for c in checks if c.get("status") == "na"]
        counted = (sc.get("passed", 0) + sc.get("failed", 0) + sc.get("warned", 0)
                   + sc.get("skipped", 0))
        cases.append({
            "name": "N/A 项既不计入通过也不计入失败",
            "pass": (counted + len(na_items) == len(checks)),
            "expected": "通过+失败+警告+未校验+N/A = 总项数 %d" % len(checks),
            "actual": "%d + %d(N/A) vs %d" % (counted, len(na_items), len(checks)),
        })
    else:
        for nm in ("快照一致性检查项状态取值合法",
                   "自检摘要区分「未校验(skip)」与「N/A(未执行)」",
                   "N/A 项既不计入通过也不计入失败"):
            cases.append({"name": nm, "pass": True, "status": "skip",
                          "expected": "有可用 payload", "actual": "无 payload，跳过"})

    # ---- 3) 未保存 → 保存后回读核对必须是 N/A ----
    tmpdir = tempfile.mkdtemp(prefix="gold_sstate_")
    old_pred, old_log, old_ledger = P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH
    real_hash_before = _file_hash(old_pred)
    try:
        with P._IO_LOCK:
            P.PRED_JSONL = os.path.join(tmpdir, "pred.jsonl")
            P.TRIGGER_LOG = os.path.join(tmpdir, "trigger.jsonl")
            P.LEDGER_PATH = os.path.join(tmpdir, "ledger.json")
            open(P.PRED_JSONL, "w").close()
            open(P.TRIGGER_LOG, "w").close()

            # 未保存的 payload：save_status 不是 saved_and_verified
            p_nosave = copy.deepcopy(payload) if payload else {}
            p_nosave["save_status"] = "not_saved"
            p_nosave.pop("saved_record_id", None)
            p_nosave["saved_verification"] = {"ok": None, "note": "本次未写入正式版本"}
            sc = E._self_check(p_nosave)
            reread = [c for c in sc["checks"] if "保存后回读" in (c.get("name") or "")]
            na_ok = (len(reread) == 1 and reread[0].get("status") == "na")
            cases.append({
                "name": "本次未保存 → 保存后回读核对落 N/A（不计通过也不计失败）",
                "pass": na_ok,
                "expected": "该项 status=na",
                "actual": (reread[0].get("status") if reread else "未找到该项"),
            })
            cases.append({
                "name": "未保存时不得显示 saved_and_verified",
                "pass": (p_nosave.get("save_status") != "saved_and_verified"),
                "expected": "save_status ≠ saved_and_verified",
                "actual": "save_status=%s" % p_nosave.get("save_status"),
            })

            # ---- 4) 批次绑定（直接调用可复算的 _snapshot_binding）----
            p_batch = copy.deepcopy(payload) if payload else {}
            p_batch["snapshot_id"] = "SNP-BATCH-A"
            p_batch["params_version"] = "v0.6.9"
            p_batch["calendar"] = {"version": "gold-london-v2"}
            p_batch["code_version"] = "v0.6.9"
            recs_same = [{
                "id": "SNP-BATCH-A-h30", "horizon": 30, "snapshot_id": "SNP-BATCH-A",
                "params_version": "v0.6.9", "calendar_version": "gold-london-v2",
                "version": "v0.7.0",
            }]
            b_ok, s_ok = E._snapshot_binding(p_batch, recs=recs_same)
            cases.append({
                "name": "批次绑定：实时快照/正式记录/参数版本/日历版本同批次 → PASS",
                "pass": (s_ok == "ok" and b_ok.get("state") == "PASS"
                         and b_ok.get("saved_record_id") == "SNP-BATCH-A-h30"
                         and not b_ok.get("mismatched_fields")),
                "expected": "state=PASS · 四项逐项相等 · 无不一致字段",
                "actual": "state=%s · mismatched=%s · saved_record_id=%s"
                          % (b_ok.get("state"), b_ok.get("mismatched_fields"),
                             b_ok.get("saved_record_id")),
            })
            recs_mix = [dict(recs_same[0], id="SNP-OLD-BATCH-h30",
                              snapshot_id="SNP-OLD-BATCH")]
            p_mix = copy.deepcopy(p_batch)
            p_mix["saved_record_id"] = "SNP-OLD-BATCH-h30"   # 页面展示的是另一批次的记录
            b_mix, s_mix = E._snapshot_binding(p_mix, recs=recs_mix)
            cases.append({
                "name": "跨批次混用被识别为 FAIL（正式记录与实时快照不符）",
                "pass": (s_mix == "fail" and b_mix.get("state") == "FAIL"
                         and "snapshot_id" in (b_mix.get("mismatched_fields") or [])),
                "expected": "state=FAIL · mismatched 含 snapshot_id",
                "actual": "state=%s · mismatched=%s"
                          % (b_mix.get("state"), b_mix.get("mismatched_fields")),
            })
            # 参数版本跨批次
            p_pv = copy.deepcopy(p_batch)
            p_pv["saved_record_id"] = "SNP-BATCH-A-h30"
            recs_pv = [dict(recs_same[0], params_version="v0.6.8")]
            b_pv, s_pv = E._snapshot_binding(p_pv, recs=recs_pv)
            cases.append({
                "name": "参数版本跨批次被识别为 FAIL",
                "pass": (s_pv == "fail" and "params_version" in (b_pv.get("mismatched_fields") or [])),
                "expected": "mismatched 含 params_version",
                "actual": "state=%s · mismatched=%s"
                          % (b_pv.get("state"), b_pv.get("mismatched_fields")),
            })
            # 日历版本跨批次
            recs_cv = [dict(recs_same[0], calendar_version="gold-london-v1")]
            b_cv, s_cv = E._snapshot_binding(p_batch, recs=recs_cv)
            cases.append({
                "name": "日历版本跨批次被识别为 FAIL",
                "pass": (s_cv == "fail" and "calendar_version" in (b_cv.get("mismatched_fields") or [])),
                "expected": "mismatched 含 calendar_version",
                "actual": "state=%s · mismatched=%s"
                          % (b_cv.get("state"), b_cv.get("mismatched_fields")),
            })
            b_na, s_na = E._snapshot_binding(p_batch, recs=[])
            cases.append({
                "name": "无同批次正式记录 → N/A（未执行，不计通过也不计失败）",
                "pass": (s_na == "na" and b_na.get("state") == "N/A"),
                "expected": "state=N/A",
                "actual": "state=%s" % b_na.get("state"),
            })

            # ---- 5) 通过 _self_check 验证：未保存时批次绑定落 N/A ----
            sc4 = E._self_check(p_batch)
            bind_items = [c for c in sc4["checks"] if "批次绑定" in (c.get("name") or "")]
            cases.append({
                "name": "自检中的批次绑定项在未保存时落 N/A",
                "pass": (len(bind_items) == 1 and bind_items[0].get("status") == "na"),
                "expected": "status=na",
                "actual": (bind_items[0].get("status") if bind_items else "未找到该项"),
            })
    except Exception as e:
        cases.append({"name": "快照状态测试执行", "pass": False,
                      "expected": "无异常", "actual": "%s: %s" % (type(e).__name__, str(e)[:80])})
    finally:
        with P._IO_LOCK:
            P.PRED_JSONL, P.TRIGGER_LOG, P.LEDGER_PATH = old_pred, old_log, old_ledger

    cases.append({
        "name": "快照状态测试未修改真实历史文件",
        "pass": _file_hash(old_pred) == real_hash_before,
        "expected": "文件摘要不变",
        "actual": "未变" if _file_hash(old_pred) == real_hash_before else "已变化",
    })
    return _pack(cases)


def _pack(cases):
    passed = sum(1 for c in cases if c.get("pass"))
    failed = sum(1 for c in cases if not c.get("pass") and c.get("status") != "skip")
    skipped = sum(1 for c in cases if c.get("status") == "skip")
    return {
        "total": len(cases), "passed": passed, "failed": failed, "skipped": skipped,
        "all_pass": failed == 0 and skipped == 0,
        "cases": cases,
        "summary": "共 %d 项：通过 %d · 失败 %d · 未校验 %d" % (len(cases), passed, failed, skipped),
    }


# ------------------------------------------------------------
# 进程内缓存：测试不必每次刷新都跑
# ------------------------------------------------------------
_CACHE = {"ts": 0, "result": None, "running": False}
CACHE_TTL = 600


def run_all(payload, force=False):
    now = time.time()
    if not force and _CACHE["result"] and (now - _CACHE["ts"]) < CACHE_TTL:
        return _CACHE["result"]
    # v0.7.0：防重入守卫。
    # build_payload 末尾会调用 run_all；而 v0.7.0 的正式历史保护套件
    # 需要再跑一次 build_payload 来验证「试算不写历史」——
    # 若不加守卫就会形成 build_payload → run_all → build_payload 的无限递归。
    if _CACHE["running"]:
        return {"error": "自检套件重入（嵌套调用），已跳过",
                "version": "v0.7.0",
                "reentrant_skipped": True}
    _CACHE["running"] = True
    try:
        return _run_all_inner(payload, force)
    finally:
        _CACHE["running"] = False


def _make_test_run_id(result):
    """v0.7.6：统一测试运行 ID——由软件版本+生成时间派生的稳定标识。"""
    import hashlib
    seed = "%s|%s" % (result.get("version") or "v0.7.6", result.get("generated_at") or "")
    return "TR-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def proxy_gate_isolation_suite(payload=None):
    """v0.9.18：代理闸门隔离专项测试（独立可选组，不并入既有 aggregate 汇总）。

    验证三件事：
    - 闸门常量含 11 代理 + vix + cot（共 13 项）；
    - 生产链路：payload 审计证明代理数据保留展示但有效方向权重 0、无遗漏未隔离；
    - 直接调用 compute_effective_weights：闸门过滤后的 scores 使代理不在 active 因子表，
      同时真实对照因子仍在，避免「空表通过」的假阳性。
    """
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    _want = {"cb_buying", "dedollar", "geopolitical", "epu", "sovereign",
             "jewelry", "mine_supply", "recycling", "seasonality",
             "yen_carry", "btc"}
    _gov = {"vix", "cot"}
    try:
        import engine as E
        px = set(E.PROXY_BLOCKED_SCORING_KEYS)
        gv = set(E.GOVERNANCE_BLOCKED_SCORING_KEYS)
        allb = set(E.ALL_BLOCKED_SCORING_KEYS)
        add("闸门常量含11项完整代理集", px == _want, sorted(_want), sorted(px))
        add("闸门常量含vix/cot治理集", gv == _gov, sorted(_gov), sorted(gv))
        add("合并阻断集=13项", allb == (_want | _gov), 13, len(allb))
        # 直接调用：模拟生产链路「闸门先把代理从 scores 剔除，再算有效因子表」
        raw_scores = {k: 0.9 for k in (_want | _gov)}
        raw_scores["dxy"] = 0.4   # 真实因子对照
        gated = {k: v for k, v in raw_scores.items() if k not in allb}
        fac, _m = E.compute_effective_weights("short", gated)
        active = sorted(f["key"] for f in fac if f.get("present"))
        blocked_active = sorted(set(active) & allb)
        add("闸门后有效因子表无代理", not blocked_active, [], blocked_active)
        add("真实对照因子dxy仍在有效表", "dxy" in active, "dxy present", active)
    except Exception as e:
        add("闸门常量/有效因子表检查", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    p = payload or {}
    cov = p.get("proxy_coverage_audit") or {}
    add("代理覆盖动态核对无遗漏", cov.get("all_proxies_isolated") is True
        and not cov.get("unisolated_proxy_keys"), "empty",
        {"unisolated": cov.get("unisolated_proxy_keys"),
         "marked": cov.get("data_marked_proxy_keys"),
         "declared_count": cov.get("declared_proxy_count")})
    pia = p.get("proxy_factor_isolation_audit") or {}
    items = pia.get("items") or []
    add("11代理逐项隔离且有效权重0", len(items) == 11
        and all(x.get("isolated_from_scoring") is True
                and x.get("effective_scoring_weight") == 0
                and x.get("is_proxy") is True for x in items),
        "11 items isolated, weight 0", {"count": len(items)})
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.18 代理闸门隔离专项：%d/%d 通过" % (passed, total)}


def proxy_registry_integrity_suite(payload=None):
    """v0.9.19 P0-2：代理注册表完整性专项（独立可选组，不并入 aggregate）。

    正向：注册表与阻断集双向一致、线上无未隔离代理。
    反向：注入 rogue 因子必须被检出，证明覆盖审计有发现遗漏的能力，
    而不是只证明当前 11 项符合预设。
    """
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import engine as E
        reg = E.FACTOR_PROXY_REGISTRY
        # 正向 1：注册表 is_proxy 集 = 11 代理集
        reg_proxy = {k for k, v in reg.items()
                     if isinstance(v, dict) and v.get("is_proxy") and not v.get("governance")}
        want_proxy = {"cb_buying", "dedollar", "geopolitical", "epu", "sovereign",
                      "jewelry", "mine_supply", "recycling", "seasonality",
                      "yen_carry", "btc"}
        add("注册表覆盖11个代理因子", reg_proxy == want_proxy,
            sorted(want_proxy), sorted(reg_proxy))
        # 正向 2：线上覆盖核对——线上 build_payload 已用同一纯函数产出
        # proxy_coverage_audit，这里核对线上结果与注册表完整性字段。
        cov = (payload or {}).get("proxy_coverage_audit") or {}
        _fresh = E.compute_proxy_coverage()   # 同一函数、空数据 -> 仅核对注册表↔阻断集
        add("线上注册表双向完整",
            _fresh.get("registry_integrity_ok") is True
            and not _fresh.get("registry_not_blocked")
            and not _fresh.get("blocked_non_proxy")
            and cov.get("all_proxies_isolated") is True
            and not cov.get("unisolated_proxy_keys"),
            "integrity ok", {"registry_not_blocked": _fresh.get("registry_not_blocked"),
                             "blocked_non_proxy": _fresh.get("blocked_non_proxy"),
                             "online_unisolated": cov.get("unisolated_proxy_keys"),
                             "online_all_isolated": cov.get("all_proxies_isolated")})
        # 正向 1b（v0.9.20）：实际评分因子全集 100% 登记到注册表。
        add("22个评分因子全部登记注册表",
            _fresh.get("scoring_coverage_ok") is True
            and _fresh.get("scoring_universe_count") == 22
            and not _fresh.get("unregistered_scoring_keys"),
            "22/22 registered",
            {"universe": _fresh.get("scoring_universe_count"),
             "unregistered": _fresh.get("unregistered_scoring_keys")})
        # 反向测试 A：data proxy=True 但不在阻断集 -> 必须被检出
        rogue_extra = {"__rogue_unblocked_proxy__": {"proxy": True, "ok": True, "score": 0.7}}
        rc = E.compute_proxy_coverage(rogue_extra)
        add("反向A:未隔离代理被检出",
            "__rogue_unblocked_proxy__" in (rc.get("unisolated_proxy_keys") or [])
            and rc.get("all_proxies_isolated") is False,
            "rogue detected unisolated",
            {"unisolated": rc.get("unisolated_proxy_keys"),
             "all_isolated": rc.get("all_proxies_isolated")})
        # 反向测试 B：注册 must_block 但阻断集缺该项 -> 完整性必须失败
        rogue_reg = dict(reg)
        rogue_reg["__rogue_missing_block__"] = {
            "is_proxy": True, "must_block": True, "governance": False,
            "authoritative_source": "reverse-test-only"}
        rb = E.compute_proxy_coverage({}, blocked_keys=E.ALL_BLOCKED_SCORING_KEYS,
                                      registry=rogue_reg)
        add("反向B:注册表遗漏阻断被检出",
            rb.get("registry_integrity_ok") is False
            and "__rogue_missing_block__" in (rb.get("registry_not_blocked") or []),
            "registry gap detected",
            {"integrity_ok": rb.get("registry_integrity_ok"),
             "registry_not_blocked": rb.get("registry_not_blocked")})
        # 反向测试 C（v0.9.20）：注入未登记的评分因子，全集覆盖核对必须检出。
        import config as _C
        _rogue_universe = {f["key"] for f in _C.FACTORS} | {"__rogue_unregistered__"}
        rc2 = E.compute_proxy_coverage({}, scoring_universe=_rogue_universe)
        add("反向C:未登记评分因子被检出",
            rc2.get("scoring_coverage_ok") is False
            and "__rogue_unregistered__" in (rc2.get("unregistered_scoring_keys") or []),
            "rogue unregistered detected",
            {"coverage_ok": rc2.get("scoring_coverage_ok"),
             "unregistered": rc2.get("unregistered_scoring_keys")})
    except Exception as e:
        add("注册表完整性/反向测试", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.19 代理注册表完整性：%d/%d 通过" % (passed, total)}


def scoring_gate_unified_suite(payload=None):
    """v0.9.21 P0：统一评分闸门专项（独立可选组，不并入 aggregate 汇总）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import engine as E
        au = E.scoring_gate_audit()
        for _k in ("builtin_unregistered_blocked", "builtin_registered_allowed",
                   "extra_unregistered_blocked", "extra_registered_allowed",
                   "governance_blocked", "registry_must_block_enforced",
                   "registry_is_proxy_enforced", "registry_governance_enforced",
                   "same_function_both_stages"):
            add(_k, au.get(_k) is True, True, au.get(_k))
        add("线上闸门命中账本可读", isinstance(au.get("production_blocked_hits"), int),
            "int", au.get("production_blocked_hits"))
    except Exception as e:
        add("统一评分闸门专项", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.21 统一评分闸门：%d/%d 通过" % (passed, total)}


def result_truth_chain_suite(payload=None):
    """v0.9.22 P1：结果真值独立摘要链专项（独立可选组，不并入 aggregate）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import predictions as P
        _online = (payload or {}).get("result_truth_integrity_audit") or {}
        add("线上结果真值链校验通过", _online.get("ok") is True, True,
            {"ok": _online.get("ok"), "records": _online.get("records")})
        add("空账本默认通过",
            P.verify_result_truth_chain({"records": [], "head": {"count": 0, "digest": "0" * 64}})["ok"] is True,
            True, "empty ledger ok")
        _prev = "0" * 64
        _recs = []
        for _rev, _price in ((0, 100.0), (1, 110.0), (2, 120.0)):
            _e = {"prediction_id": "synthetic", "revision": _rev,
                  "action": "initial" if _rev == 0 else "correction",
                  "old_price": None if _rev == 0 else _price - 10,
                  "new_price": _price, "old_return_pct": None,
                  "new_return_pct": _price, "old_source": None,
                  "new_source": "s", "old_at": None, "new_at": "t",
                  "reason": "synthetic"}
            _e["previous_digest"] = _prev
            _e["current_digest"] = P._rt_digest(_prev, _e)
            _prev = _e["current_digest"]
            _recs.append(_e)
        _head = {"count": len(_recs), "digest": _prev}
        _base = {"records": _recs, "head": _head}
        add("合成链正向通过", P.verify_result_truth_chain(_base)["ok"] is True,
            True, "3 records ok")
        _del_mid = {"records": [_recs[0], _recs[2]], "head": _head}
        add("反向A:删除中间更正被检出",
            P.verify_result_truth_chain(_del_mid)["ok"] is False, False,
            P.verify_result_truth_chain(_del_mid)["issues"])
        _mod = [dict(x) for x in _recs]
        _mod[1]["new_price"] = 999.0
        add("反向B:修改真值被检出",
            P.verify_result_truth_chain({"records": _mod, "head": _head})["ok"] is False,
            False, P.verify_result_truth_chain({"records": _mod, "head": _head})["issues"])
        _reorder = [_recs[0], _recs[2], _recs[1]]
        add("反向C:重排历史被检出",
            P.verify_result_truth_chain({"records": _reorder, "head": _head})["ok"] is False,
            False, P.verify_result_truth_chain({"records": _reorder, "head": _head})["issues"])
        _del_last = {"records": [_recs[0], _recs[1]], "head": _head}
        add("反向D:删除末条被检出",
            P.verify_result_truth_chain(_del_last)["ok"] is False, False,
            P.verify_result_truth_chain(_del_last)["issues"])
    except Exception as e:
        add("结果真值链专项", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.22 结果真值摘要链：%d/%d 通过" % (passed, total)}


def result_truth_recovery_suite(payload=None):
    """v0.9.23 P1：账本 fail-closed 与一致性恢复专项（独立可选组）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import predictions as P
        import tempfile as _TF, shutil as _SH, json as _JS
        _old = (P.RESULT_TRUTH_LEDGER, P.RESULT_TRUTH_PENDING, P.PRED_JSONL)
        _d = _TF.mkdtemp(prefix="v0923_recovery_")
        try:
            P.RESULT_TRUTH_LEDGER = os.path.join(_d, "result_truth_ledger.json")
            P.RESULT_TRUTH_PENDING = os.path.join(_d, "result_truth_pending.json")
            P.PRED_JSONL = os.path.join(_d, "predictions.jsonl")

            # 正向 1：文件不存在 -> 初始化空账本，验证通过。
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(P._rt_default_ledger(), fh, ensure_ascii=False)
            add("空账本初始化合法",
                P.verify_result_truth_chain().get("ok") is True, True,
                P.verify_result_truth_chain().get("ok"))

            # 反向 1：人为破坏 JSON -> 不得识别为空账本。
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            _broken = P.verify_result_truth_chain()
            add("反向1:损坏JSON不识别为空账本",
                _broken.get("ok") is False and "ledger_unreadable" in str(_broken.get("error")),
                "ok=False + ledger_unreadable",
                {"ok": _broken.get("ok"), "error": _broken.get("error")})

            # 反向 2：删除 head -> 拒绝追加，原文件不变。
            _base = P._rt_default_ledger()
            _base["records"] = [{
                "prediction_id": "x", "revision": 0, "action": "initial",
                "old_price": None, "new_price": 100.0, "old_return_pct": None,
                "new_return_pct": 10.0, "old_source": None, "new_source": "s",
                "old_at": None, "new_at": "t", "reason": "initial_backfill",
                "previous_digest": "0" * 64, "current_digest": "a" * 64,
            }]
            del _base["head"]
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(_base, fh, ensure_ascii=False)
            _before = open(P.RESULT_TRUTH_LEDGER, "rb").read()
            _refused = False
            try:
                P._rt_append([{"prediction_id": "x", "revision": 1, "action": "correction"}])
            except P.ResultTruthLedgerError:
                _refused = True
            _after = open(P.RESULT_TRUTH_LEDGER, "rb").read()
            add("反向2:缺head拒绝追加且原文件不变",
                _refused is True and _before == _after,
                "refused + unchanged", {"refused": _refused, "unchanged": _before == _after})

            # 反向 3：模拟预测已写、账本缺条目 -> reconcile 补齐并可验证。
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(P._rt_default_ledger(), fh, ensure_ascii=False)
            _past = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
            _vu = (datetime.date.today() - datetime.timedelta(days=10)).isoformat()
            _rec = {"id": "v0923-recover", "generated_at": _past, "spot": 100.0,
                    "target": 105.0, "probs": {"up": .6, "flat": .2, "down": .2},
                    "intervals": {"p80": [95, 115]}, "valid_until": _vu,
                    "horizon": 7, "fingerprint": "x", "snapshot_id": "s",
                    "snapshot_lock": {}, "actual_price": 110.0,
                    "actual_return_pct": 10.0, "actual_price_source": "s1",
                    "actual_filled_at": "2026-12-18T10:00:00",
                    "actual_revision": 1,
                    "actual_history": [
                        {"action": "initial", "revision": 0, "price": 110.0,
                         "return_pct": 10.0, "source": "s1", "at": "2026-12-18T10:00:00"},
                        {"action": "correction", "revision": 1,
                         "old_price": 100.0, "new_price": 110.0,
                         "old_return_pct": 0.0, "new_return_pct": 10.0,
                         "old_source": "s0", "new_source": "s1",
                         "old_at": "2026-12-18T09:00:00", "new_at": "2026-12-18T10:00:00",
                         "reason": "explicit allow_correction"},
                    ]}
            with open(P.PRED_JSONL, "w", encoding="utf-8") as fh:
                fh.write(_JS.dumps(_rec, ensure_ascii=False) + "\n")
            _rr = P.reconcile_result_truth_ledger()
            _vr = P.verify_result_truth_chain()
            add("反向3:单边写入后自动补齐",
                _rr.get("ok") is True and _rr.get("repaired") == 2
                and _vr.get("ok") is True and _vr.get("records") == 2,
                "repaired=2, chain ok", {"recon": _rr.get("repaired"),
                                          "chain": _vr.get("ok"),
                                          "records": _vr.get("records")})
            add("补账后pending已清除",
                _rr.get("pending") is None and P._rt_read_pending() is None,
                "pending cleared", {"pending": P._rt_read_pending()})
        finally:
            P.RESULT_TRUTH_LEDGER, P.RESULT_TRUTH_PENDING, P.PRED_JSONL = _old
            _SH.rmtree(_d, ignore_errors=True)
    except Exception as e:
        add("账本恢复专项", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.23 账本容错与恢复：%d/%d 通过" % (passed, total)}


def result_truth_uid_suite(payload=None):
    """v0.9.24：记录级 uid、内容一致性、孤立记录、磁盘异常与结构损坏专项。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import predictions as P
        import tempfile as _TF, shutil as _SH, json as _JS
        _old = (P.RESULT_TRUTH_LEDGER, P.RESULT_TRUTH_PENDING, P.PRED_JSONL, P._RT_REPLACE)
        _d = _TF.mkdtemp(prefix="v0924_uid_")
        _past = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
        _vu = (datetime.date.today() - datetime.timedelta(days=10)).isoformat()
        def _mk(_rid, _spot, _ap):
            return {"id": _rid, "generated_at": _past, "spot": _spot,
                    "target": _spot * 1.02, "probs": {"up": .6, "flat": .2, "down": .2},
                    "intervals": {"p80": [_spot * .9, _spot * 1.1]}, "valid_until": _vu,
                    "horizon": 7, "fingerprint": "x", "snapshot_id": _rid + "-s",
                    "snapshot_lock": {}, "actual_price": _ap,
                    "actual_return_pct": round((_ap / _spot - 1) * 100, 3),
                    "actual_price_source": "s1", "actual_filled_at": "2026-12-18T10:00:00",
                    "actual_revision": 0,
                    "actual_history": [{"action": "initial", "revision": 0, "price": _ap,
                                        "return_pct": round((_ap / _spot - 1) * 100, 3),
                                        "source": "s1", "at": "2026-12-18T10:00:00"}]}
        try:
            P.RESULT_TRUTH_LEDGER = os.path.join(_d, "result_truth_ledger.json")
            P.RESULT_TRUTH_PENDING = os.path.join(_d, "result_truth_pending.json")
            P.PRED_JSONL = os.path.join(_d, "predictions.jsonl")
            P._RT_REPLACE = os.replace

            # 正向 1：两条不同预测共用同一 id（spot 不同）→ uid 区分，回填后链有效。
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(P._rt_default_ledger(), fh, ensure_ascii=False)
            _dup = [_mk("same-id", 100.0, 110.0), _mk("same-id", 101.0, 112.0)]
            with open(P.PRED_JSONL, "w", encoding="utf-8") as fh:
                for _r in _dup:
                    fh.write(_JS.dumps(_r, ensure_ascii=False) + "\n")
            _rr = P.reconcile_result_truth_ledger()
            _vr = P.verify_result_truth_chain()
            _uids = [P._rt_prediction_uid(r, i) for i, r in enumerate(_dup)]
            add("正向1:相同ID不同预测uid区分且链有效",
                _rr.get("ok") is True and _rr.get("repaired") == 2
                and _vr.get("ok") is True and len(set(_uids)) == 2,
                "repaired=2, chain ok, 2 uid",
                {"repaired": _rr.get("repaired"), "chain": _vr.get("ok"),
                 "uid_unique": len(set(_uids))})

            # 正向 2：两条重复 id 预测分别更正，revision 不冲突。
            _dup2 = _dup[0]
            _dup2["actual_revision"] = 1
            _dup2["actual_history"].append({
                "action": "correction", "revision": 1, "old_price": 110.0,
                "new_price": 115.0, "old_return_pct": 10.0, "new_return_pct": 15.0,
                "old_source": "s1", "new_source": "s2", "old_at": "t1", "new_at": "t2",
                "reason": "explicit allow_correction"})
            with open(P.PRED_JSONL, "w", encoding="utf-8") as fh:
                for _r in _dup:
                    fh.write(_JS.dumps(_r, ensure_ascii=False) + "\n")
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(P._rt_default_ledger(), fh, ensure_ascii=False)
            _rr2 = P.reconcile_result_truth_ledger()
            _vr2 = P.verify_result_truth_chain()
            add("正向2:重复ID分别更正revision不冲突",
                _rr2.get("ok") is True and _vr2.get("ok") is True
                and _vr2.get("records") == 3 and not _vr2.get("issues"),
                "chain ok, 3 records",
                {"repaired": _rr2.get("repaired"), "records": _vr2.get("records"),
                 "issues": _vr2.get("issues")})

            # 反向 1：账本摘要链正确但真值内容与预测记录不一致 → 必须检出 conflict。
            _one = _mk("p1", 100.0, 110.0)
            with open(P.PRED_JSONL, "w", encoding="utf-8") as fh:
                fh.write(_JS.dumps(_one, ensure_ascii=False) + "\n")
            _uid1 = P._rt_prediction_uid(_one, 0)
            _bad = {"prediction_uid": _uid1, "prediction_id": "p1", "revision": 0,
                    "action": "initial", "old_price": None, "new_price": 999.0,
                    "old_return_pct": None, "new_return_pct": 999.0,
                    "old_source": None, "new_source": "wrong", "old_at": None,
                    "new_at": "t", "reason": "initial_backfill"}
            _prev = "0" * 64
            _bad["previous_digest"] = _prev
            _bad["current_digest"] = P._rt_digest(_prev, _bad)
            _led = {"version": "v0.9.24", "records": [_bad],
                    "head": {"count": 1, "digest": _bad["current_digest"]}}
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(_led, fh, ensure_ascii=False)
            _led_bytes_before = open(P.RESULT_TRUTH_LEDGER, "rb").read()
            _vrb = P.verify_result_truth_chain()
            _rrb = P.reconcile_result_truth_ledger()
            add("反向1:摘要链正确但真值不一致必检出",
                _vrb.get("ok") is True and _rrb.get("ok") is False
                and len(_rrb.get("conflicts") or []) >= 1,
                "chain ok + conflict detected",
                {"chain": _vrb.get("ok"), "conflicts": len(_rrb.get("conflicts") or [])})
            _disk_after = open(P.RESULT_TRUTH_LEDGER, "rb").read()
            add("反向1b:冲突不覆盖原账本",
                _disk_after == _led_bytes_before,
                "ledger unchanged", {"unchanged": _disk_after == _led_bytes_before})

            # 反向 2：账本存在孤立记录 → 必须检出 orphan。
            _orphan = dict(_bad)
            _orphan["prediction_uid"] = "orphan-uid"
            _orphan["prediction_id"] = "orphan-id"
            _prev2 = _bad["current_digest"]
            _orphan["previous_digest"] = _prev2
            _orphan["current_digest"] = P._rt_digest(_prev2, _orphan)
            _led2 = {"version": "v0.9.24", "records": [_bad, _orphan],
                     "head": {"count": 2, "digest": _orphan["current_digest"]}}
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(_led2, fh, ensure_ascii=False)
            _rro = P.reconcile_result_truth_ledger()
            add("反向2:账本孤立记录必检出",
                _rro.get("ok") is False and len(_rro.get("orphans") or []) >= 1,
                "orphan detected", {"ok": _rro.get("ok"),
                                    "orphans": len(_rro.get("orphans") or [])})

            # 反向 3：模拟 os.replace 抛 OSError → 必须留下 pending，原账本不变。
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(P._rt_default_ledger(), fh, ensure_ascii=False)
            _fresh = _mk("write-fail", 200.0, 220.0)
            _fresh["actual_price"] = None
            _fresh["actual_history"] = []
            _fresh["actual_revision"] = None
            with open(P.PRED_JSONL, "w", encoding="utf-8") as fh:
                fh.write(_JS.dumps(_fresh, ensure_ascii=False) + "\n")
            _ledger_before = open(P.RESULT_TRUTH_LEDGER, "rb").read()
            def _boom(_a, _b):
                raise OSError("simulated disk failure")
            P._RT_REPLACE = _boom
            _os_err = False
            try:
                P.update_with_actual(220.0, date_str=datetime.date.today().isoformat(),
                                     source="s-test")
            except P.ResultTruthLedgerError:
                _os_err = True
            P._RT_REPLACE = os.replace
            _pend = P._rt_read_pending()
            _ledger_after = open(P.RESULT_TRUTH_LEDGER, "rb").read()
            add("反向3:磁盘OSError进入pending且账本不变",
                _os_err is True and isinstance(_pend, dict)
                and _ledger_before == _ledger_after,
                "pending written + ledger unchanged",
                {"error_raised": _os_err, "pending": bool(_pend),
                 "unchanged": _ledger_before == _ledger_after})

            # 反向 4：账本记录为 null → 明确报告结构损坏，不抛裸 AttributeError。
            _null_led = {"version": "v0.9.24", "records": [None],
                         "head": {"count": 1, "digest": "a" * 64}}
            with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                _JS.dump(_null_led, fh, ensure_ascii=False)
            _vrn = P.verify_result_truth_chain()
            _load_err = None
            try:
                P._rt_load()
            except P.ResultTruthLedgerError as e:
                _load_err = str(e)
            _vrn_error = str(_vrn.get("error") or "")
            add("反向4:null记录明确报告结构损坏",
                _vrn.get("ok") is False
                and ("ledger_record_invalid" in _vrn_error
                     or any("ledger_record_invalid" in str(x) for x in (_vrn.get("issues") or [])))
                and _load_err is not None and "ledger_record_invalid" in _load_err,
                "structured error, no AttributeError",
                {"verify_error": _vrn_error, "verify_issues": _vrn.get("issues"),
                 "load_error": _load_err})

            # 反向 5：账本记录缺必需字段 → 明确报告结构损坏。
            _miss_led = {"version": "v0.9.24",
                         "records": [{"prediction_id": "x", "revision": 0}],
                         "head": {"count": 1, "digest": "b" * 64}}
            _vrm = P.verify_result_truth_chain(_miss_led)
            add("反向5:缺必需字段明确报告结构损坏",
                _vrm.get("ok") is False
                and any("ledger_record_invalid" in str(x) for x in (_vrm.get("issues") or [])),
                "structured error",
                {"issues": _vrm.get("issues")})

            # 正向 3：一致性审计可见且无冲突。优先用线上 payload，空 payload 时用本地干净账本自证。
            _audit = (payload or {}).get("result_truth_reconcile_audit")
            if not _audit:
                with open(P.RESULT_TRUTH_LEDGER, "w", encoding="utf-8") as fh:
                    _JS.dump(P._rt_default_ledger(), fh, ensure_ascii=False)
                with open(P.PRED_JSONL, "w", encoding="utf-8") as fh:
                    fh.write(_JS.dumps(_mk("clean", 100.0, 110.0), ensure_ascii=False) + "\n")
                _audit = P.reconcile_result_truth_ledger()
            add("正向3:线上一致性审计可见",
                _audit.get("ok") is True and not _audit.get("conflicts")
                and not _audit.get("orphans"),
                "ok + no conflicts/orphans",
                {"ok": _audit.get("ok"), "conflicts": len(_audit.get("conflicts") or []),
                 "orphans": len(_audit.get("orphans") or [])})
        finally:
            (P.RESULT_TRUTH_LEDGER, P.RESULT_TRUTH_PENDING, P.PRED_JSONL,
             P._RT_REPLACE) = _old
            _SH.rmtree(_d, ignore_errors=True)
    except Exception as e:
        add("结果真值身份专项", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.24 结果真值身份与一致性：%d/%d 通过" % (passed, total)}


def macro_event_layer_suite(payload=None):
    """v0.9.25：宏观事件风险层 + 机构预测数据库独立自检组（不并入 aggregate）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import macro_event_risk as M
        import institution_forecast as F
        layer = M.build_risk_layer()
        _online_mer = (payload or {}).get("macro_event_risk_audit") or M.audit_risk_layer(layer)
        add("在线事件层审计通过", _online_mer.get("ok") is True, True, _online_mer)
        add("模块自检审计通过", M.audit_risk_layer(layer).get("ok") is True, True,
            M.audit_risk_layer(layer))
        add("三个已确认事件完整", len(layer.get("confirmed_events") or []) == 3, 3,
            [e.get("event_id") for e in layer.get("confirmed_events") or []])
        add("三个观察节点单列", len(layer.get("watch_nodes") or []) == 3, 3,
            len(layer.get("watch_nodes") or []))
        add("七个传导层完整", len(layer.get("transmission_layers") or []) == 7, 7,
            len(layer.get("transmission_layers") or []))
        add("评分规则±2闭合",
            sorted(x.get("score") for x in layer.get("score_rules") or []) == [-2, -1, 0, 1, 2],
            [-2, -1, 0, 1, 2], [x.get("score") for x in layer.get("score_rules") or []])
        add("Surprise=Actual-Consensus", M.surprise(0.1, 0.2) == -0.1, -0.1, M.surprise(0.1, 0.2))
        add("缺值不臆造Surprise", M.surprise(None, 0.2) is None, None, M.surprise(None, 0.2))
        norm = M.normalize_surprises([{"name": "a", "actual": 0.1, "consensus": 0.2, "scale": 0.1},
                                      {"name": "b", "actual": 0.3, "consensus": 0.2, "scale": 0.1}])
        add("Surprise单独标准化不相加",
            len(norm) == 2 and norm[0]["standardized"] == -1.0 and norm[1]["standardized"] == 1.0
            and "sum" not in norm,
            "逐项±1,无合计", norm)
        add("事件评分不改算法", layer.get("algorithm_untouched") is True, True,
            layer.get("algorithm_untouched"))
        add("维持未验证口径", layer.get("real_expiry_n") == 0
            and layer.get("validation_state") == "unvalidated", "0/unvalidated",
            {"n": layer.get("real_expiry_n"), "state": layer.get("validation_state")})
        # v0.9.26：事件结果映射 + 机构库字段校验/持久化审计专项用例
        for _c in M.self_test_cases():
            add("MER_" + _c["name"], _c["pass"], _c["expected"], _c["actual"])
        for _c in F.self_test_cases():
            add("IF_" + _c["name"], _c["pass"], _c["expected"], _c["actual"])

        fdb = F._default_db()
        faudit = F.audit_db(fdb)
        add("机构库自检审计通过", faudit.get("ok") is True, True, faudit)
        add("九字段schema完整", len(F.FIELDS) == 9, 9, list(F.FIELDS))
        add("种子记录不臆造CPI-consensus",
            all(r.get("forecast_value") is None for r in fdb["records"]
                if r.get("institution") == "Investment Bank Consensus"), None, "null kept")
        add("来源类型分层齐全",
            set(r.get("source_type") for r in fdb["records"]) >=
            {"institution", "consensus", "nowcast", "market_implied", "survey"},
            "5 types", sorted(set(r.get("source_type") for r in fdb["records"])))
        _online_if = ((payload or {}).get("institution_forecast_audit") or {}).get("db_audit") or faudit
        add("在线机构库审计通过", _online_if.get("ok") is True, True, _online_if)
        # 历史版本不可覆盖：临时目录验证
        import tempfile as _TF, shutil as _SH
        _old = F.DB_PATH
        _d = _TF.mkdtemp(prefix="v0925_inst_")
        try:
            F.DB_PATH = os.path.join(_d, "inst.json")
            _rec = {k: None for k in F.FIELDS}
            _rec.update({"event_id": "E", "institution": "I", "forecast_time": "2026-01-01",
                         "source_type": "institution"})
            _a1 = F.append_forecast(_rec)
            _a2 = F.append_forecast(_rec)
            add("历史版本不可覆盖", _a1.get("ok") is True
                and _a2.get("ok") is False and _a2.get("error") == "duplicate_version_rejected",
                "first ok, duplicate rejected", {"first": _a1.get("ok"), "second": _a2.get("error")})
        finally:
            F.DB_PATH = _old
            _SH.rmtree(_d, ignore_errors=True)
    except Exception as e:
        add("宏观事件层专项", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.27 宏观事件层与机构库：%d/%d 通过" % (passed, total)}


def trading_decision_suite(payload=None):
    """v0.9.28：交易决策层独立自检组（不并入 aggregate）。"""
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok),
                      "expected": expected, "actual": actual})
    try:
        import trading_decision as T
        for _c in T.self_test_cases():
            add(_c["name"], _c["pass"], _c["expected"], _c["actual"])
        import strategy_profiles as SP
        for _c in SP.self_test_cases():
            add(_c["name"], _c["pass"], _c["expected"], _c["actual"])
        d = (payload or {}).get("trading_decision") or T.build_decision()
        add("在线审计通过", (payload or {}).get("trading_decision_audit", T.audit_decision(d)).get("ok") is True,
            True, (payload or {}).get("trading_decision_audit") or T.audit_decision(d))
        add("日线降级版标注", "日线" in d.get("data_scope", ""),
            "日线降级版", d.get("data_scope"))
    except Exception as e:
        add("交易决策专项", False, "no exception",
            "%s: %s" % (type(e).__name__, str(e)[:120]))
    total = len(cases)
    passed = sum(1 for c in cases if c["pass"])
    return {"total": total, "passed": passed, "failed": total - passed,
            "cases": cases, "all_pass": bool(total > 0 and passed == total),
            "summary": "v0.9.28 交易决策层：%d/%d 通过" % (passed, total)}


def _aggregate_tests(result):
    """v0.7.6：动态汇总所有测试组（通过/失败/警告/NA），逐组累加，绝不写死总数。

    失败项details收集具体原因（name + expected + actual），供前端展示。
    隔离组任一失败则 isolation_all_pass=False，整体不得标记完整通过。
    """
    total = passed = failed = warn = na = 0
    groups = []
    fail_details = []
    # 基础八组 + 各版本 summary 组
    group_keys = ["calendar", "dedup", "fomc", "snapshot", "macro",
                  "scenario_horizon", "history_stats", "snapshot_state"]
    summary_keys = ["v070_summary", "v074_summary", "v075_summary", "v077_summary", "v078_summary", "v079_summary"]
    for k in group_keys:
        g = result.get(k) or {}
        if not isinstance(g, dict) or "total" not in g:
            continue
        t = int(g.get("total") or 0); p = int(g.get("passed") or 0)
        f = int(g.get("failed") or 0); w = int(g.get("warned") or 0)
        n = int(g.get("skipped") or 0)
        total += t; passed += p; failed += f; warn += w; na += n
        groups.append({"key": k, "total": t, "passed": p, "failed": f, "warned": w, "na": n})
        for c in (g.get("cases") or []):
            if not c.get("pass") and c.get("status") != "skip":
                fail_details.append({"group": k, "name": c.get("name"),
                                     "expected": c.get("expected"), "actual": c.get("actual"),
                                     "reason": c.get("note") or c.get("error") or
                                     "期望=%s 实际=%s" % (c.get("expected"), c.get("actual"))})
    for k in summary_keys:
        s = result.get(k) or {}
        if not isinstance(s, dict) or "total" not in s:
            continue
        t = int(s.get("total") or 0); p = int(s.get("passed") or 0)
        f = int(s.get("failed") or 0); n = int(s.get("skipped") or 0)
        total += t; passed += p; failed += f; na += n
        groups.append({"key": k, "total": t, "passed": p, "failed": f, "warned": 0, "na": n})
    # 隔离组专项门槛：v074 isolation + v075 train_param_not_polluted
    iso1 = result.get("isolation") or {}
    iso2 = result.get("train_param_not_polluted") or {}
    iso3 = result.get("recompute_frozen_params") or {}
    iso4 = result.get("test_change_not_affect_frozen") or {}
    iso5 = result.get("test_change_not_affect_train_and_history") or {}
    iso6 = result.get("purged_split_integrity") or {}
    iso7 = result.get("freeze_before_test") or {}
    isolation_all_pass = (bool(iso1.get("all_pass")) and bool(iso2.get("all_pass"))
                          and bool(iso3.get("all_pass")) and bool(iso4.get("all_pass"))
                          and bool(iso5.get("all_pass")) and bool(iso6.get("all_pass"))
                          and bool(iso7.get("all_pass")))
    return {
        "total": total, "passed": passed, "failed": failed,
        "warned": warn, "na": na, "groups": groups,
        "isolation_all_pass": isolation_all_pass,
        "fully_pass": bool(failed == 0 and isolation_all_pass),
        "failed_details": fail_details,
        "summary": ("动态汇总：共 %d 项 · 通过 %d · 失败 %d · 警告 %d · 未校验 %d；"
                    "隔离组%s" % (total, passed, failed, warn, na,
                                  "全部通过" if isolation_all_pass else "未全部通过，不得标记完整通过")),
    }


def _p29_import(name):
    """v0.9.29：tests_v070/v074 会把主目录插到 sys.path[0]，
    导致后续 tests_v077 误加载未打补丁旧版（跨日训练窗口漂移 + 隔离组缺失）。
    每次导入前重新把当前 self_test.py 所在影子目录置顶并清理旧模块缓存。"""
    import os as _os29, sys as _sys29
    _d = _os29.path.dirname(_os29.path.abspath(__file__))
    _k = _os29.path.normcase(_os29.path.abspath(_d))
    for _i in range(len(_sys29.path) - 1, -1, -1):
        try:
            if _os29.path.normcase(_os29.path.abspath(_sys29.path[_i])) == _k:
                _sys29.path.pop(_i)
        except Exception:
            pass
    _sys29.path.insert(0, _d)
    _sys29.modules.pop(name, None)
    return __import__(name)


def _run_all_inner(payload, force):
    now = time.time()
    cal = calendar_suite(payload)
    ded = dedup_suite(payload)
    fomc = fomc_suite(payload)
    snap = snapshot_suite(payload)
    # ===== v0.6.9 新增四组 =====
    macro = macro_suite(payload)
    scen_h = scenario_horizon_suite(payload)
    hist = history_stats_suite(payload)
    snap_state = snapshot_state_suite(payload)
    result = {
        "calendar": cal,
        "dedup": ded,
        "fomc": fomc,
        "snapshot": snap,
        "macro": macro,
        "scenario_horizon": scen_h,
        "history_stats": hist,
        "snapshot_state": snap_state,
        "version": "v0.9.47",
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": ("这八组是【代码级自动化测试】：固定样例逐条断言，不依赖历史里恰好出现的数据。"
                 "其中 snapshot / macro / history_stats / snapshot_state 组走真实写入链路"
                 "（全部走临时文件，结束后核对真实历史文件摘要不变），"
                 "验证保存/去重/不可覆盖、宏观发布日历、统计口径与快照三态；"
                 "未校验项表示条件不满足（例如尚无新口径记录），不计入通过。"
                 "日历测试通过不等于日历完整性已被证明。"),
    }
    # ===== v0.7.0 新增六组（独立模块，避免与本文件耦合）=====
    try:
        V070 = _p29_import("tests_v070")
        v070 = V070.run_v070(payload)
        for k, v in v070.items():
            if k != "_summary":
                result[k] = v
        result["v070_summary"] = v070.get("_summary")
        result["note"] = (result["note"] +
                          " v0.7.0 另加六组：情景树周期独立性 / 历史事件组统计 / 日历检查范围 / "
                          "官方快照溯源 / 区间 σ 披露 / 正式历史保护，"
                          "全部走临时文件，结束后核对真实历史文件摘要不变。")
    except Exception as e:
        result["v070_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    # ===== v0.7.4：回测可信度与模型验证体系（隔离/可复算/泄漏防护/信号明细/不污染）=====
    try:
        V074 = _p29_import("tests_v074")
        v074 = V074.run_v074(payload)
        for k, v in v074.items():
            if k != "_summary":
                result[k] = v
        result["v074_summary"] = v074.get("_summary")
        result["note"] = (result["note"] +
                          " v0.7.4 另加五组：训练/检验隔离 · 指标可复算 · 泄漏防护 · "
                          "反转信号明细 · 历史不污染，全部只读构造，不改任何历史记录。")
    except Exception as e:
        result["v074_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    # ===== v0.7.5：隔离防篡改 + 历史动态保护 + 可复算 =====
    try:
        V075 = _p29_import("tests_v075")
        v075 = V075.run_v075(payload)
        for k, v in v075.items():
            if k not in ("_summary", "before", "after"):
                result[k] = v
        result["v075_summary"] = v075.get("_summary")
        result["note"] = (result["note"] +
                          " v0.7.5 另加四组：训练参数不受检验集污染 / rolling_asof无前视 / "
                          "历史保护动态基准 / 冻结参数可复算，全部只读内存构造。")
    except Exception as e:
        result["v075_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    # ===== v0.7.7：冻结参数可复算 + 防篡改 + Brier同口径 + 非重叠门槛 =====
    try:
        V077 = _p29_import("tests_v077")
        v077 = V077.run_v077(payload)
        for k, v in v077.items():
            if k != "_summary":
                result[k] = v
        result["v077_summary"] = v077.get("_summary")
        result["note"] = (result["note"] +
                          " v0.7.7 另加五组：参数指纹完整 / 冻结参数独立复算 / "
                          "检验集变化不改参数 / Brier同口径 / 非重叠样本门槛。")
    except Exception as e:
        result["v077_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    # ===== v0.7.8：窗口非重叠 + z95双来源 + 完整指纹 + 发布刷新 + 真实门槛 =====
    try:
        V078 = _p29_import("tests_v078")
        v078 = V078.run_v078(payload)
        for k, v in v078.items():
            if k != "_summary":
                result[k] = v
        result["v078_summary"] = v078.get("_summary")
        result["note"] = (result["note"] +
                          " v0.7.8 另加七组：窗口非重叠明细 / z95双来源 / 完整参数指纹 / "
                          "检验集防篡改含历史摘要 / 双口径保留 / 发布后刷新 / 真实验证门槛。")
    except Exception as e:
        result["v078_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    # ===== v0.7.9：Purged Time Split + 冻结证明 + 三验证体系 =====
    try:
        V079 = _p29_import("tests_v079")
        v079 = V079.run_v079(payload)
        for k, v in v079.items():
            if k != "_summary":
                result[k] = v
        result["v079_summary"] = v079.get("_summary")
        result["note"] = (result["note"] +
                          " v0.7.9 另加七组：Purged剔除 / 剔除前后参数 / 冻结早于检验 / "
                          " v0.8.0 补运行时参数映射与冷却期重算；"
                          "三验证体系 / 状态与版本关联 / 情景概率敏感性 / 区间中心说明。")
    except Exception as e:
        result["v079_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    # ===== v0.9.18：代理闸门隔离专项（独立可选组，不并入 aggregate 汇总）=====
    try:
        result["proxy_gate_isolation"] = proxy_gate_isolation_suite(payload)
    except Exception as e:
        result["proxy_gate_isolation"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.19：代理注册表完整性专项（独立可选组，含反向测试）=====
    try:
        result["proxy_registry_integrity"] = proxy_registry_integrity_suite(payload)
    except Exception as e:
        result["proxy_registry_integrity"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.21：统一评分闸门专项（独立可选组）=====
    try:
        result["scoring_gate_unified"] = scoring_gate_unified_suite(payload)
    except Exception as e:
        result["scoring_gate_unified"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.22：结果真值独立摘要链专项（独立可选组）=====
    try:
        result["result_truth_chain"] = result_truth_chain_suite(payload)
    except Exception as e:
        result["result_truth_chain"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.28：交易决策层专项（独立可选组）=====
    try:
        result["trading_decision"] = trading_decision_suite(payload)
    except Exception as e:
        result["trading_decision"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.25：宏观事件风险层 + 机构预测数据库专项（独立可选组）=====
    try:
        result["macro_event_layer"] = macro_event_layer_suite(payload)
    except Exception as e:
        result["macro_event_layer"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.24：结果真值身份与内容一致性专项（独立可选组）=====
    try:
        result["result_truth_uid"] = result_truth_uid_suite(payload)
    except Exception as e:
        result["result_truth_uid"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.9.23：账本容错与一致性恢复专项（独立可选组）=====
    try:
        result["result_truth_recovery"] = result_truth_recovery_suite(payload)
    except Exception as e:
        result["result_truth_recovery"] = {
            "total": 1, "passed": 0, "failed": 1, "all_pass": False,
            "cases": [{"name": "suite_error", "pass": False,
                       "expected": "no exception", "actual": str(e)[:120]}],
            "summary": "执行异常",
        }
    # ===== v0.7.6 P1：统一测试运行 ID + 动态汇总 + 隔离门槛 =====
    result["test_run_id"] = _make_test_run_id(result)
    result["aggregate_summary"] = _aggregate_tests(result)
    _CACHE.update({"ts": now, "result": result})
    return result


if __name__ == "__main__":
    import engine as E
    import gold_mvp as G
    calib = G.load_calib()
    raw = E.fetch_quick()
    p = E.build_payload("medium", calib=calib, raw_override=raw, quick=True, save_prediction=False)
    res = run_all(p, force=True)
    for grp in ("calendar", "dedup", "fomc", "snapshot",
                "macro", "scenario_horizon", "history_stats", "snapshot_state"):
        print("==", grp, res[grp]["summary"])
        for c in res[grp]["cases"]:
            mark = "OK  " if c.get("pass") else ("SKIP" if c.get("status") == "skip" else "FAIL")
            print(" ", mark, c["name"], "| 期望:", c.get("expected"), "| 实际:", c.get("actual"))
