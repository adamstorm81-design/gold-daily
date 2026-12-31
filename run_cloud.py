# -*- coding: utf-8 -*-
"""GitHub Actions 定时任务入口：在云端 runner 上跑一遍黄金预测引擎，并把精简快照发布到微信云开发。

环境变量（在仓库 Settings → Secrets and variables → Actions 里配置）：
    GOLD_SYNC_ENDPOINT  必填，云函数 goldSync 的 HTTP 访问地址
                        https://<环境ID>.service.tcloudbase.com/<触发路径>
    GOLD_SYNC_TOKEN     必填，发布口令（与小程序云函数 goldSync/index.js 的 TOKEN 一致）
本地调试：
    python run_cloud.py --dry-run      只跑引擎并打印精简快照大小，不发送
"""
import os
import sys
import json
import time

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

MAX_PUBLISH_TRIES = 3


def publish(endpoint, token, slim):
    import urllib.request

    body = json.dumps({"action": "publish", "token": token, "payload": slim}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        txt = r.read().decode("utf-8", "replace")
    res = json.loads(txt)
    if not res.get("ok"):
        raise RuntimeError("云端拒绝：%s" % (res.get("message") or txt[:200]))
    return res


def main():
    dry = "--dry-run" in sys.argv
    t0 = time.time()

    # 1) 日线增量更新（新浪日K；失败不影响后续，回退包内快照）
    daily_msg = "skipped"
    try:
        import tools_update_trading_daily as UPD
        r = UPD.update(fetch=True)
        daily_msg = {"ok": True, "asof": r.get("asof"), "changed": r.get("changed_dates")}
    except Exception as e:
        daily_msg = {"ok": False, "error": str(e)[:200]}

    # 2) 全量抓取 + 构建预测
    import engine as E
    import gold_mvp as G
    import config as C
    raw = E.fetch_all()
    calib = G.load_calib()
    payload = E.build_payload(
        model="medium",
        demo_mode=C.DEMO_SNAPSHOT_MODE,
        demo_values=C.DEMO_SNAPSHOT_VALUES,
        calib=calib,
        raw_override=raw,
        quick=False,
    )

    # 3) 精简并发布
    from tools_publish_cloud import build_slim
    slim = build_slim(payload)
    body = json.dumps(slim, ensure_ascii=False)
    print("[run_cloud] slim bytes=%d version=%s generated_at=%s daily_update=%s" % (
        len(body), slim.get("version"), slim.get("generated_at"), json.dumps(daily_msg, ensure_ascii=False)))
    if dry:
        print("[run_cloud] --dry-run，不发送")
        return 0

    endpoint = (os.environ.get("GOLD_SYNC_ENDPOINT") or "").strip()
    token = (os.environ.get("GOLD_SYNC_TOKEN") or "").strip()
    if not endpoint or "<" in endpoint:
        print("[run_cloud] 缺少 GOLD_SYNC_ENDPOINT（GitHub Secrets）")
        return 1
    if not token:
        print("[run_cloud] 缺少 GOLD_SYNC_TOKEN（GitHub Secrets）")
        return 1

    last_err = None
    for i in range(MAX_PUBLISH_TRIES):
        try:
            res = publish(endpoint, token, slim)
            print("[run_cloud] 发布成功 updated_at=%s bytes=%s elapsed=%.1fs" % (
                res.get("updated_at"), res.get("bytes"), time.time() - t0))
            return 0
        except Exception as e:
            last_err = e
            print("[run_cloud] 第 %d 次发布失败：%s" % (i + 1, e))
            time.sleep(5)
    print("[run_cloud] 发布最终失败：%s" % last_err)
    return 1


if __name__ == "__main__":
    sys.exit(main())
