# -*- coding: utf-8 -*-
"""
v0.5 未来事件与宏观情景引擎
================================================================
核心理念：黄金价格提前反映尚未发生的事件。系统必须考虑未来事件，
且"市场预期与实际结果的差值"往往比事件本身更重要。

四类事件：Fed政策 / 美国宏观 / 地缘 / 资金市场风险
每个事件计算：发生概率 / 预期差 / 潜在黄金价格影响 / 数据可信度

数据来源优先级：
  - Fed政策信号：仅由 FRED DGS2（60交易日变化）推断；DFF 只作水平参考，
    不进入公式；非 CME FedWatch、非实际加息/降息概率
  - 宏观数据：FRED CPI/PCE/UNRATE 最新值与趋势
  - 地缘/资金：公开行情代理（VIX/DXY/ETF），无稳定API则标注"代理/先验"
绝不把先验概率冒充真实市场隐含概率。
"""
import os
import re
import json
import time
import datetime
import numpy as np

import config as C
import macro_calendar as MC

BASE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(BASE, "history")
EVENT_CACHE = os.path.join(HIST, "events_cache.json")

# v0.6.9：FRED 序列 → 官方发布项目（决定它的实际/预计发布日期去哪个日历核对）
_RELEASE_NAME_BY_SERIES = {
    "CPIAUCSL": "Consumer Price Index",
    "CPILFESL": "Consumer Price Index",
    "PCEPI": "Personal Income and Outlays",
    "PCEPILFE": "Personal Income and Outlays",
    "UNRATE": "Employment Situation",
}

# v0.6.4：事件口径版本。缓存里若带着旧口径（例如 Fed 还写着 DGS2/DFF 进公式），
# 必须整体失效重建，否则页面会继续显示已经被改掉的错误说明。
EVENTS_SCHEMA_VERSION = "v0.6.7"
# Fed 概率公式口径版本（只影响 fed 子树，用于让旧缓存失效）
FED_LOGIC_VERSION = "v0.6.4-dgs2-only"

# ---------------------------------------------------------------------------
# v0.6.7：美联储官方会议日历
# ---------------------------------------------------------------------------
# 之前用「每6周一次的近似日程」硬编码，属于把近似日期当事实。
# 现在只认 federalreserve.gov 的 FOMC 日历页：
#   抓不到 → 状态 unverified（待核实），不给日期、不给倒计时。
FOMC_SOURCE_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FOMC_CACHE_TTL = 12 * 3600      # 12 小时内复用，避免每次刷新都打官网

_MONTH_NUM = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}


def _month_no(txt):
    t = (txt or "").strip().lower().rstrip(".")
    return _MONTH_NUM.get(t)


