#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本机黄金预测结果发布到微信云开发（云函数 goldSync -> 云数据库 gold_snapshots）。

背景：手机上的小程序无法访问电脑的 127.0.0.1。发布脚本只把小程序首页需要的字段
（精简快照，约 10~20KB）通过云函数 HTTP 访问地址写进云数据库，小程序再从云端读取。

用法：
    python tools_publish_cloud.py            # 从本机服务 http://127.0.0.1:8899/api/data 取数并发布
    python tools_publish_cloud.py --dry-run  # 只预览精简后的大小，不发送
    python tools_publish_cloud.py --file F   # 从已有 JSON 文件取数（调试用）

配置：同目录 cloud_sync_config.json
    {"endpoint": "https://<环境ID>.service.tcloudbase.com/<触发路径>",
     "token": "与云函数 goldSync/index.js 里 TOKEN 一致"}
"""
import argparse
import json
import os
import sys
import urllib.request
import urllib.error

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "cloud_sync_config.json")
LOCAL_URL = "http://127.0.0.1:8899/api/data"


def build_slim(d):
    """从 /api/data 大 payload 里裁出小程序首页真正用到的字段（与 pages/gold/gold.js 的 buildViewModel 对应）。"""
    out = {
        "version": d.get("version"),
        "generated_at": d.get("generated_at"),
        "realtime": d.get("realtime"),
        "realtime_check": d.get("realtime_check") or {},
        "price_basis": d.get("price_basis") or {},
        "rmb_price_triplet": d.get("rmb_price_triplet") or {},
        "fx": d.get("fx") or {},
    }
    fc = d.get("forecast") or {}
    f30 = fc.get("30") or {}
    if isinstance(f30, dict) and f30:
        out["forecast"] = {"30": {k: f30.get(k) for k in (
            "horizon", "spot", "target", "target_change_pct", "probs_int",
            "direction_decision", "conclusion") if k in f30}}
    else:
        out["forecast"] = {}

    t = d.get("trading_decision") or {}
    rs = t.get("research_setup") or {}
    timing = t.get("timing") or {}
    out["trading_decision"] = {
        "decision_data_valid": t.get("decision_data_valid"),
        "block_reasons": t.get("block_reasons") or [],
        "block_reasons_text": t.get("block_reasons_text"),
        "current_action": t.get("current_action"),
        "timing": {k: timing.get(k) for k in (
            "status", "status_label", "next_evaluation", "next_evaluation_date", "reason") if k in timing},
        "research_setup": {
            "block_reasons": rs.get("block_reasons") or [],
            "scenarios": rs.get("scenarios") or [],
            "setup_type": rs.get("setup_type"),
            "label": rs.get("label"),
            "entry_zone": rs.get("entry_zone"),
            "trigger_price": rs.get("trigger_price"),
            "invalidation_price": rs.get("invalidation_price"),
            "status": rs.get("status"),
            "status_label": rs.get("status_label"),
        },
        "module_version": t.get("module_version"),
    }
    dg = d.get("degradation") or {}
    out["degradation"] = {"active_reasons": dg.get("active_reasons") or []}
    h = d.get("health") or {}
    out["health"] = {"real_samples": h.get("real_samples")}
    rv = d.get("real_expiry_validation") or {}
    out["real_expiry_validation"] = {"real_expiry_n": rv.get("real_expiry_n"), "status": rv.get("status")}
    sr = d.get("save_result") or {}
    out["save_result"] = {"status": sr.get("status")}
    ps = d.get("prediction_status") or {}
    out["prediction_status"] = {"status": ps.get("status")}
    return out


def load_local_payload():
    req = urllib.request.Request(LOCAL_URL, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=180) as r:
        raw = r.read().decode("utf-8")
    d = json.loads(raw)
    if isinstance(d, dict) and d.get("error"):
        raise RuntimeError("本机服务返回错误：%s" % d.get("error"))
    return d


def load_config():
    if not os.path.exists(CONFIG_PATH):
        raise RuntimeError("缺少配置文件 %s（见 README 里的「配置」一节）" % CONFIG_PATH)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    ep = (cfg.get("endpoint") or "").strip()
    if not ep or "<" in ep:
        raise RuntimeError("请先编辑 cloud_sync_config.json，把 endpoint 改成云函数 HTTP 访问地址")
    return cfg


def post_json(url, body, timeout=60):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            return r.status, txt
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只预览，不发送")
    ap.add_argument("--file", default="", help="从指定 JSON 文件读取完整 payload")
    args = ap.parse_args()

    if args.file:
        with open(args.file, "r", encoding="utf-8") as f:
            full = json.load(f)
    else:
        try:
            full = load_local_payload()
        except Exception as e:
            print("[失败] 取不到本机预测数据：%s" % e)
            print("       请先启动黄金预测服务（双击 启动服务.bat，端口 8899），再运行本脚本。")
            return 1

    slim = build_slim(full)
    body = json.dumps(slim, ensure_ascii=False)
    print("[精简] 完整 payload %d 字节 -> 发布快照 %d 字节（version=%s, generated_at=%s）" % (
        len(json.dumps(full, ensure_ascii=False)), len(body), slim.get("version"), slim.get("generated_at")))
    if args.dry_run:
        print("[dry-run] 未发送。")
        return 0

    try:
        cfg = load_config()
    except Exception as e:
        print("[失败] %s" % e)
        return 1

    status, txt = post_json(cfg["endpoint"], {"action": "publish", "token": cfg.get("token", ""), "payload": slim})
    if status != 200:
        print("[失败] HTTP %s：%s" % (status, txt[:300]))
        print("       检查 cloud_sync_config.json 的 endpoint 是否为云函数 HTTP 访问地址（https://<环境ID>.service.tcloudbase.com/<触发路径>）。")
        return 1
    try:
        res = json.loads(txt)
    except Exception:
        print("[失败] 云端返回不是 JSON：%s" % txt[:300])
        return 1
    if not res.get("ok"):
        print("[失败] 云端拒绝：%s" % (res.get("message") or txt[:200]))
        return 1
    print("[成功] 已发布到云开发：updated_at=%s, bytes=%s" % (res.get("updated_at"), res.get("bytes")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
