# -*- coding: utf-8 -*-
"""v0.9.35 独立日线定时更新任务（只读写独立日线文件，不触碰预测算法与冻结快照）。

设计：
- API 请求保持只读（engine 调用 trading_decision.ensure_daily_latest() 默认 fetch=False）；
  抓取由本模块的后台调度循环执行，周期调用 tools_update_trading_daily.update(fetch=True)。
- 所有权与重启恢复（v0.9.34 P0）：
  * 服务内线程模式 owner_mode="service_thread"：is_running() 必须同时满足
    local_thread_alive() 与状态文件 pid == 当前进程 pid；旧进程残留的新鲜心跳不再被复用。
  * 独立命令行模式 owner_mode="standalone_process"：仅当该 pid 仍存活时才允许跨进程识别。
  * recover_if_needed() 供 web_server 在运行期检查线程意外退出并恢复。
- 作业状态与超时（v0.9.34 P1 / v0.9.35 P0-3）：
  * 心跳在执行期间推进；job_state=idle/fetching/timeout，JOB_TIMEOUT_SEC=90，
    HEARTBEAT_STALE_SEC=180，HEARTBEAT_TICK_SEC=5。
  * 明确区分 timeout 与 worker_finished；上一轮工作线程未结束时不启动重叠作业
    （job_outcome=worker_busy / overlap_prevented）；迟到完成的工作线程记录最终结果并
    核对缓存/状态一致性，不覆盖更新的作业代次。
- 锁健康（v0.9.35 P0-1）：locked 作为独立作业结果，记录 consecutive_locked /
  first_locked_at / last_skip_reason / update_health（healthy/degraded/update_blocked）；
  心跳、作业完成与最后抓取成功时间三者分开记录。
- 状态写入 history/xau_daily_scheduler.json。
"""
import argparse
import datetime
import json
import os
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import tools_update_trading_daily as UPD

HIST = UPD.HIST
SCHEDULER_PATH = os.path.join(HIST, "xau_daily_scheduler.json")
CHECK_INTERVAL_SEC = 30
JOB_TIMEOUT_SEC = 90
HEARTBEAT_STALE_SEC = 180
HEARTBEAT_TICK_SEC = 5
UPDATE_BLOCKED_SEC = 300
SCHEDULER_VERSION = "v0.9.35"

_loop_lock = threading.Lock()
_loop_thread = None
_stop_event = threading.Event()
_owner_mode = "service_thread"

_worker_lock = threading.Lock()
_active_worker = None
_worker_generation = 0


def _now():
    return UPD.now_beijing()


def _iso(dt=None):
    # 毫秒精度便于验证「执行期间心跳持续推进」；UPD._parse_iso 取前 19 字符兼容
    return (dt or _now()).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _read_status():
    if not os.path.exists(SCHEDULER_PATH):
        return {}
    try:
        with open(SCHEDULER_PATH, encoding="utf-8") as fh:
            obj = json.load(fh)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _write_status(st):
    tmp = SCHEDULER_PATH + ".%d.tmp" % threading.get_ident()
    for attempt in range(4):
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(st, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, SCHEDULER_PATH)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.05)


def local_thread_alive():
    """当前进程内的调度线程是否确实存活。"""
    return bool(_loop_thread is not None and _loop_thread.is_alive())


def _process_alive(pid):
    """独立进程存活检查（os.kill(pid, 0) 在 Windows 仅探测存在性，不终止进程）。"""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _heartbeat_fresh(st, now_dt, stale_sec=None):
    hb = UPD._parse_iso(st.get("heartbeat_at"))
    if not hb:
        return False
    return (now_dt - hb).total_seconds() <= float(stale_sec or HEARTBEAT_STALE_SEC)


def is_running(now_dt=None):
    """调度任务是否处于活跃状态。

    心跳新鲜只能证明近期写过状态；v0.9.34 增加进程内线程/独立进程所有权校验。
    """
    st = _read_status()
    now_dt = now_dt or _now()
    if st.get("running") is not True or not _heartbeat_fresh(st, now_dt):
        return False
    if local_thread_alive() and st.get("pid") == os.getpid():
        return True
    if st.get("owner_mode") == "standalone_process" and _process_alive(st.get("pid")):
        return True
    return False


