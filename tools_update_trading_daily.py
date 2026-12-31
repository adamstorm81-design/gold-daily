# -*- coding: utf-8 -*-
"""v0.9.35 交易决策独立日线更新器（不触碰冻结快照与预测账本）。

冻结快照 history/xau_long_history.json 是回测/训练哈希的冻结输入，任何修改都会破坏
历史保护与验收基线。交易决策层的最新日线走独立文件 history/xau_daily_latest.json：
  1. 合并顺序 frozen -> cached -> fetched，抓取失败时绝不回退已有最新有效缓存；
  2. 抓取失败或无新增有效日线时不更新成功时间，单独记录 last_attempt_at / last_error / next_retry_at；
  3. 明确 Asia/Shanghai (UTC+8) 时区；新浪返回的当日盘中 bar 标记 intraday 并排除出已收盘序列；
  4. 记录覆盖冻结快照的修订依据（旧值/新值/来源/原因）；
  5. 单进程文件锁，避免并发更新冲突；不写 predictions.jsonl / result_truth_ledger.json / calib.json。

命令行：python tools_update_trading_daily.py
"""
import datetime
import hashlib
import json
import math
import os
import re
import subprocess
import time

BASE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(BASE, "history")
FROZEN_PATH = os.path.join(HIST, "xau_long_history.json")
OUT_PATH = os.path.join(HIST, "xau_daily_latest.json")
STATUS_PATH = OUT_PATH.replace(".json", "_status.json")
LOCK_PATH = OUT_PATH + ".lock"
UPDATE_VERSION = "v0.9.35"
MAX_ROWS = 1200  # 与冻结快照窗口长度一致，避免指标窗口口径突变
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))
SUCCESS_TTL_SEC = 900
RETRY_AFTER_FAILURE_SEC = 120
LOCK_STALE_SEC = 120
LOCK_BLOCKED_THRESHOLD = 3
LOCK_BLOCKED_SEC = 300
BAR_CLOSE_RULE = "bar_date < 北京时间参考日(Asia/Shanghai UTC+8) 视为已收盘；当日 bar 标记 intraday 排除"
import config as C
SINA_URL = C.SINA_XAU_URL
SINA_HEADERS = C.SINA_HEADERS


def now_beijing():
    """统一使用 Asia/Shanghai (UTC+8)，不依赖本机时区。"""
    return datetime.datetime.now(BEIJING_TZ)


def _as_beijing(now):
    if now is None:
        return now_beijing()
    if now.tzinfo is None:
        return now.replace(tzinfo=BEIJING_TZ)
    return now.astimezone(BEIJING_TZ)


def _iso(ts):
    return _as_beijing(ts).strftime("%Y-%m-%d %H:%M:%S")


