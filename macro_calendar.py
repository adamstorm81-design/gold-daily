# -*- coding: utf-8 -*-
"""v0.6.9：官方宏观数据发布日历（BLS / BEA / FOMC）。

设计原则（对应 v0.6.9 需求第 1 条）：
  1. 【实际发布日期】与【预计发布日期】分开保存，互不覆盖、互不顶替。
  2. 统计期（观察期 / 参考期）只用于说明"这份数据是哪一期"，
     绝不当作发布日期使用（两者必须分列不同字段）。
  3. 官方页面不可达时，用【最近一次成功抓取的官方快照】兜底，并显式标注
     source="official_snapshot"、official_reachable=False、snapshot_fetched_at=…
     —— 既不写"待核实"这种含混话，也绝不自行编造日期。
  4. 官方可达时优先使用实时抓取，并更新快照（快照只增不改历史预测）。
  5. 事件结果（实际数值 + 发布时间 + 来源）写入独立的追加日志
     history/macro_event_results.jsonl，【不覆盖任何预测快照】。
"""
import os
import re
import io
import json
import time
import datetime

# v0.7.1 影子模块修正：本文件位于 _patched/ 时，数据目录必须指向原模块所在目录
_HERE = os.path.dirname(os.path.abspath(__file__))
BASE = (os.path.dirname(_HERE)
        if os.path.basename(_HERE) == "_patched" else _HERE)
HIST = os.path.join(BASE, "history")
SNAPSHOT_DIR = os.path.join(HIST, "macro_calendar")
SNAPSHOT_PATH = os.path.join(SNAPSHOT_DIR, "official_snapshot.json")
SNAPSHOT_SHA_PATH = os.path.join(SNAPSHOT_DIR, "official_snapshot.sha256")
EVENT_RESULTS_PATH = os.path.join(HIST, "macro_event_results.jsonl")

# v0.7.0：官方快照溯源
# · 来源类型必须区分清楚：「本次实时抓取」≠「此前抓取的官方快照」≠「人工核验写入的种子」
SOURCE_TYPES = {
    "live_fetch": "本次实时抓取官方页面成功",
    "official_snapshot_fallback": "本次官方页面不可访问，使用此前成功抓取的官方快照兜底",
    "seed_verified_official_page": (
        "本机出口 IP 被官方站点按 IP 拒绝（Akamai 403），"
        "由人工用服务端通道读取官方列表页核验后写入的种子数据"),
    "unverified": "来源不可确认",
}
SNAPSHOT_VERSION = "snapcal-2026-07.0"