def status(now_dt=None):
    """只读返回调度状态；供 web_server / 首页展示执行状态与最近成功时间。"""
    st = _read_status()
    now_dt = now_dt or _now()
    active = is_running(now_dt)
    hb = UPD._parse_iso(st.get("heartbeat_at"))
    hb_age = round((now_dt - hb).total_seconds(), 1) if hb else None
    job_state = st.get("job_state") or "idle"
    if job_state == "idle" and hb_age is not None and hb_age > HEARTBEAT_STALE_SEC:
        job_state = "timeout"
    upd_st = UPD._load_status()
    update_health = st.get("update_health") or upd_st.get("update_health") or "healthy"
    out = {
        "scheduler_version": SCHEDULER_VERSION,
        "running": active,
        "state_present": bool(st),
        "owner_mode": st.get("owner_mode"),
        "local_thread_alive": local_thread_alive(),
        "pid": st.get("pid"),
        "pid_matches_current": st.get("pid") == os.getpid(),
        "started_at": st.get("started_at"),
        "stopped_at": st.get("stopped_at"),
        "heartbeat_at": st.get("heartbeat_at"),
        "heartbeat_age_sec": hb_age,
        "heartbeat_stale_sec": HEARTBEAT_STALE_SEC,
        "check_interval_sec": CHECK_INTERVAL_SEC,
        "heartbeat_tick_sec": HEARTBEAT_TICK_SEC,
        "job_timeout_sec": JOB_TIMEOUT_SEC,
        "job_state": job_state,
        "job_outcome": st.get("job_outcome"),
        "worker_finished": st.get("worker_finished"),
        "worker_alive": bool(_active_worker is not None and _active_worker.is_alive()),
        "job_started_at": st.get("job_started_at"),
        "last_job_completed_at": st.get("last_job_completed_at"),
        "last_job_duration_sec": st.get("last_job_duration_sec"),
        "job_timed_out": st.get("job_timed_out") is True,
        "timeouts": int(st.get("timeouts") or 0),
        "overlap_prevented": int(st.get("overlap_prevented") or 0),
        "jobs_completed": int(st.get("jobs_completed") or 0),
        "iterations": st.get("iterations"),
        "last_attempt_at": st.get("last_attempt_at"),
        "last_fetch_success_at": st.get("last_fetch_success_at"),
        "last_successful_fetch_at": st.get("last_successful_fetch_at")
                                    or upd_st.get("last_successful_fetch_at"),
        "last_bar_update_at": st.get("last_bar_update_at"),
        "next_retry_at": st.get("next_retry_at"),
        "next_scheduled_at": st.get("next_scheduled_at"),
        "last_error": st.get("last_error"),
        "last_run_skipped": st.get("last_run_skipped"),
        "last_skip_reason": st.get("last_skip_reason") or upd_st.get("last_skip_reason"),
        "consecutive_locked": int(st.get("consecutive_locked") or upd_st.get("consecutive_locked") or 0),
        "first_locked_at": st.get("first_locked_at") or upd_st.get("first_locked_at"),
        "update_health": update_health,
        "update_blocked": update_health == "update_blocked",
        "lock_stale_recovered": int(st.get("lock_stale_recovered") or upd_st.get("lock_stale_recovered") or 0),
        "lock_holder_pid": st.get("lock_holder_pid") or upd_st.get("lock_holder_pid"),
        "lock_age_sec": st.get("lock_age_sec") or upd_st.get("lock_age_sec"),
    }
    return out


def _health_from_update(res, upd_st):
    """从更新器结果与状态文件提取 v0.9.35 锁健康字段。"""
    out = {}
    for k in ("consecutive_locked", "first_locked_at", "last_skip_reason",
              "last_successful_fetch_at", "update_health", "lock_stale_recovered",
              "lock_last_recover_reason", "lock_holder_pid", "lock_age_sec", "lock_reason"):
        v = res.get(k) if k in res else upd_st.get(k)
        if v is not None:
            out[k] = v
    if "last_successful_fetch_at" not in out:
        out["last_successful_fetch_at"] = (res.get("last_fetch_success_at")
                                           or upd_st.get("last_successful_fetch_at")
                                           or upd_st.get("last_fetch_success_at"))
    return out