def _parse_fomc_html(html):
    """解析官网日历页 → [{year, month_label, start, end, statement_url, presser_url}]。

    官网结构（2026 版）：
      <h4><a id="42828">2026 FOMC Meetings</a></h4>
      <div class="row fomc-meeting">
        <div class="fomc-meeting__month ..."><strong>January</strong></div>
        <div class="fomc-meeting__date ...">27-28</div>
        ...
    跨月会议写成 "Apr/May" + "30-1"；单日会议（如 2025-08-22 的特别会议）只有 "22"。
    """
    out = []
    if not html:
        return out
    parts = re.split(r'<h4><a id="\d+">\s*(\d{4})\s+FOMC Meetings\s*</a></h4>', html)
    for i in range(1, len(parts) - 1, 2):
        try:
            year = int(parts[i])
        except ValueError:
            continue
        body = parts[i + 1]
        for m in re.finditer(r'fomc-meeting__month[^>]*>(.*?)</div>', body, re.S):
            month_label = re.sub(r'<[^>]+>', ' ', m.group(1)).strip()
            seg = body[m.end():m.end() + 400]
            dm = re.search(r'fomc-meeting__date[^>]*>(.*?)</div>', seg, re.S)
            if not dm:
                continue
            date_txt = re.sub(r'<[^>]+>', ' ', dm.group(1)).replace("*", "").strip()
            months = [x for x in re.split(r'[/\-–]', month_label) if x.strip()]
            m1 = _month_no(months[0]) if months else None
            if not m1:
                continue
            nums = re.findall(r'\d{1,2}', date_txt)
            if not nums:
                continue
            try:
                d1 = int(nums[0])
                d2 = int(nums[1]) if len(nums) > 1 else d1
                m2 = _month_no(months[1]) if len(months) > 1 else m1
                if not m2:
                    m2 = m1
                y2 = year
                # 跨年（12-30 → 01-01）时结束日年份 +1
                if (m2, d2) < (m1, d1):
                    if m2 < m1:
                        y2 = year + 1
                start = datetime.date(year, m1, d1)
                end = datetime.date(y2, m2, d2)
            except ValueError:
                continue
            if end < start:
                start, end = end, start
            stmt = re.search(r'href="(/monetarypolicy/files/monetary\d{8}a1\.pdf)"', seg)
            press = re.search(r'href="(/monetarypolicy/fomcpressconf\d{8}\.htm)"', seg)
            out.append({
                "year": year,
                "month_label": month_label,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "statement_url": ("https://www.federalreserve.gov" + stmt.group(1)) if stmt else None,
                "presser_url": ("https://www.federalreserve.gov" + press.group(1)) if press else None,
            })
    # 去重（同一 start/end 只留一条）并按时间排序
    seen, uniq = set(), []
    for r in sorted(out, key=lambda x: (x["start"], x["end"])):
        k = (r["start"], r["end"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def fetch_fomc_official(force=False):
    """取官方 FOMC 日程（带 12 小时缓存）。

    返回 dict：
      meetings  解析出的会议列表
      status    "official"（本次抓取成功）/ "cache"（用未过期缓存）/
                "cache_stale"（抓取失败，退回旧缓存）/ "unavailable"（无任何可用数据）
      confirmed 是否有官方来源可依据
      fetched_at / source / source_url
    """
    cache = _load_cache()
    hit = cache.get("fomc") or {}
    now = time.time()
    fresh = hit.get("meetings") and (now - float(hit.get("fetched_ts") or 0) < FOMC_CACHE_TTL)
    if fresh and not force:
        return {
            "meetings": hit["meetings"], "status": "cache", "confirmed": True,
            "fetched_at": hit.get("fetched_at"), "source": "federalreserve.gov（官方）",
            "source_url": FOMC_SOURCE_URL, "stale": False,
        }

    err = None
    try:
        import requests
        h = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36")}
        r = requests.get(FOMC_SOURCE_URL, timeout=20, headers=h)
        if r.status_code == 200:
            meetings = _parse_fomc_html(r.text)
            if meetings:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                _save_cache({**cache, "fomc": {
                    "meetings": meetings, "fetched_ts": now, "fetched_at": stamp,
                    "source_url": FOMC_SOURCE_URL, "raw_len": len(r.text),
                }})
                return {
                    "meetings": meetings, "status": "official", "confirmed": True,
                    "fetched_at": stamp, "source": "federalreserve.gov（官方）",
                    "source_url": FOMC_SOURCE_URL, "stale": False,
                }
            err = "页面结构解析为空（HTTP %d, %d 字节）" % (r.status_code, len(r.text))
        else:
            err = "HTTP %d" % r.status_code
    except Exception as e:
        err = str(e)[:80]

    if hit.get("meetings"):
        return {
            "meetings": hit["meetings"], "status": "cache_stale", "confirmed": True,
            "fetched_at": hit.get("fetched_at"), "source": "federalreserve.gov（官方·缓存）",
            "source_url": FOMC_SOURCE_URL, "stale": True, "error": err,
        }
    return {
        "meetings": [], "status": "unavailable", "confirmed": False,
        "fetched_at": None, "source": "federalreserve.gov（抓取失败，待核实）",
        "source_url": FOMC_SOURCE_URL, "stale": True, "error": err,
    }


def _load_cache():
    if os.path.exists(EVENT_CACHE):
        try:
            with open(EVENT_CACHE, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return {}


def _save_cache(obj):
    os.makedirs(HIST, exist_ok=True)
    obj["_updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(EVENT_CACHE, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)


def _fred_series(series_id, tries=3):
    """抓 FRED CSV，返回 [(date, value)]。失败返回 None。"""
    import requests
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    last = None
    for _ in range(tries):
        try:
            r = requests.get(url, timeout=10, headers=h)
            if r.status_code == 200 and "observation_date" in r.text:
                out = []
                for line in r.text.strip().split("\n")[1:]:
                    p = line.split(",")
                    if len(p) < 2: continue
                    v = p[1].strip()
                    if v in ("", ".", "NA"): continue
                    try: out.append((p[0], float(v)))
                    except ValueError: pass
                if out: return out
        except Exception as e:
            last = e
        time.sleep(0.25)
    return None


def _next_fomc_info():
    """v0.6.7：下次 FOMC 会议——只依据官方日历，不再用近似日期。

    规则：
      1. 有官方数据 → confirmed=True，给出开始/结束日、来源、抓取时间、倒计时。
      2. 抓取失败 → confirmed=False，status=unverified，start/end 为 None，
         days_to_meeting 为 None（不倒计时），页面显示"待核实"。
      3. 绝不把估算日期填进 start_date，也不拿估算日算倒计时。
    """
    today = datetime.date.today()
    doc = fetch_fomc_official()
    meetings = doc.get("meetings") or []
    upcoming = []
    for mt in meetings:
        try:
            end = datetime.date.fromisoformat(mt["end"])
        except Exception:
            continue
        if end >= today:
            upcoming.append(mt)
    upcoming.sort(key=lambda x: (x["start"], x["end"]))

    base_note = ("概率为模型基于 DGS2 利率变化的推断，非 CME FedWatch 等市场交易隐含概率；"
                 "会议日期来自美联储官网日历，不是估算值。")

    if upcoming:
        mt = upcoming[0]
        start = datetime.date.fromisoformat(mt["start"])
        end = datetime.date.fromisoformat(mt["end"])
        days = (start - today).days
        if days > 0:
            state, state_label = "upcoming", "距开始 %d 天" % days
        elif days == 0:
            state, state_label = "starts_today", "今日开始"
        elif end >= today:
            state, state_label = "ongoing", "进行中（第 %d 天）" % ((today - start).days + 1)
        else:
            state, state_label = "upcoming", ""
        stale_note = ""
        if doc.get("stale"):
            stale_note = "（本次抓取失败，使用 %s 的官方缓存）" % (doc.get("fetched_at") or "未知时间")
        return {
            "status": "confirmed",
            "confirmed": True,
            "start_date": mt["start"],
            "end_date": mt["end"],
            "date_label": "%s 至 %s" % (mt["start"], mt["end"]),
            "month_label": mt.get("month_label"),
            "days_to_meeting": days,
            "meeting_state": state,
            "countdown_label": state_label,
            "countdown_basis": "开始日 %s（官方）− 今日 %s = %d 天" % (mt["start"], today.isoformat(), days),
            "window": "下次 FOMC 会议（%s 开始）前" % mt["start"],
            "source": doc.get("source") + stale_note,
            "source_url": doc.get("source_url") or FOMC_SOURCE_URL,
            "fetched_at": doc.get("fetched_at"),
            "statement_url": mt.get("statement_url"),
            "next_meeting_est": mt["start"],   # 兼容旧前端字段名（值是官方值，非估算）
            "note": base_note,
            "all_upcoming": [{"start": x["start"], "end": x["end"]} for x in upcoming[:4]],
        }

    # 官方数据不可用 / 已无未来会议 → 待核实，不倒计时
    err = doc.get("error")
    return {
        "status": "unverified",
        "confirmed": False,
        "start_date": None,
        "end_date": None,
        "date_label": "待核实",
        "days_to_meeting": None,
        "meeting_state": "unverified",
        "countdown_label": "待核实，不计倒计时",
        "countdown_basis": None,
        "window": "未来 1 个月（会议日待核实）",
        "source": doc.get("source") or "待核实",
        "source_url": doc.get("source_url") or FOMC_SOURCE_URL,
        "fetched_at": doc.get("fetched_at"),
        "next_meeting_est": None,
        "note": ("未能从美联储官网取得可核实的会议日期%s；"
                 "按规则不提供估算日期、不计算倒计时。请人工核对 federalreserve.gov。"
                 % (("（%s）" % err) if err else "")),
    }


def fed_probabilities(scores=None, market=None):
    """Fed 政策情景概率。
    仅用 DGS2（60交易日变化）推断政策信号强弱；DFF 只记录不参与计算；
    数据不足时用工程先验并明确标注 source='prior'。
    """
    prior = {s["key"]: s["default_prob"] for s in C.FED_SCENARIOS}
    source = "prior"
    detail = {}
    cache = _load_cache()
    try:
        dgs2 = _fred_series("DGS2")
        dff = _fred_series("DFF")
        if dgs2 and len(dgs2) > 61:
            chg_bp = (dgs2[-1][1] - dgs2[-61][1]) * 100  # 近60交易日2Y变化
            detail["dgs2"] = round(dgs2[-1][1], 3)
            detail["dgs2_60d_ago"] = round(dgs2[-61][1], 3)   # v0.6.2：前值可核查
            detail["dgs2_chg_60d_bp"] = round(chg_bp, 1)
            detail["dgs2_date"] = dgs2[-1][0]
            detail["dgs2_60d_date"] = dgs2[-61][0]
            detail["dff"] = round(dff[-1][1], 3) if dff else None
            # v0.6.4：DFF 实际【不参与】公式，只作为政策利率水平参考展示。
            # 之前来源标签写 "DGS2/DFF 隐含推断" 会让用户以为两个序列都进了公式。
            detail["dff_used"] = False
            detail["dff_note"] = "DFF(有效联邦基金利率) 仅作水平参考展示，未进入概率公式"
            detail["inputs_used"] = ["DGS2"]
            detail["date"] = dgs2[-1][0]
            # 2Y明显下行=降息预期升温 -> 提高 dovish；上行 -> 提高 hawkish
            tilt = np.clip(-chg_bp/150, -1, 1)  # ±150bp 映射 ±1
            detail["tilt"] = round(float(tilt), 4)            # v0.6.2：披露tilt计算结果
            detail["tilt_def"] = "tilt=clip(-ΔDGS2_60d_bp/150, -1, 1)"
            p_dovish = np.clip(prior["dovish"] + tilt*0.25, 0.05, 0.80)
            p_hawkish = np.clip(prior["hawkish"] - tilt*0.15, 0.05, 0.60)
            p_hold = 1 - p_dovish - p_hawkish
            if p_hold < 0.05:
                p_hold = 0.05
                tot = p_dovish + p_hawkish
                p_dovish, p_hawkish = p_dovish/tot*0.95, p_hawkish/tot*0.95
            # v0.6.1：精确归一化后再 round，保证三项合计=1（避免36+47+18=101%）
            raw = {"hawkish":float(p_hawkish), "hold":float(p_hold), "dovish":float(p_dovish)}
            tot = sum(raw.values())
            probs = {k:round(v/tot, 4) for k, v in raw.items()}
            # 修正四舍五入残差：把差额补给最大项
            resid = round(1.0 - sum(probs.values()), 4)
            if abs(resid) >= 1e-6:
                mk = max(probs, key=probs.get)
                probs[mk] = round(probs[mk] + resid, 4)
            source = "FRED DGS2 隐含推断(模型估计,非市场隐含)"
            meta = _next_fomc_info()
            detail["formula"] = (" tilt=clip(-ΔDGS2_60d_bp/150,-1,1); "
                                 "P_鸽派信号=clip(0.40+0.25·tilt,0.05,0.80); "
                                 "P_鹰派信号=clip(0.15-0.15·tilt,0.05,0.60); "
                                 "P_维持=1-P_鸽派-P_鹰派; 归一化"
                                 "（仅DGS2进入公式；DFF未参与）")
            detail["scenario_note"] = C.FED_SCENARIO_NOTE
            _save_cache({**cache, "fed": {"probs":probs, "detail":detail, "source":source,
                                          "meta":meta, "logic_version": FED_LOGIC_VERSION}})
            return {"probs":probs, "source":source, "detail":detail, "estimated":True,
                    "meta":meta, "is_market_implied":False}
    except Exception as e:
        detail["error"] = str(e)[:80]
    # 回退缓存
    cached = cache.get("fed")
    meta = _next_fomc_info()
    if cached and cached.get("probs") and cached.get("logic_version") == FED_LOGIC_VERSION:
        return {"probs":cached["probs"], "source":cached.get("source","cache")+"(缓存)",
                "detail":cached.get("detail",{}), "estimated":True, "stale":True,
                # v0.6.7：meta 一律用本次实时计算的官方日历结果，
                # 不复用缓存里的 meta（旧缓存可能带着已被废弃的估算会议日）。
                "meta":meta, "is_market_implied":False}
    return {"probs":prior, "source":"工程先验(无实时隐含数据)", "detail":detail,
            "estimated":False, "meta":meta, "is_market_implied":False}


def macro_events_status(market=None, scores=None, calendar=None):
    """美国宏观事件状态：用 FRED 最新值 + 趋势，给出'预期差'代理判断。

    v0.6.7 时效性口径（评审要求）：
      · 观察期（observation_period）≠ 官方发布日期（release_date）≠ 本地抓取时间（last_updated）
      · 超过有效期 → data_status="real_stale" + expired=True，页面标红警告
      · 无市场一致预期 → market_expected=None，绝不拿前值冒充

    v0.6.9：接入官方发布日历（calendar）后，
      · 实际发布日期（actual_release_date）与预计发布日期（expected_release_date）分开保存；
      · 已发布的数据不再标"待核实"；只有官方页面确实不可访问时才标"官方不可达"。
    """
    cache = _load_cache()
    out = []
    series_map = {
        "cpi": ("CPIAUCSL", "美国CPI", True),
        "core_cpi": ("CPILFESL", "美国核心CPI", True),
        "pce": ("PCEPI", "美国PCE", True),
        "core_pce": ("PCEPILFE", "美国核心PCE", True),
        "unemployment": ("UNRATE", "失业率", False),
        "real_rate": ("DFII10", "10Y实际利率", False),
    }
    for key, item in series_map.items():
        sid, name, is_index = item[0], item[1], item[2]
        entry = dict(key=key, name=name, cat="us_macro")
        try:
            memo = _series(sid)
            s = memo.get("series")
            if s and len(s) >= 2:
                latest, prev = s[-1][1], s[-2][1]
                chg = latest - prev
                trend = (latest - s[-4][1]) if len(s) >= 4 else (latest - prev)
                entry.update({
                    "value":round(latest,3), "prev":round(prev,3),
                    "change":round(chg,3), "trend":round(trend,3),
                    "date":s[-1][0], "source":f"FRED {sid}",
                    "source_url": f"https://fred.stlouisfed.org/series/{sid}",
                    "real_data":True,
                    "impression":("上行" if chg>0 else "下行" if chg<0 else "持平"),
                })
                # v0.6.1：通胀指数必须转成同比/环比增速，指数水平对黄金无直接意义
                # v0.6.1 硬伤修复：区分「前值」「实际公布」「市场预期」「预期差」
                # 上一版把"本期指数-上期指数"误标为"超预期"，这是指数环比变化，不是预期差。
                # 市场一致预期无免费源 → 明确置None，绝不拿前值冒充预期。
                entry["actual"] = round(latest, 3)         # 实际公布值（FRED观测值）
                entry["previous"] = round(prev, 3)         # 上一期真实数据（前值）
                entry["mom_change"] = round(chg, 3)        # 环比变化（指数点位），≠预期差
                entry["market_expected"] = None            # 市场一致预期：无免费源
                entry["surprise"] = None                   # 预期差=实际-市场预期：无法计算
                entry["expectation_note"] = ("暂无市场一致预期，无法计算预期差。"
                                             "上面的变化量是指数环比(本期-前值)，不是超预期。")
                # v0.6.7：三个时间口径分字段存放，禁止混用
                entry.update(_health_fields(sid, s, memo.get("fetched_at"), calendar=calendar))
                if is_index:
                    mom = (latest/prev - 1)*100 if prev else 0.0
                    if len(s) >= 13:
                        yoy = (latest/s[-13][1] - 1)*100
                        yoy_base = s[-13][0]
                        yoy_note = ""
                    elif len(s) >= 2:
                        yoy = (latest/s[0][1] - 1)*100
                        yoy_base = s[0][0]
                        yoy_note = "样本不足12期，以最早值为基准"
                    else:
                        yoy, yoy_base, yoy_note = None, None, "样本不足"
                    entry.update({
                        "is_index": True,
                        "mom_pct":round(mom,2),
                        "yoy_pct":round(yoy,2) if yoy is not None else None,
                        "yoy_base_date":yoy_base,
                        "yoy_note":yoy_note,
                        "unit":"指数(1982-84=100)" if "cpi" in key else "指数",
                    })
            else:
                entry.update(_health_fields(sid, None, memo.get("fetched_at"), calendar=calendar))
                entry.update({"real_data":False, "impression":"数据不可用"})
        except Exception:
            cached = (cache.get("macro") or {}).get(key)
            if cached:
                entry.update({**cached, "stale":True})
            else:
                entry.update({"real_data":False, "impression":"数据不可用"})
                entry.update(_health_fields(sid, None, None))
        out.append(entry)
    # 无稳定公开API的事件（NFP/GDP）明确标注需要人工/事件日历
    # v0.6.9：NFP 的【发布日】可从官方发布日历确认（Employment Situation），
    # 但数值本身仍无免费公开 API → 仍标"人工待核对"，绝不编造数值。
    _nfp_info = ((calendar or {}).get("by_series") or {}).get("Employment Situation") or {}
    _nfp_act = _nfp_info.get("last_actual_release_date")
    _nfp_exp = _nfp_info.get("next_expected_release_date")
    for key, name in [("nfp","非农就业"), ("gdp","GDP")]:
        e = dict(key=key, name=name, cat="us_macro",
                 real_data=False, data_status="manual_pending",
                 data_status_label="人工待核对",
                 impression="需事件日历/人工核对",
                 observation_period=None, release_date=None,
                 release_status="unverified", last_updated=None,
                 source="无稳定免费公开API",
                 note="无稳定免费公开API，不编造预期值；观察期与发布日期均需人工核对")
        if key == "nfp":
            e.update({
                "actual_release_date": _nfp_act,
                "actual_release_ref_period": _nfp_info.get("last_actual_release_ref_period"),
                "actual_published_at": _nfp_info.get("last_actual_published_at"),
                "expected_release_date": _nfp_exp,
                "expected_release_ref_period": _nfp_info.get("next_expected_release_ref_period"),
                "expected_published_at": _nfp_info.get("next_expected_published_at"),
                "release_source": _nfp_info.get("source"),
                "release_source_url": _nfp_info.get("source_url"),
                "release_status": "confirmed" if _nfp_act else "scheduled" if _nfp_exp else "unverified",
                "release_source_kind": "snapshot" if _nfp_act else "none",
                "observation_period_is_not_release_date": True,
                "release_note": ("非农【发布日】取自 BLS 官方发布日历（Employment Situation），"
                                 "与统计期分开保存；但非农数值本身无免费公开 API，"
                                 "仍需人工核对，本系统不编造数值。"),
            })
        out.append(e)
    _save_cache({**cache, "macro":{e["key"]:e for e in out}})
    return out


# ---------------------------------------------------------------------------
# v0.6.7：数据时效性台账
# ---------------------------------------------------------------------------
# max_lag = 允许的最大滞后（自然日），超过即判"已过期"。
# 月频序列以"统计月最后一天"为计时起点，避免把月初 1 号当观测日多算 30 天。
FRESHNESS_RULES = {
    "DGS2":     dict(freq="日频", max_lag=7,  release_rule="FRED H.15，每交易日更新（T+1）"),
    "DFF":      dict(freq="日频", max_lag=7,  release_rule="FRED DFF，每交易日更新（T+1）"),
    "DFII10":   dict(freq="日频", max_lag=7,  release_rule="FRED DFII10（TIPS），每交易日更新（T+1）"),
    "CPIAUCSL": dict(freq="月频", max_lag=60, release_rule="BLS 通常次月中旬发布上月 CPI（规律说明，非确认日期）"),
    "CPILFESL": dict(freq="月频", max_lag=60, release_rule="BLS 通常次月中旬发布上月核心 CPI（规律说明，非确认日期）"),
    "PCEPI":    dict(freq="月频", max_lag=65, release_rule="BEA 通常次月下旬发布上月 PCE（规律说明，非确认日期）"),
    "PCEPILFE": dict(freq="月频", max_lag=65, release_rule="BEA 通常次月下旬发布上月核心 PCE（规律说明，非确认日期）"),
    "UNRATE":   dict(freq="月频", max_lag=45, release_rule="BLS 通常次月第一个周五发布就业报告（规律说明，非确认日期）"),
}

SERIES_NAME = {
    "DGS2": "2年期美债收益率", "DFF": "有效联邦基金利率(DFF)",
    "DFII10": "10年期实际利率(TIPS)", "CPIAUCSL": "美国CPI",
    "CPILFESL": "美国核心CPI", "PCEPI": "美国PCE",
    "PCEPILFE": "美国核心PCE", "UNRATE": "失业率",
}

_SERIES_MEMO = {}


def _series(sid, ttl=300):
    """进程内短缓存：同一轮渲染里 8 条序列各只抓一次。"""
    now = time.time()
    m = _SERIES_MEMO.get(sid)
    if m and (now - m["ts"]) < ttl:
        return m
    s = _fred_series(sid)
    m = {"series": s, "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"), "ts": now,
         "error": None if s else "抓取失败或无数据"}
    _SERIES_MEMO[sid] = m
    return m


def _period_end(last):
    """月度序列的统期末日；日频序列返回当日。"""
    nxt = (last.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return nxt - datetime.timedelta(days=1)


def _release_info(sid, series, calendar, today=None):
    """取该序列的【实际发布日期】与【预计发布日期】（两者分开，绝不互相顶替）。

    v0.6.9：不再使用"待核实"这种含混说法。
      · 官方发布日历已确认 → release_status="confirmed"（已发布）
      · 官方发布日历已确认但本期还没发布 → release_status="scheduled"（预计）
      · 官方页面不可访问且无可用官方快照 → release_status="official_unreachable"
      · 日频序列（美债收益率/联邦基金利率）→ release_status="daily_publication"

    统计期（observation_period）只用于说明"这份数据是哪一期"，
    绝不当作发布日期使用；发布日期一律取自官方发布日历。
    """
    today = today or datetime.date.today()
    rule = FRESHNESS_RULES.get(sid) or {}
    base = {
        "actual_release_date": None,
        "actual_release_ref_period": None,
        "actual_published_at": None,
        "expected_release_date": None,
        "expected_release_ref_period": None,
        "expected_published_at": None,
        "release_status": "unknown",
        "release_source": None,
        "release_source_kind": "none",
        "release_source_url": None,
        "release_note": "",
        "observation_period_is_not_release_date": True,
    }

    # ---- 日频序列：观测日即发布日（每日公布），不适用月度发布日历 ----
    if rule.get("freq") == "日频":
        obs = series[-1][0] if series else None
        base.update({
            "actual_release_date": obs,
            "actual_release_ref_period": obs,
            "actual_published_at": obs,
            "release_status": "daily_publication",
            "release_source": "FRED（每日公布）",
            "release_source_kind": "live",
            "release_source_url": "https://fred.stlouisfed.org/series/%s" % sid,
            "release_note": ("日频序列每日公布，观测日即发布日；"
                             "不适用 BLS/BEA 月度发布日历，故不参与月度发布日核对。"),
        })
        return base

    # ---- 月频序列：按发布日历核对 ----
    cal = calendar or {}
    series_ids = (MC.RELEASE_TARGETS.get(_RELEASE_NAME_BY_SERIES.get(sid) or "") or {}).get("series_ids") or []
    rel_name = _RELEASE_NAME_BY_SERIES.get(sid)
    by_series = cal.get("by_series") or {}
    info = by_series.get(rel_name) or {}

    obs = series[-1][0] if series else None
    obs_kind, obs_key = (MC.month_key_from_iso(obs) if obs else ("none", ""))

    # 找到"发布本期数据"的那次发布事件（参考期与观察期一致）
    actual = None
    for e in cal.get("past_events") or []:
        if e.get("name") != rel_name:
            continue
        k, key = MC.ref_period_to_month(e.get("ref_period"))
        if k == "month" and key == obs_key:
            actual = e
            break
    # 兜底：日历里最近一次已发布的同名发布（当期数据尚未发布时给出上一期发布日）
    if actual is None and info.get("last_actual_release_date"):
        actual = {"date": info["last_actual_release_date"],
                  "time": "", "ref_period": info.get("last_actual_release_ref_period") or "",
                  "source": info.get("source"), "source_url": info.get("source_url")}
    if actual:
        base.update({
            "actual_release_date": actual.get("date"),
            "actual_release_ref_period": actual.get("ref_period"),
            "actual_published_at": ("%s %s" % (actual.get("date"), actual.get("time") or "")).strip(),
            "release_source": actual.get("source"),
            "release_source_url": actual.get("source_url"),
            "release_status": "confirmed",
            "release_source_kind": "snapshot",
            "release_note": ("实际发布日期取自官方发布日历（%s）；"
                             "本期观察期为 %s，两者分列不同字段，不得互换。"
                             % (actual.get("source"), obs)),
        })
    if info.get("next_expected_release_date"):
        base.update({
            "expected_release_date": info.get("next_expected_release_date"),
            "expected_release_ref_period": info.get("next_expected_release_ref_period"),
            "expected_published_at": info.get("next_expected_published_at"),
        })
        if base["release_status"] == "unknown":
            base.update({
                "release_status": "scheduled",
                "release_source": info.get("source"),
                "release_source_url": info.get("source_url"),
                "release_note": ("本期数据的官方发布日期尚未到来；"
                                 "下一次发布日为 %s（预计，官方发布日历）。"
                                 % info.get("next_expected_release_date")),
            })
    if base["release_status"] == "unknown":
        srcs = {s.get("source"): s for s in (cal.get("sources") or [])}
        unreachable = [s for s in srcs.values() if s.get("status") in ("unreachable", "empty")]
        if unreachable:
            base.update({
                "release_status": "official_unreachable",
                "release_note": ("官方发布日历此刻不可访问（%s），且无可用官方快照；"
                                 "因此不给出发布日期，也不使用观察期代替。"
                                 % (unreachable[0].get("error") or unreachable[0].get("source"))),
            })
        else:
            base.update({
                "release_status": "not_scheduled",
                "release_note": "官方发布日历中未找到与本期观察期对应的发布事件。",
            })
    # 标注本次日期是来自实时抓取还是官方快照
    srcs = {s.get("source"): s for s in (cal.get("sources") or [])}
    s = srcs.get(base.get("release_source"))
    if s:
        base["release_source_kind"] = "live" if s.get("status") == "live" else "snapshot"
        if s.get("status") != "live":
            base["release_note"] += ("（官方页面此刻不可访问，日期取自 %s 的官方快照）"
                                     % (s.get("snapshot_fetched_at") or "历史官方快照"))
    return base


def _health_fields(sid, series, fetched_at, today=None, calendar=None):
    """返回时效性字段：观察期 / 【实际发布日期】/【预计发布日期】/ 更新时间 / 状态 / 过期判定。"""
    rule = FRESHNESS_RULES.get(sid, dict(freq="未知", max_lag=30, release_rule="—"))
    today = today or datetime.date.today()
    base = {
        "freq": rule["freq"],
        "max_lag_days": rule["max_lag"],
        "release_rule": rule["release_rule"],
        # 本地抓取时间，不是官方"数据更新时间"
        "last_updated": fetched_at,
        "last_updated_label": "本地最近抓取时间（非官方数据更新时间）",
    }
    base.update(_release_info(sid, series, calendar or {}, today=today))
    if not series:
        base.update({
            "observation_period": None, "observation_period_label": None,
            "staleness_days": None, "expired": True,
            "data_status": "unavailable", "data_status_label": "不可用",
            "expiry_note": "无数据，无法判断时效性",
        })
        return base
    last = datetime.date.fromisoformat(series[-1][0])
    if rule["freq"] == "月频":
        end = _period_end(last)
        obs_label = last.strftime("%Y-%m") + "（统计月）"
    else:
        end = last
        obs_label = last.isoformat()
    stale = (today - end).days
    expired = stale > rule["max_lag"]
    base.update({
        "observation_period": series[-1][0],
        "observation_period_label": obs_label,
        "period_end": end.isoformat(),
        "staleness_days": stale,
        "expired": expired,
        "data_status": "real_stale" if expired else "real_fresh",
        "data_status_label": "真实·已过期" if expired else "真实·有效期内",
        "expiry_note": ("距统计期末 %d 天，超过 %s有效期阈值 %d 天 → 已过期，结论应打折"
                        % (stale, rule["freq"], rule["max_lag"])) if expired else
                       ("距统计期末 %d 天，在 %d 天有效期阈值内" % (stale, rule["max_lag"])),
    })
    return base


def series_health(today=None, calendar=None):
    """v0.6.7：全部序列的时效性台账（含 DGS2 / DFF，共 8 条）。

    v0.6.9：接入官方发布日历后，每条月频序列都会带上
    【实际发布日期】与【预计发布日期】（分开保存），不再统一写"待核实"。
    """
    rows = []
    for sid in ("DGS2", "DFF", "DFII10", "CPIAUCSL", "CPILFESL", "PCEPI", "PCEPILFE", "UNRATE"):
        memo = _series(sid)
        s = memo.get("series")
        h = _health_fields(sid, s, memo.get("fetched_at"), today=today, calendar=calendar)
        h.update({
            "series_id": sid,
            "name": SERIES_NAME[sid],
            "source": "FRED %s" % sid,
            "source_url": "https://fred.stlouisfed.org/series/%s" % sid,
            "latest_value": round(s[-1][1], 3) if s else None,
            "latest_period": s[-1][0] if s else None,
            "error": memo.get("error"),
        })
        rows.append(h)
    return rows


def geopolitical_status(market=None, scores=None):
    """地缘政治状态：用 VIX / 美元 / ETF 等公开行情代理，明确标注为代理。"""
    cache = _load_cache()
    out = []
    vix = None
    # 尝试从 FRED VIXCLS 取
    try:
        s = _fred_series("VIXCLS")
        if s and len(s) >= 2:
            vix = {"value":round(s[-1][1],2), "prev":round(s[-2][1],2),
                   "date":s[-1][0], "source":"FRED VIXCLS", "real_data":True}
    except Exception:
        pass
    if not vix:
        vix = {"value":None, "source":"VIX不可用", "real_data":False}
    out.append(dict(key="risk_stress", name="市场风险压力(VIX)", cat="geopolitical", **vix))
    for key, name in [("ukraine","俄乌局势"),("middle_east","中东局势"),
                      ("great_power","大国关系"),("military","重大军事冲突")]:
        out.append(dict(key=key, name=name, cat="geopolitical", real_data=False,
                        impression="无稳定公开API，需新闻/事件日历人工核对",
                        note="地缘事件不做量化打分，情景树中以'地缘风险情景'统一代理"))
    return out


def market_risk_status(market=None, scores=None):
    """资金与市场风险：从引擎已有实时行情提取。"""
    scores = scores or {}
    out = []
    def entry(key, name, value, real):
        return dict(key=key, name=name, cat="market_risk", value=value, real_data=real)
    if market and "dxy" in market:
        try:
            dxy = market["dxy"]["series"][-1] if "series" in market["dxy"] else market["dxy"]["rows"][-1]["close"]
            out.append(entry("usd_surge","美元指数",round(float(dxy),2),True))
        except Exception: pass
    if "dxy" in scores:
        # v0.6.2 P0-4：score 已完成方向翻转（正=利多黄金）。
        # dxy score = -1 × 美元Z值，故：正=美元走弱→利多；负=美元走强→利空。
        # 旧文案"负=美元走弱利多黄金"符号解释相反，已修正。
        out.append(dict(key="usd_momentum", name="美元动量(因子)", cat="market_risk",
                        value=scores["dxy"], real_data=True,
                        impression=("正=美元走弱→利多黄金" if scores["dxy"]>0
                                    else "负=美元走强→利空黄金")))
    if "etf" in scores:
        out.append(dict(key="etf_flow", name="ETF持仓(因子)", cat="market_risk",
                        value=scores["etf"], real_data=True,
                        impression="正=资金流入利多" if scores["etf"]>0 else "负=资金流出利空"))
    for key, name in [("yield_surge","美债收益率"),("equity_crash","全球股市"),
                      ("cb_buying","央行购金")]:
        out.append(dict(key=key, name=name, cat="market_risk", real_data=False,
                        impression="由主模型因子/情景树间接反映"))
    return out


def fomc_calendar_summary(doc=None):
    """官方日历抓取结果的摘要（供页面交代数据来源与抓取时间）。"""
    doc = doc or fetch_fomc_official()
    years = sorted({m["year"] for m in (doc.get("meetings") or [])})
    return {
        "status": doc.get("status"),
        "confirmed": doc.get("confirmed"),
        "meeting_count": len(doc.get("meetings") or []),
        "years": years,
        "source": doc.get("source"),
        "source_url": doc.get("source_url"),
        "fetched_at": doc.get("fetched_at"),
        "error": doc.get("error"),
        "meetings": [{"start": m["start"], "end": m["end"]} for m in (doc.get("meetings") or [])],
    }


def build_events(market=None, scores=None, calendar=None):
    """装配完整未来事件图景。

    v0.6.9：calendar 为官方宏观发布日历（BLS / BEA / FOMC），
    传入后每条序列会带【实际发布日期】与【预计发布日期】。
    """
    fed = fed_probabilities(scores, market)
    fomc = fetch_fomc_official()
    if calendar is None:
        try:
            calendar = MC.build_calendar(refresh=True)
        except Exception:
            calendar = {"sources": [], "events": [], "past_events": [], "by_series": {}}
    health = series_health(calendar=calendar)
    events = {
        "fed": fed,
        "macro": macro_events_status(market, scores, calendar=calendar),
        "series_health": health,
        "stale_series": [h["series_id"] for h in health if h.get("expired")],
        "geopolitical": geopolitical_status(market, scores),
        "market_risk": market_risk_status(market, scores),
        "catalog": C.EVENT_CATALOG,
        "categories": C.EVENT_CATEGORIES,
        "schema_version": EVENTS_SCHEMA_VERSION,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        # v0.6.7：官方日历抓取结果本身也要暴露，便于页面上交代"数据从哪来、什么时候取的"
        "fomc_calendar": fomc_calendar_summary(fomc),
        # v0.6.9：官方宏观发布日历（未来事件 + 各指标实际/预计发布日期）
        "macro_calendar": calendar,
    }
    # 统计真实数据覆盖率
    all_entries = events["macro"] + events["geopolitical"] + events["market_risk"]
    events["real_data_count"] = sum(1 for e in all_entries if e.get("real_data"))
    events["total_count"] = len(all_entries)
    events["note"] = ("市场预期与实际结果的差值比事件本身更重要。"
                      "Fed 三项为政策信号强度估计，仅由 DGS2 推断（非CME官方、非实际加息降息概率）；"
                      "FOMC 会议日期取自 federalreserve.gov 官方日历，抓取失败时标为待核实且不估算；"
                      "CPI/核心CPI/PCE/核心PCE/失业率的【实际发布日期】取自 BLS/BEA 官方发布日历，"
                      "与统计期分开保存；地缘事件无稳定公开API时不做量化打分。")
    events["fed_naming"] = C.FED_SCENARIO_NOTE
    return events