# ===== v0.7.1 P1：官方事件时区 =====
# 评审问题：页面显示 "2026-12-04 08:30 AM" 但没标时区。
# BLS 的发布时刻按美国东部时间表述；对中国用户应当同时给北京时间，
# 否则会被误读成「北京时间 08:30 已发布」。
def _nth_weekday(year, month, weekday, n):
    """当月第 n 个星期几（weekday: 0=周一）。"""
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(weekday - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def et_offset_hours(d):
    """美国东部时间与 UTC 的偏移小时数：EDT=-4 / EST=-5（按夏令时规则计算）。"""
    start = _nth_weekday(d.year, 3, 6, 2)      # 3月第2个周日
    end = _nth_weekday(d.year, 11, 6, 1)       # 11月第1个周日
    return -4 if (start <= d < end) else -5


def parse_event_time_et(time_str):
    """把 '08:30 AM' 解析成 (时, 分)；解析不了返回 None。"""
    if not time_str:
        return None
    m = re.search(r"(\d{1,2}):(\d{2})\s*(AM|PM)?", str(time_str), re.I)
    if not m:
        return None
    h = int(m.group(1))
    mi = int(m.group(2))
    ap = (m.group(3) or "").upper()
    if ap == "PM" and h < 12:
        h += 12
    if ap == "AM" and h == 12:
        h = 0
    return (h, mi)


def event_time_fields(date_str, time_str, now_local=None):
    """官方事件的时区字段：原始 ET / UTC / 北京时间 / 倒计时（到时分）/ 发布状态。"""
    out = {
        "time_raw": (time_str or "").strip(),
        "timezone": "America/New_York",
        "timezone_label": "美东时间 ET",
        "time_et": None, "time_utc": None, "time_beijing": None,
        "beijing_tz": "UTC+8", "beijing_date": None,
        "countdown_text": None, "countdown_minutes": None,
        "published_state": "unknown",
    }
    hm = parse_event_time_et(time_str)
    if not date_str or hm is None:
        out["published_state"] = "no_time_given"
        return out
    try:
        d = datetime.date(int(str(date_str)[:4]), int(str(date_str)[5:7]),
                          int(str(date_str)[8:10]))
    except Exception:
        out["published_state"] = "no_time_given"
        return out
    off = et_offset_hours(d)
    hh, mi = hm
    out["time_et"] = "%02d:%02d" % (hh, mi)
    out["time_utc"] = "%02d:%02d" % ((hh - off) % 24, mi)
    bj_total = hh * 60 + mi + (8 - off) * 60
    bj_day = d + datetime.timedelta(days=bj_total // 1440)
    bj_min = bj_total % 1440
    out["beijing_date"] = bj_day.isoformat()
    out["time_beijing"] = "%02d:%02d" % (bj_min // 60, bj_min % 60)
    try:
        now = now_local or datetime.datetime.now()
        ev_dt = datetime.datetime.combine(
            bj_day, datetime.time(bj_min // 60, bj_min % 60))
        mins = int((ev_dt - now).total_seconds() // 60)
        out["countdown_minutes"] = mins
        if mins >= 0:
            out["countdown_text"] = "还有 %d 天 %d 小时 %d 分钟" % (
                mins // 1440, (mins % 1440) // 60, mins % 60)
            out["published_state"] = "upcoming"
        else:
            out["countdown_text"] = "已过 %d 小时 %d 分钟" % ((-mins) // 60, (-mins) % 60)
            out["published_state"] = "published"
    except Exception:
        out["published_state"] = "unknown"
    return out

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")

# ---------------------------------------------------------------- 发布日历来源
BLS_SCHEDULE_URL = "https://www.bls.gov/schedule/news_release/"
BLS_LIST_VIEW = "https://www.bls.gov/schedule/{y}/{m:02d}_sched_list.htm"
BEA_SCHEDULE_URL = "https://www.bea.gov/news/schedule"
BEA_FULL_URL = "https://www.bea.gov/news/schedule/full"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"

# 需要追踪的宏观指标 → 提供该指标的官方发布项目
# category 用于前端分组；series_ids 是 FRED 序列号
RELEASE_TARGETS = {
    "Consumer Price Index": {
        "category": "CPI",
        "series_ids": ["CPIAUCSL", "CPILFESL"],
        "label": "CPI 与核心CPI",
    },
    "Employment Situation": {
        "category": "LABOR",
        "series_ids": ["UNRATE"],
        "label": "非农与失业率",
    },
    "Personal Income and Outlays": {
        "category": "PCE",
        "series_ids": ["PCEPI", "PCEPILFE"],
        "label": "PCE 与核心PCE",
    },
    "FOMC": {
        "category": "FOMC",
        "series_ids": [],
        "label": "FOMC 利率决议",
    },
}

_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], 1)}


# ---------------------------------------------------------------- 工具
def _ensure_dir():
    if not os.path.isdir(SNAPSHOT_DIR):
        os.makedirs(SNAPSHOT_DIR)


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _http_get(url, timeout=25):
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
    return r


def ref_period_to_month(text):
    """把 "November 2026" / "Third Quarter 2026" / "2026-11" 归一化成可比较的键。

    返回 (kind, key)：kind ∈ {month, quarter, year, none}
      month   → ("month", "2026-11")
      quarter → ("quarter", "2026-Q3")
      year    → ("year", "2026")
    """
    if not text:
        return ("none", "")
    s = str(text).strip()
    m = re.match(r"^([A-Za-z]+)\s+(\d{4})$", s)
    if m and m.group(1).lower() in _MONTHS:
        return ("month", "%s-%02d" % (m.group(2), _MONTHS[m.group(1).lower()]))
    m = re.match(r"^(First|Second|Third|Fourth)\s+Quarter\s+(\d{4})$", s, re.I)
    if m:
        q = {"first": 1, "second": 2, "third": 3, "fourth": 4}[m.group(1).lower()]
        return ("quarter", "%s-Q%d" % (m.group(2), q))
    m = re.match(r"^(\d{4})-(\d{2})$", s)
    if m:
        return ("month", s)
    m = re.match(r"^(\d{4})$", s)
    if m:
        return ("year", m.group(1))
    return ("none", s)


def month_key_from_iso(iso_date):
    """FRED 观察期（2026-11-01）→ ("month", "2026-11")。"""
    try:
        d = datetime.date.fromisoformat(str(iso_date))
        return ("month", "%d-%02d" % (d.year, d.month))
    except Exception:
        return ("none", str(iso_date))


def event_key(date_str, release_name, ref_period):
    """事件唯一键：同一发布项目同一参考期只登记一次。"""
    return "%s|%s|%s" % (date_str, release_name, ref_period or "")


# ---------------------------------------------------------------- BLS
def parse_bls_schedule_html(html):
    """解析 BLS 发布日历（列表视图或月视图）→ 事件列表。

    只取本模块关心的发布项目；参考期来自 "for November 2026" 这类后缀。
    """
    out = []
    if not html:
        return out
    txt = re.sub(r"<[^>]+>", "\n", html)
    txt = txt.replace("&nbsp;", " ").replace("&amp;", "&")
    lines = [x.strip() for x in txt.split("\n")]
    lines = [x for x in lines if x]

    date_re = re.compile(
        r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+"
        r"([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})$")
    time_re = re.compile(r"^(\d{1,2}:\d{2})\s*(AM|PM)$", re.I)
    rel_re = re.compile(r"^(.+?)\s+for\s+(.+)$")
    # "for November 2026" 被 HTML 标签拆到下一行的情况
    ref_only_re = re.compile(r"^for\s+(.+)$", re.I)
    # BLS 页面只发布 BLS 自己的项目；FOMC 来自美联储，不得由本解析器产出
    bls_targets = ("Consumer Price Index", "Employment Situation",
                   "Personal Income and Outlays")

    cur_date = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        m = date_re.match(ln)
        if m:
            mon = _MONTHS.get(m.group(2).lower())
            if mon:
                cur_date = "%s-%02d-%02d" % (m.group(4), mon, int(m.group(3)))
            else:
                cur_date = None
            i += 1
            continue
        tm = time_re.match(ln)
        if tm and cur_date:
            # 时间行后面紧跟发布项目名（可能再跟 "for <参考期>"）
            j = i + 1
            name = None
            ref = None
            if j < len(lines):
                rm = rel_re.match(lines[j])
                if rm:
                    name = rm.group(1).strip()
                    ref = rm.group(2).strip()
                elif "Holiday" not in lines[j] and len(lines[j]) < 120:
                    name = lines[j].strip()
                    # v0.6.9：项目名与 "for <参考期>" 被 HTML 标签拆成两行时，
                    # 参考期落在紧邻的下一行——必须补读，否则参考期会丢失。
                    if j + 1 < len(lines):
                        om = ref_only_re.match(lines[j + 1])
                        if om:
                            ref = om.group(1).strip()
            if name:
                for target in bls_targets:
                    if target == "Consumer Price Index" and "Consumer Price Index" not in name:
                        continue
                    if target == "Employment Situation" and "Employment Situation" not in name:
                        continue
                    if target == "Personal Income and Outlays" and "Personal Income and Outlays" not in name:
                        continue
                    out.append({
                        "date": cur_date,
                        "time": "%s %s" % (tm.group(1), tm.group(2).upper()),
                        "name": target,
                        "raw_name": name,
                        "ref_period": ref or "",
                        "source": "BLS",
                        "source_url": BLS_SCHEDULE_URL,
                    })
                    break
            i += 1
            continue
        i += 1
    return out


def fetch_bls_schedule(months=None):
    """实时抓取 BLS 发布日历。

    返回 (events, meta)。meta.status ∈ {live, unreachable, snapshot, empty}
    本机出口 IP 可能被 BLS(Akamai) 拦截 → 返回 unreachable，由上层用官方快照兜底。
    """
    today = datetime.date.today()
    if not months:
        months = [(today.year, today.month),
                  (today.year, (today.month % 12) + 1),
                  ((today.year + 1) if today.month == 12 else today.year,
                   1 if today.month == 12 else today.month + 1)]
    events, errors = [], []
    for y, m in months:
        url = BLS_LIST_VIEW.format(y=y, m=m)
        try:
            r = _http_get(url)
            if r.status_code != 200:
                errors.append("%s HTTP %s" % (url, r.status_code))
                continue
            events.extend(parse_bls_schedule_html(r.text))
        except Exception as e:
            errors.append("%s %s" % (url, type(e).__name__))
    if events:
        return events, {"source": "BLS", "status": "live", "url": BLS_SCHEDULE_URL,
                        "fetched_at": _now(), "months": ["%d-%02d" % (y, m) for y, m in months],
                        "errors": errors[:3]}
    return [], {"source": "BLS", "status": "unreachable", "url": BLS_SCHEDULE_URL,
                "fetched_at": _now(), "error": ("官方页面不可访问：" + "; ".join(errors[:2])) if errors
                else "官方页面不可访问", "errors": errors[:3]}


# ---------------------------------------------------------------- BEA
def parse_bea_schedule_html(html, default_year=None):
    """解析 BEA 发布日程表 → 事件列表（只取 Personal Income and Outlays = PCE）。

    页面结构要点：
      · 一个页面里有多个年度表（表头 "Year 2026" / "Year 2025" …），
        年份必须【按表】跟踪，不能全局抓一个年份了事；
      · 日期与时间在同一个单元格，形如 "December 23 8:30 AM"；
      · 标题在第 3 列，形如 "Personal Income and Outlays, November 2026"。
    """
    out = []
    if not html:
        return out
    # 按 <table> 切块，逐块取表头年份
    for tb in re.findall(r"<table.*?</table>", html, re.S | re.I):
        m = re.search(r"Year\s+(\d{4})", tb)
        year = int(m.group(1)) if m else default_year
        if not year:
            continue
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", tb, re.S | re.I):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)
            if len(tds) < 2:
                continue
            cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip() for c in tds]
            if not cells[0]:
                continue
            # 第 1 格 = "Month D  H:MM AM/PM"
            mm = re.match(r"^([A-Z][a-z]+)\s+(\d{1,2})(?:\s+(\d{1,2}:\d{2}\s*(?:AM|PM)))?$",
                          cells[0])
            if not mm:
                continue
            mon = _MONTHS.get(mm.group(1).lower())
            if not mon:
                continue
            title = ""
            for c in cells:
                if "Personal Income and Outlays" in c:
                    title = c
                    break
            if not title:
                continue
            ref = ""
            rm = re.search(r"Personal Income and Outlays,\s*(.+)$", title)
            if rm:
                ref = rm.group(1).strip()
            out.append({
                "date": "%d-%02d-%02d" % (year, mon, int(mm.group(2))),
                "time": (mm.group(3) or "").strip(),
                "name": "Personal Income and Outlays",
                "raw_name": title,
                "ref_period": ref,
                "source": "BEA",
                "source_url": BEA_FULL_URL,
            })
    # 去重
    seen, uniq = set(), []
    for e in out:
        k = (e["date"], e["name"], e["ref_period"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    uniq.sort(key=lambda x: x["date"])
    return uniq


def fetch_bea_schedule():
    """实时抓取 BEA 发布日程（优先全年页，其次"即将发布"页）。"""
    last_err = None
    for url in (BEA_FULL_URL, BEA_SCHEDULE_URL):
        try:
            r = _http_get(url)
            if r.status_code != 200:
                last_err = "HTTP %s" % r.status_code
                continue
            ev = parse_bea_schedule_html(r.text)
            if not ev:
                last_err = "页面可达但未解析到 Personal Income and Outlays"
                continue
            return ev, {"source": "BEA", "status": "live", "url": url,
                        "fetched_at": _now(), "error": None,
                        "event_count": len(ev)}
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
    return [], {"source": "BEA", "status": "unreachable", "url": BEA_FULL_URL,
                "fetched_at": _now(), "error": last_err or "官方页面不可访问"}


# ---------------------------------------------------------------- FOMC
def fetch_fomc_events():
    """FOMC 会议日（复用 events 模块的官方抓取，含本地缓存）。"""
    try:
        import events as EV
        doc = EV.fetch_fomc_official()
        mt = (doc or {}).get("meetings") or []
        out = []
        for m in mt:
            st = m.get("start")
            if not st:
                continue
            out.append({
                "date": st,
                "end_date": m.get("end"),
                "meeting_start_date": st,
                "meeting_end_date": m.get("end"),
                "date_semantics": "meeting_start_date",
                "time": "",
                "name": "FOMC",
                "raw_name": "FOMC 利率决议（会议开始日）",
                "ref_period": "",
                "source": "FOMC",
                "source_url": (doc or {}).get("source_url") or FOMC_URL,
            })
        # v0.7.0 修复：如实反映官方抓取的真实状态，不再把「完全没抓到」误标为 live。
        # events.fetch_fomc_official() 的 status 取值：
        #   official      本次实时抓取成功
        #   cache         12 小时内复用本地缓存（数据本身仍是官方来源）
        #   cache_stale   本次抓取失败，退回已过期缓存（stale=True，必须标注）
        #   unavailable   本次完全拿不到数据（meetings 为空）
        # 旧实现 "live" if st != "unverified" 会把 unavailable 误判成 live，
        # 导致 merge_snapshot 用空结果覆盖掉快照里已缓存的 FOMC 官方事件。
        st = (doc or {}).get("status")
        if st == "official" or st == "cache":
            status = "live"
        elif st == "cache_stale":
            status = "cache_stale"
        else:
            # unavailable / unverified / 其它未知状态 → 一律按「不可用」处理
            status = "unreachable"
        meta = {"source": "FOMC", "status": status,
                "url": (doc or {}).get("source_url") or FOMC_URL,
                "fetched_at": (doc or {}).get("fetched_at") or _now(),
                "error": (doc or {}).get("error")}
        if st == "cache":
            meta["stale"] = False
            meta["note"] = "本次使用 12 小时内的本地缓存（数据来源仍为官方页面）"
        elif st == "cache_stale":
            meta["stale"] = True
            meta["note"] = ("本次实时抓取失败，以下日期取自本地过期缓存"
                            "（官方页面来源，但未在本次刷新中重新确认）")
        return out, meta
    except Exception as e:
        return [], {"source": "FOMC", "status": "unreachable", "url": FOMC_URL,
                    "fetched_at": _now(), "error": "%s: %s" % (type(e).__name__, str(e)[:80])}


# ---------------------------------------------------------------- 官方快照
def compute_events_sha256(events):
    """对规范化后的 events 列表计算 SHA-256（可被任何人独立复算）。

    只摘要【内容】，不摘要 provenance 本身——否则快照文件里的摘要
    会自我指涉、永远算不出同样的值。复算方式：
        sha256(json.dumps(规范化events, sort_keys=True, ensure_ascii=False).encode())
    """
    import hashlib
    canon = []
    for e in sorted(events or [], key=lambda x: (x.get("source") or "",
                                                  x.get("date") or "",
                                                  x.get("name") or "",
                                                  x.get("ref_period") or "")):
        canon.append({k: e.get(k) for k in
                      ("source", "source_url", "date", "end_date", "time",
                       "name", "raw_name", "ref_period", "page_last_modified")})
    raw = json.dumps(canon, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _file_sha256(path):
    import hashlib
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except Exception:
        return None


def load_snapshot():
    if not os.path.exists(SNAPSHOT_PATH):
        return {"events": [], "sources": [], "built_at": None}
    try:
        with io.open(SNAPSHOT_PATH, encoding="utf-8") as fh:
            snap = json.load(fh)
    except Exception:
        return {"events": [], "sources": [], "built_at": None}
    # v0.7.0：读回时校验内容摘要——被改过要能看出来
    prov = snap.get("provenance") or {}
    want = prov.get("events_sha256")
    got = compute_events_sha256(snap.get("events") or [])
    prov["events_sha256_current"] = got
    prov["integrity_ok"] = (want is None) or (want == got)
    if want is not None and want != got:
        prov["integrity_warning"] = ("快照内容摘要与写入时不一致（期望 %s，当前 %s），"
                                     "快照可能已被改动，请人工核对。" % (want, got))
    prov["file_sha256_sidecar"] = None
    if os.path.exists(SNAPSHOT_SHA_PATH):
        try:
            with io.open(SNAPSHOT_SHA_PATH, encoding="utf-8") as fh:
                # sidecar 格式: "<sha256>  <filename>"（与 sha256sum 兼容），只取摘要部分
                prov["file_sha256_sidecar"] = (fh.read().strip().split() or [None])[0]
        except Exception:
            pass
    prov["file_sha256_current"] = _file_sha256(SNAPSHOT_PATH)
    if prov.get("file_sha256_sidecar") and prov.get("file_sha256_current"):
        prov["file_integrity_ok"] = (prov["file_sha256_sidecar"] == prov["file_sha256_current"])
    snap["provenance"] = prov
    return snap


def save_snapshot(snapshot):
    """保存官方快照（派生数据，只覆盖快照本身，不触碰任何预测历史）。

    v0.7.0：写入可审计溯源信息——
      · snapshot_version   快照格式版本
      · saved_at          保存时间
      · events_sha256     内容摘要（可独立复算）
      · file              文件相对路径
      · source_provenance 每个来源的类型/URL/抓取时间
    并另写一个 sidecar 文件记录整个快照文件的 SHA-256（避免自指）。
    """
    _ensure_dir()
    snapshot = dict(snapshot or {})
    sources = snapshot.get("sources") or []
    src_prov = {}
    for meta in sources:
        st = meta.get("status")
        if st == "live":
            stype = "live_fetch"
        elif st == "unreachable" and meta.get("seed_verified"):
            stype = "seed_verified_official_page"
        elif st in ("snapshot", "unreachable"):
            stype = "official_snapshot_fallback"
        else:
            stype = "unverified"
        src_prov[meta.get("source")] = {
            "source_type": stype,
            "source_type_label": SOURCE_TYPES.get(stype, stype),
            "official_url": meta.get("url"),
            "fetched_at": meta.get("fetched_at"),
            "page_last_modified": meta.get("page_last_modified"),
            "error": meta.get("error"),
            "event_count": sum(1 for e in (snapshot.get("events") or [])
                               if e.get("source") == meta.get("source")),
        }
    snapshot["provenance"] = {
        "snapshot_version": SNAPSHOT_VERSION,
        "built_at": snapshot.get("built_at"),
        "saved_at": _now(),
        "file": os.path.relpath(SNAPSHOT_PATH, BASE).replace("\\", "/"),
        "sidecar_sha256_file": os.path.relpath(SNAPSHOT_SHA_PATH, BASE).replace("\\", "/"),
        "event_count": len(snapshot.get("events") or []),
        "events_sha256": compute_events_sha256(snapshot.get("events") or []),
        "events_sha256_note": ("内容摘要仅覆盖 events 列表，可用 compute_events_sha256() 独立复算；"
                               "整文件 SHA-256 记录在同名 .sha256 sidecar 文件中（避免自指）。"),
        "source_provenance": src_prov,
        "source_type_legend": SOURCE_TYPES,
        "audit_note": ("任何人都可以：(1) 读 official_snapshot.json 的 provenance；"
                       "(2) 用 compute_events_sha256(events) 复算内容摘要并比对；"
                       "(3) 用 sha256sum 复算整文件摘要并与 sidecar 比对。"),
    }
    tmp = SNAPSHOT_PATH + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(snapshot, ensure_ascii=False, indent=1))
    os.replace(tmp, SNAPSHOT_PATH)
    # sidecar：整个快照文件的 SHA-256（保存后计算）
    try:
        with io.open(SNAPSHOT_SHA_PATH, "w", encoding="utf-8") as fh:
            fh.write((_file_sha256(SNAPSHOT_PATH) or "") + "  " +
                     os.path.basename(SNAPSHOT_PATH) + "\n")
    except Exception:
        pass
    return snapshot


def merge_snapshot(live_events, live_sources):
    """把本次成功抓到的来源并入官方快照；来源级独立更新，某源失败不影响其他源。

    v0.7.0：来源级来源类型标注——
      · 实时抓到的 → live_fetch
      · 抓不到但快照里已有该源事件，且这些事件带 page_last_modified
        （= 人工用服务端通道核验官方列表页后写入的种子）→ seed_verified_official_page
      · 其它 → official_snapshot_fallback
    """
    snap = load_snapshot()
    snap.setdefault("events", [])
    snap.setdefault("sources", [])
    by_src = {}
    for e in snap["events"]:
        by_src.setdefault(e.get("source"), []).append(e)
    for meta in live_sources:
        if meta.get("status") != "live":
            continue
        got = [e for e in live_events if e.get("source") == meta["source"]]
        # v0.7.0 修复：只有该来源【本次确实抓到数据】时才用它覆盖缓存。
        # 空结果绝不覆盖 —— 否则一次网络抖动就会把已缓存的官方事件整段抹掉。
        if got:
            by_src[meta["source"]] = got
        else:
            print("[macro_calendar] %s 本次实时抓取为空，保留快照中的已有事件" % meta["source"])
    snap["events"] = []
    for src in ("BLS", "BEA", "FOMC"):
        snap["events"].extend(by_src.get(src) or [])
    # 来源类型判定
    for meta in live_sources:
        if meta.get("status") == "live":
            meta["seed_verified"] = False
            continue
        kept = by_src.get(meta.get("source")) or []
        meta["seed_verified"] = bool(kept) and all(
            e.get("page_last_modified") for e in kept)
        meta["snapshot_event_count"] = len(kept)
    snap["sources"] = live_sources
    snap["built_at"] = _now()
    snap["note"] = ("官方发布日历快照。events 为官方页面解析结果，"
                    "ref_period 是统计期（数据归属期），date 才是发布日期，两者不可互换。"
                    "provenance 段记录来源类型、URL、抓取时间与 SHA-256 摘要，可独立复算审计。")
    return save_snapshot(snap)


# ---------------------------------------------------------------- 事件结果（追加式）
def load_event_results():
    if not os.path.exists(EVENT_RESULTS_PATH):
        return []
    out = []
    try:
        with io.open(EVENT_RESULTS_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return out


def post_release_refresh(calendar, series_health=None, lookback_hours=72, now_local=None):
    """v0.7.8 P1：FOMC/CPI/PCE 官方发布后自动刷新判定。

    只判定“是否需要绕过缓存重新取数”，不改任何正式预测记录。
    发布时刻取事件官方 ET 时间换算后的北京时间，未解析出时刻则不触发。
    """
    now = now_local or datetime.datetime.now()
    out = {"status": "none", "lookback_hours": lookback_hours,
           "releases": [], "refresh_sources": [],
           "note": ("仅 FOMC/CPI/PCE 官方事件、且北京时间发布时刻落在回溯窗口内才触发；"
                    "未解析时刻或来源不明不触发，绝不臆测发布时间。")}
    _sh = series_health or []
    for _ev in calendar.get("past_events") or []:
        _name = _ev.get("name")
        if _name not in ("FOMC", "CPI", "PCE"):
            continue
        _tf = _ev.get("time_fields") or {}
        if _tf.get("published_state") != "published":
            continue
        _bd, _bt = _tf.get("beijing_date"), _tf.get("time_beijing")
        if not _bd or not _bt:
            continue
        try:
            _dt = datetime.datetime.fromisoformat("%sT%s" % (_bd, _bt))
        except Exception:
            continue
        _hours = (now - _dt).total_seconds() / 3600.0
        if _hours < 0 or _hours > lookback_hours:
            continue
        _target = RELEASE_TARGETS.get(_name) or {}
        _src = "FOMC" if _name == "FOMC" else ("BEA" if _name == "PCE" else "BLS")
        _values = []
        for _sid in (_target.get("series_ids") or []):
            for _h in _sh:
                if _h.get("series_id") == _sid:
                    _values.append({"series_id": _sid,
                                    "fetched_at": _h.get("last_updated"),
                                    "observation_period": _h.get("observation_period")})
                    break
        out["releases"].append({
            "release_name": _name, "release_label": _target.get("label") or _name,
            "release_date": _ev.get("date"), "release_time_et": _ev.get("time"),
            "beijing_time": "%s %s" % (_bd, _bt),
            "hours_since_release": round(_hours, 2),
            "ref_period": _ev.get("ref_period"),
            "source": _src, "series_values": _values,
        })
        if _src not in out["refresh_sources"]:
            out["refresh_sources"].append(_src)
    if out["releases"]:
        out["status"] = "refresh_required"
    return out


def fomc_normalized_events_view(rows=None):
    """v0.9.2：把会议开始日旧行折叠到决议发布行，前端只读此视图。"""
    try:
        import predictions as _PF
        d = _PF.fed_decision_impact()
    except Exception:
        d = {}
    out = []
    if d:
        out.append({
            "event_key": d.get("event_key"),
            "release_name": "FOMC",
            "release_label": "FOMC 利率决议（已发生，会议开始日与决议发布日分列）",
            "release_date": d.get("statement_release_date"),
            "meeting_start_date": d.get("meeting_start_date"),
            "meeting_end_date": d.get("meeting_end_date"),
            "statement_release_date": d.get("statement_release_date"),
            "statement_release_time_et": d.get("statement_release_time_et"),
            "statement_release_time_beijing": d.get("statement_release_time_beijing"),
            "press_conference_time": d.get("press_conference_time"),
            "date_semantics": "statement_release_date",
            "result_status": "decision_observed_actual",
            "result": {
                "decision": d.get("decision"),
                "decision_cn": d.get("decision_cn"),
                "vote": d.get("vote"),
                "value": ((d.get("target_range_pct") or [None, None])[-1]),
                "target_range_pct": d.get("target_range_pct"),
                "observation_period": d.get("statement_release_date"),
                "verified_sources": d.get("verified_sources"),
            },
            # v0.9.3 Bug-4：只读回填展示字段，不改 macro_event_results.jsonl / 账本 / predictions.jsonl。
            "actual_value": "%s（目标区间 %.2f%%–%.2f%%）" % (
                (d.get("decision_cn") or d.get("decision") or "已发布"),
                ((d.get("target_range_pct") or [0, 0])[0] or 0),
                ((d.get("target_range_pct") or [0, 1])[-1] or 0)),
            "source": "FOMC/federalreserve.gov + 已联网核实",
            "ref_period": "",
            "legacy_event_key": None,
            "legacy_meeting_start_event": None,
        })
    for r in (rows or []):
        if r.get("release_name") == "FOMC":
            if out and (r.get("release_date") == d.get("meeting_start_date")):
                out[0]["legacy_event_key"] = r.get("event_key")
                out[0]["legacy_meeting_start_event"] = dict(r)
            continue
        out.append(dict(r))
    return out


def record_event_results(calendar, series_latest=None, lookback_days=180, prediction_index=None):
    """把【已经发生】的发布事件结果登记进追加日志。

    · 只追加，不覆盖：同一 event_key 已存在则跳过；
    · 绝不写入 predictions.jsonl，不触碰任何预测快照；
    · 记录发布日、发布时间、结果值、抓取时间与来源；
    · 只登记回溯窗口内的已发生事件（默认 180 天），
      否则一次补登记会把几年历史 FOMC 全灌进来；
    · FOMC 属于"事件发生"而非"数据发布"，登记发生事实但结果值留空，
      绝不编造决议结果。
    """
    today = datetime.date.today()
    since = (today - datetime.timedelta(days=lookback_days)).isoformat()
    existing = {r.get("event_key") for r in load_event_results()}
    latest = series_latest or {}
    new_rows = []
    for ev in calendar.get("past_events") or []:
        d = ev.get("date") or ""
        if d > today.isoformat() or d < since:
            continue
        target = RELEASE_TARGETS.get(ev.get("name")) or {}
        _is_fomc = ev.get("name") == "FOMC"
        _decision_by_start = {"2026-12-08": "2026-12-09"}
        # 先算决议发布日，再算登记键，避免 UnboundLocalError 导致整段登记被跳过。
        _release_d = (ev.get("statement_release_date")
                      or (_decision_by_start.get(d) if _is_fomc else None)
                      or d)
        _k_date = _release_d if _is_fomc else d
        k = event_key(_k_date, ev.get("name"), ev.get("ref_period"))
        if k in existing:
            continue
        row = {
            "event_key": k,
            "release_name": ev.get("name"),
            "release_label": target.get("label") or ev.get("name"),
            "ref_period": ev.get("ref_period"),
            "ref_period_kind": ref_period_to_month(ev.get("ref_period"))[0],
            "release_date": _release_d,
            "published_at": "%s %s" % (_release_d, ev.get("time") or ""),
            "meeting_start_date": ev.get("meeting_start_date") or ev.get("date"),
            "meeting_end_date": ev.get("meeting_end_date") or ev.get("end_date"),
            "statement_release_date": (_release_d if _is_fomc else None),
            "statement_release_time_et": None,
            "statement_release_time_beijing": None,
            "press_conference_time": None,
            "date_semantics": ("statement_release_date" if _is_fomc else "release_date"),
            "source": ev.get("source"),
            "source_url": ev.get("source_url"),
            "recorded_at": _now(),
            "result": None,
            "result_status": "published",
            # v0.7.7 P1：公布前后数据更新与预测变化记录。
            # 本机只保存最新值，公布前值无历史快照 → 留空不臆测；
            # 预测变化需对比事件前后正式版本 → 当前无版本对照 → 留空并说明。
            "data_update": {
                "before": None, "after": None,
                "fetched_at": None,
                "data_status": "before_value_unavailable",
                "observation_period": ev.get("ref_period"),
                "status": "before_value_unavailable",
                "note": ("公布前值本机未留存快照，无法回溯对比；"
                         "公布后值见 result 字段。绝不臆测公布前数值。"),
            },
            "prediction_change": ((prediction_index or {}).get(k) or {
                "before": None, "after": None,
                "status": "no_version_link",
                "note": ("事件时刻前后未找到已保存的正式版本；"
                         "为避免把回放当真实预测变化，此处留空，不臆测。"),
            }),
            "note": "发布日与发布时间取自官方发布日历；结果值以各序列官方取数为准，缺失时留空不臆测。",
        }
        if not target.get("series_ids"):
            row["result_status"] = "event_occurred"
            row["note"] = ("该事件为【事件型】发布（无对应月度数据序列）；"
                           "本系统只登记发生事实与官方时间/来源，事件结果值未取数，留空不臆测。")
        for sid in (target.get("series_ids") or []):
            v = latest.get(sid)
            if v and v.get("observation_period"):
                ok, okind = ref_period_to_month(ev.get("ref_period"))
                mk, mkv = month_key_from_iso(v["observation_period"])
                if ok == "month" and mk == "month" and okind == mkv:
                    row["result"] = {"series_id": sid, "value": v.get("value"),
                                     "observation_period": v.get("observation_period"),
                                     "observed_at": v.get("fetched_at")}
                    # v0.7.7：公布后值同步进 data_update.after
                    row["data_update"]["after"] = v.get("value")
                    row["data_update"]["fetched_at"] = v.get("fetched_at")
                    row["data_update"]["data_status"] = "after_only_before_unavailable"
                    row["data_update"]["status"] = "after_only_before_unavailable"
                    break
        if row["result"] is None and target.get("series_ids"):
            row["result_status"] = "published_value_unavailable"
            row["note"] = ("发布事件已发生（官方日历确认），但本机取到的序列最新观察期"
                           "与该发布事件的参考期不一致，故结果值留空；不用别的期别的值顶替。")
        new_rows.append(row)
        existing.add(k)
    if new_rows:
        _ensure_dir()
        with io.open(EVENT_RESULTS_PATH, "a", encoding="utf-8") as fh:
            for r in new_rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return new_rows


# ---------------------------------------------------------------- 主入口
def build_calendar(today=None, window_days=30, refresh=True):
    """构建统一的宏观发布日历。

    返回结构：
      window / sources / events(窗口内) / past_events(已发生) / by_series
    """
    today = today or datetime.date.today()
    start = today
    end = today + datetime.timedelta(days=window_days)

    live_events, sources = [], []
    if refresh:
        ev, meta = fetch_bls_schedule()
        live_events.extend(ev)
        sources.append(meta)
        ev, meta = fetch_bea_schedule()
        live_events.extend(ev)
        sources.append(meta)
        ev, meta = fetch_fomc_events()
        live_events.extend(ev)
        sources.append(meta)
        if any(m.get("status") == "live" for m in sources):
            try:
                merge_snapshot(live_events, sources)
            except Exception:
                pass
        snap = load_snapshot()
    else:
        snap = load_snapshot()
        sources = snap.get("sources") or []

    # 实时抓到的优先；抓不到的来源用官方快照兜底
    by_src = {}
    for e in live_events:
        by_src.setdefault(e.get("source"), []).append(e)
    snap_by_src = {}
    for e in (snap.get("events") or []):
        snap_by_src.setdefault(e.get("source"), []).append(e)

    all_events = []
    for src in ("BLS", "BEA", "FOMC"):
        live = by_src.get(src) or []
        if live:
            all_events.extend(live)
            continue
        cached = snap_by_src.get(src) or []
        if cached:
            all_events.extend(cached)
            for m in sources:
                if m.get("source") == src and m.get("status") != "live":
                    m["status"] = "snapshot"
                    m["official_reachable"] = False
                    m["snapshot_fetched_at"] = snap.get("built_at")
                    m["note"] = ("官方页面此刻不可访问（%s）；以下日期取自 %s 成功抓取的官方快照，"
                                 "未做任何推算或补写。"
                                 % (m.get("error") or "未知原因", snap.get("built_at") or "历史快照"))
    for m in sources:
        m.setdefault("official_reachable", m.get("status") == "live")

    # 去重（同一 source+date+name+ref_period 只留一条）
    seen, uniq = set(), []
    for e in all_events:
        k = (e.get("source"), e.get("date"), e.get("name"), e.get("ref_period"))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    all_events = uniq
    all_events.sort(key=lambda x: (x.get("date") or "", x.get("time") or "", x.get("name") or ""))
    # v0.7.1 P1：官方事件补时区（原始 ET / UTC / 北京时间 / 倒计时到时分 / 发布状态）
    for _e in all_events:
        try:
            _e["time_fields"] = event_time_fields(_e.get("date"), _e.get("time"))
        except Exception:
            pass

    # v0.7.0：来源级溯源（区分实时抓取 / 官方快照兜底 / 人工核验种子）
    prov = snap.get("provenance") or {}
    src_prov = prov.get("source_provenance") or {}
    for m in sources:
        sp = src_prov.get(m.get("source")) or {}
        if m.get("status") == "live":
            stype = "live_fetch"
        elif m.get("seed_verified"):
            stype = "seed_verified_official_page"
        elif sp.get("source_type"):
            stype = sp.get("source_type")
        else:
            stype = "official_snapshot_fallback"
        m["source_type"] = stype
        m["source_type_label"] = SOURCE_TYPES.get(stype, stype)
        m["snapshot_event_count"] = sp.get("event_count")
        m["page_last_modified"] = sp.get("page_last_modified")

    window_events = [e for e in all_events if start.isoformat() <= (e.get("date") or "") <= end.isoformat()]
    past_events = [e for e in all_events if (e.get("date") or "") < start.isoformat()]

    # 按指标归集：实际发布日期（最近一次已发布）+ 预计发布日期（下一次）
    by_series = {}
    for target, meta in RELEASE_TARGETS.items():
        evs = [e for e in all_events if e.get("name") == target]
        evs.sort(key=lambda x: (x.get("date") or "", x.get("time") or ""))
        past = [e for e in evs if (e.get("date") or "") <= today.isoformat()]
        future = [e for e in evs if (e.get("date") or "") > today.isoformat()]
        last = past[-1] if past else None
        nxt = future[0] if future else None
        by_series[target] = {
            "label": meta["label"],
            "category": meta["category"],
            "series_ids": meta["series_ids"],
            "last_actual_release_date": last.get("date") if last else None,
            "last_actual_release_ref_period": last.get("ref_period") if last else None,
            "last_actual_published_at": ("%s %s" % (last.get("date"), last.get("time") or "")).strip() if last else None,
            "last_actual_source": last.get("source") if last else None,
            "next_expected_release_date": nxt.get("date") if nxt else None,
            "next_expected_release_ref_period": nxt.get("ref_period") if nxt else None,
            "next_expected_published_at": ("%s %s" % (nxt.get("date"), nxt.get("time") or "")).strip() if nxt else None,
            "next_expected_source": nxt.get("source") if nxt else None,
            "days_to_next": ((datetime.date.fromisoformat(nxt["date"]) - today).days
                             if nxt else None),
            "source": (nxt or last or {}).get("source"),
            "source_url": (nxt or last or {}).get("source_url"),
        }

    return {
        "generated_at": _now(),
        "today": today.isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat(),
                   "window_days": window_days,
                   "scope_note": ("窗口=今天起 %d 个自然日；只列【已确认】的官方发布事件，"
                                  "不含未确认或自行推算的日期。" % window_days)},
        "sources": sources,
        "events": window_events,
        "past_events": past_events,
        "by_series": by_series,
        "counts": {"total_events": len(all_events),
                   "window_events": len(window_events),
                   "past_events": len(past_events)},
        "snapshot_built_at": snap.get("built_at"),
        "snapshot_provenance": {
            "snapshot_version": prov.get("snapshot_version"),
            "built_at": prov.get("built_at"),
            "saved_at": prov.get("saved_at"),
            "file": prov.get("file"),
            "sidecar_sha256_file": prov.get("sidecar_sha256_file"),
            "event_count": prov.get("event_count"),
            "events_sha256": prov.get("events_sha256"),
            "events_sha256_current": prov.get("events_sha256_current"),
            "integrity_ok": prov.get("integrity_ok"),
            "integrity_warning": prov.get("integrity_warning"),
            "file_sha256_current": prov.get("file_sha256_current"),
            "file_sha256_sidecar": prov.get("file_sha256_sidecar"),
            "file_integrity_ok": prov.get("file_integrity_ok"),
            "source_provenance": src_prov,
            "source_type_legend": SOURCE_TYPES,
            "audit_note": prov.get("audit_note"),
            "how_to_verify": (
                "① 读 provenance.events_sha256，用 compute_events_sha256(events) 复算比对；"
                "② 用 sha256sum 复算整个快照文件，与同名 .sha256 sidecar 比对；"
                "③ 按 source_provenance 查看每个来源的类型与抓取时间。"),
        },
        "note": ("发布日期取自官方发布日历（BLS / BEA / FOMC）；"
                 "ref_period 是统计期，仅用于说明数据归属期，绝不当作发布日期。"),
    }


def calendar_for_series(calendar, series_id):
    """按 FRED 序列号取该序列的实际/预计发布日期。"""
    for target, meta in RELEASE_TARGETS.items():
        if series_id in (meta.get("series_ids") or []):
            b = (calendar.get("by_series") or {}).get(target) or {}
            return {
                "release_name": target,
                "release_label": meta["label"],
                "actual_release_date": b.get("last_actual_release_date"),
                "actual_release_ref_period": b.get("last_actual_release_ref_period"),
                "actual_published_at": b.get("last_actual_published_at"),
                "expected_release_date": b.get("next_expected_release_date"),
                "expected_release_ref_period": b.get("next_expected_release_ref_period"),
                "expected_published_at": b.get("next_expected_published_at"),
                "source": b.get("source"),
                "source_url": b.get("source_url"),
            }
    return {"release_name": None, "actual_release_date": None, "expected_release_date": None}


if __name__ == "__main__":
    cal = build_calendar()
    print("窗口：%s → %s" % (cal["window"]["start"], cal["window"]["end"]))
    for s in cal["sources"]:
        print("  来源 %-6s status=%-10s reachable=%s %s"
              % (s.get("source"), s.get("status"), s.get("official_reachable"),
                 (s.get("error") or "")[:60]))
    print("窗口内事件（%d）：" % len(cal["events"]))
    for e in cal["events"]:
        print("  %s %-6s %-32s 参考期=%-16s 来源=%s"
              % (e["date"], e.get("time", ""), e["name"], e.get("ref_period") or "—", e["source"]))
    print("按指标：")
    for k, v in cal["by_series"].items():
        print("  %-30s 实际=%s (%s)  预计=%s (%s)"
              % (k, v["last_actual_release_date"], v["last_actual_release_ref_period"],
                 v["next_expected_release_date"], v["next_expected_release_ref_period"]))