def run_once(now_dt=None):
    """执行一次更新并将结果合并进调度状态文件；返回 update() 结果。"""
    now_dt = now_dt or _now()
    ts = _iso(now_dt)
    try:
        res = UPD.update(fetch=True, force=False, timeout=4, tries=2, now=now_dt)
    except Exception as e:
        res = {"skipped": "fetch_failed",
               "last_error": "%s: %s" % (type(e).__name__, str(e)[:160]),
               "last_attempt_at": ts}
    upd_st = UPD._load_status()
    st = _read_status()
    st.update({
        "scheduler_version": SCHEDULER_VERSION,
        "owner_mode": _owner_mode,
        "pid": os.getpid(),
        "last_attempt_at": res.get("last_attempt_at") or upd_st.get("last_attempt_at") or ts,
        "last_fetch_success_at": upd_st.get("last_fetch_success_at") or st.get("last_fetch_success_at"),
        "last_bar_update_at": upd_st.get("last_bar_update_at") or st.get("last_bar_update_at"),
        "next_retry_at": res.get("next_retry_at") if res.get("next_retry_at") is not None
                         else upd_st.get("next_retry_at"),
        "last_error": res.get("last_error") if "last_error" in res
                      else upd_st.get("last_error"),
        "last_run_skipped": res.get("skipped"),
        "last_run_at": ts,
        "last_recv_asof": res.get("asof"),
        "iterations": int(st.get("iterations") or 0) + 1,
        "jobs_completed": int(st.get("jobs_completed") or 0) + 1,
    })
    st.update(_health_from_update(res, upd_st))
    if res.get("next_retry_at"):
        st["next_scheduled_at"] = res.get("next_retry_at")
    else:
        st["next_scheduled_at"] = _iso(now_dt + datetime.timedelta(seconds=CHECK_INTERVAL_SEC))
    _write_status(st)
    return res


def _finalize_late_worker(holder, started, generation):
    """超时后工作线程迟到完成：记录 worker_finished 并核对缓存/状态一致性。"""
    with _worker_lock:
        if generation != _worker_generation:
            return
        _active_worker = None
    st = _read_status()
    if st.get("job_outcome") not in ("timeout_worker_alive", "worker_busy"):
        return
    duration = round((_now() - started).total_seconds(), 2)
    res = holder.get("res") or {}
    upd_st = UPD._load_status()
    st.update({
        "job_state": "idle",
        "job_outcome": "worker_finished",
        "worker_finished": True,
        "job_timed_out": False,
        "last_job_completed_at": _iso(),
        "last_job_duration_sec": duration,
        "heartbeat_at": _iso(),
        "last_error": holder.get("err") or res.get("last_error") or st.get("last_error"),
    })
    st.update(_health_from_update(res, upd_st))
    _write_status(st)


def _run_once_with_timeout(now_dt):
    """在一次任务周期内执行 run_once；执行期间推进心跳，区分 timeout 与 worker_finished，禁止重叠作业。"""
    global _active_worker, _worker_generation
    with _worker_lock:
        if _active_worker is not None and _active_worker.is_alive():
            st = _read_status()
            st.update({
                "scheduler_version": SCHEDULER_VERSION,
                "owner_mode": _owner_mode,
                "pid": os.getpid(),
                "running": True,
                "job_outcome": "worker_busy",
                "overlap_prevented": int(st.get("overlap_prevented") or 0) + 1,
                "worker_finished": False,
                "job_state": "timeout" if st.get("job_timed_out") else "fetching",
                "heartbeat_at": _iso(),
            })
            _write_status(st)
            return None
    started = _now()
    with _worker_lock:
        _worker_generation += 1
        generation = _worker_generation
    st = _read_status()
    st.update({
        "scheduler_version": SCHEDULER_VERSION,
        "owner_mode": _owner_mode,
        "pid": os.getpid(),
        "running": True,
        "job_state": "fetching",
        "job_outcome": "running",
        "worker_finished": False,
        "job_started_at": _iso(started),
        "job_timed_out": False,
        "heartbeat_at": _iso(started),
    })
    _write_status(st)
    holder = {}

    def _worker():
        try:
            holder["res"] = run_once(now_dt)
        except Exception as e:
            holder["err"] = "%s: %s" % (type(e).__name__, str(e)[:160])
        _finalize_late_worker(holder, started, generation)

    th = threading.Thread(target=_worker, name="daily-update-job", daemon=True)
    with _worker_lock:
        _active_worker = th
    th.start()
    while th.is_alive():
        elapsed = (_now() - started).total_seconds()
        if elapsed >= JOB_TIMEOUT_SEC:
            st = _read_status()
            st.update({
                "job_state": "timeout",
                "job_outcome": "timeout_worker_alive",
                "worker_finished": False,
                "job_timed_out": True,
                "timeouts": int(st.get("timeouts") or 0) + 1,
                "last_error": "job_timeout after %ss" % JOB_TIMEOUT_SEC,
                "heartbeat_at": _iso(),
            })
            _write_status(st)
            return None
        th.join(timeout=min(float(HEARTBEAT_TICK_SEC), max(0.1, JOB_TIMEOUT_SEC - elapsed)))
        st = _read_status()
        st["heartbeat_at"] = _iso()
        _write_status(st)
    st = _read_status()
    duration = round((_now() - started).total_seconds(), 2)
    st.update({
        "job_state": "idle",
        "job_outcome": "worker_finished",
        "worker_finished": True,
        "job_timed_out": False,
        "last_job_completed_at": _iso(),
        "last_job_duration_sec": duration,
        "heartbeat_at": _iso(),
    })
    if holder.get("err"):
        st["last_error"] = holder["err"]
    elif holder.get("res"):
        st.update(_health_from_update(holder["res"], UPD._load_status()))
    _write_status(st)
    return holder.get("res")