def _parse_iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING_TZ)
    except Exception:
        return None


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _valid_row(r):
    if not isinstance(r, dict):
        return False
    d = r.get("date")
    if not isinstance(d, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        return False
    try:
        datetime.date.fromisoformat(d)
        vals = [float(r[k]) for k in ("open", "high", "low", "close")]
    except Exception:
        return False
    if any(not math.isfinite(v) or v <= 0 for v in vals):
        return False
    o, h, l, c = vals
    if h < max(o, c) - 0.01 or l > min(o, c) + 0.01 or h < l:
        return False
    return True


def _norm(r):
    out = {"date": r["date"], "open": float(r["open"]), "high": float(r["high"]),
           "low": float(r["low"]), "close": float(r["close"]),
           "vol": float(r.get("vol", r.get("volume", 0)) or 0)}
    for k in ("bar_date", "bar_status", "source_timestamp"):
        if r.get(k) is not None:
            out[k] = r[k]
    return out


def _load_frozen():
    if not os.path.exists(FROZEN_PATH):
        return []
    with open(FROZEN_PATH, encoding="utf-8") as fh:
        rows = json.load(fh)
    return [_norm(r) for r in rows if _valid_row(r)] if isinstance(rows, list) else []


def _load_frozen_meta():
    """冻结快照元数据（若存在）；用于修订依据证据判断。"""
    if not os.path.exists(FROZEN_PATH):
        return {}
    try:
        with open(FROZEN_PATH, encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict):
            return {k: v for k, v in obj.items() if k != "rows"}
    except Exception:
        pass
    return {}


def load_rows():
    """读取独立日线文件；兼容 dict(rows) 与裸 list。"""
    if not os.path.exists(OUT_PATH):
        return [], None
    try:
        with open(OUT_PATH, encoding="utf-8") as fh:
            obj = json.load(fh)
        rows = obj.get("rows") if isinstance(obj, dict) else obj
        if not isinstance(rows, list):
            return [], None
        good = [_norm(r) for r in rows if _valid_row(r)]
        return good, (obj if isinstance(obj, dict) else None)
    except Exception:
        return [], None


def fetch_sina_daily(timeout=5, tries=2, now=None):
    """抓取新浪日线并按 UTC+8 日期分离当日未收盘盘中 bar。

    返回 (closed_rows, intraday_bar)。新浪会把当日未收盘价作为最后一根日线返回，
    因此仅 date < 北京时间当日 的 bar 视为已收盘（bar_status=closed）。
    """
    import requests
    now_dt = _as_beijing(now)
    ref_date = now_dt.date().isoformat()
    last = None
    for i in range(tries):
        try:
            r = requests.get(SINA_URL, timeout=timeout, headers=SINA_HEADERS)
            r.raise_for_status()
            m = re.search(r"var _XAU=\((.*)\);?", r.text, re.S)
            if not m:
                raise ValueError("无法解析新浪日线数据")
            arr = json.loads(m.group(1))
            out = []
            for x in arr:
                row = {"date": x.get("date"), "open": x.get("open"),
                       "high": x.get("high"), "low": x.get("low"),
                       "close": x.get("close"), "vol": x.get("volume", 0)}
                if _valid_row(row):
                    out.append(_norm(row))
            if not out:
                raise ValueError("新浪日线无有效记录")
            received_at = _iso(now_dt)
            for row in out:
                row["bar_date"] = row["date"]
                row["bar_status"] = "closed" if row["date"] < ref_date else "intraday"
                row["source_timestamp"] = "sina_bar_close_rule:date<reference_date(UTC+8)"
            closed = [row for row in out if row["date"] < ref_date]
            intraday = [row for row in out if row["date"] == ref_date]
            future = [row for row in out if row["date"] > ref_date]
            if future:
                raise ValueError("新浪日线包含未来日期: %s" % future[-1]["date"])
            if not closed:
                raise ValueError("新浪日线无已收盘记录")
            ib = intraday[-1] if intraday else None
            if ib:
                ib["received_at"] = received_at
                ib["source_timestamp"] = received_at
            return closed, ib
        except Exception as e:
            last = e
            if i + 1 < tries:
                time.sleep(0.3 * (i + 1))
    raise last


def _revisions(frozen, merged, frozen_meta=None):
    """记录独立日线覆盖冻结快照同日 OHLC 的修订依据。

    v0.9.33：默认 source_refresh；仅当冻结快照元数据显式提供原始快照时间与
    intraday_snapshot_date 证据时，才允许标注 intraday_snapshot_to_closed_bar，
    不凭「最后一天有差异」推断原因。
    """
    fmap = {r["date"]: r for r in frozen}
    fm = frozen_meta or {}
    evidence_date = fm.get("intraday_snapshot_date")
    evidence = bool(evidence_date and fm.get("snapshot_time") and fm.get("source"))
    out = []
    for d in sorted(fmap):
        f = fmap[d]
        m = merged.get(d)
        if not m:
            continue
        if any(abs(float(f[k]) - float(m[k])) > 0.005 for k in ("open", "high", "low", "close")):
            out.append({
                "date": d,
                "source": "sina",
                "bar_status": "closed",
                "revision_reason": ("intraday_snapshot_to_closed_bar"
                                    if evidence and d == evidence_date else "source_refresh"),
                "evidence": ("frozen_snapshot_meta" if evidence and d == evidence_date
                             else "no_intraday_evidence"),
                "previous_open": f["open"], "previous_high": f["high"],
                "previous_low": f["low"], "previous_close": f["close"],
                "open": m["open"], "high": m["high"], "low": m["low"], "close": m["close"],
                "close_diff": round(m["close"] - f["close"], 4),
            })
    return out


def _process_alive(pid):
    """v0.9.35：判断锁 token 中记录的持有进程是否仍存活。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                                 capture_output=True, timeout=3)
            txt = (out.stdout or b"").decode("mbcs", errors="replace")
            return str(pid) in txt
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _lock_info():
    """v0.9.35：读取锁 token；兼容旧版纯时间戳锁文件。"""
    if not os.path.exists(LOCK_PATH):
        return None
    try:
        age = max(0.0, time.time() - os.path.getmtime(LOCK_PATH))
        with open(LOCK_PATH, encoding="utf-8") as fh:
            raw = fh.read().strip()
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                obj["age_sec"] = round(age, 2)
                return obj
        except Exception:
            pass
        return {"legacy": True, "timestamp": raw, "age_sec": round(age, 2)}
    except Exception:
        return None


def _write_lock_token(token):
    """原子替换锁文件；不调用 os.remove，避免安全删除钩子拦截导致锁残留。"""
    tmp = LOCK_PATH + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(token, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, LOCK_PATH)


def _acquire_lock(now_dt):
    """v0.9.35：返回 (token, info)；陈旧锁或持有进程已退出时原子接管。"""
    info = _lock_info()
    stale = False
    reason = None
    if info is None:
        stale, reason = True, "absent"
    elif info.get("released") is True:
        stale, reason = True, "released"
    elif info.get("legacy"):
        try:
            lock_dt = datetime.datetime.fromisoformat(str(info.get("timestamp"))[:19])
            if (now_dt - lock_dt.replace(tzinfo=BEIJING_TZ)).total_seconds() > LOCK_STALE_SEC:
                stale, reason = True, "stale_timestamp"
        except Exception:
            stale, reason = True, "unparseable"
    else:
        holder = info.get("pid")
        if holder and not _process_alive(holder):
            stale, reason = True, "holder_dead"
        elif float(info.get("age_sec") or 0) > LOCK_STALE_SEC:
            stale, reason = True, "stale_age"
    if not stale:
        return None, {"locked": True, "holder": info, "reason": "active_lock"}
    token = {"pid": os.getpid(), "started_at": _iso(now_dt), "released": False,
             "token": hashlib.sha1(("%s|%s" % (os.getpid(), _iso(now_dt))).encode("utf-8")).hexdigest()[:12]}
    try:
        _write_lock_token(token)
        return token, {"locked": False, "recovered": reason != "absent",
                       "recover_reason": reason, "previous": info}
    except Exception:
        return None, {"locked": True, "holder": info, "reason": "claim_failed"}


def _release_lock(token):
    """v0.9.35：以 released 标记原子替换锁文件，不删除文件。"""
    if token is None:
        return
    try:
        _write_lock_token({"pid": token.get("pid"), "released": True,
                           "released_at": _iso(None), "token": token.get("token")})
    except Exception:
        pass


def _health_fields(st_file, skipped, ts, lock_info=None):
    """健康态字段：任何正常完成（含节流/退避）都会清零连续 locked。"""
    info = lock_info or {}
    return {
        "consecutive_locked": 0,
        "first_locked_at": None,
        "last_skip_reason": skipped,
        "update_health": "healthy",
        "lock_stale_recovered": int(st_file.get("lock_stale_recovered") or 0)
                               + (1 if info.get("recovered") else 0),
        "lock_last_recover_reason": info.get("recover_reason"),
        "last_successful_fetch_at": st_file.get("last_successful_fetch_at")
                                    or st_file.get("last_fetch_success_at"),
        "last_attempt_at": ts,
    }


def _status(meta, **extra):
    meta = meta or {}
    out = {
        "last_attempt_at": meta.get("last_attempt_at"),
        "last_success_at": meta.get("last_success_at"),
        "last_fetch_success_at": meta.get("last_fetch_success_at"),
        "last_bar_update_at": meta.get("last_bar_update_at"),
        "last_error": meta.get("last_error"),
        "next_retry_at": meta.get("next_retry_at"),
        "consecutive_locked": int(meta.get("consecutive_locked") or 0),
        "first_locked_at": meta.get("first_locked_at"),
        "last_skip_reason": meta.get("last_skip_reason"),
        "last_successful_fetch_at": (meta.get("last_successful_fetch_at")
                                     or meta.get("last_fetch_success_at")),
        "update_health": meta.get("update_health") or "healthy",
        "lock_stale_recovered": int(meta.get("lock_stale_recovered") or 0),
        "lock_last_recover_reason": meta.get("lock_last_recover_reason"),
    }
    out.update(extra)
    return out


def _load_status():
    """读取独立的失败/退避状态文件；抓取失败时不写日线缓存，但需持久化退避状态。"""
    if not os.path.exists(STATUS_PATH):
        return {}
    try:
        with open(STATUS_PATH, encoding="utf-8") as fh:
            obj = json.load(fh)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _save_status(st):
    tmp = STATUS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, STATUS_PATH)


def update(fetch=True, timeout=4, tries=2, force=False, now=None):
    """合并冻结快照/已有缓存/新浪增量并原子写入独立文件；失败保留已有缓存。"""
    now_dt = _as_beijing(now)
    ts = _iso(now_dt)
    st_file = _load_status()
    fd, lock_info = _acquire_lock(now_dt)
    if fd is None:
        _, cached_meta = load_rows()
        eff = dict(cached_meta or {})
        for k in ("last_attempt_at", "last_error", "next_retry_at",
                  "last_fetch_success_at", "last_bar_update_at", "last_successful_fetch_at"):
            if st_file.get(k) is not None:
                eff[k] = st_file[k]
        n = int(st_file.get("consecutive_locked") or 0) + 1
        first = st_file.get("first_locked_at") or ts
        first_dt = _parse_iso(first)
        waited = (now_dt - first_dt).total_seconds() if first_dt else 0.0
        blocked = n >= LOCK_BLOCKED_THRESHOLD or waited >= LOCK_BLOCKED_SEC
        holder = (lock_info or {}).get("holder") or {}
        locked_st = {
            "last_attempt_at": ts,
            "last_skip_reason": "locked",
            "consecutive_locked": n,
            "first_locked_at": first,
            "update_health": "update_blocked" if blocked else "degraded",
            "lock_holder_pid": holder.get("pid"),
            "lock_age_sec": holder.get("age_sec"),
            "lock_reason": (lock_info or {}).get("reason"),
            "last_successful_fetch_at": eff.get("last_successful_fetch_at")
                                        or eff.get("last_fetch_success_at"),
        }
        try:
            _save_status(dict(st_file, **locked_st))
        except Exception:
            pass
        return _status(eff, skipped="locked", **locked_st)
    try:
        frozen = _load_frozen()
        frozen_sha = _sha256(FROZEN_PATH) if os.path.exists(FROZEN_PATH) else None
        cached, meta = load_rows()
        cached_map = {r["date"]: r for r in cached}
        cached_asof = cached[-1]["date"] if cached else None

        eff = dict(meta or {})
        for k in ("last_attempt_at", "last_error", "next_retry_at",
                  "last_fetch_success_at", "last_bar_update_at", "last_successful_fetch_at"):
            if st_file.get(k) is not None:
                eff[k] = st_file[k]
        eff.update(_health_fields(st_file, None, ts, lock_info))
        next_retry = _parse_iso(eff.get("next_retry_at"))
        # v0.9.33：节流统一读取最新状态文件，抓取成功即推进 last_fetch_success_at
        last_fetch = _parse_iso(eff.get("last_fetch_success_at") or (meta or {}).get("last_success_at"))
        if not force and next_retry and now_dt < next_retry:
            h = _health_fields(st_file, "retry_backoff", ts, lock_info)
            try:
                _save_status(dict(st_file, **h))
            except Exception:
                pass
            return _status(eff, skipped="retry_backoff", asof=cached_asof, **h)
        if not force and last_fetch and (now_dt - last_fetch).total_seconds() < SUCCESS_TTL_SEC:
            h = _health_fields(st_file, "throttled", ts, lock_info)
            try:
                _save_status(dict(st_file, **h))
            except Exception:
                pass
            return _status(eff, skipped="throttled", asof=cached_asof, **h)

        fetched, intraday_bar = [], None
        if fetch:
            try:
                fetched, intraday_bar = fetch_sina_daily(timeout=timeout, tries=tries, now=now_dt)
            except Exception as e:
                # 关键：抓取失败绝不写 OUT_PATH，保留最后一次有效缓存；失败状态写独立文件
                fail_st = {
                    "last_attempt_at": ts,
                    "last_fetch_success_at": eff.get("last_fetch_success_at"),
                    "last_bar_update_at": eff.get("last_bar_update_at"),
                    "last_error": "%s: %s" % (type(e).__name__, str(e)[:160]),
                    "next_retry_at": _iso(now_dt + datetime.timedelta(seconds=RETRY_AFTER_FAILURE_SEC)),
                    "preserved_asof": cached_asof,
                }
                fail_st.update(_health_fields(st_file, "fetch_failed", ts, lock_info))
                _save_status(fail_st)
                return _status(eff, skipped="fetch_failed", **fail_st)

        merged = {r["date"]: r for r in frozen}
        for row in cached:
            merged[row["date"]] = row
        for row in fetched:
            merged[row["date"]] = row
        rows = [merged[k] for k in sorted(merged)][-MAX_ROWS:]
        # v0.9.33：只比较窗口内实际保留的日期，冻结快照中被裁剪的更早历史行不算变更，
        # 否则「无新增日线」分支永远不会触发。
        _visible = {r["date"] for r in rows}
        changed = [d for d in _visible
                   if d not in cached_map or merged[d] != cached_map[d]]
        version_upgrade = (meta or {}).get("version") != UPDATE_VERSION
        if not changed and not version_upgrade:
            h = _health_fields(st_file, "no_new_bars", ts, lock_info)
            h["last_successful_fetch_at"] = ts
            _save_status(dict(st_file, **h, last_fetch_success_at=ts,
                              last_bar_update_at=eff.get("last_bar_update_at")
                                                 or (meta or {}).get("last_success_at") or ts,
                              last_error=None, next_retry_at=None))
            return _status(eff, skipped="no_new_bars",
                           last_fetch_success_at=ts,
                           asof=rows[-1]["date"] if rows else None,
                           last_error=None, next_retry_at=None, **h)

        out_meta = dict(meta or {})
        out_meta.update({
            "version": UPDATE_VERSION,
            "updated_at": ts,
            "last_attempt_at": ts,
            "last_success_at": ts,
            "last_fetch_success_at": ts,
            "last_bar_update_at": ts,
            "last_error": None,
            "next_retry_at": None,
            "bar_close_rule": BAR_CLOSE_RULE,
            "received_at": ts,
            "source": "frozen_base + cached_incremental + sina_daily_incremental",
            "frozen_base": "xau_long_history.json",
            "frozen_base_sha256": frozen_sha,
            "frozen_rows": len(frozen),
            "fetched_rows": len(fetched),
            "timezone": "Asia/Shanghai (UTC+8)",
            "intraday_bar": intraday_bar,
            "revisions": _revisions(frozen, merged, _load_frozen_meta())[-20:],
            "rows": rows,
        })
        tmp = OUT_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(out_meta, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, OUT_PATH)
        h = _health_fields(st_file, None, ts, lock_info)
        h["last_successful_fetch_at"] = ts
        _save_status(dict(st_file, **h, last_bar_update_at=ts,
                          last_error=None, next_retry_at=None))
        return _status(out_meta, skipped=None, **h,
                       updated_at=ts, source=out_meta["source"],
                       rows=len(rows), asof=rows[-1]["date"] if rows else None,
                       fetched_rows=len(fetched), changed_dates=sorted(changed)[-10:],
                       revisions=len(out_meta["revisions"]),
                       intraday_bar_date=(intraday_bar or {}).get("date"),
                       out=OUT_PATH)
    finally:
        _release_lock(fd)


if __name__ == "__main__":
    print(json.dumps(update(), ensure_ascii=False, indent=2))
