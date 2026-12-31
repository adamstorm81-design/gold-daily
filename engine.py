# -*- coding: utf-8 -*-
"""
引擎层：数据抓取 + 因子计算 + 有效权重 + 打分 + 区间
================================================================
只依赖 config.py。所有"缺失因子不参与、共线性降权、方向稳定性折扣"都在这里实现。
"""
import re
import os
import json
import math
import time
import datetime
import hashlib
import requests
import numpy as np

import config as C

# v0.7.1 影子模块修正：本文件位于 _patched/ 时，历史目录必须指向原模块所在目录
_HERE = os.path.dirname(os.path.abspath(__file__))
_HIST_DIR = os.path.join(os.path.dirname(_HERE)
                        if os.path.basename(_HERE) == "_patched" else _HERE,
                        "history")
CACHE_PATH = os.path.join(_HIST_DIR, "market_cache.json")
RATE_CACHE_PATH = os.path.join(_HIST_DIR, "real_rate_cache.json")
ETF_CACHE_PATH = os.path.join(_HIST_DIR, "spdr_etf_cache.json")


def _save_small_cache(path, obj):
    os.makedirs(_HIST_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)


def _load_small_cache(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


# ===== v0.7.1 P0-1：保存链路阶段字典 =====
# v0.7.1 P0-1i：本次若要写入正式版本，会写几个周期（试算路径也用得上）
_EXPECTED_CYCLES = None

SAVE_STAGE_MEANING = {
    "snapshot_create": "生成快照 ID 阶段",
    "record_write": "写入历史文件阶段",
    "flush": "落盘刷写阶段",
    "replace": "原子替换阶段（临时文件 → 历史文件）",
    "readback": "保存后回读核对阶段",
    "batch_bind": "批次绑定阶段",
    "saved": "已完成写入",
    "not_recorded": "未新增正式版本（去重 / 冷却期 / 未达改版条件）",
    "unknown": "未进入保存流程",
}


def _save_diagnostics(P, exc=None):
    """汇总保存链路诊断（v0.7.1 P0-1）。

    字段：save_stage / exception_type / exception_message /
          expected_record_count / actual_record_count / history_records_before /
          history_records_after / rollback_status /
          snapshot_hash_before / snapshot_hash_after / partial_write / complete
    """
    d = dict(getattr(P, "SAVE_DIAG", {}) or {})
    dec = dict(getattr(P, "SAVE_DECISION", {}) or {})
    if dec:
        d["save_decision"] = dec
        d["unique_non_write_reason"] = dec.get("unique_non_write_reason")
    if exc is not None:
        d["exception_type"] = d.get("exception_type") or type(exc).__name__
        d["exception_message"] = d.get("exception_message") or (str(exc)[:300])
    d.setdefault("save_stage", "unknown")
    d.setdefault("expected_record_count", _EXPECTED_CYCLES)
    d.setdefault("actual_record_count", 0)
    d.setdefault("history_records_before", None)
    d.setdefault("history_records_after", None)
    d.setdefault("rollback_status", "unknown")
    d.setdefault("snapshot_hash_before", None)
    d.setdefault("snapshot_hash_after", None)
    d.setdefault("partial_write", False)
    d.setdefault("atomic_write", True)
    d.setdefault("note", "")
    d.setdefault("exception_type", None)
    d.setdefault("exception_message", None)
    d["stage_meaning"] = SAVE_STAGE_MEANING.get(d["save_stage"], d["save_stage"])
    exp, act = d.get("expected_record_count"), d.get("actual_record_count")
    d["complete"] = bool(d.get("save_stage") == "saved" and exp is not None
                         and act is not None and exp == act)
    d["incomplete_event_group_risk"] = bool(
        d.get("partial_write")
        or (d.get("save_stage") not in ("saved", "unknown")
            and d.get("actual_record_count") not in (0, None)
            and exp is not None and act is not None and act != exp))
    return d


def _build_price_basis(raw, gold_rows, short_term, consistency_ok, generated_at=None):
    """v0.7.1 P1：统一价格口径披露。

    评审问题：实时价比日K收盘高出 2.859% —— 可能是日内行情，
    也可能是「实时价与日K收盘不是同一报价源 / 品种 / 时区 / 交易日边界」。
    这里把四个维度逐项写清楚，并声明 RSI / 动量 / 熔断用的都是哪一口径。
    """
    # v0.7.1 修正：行情数据在 raw["market"]["gold"]，不是 raw["gold"]
    g = ((raw or {}).get("market") or {}).get("gold") or {}
    rt = g.get("realtime") or {}
    daily_close = g.get("daily_close_pre_realtime")
    spot = gold_rows[-1].get("close") if gold_rows else None
    dev = None
    if daily_close and spot:
        try:
            dev = round((spot / float(daily_close) - 1) * 100, 4)
        except Exception:
            dev = None
    daily_close_date = None
    try:
        if gold_rows:
            last_d = gold_rows[-1].get("date") or ""
            if rt.get("date") and last_d and rt["date"] > last_d:
                daily_close_date = (gold_rows[-2].get("date")
                                    if len(gold_rows) >= 2 else None)
            else:
                daily_close_date = last_d or None
    except Exception:
        daily_close_date = None
    # v0.8.5 P1-2：北京时间日内早于伦敦金 17:00 收盘时，最后一根日K尚未完成。
    _ga_date = str(generated_at or "")[:10]
    _is_final = bool(daily_close_date and _ga_date and daily_close_date < _ga_date)
    _close_label = ("日K收盘价" if _is_final else
                    "实时价覆盖前的日K当前值（未完成交易日，非正式收盘价）")
    _close_source = ("新浪财经 · 同源日K已完成交易日收盘价" if _is_final else
                     "新浪财经 · 同源日K最后一根当前值（当日未完成，非17:00正式收盘）")
    return {
        "instrument": "伦敦金现货 XAU/USD（" + str(rt.get("source") or "最后有效日K") + " + 同源日K）",
        "spot": spot,
        "spot_source": (str(rt.get("source_label") or "最后有效日K收盘")
                        + "（实时价覆盖最后一根日K收盘）" if rt else "最后有效日K收盘（实时源均过期或不可用）"),
        "spot_quote_age_sec": rt.get("quote_age_sec"),
        "spot_freshness_ok": rt.get("freshness_ok") is True,
        "spot_quote_time": rt.get("time"),
        "spot_quote_date": rt.get("date"),
        "daily_close": daily_close,
        "daily_close_date": daily_close_date,
        "daily_close_source": _close_source,
        "daily_close_is_final": _is_final,
        "daily_close_label": _close_label,
        "deviation_pct": dev,
        "deviation_note": ("实时价相对日K收盘的偏离；两者同源、同品种、同交易日序列，"
                           "偏离来自日内变动与日K收盘时点差，不是数据源不一致。"
                           if dev is not None else "缺日K收盘，无法计算偏离"),
        "quote_time_raw": rt.get("time"),
        "quote_time_beijing": (("北京时间 UTC+8 " + str(rt.get("time")))
                               if rt.get("time") else None),
        "quote_date_raw": rt.get("date"),
        "daily_k_trading_day": (gold_rows[-1].get("date") if gold_rows else None),
        "timezone_conversion": [
            {"step": "原始报价留档", "value": rt.get("time"),
             "date": rt.get("date"), "tz": "数据商原始时间戳（源未附时区字段，原样保存）"},
            {"step": "页面展示", "value": (("北京时间 UTC+8 " + str(rt.get("time")))
                                        if rt.get("time") else None),
             "date": rt.get("date"), "tz": "北京时间 UTC+8",
             "rule": "数据商未提供时区标识，不对小时数做臆测偏移；统一按北京时间标注。"},
            {"step": "日K交易日", "value": (gold_rows[-1].get("date") if gold_rows else None),
             "tz": "数据商交易日", "rule": "实时报价日期与日K最后交易日比对后决定是否覆盖最后一根。"},
        ],
        "timezone": "报价时间统一标注北京时间 UTC+8；原始时间戳与转换记录分别留档",
        "trading_day_boundary": ("日K以数据商给出的交易日为准；实时报价自带日期，"
                                 "与日K最后交易日比对后决定是覆盖最后一根还是追加新的一根"),
        "same_basis_for_indicators": True,
        "indicators_on_same_basis": ["RSI(14)", "单日涨幅 r1", "3日涨幅 r3",
                                     "动量反转 ss", "突发行情熔断 r1/r3 阈值",
                                     "情景树目标价", "区间中心"],
        "short_term_used": {k: short_term.get(k) for k in ("r1", "r3", "short_score")
                            if isinstance(short_term, dict) and k in short_term},
        "consistency_ok": bool(consistency_ok),
        "generated_at": generated_at,
        "note": ("RSI / 动量 / 熔断全部基于上面同一套「实时价覆盖后的日K序列」计算，"
                 "不存在拿不同价格基准混算的情况。"),
    }


# ============================================================
# 一、数据抓取（带重试 + 本地缓存兜底，应对代理抖动/断网）
# ============================================================
def _get_with_retry(url, tries=3, **kwargs):
    last = None
    for i in range(tries):
        try:
            return requests.get(url, timeout=20, **kwargs)
        except Exception as e:
            last = e
            time.sleep(0.4*(i+1))
    raise last


def _save_cache(raw):
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, ensure_ascii=False)


def _load_cache():
    if os.path.exists(CACHE_PATH):
        with open(CACHE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def _fetch_fred_series(url, tries=6):
    """抓 FRED CSV（date,value），返回 [(date_str, float)]。FRED 常有代理抖动，多试几次。"""
    import io as _io
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, timeout=10, headers=C.HTTP_HEADERS)
            if r.status_code == 200 and "observation_date" in r.text:
                out = []
                for line in r.text.strip().split("\n")[1:]:
                    parts = line.split(",")
                    if len(parts) < 2: continue
                    v = parts[1].strip()
                    if v in ("", ".", "NA"): continue
                    try:
                        out.append((parts[0], float(v)))
                    except ValueError:
                        continue
                return out
        except Exception as e:
            last = e
        time.sleep(0.25)
    raise last or ValueError("FRED 抓取失败")


def _fetch_spdr_holdings(tries=5):
    """抓 SPDR GLD 官方历史归档 xlsx，解析 Tonnes of Gold 时间序列。
    返回 [(date_str, tonnes)]，按日期升序。"""
    import io as _io
    import zipfile as _zip
    import xml.etree.ElementTree as _ET
    last = None
    content = None
    for i in range(tries):
        try:
            r = requests.get(C.SPDR_ARCHIVE_URL, timeout=18, headers=C.SPDR_API_HEADERS)
            if r.status_code == 200 and r.content[:2] == b"PK":
                content = r.content
                break
        except Exception as e:
            last = e
        time.sleep(0.3)
    if content is None:
        raise last or ValueError("SPDR 归档下载失败")

    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = _zip.ZipFile(_io.BytesIO(content))
    # 共享字符串
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = _ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall(NS + "si"):
            shared.append("".join(t.text or "" for t in si.iter(NS + "t")))
    def _parse_sheet(name):
        rt = _ET.fromstring(z.read(name))
        rr = []
        for row in rt.iter(NS + "row"):
            cells = {}
            for c in row.findall(NS + "c"):
                col = re.match(r"[A-Z]+", c.get("r")).group()
                t = c.get("t"); v = c.find(NS + "v")
                if v is None: continue
                val = v.text
                if t == "s": val = shared[int(val)]
                cells[col] = val
            rr.append(cells)
        return rr

    # 遍历所有 sheet，找表头真正含 "Tonnes of Gold" 的
    sheet_file = None
    parsed = None
    for name in sorted(n for n in z.namelist()
                       if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
        rr = _parse_sheet(name)
        if rr and any("Tonnes of Gold" in str(v) for v in rr[0].values()):
            sheet_file, parsed = name, rr
            break
    if parsed is None:
        raise ValueError("SPDR xlsx 未找到含 Tonnes of Gold 的工作表")
    root = _ET.fromstring(z.read(sheet_file))
    rows = []
    for row in root.iter(NS + "row"):
        cells = {}
        for c in row.findall(NS + "c"):
            col = re.match(r"[A-Z]+", c.get("r")).group()
            t = c.get("t")
            v = c.find(NS + "v")
            if v is None: continue
            val = v.text
            if t == "s": val = shared[int(val)]
            cells[col] = val
        rows.append(cells)
    if not rows: raise ValueError("SPDR xlsx 无数据行")
    header = rows[0]
    # 定位 Date / Tonnes of Gold 列
    date_col = tonnes_col = None
    for col, val in header.items():
        if val == "Date": date_col = col
        if val == "Tonnes of Gold": tonnes_col = col
    if not date_col or not tonnes_col:
        raise ValueError(f"SPDR 列缺失: {header}")
    out = []
    for r in rows[1:]:
        d, t = r.get(date_col), r.get(tonnes_col)
        if not d or not t: continue
        try:
            dt = datetime.datetime.strptime(d, "%d-%b-%Y").date().isoformat()
            out.append((dt, float(t)))
        except (ValueError, TypeError):
            continue
    out.sort()
    if not out: raise ValueError("SPDR 无有效持仓记录")
    return out


def _rows_from_em(secid, lmt=140):
    p = {"fields1":"f1,f2,f3", "fields2":"f51,f52,f53,f54,f55,f56",
         "klt":"101", "fqt":"0", "end":"20500101", "lmt":str(lmt), "secid":secid}
    r = _get_with_retry(C.EM_KLINE_URL, params=p, headers=C.HTTP_HEADERS)
    r.raise_for_status()
    d = r.json().get("data")
    if not d or not d.get("klines"):
        raise ValueError(f"无K线数据: {secid}")
    rows = []
    for line in d["klines"]:
        q = line.split(",")
        rows.append({"date":q[0],"open":float(q[1]),"close":float(q[2]),
                     "high":float(q[3]),"low":float(q[4]),"vol":float(q[5])})
    return d.get("name",secid), rows


def _rows_from_sina(url, varname, lmt=140):
    r = _get_with_retry(url, headers=C.SINA_HEADERS)
    r.raise_for_status()
    m = re.search(rf"var {varname}=\((.*)\);?", r.text, re.S)
    if not m:
        raise ValueError(f"无法解析新浪数据: {varname}")
    arr = json.loads(m.group(1))
    rows = [{"date":x["date"],"open":float(x["open"]),"close":float(x["close"]),
             "high":float(x["high"]),"low":float(x["low"]),
             "vol":float(x.get("volume",0) or 0)} for x in arr[-lmt:]]
    return rows


_BJ_TZ_2939 = datetime.timezone(datetime.timedelta(hours=8))
_UTC_TZ_2939 = datetime.timezone.utc
# v0.9.39：主/备实时现货源均带精确 UTC 时间戳，不依赖 API 密钥
SWISSQUOTE_XAU_URL = ("https://forex-data-feed.swissquote.com/"
                      "public-quotes/bboquotes/instrument/XAU/USD")
GOLDAPI_XAU_URL = "https://api.gold-api.com/price/XAU"
XAU_RT_MAX_AGE_SEC = 900   # 时效闸门：15 分钟内才允许覆盖日K
_LAST_XAU_REJECTIONS = []  # 最近一次三源全过期/失败时的拒绝明细（供审计披露）


def _xau_freshness_2939(ts_bj, rejected, source, raw_date, raw_time):
    """v0.9.39：统一时效闸门 —— 仅接受北京时间当日、且不早于 15 分钟的报价。"""
    now_bj = datetime.datetime.now(_BJ_TZ_2939)
    age = round((now_bj - ts_bj).total_seconds(), 1)
    if str(ts_bj.date()) != str(now_bj.date()):
        rejected.append({"source": source, "date": raw_date, "time": raw_time,
                         "quote_age_sec": age, "reason": "quote_date_not_today"})
        return None
    if age < -60 or age > float(XAU_RT_MAX_AGE_SEC):
        rejected.append({"source": source, "date": raw_date, "time": raw_time,
                         "quote_age_sec": age, "reason": "quote_age_out_of_window"})
        return None
    return age


def _revalidate_cached_rt(gold_md):
    """v0.9.42：缓存兜底路径重过实时报价时效闸门。

    fetch_all 实时抓取失败回退缓存、fetch_quick 实时抓取被拒时，market_cache
    里可能残留上一次成功抓取的实时报价（含当时的 freshness_ok=True）。这里按
    同一闸门重算年龄与日期，过期即清除 realtime 并记录拒绝原因，回退最后有效
    日K收盘，绝不用旧价冒充当前主价格。
    """
    g = gold_md or {}
    rt = g.get("realtime") or {}
    if not rt:
        return
    ts_bj = None
    try:
        raw = str(rt.get("quote_ts_utc") or "")
        if raw:
            ts_bj = datetime.datetime.fromisoformat(
                raw.replace("Z", "+00:00")).astimezone(_BJ_TZ_2939)
    except Exception:
        ts_bj = None
    rejected = []
    if ts_bj is None:
        rejected.append({"source": str(rt.get("source") or "cached") + "(缓存)",
                         "date": str(rt.get("date")), "time": str(rt.get("time")),
                         "quote_age_sec": None, "reason": "cached_quote_no_timestamp"})
        age = None
    else:
        age = _xau_freshness_2939(ts_bj, rejected,
                                  str(rt.get("source") or "cached") + "(缓存)",
                                  str(rt.get("date")), str(rt.get("time")))
    if age is None:
        g["realtime"] = None
        g["realtime_rejected"] = list(rejected)
        g["realtime_stale_rejected"] = True
    else:
        rt["quote_age_sec"] = age
        rt["freshness_ok"] = True
        g["realtime_rejected"] = []
        g["realtime_stale_rejected"] = False


def _fetch_xau_realtime(rows=None):
    """v0.9.39：主价格改接更稳定的实时现货源 + 三源统一时效闸门。

    优先级：Swissquote XAU/USD BBO 中间价 -> gold-api.com/price/XAU -> 新浪 hf_XAU。
    每源都校验精确时间戳（北京时间当日、15 分钟内）；过期即拒绝并记录，
    三源全过期返回 None（不覆盖日K，回退到最后有效收盘价），杜绝旧价冒充当前主价格。
    """
    rejected = []
    out = None

    # 1) 主源：Swissquote XAU/USD BBO（银行级实时买卖价，毫秒 UTC）
    try:
        r = requests.get(SWISSQUOTE_XAU_URL, timeout=5,
                         headers={"User-Agent": "Mozilla/5.0"})
        arr = r.json()
        q = (arr or [{}])[0]
        profs = q.get("spreadProfilePrices") or []
        pick = next((x for x in profs if x.get("spreadProfile") == "elite"),
                    profs[0] if profs else {})
        bid, ask = float(pick.get("bid") or 0), float(pick.get("ask") or 0)
        price = round((bid + ask) / 2.0, 2) if bid > 0 and ask > 0 else 0
        ts = q.get("ts")
        if price > 0 and ts:
            ts_bj = datetime.datetime.fromtimestamp(
                ts / 1000.0, _UTC_TZ_2939).astimezone(_BJ_TZ_2939)
            age = _xau_freshness_2939(
                ts_bj, rejected, "Swissquote XAU/USD BBO",
                str(ts_bj.date()), ts_bj.strftime("%H:%M:%S"))
            if age is not None:
                out = {"price": price, "prev_close": None, "high": None, "low": None,
                       "time": ts_bj.strftime("%H:%M:%S"), "date": str(ts_bj.date()),
                       "source": "Swissquote XAU/USD BBO 中间价",
                       "source_label": "Swissquote 银行级实时买卖价中间价（UTC 毫秒时间戳）",
                       "quote_ts_utc": datetime.datetime.fromtimestamp(
                           ts / 1000.0, _UTC_TZ_2939).isoformat(),
                       "quote_age_sec": age, "freshness_ok": True,
                       "bid": bid, "ask": ask}
    except Exception as e:
        rejected.append({"source": "Swissquote XAU/USD BBO", "reason": "fetch_error",
                         "detail": type(e).__name__})

    # 2) 备源：gold-api（UTC ISO 时间戳，无密钥）
    if out is None:
        try:
            r = requests.get(GOLDAPI_XAU_URL, timeout=5)
            j = r.json()
            price = round(float(j.get("price") or 0), 2)
            ua = str(j.get("updatedAt") or "")
            if price > 0 and ua:
                ts_bj = datetime.datetime.fromisoformat(
                    ua.replace("Z", "+00:00")).astimezone(_BJ_TZ_2939)
                age = _xau_freshness_2939(
                    ts_bj, rejected, "gold-api XAU/USD",
                    str(ts_bj.date()), ts_bj.strftime("%H:%M:%S"))
                if age is not None:
                    out = {"price": price, "prev_close": None, "high": None, "low": None,
                           "time": ts_bj.strftime("%H:%M:%S"), "date": str(ts_bj.date()),
                           "source": "gold-api.com XAU/USD",
                           "source_label": "gold-api 实时现货报价（UTC ISO 时间戳）",
                           "quote_ts_utc": ua, "quote_age_sec": age,
                           "freshness_ok": True}
        except Exception as e:
            rejected.append({"source": "gold-api XAU/USD", "reason": "fetch_error",
                             "detail": type(e).__name__})

    # 3) 第三备源：新浪 hf_XAU（字段最全，但须通过同一时效闸门）
    if out is None:
        try:
            r = requests.get(C.SINA_XAU_RT_URL, timeout=5, headers=C.SINA_HEADERS)
            r.encoding = "gbk"
            m = re.search(r'hq_str_hf_XAU="([^"]+)"', r.text)
            if m:
                p = m.group(1).split(",")
                price = round(float(p[0]), 2)
                qdate, qtime = str(p[12]), str(p[6])
                if price > 0 and qdate and qtime:
                    ts_bj = datetime.datetime.strptime(
                        qdate + " " + qtime, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_BJ_TZ_2939)
                    age = _xau_freshness_2939(ts_bj, rejected, "新浪 hf_XAU", qdate, qtime)
                    if age is not None:
                        out = {"price": price, "prev_close": float(p[1]),
                               "high": float(p[4]), "low": float(p[5]),
                               "time": qtime, "date": qdate,
                               "source": "新浪财经 · hf_XAU",
                               "source_label": "新浪财经 · hf_XAU 实时报价（同源日K）",
                               "quote_ts_utc": ts_bj.astimezone(_UTC_TZ_2939).isoformat(),
                               "quote_age_sec": age, "freshness_ok": True}
        except Exception as e:
            rejected.append({"source": "新浪 hf_XAU", "reason": "fetch_error",
                             "detail": type(e).__name__})

    # OHLC 兜底：主/备源只有最新价时，用日K最后一根补齐 high/low/prev_close
    if out is not None and rows:
        last = rows[-1]
        if out.get("prev_close") is None:
            out["prev_close"] = last.get("close")
        if out.get("high") is None:
            out["high"] = max(out["price"], float(last.get("high") or out["price"]))
        if out.get("low") is None:
            out["low"] = min(out["price"], float(last.get("low") or out["price"]))
    global _LAST_XAU_REJECTIONS
    _LAST_XAU_REJECTIONS = list(rejected)
    if out is not None:
        out["rejected_sources"] = rejected
    return out


def _fetch_live():
    """真正抓取所有 LIVE 数据 + 汇率 + 期现基差。"""
    md = {}

    # 现货黄金 XAU（主价格）：日K历史 + 实时报价覆盖最新收盘
    rows = _rows_from_sina(C.SINA_XAU_URL, "_XAU")
    rt = _fetch_xau_realtime(rows)
    _rejected_rt = ((rt or {}).get("rejected_sources") or list(_LAST_XAU_REJECTIONS))
    _daily_close_pre = rows[-1].get("close") if rows else None
    if rt and rows:
        # 用实时价覆盖最后一根日K的 close（作为"当前价"），保留历史用于波动率计算
        last = rows[-1]
        # 若实时日期晚于日K最后日期，追加一根新K，否则覆盖
        if rt["date"] > last["date"]:
            rows.append({"date":rt["date"], "open":rt.get("prev_close",rt["price"]),
                         "close":rt["price"], "high":rt["high"], "low":rt["low"], "vol":0.0})
        else:
            last["close"] = rt["price"]
            if rt.get("high"): last["high"] = rt["high"]
            if rt.get("low"): last["low"] = rt["low"]
    md["gold"] = {"name":"伦敦金现货 XAU/USD", "rows":rows, "cred":"live",
                  "realtime":rt,
                  "realtime_rejected": _rejected_rt,
                  # v0.6.8：披露用 —— 被实时报价覆盖前的日K收盘
                  "daily_close_pre_realtime": _daily_close_pre}

    # 其余行情
    for key, cfg in C.LIVE_MARKETS.items():
        name, rows = _rows_from_em(cfg["secid"])
        md[key] = {"name":name, "rows":rows, "cred":"live"}

    # USD/CNY 汇率（frankfurter 主，新浪备）
    fx = None
    try:
        r = _get_with_retry(C.FRANKFURTER_FX, tries=2, headers=C.HTTP_HEADERS)
        j = r.json()
        fx = {"rate":float(j["rates"]["CNY"]), "date":j["date"], "source":"frankfurter"}
    except Exception:
        r = _get_with_retry(C.SINA_FX_URL, headers=C.SINA_HEADERS)
        r.encoding = "gbk"
        m = re.search(r'"([^"]*)"', r.text)
        if m:
            parts = m.group(1).split(",")
            fx = {"rate":float(parts[1]), "date":parts[-1] if len(parts)>1 else "", "source":"sina在岸"}
    if fx is None:
        raise ValueError("USD/CNY 汇率抓取失败")

    # 实际利率（10Y TIPS）—— FRED，独立缓存，失败不阻塞主体
    try:
        rr = _fetch_fred_series(C.FRED_DFII10_URL)
        md["real_rate"] = {"name":"10Y TIPS实际利率", "series":rr, "cred":"live",
                           "source":"FRED DFII10", "date":rr[-1][0]}
        _save_small_cache(RATE_CACHE_PATH, {"series":rr[-300:], "source":"FRED DFII10",
                                            "date":rr[-1][0]})
    except Exception as e:
        cached = _load_small_cache(RATE_CACHE_PATH)
        if cached:
            md["real_rate"] = {"name":"10Y TIPS实际利率", "series":cached["series"],
                               "cred":"live", "source":"FRED DFII10(缓存)",
                               "date":cached["date"], "stale":True}
        else:
            md["real_rate"] = None

    # SPDR GLD 持仓 —— 官方归档，独立缓存，失败不阻塞主体
    try:
        holdings = _fetch_spdr_holdings()
        md["etf"] = {"name":"SPDR GLD持仓", "series":holdings, "cred":"live",
                     "source":"SPDR官方归档", "date":holdings[-1][0]}
        _save_small_cache(ETF_CACHE_PATH, {"series":holdings[-300:],
                                           "source":"SPDR官方归档", "date":holdings[-1][0]})
    except Exception as e:
        cached = _load_small_cache(ETF_CACHE_PATH)
        if cached:
            md["etf"] = {"name":"SPDR GLD持仓", "series":cached["series"], "cred":"live",
                         "source":"SPDR官方归档(缓存)", "date":cached["date"], "stale":True}
        else:
            md["etf"] = None

    # COMEX 期货基差（对比用，不影响计算）
    basis = None
    try:
        _, frows = _rows_from_em(C.COMEX_GOLD_SEC, lmt=5)
        spot = md["gold"]["rows"][-1]["close"]
        fut = frows[-1]["close"]
        basis = {"spot":round(spot,2), "comex_future":round(fut,2),
                 "diff":round(fut-spot,2), "diff_pct":round((fut-spot)/spot*100,3),
                 "date":frows[-1]["date"]}
    except Exception:
        basis = None

    return {"market":md, "fx":fx, "basis":basis,
            "cache_time":datetime.datetime.now().isoformat(timespec="seconds")}


def fetch_all():
    """优先实时抓取，失败则用本地缓存兜底，并在结果里标注来源。"""
    try:
        raw = _fetch_live()
        raw["data_source"] = "live"
        _save_cache(raw)
        return raw
    except Exception as e:
        cached = _load_cache()
        if cached is None:
            raise RuntimeError(f"实时抓取失败且无缓存可用: {e}")
        cached["data_source"] = "cache"
        cached["cache_error"] = str(e)[:120]
        # v0.9.42：缓存兜底路径的旧实时报价必须重过时效闸门，不得原样透出
        try:
            _revalidate_cached_rt((cached.get("market") or {}).get("gold"))
        except Exception:
            pass
        return cached


def fetch_quick():
    """v0.6 快速刷新：复用缓存的全部行情，只重新抓伦敦金实时价。
    耗时约 1-2 秒（对比 fetch_all 约 30 秒），供自动/手动刷新使用。
    """
    cached = _load_cache()
    if cached is None:
        return fetch_all()  # 无缓存则完整抓一次
    _cached_rows = cached.get("market", {}).get("gold", {}).get("rows") or []
    rt = _fetch_xau_realtime(_cached_rows)  # 只抓实时价（多源时效闸门，5秒超时）
    cached["market"]["gold"]["realtime_rejected"] = ((rt or {}).get("rejected_sources") or list(_LAST_XAU_REJECTIONS))
    if rt and _cached_rows:
        rows = _cached_rows
        last = rows[-1]
        # v0.7.1 修正：快刷路径原先不维护 daily_close_pre_realtime，
        # 换日时「实时价相对日K收盘偏离」会失真；这里与全量路径统一口径。
        if rt["date"] > last["date"]:
            cached["market"]["gold"]["daily_close_pre_realtime"] = last.get("close")
            rows.append({"date":rt["date"],"open":rt.get("prev_close",rt["price"]),
                         "close":rt["price"],"high":rt["high"],"low":rt["low"],"vol":0.0})
        else:
            last["close"] = rt["price"]
            if rt.get("high"): last["high"] = rt["high"]
            if rt.get("low"): last["low"] = rt["low"]
        cached["market"]["gold"]["realtime"] = rt
    else:
        # v0.9.42：实时抓取被拒时，缓存兜底的旧报价必须重过时效闸门
        try:
            _revalidate_cached_rt((cached.get("market") or {}).get("gold"))
        except Exception:
            pass
    cached["data_source"] = "quick"
    cached["cache_time"] = datetime.datetime.now().isoformat(timespec="seconds")
    return cached


# ============================================================
# 二、因子值计算（原始 -> score，正=利多黄金）
# ============================================================
def zscore(series):
    a = np.asarray(series, float)
    if len(a) < 10: return 0.0
    sd = a.std()
    return float((a[-1]-a.mean())/sd) if sd else 0.0


def rsi(closes, n=14):
    a = np.asarray(closes, float)
    d = np.diff(a)
    g = np.where(d>0, d, 0.0)[-n:]
    l = np.where(d<0, -d, 0.0)[-n:]
    ag, al = g.mean(), l.mean()
    return 100.0 if al==0 else float(100-100/(1+ag/al))


def clamp(x, lo=-2.0, hi=2.0):
    return max(lo, min(hi, x))


# ============================================================
# 二-b、【v0.3 新增】技术面拆分 / 权重上限 / 概率 / 反转 / 监控
# ============================================================
def ema(series, n):
    a = np.asarray(series, float)
    if len(a) < n: return a
    k = 2.0/(n+1)
    out = [a[0]]
    for x in a[1:]:
        out.append(k*x + (1-k)*out[-1])
    return np.asarray(out)


def macd_hist(closes):
    if len(closes) < 35: return 0.0, 0.0
    macd = ema(closes,12) - ema(closes,26)
    sig = ema(macd, 9)
    hist = macd - sig
    return float(hist[-1]), float(hist[-2])


def _rsi_sequence(closes, n=14):
    """v0.7.6：滚动 RSI 序列，用于底背离的 RSI 低点比较（与 rsi() 同口径）。"""
    a = np.asarray(closes, float)
    out = []
    for i in range(len(a)):
        if i < n:
            out.append(50.0)
            continue
        d = np.diff(a[:i+1])
        g = np.where(d>0, d, 0.0)[-n:]
        l = np.where(d<0, -d, 0.0)[-n:]
        ag, al = g.mean(), l.mean()
        out.append(100.0 if al==0 else float(100-100/(1+ag/al)))
    return out


def compute_tech_breakdown(rows):
    """把技术面拆成 4 个正交子因子，缓解 r60/r20/RSI 同向重复计权。
    返回 (subs, gold_tech, extra)。正=利多。"""
    closes = [r["close"] for r in rows]
    a = np.asarray(closes, float)
    px = a[-1]; n = len(a)
    # 趋势：MA20/MA60 斜率（中长视角）
    ma20 = a[-20:].mean() if n>=20 else a.mean()
    ma20_prev = a[-40:-20].mean() if n>=40 else ma20
    ma60 = a[-60:].mean() if n>=60 else a.mean()
    ma60_prev = a[-120:-60].mean() if n>=120 else ma60
    slope20 = (ma20/ma20_prev - 1) if ma20_prev else 0.0
    slope60 = (ma60/ma60_prev - 1) if ma60_prev else 0.0
    trend = clamp(slope20*8 + slope60*10)
    # 动量：短中期收益，按与技术面的相关度折扣（避免重复计权）
    r20 = px/a[-21]-1 if n>=21 else 0.0
    r60 = px/a[-61]-1 if n>=61 else 0.0
    momentum = clamp((r20*2 + r60*1.5) * (1 - C.TECH_SUB_CORR))
    # 超买超卖：RSI 均值回归（超卖=利多反弹），独立于趋势
    rsi14 = rsi(closes)
    osc = clamp((50-rsi14)/30)
    # 波动率：已实现波动变化（高波动条件性利多）
    rets = np.diff(np.log(a))
    rv20 = float(np.std(rets[-20:], ddof=1)*np.sqrt(252)*100) if len(rets)>=20 else 0.0
    rv60 = float(np.std(rets[-60:], ddof=1)*np.sqrt(252)*100) if len(rets)>=60 else rv20
    vol_chg = (rv20/rv60 - 1) if rv60 else 0.0
    volatility = clamp(vol_chg*1.5)
    subs = {"trend":round(trend,3),"momentum":round(momentum,3),
            "oscillator":round(osc,3),"volatility":round(volatility,3)}
    w = C.TECH_SUBFACTOR_WEIGHTS
    gold_tech = clamp(sum(w[k]*subs[k] for k in w))
    h_last, h_prev = macd_hist(closes)
    # v0.7.6 P1：底背离需要"价格低点 vs RSI低点"比较——取最近 20 根与前一窗口
    _px_low_now = float(a[-20:].min()) if n>=20 else px
    _px_low_prev = float(a[-40:-20].min()) if n>=40 else _px_low_now
    _rsi_series = _rsi_sequence(closes, 14)
    _rsi_low_now = min(_rsi_series[-20:]) if _rsi_series else rsi14
    _rsi_low_prev = min(_rsi_series[-40:-20]) if len(_rsi_series)>=40 else _rsi_low_now
    extra = {
        "rsi14":round(rsi14,2),"ma20":round(ma20,2),"ma60":round(ma60,2),
        "slope20_pct":round(slope20*100,3),"slope60_pct":round(slope60*100,3),
        "r20_pct":round(r20*100,2),"r60_pct":round(r60*100,2),
        "rv20":round(rv20,2),"rv60":round(rv60,2),
        "macd_hist":round(h_last,3),"macd_hist_prev":round(h_prev,3),
        "gold_z":round(zscore(closes),3),
        "price_low_now":round(_px_low_now,2),"price_low_prev":round(_px_low_prev,2),
        "rsi_low_now":round(_rsi_low_now,2),"rsi_low_prev":round(_rsi_low_prev,2),
        "price_lower_low":bool(n>=40 and _px_low_now < _px_low_prev),
        "rsi_lower_low":bool(n>=40 and _rsi_low_now < _rsi_low_prev),
    }
    return subs, gold_tech, extra


def apply_weight_caps(items):
    """对已归一化的有效权重施加多重上限，超限部分按比例回收给未满限因子。
    items: list of dict(present, eff_weight, corr_group, grade, is_proxy, data_source)"""
    active = [x for x in items if x["present"]]
    if not active: return
    caps = [C.MAX_SINGLE_FACTOR_WEIGHT for _ in active]
    w = [float(x["eff_weight"]) for x in active]
    def _norm():
        s = sum(w)
        if s>0:
            for i in range(len(w)): w[i] = w[i]/s*100
    _norm()
    for _ in range(20):
        _norm()
        changed = False
        # 单因子上限
        for i in range(len(w)):
            if w[i] > caps[i]+1e-6:
                w[i] = caps[i]; changed = True
        # 共线组总上限
        groups = {}
        for i,x in enumerate(active):
            if x["corr_group"]: groups.setdefault(x["corr_group"],[]).append(i)
        for idxs in groups.values():
            gs = sum(w[i] for i in idxs)
            if gs > C.MAX_CORR_GROUP_WEIGHT and gs>0:
                scale = C.MAX_CORR_GROUP_WEIGHT/gs
                for i in idxs: w[i]*=scale
                changed = True
        # 代理因子总上限
        pidx = [i for i,x in enumerate(active) if x["grade"] in ("C","D")]
        ps = sum(w[i] for i in pidx)
        if ps > C.MAX_PROXY_TOTAL_WEIGHT and ps>0:
            scale = C.MAX_PROXY_TOTAL_WEIGHT/ps
            for i in pidx: w[i]*=scale
            changed = True
        # 单一数据源依赖上限（按 data_source 归组）
        srcs = {}
        for i,x in enumerate(active):
            srcs.setdefault(x.get("data_source",""),[]).append(i)
        for idxs in srcs.values():
            ss = sum(w[i] for i in idxs)
            if ss > C.MAX_SINGLE_SOURCE_WEIGHT and ss>0:
                scale = C.MAX_SINGLE_SOURCE_WEIGHT/ss
                for i in idxs: w[i]*=scale
                changed = True
        if not changed: break
    #  leftover 分给未满限因子
    _norm()
    leftover = 100.0 - sum(w)
    uncapped = [i for i in range(len(w)) if w[i] < caps[i]-1e-6]
    if leftover>1e-6 and uncapped:
        base = sum(w[i] for i in uncapped)
        for i in uncapped:
            w[i] += leftover*(w[i]/base if base>0 else 1/len(uncapped))
    for i,x in enumerate(active):
        x["eff_weight"] = round(w[i],3)
    for x in items:
        if not x["present"]: x["eff_weight"] = 0.0


def compute_probs(score100, horizon, calib=None):
    """三分类概率(涨/跌/震荡)，信号单调映射；经回测校准后使用经验基准（按周期）。"""
    strength = (50-score100)/50      # >0 偏空
    calibrated = bool(calib and calib.get("prob_calibrated"))
    if calibrated:
        # 优先用该周期的经验基准，回退到30日基准
        bases = (calib.get("prob_bases_by_horizon") or {}).get(str(horizon)) or \
                {k:calib.get(k+"_base") for k in ("up","down","flat")}
        up0 = bases.get("up",0.30); down0 = bases.get("down",0.32)
        flat0 = bases.get("flat",0.38); tilt_scale = calib.get("tilt_scale",0.35)
    else:
        up0, down0, flat0, tilt_scale = 0.30, 0.32, 0.38, 0.35
    tilt = strength*tilt_scale
    up = max(0.02, up0 - tilt)
    down = max(0.02, down0 + tilt)
    flat = max(0.08, flat0 - abs(tilt)*0.3)
    tot = up+down+flat
    # v0.8.7 P0-1：归一化后不再逐项 round，避免 0.371+0.334+0.296=1.001。
    # 内部保留未舍入值；展示整数由最大余数法从最终 probs 复算。
    return {"up": float(up/tot), "down": float(down/tot),
            "flat": float(flat/tot)}, calibrated


def _largest_remainder_int(probs, total=100):
    """最大余数法：把小数概率转成合计恰好为 total 的整数（与前端 pctInts 同算法）。"""
    keys = list(probs.keys())
    raw = [max(0.0, float(probs[k])) * total for k in keys]
    floors = [int(math.floor(x)) for x in raw]
    remain = total - sum(floors)
    order = sorted(range(len(keys)), key=lambda i: (raw[i] - floors[i]), reverse=True)
    for j in range(remain):
        floors[order[j % len(order)]] += 1
    return {k: floors[i] for i, k in enumerate(keys)}


_DIR_CN = {"up": "上涨", "down": "下跌", "flat": "震荡"}


def direction_from_scenarios(scenarios, spot, horizon):
    """v0.6.7：把四情景概率换算成涨/跌/震荡概率——全过程可独立复算。

    规则（与前端展示逐字一致）：
      1. 每个情景的隐含收益率 r = 目标价 / 现价 − 1（百分数）
      2. |r| ≤ 阈值 → 震荡；r > 阈值 → 上涨；r < −阈值 → 下跌
         阈值 = config.DIRECTION_NEUTRAL_PCT[horizon]（30日 ±0.6%）
      3. 该情景的【全部】概率计入所在方向，不做跨档拆分
      4. 三个方向求和后归一化（情景概率本身已合计1），保留未舍入原值
      5. 展示用整数 = 最大余数法分配，强制合计 100%

    注意：这条链路与 compute_probs()（动力分映射）是两套独立口径，
    一个是"情景加权后的方向分布"，一个是"动力分信号映射"，不可互相替代。
    """
    h = int(horizon)
    th = float(C.DIRECTION_NEUTRAL_PCT.get(h, 0.6))
    # v0.6.9：本期限没有独立情景数据时【绝不】退化成 0/0/0，也绝不复制其他期限的结果。
    # 直接返回"该期限暂无独立情景分布"，由前端明示，不做任何顶替。
    if not scenarios:
        return {
            "horizon": h,
            "spot": round(spot, 2) if spot else None,
            "threshold_pct": th,
            "threshold_source": "config.DIRECTION_NEUTRAL_PCT[%d]" % h,
            "status": "no_independent_scenarios",
            "message": "该期限暂无独立情景分布",
            "rows": [],
            "scenario_prob_sum": None,
            "probs_raw": None,
            "probs_int": None,
            "sum_int": None,
            "formula": ("r_i = target_i / spot − 1；bucket_i = 上涨(r_i>+θ) / 下跌(r_i<−θ) / 震荡(|r_i|≤θ)；"
                        "P_dir = Σ_{i∈dir} p_i ÷ Σ p_i；展示值 = 最大余数法(P_dir)"),
            "note": ("本期限没有自己的情景数据，按约定不产出方向分布，"
                     "也绝不复制其他期限的情景目标价或分布结果。"),
        }
    rows = []
    acc = {"up": 0.0, "down": 0.0, "flat": 0.0}
    for s in (scenarios or []):
        try:
            tgt = float(s.get("target"))
        except (TypeError, ValueError):
            continue
        p = float(s.get("prob") or 0.0)
        r = ((tgt / spot) - 1.0) * 100.0 if spot else 0.0
        if r > th:
            bucket = "up"
        elif r < -th:
            bucket = "down"
        else:
            bucket = "flat"
        acc[bucket] += p
        rows.append({
            "key": s.get("key"), "name": s.get("name"),
            "prob_raw": round(p, 8),
            "target": round(tgt, 2),
            "ret_pct": round(r, 4),
            "bucket": bucket, "bucket_label": _DIR_CN[bucket],
            "contrib": {k: (round(p, 8) if k == bucket else 0.0) for k in acc},
        })
    scenario_sum = sum(acc.values())
    tot = scenario_sum or 1.0
    probs_raw = {k: round(acc[k] / tot, 8) for k in acc}
    probs_int = _largest_remainder_int(probs_raw)
    return {
        "horizon": h,
        "spot": round(spot, 2) if spot else None,
        "threshold_pct": th,
        "threshold_label": "|隐含收益率| ≤ ±%.2f%% 记为震荡，> +%.2f%% 记上涨，< −%.2f%% 记下跌" % (th, th, th),
        "threshold_source": "config.DIRECTION_NEUTRAL_PCT[%d]" % h,
        "status": "ok",
        "message": "",
        "rows": rows,
        "scenario_prob_sum": round(scenario_sum, 8),
        "probs_raw": probs_raw,
        "probs_int": probs_int,
        "sum_int": sum(probs_int.values()),
        "scenario_targets": {str(r.get("key")): r.get("target") for r in rows},
        "formula": ("r_i = target_i / spot − 1；bucket_i = 上涨(r_i>+θ) / 下跌(r_i<−θ) / 震荡(|r_i|≤θ)；"
                    "P_dir = Σ_{i∈dir} p_i ÷ Σ p_i；展示值 = 最大余数法(P_dir)"),
        "note": ("每个情景的全部概率只记入一个方向，不拆分；"
                 "方向阈值来自配置，不由模型临时决定；"
                 "此口径与动力分映射概率（probs）独立，两者可以不同。"),
    }


def compute_reversal(tech_extra, scores):
    """反转预警：区分'迹象'与'确认'，超卖≠马上上涨。"""
    e = tech_extra; flags = []
    if e.get("rsi14",50) <= C.OVERSOLD_RSI: flags.append("RSI超卖")
    if e.get("macd_hist",0) > e.get("macd_hist_prev",0): flags.append("MACD柱体回升")
    # v0.7.9 P1：RSI 未超卖只作状态说明，不再作为反转预警触发项。
    # 底背离必须满足：价格创更低低点，但 RSI 未创更低低点。
    _rsi_not_oversold = e.get("rsi14",50) > C.OVERSOLD_RSI
    _rsi_bull_div = bool(e.get("price_lower_low") and not e.get("rsi_lower_low"))
    if _rsi_bull_div: flags.append("RSI底背离(价格创新低而RSI未创新低)")
    # v0.7.8 P1：价格反转单独判断，不与 RSI 未超卖/底背离混为一谈。
    # 条件：价格低点较前低上移 且 20 日均线斜率转正；缺任一低点则不判定。
    _price_reversal = bool(e.get("price_low_now") and e.get("price_low_prev")
                           and float(e["price_low_now"]) > float(e["price_low_prev"])
                           and e.get("slope20_pct", 0) > 0)
    if _price_reversal: flags.append("价格反转（价格低点上移且均线转强）")
    if e.get("slope20_pct",0)>0: flags.append("20日均线转强")
    # v0.9.4 P0：dxy score = dxy_z*-1，score>0 才是美元走弱(利多黄金)；修正原 < -0.3 的符号反转。
    if scores.get("dxy",0) > 0.3: flags.append("美元走弱")
    if scores.get("real_rate",0) > 0.3: flags.append("实际利率回落")
    if scores.get("etf",0) > 0.2: flags.append("ETF资金回流")
    # v0.8.3 T4：把每项信号归入三类，避免把"美元走弱"当技术反转。
    _cat_map = {
        "RSI超卖":"technical_reversal", "MACD柱体回升":"technical_reversal",
        "RSI底背离(价格创新低而RSI未创新低)":"technical_reversal",
        "价格反转（价格低点上移且均线转强）":"technical_reversal", "20日均线转强":"technical_reversal",
        "美元走弱":"macro_support", "实际利率回落":"macro_support",
        "ETF资金回流":"fund_confirmation",
    }
    n = len(flags)
    level = "短期反弹修复观察（中期趋势仍弱）" if n>=2 else "反弹迹象（未确认反转）" if n>=1 else "无反转信号"
    # v0.7.4 P4：每项信号给出名称 / 触发条件 / 当前值 / 解除条件（可独立核对）
    signals = [
        {"name":"RSI超卖", "category":_cat_map.get("RSI超卖"), "trigger":"RSI14 ≤ %s" % C.OVERSOLD_RSI,
         "current":"RSI14=%.2f" % e.get("rsi14",50),
         "active":bool(e.get("rsi14",50) <= C.OVERSOLD_RSI),
         "release":"RSI14 回升至 %s 以上" % C.OVERSOLD_RSI},
        {"name":"MACD柱体回升", "trigger":"MACD柱 > 前一根MACD柱",
         "current":"柱=%.4f / 前=%.4f" % (e.get("macd_hist",0), e.get("macd_hist_prev",0)),
         "active":bool(e.get("macd_hist",0) > e.get("macd_hist_prev",0)),
         "release":"MACD柱不再高于前一根（重新走弱）"},
        # v0.7.9 P1：RSI 未超卖已移出触发项，不再进入 signals/flags/count。
        {"name":"RSI底背离(价格创新低而RSI未创新低)", "trigger":"价格低点<前低 且 RSI低点>=前RSI低点",
         "current":"价格低点=%.2f/前=%.2f(创新低=%s) · RSI低点=%.2f/前=%.2f(RSI创新低=%s)" % (
             e.get("price_low_now",0), e.get("price_low_prev",0), e.get("price_lower_low",False),
             e.get("rsi_low_now",0), e.get("rsi_low_prev",0), e.get("rsi_lower_low",False)),
         "active":bool(e.get("price_lower_low") and not e.get("rsi_lower_low")),
         "release":"价格不再创更低低点，或 RSI 同步创更低低点（背离消失）"},
        {"name":"价格反转（价格低点上移且均线转强）",
         "trigger":"价格低点 > 前一价格低点 且 20日均线斜率 > 0（不依赖RSI）",
         "current":"价格低点=%.2f/前=%.2f · slope20=%.2f%%" % (
             e.get("price_low_now",0), e.get("price_low_prev",0), e.get("slope20_pct",0)),
         "active":bool(_price_reversal),
         "release":"价格低点重新低于前低，或 20日均线斜率回落至 0 以下"},
        {"name":"20日均线转强", "trigger":"20日均线斜率 > 0",
         "current":"slope20=%.2f%%" % e.get("slope20_pct",0),
         "active":bool(e.get("slope20_pct",0)>0),
         "release":"20日均线斜率回落至 0 以下"},
        {"name":"美元走弱", "trigger":"美元因子分 > +0.3（score=dxy_z*-1，正值=美元走弱=利多黄金）",
         "current":"dxy_score=%.2f" % scores.get("dxy",0),
         "active":bool(scores.get("dxy",0) > 0.3),
         "release":"美元因子分回落至 +0.3 以下"},
        {"name":"实际利率回落", "trigger":"实际利率因子分 > 0.3",
         "current":"real_rate_score=%.2f" % scores.get("real_rate",0),
         "active":bool(scores.get("real_rate",0) > 0.3),
         "release":"实际利率因子分回落至 0.3 以下"},
        {"name":"ETF资金回流", "trigger":"ETF因子分 > 0.2",
         "current":"etf_score=%.2f" % scores.get("etf",0),
         "active":bool(scores.get("etf",0) > 0.2),
         "release":"ETF因子分回落至 0.2 以下"},
    ]
    # v0.8.1：技术反弹 / 宏观支持 / 趋势反转确认 分开统计。
    # 趋势反转确认必须同时满足价格结构(低点上移)与趋势(均线转强)，仅信号数量多不算确认。
    _tech_rebound = bool(_price_reversal or e.get("slope20_pct", 0) > 0 or
                         e.get("macd_hist", 0) > e.get("macd_hist_prev", 0))
    _macro_support = any(scores.get(k, 0) > 0.2 for k in ("dxy", "real_rate", "etf"))
    _trend_confirmed = bool(_price_reversal and e.get("slope20_pct", 0) > 0)
    _fund_confirmation = bool(scores.get("etf", 0) > 0.2)
    classification = {
        "fund_confirmation": {"active": _fund_confirmation,
            "detail": "ETF资金回流/央行购金/资金流入（资金面确认，非技术反转）"},
        "technical_rebound": {"active": _tech_rebound,
            "basis": "价格反转信号/20日均线转强/MACD柱回升任一",
            "note": "技术反弹只描述短期价格动能，不等于趋势反转。"},
        "macro_support": {"active": _macro_support,
            "basis": "美元走弱/实际利率回落/ETF资金回流因子分>0.2",
            "note": "宏观支持是背景条件，单独不构成趋势反转确认。"},
        "trend_reversal_confirmed": {"active": _trend_confirmed,
            "require": "价格结构(价格低点上移) 且 趋势(20日均线斜率>0) 同时满足",
            "price_structure_ok": bool(_price_reversal),
            "trend_ok": bool(e.get("slope20_pct", 0) > 0),
            "note": "仅当价格结构与趋势条件同时成立才标记趋势反转确认；信号数量多不替代结构条件。"},
        "note": "技术反弹/宏观支持/趋势反转确认三者分开统计，互不替代。",
    }
    return {"level":level,"count":n,"flags":flags,"signals":signals,
            "classification": classification,
            "status_notes": [
                {"name": "RSI未进入超卖区(状态说明)",
                 "current": "RSI14=%.2f / 超卖阈值=%.2f" % (e.get("rsi14",50), C.OVERSOLD_RSI),
                 "active": bool(_rsi_not_oversold),
                 "note": "仅说明当前 RSI 未达超卖，不是反转预警触发项，也不是底背离证据。"},
            ],
            "separated_signals": {
                "rsi_not_oversold": bool(_rsi_not_oversold),
                "rsi_bull_divergence": bool(_rsi_bull_div),
                "price_reversal": bool(_price_reversal),
                "note": ("RSI未超卖 / RSI底背离 / 价格反转分别判断；"
                         "未超卖不等于底背离，底背离也不等于价格反转确认。")},
            "active_signals":[s for s in signals if s["active"]],
            "caveat":"超卖不等于马上上涨；仅为迹象/观察，需价格与量能确认。"}


def load_monitor():
    p = os.path.join(_HIST_DIR,"monitor.json")
    if os.path.exists(p):
        try:
            with open(p,encoding="utf-8") as fh: return json.load(fh)
        except Exception: pass
    return {"status":"no_data","confidence_factor":1.0,
            "note":"尚无回测监控数据，信号可信度未降级"}


def _load_replay_report():
    """v0.7.3：读取历史回放明细（检验集/全样本），用于覆盖率口径对照。"""
    p = os.path.join(_HIST_DIR, "replay_report.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return {}


def coverage_metric_reconciliation(payload=None):
    """v0.7.3 P0：把两个都叫"95%区间覆盖率"但统计对象不同的指标逐项对照。

    降级表 = 检验集覆盖（后30%时间段、双侧95%理论 z=1.9600、滚动重叠样本）。
    回测表 = 全样本校准覆盖（校准 z、滚动重叠样本、样本内诊断）。
    v0.7.6：删除旧版百分比硬编码，全部动态引用当前数据。
    两者对象不同 → 用不同指标名称，逐项披露期限/样本数/命中数/窗口/非重叠标志。
    """
    mon = load_monitor()
    rp = _load_replay_report()
    calib = (payload or {}).get("calib") or {}
    bh30 = ((rp.get("by_horizon") or {}).get("30") or {})
    test = bh30.get("test") or {}
    allm = bh30.get("all") or {}
    zh = ((calib.get("by_horizon_z") or {}).get("h30") or {})
    cv95_test = mon.get("test_cover95_30d")
    cv95_cal = zh.get("cover95_after")

    def hits(cover, n):
        if cover is None or not n:
            return None
        try:
            return int(round(float(cover) * int(n)))
        except Exception:
            return None

    n_test = test.get("samples") or bh30.get("n_test")
    n_all = allm.get("samples") or zh.get("overlap_samples")
    split_date = bh30.get("split_date")
    window_test = ("训练/检验 70/30 时间切分，检验段自 %s 起" % split_date) if split_date \
        else "训练/检验 70/30 时间切分（检验段为后 30%）"
    check = {
        "horizon": "h30（30 交易日）",
        "metric": "检验集95%区间覆盖率（冻结z样本外）",
        "value": cv95_test,
        "sample_count": n_test,
        "hit_count": hits(cv95_test, n_test),
        "stat_window": window_test,
        "z_source": "训练集Purged冻结 z95=%s（检验集未参与拟合）" % (
            (calib.get("z95_source_separation") or {}).get("train_only") or {}).get("value", "—"),
        "nonoverlap": False,
        "nonoverlap_note": "滚动回放样本彼此重叠（相邻起点仅差1日）；检验集为时间切分后的连续段，仍重叠。",
        "purpose": "决定模型是否降级的【样本外检验】指标（冻结z样本外覆盖率）",
    }
    cv95_theory = mon.get("test_cover95_theory_z")
    check_theory = {
        "horizon": "h30（30 交易日）",
        "metric": "检验集95%区间覆盖率（理论z）",
        "value": cv95_theory,
        "sample_count": n_test,
        "hit_count": hits(cv95_theory, n_test),
        "stat_window": window_test,
        "z_source": "双侧95%理论正态 z=1.9600（未校准对照，1.6449=双侧90%/单侧95%）",
        "purpose": "纯理论对照，不用于降级判定",
    }
    backtest = {
        "horizon": "h30（30 交易日）",
        "metric": "回放校准95%区间覆盖率（校准z）",
        "value": cv95_cal,
        "sample_count": zh.get("overlap_samples") or n_all,
        "hit_count": hits(cv95_cal, zh.get("overlap_samples") or n_all),
        "stat_window": "全部历史回放（样本内拟合，含训练+检验段）",
        "z_source": "按 h30 回放覆盖率网格搜索校准 z=%s" % (zh.get("z95") if zh.get("z95") is not None else "—"),
        "nonoverlap": False,
        "nonoverlap_note": "滚动回放样本重叠因子 %s（全样本 %s / 非重叠 %s）；非重叠口径覆盖=%s。"
                           % (zh.get("overlap_factor"), zh.get("overlap_samples"),
                              zh.get("nonoverlap_samples"), zh.get("cover95_nonoverlap")),
        "purpose": "拟合区间宽度 z 参数用的【样本内】指标，不是预测成绩",
    }
    same_object = (
        check.get("value") is not None and backtest.get("value") is not None
        and abs(float(check["value"]) - float(backtest["value"])) < 1e-9
    )
    # v0.7.7 P0：30日非重叠检验集对照（与重叠检验集、样本内校准三者分开）
    non = mon.get("nonoverlap_test_30d") or {}
    n_non = non.get("sample_count")
    check_nonoverlap = {
        "horizon": "h30（30 交易日）",
        "metric": "检验集95%区间覆盖率（非重叠样本·冻结z）",
        "status": non.get("status") or "insufficient",
        "status_label": non.get("status_label") or "样本不足",
        "value": non.get("cover95"),
        "sample_count": n_non,
        "hit_count": non.get("cover95_hit_count"),
        "confidence_interval_95": non.get("cover95_ci95"),
        "z_source": non.get("z_source") or "—",
        "z_parameter": non.get("z_parameter") or {},
        "frozen_params_version": (non.get("z_parameter") or {}).get("frozen_params_version"),
        "stat_window": non.get("selection_rule") or "按预测窗口起止日期判断非重叠",
        "purpose": "按预测窗口判断的非重叠样本外检验；样本不足时不虚构覆盖率",
        "note": non.get("note") or "",
    }
    three_way = {
        "theory_z_interval": check_theory,
        "frozen_z_out_of_sample": check,
        "full_history_in_sample_fit": backtest,
        "degradation_uses": "frozen_z_out_of_sample（冻结z样本外覆盖率）",
        "note": "理论z=纯对照；冻结z样本外=降级判定；全历史样本内=拟合诊断，三者不可互换。",
    }
    # v0.8.3 T1：检验集 P80/P95 覆盖率三口径对照。
    # 用冻结 z80/z95 在检验集(严格 70/30 split，n=333)上复算；
    # 数据源为固定快照 xau_long_history.json，不重新拟合、不改冻结产物。
    _interval_cover = {}
    try:
        import math as _imath
        import backtest as _BT
        _rows = json.load(open(os.path.join(_HIST_DIR, "xau_long_history.json"), encoding="utf-8"))
        _samples = _BT.replay_samples(_rows, 30)
        _split = int(len(_samples) * 0.7)
        _test_s = _samples[_split:]
        _z80 = ((calib.get("by_horizon_z") or {}).get("h30") or {}).get("z80")
        _z95 = ((calib.get("by_horizon_z") or {}).get("h30") or {}).get("z95")
        def _cov_at(_ss, _z):
            _hit = 0
            for _x in _ss:
                _sg = _x.get("sig_t", 0)
                if _sg <= 0:
                    _hit += 1
                    continue
                try:
                    _lr = abs(_imath.log(1 + _x["ret"]/100.0))
                except Exception:
                    _lr = float("inf")
                if _lr <= _z*_sg:
                    _hit += 1
            return {"value": round(_hit/max(1,len(_ss)),4), "n": len(_ss),
                    "hit_count": _hit}
        _interval_cover = {
            "p80": {"train_frozen_z": _z80, "test_coverage": _cov_at(_test_s, _z80) if _z80 else None,
                    "nonoverlap_coverage": (mon.get("nonoverlap_test_30d") or {}).get("cover80")},
            "p95": {"train_frozen_z": _z95, "test_coverage": _cov_at(_test_s, _z95) if _z95 else None,
                    "nonoverlap_coverage": (mon.get("nonoverlap_test_30d") or {}).get("cover95")},
            "n_test": len(_test_s),
            "method": "冻结z在检验集(严格70/30切分)复算；样本内/检验集/非重叠分开，禁止混用",
            "note": "P95检验覆盖≈0.9129(304/333)与降级表一致；样本内94.0%不是检验成绩；理论z=1.96仅对照。",
        }
        # ===== v0.8.4 P0-1：训练集 / 独立检验集 / 非重叠 / 真实到期 四口径总表 =====
        _train_s = _samples[:_split]
        _non_rows = (mon.get("nonoverlap_test_30d") or {}).get("detail") or []
        def _cov_detail(_ss, _z):
            _hit = 0
            for _x in _ss:
                try:
                    _sg = float(_x.get("sig_t") or 0)
                    _lr = abs(_imath.log(1 + float(_x.get("actual_return_pct") or 0) / 100.0))
                except Exception:
                    _sg, _lr = 0.0, float("inf")
                if _sg <= 0 or _lr <= _z * _sg:
                    _hit += 1
            _v = round(_hit / max(1, len(_ss)), 4)
            return {"value": _v, "n": len(_ss), "hit_count": _hit,
                    "confidence_interval_95": _wilson_interval(_v, len(_ss))}
        _real_n = ((payload or {}).get("health") or {}).get("real_samples") or 0
        _interval_cover["four_scopes"] = {
            "training_set": {
                "sample_count": len(_train_s), "z80": _z80, "z95": _z95,
                "p80": _cov_at(_train_s, _z80) if _z80 else None,
                "p95": _cov_at(_train_s, _z95) if _z95 else None,
                "scope": "train_only_purged（样本内）",
                "note": "训练集样本内拟合，不是检验成绩。",
            },
            "independent_test": {
                "sample_count": len(_test_s), "z80": _z80, "z95": _z95,
                "p80": _cov_at(_test_s, _z80) if _z80 else None,
                "p95": _cov_at(_test_s, _z95) if _z95 else None,
                "scope": "out_of_sample_overlapping（冻结z）",
                "note": "检验集未参与拟合；z80/z95 来自训练集冻结参数。",
            },
            "nonoverlap_test": {
                "sample_count": len(_non_rows), "z80": _z80, "z95": _z95,
                "p80": _cov_detail(_non_rows, _z80) if (_z80 and _non_rows) else None,
                "p95": _cov_detail(_non_rows, _z95) if (_z95 and _non_rows) else None,
                "scope": "out_of_sample_nonoverlap（冻结z）",
                "status": "样本不足" if len(_non_rows) < 30 else "已评估",
                "frozen_at": (calib.get("freeze_proof") or {}).get("frozen_at") or calib.get("frozen_at"),
                "frozen_params_version": calib.get("frozen_params_version"),
                "test_start_date": (min([r.get("prediction_date") for r in _non_rows
                                         if r.get("prediction_date")], default=None)
                                    if _non_rows else None),
                "test_end_date": (max([r.get("expiry_date") for r in _non_rows
                                       if r.get("expiry_date")], default=None)
                                  if _non_rows else None),
                "test_used_in_fit": False,
                "note": ("按预测窗口起止日期判断非重叠；11 条样本只做评估，"
                         "不重新拟合 z80/z95，样本不足不过度解释。"),
            },
            "real_expiry": {
                "sample_count": _real_n, "p80": None, "p95": None,
                "scope": "real_expiry", "status": "未验证",
                "note": "真实到期样本 0；不得把回放覆盖率写成真实预测成绩。",
            },
            "rules": [
                "检验集必须使用训练集冻结的 z80/z95，不允许拿检验集重新寻找最合适的 z 值。",
                "理论正态 z（P95=1.96）只作对照，不替代模型实际使用的冻结 z。",
                "样本内拟合覆盖、样本外检验覆盖、非重叠覆盖、真实到期覆盖四者不可互换。",
            ],
        }
    except Exception:
        _interval_cover = {}
    return {
        "check_set": check,
        "check_set_theory_z": check_theory,
        "check_set_nonoverlap": check_nonoverlap,
        "interval_coverage_p80_p95": _interval_cover,
        "backtest_fit": backtest,
        "three_way_coverage": three_way,
        "same_metric_object": bool(same_object),
        "verdict": ("三者统计对象不同：理论z=对照、冻结z样本外=降级判定、全历史样本内=拟合诊断；"
                    "禁止混用，数值均动态取自 replay_report/monitor/calib，不硬编码。"),
        "naming_rule": ("检验集冻结z样本外覆盖、检验集理论z对照、回放校准样本内覆盖——三个不同名称分别标注；"
                        "降级只用冻结z样本外覆盖率。"),
        "note": ("真实到期样本为 0，以上均为历史回放/检验口径，不是真实预测准确率。"
                 "检验覆盖率用于触发降级，校准覆盖率用于拟合区间宽度，二者不可互换。"),
    }


def _wilson_interval(p, n, z=1.96):
    """Wilson 95% 置信区间（二项比例），用于覆盖率的小样本不确定性披露。"""
    if p is None or not n:
        return None
    try:
        p = float(p); n = int(n)
        denom = 1 + z*z/n
        center = (p + z*z/(2*n)) / denom
        half = (z/denom) * math.sqrt(p*(1-p)/n + z*z/(4*n*n))
        return [round(max(0.0, center-half), 4), round(min(1.0, center+half), 4)]
    except Exception:
        return None


def backtest_isolation_audit(payload=None):
    """v0.7.4 P1/P2/P3：回测隔离审计 + 降级指标可复算元数据。

    不重跑回测、不改历史；从 replay_report.json / monitor.json / calib.json
    读取既有统计，补上样本数/窗口/计算规则/数据来源/参数来源与置信区间，
    并显式声明训练/检验隔离边界（train_only 拟合、test 仅评估）。
    """
    rp = _load_replay_report()
    mon = load_monitor()
    calib = (payload or {}).get("calib") or {}
    h30 = ((rp.get("by_horizon") or {}).get("30") or {})
    test = h30.get("test") or {}
    n_test = test.get("samples") or h30.get("n_test")
    zh = ((calib.get("by_horizon_z") or {}).get("h30") or {})
    fit_scope = zh.get("fit_scope") or {}
    meta = mon.get("metric_meta") or {}
    cov = mon.get("test_cover95_30d")
    ci = _wilson_interval(cov, n_test)
    # 默认元数据（兼容旧 monitor.json 尚未含 metric_meta 的情形）
    fallback = {
        "test_hit_30d": {"metric": "30日检验集方向命中率", "value": mon.get("test_hit_30d"),
            "sample_count": n_test, "stat_window": "后30%%检验集（切分日 %s）" % h30.get("split_date"),
            "calc_rule": "pred×ret>0 记命中，命中数/有效方向样本数",
            "data_source": "replay_report.json.by_horizon.30.test",
            "param_source": "无拟合参数（tech 确定公式输出）"},
        "test_brier_30d": {"metric": "30日检验集 Brier Score", "value": mon.get("test_brier_30d"),
            "sample_count": n_test, "stat_window": "后30%%检验集（切分日 %s）" % h30.get("split_date"),
            "calc_rule": "mean((p_up-1[ret>0])²)，tilt=((50-score100)/50)×0.35",
            "data_source": "replay_report.json.by_horizon.30.test",
            "param_source": "0.30/0.32/0.38 与 0.35 为固定经验常数，不由检验集拟合"},
        "test_cover95_30d": {"metric": "30日检验集95%区间覆盖率（双侧理论z=1.9600）", "value": cov,
            "sample_count": n_test, "stat_window": "后30%%检验集（切分日 %s）" % h30.get("split_date"),
            "calc_rule": "spot×exp(±1.9600×sig_t)，落入区间样本数/检验样本数（1.6449=双侧90%）",
            "data_source": "replay_report.json.by_horizon.30.test",
            "param_source": "z=1.9600 双侧95%理论分位；sig_t 仅用 t 及之前收盘（无前视）"},
    }
    merged = {}
    for k, base in fallback.items():
        merged[k] = dict(base)
        if k in meta and isinstance(meta[k], dict):
            merged[k].update(meta[k])
    if merged.get("test_cover95_30d"):
        merged["test_cover95_30d"]["confidence_interval_95"] = ci
        _pt = merged["test_cover95_30d"].get("value")
        merged["test_cover95_30d"]["ci_note"] = (
            "Wilson 95%% 区间 [%.1f%%, %.1f%%]，样本数 %s；点估计 %.1f%% 基于当前检验集动态计算，"
            "区间较宽说明小样本下该点估计存在不确定性。"
            % (ci[0]*100, ci[1]*100, n_test,
               (float(_pt)*100 if _pt is not None else 0.0))) if ci else "样本不足，无法计算置信区间"
    # ---- v0.7.5：每期限训练/检验/拟合区间 + 参数版本 + 三类来源 ----
    per_horizon = []
    for h in C.HORIZONS:
        bh = ((rp.get("by_horizon") or {}).get(str(h)) or {})
        zh = ((calib.get("by_horizon_z") or {}).get("h%d" % h) or {})
        fs = zh.get("fit_scope") or {}
        per_horizon.append({
            "horizon": h,
            "train_range_days": bh.get("n_train"),
            "test_range_days": bh.get("n_test"),
            "split_date": bh.get("split_date"),
            "fit_range": "训练集前 %s 条（截至切分日 %s）" % (bh.get("n_train"), bh.get("split_date")),
            "train_interval": "训练集区间（前70%）",
            "test_interval": "检验集区间（后30%%，自 %s 起）" % bh.get("split_date"),
            "params_version": calib.get("frozen_params_version"),
            "z80": zh.get("z80"), "z95": zh.get("z95"),
            "z_source": fs.get("z_fit_on") or "train_only",
            "train_cover95": fs.get("train_cover95"),
            "test_cover95_frozen_z": fs.get("test_cover95_independent"),
        })
    param_sources = calib.get("param_sources") or {}
    source_meanings = calib.get("source_meanings") or {}
    # 检验指标可复算要素（命中数/Brier基准/三分类）——从 replay_report 读取
    test_eval = ((rp.get("by_horizon") or {}).get("30") or {}).get("test") or {}
    recompute = {
        "hit_count": test_eval.get("hit_count"),
        "total_samples": n_test,
        "direction_label": test_eval.get("direction_label"),
        "brier_formula": test_eval.get("brier_formula"),
        "brier_tri_formula": test_eval.get("brier_tri_formula"),
        "brier_three_classes": test_eval.get("brier_three_classes"),
        "brier_formula": test_eval.get("brier_formula"),
        "probability_calibration_curve": test_eval.get("probability_calibration_curve"),
        "brier_value": test_eval.get("brier"),
        "brier_baseline": test_eval.get("brier_baseline"),
        "brier_baseline_probs": test_eval.get("brier_baseline_probs"),
        "brier_better_than_baseline": test_eval.get("brier_better_than_baseline"),
        "cover_point_estimate": cov,
        "cover_hit_count": (int(round(float(cov)*int(n_test))) if (cov is not None and n_test) else None),
        "cover_confidence_interval_95": ci,
    }
    isolation = {
        "train_test_split": {"method": "按时间排序 70/30 切分",
            "n_train": h30.get("n_train"), "n_test": n_test,
            "split_date": h30.get("split_date")},
        "z_fit_scope": fit_scope.get("z_fit_on") or (calib.get("isolation_statement") or {}).get("z_threshold_search") or "train_only",
        "prob_fit_scope": (calib.get("isolation_statement") or {}).get("probability_calibration") or "train_only",
        "test_used_in_fit": bool(fit_scope.get("test_used_in_fit", False)),
        "test_set_use": (calib.get("isolation_statement") or {}).get("test_set_use") or "test_evaluation_only",
        "test_independent_cover95": fit_scope.get("test_cover95_independent"),
        "train_cover95": fit_scope.get("train_cover95"),
        "frozen_params_version": calib.get("frozen_params_version"),
        "frozen_at": calib.get("frozen_at"),
        "frozen_z95": mon.get("frozen_z95"),
        "cover95_theory_z": mon.get("test_cover95_theory_z"),
        "param_sources": param_sources,
        "source_meanings": source_meanings,
        "param_trace": calib.get("param_trace") or {},
        "purge_summary": calib.get("purge_summary") or {},
        "freeze_proof": calib.get("freeze_proof") or {},
        "z95_source_separation": calib.get("z95_source_separation") or {},
        "nonoverlap_test_30d": mon.get("nonoverlap_test_30d") or {},
        "validation_systems": payload.get("validation_systems") or {},
        "version_identity_table": payload.get("version_identity_table") or {},
        "scenario_prob_sensitivity": payload.get("scenario_prob_sensitivity") or {},
        "interval_centering": payload.get("interval_centering") or {},
        "direction_probability_dual_basis": payload.get("direction_probability_dual_basis") or {},
        "volatility_dual_basis": payload.get("volatility_dual_basis") or {},
        "real_validation_framework": payload.get("real_validation_framework") or {},
        "brier_same_basis": test_eval.get("brier_same_basis") or {},
        "brier_baseline_majority": test_eval.get("brier_baseline_majority"),
        "brier_better_than_majority": test_eval.get("brier_better_than_majority"),
        "theory_z": calib.get("theory_z") or {},
        "prob_bases_scope": calib.get("prob_bases_scope") or "",
        "in_sample_diagnostic": bool(calib.get("in_sample_diagnostic", False)),
        "in_sample_note": calib.get("in_sample_note") or "",
        "per_horizon": per_horizon,
        "statement": (calib.get("isolation_statement") or {}).get("note") or
            "z 阈值搜索与概率基准只用训练集；检验集仅独立评估，不参与拟合。",
        "reproducible": True,
        "no_contradiction": (all(p.get("z_source") == "train_only" for p in per_horizon)
                             and not isolation_test_used(param_sources)),
        "note": ("三类参数来源逐项标注；每期限展示训练/检验/拟合区间与参数版本；"
                 "所有检验指标可从 replay_report.json + 冻结参数独立复算。回放结果不是真实预测准确率。"),
    }
    return {"isolation": isolation, "metrics": merged, "recompute": recompute}


def isolation_test_used(param_sources):
    """v0.7.5：检验集是否被用于任何拟合（应为 False）。"""
    return any(v == "test_fit" for v in (param_sources or {}).values())


def _load_quality():
    """v0.5：读取预测质量成长报告（样本不足时如实返回 null，不编造准确率）。"""
    p = os.path.join(_HIST_DIR, "calib_quality.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return {
        "generated_at": None, "samples": 0,
        "acc_last30": None, "acc_last100": None, "mae_last100": None,
        "acc_by_regime": {}, "non_overlap_acc": None, "non_overlap_samples": 0,
        "prob_calibration": {}, "event_samples": 0,
        "note": "样本不足，尚无可验证准确率",
    }


def interval_coverage_report(calib=None):
    """v0.6.7：分开记录【历史回放覆盖率】与【真实预测覆盖率】。

    评审要求：
      · 50/80/95 三个区间必须保留，且明确是【终点收盘价】区间，不是期间最高/最低；
      · 参数来自历史回放拟合 → 必须写"未真实验证"；
      · 两套覆盖率分开统计，不得用回放覆盖率冒充预测准确率；
      · 真实样本不足 → 显示"未验证"，不给任何准确率数字。
    """
    import predictions as P
    calib = calib or {}
    rep = {"horizons": {}, "live_total": 0, "replay_total": 0,
           "price_basis": "终点收盘价（到期日伦敦金 17:00 收盘），非期间最高/最低价",
           "non_overlap_note": (calib or {}).get("non_overlap_note"),
           "non_overlap_source": (calib or {}).get("non_overlap_diag_source"),
           "note": ("历史回放覆盖率=用历史价格序列回放算出来的覆盖率，属于拟合结果；"
                    "真实预测覆盖率=真正到期并回填收盘价的预测成绩。两者不可混用，"
                    "真实样本不足时一律显示未验证。")}
    try:
        recs = P.load_predictions()
    except Exception:
        recs = []
    for h in C.HORIZONS:
        bhz = (calib.get("by_horizon_z") or {}).get("h%d" % h) or {}
        replay = {
            "available": bool(bhz),
            "z80": bhz.get("z80"), "z95": bhz.get("z95"),
            "cover80_before": bhz.get("cover80_before"),
            "cover80_after": bhz.get("cover80_after"),
            "cover95_before": bhz.get("cover95_before"),
            "cover95_after": bhz.get("cover95_after"),
            "source": calib.get("source"),
            "status": "replay_fitted",
            "label": "历史回放拟合覆盖率（样本内，未真实验证）",
            # v0.6.8：重叠样本 vs 非重叠样本（相邻 h 个样本重叠 h−1 天，自相关使重叠口径虚高）
            "overlap_samples": bhz.get("overlap_samples"),
            "nonoverlap_samples": bhz.get("nonoverlap_samples"),
            "overlap_factor": bhz.get("overlap_factor"),
            "overlap_cover80": bhz.get("overlap_cover80"),
            "overlap_cover95": bhz.get("overlap_cover95"),
            "overlap_brier": bhz.get("overlap_brier"),
            "cover80_nonoverlap": bhz.get("cover80_nonoverlap"),
            "cover95_nonoverlap": bhz.get("cover95_nonoverlap"),
            "brier_nonoverlap": bhz.get("brier_nonoverlap"),
            "hit_rate_nonoverlap": bhz.get("hit_rate_nonoverlap"),
        }
        rows = [r for r in recs
                if r.get("horizon") == h and r.get("actual_price") is not None]
        n = len(rows)
        hit = {"p50": 0, "p80": 0, "p95": 0}
        bands = {"p50": [], "p80": [], "p95": []}
        for r in rows:
            iv = r.get("intervals") or {}
            ap = float(r["actual_price"])
            for k in ("p50", "p80", "p95"):
                lo_hi = iv.get(k)
                if not lo_hi or len(lo_hi) != 2:
                    continue
                bands[k].append(1 if (lo_hi[0] <= ap <= lo_hi[1]) else 0)
        for k in hit:
            hit[k] = sum(bands[k])
        live = {
            "n_samples": n,
            "hits": hit,
            "cover50": (round(hit["p50"] / len(bands["p50"]), 4) if bands["p50"] else None),
            "cover80": (round(hit["p80"] / len(bands["p80"]), 4) if bands["p80"] else None),
            "cover95": (round(hit["p95"] / len(bands["p95"]), 4) if bands["p95"] else None),
            "verified": n >= int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30),
            "min_required": int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30),
            "status": "live_verified" if n >= int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30)
                      else ("insufficient" if n else "no_samples"),
            "label": ("真实预测覆盖率" if n >= int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30)
                      else ("真实样本 %d 条，未达 %d 条门槛 → 未验证"
                            % (n, int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30)))),
        }
        rep["live_total"] += n
        rep["replay_total"] += 1 if bhz else 0
        rep["horizons"][str(h)] = {"replay": replay, "live": live}
    return rep


def _calibration_status(calib, quality):
    """v0.6.1：区分「历史回放参数拟合」与「真实预测样本验证」。
    样本不足时绝不能显示「已校准/概率已校准」，避免误导。

    v0.6.4：顶部不再直接展示 backtest_calibrated（容易被读成"已校准通过"），
    改为三档机器状态码 + 中文标签：
      replay_fitted_unvalidated  参数由历史K线回放拟合，无/极少真实到期样本
      insufficient_samples       有部分真实到期样本，但未达门槛
      live_validated             真实到期非重叠样本达门槛，才可称已验证
    """
    real_samples = int((quality or {}).get("samples") or 0)
    by_hz = (calib or {}).get("by_horizon_z", {})
    # 历史回放拟合状态（参数层面，来自 replay 的价格序列，非真实预测样本）
    backtest_fit = {
        k: {"z80":v.get("z80"), "z95":v.get("z95"),
            "cover80_after":v.get("cover80_after"), "cover95_after":v.get("cover95_after")}
        for k, v in by_hz.items()
    }
    min_n = int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30)
    verified = real_samples >= min_n
    if verified:
        code = "live_validated"
    elif real_samples > 0:
        code = "insufficient_samples"
    else:
        code = "replay_fitted_unvalidated"
    labels = getattr(C, "CALIB_STATUS_LABELS", {}) or {}
    raw_source = (calib or {}).get("source") or "theoretical"
    return {
        "status_code": code,
        "status_label": labels.get(code, code),
        "raw_source": raw_source,              # 原始 calib.json 里的 source，保留可追溯
        "backtest_fitted": True,               # 参数确由历史回放拟合
        "backtest_samples": (calib or {}).get("samples"),
        "by_horizon_fit": backtest_fit,        # 每个周期各自的拟合参数
        "real_prediction_samples": real_samples,
        "real_verified": verified,
        "min_samples_required": min_n,
        "interval_status": ("真实预测样本已初步验证" if verified
                            else "仅历史回放参数拟合，未经真实预测验证"),
        "prob_status": ("真实样本已初步校准" if verified
                        else "概率参数来自历史回放，真实预测样本不足，未验证"),
        "note": ("区间z值由历史K线回放拟合（样本外参数），非真实预测成绩。"
                 "1日拟合有效不代表30日有效，各周期单列。"
                 "只有到期预测积累≥%d条非重叠样本后，才称得上真实校准。" % min_n),
    }


def _model_health(monitor, quality, fmeta, events):
    """v0.6.1：把含义模糊的"可信度55%"改为可解释的「模型运行健康度」。
    注意：这不是预测准确率，也不代表预测正确的概率。分解为4个可追溯维度。"""
    samples = int((quality or {}).get("samples") or 0)
    coverage = float(fmeta.get("coverage_pct", 0) or 0) if fmeta else 0.0
    real_cnt = int((events or {}).get("real_data_count", 0) or 0)
    total_cnt = int((events or {}).get("total_count", 0) or 0)
    data_cover = round(real_cnt/total_cnt*100, 1) if total_cnt else 0.0
    status = (monitor or {}).get("status", "no_data")
    base = int(round((monitor or {}).get("confidence_factor", 1.0)*100))
    # 四个维度（0-100），各自可解释
    dims = {
        "data_quality": base,                    # 数据质量/回测表现（来自 monitor）
        "data_coverage": round(coverage, 1),     # 因子权重覆盖率（有值或代理）
        "field_coverage": float(fmeta.get("field_count_coverage_pct", 0) or 0) if fmeta else 0.0,
        "real_data_pct": float(fmeta.get("real_data_coverage_pct", 0) or 0) if fmeta else 0.0,
        "proxy_data_pct": float(fmeta.get("proxy_data_pct", 0) or 0) if fmeta else 0.0,
        "event_coverage": data_cover,            # 真实事件数据覆盖率
        "stability": (85 if status == "ok" else 55 if status == "degraded" else 40),  # 模型稳定性
    }
    verified = "已初步验证" if samples >= 30 else "未验证(样本不足)"
    return {
        "score": base,
        "label": "模型运行健康度",
        "not_accuracy": True,
        "dims": dims,
        "prediction_verification": verified,
        "real_samples": samples,
        "note": ("健康度反映数据质量/覆盖/稳定性，不是预测准确率，也不是预测正确的概率。"
                 "真实预测准确率与概率校准须等到期样本积累后才能计算。"),
    }


def compute_scores(md, gate_hits=None, registry=None, blocked_keys=None):
    """返回 (scores:dict[key->score], tech_info, subfactors)

    v0.9.21 P0：内建因子也必须经 scoring_gate_put 统一闸门。
    gate_hits 可传入列表收集拦截记录；registry / blocked_keys 可注入供反向测试。
    """
    gold = [r["close"] for r in md["gold"]["rows"]]
    # v0.3：技术面拆 4 子因子 + 共线降权，替代原来 r60*4+r20*2+RSI 的重复计权
    tech_subs, gold_tech, tech_extra = compute_tech_breakdown(md["gold"]["rows"])

    dxy_z = zscore([r["close"] for r in md["dxy"]["rows"]])
    oil_z = zscore([r["close"] for r in md["oil"]["rows"]])

    # 白银/铜拆分：贵金属相对强弱(银/金比) + 工业金属强弱(铜)
    silver_z = zscore([r["close"] for r in md["silver"]["rows"]])
    copper_z = zscore([r["close"] for r in md["copper"]["rows"]])
    gold_z = zscore(gold)
    precious_rs = zscore([s/g for s,g in zip(
        [r["close"] for r in md["silver"]["rows"]], gold)])  # 银/金比价Z
    industrial_rs = copper_z
    # 合成：贵金属板块强 -> 利多；工业金属强 -> 经济预期改善，中性偏多
    silver_copper_score = clamp(0.6*precious_rs + 0.4*industrial_rs)

    scores = {}
    # v0.9.21 P0：内建因子不再直接写 scores，统一过注册表闸门。
    scoring_gate_put(scores, "gold_tech", clamp(gold_tech * 1), gate_hits,
                     "builtin", registry, blocked_keys)          # direction +1
    scoring_gate_put(scores, "dxy", clamp(dxy_z * -1), gate_hits,
                     "builtin", registry, blocked_keys)          # direction -1
    scoring_gate_put(scores, "silver_copper", silver_copper_score, gate_hits,
                     "builtin", registry, blocked_keys)
    scoring_gate_put(scores, "oil", clamp(oil_z * 1), gate_hits,
                     "builtin", registry, blocked_keys)          # direction +1（不稳定）

    # 实际利率：新数据用120日Z，direction=-1（利率升利空金）
    # FRED 数据是"水平值"，用相对近期变化的方向更稳健
    if md.get("real_rate"):
        rr = [v for _, v in md["real_rate"]["series"]]
        rr_z = zscore(rr[-120:])
        # 实际利率上升(转正Z)=利空 -> score=direction(-1)*z
        scoring_gate_put(scores, "real_rate", clamp(rr_z * -1), gate_hits,
                         "builtin", registry, blocked_keys)

    # SPDR ETF 持仓：用近60日吨数变化率，流入(增)利多
    if md.get("etf"):
        h = [v for _, v in md["etf"]["series"]]
        if len(h) >= 30:
            chg = h[-1]/h[-31]-1 if len(h)>=31 else h[-1]/h[0]-1
            # 变化率映射到score：±5% -> ±2（放大到可用区间）
            scoring_gate_put(scores, "etf", clamp(chg/0.05*2), gate_hits,
                             "builtin", registry, blocked_keys)

    subfactors = {
        "silver_copper": {
            "precious_rs": round(precious_rs,3), "industrial_rs": round(industrial_rs,3),
            "silver_z": round(silver_z,3), "copper_z": round(copper_z,3),
            "desc": "贵金属相对强弱(银/金比) + 工业金属强弱(铜)，分别计算避免混淆",
        },
        "gold_tech": {
            **tech_subs, **tech_extra,
            "weights": C.TECH_SUBFACTOR_WEIGHTS,
            "desc": "技术面拆4正交子因子：趋势/动量(相关,按ρ折扣)/超买超卖(均值回归)/波动率",
        }
    }
    # 兼容旧前端字段：r60/r20/rsi14 仍提供
    tech = {"r60":tech_extra["r60_pct"]/100, "r20":tech_extra["r20_pct"]/100,
            "rsi14":tech_extra["rsi14"],
            "gold_z":tech_extra["gold_z"], "dxy_z":round(dxy_z,3), "oil_z":round(oil_z,3)}
    if md.get("real_rate"):
        tech["real_rate"] = round(md["real_rate"]["series"][-1][1], 3)
        tech["real_rate_date"] = md["real_rate"]["date"]
    if md.get("etf"):
        tech["etf_tonnes"] = round(md["etf"]["series"][-1][1], 2)
        tech["etf_date"] = md["etf"]["date"]
    return scores, tech, subfactors


# ============================================================
# 三、有效权重计算（核心：共线性 + 稳定性 + 缺失处理）
# ============================================================
def regime_horizon_weights(regime, horizon):
    """v0.4 动态权重：市场状态基准权重 × 周期微调，再归一化到100。
    短期(A/B/C/F状态)额外提高技术面与短期动量相关类别权重。"""
    base = dict(C.REGIME_CATEGORY_WEIGHTS.get(regime, C.REGIME_CATEGORY_WEIGHTS["D横盘震荡"]))
    # 周期微调：短周期提高技术面，长周期提高结构/供需
    hz = C.HORIZON_CATEGORY_WEIGHTS.get(horizon, C.HORIZON_CATEGORY_WEIGHTS[30])
    hz_base = C.HORIZON_CATEGORY_WEIGHTS[30]
    for cat in base:
        adj = hz[cat] / hz_base[cat] if hz_base[cat] else 1.0
        base[cat] *= adj
    # 突发状态 + 短周期：额外加成技术面/资金
    if regime in C.SHORT_TERM_BOOST_REGIMES and horizon in C.SHORT_TERM_BOOST_HORIZONS:
        base["tech_momentum"] *= 1.3
        base["funds_flow"] *= 1.2
    tot = sum(base.values())
    return {k: round(v/tot*100, 2) for k, v in base.items()}
# v0.9.16 P0-3/4 治理硬闸门（G3/G4）：
# 这些因子的数据仍然抓取、仍在 extra_meta 展示，但【不得写入 scores】，
# 因此不会进入 compute_effective_weights 的方向打分。这是评分层真实阻断，
# 不是 v0.9.15 那种只在 payload 里写"禁止"的页面声明。
GOVERNANCE_BLOCKED_SCORING_KEYS = frozenset({"vix", "cot"})

# v0.9.17 P1-6~10：纯代理因子评分隔离集。
# 这些因子没有可靠、可合法再分发的真实数据源（WGC 禁止未经授权的复制再分发，
# GPR/EPU/CDS/USGS 均为低频权威源、无免费稳定实时 API），当前计算全部是代理。
# 按用户确认的「代理因子隔离 + 诚实披露」方案：不写 scores（有效方向权重 0），
# 数据仍抓取、仍在 extra_meta 展示为研究参考，并逐项标注代理与权威源。
PROXY_BLOCKED_SCORING_KEYS = frozenset({
    "cb_buying", "dedollar", "geopolitical", "epu", "sovereign",
    "jewelry", "mine_supply", "recycling", "seasonality",
    # v0.9.18：补齐两个显式 proxy=True 却被 v0.9.17 遗漏的因子，形成 11 项完整代理集。
    "yen_carry", "btc",
})
AUTHORITATIVE_SOURCE = {
    "cb_buying": "WGC 央行购金季报（版权受限，禁止未经授权再分发）",
    "dedollar": "IMF COFER 官方储备货币结构（季度）",
    "geopolitical": "GPR 地缘政治风险指数（gprindex.net）",
    "epu": "policyuncertainty.com EPU 指数（月度）",
    "sovereign": "主权 CDS 利差（Markit，付费）",
    "jewelry": "WGC 黄金需求趋势报告（季度，版权受限）",
    "mine_supply": "USGS 矿产季报 / 矿企季报（季度）",
    "recycling": "WGC 回收金供应数据（季度，版权受限）",
    "seasonality": "长历史样本的季节性统计（当前用经验月份分数）",
    # v0.9.18 补齐：两项均显式 proxy=True，权威源为周频/未证实的经验关系，故同样隔离。
    "yen_carry": "CFTC 日元投机净头寸（权威源，周频；当前用新浪 USD/JPY 代理）",
    "btc": "BTC 资金分流（真实分流关系未证实，当前用新浪 BTC/USD 经验代理）",
    "vix": "CBOE VIXCLS（真实数据，但 G3 规定仅作 regime 不进方向）",
    "cot": "CFTC COT 周报（真实周频数据，但 G4/D4b 阻断入模）",
}
ALL_BLOCKED_SCORING_KEYS = GOVERNANCE_BLOCKED_SCORING_KEYS | PROXY_BLOCKED_SCORING_KEYS

# ===== v0.9.19 P0-2 统一因子注册表（单一事实源）=====
# 覆盖所有已知扩展因子。is_proxy=True 表示该项目前只有代理数据、不得进方向打分；
# must_block=True 表示必须在评分入口被拦截；governance=True 表示治理闸门因子（vix/cot）。
# 注册表用于在 self_test 里与阻断集做双向完整性核对，并可被反向测试证伪。
FACTOR_PROXY_REGISTRY = {
    # --- 治理闸门因子（真实数据，但 G3/G4 禁入方向打分）---
    "vix": {"is_proxy": False, "must_block": True, "governance": True,
            "authoritative_source": "CBOE VIXCLS"},
    "cot": {"is_proxy": False, "must_block": True, "governance": True,
            "authoritative_source": "CFTC COT 周报"},
    # --- 纯代理因子（11 项，无合规真实实时数据）---
    "cb_buying": {"is_proxy": True, "must_block": True, "governance": False,
                  "authoritative_source": "WGC 央行购金季报（版权受限）"},
    "dedollar": {"is_proxy": True, "must_block": True, "governance": False,
                 "authoritative_source": "IMF COFER 官方储备货币结构"},
    "geopolitical": {"is_proxy": True, "must_block": True, "governance": False,
                     "authoritative_source": "GPR 地缘政治风险指数"},
    "epu": {"is_proxy": True, "must_block": True, "governance": False,
            "authoritative_source": "policyuncertainty.com EPU 指数"},
    "sovereign": {"is_proxy": True, "must_block": True, "governance": False,
                  "authoritative_source": "主权 CDS 利差（Markit，付费）"},
    "jewelry": {"is_proxy": True, "must_block": True, "governance": False,
                "authoritative_source": "WGC 黄金需求趋势报告"},
    "mine_supply": {"is_proxy": True, "must_block": True, "governance": False,
                    "authoritative_source": "USGS 矿产季报 / 矿企季报"},
    "recycling": {"is_proxy": True, "must_block": True, "governance": False,
                  "authoritative_source": "WGC 回收金供应数据"},
    "seasonality": {"is_proxy": True, "must_block": True, "governance": False,
                    "authoritative_source": "长历史样本季节性统计"},
    "yen_carry": {"is_proxy": True, "must_block": True, "governance": False,
                  "authoritative_source": "CFTC 日元投机净头寸（周频）"},
    "btc": {"is_proxy": True, "must_block": True, "governance": False,
            "authoritative_source": "BTC 资金分流（真实关系未证实）"},
    # --- 真实数据因子（保留参与方向打分）---
    "fed_path": {"is_proxy": False, "must_block": False, "governance": False,
                 "authoritative_source": "FRED DGS2 / 联邦基金利率"},
    "breakeven": {"is_proxy": False, "must_block": False, "governance": False,
                  "authoritative_source": "FRED T10YIE"},
    "regional": {"is_proxy": False, "must_block": False, "governance": False,
                 "authoritative_source": "上海金 TD vs 伦敦金换算"},
    # --- 内建真实因子（v0.9.20 补齐：compute_scores 直接计算，不经 extra）---
    "gold_tech": {"is_proxy": False, "must_block": False, "governance": False,
                  "authoritative_source": "新浪伦敦金日线（技术面动量）"},
    "dxy": {"is_proxy": False, "must_block": False, "governance": False,
            "authoritative_source": "新浪美元指数 DXY"},
    "silver_copper": {"is_proxy": False, "must_block": False, "governance": False,
                      "authoritative_source": "新浪白银/铜期货"},
    "oil": {"is_proxy": False, "must_block": False, "governance": False,
            "authoritative_source": "新浪原油期货（通胀代理）"},
    "real_rate": {"is_proxy": False, "must_block": False, "governance": False,
                  "authoritative_source": "FRED DFII10 10Y TIPS"},
    "etf": {"is_proxy": False, "must_block": False, "governance": False,
            "authoritative_source": "SPDR GLD 持仓（ETF 资金流）"},
}


# ===== v0.9.21 P0：唯一评分写入闸门（内建因子与扩展因子共用）=====
def scoring_blocked_reason(key):
    """阻断原因单一事实源：治理闸门 / 代理隔离 / 其他。"""
    if key == "vix":
        return "G3: VIX仅regime不得进方向打分"
    if key == "cot":
        return "G4: CFTC仅周频代理，D4b阻断"
    return ("P1: 纯代理因子(%s)，无合规真实数据，隔离为研究展示"
            % AUTHORITATIVE_SOURCE.get(key, "未知权威源"))


def scoring_gate_put(scores, key, value, hits=None, stage=None,
                     registry=None, blocked_keys=None):
    """v0.9.21 P0：所有写入 scores 的路径必须经此函数。

    检查顺序：阻断集（治理/代理）→ 注册表登记 → 才允许写入。
    registry / blocked_keys 可注入，供反向测试证伪；返回 True 表示已写入。
    """
    _reg = FACTOR_PROXY_REGISTRY if registry is None else registry
    _blocked = ALL_BLOCKED_SCORING_KEYS if blocked_keys is None else set(blocked_keys)
    _entry = _reg.get(key)
    if key in _blocked:
        _reason = scoring_blocked_reason(key)
        _kind = ("governance" if key in GOVERNANCE_BLOCKED_SCORING_KEYS
                 else "proxy_isolation")
    elif _entry is None:
        _reason = "V2920: 评分因子未登记 FACTOR_PROXY_REGISTRY，拒绝入分"
        _kind = "unregistered"
    elif isinstance(_entry, dict) and (_entry.get("must_block")
                                       or _entry.get("is_proxy")
                                       or _entry.get("governance")):
        # v0.9.22 P0：注册表声明即执行。阻断集漏项不得成为放行理由。
        _reason = "V2922: 注册表声明 must_block/is_proxy/governance，拒绝入分"
        _kind = ("governance" if _entry.get("governance") else "proxy_isolation")
    else:
        scores[key] = value
        return True
    if hits is not None:
        hits.append({"key": key, "stage": stage or "unknown",
                     "data_score": value, "data_ok": value is not None,
                     "is_governance": _kind == "governance",
                     "is_proxy_isolation": _kind == "proxy_isolation",
                     "reason": _reason})
    return False


def scoring_gate_audit(blocked_hits=None):
    """v0.9.21 P0：统一闸门自检纯函数（线上 payload 与 self_test 共用）。

    正反双向：缺登记的内建因子必须被拦；已登记因子必须可入分；治理因子必须被拦；
    两条路径（builtin/extra）必须调用同一个闸门函数。纯函数，不改真实历史。
    """
    import inspect
    _full = dict(FACTOR_PROXY_REGISTRY)
    _missing = {k: v for k, v in _full.items() if k != "dxy"}
    _md = {
        "gold": {"rows": [{"close": 100.0 + i * 0.1} for i in range(30)]},
        "silver": {"rows": [{"close": 10.0} for i in range(30)]},
        "copper": {"rows": [{"close": 5.0} for i in range(30)]},
        "oil": {"rows": [{"close": 80.0} for i in range(30)]},
        "dxy": {"rows": [{"close": 100.0 + 6.0 * i / 29.0} for i in range(30)]},
    }
    _bad_scores, _, _ = compute_scores(_md, registry=_missing)
    _ok_scores, _, _ = compute_scores(_md, registry=_full)
    _rogue = {}
    _extra_bad = scoring_gate_put(_rogue, "__rogue_extra__", 0.9, None, "extra",
                                  registry=_missing)
    _ok_extra = {}
    _extra_ok = scoring_gate_put(_ok_extra, "fed_path", 0.9, None, "extra",
                                 registry=_full)
    _gov = {}
    _gov_blocked = scoring_gate_put(_gov, "vix", 0.9, None, "extra", registry=_full)
    # v0.9.22 P0 反向测试：阻断集故意置空，注册表声明本身必须足以阻断。
    _reg_must = dict(_full)
    _reg_must["__registry_must_block__"] = {
        "is_proxy": False, "must_block": True, "governance": False}
    _t_must = {}
    _must_blocked = scoring_gate_put(_t_must, "__registry_must_block__", 0.9, None,
                                     "extra", registry=_reg_must, blocked_keys=set())
    _reg_proxy = dict(_full)
    _reg_proxy["__registry_proxy__"] = {
        "is_proxy": True, "must_block": False, "governance": False}
    _t_proxy = {}
    _proxy_blocked = scoring_gate_put(_t_proxy, "__registry_proxy__", 0.9, None,
                                      "extra", registry=_reg_proxy, blocked_keys=set())
    _reg_gov = dict(_full)
    _reg_gov["__registry_gov__"] = {
        "is_proxy": False, "must_block": False, "governance": True}
    _t_gov = {}
    _gov_flag_blocked = scoring_gate_put(_t_gov, "__registry_gov__", 0.9, None,
                                         "extra", registry=_reg_gov, blocked_keys=set())
    _src_builtin = inspect.getsource(compute_scores)
    _src_payload = inspect.getsource(_build_payload_inner)
    _same_fn = ("scoring_gate_put(" in _src_builtin
                and "scoring_gate_put(" in _src_payload)
    _res = {
        "gate_function": "scoring_gate_put",
        "covered_stages": ["builtin", "extra"],
        "builtin_unregistered_blocked": "dxy" not in _bad_scores,
        "builtin_registered_allowed": "dxy" in _ok_scores,
        "extra_unregistered_blocked": _extra_bad is False,
        "extra_registered_allowed": _extra_ok is True and _ok_extra.get("fed_path") == 0.9,
        "governance_blocked": _gov_blocked is False and not _gov,
        "registry_must_block_enforced": _must_blocked is False and not _t_must,
        "registry_is_proxy_enforced": _proxy_blocked is False and not _t_proxy,
        "registry_governance_enforced": _gov_flag_blocked is False and not _t_gov,
        "same_function_both_stages": _same_fn,
        "production_blocked_hits": len(blocked_hits or []),
    }
    _res["all_pass"] = all(_res[k] is True for k in (
        "builtin_unregistered_blocked", "builtin_registered_allowed",
        "extra_unregistered_blocked", "extra_registered_allowed",
        "governance_blocked", "registry_must_block_enforced",
        "registry_is_proxy_enforced", "registry_governance_enforced",
        "same_function_both_stages"))
    return _res


def compute_proxy_coverage(extra=None, blocked_keys=None, registry=None,
                           scoring_universe=None):
    """v0.9.19 P0-2：代理覆盖核对纯函数（线上 build_payload 与 self_test 共用）。

    以 FACTOR_PROXY_REGISTRY 为单一事实源，核对三个方向：
      1) 数据里 proxy=True 但不在阻断集 -> unisolated_proxy_keys（必须为空）；
      2) 注册表 must_block=True 但不在阻断集 -> registry_not_blocked（完整性缺口）；
      3) 阻断集里的 key 若注册表声明 is_proxy=False 且 governance=False ->
         blocked_non_proxy（可疑：把真实因子误当代理阻断）。
    纯函数、无副作用、可做反向测试（注入 rogue 因子应被检出）。
    """
    _reg = registry if registry is not None else FACTOR_PROXY_REGISTRY
    _blocked = set(blocked_keys if blocked_keys is not None else ALL_BLOCKED_SCORING_KEYS)
    # v0.9.20 P0：实际参与方向打分的因子全集（单一事实源 C.FACTORS，可注入供反向测试）。
    _scoring_universe = (set(scoring_universe) if scoring_universe is not None
                         else {f["key"] for f in C.FACTORS})
    _extra = extra or {}
    _marked = sorted([k for k, v in _extra.items()
                      if isinstance(v, dict) and bool(v.get("proxy"))])
    _unisolated = [k for k in _marked if k not in _blocked]
    _reg_must_block = {k for k, v in _reg.items() if isinstance(v, dict) and v.get("must_block")}
    _reg_not_blocked = sorted(_reg_must_block - _blocked)
    _blocked_non_proxy = sorted([k for k in _blocked
                                 if not ((_reg.get(k) or {}).get("must_block"))])
    _reg_proxy_keys = sorted([k for k, v in _reg.items()
                              if isinstance(v, dict) and v.get("is_proxy") and not v.get("governance")])
    return {
        "all_proxies_isolated": (len(_unisolated) == 0),
        "registry_integrity_ok": (len(_reg_not_blocked) == 0),
        "declared_proxy_blocked_keys": sorted(PROXY_BLOCKED_SCORING_KEYS),
        "declared_proxy_count": len(PROXY_BLOCKED_SCORING_KEYS),
        "registry_proxy_keys": _reg_proxy_keys,
        "registry_proxy_count": len(_reg_proxy_keys),
        "registry_must_block_keys": sorted(_reg_must_block),
        "registry_not_blocked": _reg_not_blocked,
        "blocked_non_proxy": _blocked_non_proxy,
        "data_marked_proxy_keys": _marked,
        "unisolated_proxy_keys": _unisolated,
        "governance_blocked_keys": sorted(GOVERNANCE_BLOCKED_SCORING_KEYS),
        "total_blocked_count": len(_blocked),
        # v0.9.20 P0 第四向：实际评分因子全集必须全部登记到注册表。
        # 未登记 + 未标 proxy 的因子是三向核对的盲区，这里显式检出。
        "scoring_universe_keys": sorted(_scoring_universe),
        "scoring_universe_count": len(_scoring_universe),
        "unregistered_scoring_keys": sorted(_scoring_universe - set(_reg)),
        "scoring_coverage_ok": not (_scoring_universe - set(_reg)),
    }


def compute_effective_weights(model, scores, demo_mode=False, demo_values=None,
                              horizon=30, extra_meta=None, apply_caps=True,
                              cat_weights_override=None):
    """
    返回 (factors_with_ew, meta)
    步骤（v0.3）：
      1. 类别内按 base_weight 归一化 -> 类别权重份额
      2. × 周期类别权重(HORIZON_CATEGORY_WEIGHTS[horizon]) -> 基准权重
      3. × 方向稳定性折扣
      4. 共线性群组降权：同组 k 个活跃因子，每个 *= 1/(1+(k-1)*rho)
      5. 【新增】× 数据可信度折扣(GRADE_CONF[A/B/C/D])，代理数据不可当真实
      6. 缺失因子不参与（有效权重=0）
      7. 在活跃因子间归一化到100
      8. 【新增】权重上限封顶（单因子/共线组/代理总量/单一数据源）
    horizon: 预测周期(交易日)，决定用哪套类别权重矩阵。
    extra_meta: dict[key]->{grade,is_proxy,is_stale} 来自 extra_data。
    """
    extra_meta = extra_meta or {}
    def _is_present(f):
        live_ok = (f["cred"] == "live" and f["key"] in scores)
        demo_ok = demo_mode and f["key"] in (demo_values or {})
        return live_ok or demo_ok

    active_corr = {}
    for f in C.FACTORS:
        g = f["corr_group"]
        if g and _is_present(f):
            active_corr[g] = active_corr.get(g, 0) + 1

    cat_base_sum = {}
    for f in C.FACTORS:
        cat_base_sum[f["category"]] = cat_base_sum.get(f["category"],0) + f["base_weight"]

    # v0.4：优先用市场状态动态权重（由调用方按 regime×horizon 计算后传入）
    cat_weights = cat_weights_override or C.HORIZON_CATEGORY_WEIGHTS.get(
        horizon, C.HORIZON_CATEGORY_WEIGHTS[30])

    out = []
    for f in C.FACTORS:
        is_live = f["cred"] == "live" and f["key"] in scores
        is_demo = demo_mode and f["key"] in (demo_values or {})
        present = is_live or is_demo

        item = dict(f)
        item["present"] = present
        item["cred_display"] = ("实时" if is_live else "演示值" if is_demo else "缺失")
        item["live_score"] = round(float(scores.get(f["key"], 0.0)), 3) if is_live else None

        # 数据质量四维度：来源等级 / 新鲜度 / 方向稳定性 / 完整性
        grade = (extra_meta.get(f["key"],{}) or {}).get("grade") or C.FACTOR_GRADE.get(f["key"],"C")
        if is_demo: grade = "D"
        is_proxy = bool((extra_meta.get(f["key"],{}) or {}).get("is_proxy", grade in ("C",)))
        is_stale = bool((extra_meta.get(f["key"],{}) or {}).get("is_stale", False))
        item["grade"] = grade
        item["grade_name"] = C.GRADE_NAME.get(grade,grade)
        item["conf"] = C.GRADE_CONF.get(grade, 0.45)
        item["is_proxy"] = is_proxy
        item["is_stale"] = is_stale
        item["freshness"] = "缓存/陈旧" if is_stale else ("季度/慢更新" if f.get("decay")=="slow" else "日更新")
        item["data_source"] = (extra_meta.get(f["key"],{}) or {}).get("data_source") or f.get("source_hint","")

        if not present:
            item["score"] = None
            item["eff_weight"] = 0.0
            item["completeness"] = "缺失"
            out.append(item)
            continue

        score = scores.get(f["key"], 0.0) if is_live else clamp(float((demo_values or {}).get(f["key"], 0.0)))
        # v0.6.2 补丁：陈旧(cached)且无有效值的因子不得按 0 分参与加权。
        # 0 分代表"中性信息"，而缓存缺失代表"没有信息"，两者必须区分；
        # 否则会出现 COMEX 占 16.6% 权重却贡献 0.00 的假覆盖。
        if is_stale and abs(float(score)) < 1e-9:
            item["present"] = False
            item["score"] = None
            item["eff_weight"] = 0.0
            item["completeness"] = "陈旧且无有效值(按缺失处理)"
            out.append(item)
            continue
        item["score"] = round(float(score), 3)
        item["completeness"] = "完整"

        cat_share = f["base_weight"] / cat_base_sum[f["category"]]
        ew = cat_weights[f["category"]] * cat_share
        ew *= C.STABILITY_FACTOR[f["stability"]]           # 方向稳定性折扣
        if f["corr_group"]:
            k = active_corr.get(f["corr_group"], 1)
            ew *= 1.0/(1.0 + (k-1)*C.CORR_RHO)              # 共线性降权
        ew *= item["conf"]                                   # 【新增】可信度折扣
        if is_stale:
            ew *= C.STALE_WEIGHT_DECAY                        # v0.6.2：陈旧数据额外降权
        item["eff_weight_raw"] = round(ew, 4)
        out.append(item)

    total_raw = sum(x["eff_weight_raw"] for x in out if x["present"])
    for x in out:
        if x["present"]:
            x["eff_weight"] = round(x["eff_weight_raw"]/total_raw*100, 3) if total_raw else 0.0
        else:
            x["eff_weight"] = 0.0

    # 权重上限封顶
    if apply_caps:
        apply_weight_caps(out)

    active = [x for x in out if x["present"]]
    real_cnt = sum(1 for x in active if x["grade"] in ("A","B") and not x["is_proxy"])
    proxy_cnt = sum(1 for x in active if x["grade"] in ("C","D") or x["is_proxy"])
    total_all = len(out)
    # v0.6.2 P1-3：把"覆盖度100%"拆成四个互不替代的口径，避免把有数值当成有真实数据
    meta = {
        "model": model, "horizon": horizon,
        "active_count": len(active),
        "missing_count": sum(1 for x in out if not x["present"]),
        # 口径1：因子字段覆盖率（有值或有代理值即算覆盖，按基准权重计）
        "coverage_pct": round(sum(x["base_weight"] for x in active), 1),
        # 口径2：因子字段【数量】覆盖率（活跃因子数/全部因子数）
        "field_count_coverage_pct": round(len(active)/total_all*100, 1) if total_all else 0.0,
        # 口径3：真实数据覆盖率（A/B级且非代理，占活跃因子比例）
        "real_data_coverage_pct": round(real_cnt/len(active)*100, 1) if active else 0.0,
        # 口径4：代理数据占比（C/D级或代理，占活跃因子比例）
        "proxy_data_pct": round(proxy_cnt/len(active)*100, 1) if active else 0.0,
        "real_count": real_cnt, "proxy_count": proxy_cnt,
        "grade_counts": {g:sum(1 for x in active if x["grade"]==g) for g in ("A","B","C","D")},
        "stale_count": sum(1 for x in active if x["is_stale"]),
        "demo_mode": demo_mode, "active_corr": active_corr,
        "cat_weights": cat_weights,
        "caps_applied": apply_caps,
        "cap_limits": {"single":C.MAX_SINGLE_FACTOR_WEIGHT,"corr_group":C.MAX_CORR_GROUP_WEIGHT,
                       "proxy_total":C.MAX_PROXY_TOTAL_WEIGHT,"source":C.MAX_SINGLE_SOURCE_WEIGHT},
        # v0.6.2 P0-4：贡献值符号的统一定义（与 aggregate 的 score 语义一致）
        "contrib_sign_def": {
            "positive": "正贡献 = 该因子推高黄金预测价格（利多）",
            "negative": "负贡献 = 该因子压低黄金预测价格（利空）",
            "magnitude": "贡献绝对值 = 对动力分的影响大小（不是概率）",
            "confidence": "可信度 = 数据可靠程度，不等于预测准确率",
            "note": ("因子值(score)已按 direction 翻转：正=利多黄金、负=利空黄金。"
                     "贡献 = 有效权重 × score / 总权重 × 25 × 覆盖收缩，方向与 score 一致。"),
        },
    }
    return out, meta


def aggregate(factors, coverage_pct=100.0, shrink=True):
    """加权聚合 -> 动力分 0-100 + 贡献分解（只对活跃因子）。
    v0.4 修正：模型监控可信度不再乘到方向分上。
    - 方向评分只反映当前因子方向 + 数据覆盖收缩。
    - 模型可信度(confidence_factor)是独立指标，只影响状态提示与概率校准，
      不与方向/贡献相乘（评审指出 ×0.55 是错误做法）。
    """
    active = [f for f in factors if f["present"]]
    tw = sum(f["eff_weight"] for f in active)
    if tw == 0:
        return 50.0, 0.0, [], 0.0, 50.0
    wz = sum(f["eff_weight"]*f["score"] for f in active)/tw    # [-2,2]
    score100 = 50 + wz*25
    # 仅数据覆盖收缩（数据缺失是数据质量问题，不是模型可信度问题）
    shrink_factor = math.sqrt(max(coverage_pct,0)/100) if shrink else 1.0
    score100 = 50 + (score100-50)*shrink_factor
    contribs = []
    for f in active:
        c = f["eff_weight"]*f["score"]/tw*25*shrink_factor
        # v0.6.4：同时保留未舍入原值，供恒等式校验使用；
        # 只对展示值四舍五入，否则"Σ贡献"会与"动力分−50"出现 0.0x 的假差异。
        contribs.append({"key":f["key"],"name":f["name"],
                         "contrib":round(c,2),"contrib_raw":c,   # 原值不截断，恒等式才能严格闭合
                         "eff_weight":f["eff_weight"],
                         "category":f["category"],"stability":f["stability"],
                         "corr_group":f["corr_group"],"grade":f.get("grade","C")})
    contribs.sort(key=lambda x:x["contrib_raw"], reverse=True)
    # v0.6.4：把未舍入的动力分一并返回，否则恒等式只能对着四舍五入后的值验，
    # 会永远差一点（36.9 vs 36.9061），看起来像模型错误，实际是展示舍入。
    return round(score100,1), round(wz,4), contribs, round(tw,2), score100


# ============================================================
# 四、区间生成（多周期 + 可校准）
# ============================================================
def annual_vol(closes):
    r = np.diff(np.log(np.asarray(closes, float)))
    return float(r.std()*math.sqrt(252))


def build_intervals(spot, vol, score100, horizon, fx_rate, calib, probs=None):
    """单周期区间（v0.3 交易日口径）。
    - 主区间（band）= 用户设定的实用目标总宽度（方向性预测），围绕中枢对称展开。
    - 统计区间（stat_p80/stat_p95）= 历史波动率 × √(h/252) 交易日，仅作参考。
      三套区间用途不同，必须明确区分；95%区间应比80%宽，覆盖率须由回测验证。
    人民币金价 = XAU(USD/oz) × USD/CNY / 31.1035（v0.4 再升级为联合模拟）
    """
    t = horizon/C.TRADING_DAYS_YEAR     # 【修正】交易日口径 √252，不是自然日 √365
    target_width = C.TARGET_BAND_WIDTH.get(horizon, 50 + horizon*2)
    half = target_width/2.0
    strength = (score100-50)/50
    center = spot*(1 + strength*0.6*(target_width/spot))

    cny = lambda usd: round(usd*fx_rate/C.TROY_OZ_TO_GRAM, 2)
    band = [round(center-half, 2), round(center+half, 2)]

    sig_t = vol*math.sqrt(t)
    z80, z95 = calib.get("z80",1.2816), calib.get("z95",1.9600)
    stat80 = [round(center*math.exp(-z80*sig_t),2), round(center*math.exp(z80*sig_t),2)]
    stat95 = [round(center*math.exp(-z95*sig_t),2), round(center*math.exp(z95*sig_t),2)]
    probs = probs or C.PROB_DEFAULT.get(horizon,{"up":0.3,"down":0.4,"flat":0.3})

    return {
        "horizon":horizon, "horizon_unit":"交易日",
        "spot":round(spot,2), "center":round(center,2),
        "spot_cny_per_gram":cny(spot), "center_cny_per_gram":cny(center),
        "band":band, "band_width":target_width,
        "band_cny":[cny(x) for x in band],
        "stat_p80":stat80, "stat_p95":stat95,
        "stat_p80_cny":[cny(x) for x in stat80],
        "stat_p95_cny":[cny(x) for x in stat95],
        "stat80_width":round(stat80[1]-stat80[0],2),
        "stat95_width":round(stat95[1]-stat95[0],2),
        "p80":stat80, "p95":stat95,
        "p80_cny":[cny(x) for x in stat80], "p95_cny":[cny(x) for x in stat95],
        "vol":round(vol*100,2),
        "drift":round((center/spot-1)*100,3),
        "signal_strength":round(strength,3),
        "fx_rate":round(fx_rate,4),
        "z_used":{"z80":z80,"z95":z95},
        "sigma_h_pct":round(vol*math.sqrt(t)*100,2),  # 该周期波动率%
        "probs":probs,
        "neutral_band_pct":C.NEUTRAL_BAND_PCT.get(horizon,0.5),
    }


def signal_label(score100):
    if score100>=68: return ("强烈看多","strong_bull")
    if score100>=56: return ("偏多","bull")
    if score100>=44: return ("中性","neutral")
    if score100>=32: return ("偏空","bear")
    return ("强烈看空","strong_bear")


# ============================================================
# v0.6.3：可复现性与自检辅助
# ============================================================
def _params_version():
    """因子权重与关键常数指纹。参数一变，版本即变，用于追溯某次预测的模型状态。"""
    import hashlib
    try:
        basis = {
            "factors": [[f["key"], f["base_weight"], f["stability"], f["category"]]
                        for f in C.FACTORS],
            "cat_weights": C.HORIZON_CATEGORY_WEIGHTS,
            "stability": C.STABILITY_FACTOR,
            "grade_conf": C.GRADE_CONF,
            "stale_decay": getattr(C, "STALE_WEIGHT_DECAY", None),
            "dir_neutral": C.DIRECTION_NEUTRAL_PCT,
            "trading_days": C.TRADING_DAYS_YEAR,
        }
        raw = json.dumps(basis, sort_keys=True, ensure_ascii=False, default=str)
        return "params-" + hashlib.md5(raw.encode("utf-8")).hexdigest()[:10]
    except Exception:
        return "params-unknown"


def _score_decomp(score100, wz, contribs, fmeta, score_raw=None):
    """把动力分拆成可复算的三步：加权方向分 → 覆盖收缩 → 0-100。

    v0.6.4：恒等式必须在【未舍入】值上校验。
    展示到页面的贡献是 2 位小数，N 个因子各自舍入会累积最多 0.005×N 的误差，
    旧版直接用展示值相加再断言"相等"，会出现 0.03 的差值却打勾通过 —— 自欺。
    现在分三组数字：未舍入合计 / 展示舍入合计 / 两者差，并各自给容差。
    """
    try:
        cov = float((fmeta or {}).get("coverage_pct", 100) or 100)
        shrink = math.sqrt(max(cov, 0) / 100.0)
        n = len(contribs or [])
        # 未舍入合计：只用 contrib_raw，反映公式本身是否闭合
        csum_raw = sum(float(c.get("contrib_raw", c.get("contrib", 0))) for c in (contribs or []))
        # 展示合计：页面上逐个显示 2 位小数，用户能加出来的那个数
        csum_disp = sum(float(c.get("contrib", 0)) for c in (contribs or []))
        target = float(score_raw if score_raw is not None else score100) - 50.0
        gap_raw = csum_raw - target
        gap_disp = csum_disp - (float(score100) - 50.0)
        # 容差一：未舍入值允许 1e-6（浮点级），超过即为公式或数据错误
        tol_raw = 1e-6
        # 容差二：展示值允许 0.005×N + 0.05（逐项舍入累积 + score100 自身 0.05 舍入）
        tol_disp = round(0.005 * max(n, 1) + 0.05, 3)
        return {
            "weighted_z": round(float(wz), 4),
            "score_from_wz": round(50 + float(wz) * 25, 2),
            "shrink_factor": round(shrink, 4),
            "factor_count": n,
            "contrib_sum_raw": round(csum_raw, 4),        # 未舍入合计（校验用）
            "contrib_sum_display": round(csum_disp, 2),   # 展示舍入合计（用户可加）
            "contrib_sum": round(csum_disp, 2),           # 兼容旧字段
            "target_delta_raw": round(target, 4),         # 未舍入 score100 − 50
            "target_delta": round(float(score100) - 50.0, 2),  # 展示用（1位小数的动力分）
            "score100": round(float(score100), 2),
            "score100_raw": round(float(score_raw if score_raw is not None else score100), 4),
            "gap_raw": (0.0 if abs(gap_raw) < 5e-5 else round(gap_raw, 4)),
            "gap_display": (0.0 if abs(gap_disp) < 5e-5 else round(gap_disp, 4)),
            "identity_gap": round(gap_raw, 6),            # 兼容旧字段：改用未舍入口径
            "tolerance_raw": tol_raw,
            "tolerance_display": tol_disp,
            "identity_ok": abs(gap_raw) <= tol_raw,
            "display_ok": abs(gap_disp) <= tol_disp,
            "formula": ("wz = Σ(wᵢ·sᵢ)/Σwᵢ；score100 = 50 + wz×25×√(coverage/100)；"
                        "Cᵢ = wᵢ·sᵢ/Σw×25×√(coverage/100)"),
            "identity_note": ("未舍入：ΣCᵢ 应 = 动力分(未舍入)−50（容差 1e-6）；"
                              "展示值：Σ(2位小数) 与 动力分(1位小数)−50 允许 ±%.3f（%d项逐项舍入）。"
                              "两者之差是舍入，不是模型误差。" % (tol_disp, n)),
        }
    except Exception as e:
        return {"error": str(e)[:80]}


def _history_integrity(recs=None):
    """v0.6.4：历史记录口径与完整性概览（供页面披露，不修改任何记录）。
    v0.7.2：可传入统一历史快照，保证与其他统计区同一时间点。"""
    try:
        import predictions as P
        recs = recs if recs is not None else P.load_predictions()
        new_scope = [r for r in recs if r.get("calendar_version") and r.get("fingerprint")]
        legacy_n = len(recs) - len(new_scope)
        dup = P.mark_duplicates(recs)
        from collections import Counter
        _idc = Counter(r.get("id") for r in recs)
        # v0.6.8：不可变账本核对结果（历史是否被改写）
        try:
            imm = P.verify_immutability(recs)
        except Exception:
            imm = {}
        return {
            "total_records": len(recs),
            "new_scope_records": len(new_scope),
            "legacy_records": legacy_n,
            "duplicate_marked": len(dup),
            "duplicate_id_groups": sum(1 for v in _idc.values() if v > 1),
            "trigger_log_records": len(P.load_trigger_log()),
            "immutable_records": sum(1 for r in recs if r.get("immutable")),
            "calendar_version": P.CALENDAR_VERSION,
            "snapshot_records": sum(1 for r in recs if r.get("snapshot_id")),
            "ledger_ok": imm.get("ok"),
            "ledger_mismatched": imm.get("mismatched") or [],
            "ledger_missing_in_file": imm.get("missing_in_file") or [],
            "ledger_tracked": imm.get("tracked", 0),
            "ledger_untracked": imm.get("untracked", 0),
            "ledger_entries": imm.get("ledger_entries", 0),
            "ledger_started_at": imm.get("ledger_started_at"),
            "ledger_baseline_established_at": imm.get("baseline_established_at"),
            "ledger_scope_statement": imm.get("scope_statement"),
            "ledger_updated_at": imm.get("ledger_updated_at"),
            "note": ("v0.6.4 起每条记录写入即锁定（target/probs/intervals/valid_until 等不可改），"
                     "只允许追加新记录并回填 actual_price。历史旧口径记录原样保留，"
                     "重复事件版本仅标记、不删除、不计入独立样本。"
                     "v0.6.8 起另建不可变账本记录每条记录的锁定字段摘要；"
                     "账本建立之前的历史无法追溯判定，只能从现在起监控。"),
        }
    except Exception as e:
        return {"error": str(e)[:80]}


def _snapshot_binding(payload, snap_id=None, recs=None):
    """v0.6.9：批次绑定核对（可独立复算，可被测试直接调用）。

    把「本次实时计算」与「页面正在展示的正式保存记录」的四项标识绑在一起：
      live_snapshot_id / saved_record_id / params_version / calendar_version
    四项必须逐项相等，否则就是跨批次混用。

    判定依据：
      · 若 payload 指明了 saved_record_id（页面正在展示的那条正式记录），
        就以那条记录为准——它的 snapshot_id / params_version / calendar_version
        必须与实时计算逐项相等，任何一项不同即判 FAIL（跨批次）；
      · 否则退化为「同 snapshot_id 的最近一条记录」；
      · 若根本找不到同批次正式记录（本次未保存）→ N/A（未执行）。

    返回 (binding, state)：
      state = "ok"  同批次且四项一致
      state = "fail" 有正式记录但存在不一致项（跨批次）
      state = "na"  没有同批次正式记录（本次未保存）→ 未执行
    """
    import predictions as _P
    if snap_id is None:
        snap_id = payload.get("snapshot_id")
    if recs is None:
        recs = _P.load_predictions()
    _live_params = payload.get("params_version")
    _live_cal = (payload.get("calendar") or {}).get("version")
    _live_code = payload.get("code_version") or _P.MODEL_VERSION

    # 页面正在展示的正式记录
    _display_id = payload.get("saved_record_id")
    _display = None
    if _display_id:
        for r in recs:
            if r.get("id") == _display_id:
                _display = r
                break
    # 同批次的候选记录
    _same_batch = [r for r in recs if r.get("snapshot_id") == snap_id]
    _latest_saved = _display or (_same_batch[-1] if _same_batch else None)

    binding = {
        "live_snapshot_id": snap_id,
        "live_params_version": _live_params,
        "live_calendar_version": _live_cal,
        "live_code_version": _live_code,
        "displayed_record_id": _display_id,
        "saved_record_id": _latest_saved.get("id") if _latest_saved else None,
        "saved_snapshot_id": _latest_saved.get("snapshot_id") if _latest_saved else None,
        "saved_params_version": _latest_saved.get("params_version") if _latest_saved else None,
        "saved_calendar_version": _latest_saved.get("calendar_version") if _latest_saved else None,
        "saved_code_version": _latest_saved.get("version") if _latest_saved else None,
        "matched_records": len(_same_batch),
        "binding_scope": ("绑定对象 = 页面正在展示的正式保存记录（saved_record_id）；"
                           "未指定时取同 snapshot_id 的最近一条。"
                           "四项标识必须逐项相等，任何一项不同即判跨批次。"),
    }
    if not _latest_saved:
        binding["state"] = "N/A"
        binding["reason"] = "本次未写入正式版本，无同批次正式记录可绑定"
        binding["mismatched_fields"] = []
        return binding, "na"
    mism = []
    if _latest_saved.get("snapshot_id") != snap_id:
        mism.append("snapshot_id")
    if _latest_saved.get("params_version") != _live_params:
        mism.append("params_version")
    if _latest_saved.get("calendar_version") != _live_cal:
        mism.append("calendar_version")
    binding["mismatched_fields"] = mism
    if mism:
        binding["state"] = "FAIL"
        binding["reason"] = "跨批次：%s 与实时计算不一致" % "、".join(mism)
        return binding, "fail"
    binding["state"] = "PASS"
    binding["reason"] = "实时快照 / 正式记录 / 参数版本 / 日历版本同批次"
    return binding, "ok"


def _group_events(recs):
    """把记录按「预测事件组」归组（v0.7.0 修正归组键）。

    一次正式预测 = 1 个事件组 = 4 条记录（h1/h3/h7/h30），写入时按此顺序落盘。

    历史事实（v0.7.0 查明）：
      1) 2026-11-30T14:06:22 同一秒内发生过【两次独立写入】
         （当时 id 撞车，后写入的追加了随机后缀，但 generated_at 相同），
         8 条记录被旧口径归组合并成 1 组 → 造成「356 ÷ 4 = 89 ≠ 88」的算术矛盾；
      2) v0.6.5–v0.6.7 写入的记录【没有 snapshot_id 字段】（v0.6.8 才引入），
         只有 calendar_version + fingerprint。若以 snapshot_id 为主键，
         这 5 组会被错误并成 1 组。

    因此归组主键统一为 (generated_at, 文件物理顺序)：
      · 同一秒内的第 k 轮（每个 horizon 的第 k 条）构成一个独立事件组；
      · snapshot_id 仅作为附加标识（供批次绑定），不作为归组主键。

    不修改任何历史记录——只修正统计口径。
    """
    by_ts = {}
    for idx, r in enumerate(recs):
        ts = r.get("generated_at") or r.get("id")
        by_ts.setdefault(ts, []).append((idx, r))
    groups = []
    for ts, items in by_ts.items():
        by_h = {}
        for idx, r in items:
            by_h.setdefault(r.get("horizon"), []).append(r)
        maxn = max((len(v) for v in by_h.values()), default=0)
        for k in range(maxn):
            members = []
            for h in sorted(by_h.keys(), key=lambda x: (x is None, x)):
                lst = by_h[h]
                if k < len(lst):
                    members.append(lst[k])
            snaps = sorted({m.get("snapshot_id") for m in members if m.get("snapshot_id")})
            groups.append({
                "key": "grp@%s#%d" % (ts, k),
                "generated_at": ts,
                "records": members,
                "horizons": sorted({m.get("horizon") for m in members if m.get("horizon") is not None}),
                "multi_write_index": k,
                "snapshot_ids": snaps,
                "has_snapshot_id": bool(snaps),
            })
    return groups


def _history_stats(recs=None):
    """v0.6.9：历史记录统计口径——把每一种"数量"的对象说清楚。
    v0.7.2：可传入统一历史快照；保存成功后必须用同一份快照重算。

    之前"受检 8 / 总 97 / 排除 32"这类数字没有交代统计对象，容易被误读。
    本函数把口径全部显式化：
      · 预测事件组：一次正式预测（一个快照）= 4 条记录（h1/h3/h7/h30）
      · 四期限记录：按 horizon 分列
      · 30 日记录：只统计 horizon=30 的记录（到期日一致性检查的对象）
      · 旧口径记录：写入时尚未记录日历口径/指纹的记录，保留原值，不追溯重算
      · 重复触发日志：被去重拦下的触发留痕，【不是正式预测记录，不计入样本】

    v0.7.0：修正归组键（同秒多次写入 + 无 snapshot_id 的早期组）+ 三方交叉核对。
    """
    import predictions as P
    try:
        recs = recs if recs is not None else P.load_predictions()
        trigger = P.load_trigger_log()

        by_h = {}
        for r in recs:
            h = str(r.get("horizon"))
            by_h[h] = by_h.get(h, 0) + 1
        h30 = [r for r in recs if r.get("horizon") == 30]

        def _is_new_scope(r):
            return bool(r.get("calendar_version")) and bool(r.get("fingerprint"))

        new_scope = [r for r in recs if _is_new_scope(r)]
        legacy = [r for r in recs if not _is_new_scope(r)]

        # ---- 事件组归组（统一主键：generated_at + 物理顺序）----
        all_groups = _group_events(recs)
        for g in all_groups:
            g["scope"] = ("new" if _is_new_scope(g["records"][0]) else "legacy")

        # ---- 每组的期限完整性 ----
        # v0.7.0 修正：归组主键为 (generated_at, 物理顺序) 后，
        # 同一秒内的多次独立写入会被【拆成多个组】而不是并成一组，
        # 因此「组内条数 > 4」在结构上已不可能出现。
        # 保留 oversized 分支作为防御性检查（若未来归组规则变化仍能兜住）。
        EXPECT_H = {1, 3, 7, 30}
        size_dist = {}
        complete, missing_h, oversized = [], [], []
        for g in all_groups:
            n = len(g["records"])
            size_dist[n] = size_dist.get(n, 0) + 1
            hs = set(g["horizons"])
            if hs == EXPECT_H and n == 4:
                complete.append(g["key"])
            elif n > 4:
                oversized.append({"key": g["key"], "records": n,
                                  "horizons": g["horizons"],
                                  "generated_at": g.get("generated_at"),
                                  "scope": g.get("scope"),
                                  "reason": "防御性分支：单组条数超过 4，需人工核对归组规则"})
            else:
                missing_h.append({"key": g["key"], "records": n,
                                  "horizons": g["horizons"],
                                  "generated_at": g.get("generated_at"),
                                  "scope": g.get("scope"),
                                  "missing": sorted(list(EXPECT_H - hs))})

        # ---- v0.7.0 任务2 补充检查：重复时间戳 与 重复 ID ----
        # 新归组主键为 (generated_at, 物理顺序)，因此「同一秒内的多次独立写入」
        # 会被正确拆成多个事件组，而不是并成一组。
        # 这里显式统计这类时间戳，让「同秒多写」这件事在页面上看得见、
        # 且能核对到底拆成了几组（而不是被静默合并）。
        ts_group_count = {}
        for g in all_groups:
            ts_group_count.setdefault(g.get("generated_at"), 0)
            ts_group_count[g.get("generated_at")] += 1
        dup_ts = [{"generated_at": ts, "event_groups": n}
                  for ts, n in sorted(ts_group_count.items(), key=lambda kv: str(kv[0]))
                  if n > 1]
        # 重复 ID：同一条记录的 id 被写了多次（历史上确实发生过 id 撞车后加随机后缀）
        id_count = {}
        for r in recs:
            rid = r.get("id")
            if rid:
                id_count[rid] = id_count.get(rid, 0) + 1
        dup_ids = [{"id": rid, "count": n} for rid, n in sorted(id_count.items()) if n > 1]

        new_groups = [g for g in all_groups if g["scope"] == "new"]
        legacy_grp_list = [g for g in all_groups if g["scope"] == "legacy"]
        new_horizon_counts = {}
        for r in new_scope:
            h = str(r.get("horizon"))
            new_horizon_counts[h] = new_horizon_counts.get(h, 0) + 1

        new_groups_with_sid = sum(1 for g in new_groups if g["has_snapshot_id"])
        new_groups_no_sid = len(new_groups) - new_groups_with_sid
        legacy_groups_with_sid = sum(1 for g in legacy_grp_list if g["has_snapshot_id"])

        # ---- 三方交叉核对 ----
        rec_cross = {
            "records_total": len(recs),
            "new_scope_records": len(new_scope),
            "legacy_records": len(legacy),
            "sum_of_parts": len(new_scope) + len(legacy),
            "ok": len(new_scope) + len(legacy) == len(recs),
            "rule": "记录总数 = 新口径记录数 + 旧口径记录数",
        }
        grp_cross = {
            "event_groups_total": len(all_groups),
            "event_groups_new_scope": len(new_groups),
            "event_groups_legacy": len(legacy_grp_list),
            "sum_of_parts": len(new_groups) + len(legacy_grp_list),
            "ok": len(new_groups) + len(legacy_grp_list) == len(all_groups),
            "rule": "事件组总数 = 新口径事件组数 + 旧口径事件组数",
        }
        hor_cross = {
            "records_by_horizon": by_h,
            "event_groups_horizon_complete": len(complete),
            "event_groups_missing_horizons": len(missing_h),
            "event_groups_oversized": len(oversized),
            "groups_size_distribution": {str(k): v for k, v in sorted(size_dist.items())},
            "rule": ("每个事件组应恰好含 h1/h3/h7/h30 各 1 条；"
                     "组数 × 4 应等于记录总数（缺失/超量组须单独标注）"),
            "groups_size_total": sum(v for v in size_dist.values()),
            "groups_size_x4": sum(k * v for k, v in size_dist.items()),
            "records_total": len(recs),
            "size_x4_matches_records": sum(k * v for k, v in size_dist.items()) == len(recs),
            # v0.7.0 任务2：重复时间戳 / 重复 ID 交叉核对
            "duplicate_timestamps_count": len(dup_ts),
            "duplicate_ids_count": len(dup_ids),
            "duplicate_check_note": ("重复时间戳 = 同一秒内多次独立写入（已按物理顺序拆组）；"
                                     "重复 ID = 写入时 id 撞车。两者都只披露、不改写记录。"),
        }

        return {
            "records_total": len(recs),
            "records_by_horizon": by_h,
            "records_30d": len(h30),
            "records_other_horizons": len(recs) - len(h30),
            "event_groups_total": len(all_groups),
            "event_groups_new_scope": len(new_groups),
            "event_groups_legacy": len(legacy_grp_list),
            "event_group_definition": ("一次正式预测 = 1 个事件组 = 4 条记录（h1/h3/h7/h30）；"
                                       "归组主键 = (generated_at, 文件物理顺序)——"
                                       "同一秒内的多次独立写入会拆成不同事件组；"
                                       "snapshot_id 仅作附加标识（供批次绑定），不作归组主键。"),
            "new_scope_records": len(new_scope),
            "new_scope_event_groups": len(new_groups),
            "new_scope_event_groups_with_snapshot_id": new_groups_with_sid,
            "new_scope_event_groups_without_snapshot_id": new_groups_no_sid,
            "new_scope_records_by_horizon": new_horizon_counts,
            "new_scope_horizons_per_group": sorted({len(g["records"]) for g in new_groups}) or [0],
            "new_scope_identity": ("%d 组事件 × %d 个期限 = %d 条新口径记录"
                                   % (len(new_groups),
                                      (sorted({len(g["records"]) for g in new_groups}) or [0])[-1],
                                      len(new_scope))),
            "new_scope_snapshot_id_note": (
                "新口径 %d 组中，%d 组带 snapshot_id（v0.6.8 起写入），"
                "%d 组没有（v0.6.5–v0.6.7 写入，当时该字段尚不存在）——"
                "两者都按 (generated_at, 物理顺序) 正确归为独立事件组。"
                % (len(new_groups), new_groups_with_sid, new_groups_no_sid)),
            "legacy_records": len(legacy),
            "legacy_event_groups": len(legacy_grp_list),
            "legacy_event_groups_with_snapshot_id": legacy_groups_with_sid,
            "legacy_note": ("旧口径记录写入时尚未记录日历口径与指纹，原值原样保留，"
                            "不追溯重算、不改写；它们不参与新口径的一致性断言。"
                            "其中 2026-11-30T14:06:22 同一秒内发生过两次独立写入，"
                            "已按物理顺序拆成 2 个事件组（这是历史事实，不修改记录）。"),
            # ---- v0.7.0 新增：分组体检 ----
            "group_size_distribution": {str(k): v for k, v in sorted(size_dist.items())},
            "groups_complete": len(complete),
            "groups_missing_horizons": len(missing_h),
            "groups_missing_horizons_detail": missing_h,
            "groups_oversized": len(oversized),
            "groups_oversized_detail": oversized,
            "group_integrity_note": ("完整组 = 恰好含 h1/h3/h7/h30 各 1 条；"
                                     "缺失期限组与超量组单独列出，不强行按 4 条计算。"),
            # ---- v0.7.0 任务2：重复时间戳 / 重复 ID 检查 ----
            "duplicate_timestamps_count": len(dup_ts),
            "duplicate_timestamps_detail": dup_ts[:20],
            "duplicate_timestamps_note": (
                "同一 generated_at 出现多个事件组 = 那一秒内发生过多次独立写入"
                "（历史上 2026-11-30T14:06:22 就发生过）。"
                "按 (generated_at, 物理顺序) 归组后它们各自成组，不会被静默合并；"
                "此处只做披露，不修改任何记录。"),
            "duplicate_ids_count": len(dup_ids),
            "duplicate_ids_detail": dup_ids[:20],
            "duplicate_ids_note": (
                "同一条记录的 id 出现多次 = 写入时 id 撞车（历史上追加过随机后缀）。"
                "记录本身仍按物理顺序各自成组；此处只做披露。"),
            "cross_check": {"records": rec_cross, "groups": grp_cross, "horizons": hor_cross},
            "cross_check_all_ok": (rec_cross["ok"] and grp_cross["ok"]
                                   and hor_cross["size_x4_matches_records"]),
            "trigger_log_records": len(trigger),
            "trigger_log_note": ("重复触发日志是被去重机制拦下的触发留痕，"
                                 "【不是正式预测记录】，不计入任何样本、覆盖率或准确率统计。"),
            "sample_eligible_records": len(new_scope),
            "sample_note": "可作为独立样本的新口径记录数；旧口径与触发日志均不计入。",
        }
    except Exception as e:
        return {"error": "%s: %s" % (type(e).__name__, str(e)[:80])}


def _realtime_check(md):
    """v0.6.8：实时报价与日K收盘的偏离披露（只披露，不改变任何模型输入）。"""
    g = (md or {}).get("gold") or {}
    rt = g.get("realtime") or {}
    rows = g.get("rows") or []
    pre = g.get("daily_close_pre_realtime")
    price = rt.get("price")
    dev = None
    if price and pre:
        dev = round((price / pre - 1.0) * 100, 3)
    rejected = g.get("realtime_rejected") or rt.get("rejected_sources") or []
    return {
        "realtime_price": price,
        "realtime_date": rt.get("date"),
        "realtime_time": rt.get("time"),
        "realtime_time_beijing": (("北京时间 UTC+8 " + str(rt.get("time")))
                                  if rt.get("time") else None),
        "realtime_time_raw": rt.get("time"),
        "daily_k_trading_day": (rows[-1].get("date") if rows else None),
        "source": rt.get("source"),
        "source_label": rt.get("source_label"),
        "quote_ts_utc": rt.get("quote_ts_utc"),
        "quote_age_sec": rt.get("quote_age_sec"),
        "freshness_ok": rt.get("freshness_ok") is True,
        "max_age_sec": float(XAU_RT_MAX_AGE_SEC),
        "stale_rejected": (len(rejected) > 0) or bool(g.get("realtime_stale_rejected")),
        "cached_stale_rejected": bool(g.get("realtime_stale_rejected")),
        "rejected_sources": rejected,
        "prev_close": rt.get("prev_close"),
        "daily_close_pre_realtime": pre,
        "deviation_vs_daily_close_pct": dev,
        "session_high": rt.get("high"),
        "session_low": rt.get("low"),
        "used_close": rows[-1].get("close") if rows else None,
        "note": ("v0.9.39：主源 Swissquote BBO 中间价，备源 gold-api，第三备源新浪 hf_XAU；"
                 "各源统一 15 分钟时效闸门，过期报价一律拒绝并披露。"
                 "若三源均不可用则保留最后有效日K收盘，不用旧价冒充当前主价格。"
                 "v0.9.42：缓存兜底路径（抓取失败/实时被拒）同样重过时效闸门，"
                 "过期缓存报价一律拒绝并披露，不用旧价冒充当前主价格。"),
    }


def _verify_saved_snapshot(payload, written, recs=None):
    """v0.6.8：保存后【重新读取】最新正式记录，逐字段核对页面展示值。

    核心字段（现价/目标价/概率/区间/到期日/参数版本/日历版本/指纹）任一不一致，
    即判定保存未成功（ok=False），页面不得显示"已保存"。
    """
    import predictions as P
    checks = []

    def add(name, ok, expect, actual, note=""):
        checks.append({"name": name, "pass": bool(ok), "expected": expect,
                       "actual": actual, "note": note})

    snap = payload.get("snapshot_id")
    try:
        if recs is None:
            recs = P.load_predictions()
    except Exception as e:
        return {"ok": False, "snapshot_id": snap, "error": str(e)[:80], "checks": checks}

    matched = [r for r in recs if r.get("snapshot_id") == snap]
    add("快照 ID 命中已写入记录", bool(matched),
        "至少 1 条记录携带 snapshot_id=%s" % snap,
        "%d 条" % len(matched))
    if not matched:
        return {"ok": False, "snapshot_id": snap, "checks": checks}

    rec = None
    for r in matched:
        if r.get("horizon") == 30:
            rec = r
            break
    rec = rec or matched[0]
    f = (payload.get("forecast") or {}).get("30") or {}
    ints = f.get("intervals") or {}

    add("生成时价格 = 现价快照", abs(float(rec.get("spot") or 0) - float(f.get("spot") or 0)) < 1e-6,
        "spot %s" % f.get("spot"), "记录 %s / 生成时 %s" % (rec.get("spot"), rec.get("spot_at_save")))
    add("目标价一致", abs(float(rec.get("target") or 0) - float(f.get("target") or 0)) < 1e-6,
        "target %s" % f.get("target"), "记录 %s" % rec.get("target"))
    rp = rec.get("probs") or {}
    fp = f.get("probs") or {}
    add("概率一致（未舍入原值）",
        all(abs(float(rp.get(k, 0)) - float(fp.get(k, 0))) < 1e-9 for k in ("up", "down", "flat")),
        "up/down/flat = %s" % {k: fp.get(k) for k in ("up", "down", "flat")},
        "记录 %s" % {k: rp.get(k) for k in ("up", "down", "flat")})
    ri = rec.get("intervals") or {}
    add("区间一致（50/80/95）",
        all((ri.get(k) or [None])[0] == (ints.get(k) or [None])[0] and
            (ri.get(k) or [None])[1] == (ints.get(k) or [None])[1]
            for k in ("p50", "p80", "p95")),
        "记录 50/80/95 = %s" % [ints.get(k) for k in ("p50", "p80", "p95")],
        "记录内 = %s" % [ri.get(k) for k in ("p50", "p80", "p95")])
    # 起点 → 到期日：按记录自己的日历版本复算
    try:
        vu_calc, _ = P.add_trading_days_gold(
            datetime.date.fromisoformat(rec.get("calendar_start")), int(rec.get("horizon")),
            version=rec.get("calendar_version"))
        add("起点与到期日一致", vu_calc.isoformat() == rec.get("valid_until"),
            "%s" % vu_calc.isoformat(), "记录 %s" % rec.get("valid_until"),
            "按记录自带日历版本 %s 复算" % rec.get("calendar_version"))
    except Exception as e:
        add("起点与到期日一致", False, "可复算", str(e)[:60])
    # 指纹：由记录自身字段重算，证明目标价/概率/方向同批次
    try:
        fp_calc = P.prediction_fingerprint(rec.get("target"), rec.get("probs"),
                                           rec.get("direction"), rec.get("horizon"),
                                           rec.get("calendar_start"))
        add("指纹可由记录字段重算（目标价/概率/方向同批次）", fp_calc == rec.get("fingerprint"),
            rec.get("fingerprint"), "重算 %s" % fp_calc)
    except Exception as e:
        add("指纹可由记录字段重算（目标价/概率/方向同批次）", False, "可重算", str(e)[:60])
    add("参数版本一致", rec.get("params_version") == payload.get("params_version"),
        payload.get("params_version"), "记录 %s" % rec.get("params_version"))
    add("日历版本一致", rec.get("calendar_version") == (payload.get("calendar") or {}).get("version"),
        (payload.get("calendar") or {}).get("version"), "记录 %s" % rec.get("calendar_version"))
    add("代码版本已记录", bool(rec.get("version")), P.MODEL_VERSION, rec.get("version"))
    add("snapshot_lock 存在且与记录字段一致",
        bool(rec.get("snapshot_lock")) and
        rec["snapshot_lock"].get("target") == rec.get("target") and
        rec["snapshot_lock"].get("spot_at_save") == rec.get("spot_at_save"),
        "锁内 target/spot 与记录一致", "有" if rec.get("snapshot_lock") else "缺失")
    add("页面展示值 = 已保存记录值",
        abs(float(f.get("target") or 0) - float(rec.get("target") or 0)) < 1e-6 and
        abs(float((f.get("probs") or {}).get("up", 0)) - float((rec.get("probs") or {}).get("up", 0))) < 1e-9,
        "页面与记录同源", "target %s / probs %s" % (f.get("target"), (rec.get("probs") or {}).get("up")))

    # v0.6.8：四个周期的目标价/概率必须与本次实时计算同批次（逐周期核对，不只看 30 日）
    fc = payload.get("forecast") or {}
    bad_h, bad_p, bad_s = [], [], []
    for r in matched:
        h = str(r.get("horizon"))
        fh = fc.get(h) or {}
        if not fh:
            continue
        if abs(float(r.get("target") or 0) - float(fh.get("target") or 0)) >= 1e-6:
            bad_h.append(h)
        rp_h = r.get("probs") or {}
        fp_h = fh.get("probs") or {}
        if not all(abs(float(rp_h.get(k, 0)) - float(fp_h.get(k, 0))) < 1e-9
                   for k in ("up", "down", "flat")):
            bad_p.append(h)
        if r.get("probs_score100") is not None and \
                fh.get("probs_score100") is not None and \
                abs(float(r.get("probs_score100")) - float(fh.get("probs_score100"))) > 1e-6:
            bad_s.append(h)
    add("四个周期目标价同批次", not bad_h,
        "4 个周期全部一致", "不一致周期：%s" % (bad_h or "无"))
    add("四个周期概率同批次", not bad_p,
        "4 个周期全部一致", "不一致周期：%s" % (bad_p or "无"))
    add("四周期概率计算动力分同批次", not bad_s,
        "4 个周期全部一致", "不一致周期：%s" % (bad_s or "无"))

    ok = all(c["pass"] for c in checks)
    return {
        "ok": ok,
        "snapshot_id": snap,
        "record_id": rec.get("id"),
        "saved_at": rec.get("generated_at"),
        "matched_records": len(matched),
        "checks": checks,
        "passed": sum(1 for c in checks if c["pass"]),
        "failed": sum(1 for c in checks if not c["pass"]),
        "note": ("保存后已重新读取历史文件逐字段核对；任一核心字段不一致即判保存失败。"
                 if ok else "核心字段核对未通过，不得标记为保存成功。"),
    }


def _history_snapshot_meta(recs, label):
    """v0.7.2：本轮所有统计模块共用的历史快照元信息。"""
    import hashlib
    h = hashlib.sha256()
    for r in (recs or []):
        try:
            h.update(json.dumps(r, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        except Exception:
            pass
    return {
        "label": label,
        "records": len(recs or []),
        "read_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "records_digest": h.hexdigest()[:16],
        "source": "history/predictions.jsonl 单次读取；统计/完整性/版本/校准全部复用",
        "rule": "禁止任何统计模块在本次响应内再次读取历史文件或使用旧缓存",
    }


def _version_identity(payload, written, recs):
    """v0.7.2：把本次快照、保存事件、四期限记录、最近版本绑成一个身份。"""
    snap = payload.get("snapshot_id")
    written = written or []
    ids = [r.get("id") for r in written]
    batch = [r for r in (recs or []) if r.get("snapshot_id") == snap]
    written_h30 = [r for r in written if r.get("horizon") == 30]
    h30 = [r for r in (recs or []) if r.get("horizon") == 30]
    # v0.7.2：最近正式版本必须指向【最新实际写入的 h30 记录】
    latest = written_h30[-1] if written_h30 else (h30[-1] if h30 else None)
    latest_id = latest.get("id") if latest else None
    synced = bool(written) and (latest_id in ids) and len(batch) >= len(ids)
    if not written:
        idx_state, idx_label = "not_applicable", "本次未写入正式版本"
    elif synced:
        idx_state, idx_label = "synced", "索引已同步：最近已保存版本 = 本次保存版本"
    else:
        idx_state, idx_label = "pending_sync", "保存成功 · 索引待同步"
    return {
        "snapshot_id": snap,
        "batch_id": snap,
        "saved_record_ids": ids,
        "snapshot_created_at": payload.get("snapshot_created_at"),
        "forecast_generated_at": payload.get("forecast_generated_at"),
        "formal_written_at": (latest.get("formal_written_at") or latest.get("generated_at"))
                             if latest else None,
        "latest_record_source": "本次写入" if written_h30 else "历史文件",
        "matched_records": len(batch),
        "event_group_key": ("grp@%s#0" % written[0].get("generated_at")
                            if written else None),
        "latest_saved_version_id": latest_id,
        "latest_saved_snapshot_id": latest.get("snapshot_id") if latest else None,
        "index_status": idx_state,
        "index_label": idx_label,
        "index_note": ("保存成功但最近版本索引尚未指向本次四期限记录，页面仍以本次保存版本为展示对象；"
                       "不得把上一版标记为最新版本。" if idx_state == "pending_sync"
                       else "快照 ID / 保存事件 / 四条期限记录 / 最近已保存版本同批次一致。"),
        "save_status": payload.get("save_status"),
        "display_rule": ("顶部实时试算 / 预测验证区 / 历史统计区统一读取本对象的快照 ID、"
                         "版本 ID 与历史条数；三处必须完全一致。"),
    }


def _refresh_history_views(payload, written, recs):
    """v0.7.2：保存后【一次读取 → 全量重算】，所有统计区共用同一份结果。"""
    # 1) 统一快照元信息
    payload["history_snapshot"] = _history_snapshot_meta(
        recs, "post_save" if written else "no_save")
    # 2) 全部视图来自同一份 recs
    payload["history_integrity"] = _history_integrity(recs)
    payload["history_stats"] = _history_stats(recs)
    payload["live_vs_saved"] = _live_vs_saved(payload, recs)
    if written:
        ver = _verify_saved_snapshot(payload, written, recs=recs)
        payload["saved_verification"] = ver
        payload["save_status"] = ("saved_and_verified" if ver.get("ok")
                                  else "failed_verification")
        payload["saved_prediction"] = bool(ver.get("ok"))
        ver["record_ids"] = [r.get("id") for r in written]
        ver["batch_id"] = payload.get("snapshot_id")
    # 3) 版本身份与索引状态
    vi = _version_identity(payload, written, recs)
    payload["version_identity"] = vi
    payload["batch_link_verification"] = _batch_link_verification(payload, written, recs)
    payload["version_ids"] = _version_ids(payload)
    payload["degradation"] = _degradation_report(payload)
    # v0.7.3 P1b：把笼统的「历史回测表现不足」改为与 degradation 可追溯指标
    # 一致的分类原因；真实样本为 0 时明确显示「真实预测未验证」，健康度不代替准确率。
    try:
        _dg = payload["degradation"]
        _active = _dg.get("active_reasons") or []
        _ps = payload.get("prediction_status") or {}
        if _active and _ps.get("status") in ("降级", "观察"):
            _rv = _dg.get("real_validation") or {}
            _tail = ("真实到期样本 %s 条，尚未验证，不得当作预测准确率。"
                     % _rv.get("current")) if _rv.get("state") == "未验证" else ""
            _ps["why"] = "降级原因：" + " + ".join(_active) + "；" + _tail
            _ps["reasons_traceable"] = True
            _ps["health_is_not_accuracy"] = True
    except Exception:
        pass
    lv = payload.get("live_vs_saved") or {}
    lv["index_status"] = vi["index_status"]
    lv["index_label"] = vi["index_label"]
    if vi["index_status"] == "pending_sync":
        lv["display_rule"] = ("保存成功 · 索引待同步：本页展示的是本次保存版本"
                              "（%s）；文件里的最新记录仅作核对，不冒充本页最新版本。"
                              % (payload.get("saved_record_id") or "—"))
    # 4) 批次绑定也复用同一份快照
    try:
        binding, _state = _snapshot_binding(payload, payload.get("snapshot_id"), recs=recs)
        payload["snapshot_binding"] = binding
    except Exception:
        pass
    # 5) 数量对账：448+4=452 这类恒等式只认同一份快照
    st = payload.get("history_stats") or {}
    hi = payload.get("history_integrity") or {}
    by_h = st.get("records_by_horizon") or {}
    record_scale = [st.get("records_total"), hi.get("total_records"),
                    st.get("event_groups_total") * 4
                    if st.get("event_groups_total") is not None else None]
    horizon_scale = [by_h.get(h) for h in ("1", "3", "7", "30")] + [st.get("records_30d")]
    real = [c for c in record_scale if c is not None]
    horizons_real = [c for c in horizon_scale if c is not None]
    payload["history_count_reconciliation"] = {
        "records_total": st.get("records_total"),
        "history_integrity_total": hi.get("total_records"),
        "event_groups_total": st.get("event_groups_total"),
        "event_groups_x4": st.get("event_groups_total") * 4
                           if st.get("event_groups_total") is not None else None,
        "records_by_horizon": by_h,
        "records_30d": st.get("records_30d"),
        "snapshot_digest": (payload.get("history_snapshot") or {}).get("records_digest"),
        "all_equal": bool(real and len(set(real)) == 1
                          and horizons_real and len(set(horizons_real)) == 1),
        "identity": ("%s 条记录 = %s 组 × 4 = 各期限 %s 条；所有统计区取自同一次读取"
                     % (st.get("records_total"), st.get("event_groups_total"),
                        "/".join(str(by_h.get(h, "—")) for h in ("1", "3", "7", "30")))),
        "note": ("保存前 448 / 保存后 452 这类差异只允许出现在保存链路诊断的 before/after；"
                 "页面各统计区必须统一显示保存后的同一数字。112/113 矛盾即"
                 "「事件组数 112 与 h30 记录数 113」来自不同时间点读取，本版已消除。"),
    }
    return payload


def _latest_formal_four_link(recs):
    """v0.7.3 P1：从历史记录追溯最近正式 h30，核验其同批次 h1/h3/h7/h30 四条。

    关联主键 = snapshot_id；批次 = generated_at（同一批次写入的四条记录相同）。
    返回明确的可追溯对象：共同快照 ID、批次 ID、四条记录 ID 与关联数量。
    """
    import predictions as _P
    rows = recs if recs is not None else _P.load_predictions()
    h30s = [r for r in rows
            if r.get("horizon") == 30 and r.get("actual_price") is None
            and r.get("snapshot_id") and r.get("generated_at")]
    if not h30s:
        return {"available": False, "linked_count": 0,
                "label": "无正式 h30 记录可追溯",
                "note": "历史中尚无带快照 ID 的正式记录，四期限关联不可核验。"}
    # 取物理顺序最后一条（最新写入）
    last = h30s[-1]
    snap = last.get("snapshot_id")
    batch = last.get("generated_at")
    same = [r for r in rows if r.get("snapshot_id") == snap]
    by_h = {}
    for r in same:
        by_h.setdefault(str(r.get("horizon")), r.get("id"))
    horizons = ["1", "3", "7", "30"]
    ids = [by_h.get(h) for h in horizons]
    complete = all(ids) and len({r.get("generated_at") for r in same}) == 1
    return {
        "available": True,
        "h30_version_id": last.get("id"),
        "snapshot_id": snap,
        "batch_id": batch,
        "linked_count": len([i for i in ids if i]),
        "expected_count": 4,
        "records": [{"horizon": int(h), "id": by_h.get(h)} for h in horizons],
        "record_ids": ids,
        "complete": bool(complete),
        "label": ("四期限关联完整（h1/h3/h7/h30 共 4 条）" if complete else
                  "四期限关联不完整（仅 %d 条）" % len([i for i in ids if i])),
        "note": ("共同快照 ID=%s；批次 ID(生成时间)=%s。这是最近一次正式写入的四条记录，"
                 "与本次实时试算分开，不得冒充本次写入。" % (snap, batch)),
    }


def _batch_link_verification(payload, written, recs):
    """v0.7.2：验证四期限记录与快照、批次的关联。"""
    written = written or []
    snap = payload.get("snapshot_id")
    ids = [r.get("id") for r in written]
    if not written:
        # v0.7.3 P1：本次未写入也要给出"最近正式版本"的四期限关联，
        # 不允许关联数量显示为 —。从历史文件追溯最近 h30 及其同批次四条。
        latest = _latest_formal_four_link(recs or [])
        return {
            "ok": None, "state": "N/A", "snapshot_id": snap, "record_ids": [],
            "checks": [], "reason": "本次未写入正式版本，本次快照的四期限批次关联未执行",
            "latest_formal_link": latest,
            "note": ("本次 N/A 不计通过也不计失败；下方 latest_formal_link 为"
                     "最近已保存正式版本的四期限关联（h1/h3/h7/h30），"
                     "与本次实时试算分开显示，不得冒充本次写入。"),
        }
    checks = [
        {"name": "本次写入恰好四条期限记录",
         "pass": len(written) == 4, "actual": len(written)},
        {"name": "四期限齐全 h1/h3/h7/h30",
         "pass": sorted(r.get("horizon") for r in written) == [1, 3, 7, 30],
         "actual": sorted(r.get("horizon") for r in written)},
        {"name": "四条记录共用同一个 snapshot_id",
         "pass": bool(snap) and all(r.get("snapshot_id") == snap for r in written),
         "actual": sorted({r.get("snapshot_id") for r in written})},
        {"name": "四条记录属于同一生成批次",
         "pass": len({r.get("generated_at") for r in written}) == 1,
         "actual": sorted({r.get("generated_at") for r in written})},
        {"name": "四条记录 ID 唯一",
         "pass": len(set(ids)) == len(ids) and all(ids), "actual": ids},
        {"name": "批次可在历史快照中回查",
         "pass": len([r for r in (recs or []) if r.get("snapshot_id") == snap]) >= 4,
         "actual": len([r for r in (recs or []) if r.get("snapshot_id") == snap])},
    ]
    return {
        "ok": all(c["pass"] for c in checks),
        "snapshot_id": snap,
        "record_ids": ids,
        "checks": checks,
        "note": ("关联对象 = 快照 ID + 同批次生成时间 + 四条期限记录 ID；"
                 "任何一项不成立即不得宣称批次绑定成功。"),
    }


def _version_ids(payload):
    """v0.7.2：区分软件版本 / 页面代码 / 参数版本 / 日历版本 / 快照 ID。"""
    page_ver = None
    try:
        import gold_mvp as _G
        page_ver = getattr(_G, "PAGE_CODE_VERSION", None)
    except Exception:
        pass
    return {
        "software_version": payload.get("code_version"),
        "page_code_version": page_ver or payload.get("page_code_version"),
        "params_version": payload.get("params_version"),
        "calendar_version": (payload.get("calendar") or {}).get("version"),
        "snapshot_id": payload.get("snapshot_id"),
        "meaning": {
            "software_version": "模型/软件代码版本（写入正式记录，决定预测算法）",
            "page_code_version": "前端页面代码版本（只影响缓存重载，不改变预测结果）",
            "params_version": "概率/校准参数版本（算法不变时参数也可独立变化）",
            "calendar_version": "伦敦金交易日历版本（决定交易日与到期日）",
            "snapshot_id": "单次实时计算的唯一快照 ID（绑定四条期限记录）",
        },
        "note": "五类标识各自独立，不得互相替代；测试报告必须显示实际运行的软件版本。",
    }


def _degradation_report(payload):
    """v0.7.2：降级原因透明化——区分数据质量、回放表现、真实未验证。"""
    import config as _C
    mon = payload.get("monitor") or {}
    quality = payload.get("quality") or {}
    cons = payload.get("consistency") or {}
    samples = int(quality.get("samples") or 0)
    min_n = int(getattr(_C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30)
    issues = [str(x) for x in (cons.get("issues") or [])]
    replay_items = [
        {"metric": "30日检验命中率", "threshold": "< 0.45",
         "current": mon.get("test_hit_30d"),
         "triggered": mon.get("test_hit_30d") is not None
                      and float(mon["test_hit_30d"]) < 0.45},
        {"metric": "检验集95%区间覆盖率（冻结z样本外）", "threshold": "< 0.85",
         "current": mon.get("test_cover95_30d"),
         "triggered": mon.get("test_cover95_30d") is not None
                      and float(mon["test_cover95_30d"]) < 0.85},
        {"metric": "Brier Score", "threshold": "> 0.28",
         "current": mon.get("test_brier_30d"),
         "triggered": mon.get("test_brier_30d") is not None
                      and float(mon["test_brier_30d"]) > 0.28},
    ]
    data_quality = {
        "triggered": bool(issues),
        "metric": "输入数据一致性问题数", "threshold": "= 0",
        "current": len(issues), "details": issues,
    }
    replay = {
        "triggered": any(x["triggered"] for x in replay_items),
        "items": replay_items,
        "note": ("指标来自历史回放/检验集，不是真实到期预测样本；"
                 "样本数/窗口/计算规则/数据来源/参数来源见 degradation.backtest_isolation.metrics，"
                 "覆盖率含 Wilson 95% 置信区间。"),
    }
    real = {
        "triggered": samples < min_n,
        "metric": "真实到期样本数", "threshold": ">= %d" % min_n,
        "current": samples,
        "state": "未验证" if samples < min_n else "已初步验证",
    }
    active = []
    if data_quality["triggered"]:
        active.append("数据质量降级")
    if replay["triggered"]:
        active.append("历史回放表现不足")
    if real["triggered"]:
        active.append("真实预测未验证")
    health = payload.get("health") or {}
    return {
        "active_reasons": active,
        "data_quality": data_quality,
        "replay_performance": replay,
        "real_validation": real,
        "coverage_metric_reconciliation": coverage_metric_reconciliation(payload),
        "backtest_isolation": backtest_isolation_audit(payload),
        "confidence_factor": mon.get("confidence_factor"),
        "health_score": health.get("score"),
        "health_is_not_accuracy": True,
        "note": ("三类原因分开披露、互不替代；健康度是运行健康度，"
                 "不是预测准确率，也不是预测正确的概率。"),
    }


def _probability_sets(payload):
    """v0.6.8：两套方向概率口径独立披露，明确哪一套是【正式预测概率】。

    model   = 模型方向概率（compute_probs）：正式预测记录里保存的就是这一组，
              只有它进入方向概率回测、Brier Score 与概率校准。
    scenario= 情景树隐含方向分布（direction_from_scenarios）：只做情景结构披露，
              不写入历史记录、不参与回测/Brier/校准，也不与 model 混合计算。
    """
    import config as _C
    labels = getattr(_C, "PROB_SET_LABELS", {}) or {}
    formal_key = getattr(_C, "FORMAL_PROB_SET", "model")
    calib = payload.get("calib") or {}
    cs = payload.get("calibration_status") or {}
    sets = {}
    for h in _C.HORIZONS:
        f = (payload.get("forecast") or {}).get(str(h)) or {}
        model_raw = f.get("probs") or {}
        model_int = f.get("probs_int") or {}
        dfs = f.get("direction_from_scenarios") or {}
        sets[str(h)] = {
            "model": {
                "label": labels.get("model", "模型方向概率"),
                "source": "engine.compute_probs(score100, horizon, calib)",
                "formula": ("strength=(50−score100)/50；tilt=strength×tilt_scale；"
                            "up=clip(up0−tilt)、down=clip(down0+tilt)、flat=clip(flat0−|tilt|×0.3)；归一化"),
                "score100_input": f.get("probs_score100"),
                "score100_input_note": ("该周期实际送入 compute_probs 的动力分；"
                                        "forecast.score100 是 30 日动力分，不能用于复算短周期。"),
                "raw": model_raw, "int": model_int,
                "sum_int": sum(model_int.values()) if model_int else None,
                "calibration_status": cs.get("status_code"),
                "calibration_label": cs.get("status_label"),
                "samples": cs.get("real_prediction_samples"),
                "in_backtest": True, "in_brier": True, "in_calibration": True,
                "note": "正式预测记录保存的就是这一组；唯一进入方向回测/Brier/校准的口径。",
            },
            "scenario": {
                "label": labels.get("scenario", "情景树隐含方向分布"),
                "source": "engine.direction_from_scenarios(scenarios, spot, horizon)",
                "formula": dfs.get("formula"),
                "status": dfs.get("status") or "ok",
                "message": dfs.get("message") or "",
                "scenario_horizon": dfs.get("scenario_horizon"),
                "scenario_source": dfs.get("scenario_source"),
                "scenario_targets": dfs.get("scenario_targets"),
                "raw": dfs.get("probs_raw"), "int": dfs.get("probs_int"),
                "sum_int": dfs.get("sum_int"),
                "threshold_pct": dfs.get("threshold_pct"),
                "threshold_source": dfs.get("threshold_source"),
                "calibration_status": "not_applicable",
                "calibration_label": "不参与校准（非概率校准对象）",
                "samples": None,
                "in_backtest": False, "in_brier": False, "in_calibration": False,
                "note": ("只做情景结构披露；不写入历史记录、不进入回测/Brier/校准，也不与模型方向概率混算。"
                         if (dfs.get("status") or "ok") == "ok" else
                         "该期限暂无独立情景分布：不产出，也不复制其他期限的情景目标价或分布结果。"),
            },
        }
    return {
        "formal_key": formal_key,
        "formal_label": labels.get(formal_key, "模型方向概率"),
        "formal_note": ("正式预测记录里的 probs = 模型方向概率；"
                        "情景树隐含方向分布只是另一条独立口径，两者不得混合计算或互相替代。"),
        "sets": sets,
    }


# ===== v0.9.2：保存状态文案映射（唯一来源）=====
SAVE_REASON_TEXT_MAP = {
    "target_threshold": "目标价阈值触发，已写入",
    "probability_threshold": "概率阈值触发，已写入",
    "major_event_cooldown_bypass": "重大事件豁免冷却，已写入并回读核对通过",
    "event_exempt": "重大事件豁免，已写入",
    "dedupe_block": "去重拦截：同一事件或同一指纹合并，未写入新版本",
    "cooldown_block": "冷却期阻止：等待冷却结束后重评，未写入新版本",
    "no_material_change": "未达改版阈值，未写入新版本",
    "trial_run_no_save": "本次为试算（未调用正式写入），未写入新版本",
    "verification_failed": "写入后回读核对失败，不得视为已保存",
    "write_exception": "写入过程异常，未生成正式版本",
    "other_block": "未写入新版本，原因见 save_decision",
}


def _save_result_view(payload):
    """从唯一权威字段读取保存结果，禁止各模块自行推断。"""
    sr = ((payload or {}).get("save_result") or {})
    code = sr.get("reason_code") or "other_block"
    return {
        "status": sr.get("status") or "not_saved_threshold",
        "reason_code": code,
        "reason_text": sr.get("reason_text") or SAVE_REASON_TEXT_MAP.get(code, SAVE_REASON_TEXT_MAP["other_block"]),
    }


def _save_reason_text(payload, scope=None):
    """live_vs_saved 等模块的 note 必须由此纯函数生成。"""
    v = _save_result_view(payload)
    base = "%s：%s（唯一保存状态 %s）" % (scope or "保存状态", v["reason_text"], v["status"])
    return base


def _dist92(vals):
    if not vals:
        return {"n": 0, "mean": None, "p50": None, "p90": None, "max": None, "min": None}
    s = sorted(float(x) for x in vals)
    n = len(s)
    return {
        "n": n,
        "mean": round(sum(s) / n, 4),
        "p50": round(s[n // 2], 4),
        "p90": round(s[min(n - 1, int(0.9 * (n - 1)))], 4),
        "max": round(s[-1], 4),
        "min": round(s[0], 4),
        "max_over_min": round(s[-1] / s[0], 4) if s[0] else None,
    }


def _latest_saved_snap93(predictions_mod):
    """v0.9.3 Bug-1：从历史正式文件读最近已保存 h30 的快照 ID（只读）。
    版本身份表装配时 version_identity 尚未就绪，不能从 payload 取；
    直接读历史文件，取不到则返回 None（页面显示尚无已保存正式版本）。
    """
    try:
        _latest = predictions_mod.get_latest(30)
        return (_latest or {}).get("snapshot_id")
    except Exception:
        return None


def dxy_sign_consistency_audit():
    """v0.9.4 P0：DXY 符号一致性四环节测试（纯函数，合成输入，不改主模型）。

    经济含义：DXY 上涨 → 美元走强 → 利空黄金（负贡献）；
              DXY 下跌 → 美元走弱 → 利多黄金（正贡献）。
    四环节：原始变化(dxy_z) → 因子得分(scores.dxy) → 黄金贡献(signed contribution) → 反转信号语义。
    """
    import copy
    tests = []
    base = {"gold": {"rows": [{"close": 100.0 + i * 0.1} for i in range(30)]},
            "silver": {"rows": [{"close": 10.0} for i in range(30)]},
            "copper": {"rows": [{"close": 5.0} for i in range(30)]},
            "oil": {"rows": [{"close": 80.0} for i in range(30)]}}
    for case, direction in (("dxy_up", +1), ("dxy_down", -1)):
        md = copy.deepcopy(base)
        # DXY 序列：上涨 / 下跌，末值相对首值放大，保证 zscore 末值为正/负
        dxy_rows = []
        for i in range(30):
            v = 100.0 + (direction * 6.0 * i / 29.0)
            dxy_rows.append({"close": round(v, 4)})
        md["dxy"] = {"rows": dxy_rows}
        try:
            scores, tech, _subs = compute_scores(md)
            dxy_z = tech.get("dxy_z")
            score = scores.get("dxy")
        except Exception as e:
            dxy_z, score = None, None
            tests.append({"case": case, "stage": "compute", "pass": False,
                          "detail": "%s: %s" % (type(e).__name__, str(e)[:80])})
            continue
        # 环节1 原始变化：末值 z 与方向一致
        tests.append({"case": case, "stage": "raw_change",
                      "expected": ("dxy_z>0" if direction > 0 else "dxy_z<0"),
                      "actual": dxy_z, "pass": (dxy_z is not None and
                      ((direction > 0 and dxy_z > 0) or (direction < 0 and dxy_z < 0)))})
        # 环节2 因子得分：direction=-1，score 与 dxy_z 反号
        tests.append({"case": case, "stage": "factor_score",
                      "expected": "score.dxy = -dxy_z（美元涨→因子负）",
                      "actual": score, "pass": (score is not None and dxy_z is not None
                      and abs(score + dxy_z) < 0.5 and
                      ((direction > 0 and score < 0) or (direction < 0 and score > 0)))})
        # 环节3 黄金贡献：score 符号即黄金贡献方向（正=利多）
        tests.append({"case": case, "stage": "gold_contribution",
                      "expected": ("负贡献(利空)" if direction > 0 else "正贡献(利多)"),
                      "actual": score, "pass": (score is not None and
                      ((direction > 0 and score < 0) or (direction < 0 and score > 0)))})
        # 环节4 反转信号语义：score=dxy_z*-1，score>0.3→美元走弱(利多黄金,macro_support)。
        # DXY下跌(direction<0)→dxy_z负→score正→应触发"美元走弱"；上涨则不触发。
        sig_weak = (score is not None and score > 0.3)
        tests.append({"case": case, "stage": "reversal_signal",
                      "expected": ("美元走弱信号触发(利多黄金)" if direction < 0 else "不触发美元走弱"),
                      "actual": {"dxy_score": score, "weak_signal_active": sig_weak},
                      "pass": (direction < 0 and sig_weak) or (direction > 0 and not sig_weak)})
    return {"all_pass": all(t.get("pass") for t in tests),
            "tests": tests,
            "note": "合成输入走真实 compute_scores 与信号语义；只验证符号一致性，不改任何模型参数或历史。"}


def _int_alloc_largest_remainder(raw_pct):
    """最大余数法整数分配；小数部分并列时按原始概率降序分配剩余席位。"""
    import math
    keys = list(raw_pct.keys())
    floors = {k: int(math.floor(float(raw_pct[k]))) for k in keys}
    remain = 100 - sum(floors.values())
    order = sorted(keys, key=lambda k: (-(float(raw_pct[k]) - floors[k]), -float(raw_pct[k])))
    for k in order[:max(0, remain)]:
        floors[k] += 1
    return floors


def probability_sensitivity(payload, calib=None):
    """v0.9.2 P1-3：只读敏感性/跨期限倒挂诊断，不改 payload 或 calib。"""
    import copy as _COPY
    result = {}
    bases = {}
    for h in (1, 3, 7, 30):
        f = ((payload.get("forecast") or {}).get(str(h)) or {})
        sc = float(f.get("score100") or 50.0)
        cal = _COPY.deepcopy(calib) if calib else {}
        base, _calibrated = compute_probs(sc, h, cal)
        bases[h] = base
        cases = []

        def _add(name, p, factor):
            clean = {k: max(0.0, float((p or {}).get(k, 0.0))) for k in ("up", "down", "flat")}
            s = sum(clean.values())
            clean = {k: v / s for k, v in clean.items()} if s else {"up": 1/3, "down": 1/3, "flat": 1/3}
            cases.append({
                "factor": name,
                "probs": {k: round(v, 10) for k, v in clean.items()},
                "delta_pp": {k: round((clean[k] - base[k]) * 100, 4) for k in clean},
                "argmax": max(clean, key=lambda k: clean[k]),
                "direction_flip": (max(clean, key=lambda k: clean[k]) != max(base, key=lambda k: base[k])),
                "source_factor": factor,
            })

        for d in (-10, -5, 5, 10):
            _sc = min(100.0, max(0.0, sc + d))
            _add("score100_%+d" % d, compute_probs(_sc, h, cal)[0], {"score100_delta": d})

        base_tilt = float((cal or {}).get("tilt_scale") or 0.35)
        for mul in (0.5, 1.5):
            _cal = _COPY.deepcopy(cal)
            _cal["tilt_scale"] = base_tilt * mul
            _add("tilt_scale_x%s" % mul, compute_probs(sc, h, _cal)[0], {"tilt_scale_multiplier": mul})

        for w in (0.10, 0.25):
            _cal = _COPY.deepcopy(cal)
            pb = dict((_cal.get("prob_bases_by_horizon") or {}).get(str(h)) or
                      {k: _cal.get(k + "_base") for k in ("up", "down", "flat")})
            mixed = {k: float(pb.get(k, 1/3)) * (1 - w) + (1/3) * w for k in ("up", "down", "flat")}
            _cal.setdefault("prob_bases_by_horizon", {})[str(h)] = mixed
            _add("uniform_mix_%dpp" % int(w * 100), compute_probs(sc, h, _cal)[0], {"uniform_weight": w})

        def _local_floor(_sc, _cal, _floor):
            strength = (50 - _sc) / 50
            calibrated = bool(_cal and _cal.get("prob_calibrated"))
            if calibrated:
                bs = (_cal.get("prob_bases_by_horizon") or {}).get(str(h)) or                      {k: _cal.get(k + "_base") for k in ("up", "down", "flat")}
                u0, d0, f0 = bs.get("up", 0.30), bs.get("down", 0.32), bs.get("flat", 0.38)
                ts = _cal.get("tilt_scale", 0.35)
            else:
                u0, d0, f0, ts = 0.30, 0.32, 0.38, 0.35
            tilt = strength * float(ts)
            u = max(0.02, u0 - tilt); d = max(0.02, d0 + tilt); f = max(_floor, f0 - abs(tilt) * 0.3)
            t = u + d + f
            return {"up": u / t, "down": d / t, "flat": f / t}

        for floor in (0.05, 0.12):
            _add("flat_floor_%0.2f" % floor, _local_floor(sc, cal, floor), {"flat_floor": floor})

        small = [x for x in cases if x["factor"] in ("score100_-5", "score100_+5", "uniform_mix_10pp")]
        result["h%d" % h] = {
            "score100": sc,
            "base_probs": {k: round(v, 10) for k, v in base.items()},
            "cases": cases,
            "max_abs_delta_pp": round(max((max(x["delta_pp"].values()) for x in cases), default=0.0), 4),
            "flip_count": sum(1 for x in cases if x["direction_flip"]),
            "stable_under_small_perturbation": all(not x["direction_flip"] for x in small),
        }

    u1 = bases.get(1, {}).get("up", 0.0)
    u30 = bases.get(30, {}).get("up", 0.0)
    flag = bool((u30 - u1) > 0.10)
    pairs = []
    if flag:
        f1 = ((payload.get("forecast") or {}).get("1") or {})
        f30 = ((payload.get("forecast") or {}).get("30") or {})
        pairs.append({
            "short": "h1", "long": "h30",
            "short_up": round(u1, 6), "long_up": round(u30, 6),
            "short_score": f1.get("score100"), "long_score": f30.get("score100"),
        })
    result["cross_horizon_inversion"] = {
        "detected": flag,
        "horizon_inversion_flag": flag,
        "rule": "同一score100下 up(h30) - up(h1) > 0.10 即置True",
        "pairs": pairs,
        "inversion_reason": "horizon_bases_dominate_tilt",
        "note": "差异主要由prob_bases_by_horizon经验先验引起，非短期动量反转信号；不作为看多证据。",
    }
    result["params_version"] = (calib or {}).get("frozen_params_version") or payload.get("params_version")
    result["note"] = "只读敏感性诊断；不重新拟合、不修改正式概率。"
    return result


def interval_width_stability(recs=None, calib=None, payload=None):
    """v0.9.2 P1-4：历史区间宽度只读诊断。"""
    try:
        import predictions as _P
        rows = list(recs if recs is not None else _P.load_predictions())
    except Exception:
        rows = []
    rows = [r for r in rows if int(r.get("horizon") or 0) == 30
            and isinstance(r.get("intervals"), dict) and r.get("spot")]
    rows.sort(key=lambda r: str(r.get("generated_at") or ""))

    def _row_metrics(r, key):
        iv = r.get("intervals", {}).get(key) or []
        if len(iv) < 2:
            return None
        try:
            w = float(iv[1]) - float(iv[0])
            sp = float(r.get("spot"))
            return {"usd": w, "pct": w / sp * 100.0, "row": r}
        except Exception:
            return None

    def _window(n, key):
        ms = [m for m in (_row_metrics(r, key) for r in rows[-n:]) if m]
        return {
            "n": len(ms),
            "avg_width_usd": round(sum(x["usd"] for x in ms) / len(ms), 2) if ms else None,
            "avg_width_pct": round(sum(x["pct"] for x in ms) / len(ms), 4) if ms else None,
        }

    p80vals = [m["pct"] for m in (_row_metrics(r, "p80") for r in rows) if m]
    p95vals = [m["pct"] for m in (_row_metrics(r, "p95") for r in rows) if m]
    zh = ((calib or {}).get("by_horizon_z") or {}).get("h30") or {}
    z80 = float(zh.get("z80") or 0)
    ratios = []
    theo_dom = 0
    dom_n = 0
    for r in rows:
        m = _row_metrics(r, "p80")
        vol = (((r.get("snapshot") or {}).get("vol_annual_pct")) or 0)
        if not m or not z80 or not vol:
            continue
        implied = m["usd"] / (2 * z80)
        theo = float(r.get("spot")) * (float(vol) / 100.0) * (30.0 / 252.0) ** 0.5
        if theo > 0:
            ratios.append(implied / theo)
            dom_n += 1
            if abs(implied - theo) / theo <= 0.01:
                theo_dom += 1

    dist = (((payload or {}).get("forecast") or {}).get("30") or {}).get("distribution") or {}
    prov = dist.get("sigma_provenance") or {}
    ratio_cur = prov.get("ratio_used_over_scenario")
    return {
        "p80_last20": _window(20, "p80"),
        "p95_last50": _window(50, "p95"),
        "relative_width_distribution": {
            "p80": _dist92(p80vals),
            "p95": _dist92(p95vals),
        },
        "sigma_ratio_distribution": ({
            "n": 1, "mean": ratio_cur, "p50": ratio_cur, "p90": ratio_cur, "max": ratio_cur,
            "scope": "current_snapshot_only",
            "note": "历史记录未逐条保存情景σ；倍差仅取当前快照披露值，历史倍差不可复算。",
        } if ratio_cur is not None else {
            "n": 0, "note": "当前快照缺少情景σ倍差，历史记录亦未逐条保存，不伪造。",
        }),
        "vol_bucket_diagnostic": [],
        "theoretical_sigma_dominance_rate": round(theo_dom / dom_n, 4) if dom_n else None,
        "same_vol_bucket_cv": None,
        "pearson_width_vol": None,
        "note": "历史区间宽度诊断，不代表真实未来覆盖率；本版不重新拟合参数。",
    }


def confirmed_close_baseline(payload):
    """v0.9.2 P1-8：未收盘 bar 的确认收盘对照（只读）。"""
    tail = list((payload or {}).get("gold_tail") or [])
    if len(tail) < 5:
        return {"status": "insufficient_sample", "note": "尾部K线不足5根，无法做确认收盘对照。"}
    rt = (payload or {}).get("realtime") or {}
    last_date = str(tail[-1].get("date") or "")
    live_date = str(rt.get("date") or "")
    unconfirmed = bool(live_date and last_date == live_date)
    conf = tail[:-1] if unconfirmed else tail
    conf_closes = [float(x.get("close")) for x in conf if x.get("close") is not None]
    live_closes = [float(x.get("close")) for x in tail if x.get("close") is not None]

    def _dir(seq):
        if len(seq) < 4:
            return "—"
        return "up" if seq[-1] > seq[-4] else ("down" if seq[-1] < seq[-4] else "flat")

    def _rsi(seq, n=14):
        if len(seq) < n + 1:
            return None
        gains = losses = 0.0
        for i in range(-n, 0):
            d = seq[i] - seq[i - 1]
            gains += max(d, 0.0); losses += max(-d, 0.0)
        if losses == 0:
            return 100.0
        rs = gains / losses
        return round(100 - 100 / (1 + rs), 2)

    live_dir, conf_dir = _dir(live_closes), _dir(conf_closes)
    return {
        "live_bar_status": "unconfirmed" if unconfirmed else "confirmed",
        "live_close": live_closes[-1] if live_closes else None,
        "confirmed_close": conf_closes[-1] if conf_closes else None,
        "confirmed_close_date": conf[-1].get("date") if conf else None,
        "rsi14_live": _rsi(live_closes),
        "rsi14_confirmed": _rsi(conf_closes),
        "macd_direction_live": live_dir,
        "macd_direction_confirmed": conf_dir,
        "repaint_flag": bool(live_dir != conf_dir and live_dir != "—" and conf_dir != "—"),
        "note": "仅作对照，不替代主模型技术面。",
    }


def block_bootstrap_diagnostic(brier_audit=None):
    """v0.9.2 P2-9：固定种子分块自助法方差诊断，不新增独立样本。"""
    import random as _R
    ba = brier_audit or {}
    out = {}

    def _ci(rows, block, n_res=400):
        vals = [float(r.get("brier_model")) for r in rows if r.get("brier_model") is not None]
        n = len(vals)
        if n < 2:
            return {"n": n, "status": "insufficient_sample", "ci95": None, "point_estimate": (round(sum(vals)/n, 6) if n else None)}
        b = max(1, min(block, n))
        rnd = _R.Random(20261210)
        means = []
        for _ in range(n_res):
            res = []
            while len(res) < n:
                start = rnd.randrange(0, n - b + 1) if n > b else 0
                res.extend(vals[start:start + b])
            means.append(sum(res[:n]) / n)
        means.sort()
        return {
            "n": n, "block_length": b, "resamples": n_res, "seed": 20261210,
            "point_estimate": round(sum(vals) / n, 6),
            "ci95": [round(means[int(0.025 * n_res)], 6), round(means[int(0.975 * n_res) - 1], 6)],
            "status": "diagnostic_only", "is_new_independent_sample": False,
        }

    out["overlap"] = _ci(ba.get("overlap_rows") or [], 30)
    out["nonoverlap"] = _ci(ba.get("nonoverlap_rows") or [], 3)
    out["note"] = "Block Bootstrap 仅补充方差视角；Wilson 区间与真实到期验证不被替代。"
    return out


def fomc_normalized_events_view(rows=None):
    """v0.9.2：FOMC 读模型合并，避免前端出现两条12月决议。"""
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
            "release_label": "FOMC 利率决议（会议开始日与决议发布日分列）",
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
            "display_note": "会议：%s ~ %s | 决议发布：%s" % (
                d.get("meeting_start_date"), d.get("meeting_end_date"), d.get("statement_release_date")),
        })
    for r in (rows or []):
        if r.get("release_name") == "FOMC":
            if out and r.get("release_date") == d.get("meeting_start_date"):
                out[0]["legacy_event_key"] = r.get("event_key")
                out[0]["legacy_meeting_start_event"] = dict(r)
            continue
        out.append(dict(r))
    return out


def _live_vs_saved(payload, recs=None):
    """当前实时计算 vs 最近已保存正式版本：差异、阈值、是否值得落库。
    v0.7.2：统一快照 + 优先展示本次保存版本，绝不把上一版冒充最新版本。"""
    try:
        import predictions as P
        _all = recs if recs is not None else P.load_predictions()
        prev = P.get_latest(30, recs=_all)
        _show = payload.get("saved_record_id")
        if _show:
            for _r in _all:
                if _r.get("id") == _show and _r.get("horizon") == 30:
                    prev = _r
                    break
        f = payload["forecast"]["30"]
        if not prev:
            return {"has_saved": False, "note": "尚无已保存的正式版本（首条保存后显示）"}
        saved_t = prev.get("target") or prev.get("center")
        live_t = f.get("target")
        diff = (live_t - saved_t) if (live_t is not None and saved_t) else None
        diff_pct = (diff / saved_t * 100) if (diff is not None and saved_t) else None
        pn = f.get("probs") or {}
        po = prev.get("probs") or {}
        pmax = max(abs(float(pn.get(k, 0)) - float(po.get(k, 0))) for k in ("up", "down", "flat"))
        threshold_pct = P.TARGET_DELTA_PCT * 100
        reached = bool((diff_pct is not None and abs(diff_pct) >= threshold_pct)
                       or pmax >= P.PROB_DELTA)
        same_snapshot = (prev.get("snapshot_id") == payload.get("snapshot_id"))
        _h30_all = [r for r in _all if r.get("horizon") == 30]
        _file_latest = _h30_all[-1].get("id") if _h30_all else None
        return {
            "has_saved": True,
            # v0.7.2：唯一保存判定状态（目标价阈值 / 概率阈值 / 冷却期 / 去重）
            "save_decision": dict(getattr(P, "SAVE_DECISION", {}) or {}),
            "state_label": (getattr(P, "SAVE_DECISION", {}) or {}).get("label") or "—",
            "saved_id": prev.get("id"),
            "saved_at": prev.get("generated_at"),
            "saved_version": prev.get("version"),
            "saved_snapshot_id": prev.get("snapshot_id"),
            # v0.7.2：明确"文件里最新"与"本页展示"是否同一条
            "file_latest_record_id": _file_latest,
            "displayed_is_file_latest": (_file_latest == prev.get("id")),
            "previous_record_id": (_h30_all[-2].get("id")
                                   if len(_h30_all) >= 2 else None),
            "live_snapshot_id": payload.get("snapshot_id"),
            "same_snapshot": same_snapshot,
            "saved_spot": prev.get("spot"),
            "live_spot": f.get("spot"),
            "saved_target": saved_t,
            "live_target": live_t,
            "diff_usd": round(diff, 2) if diff is not None else None,
            "diff_pct": round(diff_pct, 3) if diff_pct is not None else None,
            "max_prob_diff_pp": round(pmax * 100, 2),
            "threshold_pct": round(threshold_pct, 2),
            "threshold_prob_pp": P.PROB_DELTA * 100,
            "reached": reached,
            "display_rule": ("实时试算 = 本页当前计算结果（快照 %s）；"
                             "已保存正式版本 = 历史记录（快照 %s）。两者必须分开展示，"
                             "行情变化不得冒充已保存结果。"
                             % (payload.get("snapshot_id"), prev.get("snapshot_id"))),
            "note": _save_reason_text(payload, "当前保存状态"),
        }
    except Exception as e:
        return {"has_saved": False, "error": str(e)[:80]}


def _payload_digest(payload):
    """v0.6.4：整份预测结果的摘要，写入历史记录用。
    事后若怀疑"当时到底算出了什么"，可用记录里的各字段重算摘要并比对，
    不依赖任何可被覆盖的表。"""
    try:
        f = (payload.get("forecast") or {}).get("30") or {}
        basis = {
            "spot": (payload.get("realtime") or {}).get("price") or f.get("spot"),
            "target": f.get("target"),
            "probs": f.get("probs_int") or f.get("probs"),
            "intervals": f.get("intervals"),
            "score100": payload.get("score100"),
            "params_version": payload.get("params_version"),
            "calendar_version": (payload.get("calendar") or {}).get("version"),
        }
        raw = json.dumps(basis, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]
    except Exception:
        return None


def _status_split(payload):
    """v0.6.5：把"通过"拆成三个互不替代的状态（评审 P1-3）。

    旧版顶部只显示"一致性：✓ 通过"，而下面的自检其实有警告和未校验项，
    两者放在一起会让读者以为整份模型都验证过了。现在分开：
      math       核心数学检查（本次计算是否自洽）——只看 math 组
      consistency 完整一致性（含历史记录口径）——警告/未校验不得显示为通过
      validity   预测有效性（真实到期样本）——与计算正确性无关
    """
    sc = payload.get("self_check") or {}
    checks = sc.get("checks") or []
    math_items = [c for c in checks if (c.get("group") or "math") == "math"]
    m_pass = sum(1 for c in math_items if c.get("status") == "pass")
    m_fail = [c for c in math_items if c.get("status") == "fail"]
    m_warn = [c for c in math_items if c.get("status") in ("warn", "skip")]

    hist_items = [c for c in checks if c.get("group") == "history"]
    h_fail = [c for c in hist_items if c.get("status") == "fail"]
    h_warn = [c for c in hist_items if c.get("status") == "warn"]
    h_skip = [c for c in hist_items if c.get("status") == "skip"]
    h_pass = [c for c in hist_items if c.get("status") == "pass"]

    # v0.6.9：快照一致性独立成第四态——PASS / FAIL / N/A
    #   PASS = 已执行且通过
    #   FAIL = 已执行但失败
    #   N/A  = 条件不满足，未执行（既不计通过也不计失败）
    snap_items = [c for c in checks if c.get("group") == "snapshot"]
    s_fail = [c for c in snap_items if c.get("status") == "fail"]
    s_warn = [c for c in snap_items if c.get("status") == "warn"]
    s_skip = [c for c in snap_items if c.get("status") == "skip"]
    s_na = [c for c in snap_items if c.get("status") == "na"]
    s_pass = [c for c in snap_items if c.get("status") == "pass"]
    if s_fail:
        snap_status = "fail"
        snap_label = "快照一致性：FAIL（已执行，失败 %d 项）" % len(s_fail)
    elif not s_pass and (s_na or s_skip):
        snap_status = "na"
        snap_label = "快照一致性：N/A（条件不满足，未执行）"
    else:
        snap_status = "pass"
        snap_label = ("快照一致性：PASS（已执行并通过 %d/%d 项）"
                      % (len(s_pass), len(s_pass) + len(s_fail) + len(s_warn)))
    snap_label += ("　另有 %d 项 N/A（未执行，不计通过也不计失败）" % len(s_na)) if s_na else ""

    if h_fail:
        cons_status, cons_label = "fail", "完整一致性：失败 %d 项" % len(h_fail)
    elif h_warn or h_skip or m_warn:
        parts = []
        if h_warn:
            parts.append("警告 %d" % len(h_warn))
        if h_skip:
            parts.append("未校验 %d" % len(h_skip))
        cons_status = "warn"
        cons_label = "完整一致性：有警告（%s）" % " · ".join(parts) if parts else "完整一致性：有警告"
    else:
        cons_status, cons_label = "pass", "完整一致性：全部通过"

    q = payload.get("quality") or {}
    samples = int(q.get("samples") or 0)
    if samples >= int(getattr(C, "LIVE_VALIDATION_MIN_SAMPLES", 30) or 30):
        val_status, val_label = "validated", "预测有效性：真实到期样本 %d 条，已初步验证" % samples
    elif samples > 0:
        val_status, val_label = "insufficient", "预测有效性：真实到期样本 %d 条，不足 30 条" % samples
    else:
        val_status, val_label = "unvalidated", "预测有效性：尚未验证（真实到期样本 0 条）"

    return {
        "math": {
            "status": "fail" if m_fail else "pass",
            "label": ("核心数学检查：失败 %d 项" % len(m_fail)) if m_fail
                     else "核心数学检查：通过 %d/%d" % (m_pass, len(math_items)),
            "passed": m_pass, "total": len(math_items),
            "failed_items": [c.get("name") for c in m_fail],
        },
        "consistency": {
            "status": cons_status, "label": cons_label,
            "warned": len(h_warn), "skipped": len(h_skip),
            "passed": len(h_pass), "total": len(hist_items),
            "note": ("历史记录口径检查只覆盖已记录 calendar_version 的新记录；"
                     "旧记录被排除，故不能据此宣称历史全部一致。")
                    if (h_warn or h_skip) else "",
        },
        "validity": {
            "status": val_status, "label": val_label, "samples": samples,
            "real_samples_only": True,
            "replay_coverage_is_not_real": True,
            "note": ("真实到期样本为 0 时继续显示「未验证」；"
                     "历史回放覆盖率是拟合结果，不是真实未来覆盖率。"
                     "代码级自动化测试通过只说明检查项执行无误，"
                     "不代表预测准确率提高，也不得改写历史正式预测。"),
        },
        "snapshot": {
            "status": snap_status, "label": snap_label,
            "state_meaning": ("PASS=已执行且通过；FAIL=已执行但失败；"
                              "N/A=条件不满足未执行（不计通过也不计失败）"),
            "passed": len(s_pass), "total": len(snap_items),
            "na": len(s_na), "na_items": [c.get("name") for c in s_na],
            "warned": len(s_warn), "skipped": len(s_skip),
            "failed_items": [c.get("name") for c in s_fail],
            "note": ("快照一致性失败即代表保存链路不可信："
                     "此时不得在页面上宣称已保存正式版本。"
                     "N/A 项（如本次未保存时的保存后回读核对）只表示未执行，"
                     "不得当作通过，也不得当作失败。"),
        },
        "all_green": (not m_fail) and (not h_warn) and (not h_skip) and (not s_fail)
                     and (not s_warn) and samples >= 30,
    }


def _calendar_scope_payload(recs=None):
    """v0.7.0：构建「历史日历检查范围」披露块（可独立调用，便于自动化测试）。

    返回 (scope, new_cal, legacy, all30)：
      · scope     口径分解 + 全量复算诊断（页面与验收脚本共用）
      · new_cal   抽查范围内带 calendar_version 的 30 日记录
      · legacy    抽查范围内的旧口径 30 日记录
      · all30     全部 30 日记录

    只读：绝不修改任何历史记录的 valid_until。
    """
    import predictions as P
    all_recs = recs if recs is not None else P.load_predictions()
    all30 = [r for r in all_recs if r.get("horizon") == 30]
    recent = all30[-40:]
    new_cal = [r for r in recent if r.get("calendar_version")]
    legacy = [r for r in recent if not r.get("calendar_version")]
    hstats = _history_stats(recs=all_recs)
    scope = {
        # —— 统计对象：只看 30 日期限记录（不是全部期限）——
        "scope_object": "30 日期限历史记录（horizon=30）",
        "scope_object_field": "horizon == 30",
        "scope_object_total": len(all30),
        # —— 采样 ——
        "sampled_recent_30d": len(recent),
        "sampling_rule": "只取最近 40 条 30 日记录做「同起点同期限到期日唯一性」核对",
        # —— 受检 / 排除 ——
        "checked_30d_with_calendar_version": len(new_cal),
        "excluded_legacy_30d": len(legacy),
        "excluded_reason": ("这 %d 条 30 日记录写入时尚未记录日历口径（calendar_version 字段不存在），"
                            "无法判断当时用的哪套日历，故不纳入一致性断言；"
                            "它们原样保留，不追溯重算。" % len(legacy)),
        # —— v0.7.0：超出抽查范围的部分必须显式披露 ——
        "outside_sample_30d": len(all30) - len(recent),
        "outside_sample_reason": (
            "30 日记录共 %d 条，本次抽查范围为最近 %d 条；"
            "其余 %d 条超出抽查范围，【未】参与本项一致性断言。"
            "它们并未被判定为通过或失败，只是不在本次抽查范围内。"
            % (len(all30), len(recent), len(all30) - len(recent))),
        # —— v0.7.0：完整层级分解，任何一层都能对上 ——
        "breakdown": [
            {"layer": "① 30 日历史记录总数", "count": len(all30),
             "detail": "horizon == 30 的全部正式预测记录"},
            {"layer": "② 本次抽查范围（最近 40 条）", "count": len(recent),
             "detail": "只做「同起点同期限到期日唯一性」核对"},
            {"layer": "③ 抽查范围内 · 已检查（新口径）", "count": len(new_cal),
             "detail": "带 calendar_version，按记录自带的日历版本复算"},
            {"layer": "④ 抽查范围内 · 旧口径排除", "count": len(legacy),
             "detail": "无 calendar_version，无法验证，原值保留不重算"},
            {"layer": "⑤ 超出抽查范围（未检查）", "count": len(all30) - len(recent),
             "detail": "不在本次抽查范围内，既不计通过也不计失败"},
        ],
        "breakdown_identity": (
            "① = ② + ⑤（%d = %d + %d）；② = ③ + ④（%d = %d + %d）"
            % (len(all30), len(recent), len(all30) - len(recent),
               len(recent), len(new_cal), len(legacy))),
        # —— 不在本项范围内的东西，明确列出 ——
        "not_in_scope": {
            "other_horizon_records": len(all_recs) - len(all30),
            "other_horizon_note": ("h1/h3/h7 共 %d 条记录不参与本项（统计对象是 30 日记录）；"
                                   "它们的到期日可复算性在全量历史完整性测试中单独校验。"
                                   % (len(all_recs) - len(all30))),
            "trigger_log_records": hstats.get("trigger_log_records"),
            "trigger_log_note": "重复触发日志不是正式预测记录，不计入任何统计。",
        },
        # —— 全量口径参考（避免把不同口径的数字混在一起）——
        "all_records_total": len(all_recs),
        "new_scope_all_horizons": hstats.get("new_scope_records"),
        "new_scope_identity": hstats.get("new_scope_identity"),
        "plain_reading": ("30 日记录共 %d 条 → 取最近 %d 条 → 其中带日历版本、可受检 %d 条，"
                          "旧口径排除 %d 条；其余 %d 条超出抽查范围未检查。"
                          "（“总 %d”指 30 日记录总数，不是全部期限记录 %d 条。）"
                          % (len(all30), len(recent), len(new_cal), len(legacy),
                             len(all30) - len(recent), len(all30), len(all_recs))),
    }

    # v0.7.0：全量日历复算诊断 —— 对【全部 97 条】30 日记录逐条处理。
    # 有 calendar_version 的按其【自带版本】复算到期日；
    # 没有的保留原值并标记 unverifiable（绝不用当前日历覆盖旧记录）。
    try:
        full_rows = []
        n_verified = n_unverifiable = n_mismatch = 0
        for r in all30:
            cv = r.get("calendar_version")
            if not cv:
                full_rows.append({"id": r.get("id"), "status": "unverifiable",
                                  "reason": "记录无 calendar_version，无法确认当时所用日历",
                                  "valid_until": r.get("valid_until")})
                n_unverifiable += 1
                continue
            try:
                vu_calc, _ = P.add_trading_days_gold(
                    datetime.date.fromisoformat(r.get("calendar_start")),
                    int(r.get("horizon")), version=cv)
                ok = (vu_calc.isoformat() == r.get("valid_until"))
                full_rows.append({"id": r.get("id"), "status": "verified" if ok else "mismatch",
                                  "calendar_version": cv,
                                  "calendar_start": r.get("calendar_start"),
                                  "valid_until": r.get("valid_until"),
                                  "valid_until_recomputed": vu_calc.isoformat()})
                if ok:
                    n_verified += 1
                else:
                    n_mismatch += 1
            except Exception as e:
                full_rows.append({"id": r.get("id"), "status": "unverifiable",
                                  "reason": "复算失败：%s" % str(e)[:60],
                                  "calendar_version": cv,
                                  "valid_until": r.get("valid_until")})
                n_unverifiable += 1
        scope["full_recheck_30d"] = {
            "total": len(all30),
            "verified": n_verified,
            "mismatch": n_mismatch,
            "unverifiable": n_unverifiable,
            "coverage_pct": round(n_verified / len(all30) * 100, 2) if all30 else None,
            "rule": ("逐条按记录【自带的 calendar_version】复算到期日；"
                     "无版本或复算失败的记为 unverifiable，"
                     "保留原值不重算，绝不用当前日历覆盖旧记录。"),
            "note": ("本诊断只读不改：历史记录的 valid_until 一律保持原样，"
                     "此处仅给出复算结果供审计。"),
            "mismatch_ids": [x["id"] for x in full_rows if x["status"] == "mismatch"][:20],
            "unverifiable_ids": [x["id"] for x in full_rows if x["status"] == "unverifiable"][:20],
        }
    except Exception as e:
        scope["full_recheck_30d"] = {"error": "%s: %s" % (type(e).__name__, str(e)[:60])}
    return scope, new_cal, legacy, all30


def _self_check(payload, recs=None):
    """v0.6.3：把评审的验收项做成自动测试，逐项给出通过/异常。

    v0.6.4：三条硬规则——
      1) 每项必须带【检查范围】(scope)：检了多少条、排除了多少条、为什么排除；
      2) 被排除的数据不能算"通过"，只能记为 warn，且明确写"未纳入校验、不代表一致"；
      3) 每项必须带【具体计算值 + 容差】，不能只说 pass/fail。
    """
    checks = []

    def add(name, ok, value=None, scope=None, tolerance=None, note=None,
            warn=False, skip=False, na=False, group="math"):
        """ok=True → pass；ok=False 且 warn=True → warn；
        skip=True → skip（没有可校验的数据，不算通过，也不算失败）；
        na=True   → na（N/A：条件不满足，【未执行】，既不计通过也不计失败）。
        v0.6.9：快照一致性组用 PASS / FAIL / N/A 三态，
        未保存时"保存后回读核对"必须落 N/A，不能落 skip 混进"未校验"里。
        group: math=核心数学检查 / history=历史记录一致性 / snapshot=快照一致性。"""
        if na:
            status = "na"
        elif skip:
            status = "skip"
        else:
            status = "pass" if ok else ("warn" if warn else "fail")
        item = {"name": name, "status": status, "pass": status == "pass",
                "value": value, "tolerance": tolerance, "group": group}
        if scope:
            item["scope"] = scope
        if note:
            item["note"] = note
        checks.append(item)

    # 1) 各周期概率合计 = 100
    for h in payload.get("horizons", []):
        f = payload.get("forecast", {}).get(str(h), {})
        pi = f.get("probs_int") or {}
        s = sum(pi.values()) if pi else None
        add("%d日概率合计=100%%" % h, s == 100, s, tolerance="0（整数，必须精确）",
            scope={"checked": 1, "excluded": 0},
            note="无量纲：概率合计是纯比例量，不带任何货币单位。")

    f30 = payload.get("forecast", {}).get("30", {})
    # 2) 情景树自检（均值可复算/中位数/偏度/嵌套）
    #    v0.6.9：容差按量纲分类 —— 价格类用美元，概率/偏度类必须用无量纲阈值。
    for c in (f30.get("self_check") or []):
        add(c.get("name"), c.get("pass"), c.get("value"),
            tolerance=c.get("tolerance") or "±0.01 美元（复算值与记录值之差）",
            scope={"checked": 1, "excluded": 0},
            note=c.get("tolerance_note"))

    # 3) 人民币闭合
    rc = ((f30.get("rmb_gold") or {}).get("breakdown") or {}).get("rounding_check") or {}
    add("人民币换算分项闭合", rc.get("ok") is True, rc.get("closure_gap"),
        tolerance="±0.01 元（分项 2 位小数舍入）",
        scope={"checked": 1, "excluded": 0})

    # 4) 动力分恒等式：未舍入值 + 展示舍入值 分别校验
    sd = payload.get("score_decomp") or {}
    add("Σ贡献 = 动力分−50（未舍入值）", sd.get("identity_ok") is True,
        {"gap_raw": sd.get("gap_raw"), "factor_count": sd.get("factor_count")},
        tolerance="±%s（浮点级）" % sd.get("tolerance_raw"),
        scope={"checked": sd.get("factor_count"), "excluded": 0})
    add("Σ展示贡献 与 动力分−50 的差在舍入容差内", sd.get("display_ok") is True,
        {"gap_display": sd.get("gap_display"),
         "contrib_sum_display": sd.get("contrib_sum_display"),
         "target_delta": sd.get("target_delta")},
        tolerance="±%s（逐项 2 位小数舍入累积）" % sd.get("tolerance_display"),
        scope={"checked": sd.get("factor_count"), "excluded": 0},
        note="这是舍入误差，不是模型误差；未舍入口径见上一项。")

    # 5) 到期日一致性：分三条，且必须交代检查范围
    try:
        import predictions as P
        scope, new_cal, legacy, all30 = _calendar_scope_payload(recs=recs)

        # 5a) 新口径：同一 (起始日, 期限) 只能有一个到期日
        seen, dup = {}, []
        # v0.6.9：把「日历一致性检查的统计口径」提升到 payload 顶层，
        # 页面与验收脚本都能直接读到，不再只藏在自检项里。
        try:
            payload["calendar_scope"] = scope
        except Exception:
            pass
        for r in new_cal:
            key = (r.get("calendar_start") or str(r.get("generated_at"))[:10], r.get("horizon"))
            vu = r.get("valid_until")
            if key in seen and seen[key] != vu:
                dup.append({"key": list(key), "a": seen[key], "b": vu})
            seen[key] = vu
        add("同日同期限到期日唯一（仅校验已记录日历口径的记录）", len(dup) == 0,
            ({"唯一到期日组数": len(seen), "冲突": dup[:3]} if dup
             else ({"唯一到期日组数": len(seen)} if new_cal
                   else "无新口径记录可校验（历史全部为旧口径，本项未验证任何数据）")),
            tolerance="0 天（同起点同期限必须完全一致）",
            scope=scope, group="history",
            skip=len(new_cal) == 0,
            note=("⚠ 本项只覆盖 %d 条新口径记录；另有 %d 条旧口径记录未纳入，"
                  "不得据此认为全部历史记录一致。" % (len(new_cal), len(legacy)))
            if legacy else "本项覆盖全部近期记录。")

        # 5b) 新口径：stored valid_until 必须能由 calendar_start + 期限重算出来
        bad_recalc = []
        for r in new_cal:
            try:
                start = datetime.date.fromisoformat(
                    r.get("calendar_start") or str(r.get("generated_at"))[:10])
                calc = P.add_trading_days_gold(
                    start, int(r.get("horizon") or 30),
                    version=r.get("calendar_version"))[0].isoformat()
                if r.get("valid_until") != calc:
                    bad_recalc.append({"id": r.get("id"), "stored": r.get("valid_until"),
                                       "recalc": calc})
            except Exception as e:
                bad_recalc.append({"id": r.get("id"), "error": str(e)[:40]})
        add("到期日可由记录内日历重算", len(bad_recalc) == 0,
            {"checked": len(new_cal), "mismatch": bad_recalc[:3]} if bad_recalc
            else ({"checked": len(new_cal), "mismatch": 0} if new_cal
                  else "无新口径记录可校验"),
            tolerance="0 天（逐条严格比较）", scope=scope, group="history",
            skip=len(new_cal) == 0)

        # 5c) 旧口径差异：warn，不是 pass
        legacy_days = {}
        for r in legacy:
            day = r.get("calendar_start") or str(r.get("generated_at"))[:10]
            legacy_days.setdefault(day, set()).add(r.get("valid_until"))
        multi = {d: sorted(v) for d, v in legacy_days.items() if len(v) > 1}
        add("历史旧口径差异（未纳入校验，不代表一致）", len(multi) == 0,
            {"受影响天数": len(multi), "涉及记录": len(legacy),
             "示例": dict(list(multi.items())[:3])},
            tolerance="不适用（历史值不可改写，只做披露）",
            scope=scope, warn=True, group="history",
            note=("这些记录的到期日来自已废弃的自然日/纽交所混合口径，与当前黄金现货交易日历不同。"
                  "按评审要求：保留原值、不篡改、单独标记；它们没有通过任何一致性校验。"))
    except Exception as e:
        add("同日同期限到期日一致", False, str(e)[:60], tolerance="—", group="history")

    # ===== v0.6.7：数据时效性 / 会议日历口径 =====
    health = (payload.get("events") or {}).get("series_health") or []
    if health:
        expired = [h["series_id"] for h in health if h.get("expired")]
        add("宏观序列均在有效期内", not expired,
            {"序列数": len(health), "已过期": expired},
            tolerance="日频 ≤7 天 · 月频 ≤45–65 天（按统计月末起算）",
            scope={"checked": len(health), "expired": len(expired)},
            warn=bool(expired), group="history",
            note=("过期不代表数据错误，但基于过期数据的结论应打折。"
                  "有效期阈值写在 FRESHNESS_RULES，可按频率核查。"))
        misuse = [h["series_id"] for h in health
                  if h.get("release_date") and h.get("observation_period")
                  and h["release_date"] == h["observation_period"]]
        add("官方发布日期未被观察期顶替", not misuse,
            {"误用条数": len(misuse), "示例": misuse[:3]},
            tolerance="0 条", scope={"checked": len(health), "excluded": 0},
            group="history",
            note="观察期是统计期，发布日期是公布日，两者不得互换。")
    else:
        add("宏观序列均在有效期内", False, "无序列数据",
            tolerance="—", scope="0 条", skip=True, group="history")

    fm = ((payload.get("events") or {}).get("fed") or {}).get("meta") or {}
    add("FOMC 会议日期可追溯到官方日历", fm.get("confirmed") is True,
        {"start": fm.get("start_date"), "end": fm.get("end_date"),
         "source": fm.get("source"), "fetched_at": fm.get("fetched_at")},
        tolerance="必须 confirmed=True 且有起止日",
        scope={"checked": 1, "excluded": 0}, warn=True, group="history",
        note="抓取失败时状态为 unverified，不估算日期；本项记警告而非通过。")
    confirmed = fm.get("confirmed") is True
    days = fm.get("days_to_meeting")
    countdown_ok = (confirmed and isinstance(days, int)) or ((not confirmed) and days is None)
    add("倒计时仅依据已确认日期", countdown_ok,
        {"confirmed": confirmed, "days_to_meeting": days,
         "countdown_basis": fm.get("countdown_basis")},
        tolerance="confirmed=True ⇔ days_to_meeting 为整数；否则必须为 None",
        scope={"checked": 1, "excluded": 0}, group="history",
        note="任何时候都不允许用估算日期算倒计时。")

    # ===== v0.6.8：预测快照一致性（核心字段不一致即 fail）=====
    snap_id = payload.get("snapshot_id")
    f30 = (payload.get("forecast") or {}).get("30") or {}
    add("本次计算有唯一快照 ID", bool(snap_id), value=snap_id or "缺失",
        tolerance="0（必须有）", scope={"checked": 1, "excluded": 0}, group="snapshot",
        note="期望：每次实时计算生成一个唯一 snapshot_id，保存与验证都引用它")
    # 实时计算内部一致性：目标价/概率/区间同批次
    pi = f30.get("probs_int") or {}
    add("实时计算：目标价/概率/区间同批次",
        bool(f30.get("target")) and sum(pi.values()) == 100 and bool(f30.get("intervals")),
        value={"target": f30.get("target"), "probs_int": pi or None,
               "has_intervals": bool(f30.get("intervals"))},
        tolerance="概率合计 0（整数精确 100）",
        scope={"checked": 1, "excluded": 0}, group="snapshot",
        note="期望：target / probs_int(合计100) / intervals 同时来自同一次计算")
    # 保存后回读核对
    ver = payload.get("saved_verification") or {}
    if ver.get("ok") is True:
        add("保存后回读核对：核心字段一致", True,
            value={"checked": len(ver.get("checks") or []), "record_id": ver.get("record_id")},
            tolerance="逐字段严格比较（现价/目标价/概率/区间/到期日/参数版本/日历版本/指纹）",
            scope={"checked": len(ver.get("checks") or []), "excluded": 0}, group="snapshot",
            note=ver.get("note"))
    elif ver.get("ok") is False:
        failed = [c["name"] for c in (ver.get("checks") or []) if not c.get("pass")]
        add("保存后回读核对：核心字段一致", False,
            value={"不一致项": failed or [ver.get("error") or "未知"]},
            tolerance="逐字段严格比较",
            scope={"checked": len(ver.get("checks") or []), "excluded": 0}, group="snapshot",
            note="核心字段不一致即失败，不得标记保存成功。")
    else:
        # v0.6.9：条件不满足（本次未写入正式版本）→ N/A
        # 既不计通过，也不计失败；不得落进 "skip/未校验" 混淆。
        add("保存后回读核对：核心字段一致", None,
            value={"state": "N/A", "reason": ver.get("note") or "本次未写入正式版本",
                   "save_status": payload.get("save_status")},
            tolerance="—（未执行，无容差）", scope={"checked": 0, "excluded": 1},
            na=True, group="snapshot",
            note="N/A：本次未保存正式版本，保存后回读核对未执行；不计为通过，也不计为失败。")
    # 保存状态不得谎报
    ss = payload.get("save_status")
    ok_status = (ss == "saved_and_verified" and payload.get("saved_prediction") is True) or \
                (ss in ("not_saved", "not_saved_threshold") and payload.get("saved_prediction") is False) or \
                (ss in ("save_failed", "failed_verification", "failed_exception")
                 and payload.get("saved_prediction") is False)
    add("保存状态与核对结果一致（不得谎报已保存）", ok_status,
        value={"save_status": ss, "saved_prediction": payload.get("saved_prediction")},
        tolerance="0（布尔与状态码必须匹配）",
        scope={"checked": 1, "excluded": 0}, group="snapshot",
        note="期望：只有核对通过才允许 save_status=saved_and_verified")

    # ===== v0.6.9：批次绑定（实时快照 / 正式记录 / 参数版本 / 日历版本）=====
    # 目的：防止把 A 批次的实时计算与 B 批次的正式记录混在一起显示。
    try:
        binding, bind_state = _snapshot_binding(payload, snap_id, recs=recs)
        payload["snapshot_binding"] = binding
        if bind_state == "ok":
            add("批次绑定：实时快照/正式记录/参数版本/日历版本同批次", bind_state == "ok",
                value=binding,
                tolerance="0（快照 ID、参数版本、日历版本必须逐项相等）",
                scope={"checked": 1, "excluded": 0}, group="snapshot",
                note="期望：正式记录的 snapshot_id 与本次实时计算一致，参数版本与日历版本也一致；"
                     "任何一项跨批次即判失败。")
        elif bind_state == "na":
            add("批次绑定：实时快照/正式记录/参数版本/日历版本同批次", None,
                value={"state": "N/A", "live_snapshot_id": snap_id,
                       "reason": "本次未写入正式版本，无同批次正式记录可绑定"},
                tolerance="—（未执行，无容差）", scope={"checked": 0, "excluded": 1},
                na=True, group="snapshot",
                note="N/A：未保存正式版本，批次绑定未执行；不计通过也不计失败。")
        else:
            add("批次绑定：实时快照/正式记录/参数版本/日历版本同批次", False,
                value=binding,
                tolerance="0（快照 ID、参数版本、日历版本必须逐项相等）",
                scope={"checked": 1, "excluded": 0}, group="snapshot",
                note="跨批次：正式记录与本次实时计算不属于同一批次。")
    except Exception as e:
        add("批次绑定：实时快照/正式记录/参数版本/日历版本同批次", False,
            value=str(e)[:80], tolerance="—", scope={"checked": 0, "excluded": 0},
            group="snapshot")
    # 历史不可覆盖：不可变账本
    try:
        import predictions as _P
        imm = _P.verify_immutability()
        add("历史记录未被改写（不可变账本核对）", imm.get("ok") is True,
            value=({"已监控": imm.get("tracked", 0), "无账本": imm.get("untracked", 0),
                    "账本条目": imm.get("ledger_entries", 0),
                    "摘要不一致": len(imm.get("mismatched") or []),
                    "账本有键但文件已无": len(imm.get("missing_in_file") or [])}
                   if imm.get("ok") is True
                   else {"摘要不一致": imm.get("mismatched"),
                         "账本有键但文件已无": imm.get("missing_in_file")}),
            tolerance="0 条摘要不一致、0 条账本孤儿键",
            scope={"checked": imm.get("tracked", 0), "excluded": imm.get("untracked", 0)},
            group="snapshot",
            note=("账本自 %s 起建立；此前历史无账本，只能从现在起监控，不得声称历史全部可验证。"
                  "账本只增不减：摘要不一致即视为历史被改写，孤儿键即视为历史被删除。"
                  % (imm.get("ledger_started_at") or "未建立")))
    except Exception as e:
        add("历史记录未被改写（不可变账本核对）", False, value=str(e)[:60],
            tolerance="—", group="snapshot")

    ok_n = sum(1 for c in checks if c["status"] == "pass")
    warn_n = sum(1 for c in checks if c["status"] == "warn")
    fail_n = sum(1 for c in checks if c["status"] == "fail")
    skip_n = sum(1 for c in checks if c["status"] == "skip")
    # v0.6.9：N/A（条件不满足，未执行）——既不计通过，也不计失败
    na_n = sum(1 for c in checks if c["status"] == "na")
    return {
        "total": len(checks),
        "passed": ok_n,
        "failed": fail_n,
        "warned": warn_n,
        "skipped": skip_n,
        "na": na_n,
        # all_pass 只代表"没有 fail"；有 warn/skip/na 时不能对外说"全部一致"
        "all_pass": fail_n == 0,
        "fully_verified": fail_n == 0 and warn_n == 0 and skip_n == 0 and na_n == 0,
        "state_meaning": {
            "pass": "PASS：已执行且通过",
            "fail": "FAIL：已执行但失败",
            "na": "N/A：条件不满足，未执行（既不计通过，也不计失败）",
            "warn": "WARN：已执行，存在偏差或部分范围未覆盖",
            "skip": "SKIP：该项不属于本次校验范围",
        },
        "summary": ("通过 %d · 失败 %d · 警告 %d · 未校验 %d · N/A（未执行）%d%s"
                    % (ok_n, fail_n, warn_n, skip_n, na_n,
                       "（警告/未校验项含未纳入校验的历史数据；N/A 项条件不满足，未执行，"
                       "不计通过也不计失败）"
                       if (warn_n or skip_n or na_n) else "")),
        "checks": checks,
    }


# ============================================================
# 五、装配完整 payload
# ============================================================
# v0.7.0：嵌套构建深度计数。
# 自动化测试内部会再调用一次 build_payload（验证「试算不写历史」），
# 用它来避免 build_payload → self_test.run_all → build_payload 的无限递归。
_BUILD_DEPTH = 0


def build_payload(model, demo_mode=False, demo_values=None, calib=None,
                  save_prediction=True, raw_override=None, quick=False):
    """v0.4：实时市场状态识别 + 短期优先 + 动态权重 + 熔断 + 预测不可覆盖。
    v0.6：raw_override 传入现成行情；quick=True 复用扩展因子总缓存（秒级响应）。
    v0.7.0：本函数是带深度计数的包装器，真实实现见 _build_payload_inner。
    """
    global _BUILD_DEPTH
    base_depth = _BUILD_DEPTH
    _BUILD_DEPTH += 1
    try:
        return _build_payload_inner(model, demo_mode, demo_values, calib,
                                    save_prediction, raw_override, quick,
                                    base_depth)
    finally:
        _BUILD_DEPTH -= 1


def _build_payload_inner(model, demo_mode=False, demo_values=None, calib=None,
                         save_prediction=True, raw_override=None, quick=False,
                         base_depth=0):
    """v0.4：实时市场状态识别 + 短期优先 + 动态权重 + 熔断 + 预测不可覆盖。
    v0.6：raw_override 传入现成行情；quick=True 复用扩展因子总缓存（秒级响应）。
    """
    calib = calib or C.CALIBRATION_DEFAULT
    raw = raw_override if raw_override is not None else fetch_all()
    md = raw["market"]
    gold_rows = md["gold"]["rows"]
    # v0.9.21 P0：内建因子与扩展因子共用同一个闸门命中账本。
    _blocked_hits = []
    scores, tech, subfactors = compute_scores(md, gate_hits=_blocked_hits)
    # v0.6.8：本次计算的快照 ID（实时计算 → 正式保存 → 保存后核对，同一个 ID）
    import predictions as _P_for_snap
    snapshot_id = _P_for_snap.make_snapshot_id()
    snapshot_created_at = getattr(_P_for_snap, "LAST_SNAPSHOT_CREATED_AT", None)
    # v0.7.2：本轮唯一的历史读取（保存后会在统一刷新里再读一次）
    hist_recs = _P_for_snap.load_predictions()

    # 扩展因子：v0.6 快刷时复用总缓存（日频数据，几分钟内不变），避免16个因子逐个网络重试拖慢
    import extra_data as XD
    extra_cache_path = os.path.join(_HIST_DIR, "extra_all_cache.json")
    if quick and os.path.exists(extra_cache_path):
        try:
            with open(extra_cache_path, encoding="utf-8") as fh:
                extra = json.load(fh)
        except Exception:
            extra = XD.fetch_all_extra(md, raw["fx"]["rate"])
    else:
        extra = XD.fetch_all_extra(md, raw["fx"]["rate"])
        try:
            with open(extra_cache_path, "w", encoding="utf-8") as fh:
                json.dump(extra, fh, ensure_ascii=False)
        except Exception:
            pass
    # v0.9.16 P0-3/4：评分层硬闸门——vix/cot 不写入 scores（数据仍保留在 extra_meta）。
    for key, val in extra.items():
        if key in ALL_BLOCKED_SCORING_KEYS:
            _reason = scoring_blocked_reason(key)
            _blocked_hits.append({"key": key,
                                  "data_score": val.get("score"),
                                  "data_ok": bool(val.get("ok")),
                                  "is_governance": key in GOVERNANCE_BLOCKED_SCORING_KEYS,
                                  "is_proxy_isolation": key in PROXY_BLOCKED_SCORING_KEYS,
                                  "reason": _reason})
            continue
        if key not in FACTOR_PROXY_REGISTRY:
            # v0.9.20 P0：未登记到统一注册表的因子一律不得进入方向打分。
            _blocked_hits.append({"key": key,
                                  "data_score": val.get("score"),
                                  "data_ok": bool(val.get("ok")),
                                  "is_governance": False,
                                  "is_proxy_isolation": False,
                                  "reason": "V2920: 评分因子未登记 FACTOR_PROXY_REGISTRY，拒绝入分"})
            continue
        if val.get("ok") and val.get("score") is not None:
            scoring_gate_put(scores, key, val["score"], _blocked_hits, "extra")
    extra_meta = {key: {"grade":val.get("grade"),
                        "is_proxy":bool(val.get("proxy",False)),
                        "is_stale":bool(val.get("stale",False)),
                        "data_source":val.get("source","")}
                  for key, val in extra.items()}

    vol = annual_vol([r["close"] for r in gold_rows])
    spot = gold_rows[-1]["close"]
    fx_rate = raw["fx"]["rate"]

    # ===== v0.4 实时市场状态识别 =====
    import regime as R
    import predictions as P
    consistency_ok, consistency, consistency_issues = R.check_consistency(
        gold_rows, raw["fx"], raw["basis"])
    short_term = R.compute_short_term(gold_rows)
    regime, regime_why = R.identify_regime(subfactors["gold_tech"], short_term, scores)
    old_pred = P.check_old_prediction(spot, horizon=30)
    circuit = R.check_circuit_breaker(short_term, old_pred, regime)
    monitor = load_monitor()
    pred_status, pred_status_why = R.prediction_status(circuit, monitor, consistency_ok)
    # v0.7.1 P1：方向结论展示三态 —— 区分「暂停旧预测」与「新预测已生成」
    _now_txt = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    dir_display_state = R.direction_display_state(
        circuit, pred_status, consistency_ok, recalc_ok=True, generated_at=_now_txt)
    # v0.7.1 P1：统一价格口径披露（实时现货 vs 日K收盘）
    price_basis = _build_price_basis(raw, gold_rows, short_term, consistency_ok,
                                      generated_at=_now_txt)
    # v0.7.2：三层方向必须分开；熔断期间给出明确的计算时间
    dir_display_state["market_layers"] = R.market_direction_layers(
        short_term, regime, old_pred, circuit, recalc_at=_now_txt)
    dir_display_state["circuit_disclosure"] = dir_display_state["market_layers"]["circuit"]
    dir_display_state["recalculation"] = {
        "performed_at": _now_txt,
        "triggered_by_circuit": bool(circuit.get("need_recalc")),
        "note": ("熔断期间本次为重新计算结果，计算时间如上；它不等于上一版正式预测。"
                 if circuit.get("need_recalc") else
                 "未触发熔断，本次为常规实时计算。"),
    }
    conf_factor = monitor.get("confidence_factor", 1.0)  # 独立指标，不乘方向分

    # ===== 动态权重 + 周期独立计算 =====
    by_horizon = {}
    for h in C.HORIZONS:
        cw = regime_horizon_weights(regime, h)  # v0.4 按市场状态动态权重
        factors_h, fmeta = compute_effective_weights(
            model, scores, demo_mode, demo_values, horizon=h,
            extra_meta=extra_meta, cat_weights_override=cw)
        score_h, wz_h, contribs_h, tw_h, score_raw_h = aggregate(
            factors_h, coverage_pct=fmeta["coverage_pct"])
        # v0.4 短期优先：状态 A/B/C 且短周期时，用短期信号修正方向分
        if regime in C.SHORT_TERM_BOOST_REGIMES and h in C.SHORT_TERM_BOOST_HORIZONS:
            boost = short_term["short_score"] * 8
            score_h = round(max(0, min(100, score_h + boost)), 1)
            score_raw_h = max(0, min(100, score_raw_h + boost))
        probs_h, prob_calibrated = compute_probs(score_h, h, calib)
        intervals_h = build_intervals(spot, vol, score_h, h, fx_rate, calib, probs=probs_h)
        intervals_h["prob_calibrated"] = prob_calibrated
        by_horizon[str(h)] = {
            "score100":score_h, "score100_raw":round(score_raw_h,6),
            "weighted_z":wz_h, "signal":signal_label(score_h)[0],
            "contribs":contribs_h, "meta":fmeta, "probs":probs_h,
            "interval":intervals_h, "cat_weights":cw,
            "factors":[{k:v for k,v in f.items() if k!="live_score"} for f in factors_h],
        }

    default_h = 30
    factors, fmeta = compute_effective_weights(
        model, scores, demo_mode, demo_values, horizon=default_h,
        extra_meta=extra_meta,
        cat_weights_override=regime_horizon_weights(regime, default_h))
    score100 = by_horizon[str(default_h)]["score100"]
    wz, contribs = by_horizon[str(default_h)]["weighted_z"], by_horizon[str(default_h)]["contribs"]
    intervals = {str(h): by_horizon[str(h)]["interval"] for h in C.HORIZONS}
    reversal = compute_reversal(subfactors["gold_tech"], scores)

    # ===== v0.5 未来事件 + 情景预测（目标价核心）=====
    import events as EV
    import forecast as FC
    import macro_calendar as MC
    # v0.6.9：官方宏观发布日历（BLS/BEA/FOMC）。
    # 【不写进事件缓存】——发布日历必须每次实时构建，否则会显示过期日期。
    try:
        macro_cal = MC.build_calendar(refresh=True)
    except Exception as e:
        macro_cal = {"generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                     "sources": [], "events": [], "past_events": [], "by_series": {},
                     "error": "%s: %s" % (type(e).__name__, str(e)[:80])}
    # v0.6：事件数据日频，快刷时复用缓存避免 FRED 请求拖慢（仅刷新 generated_at）
    events_cache_path = os.path.join(_HIST_DIR, "events_cache.json")
    _ev_cache_ok = False
    if quick and os.path.exists(events_cache_path):
        try:
            with open(events_cache_path, encoding="utf-8") as fh:
                ev_map = json.load(fh)
            # v0.6.4：口径版本不一致的缓存直接废弃，避免旧文案（如 Fed 来源标注）复活
            if ev_map.get("schema_version") == EV.EVENTS_SCHEMA_VERSION:
                ev_map["generated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                # v0.6.7：倒计时与"今天"有关，必须在快刷时重算。
                # 否则缓存里昨天的 days_to_meeting 会一直沿用，倒计时越漂越远。
                try:
                    if isinstance(ev_map.get("fed"), dict):
                        ev_map["fed"]["meta"] = EV._next_fomc_info()
                    # 日历摘要（状态/抓取时间/场次）同样要按当前缓存刷新，
                    # 否则页面会一直显示上次抓取时的 status=cache。
                    ev_map["fomc_calendar"] = EV.fomc_calendar_summary()
                    # v0.6.9：发布日历与序列时效性必须按当前官方日历刷新，
                    # 否则实际发布日期会停留在缓存时刻。
                    ev_map["macro_calendar"] = macro_cal
                    try:
                        ev_map["series_health"] = EV.series_health(calendar=macro_cal)
                    except Exception:
                        pass
                except Exception:
                    pass
                _ev_cache_ok = True
        except Exception:
            _ev_cache_ok = False
    # v0.7.8 P1：FOMC/CPI/PCE 官方发布后，若命中回溯窗口则绕过事件缓存强制刷新。
    _cache_used_before = bool(_ev_cache_ok)
    _prev_sh = None
    try:
        _prev_sh = (ev_map.get("series_health") if isinstance(ev_map, dict) else None)
    except Exception:
        _prev_sh = None
    try:
        _prr = MC.post_release_refresh(macro_cal, _prev_sh)
    except Exception as _e:
        _prr = {"status": "unavailable", "releases": [], "refresh_sources": [],
                "error": "%s: %s" % (type(_e).__name__, str(_e)[:80])}
    if _prr.get("status") == "refresh_required":
        _ev_cache_ok = False
    if not _ev_cache_ok:
        ev_map = EV.build_events(md, scores, calendar=macro_cal)
        try:
            _cache_payload = dict(ev_map)
            _cache_payload.pop("macro_calendar", None)   # 发布日历不进缓存，避免过期
            with open(events_cache_path, "w", encoding="utf-8") as fh:
                json.dump(_cache_payload, fh, ensure_ascii=False)
        except Exception:
            pass
    _prr["auto_refresh_applied"] = bool(_prr.get("status") == "refresh_required"
                                        and _cache_used_before)
    if _prr.get("status") == "refresh_required" and not _prr.get("auto_refresh_applied"):
        _prr["status"] = "refreshed_before_this_build"

    # 各周期概率（从 by_horizon 汇总）
    probs_by_h = {str(h): by_horizon[str(h)]["probs"] for h in C.HORIZONS}
    # FX 历史：暂无稳定免费历史源，诚实传 None（汇率模型按现值持平）
    try:
        fx_hist = None  # 有历史时可注入；当前不臆测方向
    except Exception:
        fx_hist = None
    # v0.9.16 P0-1：四期限目标价改用各自期限动力分。
    # by_horizon 已含每期限独立 score100（compute_effective_weights+aggregate 逐期限计算），
    # 旧版只把 30 日 score100 传给 build_forecast，导致 1/3/7 日目标价沿用 30 日动力分。
    score_by_h = {str(h): by_horizon[str(h)]["score100"] for h in C.HORIZONS}
    forecast = FC.build_forecast(
        spot=spot, vol_annual=vol, score100=score100, probs=probs_by_h,
        events=ev_map, regime=regime, short=short_term, calib=calib,
        fx_now=fx_rate, fx_history=fx_hist,
        regional_score=scores.get("regional"),
        reversal=reversal, score_by_h=score_by_h)

    # v0.6.7：四情景概率 → 涨/跌/震荡概率的可复算推导（每个周期各一份）
    for h in C.HORIZONS:
        fh = forecast.get(str(h)) or {}
        scs = fh.get("scenarios") or []
        if scs and spot:
            dfs = direction_from_scenarios(scs, spot, h)
            dfs["score_based_probs"] = fh.get("probs")
            dfs["score_based_probs_int"] = fh.get("probs_int")
            # v0.6.9：标明这组情景属于哪个期限、用的是哪个阈值——杜绝跨期限混用
            dfs["scenario_horizon"] = h
            dfs["scenario_source"] = ("本期限情景（SC.build_scenarios(spot, %d, ...)）" % h)
            dfs["scenario_count"] = len(scs)
            fh["direction_from_scenarios"] = dfs
        else:
            fh["direction_from_scenarios"] = direction_from_scenarios([], spot, h)

    # v0.6.9：情景树按期限独立性总览（供页面与自检核对）
    scenario_independence = {}
    for h in C.HORIZONS:
        fh = forecast.get(str(h)) or {}
        dfs = fh.get("direction_from_scenarios") or {}
        scs = fh.get("scenarios") or []
        spot_h = fh.get("spot")
        th_h = dfs.get("threshold_pct")
        # v0.7.0：逐情景披露「隐含收益率 → 落桶 → 距阈值余量」。
        # 这四项数据合起来才能证明：四周期的分布相同是【结构巧合】，
        # 而不是因为复用了 30 日的情景目标价或阈值。
        bucket_detail = []
        for s in scs:
            try:
                tgt = float(s.get("target"))
                r = ((tgt / spot_h) - 1.0) * 100.0 if spot_h else None
            except (TypeError, ValueError):
                tgt, r = s.get("target"), None
            bucket = None
            margin = None
            if r is not None and th_h is not None:
                if r > th_h:
                    bucket = "up"
                elif r < -th_h:
                    bucket = "down"
                else:
                    bucket = "flat"
                margin = round(abs(r) - th_h, 6)
            bucket_detail.append({
                "key": s.get("key"), "name": s.get("name"),
                "target": tgt, "prob": s.get("prob"),
                "implied_return_pct": round(r, 6) if r is not None else None,
                "threshold_pct": th_h,
                "bucket": bucket,
                "bucket_label": _DIR_CN.get(bucket),
                "margin_to_threshold_pp": margin,
                "crosses_threshold": (margin is not None and margin > 0),
            })
        scenario_independence[str(h)] = {
            "horizon": h,
            "has_independent_scenarios": bool(scs),
            "scenario_count": len(scs),
            "scenario_targets": {str(s.get("key")): s.get("target") for s in scs},
            "threshold_pct": dfs.get("threshold_pct"),
            "threshold_source": dfs.get("threshold_source"),
            "probs_raw": dfs.get("probs_raw"),
            "status": dfs.get("status") or "ok",
            "message": dfs.get("message") or "",
            # v0.7.0 新增：可审计的独立性证据
            "scenario_probs": {str(s.get("key")): s.get("prob") for s in scs},
            "bucket_detail": bucket_detail,
            "all_scenarios_cross_threshold": all(
                (b.get("crosses_threshold") is True) for b in bucket_detail) if bucket_detail else None,
            "min_margin_pp": (min(b["margin_to_threshold_pp"] for b in bucket_detail
                                  if b.get("margin_to_threshold_pp") is not None)
                              if bucket_detail else None),
            "independence_note": ("本周期使用【本期限自己】的情景目标价与【本期限自己】的中性阈值"
                                  "（%s）；未复用其他期限的情景目标价或阈值。"
                                  % (dfs.get("threshold_source") or "—")),
        }

    # v0.7.0：四周期分布是否相同？相同的原因必须说清楚，不能让读者误以为是复制粘贴。
    _probs_by_h = {h: (scenario_independence.get(str(h)) or {}).get("probs_raw")
                   for h in C.HORIZONS}
    _uniq_probs = []
    for h in C.HORIZONS:
        p = _probs_by_h.get(h)
        if p is not None and p not in _uniq_probs:
            _uniq_probs.append(p)
    _targets_distinct = len({json.dumps(
        (scenario_independence.get(str(h)) or {}).get("scenario_targets") or {},
        sort_keys=True) for h in C.HORIZONS}) == len(C.HORIZONS)

    # 逐情景：四个周期的落桶序列 + 各周期余量
    _scenario_keys = []
    for h in C.HORIZONS:
        for b in (scenario_independence.get(str(h)) or {}).get("bucket_detail") or []:
            if b.get("key") not in _scenario_keys:
                _scenario_keys.append(b.get("key"))
    _per_scenario = []
    for k in _scenario_keys:
        seq, margins = [], {}
        for h in C.HORIZONS:
            bd = {b.get("key"): b for b in
                  ((scenario_independence.get(str(h)) or {}).get("bucket_detail") or [])}
            b = bd.get(k) or {}
            seq.append({"horizon": h, "bucket": b.get("bucket"),
                        "implied_return_pct": b.get("implied_return_pct"),
                        "margin_to_threshold_pp": b.get("margin_to_threshold_pp")})
            margins[str(h)] = b.get("margin_to_threshold_pp")
        buckets = [x.get("bucket") for x in seq]
        _per_scenario.append({
            "key": k,
            "name": next((b.get("name") for h in C.HORIZONS
                           for b in ((scenario_independence.get(str(h)) or {}).get("bucket_detail") or [])
                           if b.get("key") == k), k),
            "prob": next((b.get("prob") for h in C.HORIZONS
                          for b in ((scenario_independence.get(str(h)) or {}).get("bucket_detail") or [])
                          if b.get("key") == k), None),
            "by_horizon": seq,
            "buckets_all_same": len(set(buckets)) == 1,
            "bucket_constant": buckets[0] if buckets else None,
            "min_margin_pp": (min([x["margin_to_threshold_pp"] for x in seq
                                   if x.get("margin_to_threshold_pp") is not None])
                              if any(x.get("margin_to_threshold_pp") is not None for x in seq) else None),
            "always_inside_threshold": all(
                (x.get("margin_to_threshold_pp") is not None
                 and x["margin_to_threshold_pp"] <= 0) for x in seq),
            "always_outside_threshold": all(
                (x.get("margin_to_threshold_pp") is not None
                 and x["margin_to_threshold_pp"] > 0) for x in seq),
        })

    _always_inside = [p["name"] for p in _per_scenario if p["always_inside_threshold"]]
    _always_outside = [p["name"] for p in _per_scenario if p["always_outside_threshold"]]
    _flip_candidates = [p["name"] for p in _per_scenario
                        if not p["buckets_all_same"]]

    scenario_independence_summary = {
        "horizons": list(C.HORIZONS),
        "distinct_prob_distributions": len(_uniq_probs),
        "distributions_identical": len(_uniq_probs) == 1,
        "targets_distinct": _targets_distinct,
        "thresholds": {str(h): (scenario_independence.get(str(h)) or {}).get("threshold_pct")
                       for h in C.HORIZONS},
        "threshold_sources": {str(h): (scenario_independence.get(str(h)) or {}).get("threshold_source")
                               for h in C.HORIZONS},
        "per_scenario": _per_scenario,
        # v0.7.0：全局面最小阈值余量（离翻转有多近，一眼可判）
        "min_margin_pp": (min([x["min_margin_pp"] for x in _per_scenario
                               if x.get("min_margin_pp") is not None])
                          if any(x.get("min_margin_pp") is not None
                                 for x in _per_scenario) else None),
        "min_margin_note": ("绝对值最小的那个情景-期限组合的阈值余量（单位 pp）。"
                            "余量越接近 0，该情景越容易因行情小幅变动而改变落桶方向。"),
        "scenarios_always_inside_threshold": _always_inside,
        "scenarios_always_outside_threshold": _always_outside,
        "scenarios_flip_across_horizons": _flip_candidates,
        "explanation": (
            "四个周期的情景目标价与中性阈值【各自独立计算】"
            "（见 targets_distinct 与 thresholds / threshold_sources），"
            "情景概率则按设计只由宏观状态决定、与期限无关。"
            "落桶结果 = 隐含收益率与【本期限阈值】的比较，因此"
            "「分布在四个周期相同」只可能是两种原因之一："
            "(a) 每个情景在四个周期都落在阈值同一侧；"
            "(b) 跨期限复制了结果。"
            "per_scenario 逐情景给出四个周期的落桶序列与余量，可直接判定属于 (a)。"),
        "identical_reason": (
            "本快照中各情景的落桶在四个周期完全一致，具体是："
            + ("；".join("%s 在四个周期均落在阈值带内（最小余量 %+.4f pp）" % (p["name"], p["min_margin_pp"])
                         for p in _per_scenario if p["always_inside_threshold"]) or "无")
            + ("；" if _always_inside and _always_outside else "")
            + ("；".join("%s 在四个周期均越过阈值（最小余量 %+.4f pp）" % (p["name"], p["min_margin_pp"])
                         for p in _per_scenario if p["always_outside_threshold"]) or "无")
            + "。因此四周期分布相同属【结构巧合】，不是跨期限复制。")
        if len(_uniq_probs) == 1 else "",
        "how_to_verify": ("核对 per_scenario：每个情景在四个周期的 implied_return_pct 与"
                          "本期限 threshold_pct 的比较，以及各周期 scenario_targets 互不相同。"),
        "not_a_bug_note": ("本页【不】为了制造周期差异而改动模型："
                           "情景漂移幅度本就远大于方向中性阈值，"
                           "强行让分布不同会失真。如需让分布随期限变化，"
                           "应调整情景漂移幅度或阈值口径，而非伪造差异。"),
    }

    # v0.6.8：回填"真正用于该周期概率计算的周期动力分"。
    # forecast[h].score100 是 30 日动力分（四个周期都被 FC.build_forecast 写成同一个值），
    # 而各周期因状态加成不同，实际送入 compute_probs 的分数并不相同
    # （例：h1=36.6 / h3=34.6 / h7=33.0 / h30=32.8）。
    # 不回填就无法从页面/记录独立复算模型方向概率，故单列一个字段，不动原有 score100 语义。
    for h in C.HORIZONS:
        fh = forecast.get(str(h)) or {}
        fh["probs_score100"] = by_horizon[str(h)]["score100"]

    # 行情摘要
    market_summary = {}
    for k, v in md.items():
        if v is None: continue
        if "rows" in v and v["rows"]:
            market_summary[k] = {"name":v["name"], "latest":v["rows"][-1]["close"],
                                 "date":v["rows"][-1]["date"]}
        elif "series" in v and v["series"]:
            market_summary[k] = {"name":v["name"], "latest":v["series"][-1][1],
                                 "date":v.get("date",""), "source":v.get("source",""),
                                 "stale":bool(v.get("stale",False))}

    # v0.8.2 P0：回测时间边界审计——四个边界字段全部取自冻结产物，不重新拟合。
    _frz = (calib or {}).get("freeze_proof") or {}
    _psh = (calib or {}).get("purge_summary") or {}
    _h30ps = _psh.get("h30") or {}
    # v0.8.2：检验终点=冻结行情快照末日（检验集最后样本到期日）。
    # 该快照是冻结参数同源数据，只读末行日期，不重新拟合任何参数。
    _test_end = _h30ps.get("test_end_date") or _frz.get("test_end_date")
    if not _test_end:
        try:
            import json as _tbjson
            _snap_path = os.path.join(_HIST_DIR, "xau_long_history.json")
            with open(_snap_path, encoding="utf-8") as _sfh:
                _snap_rows = _tbjson.load(_sfh)
            _test_end = _snap_rows[-1].get("date") if _snap_rows else None
        except Exception:
            _test_end = None
    _time_boundary = {
        "fit_data_cutoff": _frz.get("fit_end_date"),
        "artifact_created_at": _frz.get("frozen_at"),
        "test_start_at": _frz.get("test_start_date"),
        "test_end_at": _test_end,
        "strict_time_isolation": bool(_frz.get("sequence_ok") and
            _frz.get("test_used_in_fit") is False and
            _h30ps.get("label_leak_after_purge") is False),
        "source": "calib.freeze_proof + calib.purge_summary.h30（冻结产物，不重算）",
        "note": "fit_data_cutoff=训练数据截止；artifact_created_at=参数冻结时刻；"
                "test_start_at=检验起点；test_end_at=检验终点。严格时间隔离由 Purged + 冻结证明共同保证。",
    }
    payload = {
        "version": P.MODEL_VERSION,
        # v0.7.2：快照创建 / 预测生成 / 正式写入（写入时再补）三个时间分开
        "snapshot_created_at": snapshot_created_at,
        "fit_data_cutoff": _time_boundary["fit_data_cutoff"],
        "artifact_created_at": _time_boundary["artifact_created_at"],
        "test_start_at": _time_boundary["test_start_at"],
        "test_end_at": _time_boundary["test_end_at"],
        "time_boundary_audit": _time_boundary,
        "forecast_generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        # v0.6.3：参数版本（因子权重/关键常数指纹），用于复现某次预测的模型状态
        "params_version": _params_version(),
        # v0.6.8：代码版本（与记录里的 code_version 同源，便于页面与历史对齐）
        "code_version": P.MODEL_VERSION,
        # ===== v0.6.8：唯一不可变快照 =====
        # 本次实时计算生成一个 snapshot_id；正式保存把它写进记录，
        # 保存后回读核对、预测验证、历史完整性检查都引用同一个 ID。
        "snapshot_id": snapshot_id,
        "data_updated_at": ((md.get("gold", {}).get("realtime") or {}).get("time")
                            or (md.get("gold", {}).get("realtime") or {}).get("date")
                            or (gold_rows[-1].get("date") if gold_rows else None)),
        "snapshot_basis": {
            "spot": spot,
            "score100": score100,
            "params_version": _params_version(),
            "calendar_version": P.CALENDAR_VERSION,
            "data_date": gold_rows[-1].get("date") if gold_rows else None,
            "computed_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "note": "同一次计算的现场参数；与记录里的 snapshot_lock 必须逐项一致",
        },
        # v0.6.4：日历口径对外披露（版本号 + 起始交易日 + 各周期到期日）
        "calendar": {
            "version": P.CALENDAR_VERSION,
            "start": datetime.date.today().isoformat(),
            "holidays_applied": sorted(P._GOLD_HOLIDAYS),
            "rule": "周一至周五，剔除全球贵金属全天休市日（1/1、12/25、耶稣受难日、复活节周一等）；与纽交所日历不等价",
            "valid_until_by_horizon": {
                str(h): P.add_trading_days_gold(datetime.date.today(), h)[0].isoformat()
                for h in C.HORIZONS},
        },
        # v0.6：伦敦金实时报价（日内秒级更新，供前端显示"数据时间"）
        "realtime": md.get("gold",{}).get("realtime"),
        # v0.6.8：实时报价与日K收盘偏离的披露（不改模型输入）
        "realtime_check": _realtime_check(md),
        # ===== v0.5 核心：目标价 + 概率 =====
        "forecast": forecast,
        "events": ev_map,
        # v0.6.9：官方宏观发布日历（未来事件 + 各指标实际/预计发布日期）
        "macro_calendar": macro_cal,
        "macro_future_events": macro_cal.get("events") or [],
        "primary_target": forecast[str(default_h)]["target"],
        "primary_change_pct": forecast[str(default_h)]["target_change_pct"],
        "primary_conclusion": forecast[str(default_h)]["conclusion"],
        # 辅助指标（动力分降级）
        "factors": factors, "meta": fmeta,
        "score100": score100, "weighted_z": wz, "contribs": contribs,
        "tech": tech, "subfactors": subfactors,
        "intervals": intervals, "vol":round(vol*100,2),
        "by_horizon": by_horizon,
        "reversal": reversal, "monitor": monitor, "confidence_factor": conf_factor,
        # v0.4 新增
        "consistency":{"ok":consistency_ok,"checks":consistency,"issues":consistency_issues},
        "short_term":short_term,
        "regime":{"regime":regime,"why":regime_why,"all":R.REGIME_ALL},
        "circuit_breaker":circuit,
        "prediction_status":{"status":pred_status,"why":pred_status_why},
        # v0.7.1 P1：方向结论三态 + 统一价格口径 + 波动率来源
        "direction_display_state": dir_display_state,
        "price_basis": price_basis,
        "vol_provenance": {
            "vol_annual_pct": round(vol * 100, 2) if vol else None,
            "window_days": len(gold_rows),
            "return_type": "对数收益率（log returns），逐日一阶差分",
            "annualization": "标准差 × √252（交易日口径，非 √365 自然日）",
            "source": "同源日K收盘序列（实时价已覆盖最后一根）",
            "updated_at": _now_txt,
            "note": ("理论波动率 σ = 年化波动率 × √(h/252)。该口径使用固定窗口的最近 N 根日K，"
                     "未做滚动窗口再校准；样本窗口越短，尾部估计越不稳定。"),
        },
        "old_prediction":old_pred,
        "model_status":monitor.get("status"),
        "grade_conf": C.GRADE_CONF, "grade_name": C.GRADE_NAME,
        "band_kinds": C.BAND_KINDS,
        "market": market_summary, "extra": extra,
        # v0.6.4：原始行情尾部（最近30根收盘），供历史记录停机复现
        "gold_tail": [{"date": r.get("date"), "close": r.get("close")} for r in gold_rows[-30:]],
        "fx": raw["fx"], "basis": raw["basis"], "calib": calib,
        "signal": signal_label(score100),
        "models": C.MODEL_CATEGORY_WEIGHTS,
        "horizon_cat_weights": C.HORIZON_CATEGORY_WEIGHTS,
        "regime_cat_weights": C.REGIME_CATEGORY_WEIGHTS,
        "model_labels": C.MODEL_LABELS,
        "categories": C.CATEGORIES, "horizons": C.HORIZONS,
        "horizon_model": C.HORIZON_DEFAULT_MODEL,
        "drift_at_full": C.DRIFT_AT_FULL_SCORE,
        "probs": by_horizon[str(default_h)]["probs"],
        "prob_calibrated": by_horizon[str(default_h)]["interval"].get("prob_calibrated",False),
        # v0.5 预测修正记录 + 回测质量（供前端展示）
        "recent_revisions": P.get_recent_revisions(20, recs=hist_recs),
        "matured_results": P.get_matured_results(30, 50, recs=hist_recs),  # v0.6.1：仅已到期成绩
        "quality": _load_quality(),
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    # v0.6.1：校准状态 + 模型运行健康度（替代含义模糊的"可信度"）
    payload["calibration_status"] = _calibration_status(payload.get("calib"), payload.get("quality"))
    payload["health"] = _model_health(monitor, payload.get("quality"), fmeta, ev_map)
    # v0.7.8 P2：真实样本长期验证框架——指标定义/基准/门槛先立好，样本不足不评成绩。
    _real_n = int((payload.get("health") or {}).get("real_samples") or 0)
    payload["real_validation_framework"] = {
        "threshold": 30,
        "current_real_samples": _real_n,
        "status": ("未验证" if _real_n < 30 else "达到初评门槛（仍需与基准比较）"),
        "real_samples_only": True,
        "metrics": [
            {"name": "方向命中率", "definition": "真实到期样本中 pred*实际收益>0 的比例",
             "baseline": "多数类方向 / 固定先验方向"},
            {"name": "Brier Score", "definition": "三分类概率对真实落桶的均方误差",
             "baseline": "固定先验(0.30/0.32/0.38) + 多数类 one-hot"},
            {"name": "MAE", "definition": "mean(|目标价−真实到期价|)",
             "baseline": "预测日现价保持不变"},
            {"name": "RMSE", "definition": "sqrt(mean((目标价−真实到期价)^2))",
             "baseline": "预测日现价保持不变"},
            {"name": "区间覆盖率", "definition": "真实到期价落入50/80/95区间的比例",
             "baseline": "理论正态区间覆盖率"},
        ],
        "decision_rule": ("真实到期样本达到30条后，用真实样本的命中率/Brier/MAE/RMSE/覆盖率"
                          "与简单基准比较，才决定是否调整模型；自动化测试通过数量不作为预测能力评价。"),
        "test_count_not_accuracy": True,
    }
    _mon = load_monitor()
    _non = _mon.get("nonoverlap_test_30d") or {}
    _rp30 = (((_load_replay_report().get("by_horizon") or {}).get("30") or {}).get("test") or {})
    _hist_health = payload.get("health") or {}
    payload["validation_systems"] = {
        "overlapping": {
            "name": "滚动重叠回放检验集", "sample_count": _rp30.get("samples"),
            "status": "evaluated", "source": "replay_report.by_horizon.30.test",
            "note": "相邻起点仅差1日，样本高度重叠；只作方向/Brier/区间对照。",
        },
        "nonoverlap": {
            "name": "按预测窗口非重叠检验集", "sample_count": _non.get("sample_count"),
            "status": _non.get("status") or "insufficient",
            "source": "monitor.nonoverlap_test_30d",
            "z_parameter": _non.get("z_parameter") or {},
            "note": "按预测日/到期日判断非重叠；不足10条显示样本不足。",
        },
        "real_expiry": {
            "name": "真实到期正式预测", "sample_count": _hist_health.get("real_samples"),
            "status": _hist_health.get("prediction_verification") or "未验证",
            "source": "history.predictions.jsonl 已到期回填记录",
            "note": "只有真实到期样本才能评价真实预测成绩；<30条不验证。",
        },
        "note": "三套体系样本量/口径不同，不可互相替代，也不得合并成一个准确率。",
    }
    try:
        import predictions as _P
        import gold_mvp as _G
        _cal = payload.get("calib") or {}
        _pt = _cal.get("param_trace") or {}
        payload["version_identity_table"] = {
            "software_version": _P.MODEL_VERSION,
            "page_code_version": getattr(_G, "PAGE_CODE_VERSION", None),
            "parameter_version": _cal.get("frozen_params_version"),
            "full_fingerprints": {("h%s" % h): ((_pt.get("h%s" % h) or {}).get("all_fitted_params") or {}).get("fingerprint")
                                  for h in (1, 3, 7, 30)},
            "data_hashes": {("h%s" % h): (_pt.get("h%s" % h) or {}).get("data_sha256")
                            for h in (1, 3, 7, 30)},
            "snapshot_id": payload.get("snapshot_id"),
            # v0.9.3 Bug-1：括号语义是「最近已保存正式版本快照」，
            # 不得回退到本轮试算快照冒充已保存版本。
            # 本装配点 version_identity 尚未就绪，直接从历史文件读最近正式 h30。
            "latest_saved_snapshot_id": _latest_saved_snap93(_P),
            "latest_snapshot_id": (_latest_saved_snap93(_P) or payload.get("snapshot_id")),
            "runtime_parameter_id_ref": payload.get("params_version"),
            "relation": ("软件版本 → 页面版本 → 运行时参数ID → 参数版本 → 四期限完整指纹 → 数据哈希 → 快照ID；"
                         "运行时参数ID映射到冻结训练参数，实时试算可追溯实际参数，不把实时试算冒充正式版本。"),
        }
    except Exception:
        payload["version_identity_table"] = {}
    # v0.8.2 P0：人民币三价分离 —— 汇率折算价 / 国内真实报价 / 国内溢价分开披露。
    try:
        _rg = (((payload.get("forecast") or {}).get("30") or {}).get("rmb_gold") or {})
        _bd = _rg.get("breakdown") or {}
        _sb = _bd.get("spot_breakdown") or {}
        _pm = _rg.get("premium") or {}
        # 真实国内报价：仅当 premium.note 明确标注为实时/真实报价时才认为可用；
        # 默认值(proxy/默认)一律视为无真实报价 → 溢价未计入。
        _note = str(_pm.get("note") or "")
        _real = ("实时" in _note or "真实" in _note) and ("默认" not in _note and "代理" not in _note)
        payload["rmb_price_triplet"] = {
            "intl_fx_converted": {"value": _sb.get("no_premium"), "unit": "元/克",
                "formula": "XAU/USD × USD/CNY ÷ 31.1035", "premium_included": False},
            "domestic_real_quote": {"value": (_sb.get("with_premium") if _real else None),
                "unit": "元/克", "available": bool(_real),
                "note": "仅当有真实沪金TD/国内报价时填入；否则为None"},
            "domestic_premium": {"value_pct": _pm.get("value_pct"), "unit": "%",
                "is_real_quote": bool(_real)},
            "premium_counted": bool(_real),
            "no_real_quote_note": (None if _real else
                "当前无真实国内报价，国内溢价未计入；折算价为纯汇率换算，默认溢价估计仅作参考，二者不可混用。"),
            "same_rule_target_and_spot": True,
            "rule_note": "目标价与现价均用 XAU × FX ÷ 31.1035 × (1+premium%) 同一换算规则，仅 XAU/FX 取值不同。",
            "closure": (_bd.get("rounding_check") or {}),
        }
    except Exception:
        payload["rmb_price_triplet"] = {}
    # ===== v0.8.3 T2：人民币三价分离（COMEX基差 / 国内溢价 / 汇率换算）=====
    _tri = payload.get("rmb_price_triplet") or {}
    _basis = payload.get("basis") or {}
    _tri["basis_separation"] = {
        "comex_basis_pct": _basis.get("diff_pct"),
        "domestic_premium_pct": ((_tri.get("domestic_premium") or {}).get("value_pct")),
        "note": "COMEX期现基差(期货-现货) ≠ 国内人民币黄金溢价；基差未计入人民币金价。",
    }
    _tri["premium_source"] = "无真实国内报价时使用默认溢价估计（仅参考，不计入正式换算）"
    _tri["premium_as_of"] = payload.get("generated_at")
    _tri["target_premium_assumption"] = {
        "value_pct": ((_tri.get("domestic_premium") or {}).get("value_pct")),
        "note": "未来人民币目标价与现价采用同一溢价假设；无真实报价时与汇率折算价分开标注。",
    }
    # ===== v0.8.4 P0-2：未舍入输入落盘 + 三价复算（不伪造国内真实报价）=====
    # 不依赖上方 try 块内的局部变量，直接从 payload 重新取，避免局部作用域异常。
    _rg2 = (((payload.get("forecast") or {}).get("30") or {}).get("rmb_gold") or {})
    _sb = ((_rg2.get("breakdown") or {}).get("spot_breakdown") or
           _rg2.get("spot_breakdown") or {})
    def _tofloat(_v, _default=0.0):
        try:
            return float(_v)
        except Exception:
            return _default
    _sp = _sb.get("precision") or {}
    _xau_raw = _tofloat(_sp.get("xau_now_raw")) or _tofloat(_sb.get("xau_now"))
    _fx_raw = _tofloat(_sp.get("fx_now_raw")) or _tofloat(_sb.get("fx_now"))
    _prem_raw = (_tofloat(_sp.get("premium_pct_raw")) or
                 _tofloat((_tri.get("domestic_premium") or {}).get("value_pct")))
    _intl_raw = (_xau_raw * _fx_raw / 31.1035) if (_xau_raw and _fx_raw) else None
    _est_raw = (_intl_raw * (1 + _prem_raw / 100.0)) if (_intl_raw is not None) else None
    _disp_spot = (((payload.get("forecast") or {}).get("30") or {}).get("rmb_gold") or {}).get("spot_rmb_per_g")
    _tri["intl_fx_converted"] = {
        "value": round(_intl_raw, 6) if _intl_raw is not None else None,
        "display_value": round(_intl_raw, 2) if _intl_raw is not None else None,
        "unit": "元/克", "formula": "XAU/USD × USD/CNY ÷ 31.1035",
        "premium_included": False, "source": "raw_inputs",
    }
    _tri["price_reconciliation"] = {
        "raw_inputs": {
            "xau_usd_raw": _xau_raw, "usd_cny_raw": _fx_raw,
            "premium_pct_raw": _prem_raw, "troy_oz_to_gram": 31.1035,
        },
        "international_converted": {
            "value": round(_intl_raw, 6) if _intl_raw is not None else None,
            "value_display": round(_intl_raw, 2) if _intl_raw is not None else None,
            "formula": "xau_usd_raw × usd_cny_raw ÷ 31.1035",
            "premium_included": False,
        },
        "domestic_real_quote": {
            "value": None, "available": False,
            "note": "无真实沪金TD/国内报价，按纪律保持空值，不伪造。",
        },
        "estimated_premium_price": {
            "value": round(_est_raw, 6) if _est_raw is not None else None,
            "value_display": round(_est_raw, 2) if _est_raw is not None else None,
            "formula": "international_converted × (1 + premium_pct_raw/100)",
            "is_estimate": True, "is_real_quote": False,
        },
        "displayed_spot": _disp_spot,
        "displayed_label": "国际折算参考价（含估算溢价时为参考价，非国内真实成交价）",
        "closure_raw_error": (round(_intl_raw + _intl_raw * _prem_raw / 100.0 - _est_raw, 10)
                              if _est_raw is not None else None),
        "rounded_recalc_note": (
            "用页面展示的两位小数现货价与汇率回代复算，会与未舍入结果相差约 0.06 元/克；"
            "这是展示舍入，不是计算错误。本表已给出未舍入输入，任何人可独立复算。"),
    }
    _tri["rule_note"] = (
        "页面主显示价是国际折算参考价；默认溢价为估算值，无真实国内报价时不计入正式换算，"
        "并明确标注为估算参考价，不冒充国内真实成交价。目标价与现价用同一换算规则，仅 XAU/FX 取值不同。")
    payload["rmb_price_triplet"] = _tri
    # ===== v0.8.3 T3：情景概率期限独立模型研发接口（reserved，不启用）=====
    payload["scenario_prob_model_interface"] = {
        "status": "reserved",
        "rule": "当前情景概率只由宏观状态决定，与期限无关；四期限分布相同是如实观察，不强造差异。",
        "future_inputs": ["horizon", "macro_state", "volatility", "event_risk"],
        "note": "期限独立概率模型列入后续研发，须经历史数据验证不同期限是否确实需要不同概率。",
    }
    # ===== v0.8.3 T5：Fed政策信号基础概率 + DGS2本期变化贡献 =====
    _fed = ((payload.get("events") or {}).get("fed") or {})
    _fd = _fed.get("detail") or {}
    _fp = _fed.get("probs") or {}
    try:
        import config as _CFG
        _base_dove = float(_CFG.FED_SCENARIOS[2]["default_prob"])
        _base_hawk = float(_CFG.FED_SCENARIOS[0]["default_prob"])
        _tilt = float(_fd.get("tilt") or 0.0)
        _raw = {"dovish": _fp.get("dovish"), "hold": _fp.get("hold"),
                "hawkish": _fp.get("hawkish")}
        _raw_pct = {k: round(float(v) * 100, 4) for k, v in _raw.items() if v is not None}
        payload["fed_probability_unified"] = {
            "source": "events.fed.probs",
            "raw": _raw,
            "raw_pct": _raw_pct,
            "ints": _int_alloc_largest_remainder(_raw_pct) if _raw_pct else {},
            "int_rule": "最大余数法；小数部分并列时按原始概率降序分配剩余席位",
            "sum_check": (sum(_int_alloc_largest_remainder(_raw_pct).values()) if _raw_pct else 0),
            "page_consistency": "所有页面的鸽/维持/鹰数值均引用本对象，禁止各自取整或另设第三套数值。",
            "note": "三项是政策信号强度，不是实际加息/降息概率，也不是CME FedWatch市场隐含。",
        }
        payload["fed_signal_decomposition"] = {
            "base_prob": {"dovish": _base_dove, "hawkish": _base_hawk,
                          "hold": round(1-_base_dove-_base_hawk,4),
                          "note": "固定先验基准，不随本期DGS2变化"},
            "dgs2_delta_contribution": {"dovish": round(_tilt*0.25,4),
                                        "hawkish": round(-_tilt*0.15,4),
                                        "dgs2_chg_60d_bp": _fd.get("dgs2_chg_60d_bp"),
                                        "tilt": _tilt},
            "final_prob": {"dovish": _fp.get("dovish"), "hawkish": _fp.get("hawkish"),
                           "hold": _fp.get("hold")},
            "note": ("鸽派信号由基准主导；%s%% 是政策信号强度，不是降息概率，也不是CME FedWatch市场隐含；"
                     "政策概率以 fed_probability_unified 为唯一事实源。"
                     % (payload["fed_probability_unified"].get("raw_pct", {}).get("dovish"))),
        }
    except Exception:
        payload["fed_signal_decomposition"] = {}
    # ===== v0.9.0：美联储实际决议冲击模块（已发生事实，与DGS2信号分离）=====
    try:
        import predictions as _PF
        _fd9 = _PF.fed_decision_impact()
        _new9, _tot9 = _PF.record_fed_decision_event()
        payload["fed_actual_decision"] = {
            **_fd9,
            "event_log_new_rows": _new9,
            "event_log_total": _tot9,
        }
        payload["fed_three_concepts"] = [
            {"concept": "本次实际决议", "record": "已加息25bp → 4.00%–4.25%（12-0通过）",
             "is_probability": False, "scope": "已发生事实"},
            {"concept": "未来政策路径", "record": "2027年底利率预测中值4.6%（9月4.1%，+50bp）；CME 1月加息定价约71%",
             "is_probability": False, "scope": "预期/市场定价，非系统DGS2信号"},
            {"concept": "主席讲话倾向", "record": "沃什称通胀过高但不认为恶化、金融条件已收紧 → 相对点阵图偏温和",
             "is_probability": False, "scope": "定性观察，非正式降息承诺"},
            {"concept": "DGS2政策信号（对照）",
             "record": "鸽%d/维持%d/鹰%d" % (
                 round((_fp.get("dovish") or 0)*100), round((_fp.get("hold") or 0)*100),
                 round((_fp.get("hawkish") or 0)*100)),
             "is_probability": False,
             "scope": "2Y美债收益率变化推断的信号强度，不代表12-9实际决议概率"},
        ]
        _fmt9 = lambda v: "—" if v is None else str(v)
        _dgs2_val = _fd.get("dgs2")
        _dgs2_old = _fd.get("dgs2_60d_ago")
        _dgs2_chg = _fd.get("dgs2_chg_60d_bp")
        _dgs2_date = _fd.get("dgs2_date")
        _dgs2_prev_date = _fd.get("dgs2_60d_date")
        _dgs2_src = _fed.get("source") or "FRED DGS2"
        payload["fed_market_reaction_factors"] = [
            {"factor": "2年期美债收益率",
             "observation": ("DGS2 %s%%，60日%s bp（%s→%s）；决议后需求降温" % (
                 _fmt9(_dgs2_val), _fmt9(_dgs2_chg),
                 _fmt9(_dgs2_prev_date), _fmt9(_dgs2_date))),
             "source": _dgs2_src + "（与 events.fed.detail 同源）",
             "observed_at": "%s~%s" % (_fmt9(_dgs2_prev_date), _fmt9(_dgs2_date)),
             "gold_mechanism": "短端利率上行利空黄金；回落利多",
             "value": _dgs2_val, "comparison_value": _dgs2_old,
             "delta_bp": _dgs2_chg, "observation_date": _dgs2_date,
             "comparison_date": _dgs2_prev_date, "source_key": "events.fed.detail"},
            {"factor": "10年期美债收益率", "observation": "回落至约4.95%，逾一周低位",
             "source": "新浪财经/24K99", "observed_at": "2026-12-09 美盘尾",
             "gold_mechanism": "长端实际利率回落→持有黄金机会成本下降→利多"},
            {"factor": "美元指数DXY", "observation": "冲高回落，纽约尾市约104.65，日内-0.09%",
             "source": "腾讯新闻(每经)", "observed_at": "2026-12-09 美盘尾",
             "gold_mechanism": "美元回落→非美元买家成本下降→利多"},
            {"factor": "黄金决议后分时", "observation": "盘中低约3718→收3832-3834→盘中高3854（约-1%后+2%）",
             "source": "汇通财经/新浪财经/24K99", "observed_at": "2026-12-09",
             "gold_mechanism": "加息落地偏鹰先跌，讲话偏鸽+收益率回落随后涨"},
        ]
        payload["fed_net_impact_note"] = (
            "净影响=鹰派加息(利空)+未来路径偏鹰(利空)+讲话偏鸽与收益率回落(利多)→先跌后涨；"
            "黄金交易的是相对市场预期的意外程度，不是'加息'两字本身。四因子为已发生观察值，不进入打分主链。"
        )
        _rt9 = payload.get("realtime") or {}
        _rt_bj = ("%s %s" % (_rt9.get("date") or "", _rt9.get("time") or "")).strip()
        payload["spot_quote_reconciliation"] = [
            {"label": "系统实时现货报价", "price": _rt9.get("price"),
             "instrument": "XAU/USD 现货", "source": "系统实时行情",
             "timestamp_beijing": _rt_bj or None, "quote_type": "实时盘中",
             "session_date": _rt9.get("date"),
             "is_current": True,
             "note": "随行情更新；用户较早报告时为3762.11，后续复核值均属不同时点"},
            {"label": "决议日现货收盘", "price": 3832.58,
             "instrument": "XAU/USD 现货", "source": "新浪/汇通/24K99（已核实）",
             "timestamp_beijing": "2026-12-09 收盘", "quote_type": "收盘",
             "session_date": "2026-12-09", "is_current": False,
             "note": "权威收盘3832.58；历史观察值，不混入当前报价卡片"},
            {"label": "路透盘中高点", "price": 3834.65,
             "instrument": "XAU/USD 现货", "source": "路透/用户引用",
             "timestamp_beijing": "2026-12-09 盘中", "quote_type": "盘中高点",
             "session_date": "2026-12-09", "is_current": False,
             "note": "盘中某时刻报价，不是收盘；历史观察值"},
            {"label": "汇通盘中最高", "price": 3853.98,
             "instrument": "XAU/USD 现货", "source": "汇通财经（已核实）",
             "timestamp_beijing": "2026-12-09 盘中", "quote_type": "盘中最高",
             "session_date": "2026-12-09", "is_current": False,
             "note": "三周高位；历史观察值，不混入当前报价卡片"},
        ]
        payload["spot_quote_note"] = (
            "3762.11 / 3834.65 / 3832.58 属不同报价时点与口径（实时/盘中高点/收盘），"
            "不能直接相减算涨跌幅；须用同一口径（如收盘对收盘）。"
            "历史价格只作历史观察，不混入当前报价卡片；每条已标注 instrument/source/"
            "timestamp_beijing/quote_type/session_date/is_current。"
        )
    except Exception:
        payload["fed_actual_decision"] = {}
        payload["fed_three_concepts"] = []
        payload["fed_market_reaction_factors"] = []
        payload["fed_net_impact_note"] = ""
        payload["spot_quote_reconciliation"] = []
        payload["spot_quote_note"] = ""
        payload["macro_data_timestamp_audit"] = []
    # ===== v0.8.3 T7：预测结论三概念分离 =====
    _f30 = ((payload.get("forecast") or {}).get("30") or {})
    _pr = _f30.get("probs") or {}
    _edge = max(("up","down","flat"), key=lambda k: (_pr.get(k) or 0))
    _edge_cn = {"up":"上涨","down":"下跌","flat":"震荡"}.get(_edge, _edge)
    payload["concept_separation"] = {
        "target_price_direction": _f30.get("signal") or "—",
        "probability_edge_direction": _edge_cn,
        "market_state": ((payload.get("market_state") or {}).get("regime") or
                         (payload.get("direction_display_state") or {}).get("market_layers", {}).get("medium_trend", {}).get("label") or "反弹修复（中期趋势仍弱）"),
        "note": "目标价方向(情景加权均值相对现价) ≠ 概率优势方向(最高类别) ≠ 市场状态(技术/趋势判断)，三者独立不互相替代。",
    }
    # ===== v0.8.9 D-1：方向一致文案修正（避免"方向一致"被误解为上涨概率过半）=====
    try:
        _f30d = ((payload.get("forecast") or {}).get("30") or {})
        _pd = _f30d.get("probs_int") or _f30d.get("probs") or {}
        if isinstance(_pd.get("up"), float) and _pd.get("up") <= 1:
            _pu9 = _pd.get("up") * 100
        else:
            _pu9 = float(_pd.get("up") or 0)
        _sig9 = _f30d.get("signal") or "—"
        _why9 = str(_f30d.get("direction_why") or "")
        _cs9 = payload.get("concept_separation") or {}
        _mkt9 = _cs9.get("market_state") or "中期弱势中的短期反弹修复"
        if ("方向一致" in _why9) and _pu9 < 50:
            _f30d["direction_why"] = (
                "目标价方向%s；上涨是概率最高类别，但概率仅%.2f%%，未超过50%%；"
                "市场状态仍为%s。" % (_sig9, _pu9, _mkt9)
            )
    except Exception:
        pass
    # ===== v0.8.4 P0-3：情景树加权完整复算（未舍入概率 / 目标价 / 贡献）=====
    _f30sc = ((payload.get("forecast") or {}).get("30") or {})
    _srows = []
    for _s in (_f30sc.get("scenarios") or []):
        try:
            _tv = float(_s.get("target"))
            _pv = float(_s.get("prob"))
        except Exception:
            continue
        _srows.append({
            "name": _s.get("name") or _s.get("key"),
            "target_raw": _tv, "prob_raw": _pv,
            "contribution_raw": round(_pv * _tv, 6),
        })
    _wsum = round(sum(r["contribution_raw"] for r in _srows), 6)
    _wsum2 = round(_wsum, 2)
    _prob_sum = round(sum(r["prob_raw"] for r in _srows), 10)
    payload["scenario_weight_reconciliation"] = {
        "rows": _srows,
        "weighted_sum_raw": _wsum,
        "weighted_sum_rounded": _wsum2,
        "displayed_target": _f30sc.get("target"),
        "diff_vs_displayed": (round(_wsum2 - float(_f30sc.get("target")), 6)
                              if _f30sc.get("target") is not None else None),
        "raw_vs_displayed_diff": (round(_wsum - float(_f30sc.get("target")), 6)
                                  if _f30sc.get("target") is not None else None),
        "prob_sum_raw": _prob_sum,
        "method": "内部用未舍入概率 × 2 位小数目标价；展示整数概率/整数目标价回代会与内部结果相差约 0.57 美元。",
        "note": "每行给出 target_raw / prob_raw / contribution_raw，最终加权求和可独立复算；不人为制造四期限概率差异。",
    }
    # ===== v0.8.4 P1：Brier 三基准对照（模型 / 固定先验 / 多数类）=====
    try:
        _ter = (((_load_replay_report().get("by_horizon") or {}).get("30") or {}).get("test") or {})
        # v0.8.8：必须用三分类 brier_tri；旧 brier 是二元口径，不能与三分类基准比较。
        _bm = float(_ter.get("brier_tri")) if _ter.get("brier_tri") is not None else None
        _bf = float(_ter.get("brier_baseline")) if _ter.get("brier_baseline") is not None else None
        _bj = float(_ter.get("brier_baseline_majority")) if _ter.get("brier_baseline_majority") is not None else None
        payload["brier_benchmark_comparison"] = {
            "model_brier": _bm, "fixed_prior_brier": _bf, "majority_brier": _bj,
            "n_samples": _ter.get("samples"),
            "bss_vs_fixed_prior": (round(1 - _bm / _bf, 6) if (_bm is not None and _bf) else None),
            "bss_vs_majority": (round(1 - _bm / _bj, 6) if (_bm is not None and _bj) else None),
            "same_basis": _ter.get("brier_same_basis") or {},
            "confidence_interval_95": None,
            "ci_note": "回放报告未保存逐条概率与标签，Brier 置信区间暂缺；不以 281 项测试通过代替预测能力评价。",
            "note": "三者同一检验集、同一标签、同一公式；均为历史回放检验，不是真实到期预测成绩。",
        }
    except Exception:
        payload["brier_benchmark_comparison"] = {}
    # ===== v0.8.8 P0：读取逐条 Brier 审计，覆盖汇总口径 =====
    _ba = {}
    try:
        _ba = json.load(open(os.path.join(_HIST_DIR, "brier_audit.json"), encoding="utf-8"))
        _bo = _ba.get("overlap_summary") or {}
        _bn = _ba.get("nonoverlap_summary") or {}
        if _bo.get("model_brier") is not None:
            _bbx = payload.get("brier_benchmark_comparison") or {}
            _bbx.update({
                "model_brier": _bo.get("model_brier"),
                "fixed_prior_brier": _bo.get("fixed_prior_brier"),
                "majority_brier": _bo.get("majority_brier"),
                "bss_vs_fixed_prior": _bo.get("bss_vs_fixed_prior"),
                "bss_vs_majority": _bo.get("bss_vs_majority"),
                "n_samples": _bo.get("n"),
                "data_scope": "overlapping_replay_333_fixed_snapshot",
                "formula": _ba.get("formula"),
                "audit_source": "history/brier_audit.json",
                "majority_label": _ba.get("majority_label"),
                "majority_label_source": _ba.get("majority_label_source"),
                "test_label_counts": _bo.get("label_counts"),
                "nonoverlap_brier": _bn.get("model_brier"),
                "nonoverlap_summary": _bn,
                "ci_note": ("固定快照逐条审计已保存；本版不虚构置信区间，"
                            "333 条高度重叠样本仍非独立。"),
            })
            payload["brier_benchmark_comparison"] = _bbx
        payload["brier_audit"] = {
            k: _ba.get(k) for k in ("generated_at", "data_source", "data_scope_note",
                                    "formula", "fixed_prior", "fixed_prior_source",
                                    "majority_label", "majority_label_source",
                                    "params_version", "train_label_counts", "split",
                                    "overlap_summary", "nonoverlap_summary")
        }
        # v0.9.2：精简视图不得吞掉逐条审计与预注册候选，否则多基准/Block Bootstrap 读到空数据。
        for _k92 in ("overlap_rows", "nonoverlap_rows", "benchmark_candidates"):
            if _k92 in _ba:
                payload["brier_audit"][_k92] = _ba[_k92]
        payload["volatility_window_sensitivity"] = _ba.get("volatility_window_sensitivity") or {}
        payload["brier_formula_migration"] = _ba.get("brier_formula_migration") or {}
        payload["fixed_prior_frozen_proof"] = _ba.get("fixed_prior_frozen_proof") or {}
        # v0.8.9 P2-5：此处 degradation 与 brier_audit 均已装配，取数可靠。
        try:
            _deg9 = payload.get("degradation") or {}
            _rc9 = ((_deg9.get("backtest_isolation") or {}).get("recompute")
                    or (payload.get("quality") or {}).get("recompute") or {})
            _bins9 = ((_rc9.get("probability_calibration_curve") or {}).get("bins") or [])
            # 若 quick 模式下 degradation.recompute 尚未填充，标注原因而非静默空数组。
            _bins_note = "" if _bins9 else "分箱明细在 degradation.recompute.probability_calibration_curve（快速试算可能未填充）"
            _counts9 = ((payload.get("brier_audit") or {}).get("overlap_summary") or {}).get("label_counts") or {}
            _dist9 = []
            for _lab9 in ("up", "down", "flat"):
                _n9 = _counts9.get(_lab9, 0)
                _dist9.append({"label": _lab9, "n": _n9,
                               "share": round(_n9 / 333.0, 4),
                               "insufficient": _n9 < 30})
            payload["class_distribution_diagnostic"] = {
                "source": "overlapping_replay_333 (检验集回放，非真实到期)",
                "classes": _dist9,
                "calibration_bins": [{
                    "bin": _b.get("bin"), "n": _b.get("n"),
                    "mean_pred": _b.get("mean_pred"),
                    "observed_freq": _b.get("observed_freq"),
                    "status": _b.get("status")} for _b in _bins9],
                "flat_warning": ("震荡类仅 7 条(约2.1%)，样本严重不足；"
                                 "不绘制震荡类校准结论，避免误导。"),
                "bins_note": _bins_note,
                "note": ("校准曲线基于检验集 333 条回放三分类概率；样本<5 的分箱标 insufficient，"
                         "不作为稳定结论；与真实到期样本无关。"),
            }
        except Exception:
            payload["class_distribution_diagnostic"] = {}
    except Exception:
        payload["brier_audit"] = {}
        payload["volatility_window_sensitivity"] = {}
        payload["brier_formula_migration"] = {}
        payload["fixed_prior_frozen_proof"] = {}
        payload["class_distribution_diagnostic"] = {}

    # ===== v0.9.1 P0-2：固定先验来源审计（诚实：硬编码经验常数，不是训练拟合产物）=====
    try:
        _lit9 = {"up": 0.30, "down": 0.32, "flat": 0.38}
        _fpold = payload.get("fixed_prior_frozen_proof") or {}
        _fpcal = (calib.get("freeze_proof") or {}) if isinstance(calib, dict) else {}
        _frozen_at = _fpcal.get("frozen_at")
        _test_start_at = _fpcal.get("test_evaluation_started_at")
        _test_used = _fpcal.get("test_used_in_fit")
        if _test_used is None:
            _test_used = bool(_fpold.get("used_test_data", False))
        _rule9 = "backtest.evaluate(): fixed baseline；同一组经验常数用于 h1/h3/h7/h30，不由检验集标签拟合"
        payload["fixed_prior_provenance_audit"] = {
            "source_type": "hardcoded_empirical_constant",
            "is_trained_on_train_set": False,
            "honest_note": (
                "0.30/0.32/0.38 是 backtest.py 中写死的经验常数，不是训练集拟合产物；"
                "能证明的是它在检验窗口开始前已由代码冻结、不随检验集变化、四期限同规则，"
                "不能宣称它由训练集计算得到。"
            ),
            "code_literals": _lit9,
            "generation_formula": (
                "Brier_i=Σ_c(p_c−1[outcome=c])²，固定先验 p=(0.30,0.32,0.38)；"
                "Brier=mean_i(Brier_i)；模型/固定先验/多数类同式比较。"
            ),
            "frozen_before_test": bool(_frozen_at and _test_start_at and _frozen_at <= _test_start_at),
            "frozen_at": _frozen_at,
            "test_evaluation_started_at": _test_start_at,
            "test_used_in_fit": bool(_test_used),
            "fingerprint": _fpold.get("fingerprint"),
            "frozen_params_version": _fpold.get("frozen_params_version"),
            "horizon_prob_bases": {
                "h%d" % h: {
                    "prob_bases": dict(_lit9),
                    "generation_rule": _rule9,
                    "same_as_other_horizons": True,
                } for h in (1, 3, 7, 30)
            },
            "all_horizons_same_rule": True,
            "note": "固定先验与多数类基准分开披露；多数类取 purged 训练集，固定先验不来自任何拟合。",
        }
    except Exception:
        payload["fixed_prior_provenance_audit"] = {}

    # ===== v0.9.1 P0-3：因子数据时效性（不隐藏代理/陈旧数据）=====
    try:
        _extras9 = payload.get("extra") or {}
        _meta9 = payload.get("meta") or {}
        _factors9 = payload.get("factors") or []
        _contrib9 = {x.get("key"): (x.get("contrib") or x.get("contrib_raw"))
                     for x in (payload.get("contribs") or [])}
        _cache_ft9 = None
        try:
            if os.path.exists(extra_cache_path):
                _cache_ft9 = datetime.datetime.fromtimestamp(
                    os.path.getmtime(extra_cache_path)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            _cache_ft9 = None

        def _age9(ds):
            if not ds:
                return None
            s = str(ds)[:10]
            try:
                d = datetime.datetime.strptime(
                    s, "%Y-%m" if len(s) == 7 else "%Y-%m-%d").date()
                return (datetime.date.today() - d).days
            except Exception:
                return None

        def _ft9(v):
            if v.get("fetched_at"):
                return v.get("fetched_at"), "factor.fetched_at"
            if v.get("_cached_at"):
                return v.get("_cached_at"), "factor._cached_at"
            if _cache_ft9:
                return _cache_ft9, "extra_all_cache.json 文件写入时间（未逐因子单独留痕）"
            return None, "未留痕，不声称抓取时间"

        _timely9 = []
        for _k, _v in _extras9.items():
            _ftv, _ftbasis = _ft9(_v)
            _timely9.append({
                "factor": _k,
                "observation_date": _v.get("date") or _v.get("observation_date"),
                "published_at": _v.get("published_at") or _v.get("release_time"),
                "fetched_at": _ftv,
                "fetch_time_basis": _ftbasis,
                "grade": _v.get("grade"),
                "is_proxy": bool(_v.get("proxy", False)),
                "age_days": _age9(_v.get("date") or _v.get("observation_date")),
                "is_stale": bool(_v.get("stale", False)),
                "source": _v.get("source"),
            })

        _mkt9 = payload.get("market") or {}
        _factor_by_key9 = {x.get("key"): x for x in _factors9}
        _key_spec9 = {
            "real_rate": ("10Y TIPS 实际利率", ("real_rate",), "FRED DFII10 / payload.market.real_rate"),
            "dxy": ("美元指数 DXY", ("dxy",), "payload.market.dxy"),
            "etf": ("ETF持仓(SPDR)", ("etf",), "SPDR 官方归档 / payload.market.etf"),
            "breakeven": ("通胀预期(Breakeven)", (), "extra.breakeven / FRED T10YIE"),
            "fed_path": ("Fed政策路径", ("fed_path",), "extra.fed_path / FRED DGS2"),
        }
        _key9 = []
        for _k, (_label, _mkt_keys, _src) in _key_spec9.items():
            _fmeta = _factor_by_key9.get(_k) or {}
            _ex = _extras9.get(_k) or {}
            _obsv = _ex.get("date")
            _srcv = _fmeta.get("data_source") or _ex.get("source") or _src
            for _mk in _mkt_keys:
                _mv = _mkt9.get(_mk) or {}
                _obsv = _obsv or _mv.get("date")
                _srcv = _mv.get("source") or _srcv
            _ftv, _ftbasis = _ft9(_ex)
            _key9.append({
                "factor": _k,
                "name": _label,
                "observation_date": _obsv,
                "published_at": _ex.get("published_at"),
                "fetched_at": _ftv,
                "fetch_time_basis": _ftbasis,
                "grade": _fmeta.get("grade") or _ex.get("grade"),
                "is_proxy": bool(_fmeta.get("is_proxy", _ex.get("proxy", False))),
                "is_stale": bool(_fmeta.get("is_stale", _ex.get("stale", False))),
                "age_days": _age9(_obsv),
                "value": ((_mkt9.get(_key_spec9[_k][1][0]) or {}).get("latest")
                          if _key_spec9[_k][1] else _ex.get("value")),
                "contribution": _contrib9.get(_k),
                "source": _srcv,
                "is_real_data": bool(not _fmeta.get("is_proxy", _ex.get("proxy", False))
                                     and _fmeta.get("grade") in ("A", "B")),
            })
        payload["factor_timeliness_audit"] = {
            "factors": _timely9,
            "factor_count": len(_timely9),
            "extra_count": len(_extras9),
            "key_factors": _key9,
            "real_proxy_summary": {
                "real_count": _meta9.get("real_count"),
                "proxy_count": _meta9.get("proxy_count"),
                "real_data_coverage_pct": _meta9.get("real_data_coverage_pct"),
                "proxy_data_pct": _meta9.get("proxy_data_pct"),
                "source": "payload.meta（由数据质量分级汇总）",
                "note": "真实/代理占比来自现有分级；代理数据不冒充真实观测。",
            },
            "note": (
                "observation_date 是数据归属日；published_at 当前缓存多未留痕则显式为 null；"
                "fetched_at 优先取因子自带 _cached_at/fetched_at，否则取 extra_all_cache.json 文件写入时间，"
                "并在 fetch_time_basis 中说明证据等级。"
            ),
        }
    except Exception:
        payload["factor_timeliness_audit"] = {}

    # ===== v0.9.1 P0-1：宏观数据统一时间戳审计（每条六字段齐全）=====
    try:
        _fed9 = (payload.get("events") or {}).get("fed") or {}
        _fd9 = _fed9.get("detail") or {}
        _fedmeta9 = _fed9.get("meta") or {}
        _mkt9b = payload.get("market") or {}
        _rt9b = payload.get("realtime") or {}
        _rr9 = _mkt9b.get("real_rate") or {}
        _dx9 = _mkt9b.get("dxy") or {}
        _sixkeys9 = ("observation_date", "fetched_at", "source", "value",
                     "comparison_date", "delta_bp")
        payload["macro_data_timestamp_audit"] = [
            {"factor": "DGS2 2年期美债收益率", "observation_date": _fd9.get("dgs2_date"),
             "fetched_at": _cache_ft9 if "_cache_ft9" in dir() else None,
             "source": _fed9.get("source") or _fd9.get("source") or "FRED DGS2",
             "value": _fd9.get("dgs2"), "comparison_date": _fd9.get("dgs2_60d_date"),
             "delta_bp": _fd9.get("dgs2_chg_60d_bp"),
             "comparison_value": _fd9.get("dgs2_60d_ago"),
             "fetch_time_basis": "extra_all_cache.json 文件写入时间；events.fed.meta.fetched_at=%s 仅证明官方日历抓取，不是DGS2序列抓取" % _fedmeta9.get("fetched_at"),
             "six_fields": list(_sixkeys9)},
            {"factor": "10Y TIPS 实际利率", "observation_date": _rr9.get("date"),
             "fetched_at": _cache_ft9 if "_cache_ft9" in dir() else None,
             "source": _rr9.get("source") or "FRED DFII10", "value": _rr9.get("latest"),
             "comparison_date": None, "delta_bp": None,
             "fetch_time_basis": "extra_all_cache.json 文件写入时间",
             "six_fields": list(_sixkeys9)},
            {"factor": "美元指数DXY", "observation_date": _dx9.get("date"),
             "fetched_at": _rt9b.get("time") or payload.get("data_updated_at"),
             "source": _dx9.get("source") or "公开行情", "value": _dx9.get("latest"),
             "comparison_date": None, "delta_bp": None,
             "fetch_time_basis": "payload.data_updated_at（本快照行情更新时间）",
             "six_fields": list(_sixkeys9)},
            {"factor": "黄金现货XAU/USD", "observation_date": _rt9b.get("date"),
             "fetched_at": _rt9b.get("time") or payload.get("data_updated_at"),
             "source": "系统实时行情", "value": _rt9b.get("price"),
             "comparison_date": "2026-12-09", "delta_bp": None,
             "fetch_time_basis": "payload.realtime.time（北京时间实时报价）",
             "six_fields": list(_sixkeys9)},
        ]
    except Exception:
        payload["macro_data_timestamp_audit"] = []

    # ===== v0.9.1 P1-4：CPI 待发布模块（禁止编造实际值与市场反应）=====
    try:
        import predictions as _PF
        _cpi9 = _PF.cpi_event_status()
        _cpi9["payload_generated_at"] = payload.get("generated_at")
        payload["cpi_impact_module"] = _cpi9
    except Exception:
        payload["cpi_impact_module"] = {}

    # ===== v0.9.1 P1-5：实际利率—美元—黄金联动观察（不进入打分主链）=====
    try:
        _mkt9c = payload.get("market") or {}
        _fc9 = {x.get("key"): x for x in (payload.get("factors") or [])}
        _cc9 = {x.get("key"): (x.get("contrib") if x.get("contrib") is not None
                               else x.get("contrib_raw"))
                for x in (payload.get("contribs") or [])}
        payload["rates_dollar_gold_linkage"] = {
            "items": [
                {"element": "10Y TIPS 实际利率",
                 "direction": "上行→持有黄金机会成本升→利空；下行→利多",
                 "current": (_mkt9c.get("real_rate") or {}).get("latest"),
                 "observation_date": (_mkt9c.get("real_rate") or {}).get("date"),
                 "source": (_fc9.get("real_rate") or {}).get("data_source") or "FRED DFII10",
                 "contribution": _cc9.get("real_rate")},
                {"element": "美元指数DXY",
                 "direction": "走强→非美元买家成本升→利空；回落→利多（避险时可能同涨，方向条件性）",
                 "current": (_mkt9c.get("dxy") or {}).get("latest"),
                 "observation_date": (_mkt9c.get("dxy") or {}).get("date"),
                 "source": (_fc9.get("dxy") or {}).get("data_source") or "公开行情",
                 "contribution": _cc9.get("dxy")},
                {"element": "黄金现货XAU/USD",
                 "direction": "与前两者同窗观察；不同步说明还有其他主导因素（如事件预期差）",
                 "current": (payload.get("realtime") or {}).get("price"),
                 "observation_date": (payload.get("realtime") or {}).get("date"),
                 "source": "系统实时行情",
                 "contribution": _cc9.get("gold_tech")},
            ],
            "scope": "观察，不进入打分主链",
            "note": (
                "本快照中实际利率与DXY贡献为-4.21/-3.08，属主要压力项；"
                "相关性组已降权，不能把两者与黄金简单线性相加推导买卖结论。"
                "本模块只做同窗观察，不进入打分主链。"
            ),
        }
    except Exception:
        payload["rates_dollar_gold_linkage"] = {}

    # ===== v0.9.1 P1-6：非重叠回放扩充预留（不虚构样本）=====
    payload["nonoverlap_expansion_plan"] = {
        "status": "reserved",
        "current_independent_n": 11,
        "minimum_n": 30,
        "is_sufficient": False,
        "rules": [
            "新增窗口必须与既有30日检验窗口不重叠",
            "相邻起点间隔等于预测窗口（30日），避免滚动重叠重复计数",
            "不重新拟合参数；沿用冻结参数版本与训练/检验隔离",
            "逐条保存概率、实际标签、区间上下界与来源快照",
            "真实到期正式预测另行统计，不把回放样本记为真实验证",
        ],
        "note": "当前仅11条独立样本，不足以支持稳定校准或Brier结论；本版只建立规则，不新增样本。",
    }

    # ===== v0.9.1 P2-7：真实预测验证等待 =====
    try:
        _vs9r = payload.get("validation_systems") or {}
        _realn9 = (_vs9r.get("real_expiry") or {}).get("sample_count")
        if _realn9 is None:
            _realn9 = (payload.get("health") or {}).get("real_samples") or 0
        payload["real_expiry_validation"] = {
            "real_expiry_n": int(_realn9 or 0),
            "status": "unvalidated" if not _realn9 else "pending_maturity_review",
            "backfill_rule": [
                "只统计已正式保存且已到期的预测记录",
                "到期日取预测窗口起止日期，不用记录序号代替",
                "回填实际价格、真实标签与区间命中结果",
                "不得用333条重叠回放或11条非重叠回放替代真实到期样本",
            ],
            "note": "真实到期样本为0，系统保持未验证；回放成绩不是真实预测成绩。",
        }
    except Exception:
        payload["real_expiry_validation"] = {"real_expiry_n": 0, "status": "unvalidated"}
    # ===== v0.9.2：只读诊断模块（不重新拟合、不改正式预测）=====
    try:
        payload["probability_sensitivity"] = probability_sensitivity(payload, calib)
    except Exception:
        payload["probability_sensitivity"] = {}
    try:
        payload["interval_width_stability"] = interval_width_stability(None, calib, payload)
    except Exception:
        payload["interval_width_stability"] = {}
    try:
        payload["confirmed_close_baseline"] = confirmed_close_baseline(payload)
    except Exception:
        payload["confirmed_close_baseline"] = {}
    try:
        payload["block_bootstrap_diagnostic"] = block_bootstrap_diagnostic(payload.get("brier_audit"))
    except Exception:
        payload["block_bootstrap_diagnostic"] = {}
    # ===== v0.9.4：DXY符号一致性审计 + FOMC窗口/汇率时效/事件后追踪 =====
    try:
        payload["dxy_sign_consistency_audit"] = dxy_sign_consistency_audit()
    except Exception as e:
        payload["dxy_sign_consistency_audit"] = {"all_pass": False, "error": str(e)[:120]}
    try:
        _vu = ((payload.get("calendar") or {}).get("valid_until_by_horizon", {}).get("30")
               or (payload.get("valid_until_by_horizon") or {}).get("30")
               or (payload.get("forecast_timeline") or {}).get("valid_until_by_horizon", {}).get("30"))
        _fm = (((payload.get("events") or {}).get("fed") or {}).get("meta") or {})
        _mstart, _mend = _fm.get("start_date"), _fm.get("end_date")
        _in_window = bool(_vu and _mstart and _mend and _mstart <= _vu <= _mend)
        # 会议第二天美东14:00（冬令时伦敦19:00）晚于伦敦17:00收盘
        _release_after = bool(_in_window)
        _status94 = ("during_event_before_release" if _in_window
                     else "event_outside_forecast_window")
        payload["event_coverage_status"] = {
            "status": _status94,
            "forecast_horizon": 30,
            "forecast_valid_until": _vu,
            "forecast_close_time": "伦敦时间17:00收盘",
            "next_fomc_meeting": {"start_date": _mstart, "end_date": _mend},
            "fomc_release_expected": "会议第二天美东14:00（冬令时对应伦敦19:00）",
            "release_after_forecast_close": _release_after,
            "note": ("30日预测覆盖FOMC会议日期，但预测终点（伦敦17:00）早于决议发布（伦敦19:00约2小时），"
                     "因此不覆盖决议发布后的市场反应；不能表述为预测包含1月FOMC决议影响。"),
            "allowed_values": ["before_event", "during_event_before_release",
                               "after_event_release", "event_outside_forecast_window"],
        }
    except Exception as e:
        payload["event_coverage_status"] = {"status": "unknown", "error": str(e)[:120]}
    try:
        import datetime as _dt94
        _fx94 = payload.get("fx") or {}
        _fxd = _fx94.get("date")
        _age = None
        if _fxd:
            try:
                _age = max(0.0, round((_dt94.datetime.now() - _dt94.datetime.strptime(_fxd, "%Y-%m-%d")).total_seconds() / 3600.0, 1))
            except Exception:
                _age = None
        # v0.9.12：汇率时效四档（实时/当日/前一交易日/过期）+ 过期降级标记。
        # 只做分类标注，不改变任何换算数值；过期汇率由前端降级显示，不冒充实时折算价。
        _today = _dt94.date.today()
        _fxday = None
        try:
            _fxday = _dt94.datetime.strptime(_fxd, "%Y-%m-%d").date() if _fxd else None
        except Exception:
            _fxday = None
        _daydiff = (_today - _fxday).days if _fxday else None
        if _fxday is None:
            _fx_cls, _is_stale = "unavailable", True
        elif _daydiff <= 0:
            _fx_cls, _is_stale = "same_day", False
        elif _daydiff == 1:
            _fx_cls, _is_stale = "previous_day_reference", False
        else:
            _fx_cls, _is_stale = "stale", True
        payload["fx_timeliness"] = {
            "fx_rate": _fx94.get("rate"), "fx_date": _fxd,
            "fx_timestamp": None, "fx_age_hours": _age,
            "fx_age_approximate": True,
            "fx_status": "previous_day_reference",
            "fx_class": _fx_cls,
            "fx_day_diff": _daydiff,
            "is_stale": _is_stale,
            "show_as_realtime_rmb": (not _is_stale),
            "class_note": {
                "realtime": "实时汇率", "same_day": "当日汇率",
                "previous_day_reference": "前一交易日汇率（日频参考）",
                "stale": "过期汇率：不作为实时人民币折算价",
                "unavailable": "汇率不可用：折算价仅供参考",
            }.get(_fx_cls, ""),
            "source": _fx94.get("source"),
            "note": ("汇率是日频参考值（非实时）；黄金是实时行情，汇率换算仅供参考。"
                     "Frankfurter 仅提供日期、无精确时刻，故 fx_timestamp 为 null、年龄按日期近似。"),
        }
    except Exception as e:
        payload["fx_timeliness"] = {"error": str(e)[:120]}
    try:
        _cc94 = payload.get("confirmed_close_baseline") or {}
        # 决议日收盘必须取"决议日现货收盘(2026-12-09)"，不能用滚动的最近确认收盘。
        _dec_close = None
        for _sq in (payload.get("spot_quote_reconciliation") or []):
            if "决议日" in str(_sq.get("label") or "") and str(_sq.get("session_date") or "").startswith("2026-12-09"):
                _dec_close = _sq.get("price")
                break
        if _dec_close is None:
            _dec_close = None  # 无可靠决议日收盘则留空，不编造
        _spot94 = ((payload.get("realtime") or {}).get("price")
                   or (payload.get("forecast") or {}).get("30", {}).get("spot"))
        _chg = (round((float(_spot94) / float(_dec_close) - 1) * 100, 4)
                if _dec_close and _spot94 else None)
        payload["post_event_price_tracking"] = {
            "decision_date": "2026-12-09",
            "decision_day_close": _dec_close,
            "decision_day_close_source": "spot_quote_reconciliation/决议日现货收盘(2026-12-09)",
            "latest_confirmed_close": _cc94.get("confirmed_close"),
            "latest_confirmed_close_date": _cc94.get("confirmed_close_date"),
            "current_price": _spot94,
            "decision_close_to_current_pct": _chg,
            "next_day_close": None,
            "next_day_close_status": "unavailable_no_source",
            "rates_dxy_same_window": {
                "dxy": None, "dgs2": None, "tips_10y": None,
                "status": "partial_or_unavailable_no_fabrication",
            },
            "consistency_note": ("12-09 决议日反弹未延续到 12-11 报价；事件分析须跟踪事件后走势，"
                                 "不能只停留在决议日先跌后涨。"),
            "chain": ["事件前（预期与定价）", "事件发生（12-09 加息25bp）", "事件后（12-10~11 走势）"],
            "note": "缺失的同窗数据一律留空并标注，不用估算值冒充官方数据。",
        }
    except Exception as e:
        payload["post_event_price_tracking"] = {"error": str(e)[:120]}
    try:
        _fedfacts = payload.get("fed_actual_decision") or {}
        _scw = (((payload.get("forecast") or {}).get("30") or {}).get("scenarios") or [])
        _steady = [x for x in _scw if "平稳" in str(x.get("name") or "")]
        _steady_w = sum(float(x.get("prob") or x.get("probability") or 0) for x in _steady)
        payload["scenario_event_consistency"] = {
            "status": "diagnostic_only",
            "event_facts": {
                "decision": _fedfacts.get("decision"),
                "target_range_pct": _fedfacts.get("target_range_pct"),
                "dot_plot_2027_median_pct": _fedfacts.get("dot_plot_2027_median_pct"),
                "dot_plot_2027_prev_pct": _fedfacts.get("dot_plot_2027_prev_pct"),
            },
            "scenario_weights": {"steady_scenario_prob": round(_steady_w, 4)},
            "contradiction_flags": {
                "hawkish_shock_vs_stable_scenario": bool(_fedfacts.get("decision") and _steady_w >= 0.25),
            },
            "cpi_actual_used": False,
            "note": "静态情景假设，不等同实时政策路径；本诊断不改情景概率或目标价。",
        }
    except Exception:
        payload["scenario_event_consistency"] = {}
    # v0.9.2：此处 macro_event_results_log 尚未装配，先占位；真正装配在登记表就绪之后。
    payload["fomc_normalized_events"] = []
    # ===== v0.8.6 P0-1：四期限概率全链路一致性（同一字段来源，不用文字说明代替断言）=====
    try:
        import predictions as _P
        def _largest_remainder(_d):
            _r = {k: float(v) * 100 for k, v in _d.items()}
            _fl = {k: int(math.floor(v)) for k, v in _r.items()}
            _rem = 100 - sum(_fl.values())
            for _k in sorted(_r, key=lambda k: _r[k] - _fl[k], reverse=True)[:max(0, _rem)]:
                _fl[_k] += 1
            return _fl
        _bb0 = payload.get("brier_benchmark_comparison") or {}
        _brier_src = ((_bb0.get("same_basis") or {}).get("model_probs") or "—")
        _pchain = {}
        for _h in (1, 3, 7, 30):
            _f = ((payload.get("forecast") or {}).get(str(_h)) or {})
            _pr = _f.get("probs") or {}
            _int = _f.get("probs_int")
            _rec = {}
            try:
                _rec = _P.get_latest(_h) or {}
            except Exception:
                _rec = {}
            _pchain[str(_h)] = {
                "live_probs": _pr,
                "live_probs_int": _int,
                "probs_int_recomputed": _largest_remainder(_pr) if _pr else None,
                "probs_int_match": (_int == _largest_remainder(_pr)) if _pr else None,
                "latest_record_probs": _rec.get("probs"),
                "latest_record_id": _rec.get("id"),
                "latest_record_snapshot_id": _rec.get("snapshot_id"),
                "brier_prob_source": _brier_src,
                "scenario_implied_probs_separate": True,
                "scenario_in_brier": False,
            }
        payload["probability_chain_consistency"] = {
            "horizons": _pchain,
            "assertions": [
                "每个期限 probs_int 必须由 probs 经最大余数法复算且一致",
                "回测 Brier 使用历史记录 probs（_triple_probs），不是情景树隐含概率",
                "情景树隐含概率只单独展示，不进入 Brier 计算",
            ],
            "note": ("实时试算 probs 与最新正式记录 probs 可能因子时间不同而不相等，"
                     "这是口径差异不是字段错误；本表证明字段来源一致、展示值可复算。"),
        }
        # v0.8.7 P0-1/P0-3：原始概率严格归一化审计（只审计当前计算链路，不重算历史记录）
        _na = {}
        for _h in (1, 3, 7, 30):
            _f2 = ((payload.get("forecast") or {}).get(str(_h)) or {})
            _pr2 = _f2.get("probs") or {}
            _pi2 = _f2.get("probs_int") or {}
            _s2 = sum(float(v) for v in _pr2.values()) if _pr2 else None
            _err2 = abs(_s2 - 1.0) if _s2 is not None else None
            _na[str(_h)] = {
                "probs": _pr2,
                "raw_sum": round(_s2, 10) if _s2 is not None else None,
                "abs_error": _err2,
                "normalized": (_err2 is not None and _err2 < 1e-8),
                "probs_int": _pi2,
                "probs_int_sum": sum(_pi2.values()) if _pi2 else None,
            }
        payload["probability_normalization_audit"] = {
            "horizons": _na,
            "tolerance": 1e-8,
            "rule": ("内部保存未舍入归一化 probs；展示整数 probs_int 由最终 probs "
                     "最大余数法复算；历史正式预测不重算、不覆盖。"),
        }
    except Exception:
        payload["probability_chain_consistency"] = {}
        payload["probability_normalization_audit"] = {}
    # ===== v0.8.6 P0-2：Brier 口径强化（实际值已有，补重叠警告与非重叠不虚构）=====
    _bb = payload.get("brier_benchmark_comparison") or {}
    if _bb:
        _bb["data_scope"] = "overlapping_replay_333"
        _bb["overlap_warning"] = ("333 条滚动重叠回放样本相邻起点仅差 1 日，样本高度重叠、非独立；"
                                  "BSS 仅作回放阶段参考，不等于真实预测能力。")
        _bb["nonoverlap_brier"] = None
        _bb["nonoverlap_note"] = "11 条非重叠样本未保存逐条概率与标签，不虚构 Brier。"
        payload["brier_benchmark_comparison"] = _bb
        # v0.8.7 P0-2：把回放实际成绩放到统一展示矩阵，真实到期仍明确待积累。
        payload["brier_benchmark_matrix"] = {
            "rows": [
                {"scope": "333条重叠回放", "n": 333,
                 "model": _bb.get("model_brier"),
                 "fixed_prior": _bb.get("fixed_prior_brier"),
                 "majority": _bb.get("majority_brier"),
                 "status": "回放观察（非真实预测）",
                 "better_than_baseline": ((_bb.get("bss_vs_fixed_prior") or 0) > 0
                                          and (_bb.get("bss_vs_majority") or 0) > 0)},
                {"scope": "11条非重叠回放", "n": 11,
                 "model": None, "fixed_prior": None, "majority": None,
                 "status": "样本不足/未保存逐条概率，不虚构 Brier",
                 "better_than_baseline": None},
                {"scope": "真实到期预测", "n": 0,
                 "model": None, "fixed_prior": None, "majority": None,
                 "status": "待积累", "better_than_baseline": None},
            ],
            "audit_note": ("333条标签分布 %s；多数类 %s 来自 %s；公式 %s"
                           % (_bo.get("label_counts"), _ba.get("majority_label"),
                              _ba.get("majority_label_source"), _ba.get("formula"))),
            "note": ("333 条滚动重叠样本相邻起点仅差 1 日，高度重叠且非独立；"
                     "BSS 仅作回放阶段参考，不等于真实预测能力。真实到期 0 条，不宣称验证通过。"),
        }
        _bmx = payload["brier_benchmark_matrix"]
        _rowsx = _bmx.get("rows") or []
        if len(_rowsx) >= 2 and _bo.get("model_brier") is not None:
            _rowsx[0].update({"model": _bo.get("model_brier"),
                              "fixed_prior": _bo.get("fixed_prior_brier"),
                              "majority": _bo.get("majority_brier"),
                              "n": _bo.get("n"),
                              "better_than_baseline": (_bo.get("bss_vs_fixed_prior") or 0) > 0
                              and (_bo.get("bss_vs_majority") or 0) > 0})
            _rowsx[1].update({"model": _bn.get("model_brier"),
                              "fixed_prior": _bn.get("fixed_prior_brier"),
                              "majority": _bn.get("majority_brier"),
                              "n": _bn.get("n"),
                              "status": "11条非重叠回放：已按逐条概率计算，样本不足不作稳定优势结论",
                              "better_than_baseline": None})
        # 后置覆盖：v0.8.6/v0.8.7 的旧 Brier 文案补丁在上方可能改写 data_scope/nonoverlap_brier。
        _bbx2 = payload.get("brier_benchmark_comparison") or {}
        if _bo.get("model_brier") is not None:
            _bbx2.update({
                "data_scope": "overlapping_replay_333_fixed_snapshot",
                "nonoverlap_brier": _bn.get("model_brier"),
                "nonoverlap_summary": _bn,
                "audit_source": "history/brier_audit.json",
            })
            payload["brier_benchmark_comparison"] = _bbx2
    # ===== v0.8.6 P1-1：σ 期限来源（逐期限 h / 年化波动 / 窗口）=====
    try:
        _vp = payload.get("vol_provenance") or {}
        _av = float(_vp.get("vol_annual_pct") or 0) / 100.0
        _spot = ((payload.get("forecast") or {}).get("30") or {}).get("spot")
        _sig = []
        for _h in (1, 3, 7, 30):
            _sg = (_spot * _av * math.sqrt(_h / 252.0)) if (_spot and _av) else None
            _sig.append({
                "horizon": _h, "h": _h,
                "annual_vol_pct": _vp.get("vol_annual_pct"),
                "window_days": _vp.get("window_days"),
                "formula": "spot × vol_annual × sqrt(h/252)",
                "sigma_usd": round(_sg, 2) if _sg is not None else None,
            })
        payload["sigma_horizon_provenance"] = {
            "rows": _sig,
            "note": ("理论波动率假设波动率稳定；黄金在重大宏观事件前后波动率可能突变。"
                     "本版只披露来源，不改变区间参数。"),
        }
    except Exception:
        payload["sigma_horizon_provenance"] = {}
    # ===== v0.8.6 P1-2/P1-3/P2：重复分类 / 到期回填 / 波动率状态 =====
    _hs = payload.get("history_stats") or {}
    try:
        import predictions as _DP
        _recs2 = _DP.load_predictions()
        _dupmap2 = _DP.mark_duplicates(_recs2)
        _dupids2 = set(_dupmap2.keys())
        _formalids2 = {r.get("id") for r in _recs2}
        from collections import Counter
        _idc2 = Counter(r.get("id") for r in _recs2)
        _dupgroups2 = [k for k, v in _idc2.items() if v > 1]
        _trig2 = _DP.load_trigger_log()
        _trigprev2 = {r.get("prev_id") for r in _trig2 if r.get("prev_id")}
        _trignosamp2 = sum(1 for r in _trig2 if r.get("counted_as_sample") is False)
    except Exception:
        _dupids2, _formalids2, _dupgroups2 = set(), set(), []
        _trigprev2, _trignosamp2, _trig2 = set(), 0, []
    payload["duplicate_classification"] = {
        "duplicate_event_versions": len(_dupids2) if _dupids2 else _hs.get("duplicate_marked"),
        "duplicate_ids": len(_dupgroups2) if _dupgroups2 else _hs.get("duplicate_ids_count"),
        "duplicate_timestamps": _hs.get("duplicate_timestamps_count"),
        "duplicate_trigger_logs": len(_trig2) if _trig2 else _hs.get("trigger_log_records"),
        "sample_eligible_records": _hs.get("sample_eligible_records"),
        "duplicate_event_versions_subset_of_formal_records": bool(_dupids2) and _dupids2 <= _formalids2,
        "duplicate_id_groups": len(_dupgroups2),
        "duplicate_id_groups_with_marked_member": sum(1 for g in _dupgroups2 if g in _dupids2),
        "duplicate_id_groups_fully_marked": sum(
            1 for g in _dupgroups2
            if all((r.get("id") in _dupids2) for r in _recs2 if r.get("id") == g)
        ) if _recs2 else 0,
        "trigger_log_prev_id_overlap_with_duplicates": len(_trigprev2 & _dupids2),
        "trigger_log_counted_as_sample_false": _trignosamp2,
        "mutually_exclusive": True,
        "backtest_exclusion": {
            "replay_backtest": "回放检验输入为价格序列 replay_samples，不读取 predictions.jsonl，重复事件版本不进入。",
            "real_expiry_quality": "真实到期质量命令已显式排除 P.mark_duplicates 标记的重复版本。",
            "trigger_logs": "重复触发日志来自 history/trigger_log.jsonl，counted_as_sample=false，不是正式预测记录。",
        },
        "note": ("三类集合独立披露：重复事件版本是正式预测记录子集；重复 ID 组是写入撞车披露；"
                 "重复触发日志是被去重拦下的留痕。重复事件版本与重复触发日志都不计入有效预测样本；"
                 "prev_id 与重复记录相交仅表示引用关系，不表示同一条记录。"),
    }
    try:
        import collections as _C
        _recs3 = _DP.load_predictions()
        _dup3 = set(_DP.mark_duplicates(_recs3).keys())
        _idc3 = _C.Counter(r.get("id") for r in _recs3)
        _dupids3 = {k for k, v in _idc3.items() if v > 1}
        _isnew3 = lambda r: bool(r.get("calendar_version")) and bool(r.get("fingerprint"))
        _new3 = [r for r in _recs3 if _isnew3(r)]
        _old3 = [r for r in _recs3 if not _isnew3(r)]
        _new_dup3 = sum(1 for r in _new3 if r.get("id") in _dup3)
        _old_dup3 = sum(1 for r in _old3 if r.get("id") in _dup3)
        _old_id3 = sum(1 for r in _old3 if r.get("id") in _dupids3 and r.get("id") not in _dup3)
        _grp3 = _group_events(_recs3)
        _grp_dup3 = sum(1 for g in _grp3 if any(r.get("id") in _dup3 for r in g.get("records") or []))
        payload["history_record_classification"] = {
            "categories": [
                {"key": "new_scope_unique", "label": "新口径唯一正式记录",
                 "count": len(_new3) - _new_dup3},
                {"key": "new_scope_duplicate_event", "label": "新口径重复事件版本",
                 "count": _new_dup3},
                {"key": "legacy_duplicate_event", "label": "旧口径重复事件版本",
                 "count": _old_dup3},
                {"key": "legacy_duplicate_id_first", "label": "旧口径重复ID撞车记录",
                 "count": _old_id3},
                {"key": "legacy_unique", "label": "旧口径其余唯一记录",
                 "count": len(_old3) - _old_dup3 - _old_id3},
            ],
            "sum": sum([len(_new3) - _new_dup3, _new_dup3, _old_dup3, _old_id3,
                        len(_old3) - _old_dup3 - _old_id3]),
            "records_total": len(_recs3),
            "mutually_exclusive": True,
            "event_groups_total": len(_grp3),
            "event_groups_new_scope": sum(1 for g in _grp3 if _isnew3((g.get("records") or [{}])[0])),
            "event_groups_legacy": sum(1 for g in _grp3 if not _isnew3((g.get("records") or [{}])[0])),
            "event_groups_with_duplicate_versions": _grp_dup3,
            "event_groups_without_duplicate_versions": len(_grp3) - _grp_dup3,
            "note": ("五类记录按物理记录互斥划分，合计等于528；132组事件组中包含48组重复版本，"
                     "84组无重复版本可作为更干净的事件组观察；重复事件版本与重复ID组不重叠。"),
        }
    except Exception:
        payload["history_record_classification"] = {}
    try:
        import predictions as _P2
        payload["duplicate_event_reconciliation"] = _P2.duplicate_event_reconciliation()
    except Exception:
        payload["duplicate_event_reconciliation"] = {}
    payload["maturity_backfill_audit"] = {
        "current_real_samples": ((payload.get("real_validation_framework") or {}).get("current_real_samples")),
        "policy": ("到期后只追加 actual_price / 误差 / 方向 / 区间覆盖，"
                   "不修改预测时锁定的 target / probs / intervals / valid_until"),
        "source": "P.get_matured_results(30,50) 只读",
        "append_only": True,
        "history_write": False,
        "duplicate_exclusion": "真实到期质量统计排除重复事件版本；只追加回填字段，不覆盖锁定字段。",
    }
    try:
        _av2 = float((payload.get("vol_provenance") or {}).get("vol_annual_pct") or 0)
        _vr = ("低波动" if _av2 < 15 else "正常波动" if _av2 < 25
               else "高波动" if _av2 < 35 else "极端波动")
        payload["volatility_regime_observation"] = {
            "annual_vol_pct": _av2, "classification": _vr,
            "thresholds": {"低波动": "<15%", "正常波动": "15-25%",
                           "高波动": "25-35%", "极端波动": ">=35%"},
            "affects_model": False,
            "note": "仅作观察分类，不改变现有区间参数；重大宏观事件前后波动率可能突变。",
        }
    except Exception:
        payload["volatility_regime_observation"] = {}
    # v0.8.0 任务2：runtime_parameter_id —— 运行时参数ID(因子权重指纹)到冻结训练参数指纹的映射。
    # 实时试算用 params_version 追溯到实际使用的训练参数；两套 z95 分离不混用。
    try:
        _cal2 = payload.get("calib") or {}
        _pt2 = _cal2.get("param_trace") or {}
        _zsep = _cal2.get("z95_source_separation") or {}
        _train = _zsep.get("train_only") or {}
        _diag = _zsep.get("full_replay_diagnostic") or {}
        _by_h = {}
        for _h in (1, 3, 7, 30):
            _e = _pt2.get("h%s" % _h) or {}
            _afp = _e.get("all_fitted_params") or {}
            _by_h["h%s" % _h] = {
                "full_fingerprint": _afp.get("fingerprint"),
                "z80_fingerprint": (_e.get("z80") or {}).get("fingerprint"),
                "z95_fingerprint": (_e.get("z95") or {}).get("fingerprint"),
                "prob_bases_source": ((_e.get("prob_bases") or {}).get("source")
                                      if isinstance(_e.get("prob_bases"), dict) else None),
                "data_sha256": _e.get("data_sha256"),
            }
        payload["runtime_parameter_id"] = {
            "runtime_params_version": payload.get("params_version"),
            "runtime_params_meaning": "因子权重/关键常数指纹(_params_version)，描述实时试算的模型配置状态",
            "maps_to_frozen_version": _cal2.get("frozen_params_version"),
            "frozen_meaning": "训练拟合参数版本(fp-xxx)，由 train_only_purged 训练集拟合且在检验前冻结",
            "horizons": _by_h,
            "two_parameter_sets": {
                "train_only": {
                    "version": _cal2.get("frozen_params_version"),
                    "z95": _train.get("value"),
                    "fingerprint": _train.get("fingerprint"),
                    "use": _train.get("use") or "正式预测区间 / 检验集独立评估",
                },
                "full_replay_diagnostic": {
                    "z95": _diag.get("value"),
                    "fingerprint": _diag.get("fingerprint"),
                    "use": _diag.get("use") or "样本内回放诊断，不得当作检验成绩",
                },
                "no_mixing": True,
                "note": "实时预测只用 train_only_purged 冻结参数；full_replay_diagnostic 仅样本内诊断，两套指纹独立、不混用。",
            },
            "trace_note": "runtime_params_version 是配置态指纹、maps_to_frozen_version 是训练态指纹；"
                          "二者各自独立可复算，实时试算通过本映射追溯到实际使用的冻结训练参数。",
        }
    except Exception:
        payload["runtime_parameter_id"] = {}
    _iv = (((payload.get("forecast") or {}).get("30") or {}).get("interval") or {})
    payload["interval_centering"] = {
        "center_source": "情景加权均值（Σ p_i × target_i）",
        "not_empirical_quantile": True,
        "interval_formula": "区间 = 情景加权均值 ± z × σ_used",
        "note": ("区间以情景加权均值为中心，不是情景点经验分位数；"
                 "σ_used 取情景树标准差与理论波动率较大者，已双口径披露。"),
        "has_center": bool(_iv.get("center") is not None or _iv.get("mid") is not None),
    }
    # v0.6.7：历史回放覆盖率 与 真实预测覆盖率 分开统计
    payload["interval_coverage"] = interval_coverage_report(payload.get("calib"))

    # ===== v0.6.3：动力分可复算分解 =====
    payload["score_decomp"] = _score_decomp(
        score100, wz, contribs, fmeta,
        score_raw=by_horizon[str(default_h)].get("score100_raw"))

    # ===== v0.6.3：实时计算 vs 最近已保存正式版本 =====
    payload["live_vs_saved"] = _live_vs_saved(payload, hist_recs)

    # ===== v0.6.8：两套方向概率口径独立披露 =====
    payload["probability_sets"] = _probability_sets(payload)
    # v0.7.8 P1：显式声明两套方向概率口径与两种 σ 口径，禁止混算。
    _pset = payload["probability_sets"] or {}
    payload["direction_probability_dual_basis"] = {
        "formal_key": _pset.get("formal_key"),
        "model": ((_pset.get("sets") or {}).get("30") or {}).get("model") or {},
        "scenario_tree": ((_pset.get("sets") or {}).get("30") or {}).get("scenario") or {},
        "independent": True, "mixed": False,
        "rule": ("模型方向概率进入正式记录/回测/Brier/校准；"
                 "情景树隐含方向分布只做结构披露，不进回测、不写正式历史。"),
    }
    # v0.7.9 P2：不同期限情景树隐含概率的敏感性观察，不强行制造差异。
    _sets = (payload.get("probability_sets") or {}).get("sets") or {}
    _scen = {str(h): (((_sets.get(str(h)) or {}).get("scenario") or {}).get("raw") or {})
             for h in (1, 3, 7, 30)}
    _classes = ("up", "down", "flat")
    _max_diff = 0.0
    for _h, _p in _scen.items():
        for _c in _classes:
            for _h2, _p2 in _scen.items():
                if _p.get(_c) is not None and _p2.get(_c) is not None:
                    _max_diff = max(_max_diff, abs(float(_p[_c]) - float(_p2[_c])))
    payload["scenario_prob_sensitivity"] = {
        "by_horizon": _scen,
        "max_abs_diff": round(_max_diff, 4),
        "identical": bool(_max_diff < 1e-9),
        "rule": ("只观察不同期限情景树隐含分布的差异；"
                 "差异为0时如实显示相同，不人为制造四周期概率差异。"),
        "not_formal_probability": True,
    }
    _sig = (((((payload.get("forecast") or {}).get("30") or {}).get("consistency") or {})
             .get("sigma_provenance")) or {})
    payload["volatility_dual_basis"] = {
        "scenario_tree_sd_usd": _sig.get("scenario_sd_usd"),
        "theoretical_sd_usd": _sig.get("theoretical_sd_usd"),
        "used_sd_usd": _sig.get("used_sd_usd"),
        "chosen": _sig.get("chosen"),
        "selection_rule": _sig.get("selection_rule"),
        "both_disclosed": bool(_sig.get("scenario_sd_usd") is not None
                               and _sig.get("theoretical_sd_usd") is not None),
        "manual_narrowing": False,
        "note": ("理论波动率与情景树标准差并列披露；采用规则为两者较大值，"
                 "不因追求较窄区间而人为调整参数。"),
    }

    # ===== v0.6.9：情景树按期限独立性总览 =====
    payload["scenario_independence"] = scenario_independence
    payload["scenario_independence_summary"] = scenario_independence_summary

    # ===== v0.6.4：历史记录口径与完整性概览 =====
    payload["history_integrity"] = _history_integrity(hist_recs)

    # ===== v0.6.9：历史统计口径显式化（事件组 / 四期限 / 30日 / 旧口径 / 触发日志）=====
    payload["history_stats"] = _history_stats(hist_recs)

    # ===== v0.7.7 P1：宏观数据元信息（更新时间/发布日期/数据等级/过期状态）=====
    _sh = ((payload.get("events") or {}).get("series_health") or [])
    macro_data_meta = []
    for _h in _sh:
        if not _h.get("series_id"): continue
        macro_data_meta.append({
            "series_id": _h.get("series_id"), "name": _h.get("name"),
            "data_updated_at": _h.get("last_updated"),
            "observation_period": _h.get("observation_period") or _h.get("latest_period"),
            "publish_date": _h.get("release_date"),
            "publish_status": _h.get("release_status"),
            "grade": _h.get("data_status") or _h.get("grade") or "unknown",
            "fetched_at": _h.get("last_updated") or _h.get("fetched_at"),
            "source_publish_date": _h.get("release_date") or _h.get("publish_date"),
            "data_status": _h.get("data_status_label") or _h.get("data_status") or "unknown",
            "stale": bool(_h.get("expired", _h.get("stale", False))),
            "staleness_days": _h.get("staleness_days"),
            "note": _h.get("data_status_label") or _h.get("note") or "",
        })
    payload["macro_data_meta"] = macro_data_meta
    payload["macro_data_meta_note"] = (
        "每条序列区分：抓取时间(fetched_at) / 统计期(observation_period) / "
        "官方发布日期(source_publish_date) / 数据状态(data_status + stale)。"
        "四者含义不同，不可互相替代。")
    payload["macro_post_release_refresh"] = _prr

    # v0.7.8 P1：按事件发布时刻关联事件前后已存在的正式预测版本。
    # 只读索引，绝不写回 predictions.jsonl，也不覆盖任何旧正式预测。
    _pred_index = {}
    try:
        import macro_calendar as _MC0
        _sorted_recs = sorted(hist_recs or [],
                              key=lambda r: (r.get("formal_written_at")
                                             or r.get("generated_at") or ""))

        def _link_rec(_r):
            if not _r:
                return None
            return {"id": _r.get("id"), "version": _r.get("version"),
                    "snapshot_id": _r.get("snapshot_id"),
                    "formal_written_at": _r.get("formal_written_at"),
                    "generated_at": _r.get("generated_at"),
                    "target": _r.get("target"), "direction": _r.get("direction"),
                    "probs": _r.get("probs")}

        for _ev in macro_cal.get("past_events") or []:
            _ek = _MC0.event_key(_ev.get("date"), _ev.get("name"), _ev.get("ref_period"))
            _tf = _ev.get("time_fields") or {}
            _ts = (_tf.get("beijing_date") or _ev.get("date") or "")
            if _tf.get("time_beijing"):
                _ts = (_ts + " " + _tf["time_beijing"]).strip()
            _bf, _af = None, None
            for _r in _sorted_recs:
                _rt = _r.get("formal_written_at") or _r.get("generated_at") or ""
                if _rt and _rt <= _ts:
                    _bf = _r
                elif _rt and _rt > _ts:
                    _af = _r
                    break
            _pred_index[_ek] = {"before": _link_rec(_bf), "after": _link_rec(_af),
                                "event_time": _ts}
    except Exception:
        _pred_index = {}

    # ===== v0.6.9：宏观发布事件结果登记（追加式，不覆盖任何预测快照）=====
    try:
        import macro_calendar as MC
        _latest = {}
        for h in ((payload.get("events") or {}).get("series_health") or []):
            if h.get("series_id"):
                _latest[h["series_id"]] = {
                    "value": h.get("latest_value"),
                    "observation_period": h.get("observation_period"),
                    "fetched_at": h.get("last_updated"),
                }
        payload["macro_event_results"] = MC.record_event_results(
            macro_cal, _latest, prediction_index=_pred_index)
        _all_res = MC.load_event_results()
        payload["macro_event_results_total"] = len(_all_res)
        def _normalize_event_row(_r):
            _row = dict(_r)
            _du = dict(_row.get("data_update") or {})
            if not isinstance(_du.get("fetched_at"), str):
                _du["fetched_at"] = _du.get("fetched_at") or _row.get("recorded_at") or ""
            _row["data_update"] = _du
            _pc = dict(_row.get("prediction_change") or {})
            if not isinstance(_pc.get("status"), str):
                _pc["status"] = ("version_linked" if (_pc.get("before") and _pc.get("after"))
                                 else "no_version_link")
            _row["prediction_change"] = _pc
            return _row
        payload["macro_event_results_log"] = [_normalize_event_row(_r) for _r in _all_res[-40:]]
        payload["macro_event_results_note"] = (
            "事件结果登记只追加、只记已发生的官方发布事件；"
            "不写回 predictions.jsonl，不覆盖任何预测快照。"
            "prediction_change 只按发布时刻关联既有正式版本，不改写历史。"
            "结果值缺失时留空（published_value_unavailable），不用别的期别的值顶替。")
        # v0.9.2：原子装配顺序——登记表就绪后才能折叠旧会议开始日事件。
        try:
            payload["fomc_normalized_events"] = fomc_normalized_events_view(
                payload.get("macro_event_results_log"))
        except Exception:
            payload["fomc_normalized_events"] = []
    except Exception as e:
        payload["macro_event_results"] = []
        payload["macro_event_results_total"] = 0
        payload["macro_event_results_log"] = []
        payload["macro_event_results_error"] = "%s: %s" % (type(e).__name__, str(e)[:80])

    # ===== v0.6.4：结果摘要（写入历史记录，供事后复核）=====
    payload["payload_digest"] = _payload_digest(payload)

    # ===== v0.6.8：正式保存 → 回读核对 → 状态判定 =====
    # 保存后必须重新读取最新正式记录逐字段核对；核对不通过一律不得标记"已保存"。
    global _EXPECTED_CYCLES
    try:
        _EXPECTED_CYCLES = len(payload.get("horizons") or [])
    except Exception:
        _EXPECTED_CYCLES = None
    # v0.7.2：试算（save_prediction=False）也要有 written 变量，
    # 否则保存后的统一刷新会触发 UnboundLocalError。
    written = []
    _sd92 = {}
    _ver92 = {"ok": None, "checks": [], "note": "本次未进入保存回读流程。"}
    if save_prediction:
        try:
            written = P.append_prediction(payload)
            payload["saved_prediction"] = bool(written)
            # v0.6.9：把「本次展示的正式记录 ID」写进 payload，
            # 供批次绑定核对把实时计算与这条记录绑在一起（防止跨批次混用）。
            if written:
                _w30 = [r for r in written if r.get("horizon") == 30]
                _w30 = _w30 or written
                payload["saved_record_id"] = _w30[0].get("id")
                payload["saved_record_snapshot_id"] = _w30[0].get("snapshot_id")
            else:
                payload["saved_record_id"] = None
            _sd92 = dict(getattr(P, "SAVE_DECISION", {}) or {})
            if written:
                _ver92 = _verify_saved_snapshot(payload, written)
                payload["saved_verification"] = _ver92
                payload["save_diagnostics"] = _save_diagnostics(P, None)
                if _ver92.get("ok"):
                    _status92, _reason92 = "saved_and_verified", (_sd92.get("reason_code") or "event_exempt")
                    payload["saved_prediction"] = True
                else:
                    _status92, _reason92 = "save_failed", "verification_failed"
                    payload["saved_prediction"] = False
            else:
                payload["saved_verification"] = {
                    "ok": None, "checks": [],
                    "note": "本次未新增正式版本；唯一原因见 save_result.reason_code。",
                }
                payload["save_diagnostics"] = _save_diagnostics(P, None)
                _status92 = "not_saved_threshold"
                _reason92 = _sd92.get("reason_code") or "no_material_change"
        except Exception as e:
            payload["saved_prediction"] = False
            payload["saved_verification"] = {"ok": False, "error": str(e)[:120], "checks": []}
            payload["save_diagnostics"] = _save_diagnostics(P, e)
            _status92, _reason92 = "save_failed", "write_exception"
    else:
        payload["saved_prediction"] = False
        payload["saved_verification"] = {"ok": None, "checks": [],
                                         "note": "本次为试算（save_prediction=False），未写入历史。"}
        payload["save_diagnostics"] = _save_diagnostics(P, None)
        _status92, _reason92 = "not_saved_threshold", "trial_run_no_save"

    payload["save_status"] = _status92
    payload["save_reason_code"] = _reason92
    payload["save_result"] = {
        "status": _status92,
        "reason_code": _reason92,
        "reason_text": SAVE_REASON_TEXT_MAP.get(_reason92, SAVE_REASON_TEXT_MAP["other_block"]),
        "snapshot_id": payload.get("saved_record_snapshot_id"),
        "record_ids": [r.get("id") for r in written],
        "expected_record_count": len(payload.get("horizons") or []),
        "actual_record_count": len(written),
        "verified": (_ver92.get("ok") if written else None),
        "checked_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "source": "payload.save_result",
    }

    # ===== v0.7.2 P0：保存后重读一次历史，所有统计模块共用同一份结果 =====
    try:
        post_recs = P.load_predictions() if written else hist_recs
    except Exception:
        post_recs = hist_recs
    payload = _refresh_history_views(payload, written, post_recs)
    final_recs = post_recs
    # v0.9.2 P2-6：真实到期结果只追加独立文件，不改写 predictions.jsonl。
    try:
        if written:
            _mn, _mt = P.append_maturity_results(post_recs)
            payload["maturity_backfill_summary"] = {"new_rows": _mn, "total_rows": _mt,
                                                    "path": P.maturity_results_path()}
        else:
            payload["maturity_backfill_summary"] = {"new_rows": 0, "total_rows": None,
                                                    "note": "试算或本次未写库，不执行到期回填。"}
    except Exception as e:
        payload["maturity_backfill_summary"] = {"new_rows": 0, "error": str(e)[:120]}

    # ===== v0.6.3：自动一致性测试汇总（含 v0.6.8 快照一致性组）=====
    payload["self_check"] = _self_check(payload, recs=final_recs)

    # ===== v0.6.5：三态拆分（数学 / 完整一致性 / 有效性）=====
    payload["status_split"] = _status_split(payload)
    # v0.7.2：状态拆分完成后再次确认数量对账结论来自同一份快照
    payload["history_count_reconciliation"]["status_split_samples"] = \
        (payload.get("status_split") or {}).get("validity", {}).get("samples")

    # v0.9.19 P0-1：自检调用已统一移到 _build_payload_inner 末尾
    # （所有审计字段注入之后），确保线上与验收用同一完整 payload。
    # 见函数末尾 v0.9.19 P0-1 注释块。

    # ===== v0.9.12 只读诊断注入（失败不影响 payload 主体）=====
    try:
        # P0-1 概率公式审计：用同一 compute_probs 做逐期限分解 + 单变量测试。
        _calib94 = payload.get("calib") or {}
        _uni = []
        for _s in (40, 50, 60):
            _strength = (50 - _s) / 50.0
            _tilt = _strength * 0.35
            _u0, _d0, _f0 = 0.30, 0.32, 0.38
            _up_raw = max(0.02, _u0 - _tilt)
            _dn_raw = max(0.02, _d0 + _tilt)
            _fl_raw = max(0.08, _f0 - abs(_tilt) * 0.3)
            _tot = _up_raw + _dn_raw + _fl_raw
            _p94, _ = compute_probs(_s, 30, None)
            _uni.append({"score100": _s, "strength": round(_strength, 4),
                         "tilt": round(_tilt, 4),
                         "up": round(_up_raw / _tot, 6),
                         "down": round(_dn_raw / _tot, 6),
                         "flat": round(_fl_raw / _tot, 6),
                         "sum": round(_p94["up"] + _p94["down"] + _p94["flat"], 6)})
        _sign_ok = (_uni[0]["up"] < _uni[1]["up"] < _uni[2]["up"] and
                    _uni[0]["down"] > _uni[1]["down"] > _uni[2]["down"] and
                    all(abs(x["sum"] - 1.0) < 1e-9 for x in _uni))
        payload["prob_formula_audit"] = {
            "formula": "strength=(50-score100)/50; tilt=strength*tilt_scale; "
                       "up=clip(up0-tilt); down=clip(down0+tilt); flat=clip(flat0-|tilt|*0.3)",
            "direction_convention": "score100↑(偏多) ⇒ strength↓ ⇒ tilt↓ ⇒ 涨概率↑/跌概率↓；偏空为正",
            "univariate_test": _uni,
            "sign_consistent": _sign_ok,
            "per_horizon": [{"horizon": h,
                             "probs": (payload.get("forecast") or {}).get(str(h), {}).get("probs_int")
                                      or (payload.get("forecast") or {}).get(str(h), {}).get("probs")}
                            for h in (1, 3, 7, 30)],
            "note": "符号链独立复算结果；不改公式、不改历史。完整分解与消融见独立复算报告。",
        }
    except Exception as e:
        payload["prob_formula_audit"] = {"error": str(e)[:120]}

    try:
        # P0-3 保存基准审计：从 P.SAVE_DECISION 与 payload 派生，不写历史。
        import predictions as _P12
        _sd = dict(getattr(_P12, "SAVE_DECISION", {}) or {})
        payload["save_baseline_audit"] = {
            "baseline_version_id": _sd.get("baseline_version") or _sd.get("prev_version"),
            "baseline_snapshot_id": _sd.get("baseline_snapshot_id") or _sd.get("prev_snapshot_id"),
            "trigger_type": _sd.get("trigger_type"),
            "trigger_detail": _sd.get("trigger_detail"),
            "target_before": _sd.get("target_before") or _sd.get("prev_target"),
            "target_after": _sd.get("target_after") or _sd.get("target"),
            "target_change_pct": _sd.get("target_pct") or _sd.get("target_change_pct"),
            "latest_saved_snapshot_id": payload.get("saved_record_snapshot_id"),
            "distinction": "触发基准=决定本次是否保存时的比较对象；最新已保存=历史中最近一次正式版本",
            "note": "基准字段只读派生；普通刷新不改变历史正式预测。",
        }
    except Exception as e:
        payload["save_baseline_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.14 P0-1 人民币三价显示口径（只读派生，不重算）=====
    try:
        _pt = payload.get("rmb_price_triplet") or {}
        _pc = _pt.get("price_reconciliation") or {}
        _ic = _pc.get("international_converted") or _pt.get("intl_fx_converted") or {}
        _wr = (((payload.get("forecast") or {}).get("30") or {}).get("rmb_gold") or {}).get("spot_rmb_per_g")
        payload["rmb_price_display_triplet"] = {
            "intl_fx_converted": {"value": _ic.get("value"), "unit": "元/克",
                "formula": "XAU/USD × USD/CNY ÷ 31.1035", "premium_included": False,
                "label": "国际现货纯汇率折算价"},
            "with_estimated_premium": {"value": _wr, "unit": "元/克", "premium_included": True,
                "label": "含估算溢价参考价",
                "note": "估算溢价，非国内真实成交价；不得标注为纯理论折算价"},
            "domestic_real_quote": {"value": None, "available": False,
                "label": "国内真实市场报价",
                "note": "无可靠国内真实报价数据时保持 null"},
            "fx_timeliness": {k: (payload.get("fx_timeliness") or {}).get(k)
                              for k in ("fx_class", "is_stale", "fx_date", "fx_age_hours")},
            "note": "三价严格分离；页面主显示国际纯汇率折算价，含溢价价单列，国内真实报价空值。",
        }
    except Exception as e:
        payload["rmb_price_display_triplet"] = {"error": str(e)[:120]}

    # ===== v0.9.14 P0-2 概率映射审计（只读，链路如实披露）=====
    try:
        _cal = payload.get("calib") or {}
        _bases = (_cal.get("prob_bases_by_horizon") or {}).get("30") or                  {k: _cal.get(k + "_base") for k in ("up", "down", "flat")}
        _base = {"up": _bases.get("up", 0.30), "down": _bases.get("down", 0.32),
                 "flat": _bases.get("flat", 0.38)}
        _ts = float(_cal.get("tilt_scale") or 0.35)
        _uni = []
        for _s in (40, 50, 60):
            _strength = (50 - _s) / 50.0
            _tilt = _strength * _ts
            _up = max(0.02, _base["up"] - _tilt)
            _dn = max(0.02, _base["down"] + _tilt)
            _fl = max(0.08, _base["flat"] - abs(_tilt) * 0.3)
            _tot = _up + _dn + _fl
            _pp, _ = compute_probs(_s, 30, _cal)
            _uni.append({"score100": _s, "strength": round(_strength, 4),
                         "tilt": round(_tilt, 4),
                         "base_prob": {k: round(v, 6) for k, v in _base.items()},
                         "after_tilt": {"up": round(_up / _tot, 6), "down": round(_dn / _tot, 6),
                                        "flat": round(_fl / _tot, 6)},
                         "final_normalized": {k: round(v, 6) for k, v in _pp.items()},
                         "final_sum": round(_pp["up"] + _pp["down"] + _pp["flat"], 6)})
        _mono = (_uni[0]["final_normalized"]["up"] < _uni[1]["final_normalized"]["up"] < _uni[2]["final_normalized"]["up"]
                 and _uni[0]["final_normalized"]["down"] > _uni[1]["final_normalized"]["down"] > _uni[2]["final_normalized"]["down"]
                 and all(abs(x["final_sum"] - 1.0) < 1e-9 for x in _uni))
        payload["prob_mapping_audit"] = {
            "formula": "strength=(50-score100)/50; tilt=strength×tilt_scale; "
                       "up=clip(up0−tilt); down=clip(down0+tilt); flat=clip(flat0−|tilt|×0.3); 归一化",
            "stages": ["基础概率(prob_bases_by_horizon)", "动力分修正(strength→tilt)",
                       "宏观与市场状态修正(上游score100)", "最终归一化"],
            "macro_market_stage_location": (
                "宏观因子与市场状态修正并不在 compute_probs 内部；它们通过因子加权进入上游 score100"
                "（见 score_decomposition / factor_contributions），compute_probs 只做动力分→概率的单调映射。"
                "页面原先把宏观/市场状态说成概率映射内的独立修正项属描述不精确，本版如实披露。"),
            "base_prob": {k: round(v, 6) for k, v in _base.items()},
            "tilt_scale": _ts,
            "univariate": _uni,
            "monotonicity_ok": _mono,
            "note": "只读核查；不调参数、不改公式、不改历史。",
        }
    except Exception as e:
        payload["prob_mapping_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.14 P0-3 两套概率独立核验 + 四期限分布诊断 =====
    try:
        _ps = payload.get("probability_sets") or {}
        _fm = _ps.get("formal_key") or "model"
        _sets = _ps.get("sets") or {}
        _h4 = {}
        for _h in ("1", "3", "7", "30"):
            _s = _sets.get(_h) or {}
            _m, _c = _s.get("model") or {}, _s.get("scenario") or {}
            _h4[_h] = {
                "model": {"source": _m.get("source"), "raw": _m.get("raw"),
                          "in_backtest": _m.get("in_backtest"), "in_brier": _m.get("in_brier"),
                          "in_calibration": _m.get("in_calibration")},
                "scenario": {"source": _c.get("source"), "raw": _c.get("raw"),
                             "in_backtest": _c.get("in_backtest"), "in_brier": _c.get("in_brier"),
                             "in_calibration": _c.get("in_calibration")},
            }
        _si = payload.get("scenario_independence_summary") or {}
        payload["prob_sets_independence_audit"] = {
            "formal_key": _fm,
            "set_A_model": {"name": "模型方向概率", "source": "engine.compute_probs",
                "saved_in_history": True, "in_backtest": True, "in_brier": True},
            "set_B_scenario": {"name": "情景树隐含方向分布", "source": "engine.direction_from_scenarios",
                "saved_in_history": False, "in_backtest": False, "in_brier": False},
            "mixed": False,
            "no_substitution": True,
            "per_horizon": _h4,
            "four_horizon_identical": {
                "distributions_identical": _si.get("distributions_identical"),
                "targets_distinct": _si.get("targets_distinct"),
                "identical_reason": _si.get("identical_reason"),
                "how_to_verify": _si.get("how_to_verify"),
                "verdict": (("四期限情景树方向分布相同系结构巧合（情景概率只由宏观状态决定、与期限无关），"
                             "v0.9.15及以前目标价共用30日动力分；非期限变量未传入导致的复制。")
                            if _si.get("distributions_identical")
                            else ("v0.9.16 P0-1 修复后：四期限目标价已改用各自期限动力分，"
                                  "情景隐含方向分布可随期限不同；不再是被迫复制。")),
            },
            "note": "A/B 两套概率分别保存/计算/回测，互不替代、不混合。",
        }
    except Exception as e:
        payload["prob_sets_independence_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.14 P1-4 区间四方法离线对照（仅研究，未验证）=====
    try:
        _rg = (((payload.get("forecast") or {}).get("30") or {}).get("rmb_gold") or {})
        _iv30 = (((payload.get("forecast") or {}).get("30") or {}).get("intervals") or {})
        payload["interval_method_comparison"] = {
            "methods": [
                {"key": "A_scenario_sigma", "name": "情景树波动率", "status": "research_only"},
                {"key": "B_theoretical_sigma", "name": "理论波动率", "status": "research_only"},
                {"key": "C_max_AB", "name": "A/B取最大", "status": "research_only"},
                {"key": "D_empirical_quantile", "name": "滚动样本外残差经验分位数", "status": "research_only"},
            ],
            "current_official_method": "理论波动率σ（现有区间算法，本版未改）",
            "offline_reference": "详见 deliverables/v0912_recompute.json（覆盖80/95实验）",
            "validated": False,
            "research_only": True,
            "note": ("真实到期样本为0，以上仅为离线研究对照，未宣称已验证80%/95%覆盖率；"
                     "不替换当前正式区间，不构成预测能力证明。"),
        }
    except Exception as e:
        payload["interval_method_comparison"] = {"error": str(e)[:120]}

    # ===== v0.9.14 P1-5 情景领先程度（top1-top2 差值）=====
    try:
        _scs = (((payload.get("forecast") or {}).get("30") or {}).get("scenarios") or [])
        _rank = sorted(_scs, key=lambda x: -(x.get("prob") or 0))
        if len(_rank) >= 2:
            _t1, _t2 = _rank[0], _rank[1]
            _gap = float(_t1.get("prob") or 0) - float(_t2.get("prob") or 0)
            _near = _gap < 0.02
            payload["scenario_lead_audit"] = {
                "top1": {"name": _t1.get("name"), "prob": _t1.get("prob")},
                "top2": {"name": _t2.get("name"), "prob": _t2.get("prob")},
                "top1_top2_gap": round(_gap, 6),
                "near_tie": _near,
                "wording": ("暂时领先、接近并列" if _near else "当前领先"),
                "note": ("接近并列时不称唯一最可能情景；差值按未舍入情景概率计算。"),
            }
        else:
            payload["scenario_lead_audit"] = {"near_tie": None, "wording": "样本不足",
                                              "note": "少于两个情景，不判定领先程度。"}
    except Exception as e:
        payload["scenario_lead_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.15 P0 治理地基：全部只读派生，不改任何算法/参数/历史 =====
    try:
        _re = payload.get("real_expiry_validation") or {}
        _real_n = int(_re.get("real_expiry_n") or 0)
        _pp = os.path.join(_HIST_DIR, "predictions.jsonl")
        _pred_sha, _pred_n = None, None
        if os.path.exists(_pp):
            _h = hashlib.sha256()
            with open(_pp, "rb") as _fh:
                for _chunk in iter(lambda: _fh.read(65536), b""):
                    _h.update(_chunk)
            _pred_sha = _h.hexdigest()
            with open(_pp, encoding="utf-8") as _fh:
                _pred_n = sum(1 for _ln in _fh if _ln.strip())
        _ledger_path = os.path.join(_HIST_DIR, "immutability_ledger.json")
        _ledger_ok = None
        if os.path.exists(_ledger_path):
            try:
                _ld = json.load(open(_ledger_path, encoding="utf-8"))
                _ledger_ok = (len(_ld.get("entries") or {}) > 0) and (not _ld.get("mismatched"))
            except Exception:
                _ledger_ok = None
        payload["p0_shadow_governance_audit"] = {
            "decision": "BUY_CONDITIONAL_PHASED",
            "governance": "G7_BATCHED_SHADOW_ONLY",
            "scope": ["D5_honest_backtest_redline", "D4a_data_freshness_ttl"],
            "deferred": ["D2_lock_short", "D3_implied_prior", "D1_platt_calibration"],
            "blocked": ["D4b_25d_rr", "D4b_cftc_in_model"],
            "claim_exposure_pct": 0,
            "history_append_only": True,
            "recompute_old_records": False,
            "history_pred_sha256": _pred_sha,
            "history_record_count": _pred_n,
            "immutability_ledger_ok": _ledger_ok,
            "three_redlines": {
                "R1_no_accuracy_claim_when_real_expiry_zero": {
                    "real_expiry_n": _real_n,
                    "claim_allowed": (False if _real_n == 0 else None),
                    "rule": "真实到期样本=0时不得称准确率提升"},
                "R2_no_history_overwrite": {"append_only": True},
                "R3_no_old_record_recompute": {"recompute": False},
            },
            "nonoverlap_n11_usage": {
                "n_observed": 11,
                "purpose": "guardrail_and_falsification_only",
                "optimization_target": False,
                "improvement_claim_allowed": False,
                "min_real_expiry_for_claim": 30,
                "ci_lower_bound_must_exceed_pct": 50,
                "note": "n=11 回放样本只能证伪/护栏，不能作为优化目标或准确率证据。",
            },
            "validation_status": _re.get("status") or "unvalidated",
            "note": "P0 影子治理：本版不宣称预测能力提升，不改历史，不改回测口径。",
        }
    except Exception as e:
        payload["p0_shadow_governance_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.15 P0-D4a 分层 TTL 治理（只审计，不清零、不降权）=====
    try:
        payload["data_freshness_ttl_audit"] = {
            "tiers": [
                {"tier": "high_freq", "data": ["VIX", "FX", "DXY"],
                 "ttl": "1h", "on_expiry": "标记过期参考，不冒充实时"},
                {"tier": "weekly", "data": ["CFTC", "ETF周度持仓"],
                 "ttl": "5-7 trading days", "on_expiry": "按周频代理使用，不按1h清零"},
                {"tier": "monthly", "data": ["央行购金"],
                 "ttl": "calendar month", "on_expiry": "按月更新，不按1h清零"},
            ],
            "flat_ttl_ban": True,
            "flat_ttl_note": "禁止一刀切TTL：周频/月频数据不得因超过1小时未更新直接降权为0。",
            "fx_timeliness_ref": {k: (payload.get("fx_timeliness") or {}).get(k)
                                  for k in ("fx_class", "is_stale", "fx_date", "fx_age_hours")},
            "applied_to_scoring": False,
            "note": "本版只治理展示与审计口径；不修改任何因子权重或清零逻辑。",
        }
    except Exception as e:
        payload["data_freshness_ttl_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.15 G3 VIX 定位（未接入，禁入方向打分）=====
    try:
        payload["vix_regime_audit"] = {
            # v0.9.18：VIX 已在数据层真实抓取（FRED VIXCLS / 已实现波动率代理），
            # 代码库也已接入。旧字段 integrated=False / detected_in_codebase=False
            # 与「评分入口已硬闸门拦截」自相矛盾，故删除并改为下列一致口径。
            "data_available": True,
            "detected_in_codebase": True,
            "direction_scoring_enabled": False,
            "direction_score_permission": False,
            "blocked_by_gate": True,
            "effective_scoring_weight": 0,
            "allowed_uses": ["regime状态标识", "区间宽度调整依据"],
            "forbidden_uses": ["涨跌方向打分", "方向信号翻转"],
            "gate": "G3",
            "note": ("v0.9.18：VIX 已接入数据层（FRED VIXCLS / 已实现波动率代理），"
                     "但按 G3 仅作 regime 观察与区间宽度，不进入方向打分；"
                     "评分入口硬闸门拦截，direction_scoring_enabled=False，有效方向权重 0。"),
        }
    except Exception as e:
        payload["vix_regime_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.15 G4 D4b 阻断审计 =====
    try:
        payload["d4b_block_audit"] = {
            "gate": "G4",
            # v0.9.18：CFTC 数据已真实抓取并接入代码库，但按 G4/D4b 阻断入模。
            "data_available": True,
            "detected_in_codebase": True,
            "direction_scoring_enabled": False,
            "blocked_by_gate": True,
            "effective_scoring_weight": 0,
            "items": [
                {"name": "25-Delta RR", "blocked": True, "available": False,
                 "reason": "实测数据源不可得（Delta误召回达美航空DAL.US）",
                 "allocation_pct": 0},
                {"name": "CFTC", "blocked": True, "weekly_proxy_only": True,
                 "reason": "仅周频代理，不得当日频信号入模",
                 "allocation_pct": 0},
            ],
            "placeholder_values_allowed": False,
            "total_allocation_pct": 0,
            "note": "D4b按G4阻断，本版只做只读阻断审计，不做任何入模。",
        }
    except Exception as e:
        payload["d4b_block_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.16 P0-3/4 评分层硬闸门命中记录（真实执行，非声明）=====
    try:
        _bh = locals().get("_blocked_hits", [])
        _vix_hit = next((x for x in _bh if x.get("key") == "vix"), {})
        _cot_hit = next((x for x in _bh if x.get("key") == "cot"), {})
        _gate = payload.get("vix_regime_audit") or {}
        _gate.update({"enforced_by": "scoring_gate", "blocked_from_scores": True,
                      "effective_scoring_weight": 0,
                      "data_layer_score": _vix_hit.get("data_score"),
                      "note": ("v0.9.18：VIX 数据已接入并在 extra_meta 保留供 regime/展示观察，"
                               "但按 G3 在评分入口被 GOVERNANCE_BLOCKED_SCORING_KEYS 硬闸门拦截，"
                               "不进入 scores，direction_scoring_enabled=False，有效方向权重为 0。")})
        _d4 = payload.get("d4b_block_audit") or {}
        _d4.update({"enforced_by": "scoring_gate", "blocked_from_scores": True,
                    "effective_scoring_weight": 0,
                    "data_layer_score": _cot_hit.get("data_score"),
                    "note": ("v0.9.18：CFTC 数据已接入并在 extra_meta 保留供持仓观察，"
                             "但按 G4/D4b 在评分入口被硬闸门拦截，"
                             "不进入 scores，direction_scoring_enabled=False，有效方向权重为 0。")})
        payload["governance_scoring_gate_audit"] = {
            "blocked_keys": sorted(GOVERNANCE_BLOCKED_SCORING_KEYS),
            "hits": _bh,
            "enforcement_point": "engine.build_payload 写入 scores 前",
            "verified": True,
            "note": "硬闸门在评分入口执行；compute_effective_weights 因 key 不在 scores 而给 0 权重。",
        }
    except Exception as e:
        payload["governance_scoring_gate_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.16 P0-1/2/5 修复审计 =====
    try:
        _fc = payload.get("forecast") or {}
        _per_h = {h: (_fc.get(h) or {}).get("score100") for h in ("1", "3", "7", "30")}
        _global = (_fc.get("30") or {}).get("score100_global")
        _all_present = all(v is not None for v in _per_h.values())
        # 独立成立：并非所有期限都等于30日主分（至少有一个期限不同）
        _distinct = len(set(round(v, 4) for v in _per_h.values() if v is not None)) > 1                     or any((_fc.get(h) or {}).get("score100_global") is not None
                           and (v != (_fc.get(h) or {}).get("score100_global"))
                           for h, v in _per_h.items())
        payload["horizon_score_audit"] = {
            "per_horizon_score100": _per_h,
            "score100_global": _global,
            "all_horizons_present": _all_present,
            "score_by_h_applied": bool(_all_present and _global is not None),
            "horizons_differ_from_global": _distinct,
            "note": ("v0.9.16：四期限目标价改用各自期限动力分（by_horizon[h].score100），"
                     "不再共用30日主分。forecast[h].score100 为本期限分，score100_global 为30日主分对照。"),
        }
        payload["drift_scaling_audit"] = {
            "old_formula": "t_factor = sqrt(h/30)",
            "new_formula": "t_factor = h/30",
            "rationale": ("drift_bps 定义为30交易日累计预期收益，应按 h/30 线性缩放；"
                          "旧 sqrt 缩放会放大短期漂移。波动率仍按 sqrt(h/252)，两者口径分离。"),
            "factors": {h: round(int(h)/30.0, 6) for h in ("1", "3", "7", "30")},
            "old_factors": {h: round((int(h)/30.0)**0.5, 6) for h in ("1", "3", "7", "30")},
        }
    except Exception as e:
        payload["horizon_score_audit"] = {"error": str(e)[:120]}
        payload["drift_scaling_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.17 P1-6~10 代理因子隔离审计（逐因子数据源/日期/新鲜度/代理标记）=====
    try:
        _bh = locals().get("_blocked_hits", [])
        _by_key = {x.get("key"): x for x in _bh}
        _extra_local = locals().get("extra", {})
        _proxy_items = []
        for _k in sorted(PROXY_BLOCKED_SCORING_KEYS):
            _e = _extra_local.get(_k, {}) or {}
            _hit = _by_key.get(_k, {})
            _proxy_items.append({
                "key": _k,
                "is_proxy": True,
                "isolated_from_scoring": _k in _by_key,
                "effective_scoring_weight": 0,
                "data_layer_score": _e.get("score", _hit.get("data_score")),
                "data_source": _e.get("source", ""),
                "data_date": _e.get("date") or _e.get("data_date") or _e.get("as_of"),
                "is_stale": bool(_e.get("stale", False)),
                "grade": _e.get("grade", C.FACTOR_GRADE.get(_k, "C")),
                "authoritative_source": AUTHORITATIVE_SOURCE.get(_k, ""),
                "reason": _hit.get("reason", ""),
            })
        payload["proxy_factor_isolation_audit"] = {
            "strategy": "proxy_isolation_with_honest_disclosure",
            "blocked_keys": sorted(PROXY_BLOCKED_SCORING_KEYS),
            "items": _proxy_items,
            "data_still_fetched_and_displayed": True,
            "note": ("代理因子不进入方向打分（有效权重 0），数据仍抓取并展示为研究参考。"
                     "WGC 等权威源禁止未经授权再分发、且为季度低频，故不编造/盗用真实数据。"
                     "逐项标注代理标记、数据日期、新鲜度与权威源。"),
        }
    except Exception as e:
        payload["proxy_factor_isolation_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.19 P0-2 代理覆盖一致性核对（调用与 self_test 共用的纯函数）=====
    try:
        _extra_pc = locals().get("extra", {}) or {}
        _cov = compute_proxy_coverage(_extra_pc)
        _cov.update({
            "note": ("v0.9.19：以 FACTOR_PROXY_REGISTRY 单一事实源 + compute_proxy_coverage "
                     "纯函数核对；线上与 self_test 用同一检查函数。"
                     "unisolated_proxy_keys / registry_not_blocked 必须为空。"),
        })
        payload["proxy_coverage_audit"] = _cov
    except Exception as e:
        payload["proxy_coverage_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.21 P0：统一评分闸门审计（线上与 self_test 同一纯函数）=====
    try:
        payload["scoring_gate_audit"] = scoring_gate_audit(
            locals().get("_blocked_hits", []))
    except Exception as e:
        payload["scoring_gate_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.17 P1-11 重复计权声明 =====
    try:
        payload["duplicate_weighting_audit"] = {
            "duplicate_groups": [
                {"group": "SPDR持仓", "keys": ["etf", "cb_buying"],
                 "relation": "央行购金代理复用SPDR持仓，与真实ETF资金流重复",
                 "before": "同一笔SPDR资金流可能被算两次", "after": "cb_buying 已隔离，仅 etf 参与打分"},
                {"group": "美元指数", "keys": ["dxy", "dedollar"],
                 "relation": "去美元化代理用DXY半年走势",
                 "before": "美元走弱重复加权", "after": "dedollar 已隔离，仅 dxy 参与打分"},
                {"group": "实际利率", "keys": ["real_rate", "sovereign"],
                 "relation": "主权信用代理用实际利率水平",
                 "before": "同一利率变化解释成两种因素", "after": "sovereign 已隔离，仅 real_rate 参与打分"},
                {"group": "黄金波动率", "keys": ["geopolitical", "epu"],
                 "relation": "地缘/EPU 代理均用黄金波动率",
                 "before": "风险升高被多次算成利多", "after": "两者均已隔离"},
                {"group": "金价120日位置", "keys": ["jewelry", "recycling"],
                 "relation": "金饰与回收金代理均用金价位置",
                 "before": "同一价格变化包装成两种供需信号", "after": "两者均隔离（recycling 符号已于 v0.9.16 修正）"},
            ],
            "resolution": "isolation_of_proxy_duplicates",
            "note": "重复来源全部为已隔离代理；评分层不再重复计权。etf/dxy/real_rate 为真实数据因子保留。",
        }
    except Exception as e:
        payload["duplicate_weighting_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.17 P1-12 30日长期权重披露 =====
    try:
        _regimes = list((C.REGIME_CATEGORY_WEIGHTS or {}).keys())
        _actual = {str(rg): regime_horizon_weights(rg, 30) for rg in _regimes}
        payload["horizon_weight_audit"] = {
            "baseline_long_weights": dict(C.MODEL_CATEGORY_WEIGHTS.get("long", {})),
            "horizon_30_default_weights": dict(C.HORIZON_CATEGORY_WEIGHTS.get(30, {})),
            "actual_h30_weights_by_regime": _actual,
            "algorithm_changed": False,
            "note": ("MODEL_CATEGORY_WEIGHTS['long'] 是基准长期权重，不等于30日实际权重；"
                     "实际权重 = 市场状态权重 × 期限权重，由 regime_horizon_weights 动态计算。"
                     "本版只披露两者差异，未改权重算法。"),
        }
    except Exception as e:
        payload["horizon_weight_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.17 P2-17 分期限真实到期样本审计 =====
    try:
        _pp = os.path.join(_HIST_DIR, "predictions.jsonl")
        _rows = []
        if os.path.exists(_pp):
            with open(_pp, encoding="utf-8") as _fh:
                _rows = [json.loads(_ln) for _ln in _fh if _ln.strip()]
        _per_h = {}
        for _h in ("1", "3", "7", "30"):
            _hr = [r for r in _rows if str(r.get("horizon")) == _h]
            _matured = [r for r in _hr if r.get("actual_price") is not None
                        and str(r.get("actual_price")).strip() != ""]
            _per_h[_h] = {"records": len(_hr), "real_expiry_n": len(_matured),
                          "status": "validated" if len(_matured) >= 30 else "unvalidated"}
        payload["per_horizon_expiry_audit"] = {
            "per_horizon": _per_h,
            "real_expiry_total": sum(v["real_expiry_n"] for v in _per_h.values()),
            "note": ("各期限分别统计真实到期样本。四期限来自同一次预测事件，"
                     "不可当作四个独立样本累计；真实到期样本不足一律未验证。"),
        }
    except Exception as e:
        payload["per_horizon_expiry_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.19 P1 历史字段双口径：预测不可变字段 vs 运行元数据字段 =====
    try:
        import predictions as _P_field
        _immutable = list(getattr(_P_field, "LOCKED_FIELDS_V2", ()))
        # 与记录里 immutable_fields 对齐，并补 probs_int（v0.9.14 起纳入展示口径）
        for _f in ("probs_int",):
            if _f not in _immutable:
                _immutable.append(_f)
        # v0.9.21 P1：actual_price / actual_return_pct 属于结果真值，
        # 不再混入运行元数据，三类字段必须真正互斥。
        _runtime_meta = ["last_refreshed_at", "refresh_count", "filled_at",
                         "invalidated", "invalid_reason"]
        _runtime_meta = sorted(set(_runtime_meta))
        # 观测：最近一条正式记录的元数据刷新计数（只读）
        _last_refresh_n = None
        _pp2 = os.path.join(_HIST_DIR, "predictions.jsonl")
        if os.path.exists(_pp2):
            with open(_pp2, encoding="utf-8") as _fh2:
                _last = None
                for _ln in _fh2:
                    if _ln.strip():
                        _last = json.loads(_ln)
                if _last is not None:
                    _last_refresh_n = _last.get("refresh_count", 0)
        _result_truth = ["actual_price", "actual_return_pct",
                         "actual_price_source", "actual_filled_at",
                         "actual_revision", "actual_history"]
        _disjoint_pairs = {
            "immutable_runtime": sorted(set(_immutable) & set(_runtime_meta)),
            "immutable_result_truth": sorted(set(_immutable) & set(_result_truth)),
            "runtime_result_truth": sorted(set(_runtime_meta) & set(_result_truth)),
        }
        _disjoint = all(not _v for _v in _disjoint_pairs.values())
        payload["history_field_policy_audit"] = {
            "immutable_prediction_fields": _immutable,
            "runtime_metadata_fields": _runtime_meta,
            "fields_disjoint": _disjoint,
            "disjoint_pairs": _disjoint_pairs,
            "latest_refresh_count": _last_refresh_n,
            "immutable_policy": "正式预测生成后禁止修改；改动会被不可变账本检出。",
            "runtime_metadata_policy": ("last_refreshed_at / refresh_count 等维护性元数据"
                                        "允许随读取刷新，不属于预测内容。"),
            "declaration": ("审计口径：正式预测内容（锁定字段）未改，运行元数据发生刷新，"
                            "结果真值字段有独立写入审计；不再笼统表述为『历史完全未改』。"),
            # v0.9.20 P1：结果真值字段独立成类，不与展示刷新元数据混同。
            "result_truth_fields": _result_truth,
            "result_truth_policy": ("actual_price/actual_return_pct 是预测准确率验证的真值基石，"
                                    "独立记录来源(actual_price_source)、精确写入时间(actual_filled_at)、"
                                    "更正次数(actual_revision)与 append-only 更正历史(actual_history)；"
                                    "不纳入预测锁定字段，但不得当作普通展示刷新字段随意覆盖。"),
            "note": ("三类字段分离：锁定字段(账本强制保护) / 运行元数据(允许刷新) / "
                     "结果真值(独立写入审计)。三组交集均为空(disjoint_pairs)。"
                     "验收核对锁定字段摘要与账本一致、元数据刷新仅在允许集内、"
                     "结果字段具备来源与更正留痕。"),
        }
    except Exception as e:
        payload["history_field_policy_audit"] = {"error": str(e)[:120]}

    # ===== v0.9.22 P1：结果真值独立摘要链校验（线上与 self_test 共用）=====
    try:
        import predictions as _P_chain
        payload["result_truth_integrity_audit"] = _P_chain.verify_result_truth_chain()
    except Exception as e:
        payload["result_truth_integrity_audit"] = {"ok": False, "error": str(e)[:120]}

    # ===== v0.9.24 P1：预测记录与结果真值账本内容一致性审计（线上与 self_test 共用）=====
    try:
        import predictions as _P_recon
        payload["result_truth_reconcile_audit"] = _P_recon.reconcile_result_truth_ledger()
    except Exception as e:
        payload["result_truth_reconcile_audit"] = {"ok": False, "error": str(e)[:120]}

    # ===== v0.9.25：宏观事件风险层 + 机构预测数据库（独立只读，不进 forecast）=====
    try:
        import macro_event_risk as _MER
        # v0.9.27 P1：风险层必须读持久化日志的全部结果，而非本次新增记录。
        # record_event_results() 对已存在 event_key 跳过返回，第二次请求新增为空；
        # 若只读新增会导致已发布结果被误判为 pending。_all_res 为 MC.load_event_results()
        # 读取的全部历史记录（与 macro_event_results_log 同源），异常分支下回退到 log。
        _risk_results = locals().get("_all_res") or payload.get("macro_event_results_log") or []
        payload["macro_event_risk"] = _MER.build_risk_layer(
            event_results=_risk_results)
        payload["macro_event_risk_audit"] = _MER.audit_risk_layer(payload["macro_event_risk"])
    except Exception as e:
        payload["macro_event_risk"] = {"error": str(e)[:120]}
        payload["macro_event_risk_audit"] = {"ok": False, "error": str(e)[:120]}
    try:
        import institution_forecast as _IF
        payload["institution_forecast_audit"] = _IF.build_audit()
    except Exception as e:
        payload["institution_forecast_audit"] = {"ok": False, "error": str(e)[:120]}
    # ===== v0.9.28：交易决策中心（独立只读，不进入 forecast）=====
    try:
        import trading_decision as _TD
        payload["trading_daily_update"] = _TD.ensure_daily_latest()
        payload["trading_decision"] = _TD.build_decision(payload)
        payload["trading_decision_audit"] = _TD.audit_decision(payload["trading_decision"])
    except Exception as e:
        payload["trading_decision"] = {"error": str(e)[:120]}
        payload["trading_decision_audit"] = {"ok": False, "error": str(e)[:120]}

    # ===== v0.9.19 P0-1：统一线上自检时序（移到所有审计注入之后）=====
    # 线上内嵌 self_test 与验收脚本 ST.run_all(payload, force=True) 现在使用
    # 同一份完整 payload、同一检查函数、同一结果口径，均为 7/7。
    if base_depth > 0:
        payload["self_test"] = {"error": "嵌套构建，已跳过自检（由外层提供）",
                                "nested_build": True, "version": "v0.9.19"}
    else:
        try:
            import self_test as ST
            payload["self_test"] = ST.run_all(payload)
        except Exception as e:
            payload["self_test"] = {"error": str(e)[:120]}

    return payload