def _owns_status(st):
    return st.get("pid") == os.getpid() and st.get("owner_mode") == _owner_mode


def _loop():
    st = _read_status()
    started = _iso()
    st.update({
        "scheduler_version": SCHEDULER_VERSION,
        "owner_mode": _owner_mode,
        "running": True,
        "pid": os.getpid(),
        "started_at": started,
        "stopped_at": None,
        "heartbeat_at": started,
        "job_state": "idle",
        "job_outcome": "loop_started",
        "job_timed_out": False,
        "iterations": int(st.get("iterations") or 0),
        "consecutive_locked": int(UPD._load_status().get("consecutive_locked") or 0),
        "update_health": UPD._load_status().get("update_health") or "healthy",
    })
    _write_status(st)
    try:
        while not _stop_event.is_set():
            try:
                _run_once_with_timeout(_now())
            except Exception as e:
                st = _read_status()
                st["last_error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
                st["heartbeat_at"] = _iso()
                st["job_outcome"] = "loop_error"
                if st.get("job_state") != "timeout":
                    st["job_state"] = "idle"
                _write_status(st)
            st = _read_status()
            st["heartbeat_at"] = _iso()
            _write_status(st)
            _stop_event.wait(CHECK_INTERVAL_SEC)
    finally:
        st = _read_status()
        if _owns_status(st):
            st["running"] = False
            if st.get("job_state") != "timeout":
                st["job_state"] = "idle"
            st["stopped_at"] = _iso()
            _write_status(st)


def ensure_running(now_dt=None, wait_ready_sec=0.0):
    """启动服务时调用：仅复用本进程活跃线程或存活的独立进程，否则拉起新线程。"""
    global _loop_thread
    now_dt = now_dt or _now()
    with _loop_lock:
        if is_running(now_dt):
            return status(now_dt)
        _stop_event.clear()
        _loop_thread = threading.Thread(target=_loop, name="daily-scheduler", daemon=True)
        _loop_thread.start()
    if wait_ready_sec:
        deadline = time.time() + wait_ready_sec
        while time.time() < deadline:
            if local_thread_alive() and is_running():
                break
            time.sleep(0.05)
    return status()


def recover_if_needed(now_dt=None):
    """运行期恢复：服务在线但本进程调度线程意外退出时重新拉起。"""
    if local_thread_alive() and is_running(now_dt):
        return status(now_dt)
    return ensure_running(now_dt=now_dt)


def stop_loop(timeout=2.0):
    """停止当前进程内的调度循环（测试/关闭服务用）。"""
    _stop_event.set()
    t = _loop_thread
    if t and t.is_alive():
        t.join(timeout=timeout)


def main():
    global _owner_mode
    ap = argparse.ArgumentParser(description="独立日线定时更新任务")
    ap.add_argument("--once", action="store_true", help="只执行一次更新后退出")
    args = ap.parse_args()
    if args.once:
        print(json.dumps(run_once(), ensure_ascii=False, indent=2, default=str))
        return 0
    _owner_mode = "standalone_process"
    print("日线定时更新任务启动（每 %d 秒检查，作业超时 %d 秒）" % (CHECK_INTERVAL_SEC, JOB_TIMEOUT_SEC))
    try:
        _loop()
    except KeyboardInterrupt:
        _stop_event.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
