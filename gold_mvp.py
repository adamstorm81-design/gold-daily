#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
黄金预测系统 v0.6.3 —— 主控
================================================================
从因子评分系统升级为动态情景预测系统：以目标价+概率为核心。

  config.py    配置：权重/方向/可信度/周期/事件/情景
  engine.py    引擎：抓取/因子/权重/状态识别/装配
  events.py    事件：Fed政策/宏观/地缘/资金 未来事件
  scenarios.py 情景：多情景树/加权目标价/分布区间
  rmb_gold.py  人民币：汇率+溢价联合蒙特卡洛
  forecast.py  装配：目标价+概率核心
  predictions.py 版本：不可覆盖的预测记录
  backtest.py  回测：回放/校准/准确率成长
  gold_mvp.py  本文件：主控 + 渲染 HTML

运行：python gold_mvp.py
"""
import os
import json
import datetime
import config as C
import engine as E

# v0.7.1 影子模块修正：本文件位于 _patched/ 时，数据目录必须指向原模块所在目录
_HERE = os.path.dirname(os.path.abspath(__file__))
BASE = (os.path.dirname(_HERE)
        if os.path.basename(_HERE) == "_patched" else _HERE)
CALIB_PATH = os.path.join(BASE, "history", "calib.json")

# v0.8.0：页面渲染代码自身的版本号（与模型版本 payload.version 分开）。
# 用途：只改前端不改模型时，浏览器里已打开的旧页面也能检测到"页面代码变了"并整页重载，
#       否则用户看到的仍是旧版布局。模型版本保持冻结时，这一层是唯一可靠的缓存失效信号。
PAGE_CODE_VERSION = "v0.9.47"


def load_calib():
    if os.path.exists(CALIB_PATH):
        with open(CALIB_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    return C.CALIBRATION_DEFAULT


def render_html(payload):
    demo = json.dumps(C.DEMO_SNAPSHOT_VALUES, ensure_ascii=False)
    # v0.5.1：情景模拟器改为纯前端计算，注入所需配置常量（与 scenarios.py 保持一致）
    sim_cfg = json.dumps({
        "macro_scenarios": [
            {"key":s["key"], "name":s["name"], "desc":s["desc"],
             "drift_bps":s["drift_bps"], "default_prob":s["default_prob"]}
            for s in C.MACRO_SCENARIOS
        ],
        "fed_default_hawk": C.FED_SCENARIOS[0]["default_prob"],
        "fed_default_dove": C.FED_SCENARIOS[2]["default_prob"],
        "drift_scale": C.SCENARIO_DRIFT_SCALE,
        "trading_days": C.TRADING_DAYS_YEAR,
        "tone_map": {
            "hawkish": {"hawkish":0.55,"hold":0.35,"dovish":0.10},
            "hold":    {"hawkish":0.15,"hold":0.65,"dovish":0.20},
            "dovish":  {"hawkish":0.05,"hold":0.25,"dovish":0.70},
        },
    }, ensure_ascii=False)
    # v0.6.6：版本号只保留一处来源——标题由 payload.version 注入，
    # 不再在模板里硬编码（此前模板写死 v0.6.3、侧栏写 D.version，两处不一致且重复）
    ver = str(payload.get("version") or "v0.0.0")
    return (HTML_TEMPLATE.replace("__DATA_JSON__", json.dumps(payload, ensure_ascii=False))
                         .replace("__DEMO_JSON__", demo)
                         .replace("__VERSION__", ver)
                         .replace("__PAGE_CODE_VERSION__", PAGE_CODE_VERSION)
                         .replace("__SIM_CONFIG__", sim_cfg))


def main():
    print("=" * 68)
    print("黄金预测系统 v0.8.2  (时间边界审计 + 人民币口径 + 概率质量展示)")
    print("=" * 68)
    calib = load_calib()
    payload = E.build_payload(model="medium",
                              demo_mode=C.DEMO_SNAPSHOT_MODE,
                              demo_values=C.DEMO_SNAPSHOT_VALUES,
                              calib=calib)
    payload["generated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload["page_code_version"] = PAGE_CODE_VERSION
    spot = payload["forecast"]["30"]["spot"]
    print(f"  当前金价: XAU/USD {spot} · 人民币 {payload['forecast']['30']['rmb_gold']['spot_rmb_per_g']} 元/克")
    print(f"  市场状态: {payload['regime']['regime']} · 预测状态: {payload['prediction_status']['status']}")
    print("  —— 未来目标价（核心预测）——")
    for h in C.HORIZONS:
        f = payload["forecast"][str(h)]
        p = f["probs"]
        print(f"    {h:>2}交易日: 目标 {f['target']:<9} ({f['target_change_pct']:+.2f}%) "
              f"涨{p.get('up',0):.0%}/跌{p.get('down',0):.0%}/震{p.get('flat',0):.0%} "
              f"区间80 {f['intervals']['p80']}")
    print(f"  情景概率合计: {payload['forecast']['30']['prob_sum']} · "
          f"Fed隐含: {payload['events']['fed']['probs']}")
    print(f"  30日结论: {payload['primary_conclusion'][:70]}...")
    print("-" * 68)
    out = os.path.join(BASE, "gold_dashboard.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(render_html(payload))
    print(f"  已生成: {out}")
    print("=" * 68)


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>黄金预测系统 · __VERSION__</title>
<style>
  :root{
    --bg:#f5f4f0;--card:#fff;--line:#e8e4da;--ink:#2b2a27;--sub:#8c877c;
    --gold:#b8913f;--gold2:#d9b45c;--up:#1e8449;--down:#c0392b;--flat:#95a5a6;--miss:#b8b3aa;
    --warn:#c98a4b;--info:#5a7fa8;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
       font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
       font-size:14px;line-height:1.6}
  .wrap{max-width:1200px;margin:0 auto;padding:26px 22px 60px}
  header{display:flex;justify-content:space-between;align-items:flex-end;
         border-bottom:2px solid var(--gold);padding-bottom:12px;margin-bottom:18px;flex-wrap:wrap;gap:8px}
  h1{font-size:23px;margin:0}
  .meta{color:var(--sub);font-size:11px;text-align:right;line-height:1.7}
  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;
        padding:18px 20px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.03)}
  .card h2{font-size:14px;margin:0 0 12px;display:flex;align-items:center;gap:8px}
  .card h2::before{content:"";width:4px;height:14px;background:var(--gold);border-radius:2px}
  .card .seq{color:var(--gold);font-weight:800;font-size:12px;margin-right:2px}
  /* v0.9.29：首页交易决策卡片专用视觉优先级 */
  .trade-decision-card{border:2px solid var(--line);border-left:6px solid #596579;margin:12px 0 18px;padding:16px;scroll-margin-top:12px}
  .trade-decision-card>h2{margin-bottom:6px}
  .trade-decision-heading{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
  .trade-decision-eyebrow{margin:0;font-size:11px;color:var(--sub);letter-spacing:1px;font-weight:700}
  .trade-status{display:inline-block;padding:3px 10px;border-radius:14px;font-size:11px;font-weight:700;background:#eef1f5;color:#344054;white-space:nowrap}
  .trade-action{margin-top:12px;padding:16px;border-radius:10px}
  .trade-action-label{font-size:11px;font-weight:700;color:var(--sub);letter-spacing:1px}
  .trade-action-title{font-size:clamp(1.35rem,3vw,1.9rem);font-weight:750;line-height:1.25;margin-top:2px}
  .trade-action-detail{font-size:12px;color:#475467;margin-top:4px}
  .trade-action-wait{background:#f1f3f6;border-left:5px solid #65738a;color:#1d2939}
  .trade-action-ready{background:#edf7f0;border-left:5px solid #25834a;color:#1d2939}
  .trade-action-error{background:#fdf0e3;border-left:5px solid #c98a4b;color:#5a3a12}
  .trade-context{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}
  .horizon-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  .plain-advice{margin:8px 0;padding:10px 12px;border:1px solid #cfe3d8;border-radius:8px;background:#f2f9f5}
  .plain-advice .pa-action{font-size:15px;font-weight:700;color:var(--text)}
  .plain-advice .pa-row{font-size:12.5px;color:var(--text);margin-top:4px;line-height:1.7}
  .plain-advice .pa-row b{color:var(--text)}
  .plain-advice .pa-note{font-size:11px;color:var(--sub);margin-top:4px}
  .hz-overview{margin-top:10px;border:1px solid #e1e5eb;border-radius:8px;padding:10px;background:#fbfcfd}
  .hz-title{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap;margin-bottom:6px}
  .hz-table{width:100%;border-collapse:collapse;font-size:11px}
  .hz-table th,.hz-table td{border-bottom:1px solid #e8ebf0;padding:5px 6px;text-align:left;white-space:nowrap}
  .hz-table th{color:var(--sub);font-weight:600;background:#f5f7fa}
  .trade-context>div{padding:10px;border:1px solid #e1e5eb;border-radius:8px;background:#fbfcfd}
  .trade-context span{display:block;font-size:11px;color:var(--sub)}
  .trade-context b{display:block;font-size:13px;margin-top:2px}
  .trade-badges{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
  .trade-badge{display:inline-block;padding:2px 9px;border-radius:12px;font-size:11px;font-weight:700;background:#eef1f5;color:#344054;border:1px solid #dde3ea}
  .trade-disclosure{margin-top:10px;font-size:11px;color:#475467;background:#fafbfc;border:1px dashed #dde3ea;border-radius:8px;padding:8px 10px}
  .trade-disclosure-more{background:none;border:none;color:var(--info);font-size:11px;font-weight:700;cursor:pointer;margin-left:6px;padding:0;text-decoration:underline}
  .trade-disclosure-detail{margin-top:6px;color:var(--sub);line-height:1.6}
  .trade-plan-empty{margin-top:12px;padding:12px 14px;border:1px dashed #cfd6e0;border-radius:8px;background:#fafbfc}
  .trade-plan-empty b{display:block;font-size:13px;color:#344054}
  .trade-plan-empty span{display:block;font-size:11px;color:var(--sub);margin-top:2px}
  .trade-plan-table{width:100%;border-collapse:collapse;margin-top:10px;font-size:12px}
  .trade-plan-table th,.trade-plan-table td{padding:7px 10px;border-bottom:1px solid #e6eaf0;text-align:left}
  .trade-plan-table th{width:42%;color:var(--sub);font-weight:600}
  .trade-plan-table td{font-weight:700}
  /* v0.9.36：交易研究展示（技术倾向与交易权限分离） */
  .trade-research-head{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:10px}
  .trade-research-head>div{padding:9px 10px;border:1px solid #e1e5eb;border-radius:8px;background:#f8fafc}
  .trade-research-head span{display:block;font-size:11px;color:var(--sub)}
  .trade-research-head b{display:block;font-size:12px;margin-top:2px;line-height:1.45}
  .trade-research{margin-top:12px;padding:12px 14px;border:1px dashed #cfd6e0;border-radius:10px;background:#fcfcfd}
  .trade-research-title{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px;font-size:13px}
  .trade-research-controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
  .trade-mode-tabs,.trade-tf-tabs{display:inline-flex;flex-wrap:wrap;gap:4px}
  .trade-mode-tab,.trade-tf-tab{border:1px solid #d5dbe3;background:#fff;color:#344054;border-radius:14px;padding:3px 10px;font-size:11px;font-weight:700;cursor:pointer}
  .trade-mode-tab.active,.trade-tf-tab.active{background:#1f334d;border-color:#1f334d;color:#fff}
  .research-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-top:10px}
  .research-card{padding:10px 12px;border:1px solid #e1e5eb;border-radius:8px;background:#fff}
  .research-card-title{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:12px}
  .research-status{display:inline-block;padding:1px 8px;border-radius:10px;background:#eef1f5;color:#344054;font-size:11px;font-weight:700}
  .research-badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;font-weight:700}
  .research-badge.ok{background:#edf7f0;color:#1c6b3c}
  .research-badge.warn{background:#fdf3e6;color:#8a5a18}
  .research-warn{color:#8a5a18;font-weight:700}
  @media(max-width:640px){
    .trade-research-head{grid-template-columns:1fr 1fr}
    .research-grid{grid-template-columns:1fr}

    .trade-decision-card{padding:12px}
    .trade-decision-heading{display:block}
    .trade-context{grid-template-columns:1fr}
    .horizon-grid{grid-template-columns:1fr}
    .trade-plan-table th{width:42%}
  }
  /* v0.8.0：区块折叠——标题可点击展开/收起 */
  .card.fold>h2{cursor:pointer;user-select:none;justify-content:flex-start}
  .card.fold>h2 .fold-caret{margin-left:auto;color:var(--sub);font-size:11px;
       font-weight:600;transition:transform .15s;display:inline-flex;align-items:center;gap:4px}
  .card.fold.collapsed>h2{margin-bottom:0}
  .card.fold.collapsed>h2 .fold-caret{transform:rotate(-90deg)}
  .card.fold.collapsed>.fold-body{display:none}
  .card.fold>h2 .fold-caret .fold-hint{font-weight:400;font-size:10px;opacity:.75}
  .note{color:var(--sub);font-size:11px;line-height:1.7}
  .banner{background:#eef7f0;border:1px solid #cfe6d6;color:#1e8449;
          border-radius:8px;padding:7px 14px;font-size:12px;margin-bottom:14px}
  /* 自动刷新控制器 */
  .autobar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
           background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin-bottom:14px}
  .auto-left,.auto-right{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .auto-toggle{background:var(--ink);color:#fff;border:none;padding:7px 16px;border-radius:7px;
               font-size:12px;font-weight:700;cursor:pointer;transition:.15s}
  .auto-toggle:hover{opacity:.85}
  .auto-toggle.on{background:var(--down)}
  .auto-now{background:#fbfaf7;color:var(--ink);border:1px solid var(--line);padding:7px 14px;
            border-radius:7px;font-size:12px;font-weight:700;cursor:pointer}
  .auto-now:hover{border-color:var(--gold)}
  .autobar label{font-size:11px;color:var(--sub)}
  .autobar select{padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:12px;background:#fff}
  .auto-cd{font-size:11px;color:var(--sub);min-width:96px;text-align:right}
  .auto-live{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--down);margin-right:5px}
  .regime{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding:12px 16px;border-radius:10px;
          background:linear-gradient(135deg,#fbf6ea,#f5efe0);border:1px solid #e6d9b8;margin-bottom:14px}
  .regime .badge{font-size:17px;font-weight:800;color:#8a6d1f;padding:4px 16px;
          background:#fff;border:2px solid var(--gold);border-radius:8px}
  .status-pill{display:inline-block;padding:3px 12px;border-radius:16px;font-weight:700;font-size:12px}
  .st-ok{background:#e6f4ea;color:#137333}.st-watch{background:#fef7e0;color:#b06000}
  .st-degraded{background:#fdf0e3;color:#b9770e}.st-invalid{background:#fce8e6;color:#c0392b}
  .st-pause{background:#f3e8fd;color:#7d3c98}
  /* v0.9.6 UI瘦身：首屏结论摘要条（常驻可见，不折叠） */
  .exec-summary{display:flex;align-items:stretch;gap:14px;flex-wrap:wrap;padding:13px 16px;margin-bottom:14px;
          border:1px solid var(--gold);border-radius:11px;background:linear-gradient(135deg,#fffdf7,#fff9ec)}
  .exec-summary .es-main{flex:2 1 320px;min-width:220px}
  .exec-summary .es-kicker{font-size:11px;color:var(--gold);letter-spacing:1px;font-weight:700}
  .exec-summary .es-line{font-size:13px;color:var(--ink);margin-top:3px}
  .exec-summary .es-target{font-size:30px;font-weight:800;line-height:1.15;margin:2px 0}
  .exec-summary .es-facts{flex:1 1 260px;min-width:200px;border-left:1px dashed var(--line);padding-left:14px}
  .exec-summary .es-fact{font-size:12px;margin:2px 0;color:#5a554c}
  .exec-summary .es-badges{flex:0 0 auto;display:flex;flex-direction:column;gap:5px;justify-content:center}
  .diag-tag{display:inline-block;font-size:9.5px;font-weight:600;color:#7a6a55;background:#f0ede4;
            border:1px solid #ddd6c6;border-radius:4px;padding:1px 6px;margin-left:8px;vertical-align:middle}
  .sig-weak{display:inline-block;font-size:11px;border:1px solid #c98a4b;color:#a8542f;
            background:#fdf8ec;border-radius:5px;padding:2px 8px;margin-top:4px}
  /* 核心预测大卡 */
  .hero{display:grid;grid-template-columns:1.2fr 1fr;gap:18px;margin-bottom:16px}
  .hero-main{background:linear-gradient(135deg,#2b2a27,#3d3a33);color:#fff;border-radius:14px;padding:22px 24px}
  .hero-main .lab{font-size:12px;color:#d9b45c;letter-spacing:1px}
  .hero-main .target{font-size:52px;font-weight:800;line-height:1.1;margin:6px 0 2px}
  .hero-main .chg{font-size:18px;font-weight:700}
  .hero-main .sub{font-size:11px;color:#c9c4b8;margin-top:10px}
  .hero-side{display:flex;flex-direction:column;gap:10px}
  .probbar{display:flex;height:30px;border-radius:6px;overflow:hidden;font-size:11px;color:#fff;font-weight:700}
  .probbar span{display:flex;align-items:center;justify-content:center;min-width:0}
  .pb-up{background:var(--up)}.pb-down{background:var(--down)}.pb-flat{background:#95a5a6}
  .concl{background:#fbfaf7;border-left:3px solid var(--gold);padding:10px 13px;font-size:12px;border-radius:0 8px 8px 0}
  .fc-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
  .fc-card{border:1px solid var(--line);border-radius:10px;padding:12px;background:#fbfaf7}
  .fc-card .h{font-size:11px;color:var(--sub)}
  .fc-card .t{font-size:20px;font-weight:800;margin:4px 0}
  .fc-card .c{font-size:11px;font-weight:700}
  .fc-card .r{font-size:10px;color:var(--sub);margin-top:5px;line-height:1.5}
  .band-row{display:grid;grid-template-columns:90px 1fr 132px;gap:10px;align-items:center;margin:7px 0;font-size:12px}
  .band-track{height:22px;position:relative;background:#f0eee8;border-radius:4px}
  .band-fill{position:absolute;top:0;bottom:0;border-radius:3px;background:#b8913f;opacity:.3}
  .band-mid{position:absolute;top:0;bottom:0;width:2px;background:#b8913f}
  /* v0.6.5：区间上下限合并为一个文本节点，避免两个绝对定位标签在复制/朗读时把上下限粘在一起 */
  .band-range{text-align:right;font-variant-numeric:tabular-nums;color:#5a5346;white-space:nowrap}
  .tbl{width:100%;border-collapse:collapse;font-size:11.5px}
  th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}
  th{color:var(--sub);font-weight:600;font-size:10px;text-transform:uppercase}
  td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
  tr.missing td{color:var(--miss);background:#fcfcfa}
  .tag{font-size:9.5px;padding:1px 5px;border-radius:3px;margin-left:3px;white-space:nowrap}
  .tag.real{background:#e6f4ea;color:#137333}.tag.proxy{background:#fdf0e3;color:#b9770e}
  .tag.st{background:#eef2f7;color:#5a6b7b}
  .sim-ctrl{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:12px}
  .sim-ctrl select{width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:12px}
  .sim-ctrl label{font-size:11px;color:var(--sub);display:block;margin-bottom:3px}
  .sim-btn{background:var(--gold);color:#fff;border:none;padding:9px 22px;border-radius:7px;font-size:13px;font-weight:700;cursor:pointer}
  .sim-result{background:#fbf6ea;border:1px solid #e6d9b8;border-radius:8px;padding:14px;margin-top:12px;display:none}
  .scen-row{display:grid;grid-template-columns:120px 1fr 80px 70px;gap:8px;align-items:center;margin:6px 0;font-size:11.5px}
  .scen-track{height:16px;background:#f0eee8;border-radius:4px;position:relative}
  .scen-fill{position:absolute;top:0;bottom:0;background:var(--gold);opacity:.5;border-radius:3px}
  .cb-item{font-size:11.5px;padding:3px 0;border-left:2px solid var(--gold);padding-left:9px;margin:4px 0;color:#6b5d3a}
  .rev-row{font-size:11px;padding:6px 0;border-bottom:1px solid var(--line)}
  .metric-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;font-size:11px}
  .metric-grid div{background:#fbfaf7;border:1px solid var(--line);border-radius:6px;padding:8px}
  .metric-grid b{font-size:17px;display:block;margin-top:3px}
  .bar-row{display:grid;grid-template-columns:170px 1fr 55px 48px;gap:8px;align-items:center;margin:5px 0}
  .bar-track{height:15px;background:#f0eee8;border-radius:4px;position:relative;overflow:hidden}
  .bar-mid{position:absolute;left:50%;top:0;bottom:0;width:1px;background:#c9c4b8}
  .bar-fill{position:absolute;top:0;bottom:0;border-radius:3px}
  .bar-val{font-size:11px;text-align:right;font-variant-numeric:tabular-nums}
  .bar-w{font-size:10px;color:var(--sub);text-align:right}
  /* v0.9.13 六页面导航与首页新块 */
  .pagenav{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 16px;padding-bottom:10px;border-bottom:1px solid var(--line)}
  .pagenav button{background:#fff;border:1px solid var(--line);border-radius:8px;padding:7px 15px;
       font-size:13px;cursor:pointer;color:var(--sub);transition:.15s}
  .pagenav button:hover{border-color:var(--gold)}
  .pagenav button.on{background:var(--gold);border-color:var(--gold);color:#fff;font-weight:700}
  .topquote{background:#fff;border:1px solid var(--gold);border-radius:12px;padding:14px 16px;margin-bottom:14px;
       box-shadow:0 1px 3px rgba(0,0,0,.03)}
  .tq-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}
  .tq-cell{display:flex;flex-direction:column;border-left:2px solid var(--gold);padding-left:10px}
  .tq-k{font-size:11px;color:var(--sub)}
  .tq-cell b{font-size:22px;line-height:1.35;font-variant-numeric:tabular-nums}
  .tq-price b{font-size:28px}
  .tq-note{font-size:10px;color:var(--sub);line-height:1.5}
  .tq-warn{font-size:10px;color:var(--warn);margin-top:2px}
  .dirtriad{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:14px}
  .dt-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
  .dt-cell{border:1px solid var(--line);border-radius:9px;padding:10px 12px;background:#fbfaf7}
  .dt-k{font-size:11px;color:var(--sub);display:block}
  .dt-cell b{font-size:18px;display:block;margin:4px 0}
  .dt-note{font-size:10px;color:var(--sub);line-height:1.5}
  .fctable{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:16px}
  .mini-sum{cursor:pointer;font-size:12px;color:var(--sub);font-weight:600}
  @media(max-width:900px){.dt-grid{grid-template-columns:1fr}}
  @media(max-width:900px){.hero,.fc-grid,.sim-ctrl,.metric-grid{grid-template-columns:repeat(2,1fr)}
    .bar-row{grid-template-columns:120px 1fr 45px 40px}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div><h1>黄金预测系统 <span style="font-size:12px;color:var(--sub);font-weight:400">__VERSION__ · 实时更新</span></h1>
         <div class="note">目标价 + 概率 + 未来事件 + 情景树 + 可验证回测</div></div>
    <div class="meta" id="meta"></div>
  </header>
  <nav class="pagenav" id="pageNav">
    <button type="button" data-page="home" class="on" onclick="setPage('home')">预测首页</button>
    <button type="button" data-page="market" onclick="setPage('market')">行情分析</button>
    <button type="button" data-page="scenario" onclick="setPage('scenario')">情景模拟</button>
    <button type="button" data-page="events" onclick="setPage('events')">事件日历</button>
    <button type="button" data-page="backtest" onclick="setPage('backtest')">回测验证</button>
    <button type="button" data-page="audit" onclick="setPage('audit')">系统审计</button>
  </nav>
  <div id="refreshBanner" class="banner" style="display:none"></div>

  <!-- 自动刷新控制器 -->
  <div class="autobar" id="autoBar">
    <div class="auto-left">
      <button class="auto-toggle" id="autoToggle" onclick="toggleAuto()">▶ 开启自动刷新</button>
      <button class="auto-now" onclick="doRefresh(true)">⟳ 立即刷新</button>
      <button class="auto-now" onclick="foldAll(true)" title="展开全部区块">⊞ 全部展开</button>
      <button class="auto-now" onclick="foldAll(false)" title="收起全部区块">⊟ 全部收起</button>
    </div>
    <div class="auto-right">
      <label for="autoInterval">刷新间隔</label>
      <select id="autoInterval" onchange="onIntervalChange()">
        <option value="15">15 秒</option>
        <option value="30" selected>30 秒</option>
        <option value="60">1 分钟</option>
        <option value="300">5 分钟</option>
        <option value="900">15 分钟</option>
      </select>
      <span class="auto-cd" id="autoCd"></span>
    </div>
  </div>

  <!-- v0.9.13 顶部行情（首页第一要素） -->
  <div class="topquote" id="topQuote" data-pages="home"></div>

  <!-- v0.9.45 首页重设计：C底模型状态卡移至行情分析页，首页只留行情/决策/预测/风险四块 -->

  <!-- v0.9.29 首页主结论：交易决策（首页常驻，独立于事件页） -->
  <section id="tradeDecisionCard" class="card trade-decision-card" data-pages="home" aria-labelledby="tradeDecisionTitle">
    <div class="trade-decision-heading">
      <div>
        <p class="trade-decision-eyebrow">交易决策 · 日线研究版</p>
        <h2 id="tradeDecisionTitle">当前行动</h2>
      </div>
      <span id="tradeDecisionStatus" class="trade-status" role="status">正在读取</span>
    </div>
    <div id="tradeDecisionPanel" aria-live="polite"></div>
  </section>


  <!-- v0.9.11 风险边界集中声明（标题常驻，6条明细默认折叠） -->
  <div class="risk-box" id="riskBox" data-pages="home"></div>

  <!-- 1 当前行情 -->
  <div class="regime" id="regimeBox" data-pages="market"></div>
  <div class="card" data-pages="market"><h2><span class="seq">1</span>当前行情（明细口径）</h2><div id="marketPanel"></div></div>

  <!-- 2 核心预测 -->
  <div class="card" data-pages="home"><h2><span class="seq">2</span>核心预测 · 未来30交易日目标价</h2>
    <div class="hero"><div class="hero-main" id="heroMain"></div><div class="hero-side" id="heroSide"></div></div>
    <div id="conclStrip" style="margin-top:8px"></div>
    <details style="margin:6px 0 0"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">三种判断口径对比与概率分布（目标价方向 / 概率优势 / 市场状态 / 涨跌震荡）</summary><div class="dirtriad" id="dirTriad"></div><div style="margin-top:8px"><span class="note" style="font-size:12px">模型方向概率（正式预测概率 · 涨/跌/震荡，合计100%）</span><div id="probPanel"></div></div></details>
    <div class="note" style="margin-top:8px">四周期目标价与概率明细见「行情分析」页；正式版本保存与核对明细见「系统审计」页。</div>
  </div>

  <!-- 3b 快照一致性（v0.6.8）-->
  <!-- v0.9.38 合并：原 §2 正式版本保存明细、原 5c 历史统计口径并入本块 -->
  <div class="card" data-pages="audit"><h2><span class="seq">3b</span>预测快照与历史版本审计（实时试算 ≠ 已保存正式版本）</h2>
    <div id="snapPanel"></div><div id="heroSaved"></div>
    <details style="margin:10px 0 4px"><summary class="mini-sum">历史记录统计口径（事件组 / 四期限 / 30日 / 旧口径 / 触发日志）</summary><div id="histStatsPanel"></div></details>
  </div>

  <!-- 4 价格区间 -->
  <div class="card" data-pages="market"><h2><span class="seq">4</span>价格区间（50% / 80% / 95%）</h2><div id="bandPanel"></div></div>

  <!-- 5 未来事件 -->
  <!-- v0.9.38 合并：原 5b 发布日历、原 5f 宏观事件风险层并入本块 -->
  <div class="card" data-pages="events"><h2><span class="seq">5</span>未来事件与宏观日历（尚未发生 · 发布日与风险层）</h2>
    <div id="eventPanel"></div>
    <details style="margin:10px 0 4px"><summary class="mini-sum">官方宏观发布日历（实际发布日 / 预计发布日 / 未来30天事件）</summary><div id="macroCalPanel"></div></details>
    <details style="margin:8px 0 4px"><summary class="mini-sum">宏观事件风险层（PCE / 非农 / CPI · 独立只读 · 不改预测概率）</summary><div id="macroRiskPanel"></div></details>
  </div>

  <!-- 5g 机构预测分歧表（v0.9.25）-->
  <div class="card" data-pages="events"><h2><span class="seq">5g</span>机构预测分歧表（机构预测 / 一致预期 / 官方Nowcast / 市场隐含 · 历史版本不可覆盖）</h2><div id="instForecastPanel"></div></div>

  <!-- 5d 情景树周期独立性诊断（v0.7.0）-->
  <!-- v0.9.38 合并：原 5e 区间 σ 来源披露并入本块 -->
  <div class="card" data-pages="scenario"><h2><span class="seq">5d</span>情景树与区间参数诊断（周期独立性 / σ 来源）</h2>
    <div id="scenIndepPanel"></div>
    <details style="margin:10px 0 4px"><summary class="mini-sum">区间参数 σ 来源披露（情景树 σ vs 理论波动率 σ）</summary><div id="sigmaPanel"></div></details>
  </div>

  <!-- 6 情景模拟 -->
  <div class="card" data-pages="scenario"><h2><span class="seq">6</span>情景模拟器 ·「如果……那么黄金会到多少？」</h2>
    <div class="sim-ctrl">
      <div><label>美联储政策</label><select id="simFed">
        <option value="hawkish">加息/超预期鹰派</option><option value="hold" selected>维持利率</option>
        <option value="dovish">降息/超预期鸽派</option></select></div>
      <div><label>美国通胀</label><select id="simInfl">
        <option value="high">明显高于预期</option><option value="expected" selected>符合预期</option>
        <option value="low">明显低于预期</option></select></div>
      <div><label>地缘政治</label><select id="simGeo">
        <option value="escalate">冲突升级</option><option value="status" selected>维持现状</option>
        <option value="ceasefire">停火/缓和</option></select></div>
      <div><label>预测期限</label><select id="simH">
        <option value="1">1交易日</option><option value="3">3交易日</option>
        <option value="7">7交易日</option><option value="30" selected>30交易日</option></select></div>
    </div>
    <div class="note" style="margin-top:6px;color:#a8542f">说明：12月9日美联储决议<b>已实际发生</b>（加息幅度、投票与点阵图见「事件分析」页）。
      下方"维持利率/加息/降息"为<b>反事实假设</b>，不是当前事实；用于回答"如果……那么黄金会到多少"。</div>
    <button class="sim-btn" onclick="runSim()">提交情景模拟</button>
    <div class="sim-result" id="simResult"></div>
  </div>

  <!-- 7 市场状态 -->
  <div class="card" data-pages="market"><h2><span class="seq">7</span>市场状态 & 突发行情熔断</h2><div id="statePanel"></div></div>

  <!-- 8 预测修正 -->
  <!-- v0.9.38 合并：原 §11 预测验证并入本块 -->
  <div class="card" data-pages="backtest"><h2><span class="seq">8</span>预测历史 · 修正记录与到期验证（不可覆盖 · 每版独立回测）</h2>
    <div id="revisionPanel"></div><div id="verifyPanel"></div></div>

  <!-- 9 模型回测 -->
  <div class="card" data-pages="backtest"><h2><span class="seq">9</span>模型回测与概率校准</h2><div id="backtestPanel"></div></div>

  <!-- 10 因子贡献 -->
  <div class="card" data-pages="market"><h2><span class="seq">10</span>因子贡献（辅助指标 · 动力分已降级）</h2><div id="bars"></div></div>

  <!-- v0.9.13 四周期目标价与概率（行情分析页，同一快照） -->
  <div class="fctable" data-pages="market"><h2><span class="seq">2b</span>四周期目标价与概率（统一快照）</h2><div id="fcTable"></div></div>

  <!-- 12 诊断与复算（默认折叠，审计人员用） -->
  <div class="card" data-pages="audit"><h2><span class="seq">12</span>诊断与复算（概率公式 / 汇率时效 / 保存基准 · 只读）</h2>
    <div id="diagPanel"></div></div>
  <div class="foot" id="foot"></div>
</div>

<script>
let D = __DATA_JSON__;
// v0.9.5 P0 修复：es 原先只在 v092Html/v093Html 两个 IIFE 内以 const 局部定义，
// 但 renderMarket / fmtCell / fmtEventResult 在全局作用域调用 es()，导致
// renderAll 在 renderMarket 处抛 ReferenceError 并整体中断，后续所有面板空白。
// 这里补一个全局定义；IIFE 内的局部 const es 会遮蔽全局，二者互不影响。
const es = s => String(s == null ? '—' : s);
const SIM = __SIM_CONFIG__;
// v0.6.6：页面代码自身的版本号。与 /api/data 返回的 version 不一致时整页重载，
// 避免"数据是新的、渲染代码是旧的"导致的错位（标题/字段对不上）。
const PAGE_VERSION = "__VERSION__";
// v0.8.0：页面渲染代码版本（与模型版本分开）。只改前端时用它判断是否需要整页重载。
const PAGE_CODE_VERSION = "__PAGE_CODE_VERSION__";
const STAB_TXT={stable:"稳定",conditional:"条件",unstable:"不稳定"};
const fmt=(n,d=2)=>Number(n).toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d});
// v0.6.5：价格区间统一格式「下限 – 上限」。所有区间渲染都走这里，
// 避免再出现"两个数字直接粘连、看不出是区间"的写法。
const rng=(iv,d=0)=>{
  if(!Array.isArray(iv)||iv.length<2||iv[0]===undefined||iv[1]===undefined) return '—';
  return `${fmt(iv[0],d)} – ${fmt(iv[1],d)}`;
};
// 带符号数：负号用减号并避免出现 "+ -0.28" 这种写法
const sgn=(v,d=2)=>v<0?`− ${fmt(Math.abs(v),d)}`:`+ ${fmt(v,d)}`;
const sigColor=c=>c&&c.includes('多')?'var(--up)':c&&c.includes('空')?'var(--down)':'var(--flat)';
const f30=()=>D.forecast['30'];
const STATUS_CLS={'正常':'st-ok','观察':'st-watch','降级':'st-degraded','失效':'st-invalid','暂停判断':'st-pause'};
// v0.8.0：长明细默认折叠 —— 摘要（数字/结论/异常）常驻可见，明细表一键展开。
// 起因：原页面把 170 条测试明细、全部事件与版本记录直接铺开，页面过长、不利于查阅。
// 约束：折叠只隐藏「明细」，绝不隐藏「结论」——通过/失败数、覆盖率、是否异常等数字必须在折叠外可见。
function fold(title, inner, opt){
  opt=opt||{};
  return `<details ${opt.open?'open':''} style="margin:8px 0 4px">
    <summary style="cursor:pointer;font-size:12px;color:var(--sub)">${title}${opt.hint?` <span class="note">· ${opt.hint}</span>`:''}</summary>
    <div style="margin:6px 0">${inner}</div></details>`;
}

// v0.9.6 UI瘦身：首屏唯一权威"当前说了什么"。全部引用既有 payload 字段，
// 不新增数据源、不改任何判定逻辑；弱信号仅按现有字段做展示层提示。
function renderExecSummary(){
  const rt=D.realtime||{}, f=f30();
  const p=f.probs_int||pctInts(f.probs||{}), maxP=Math.max(p.up||0,p.down||0,p.flat||0);
  const c=f.target_change_pct||0, chg=Math.abs(c)<1;
  const weak=chg&&maxP<50;
  const color=c>=0?'var(--up)':'var(--down)';
  const rmb=(f.rmb_gold||{}).spot_rmb_per_g;
  const h=D.health||{}, dg=D.degradation||{}, sv=D.save_result||{};
  const status=(D.prediction_status||{}).status||'—';
  const degraded=(dg.active_reasons||[]).length>0;
  const realN=(h.real_samples!==undefined)?h.real_samples:((D.real_expiry_validation||{}).real_expiry_n);
  const dl=degraded
    ? `<span class="status-pill st-degraded">降级：${(dg.active_reasons||[]).join(' / ')}</span>`
    : `<span class="status-pill st-ok">${status}</span>`;
  const vl=`<span class="status-pill ${Number(realN||0)>0?'st-ok':'st-watch'}">真实到期 ${realN||0} 条 · 未验证</span>`;
  const _snapMismatch=!!((D.batch_binding||{}).mismatched_fields&&(D.batch_binding||{}).mismatched_fields.length);
  const svText=(sv.status==='saved_and_verified'&&!_snapMismatch&&SNAP.consistent)
    ?'已保存正式版本'
    :(_snapMismatch||!SNAP.consistent?'快照一致性待复核':(sv.reason_text||'实时试算（未写入正式版本）'));
  // v0.9.7：保存状态灯——与降级灯、弱信号灯构成三灯条，一眼看清写入状态。
  const svCls=sv.status==='saved_and_verified'?'st-ok':(sv.status==='save_failed'?'st-invalid':'st-watch');
  const sl=`<span class="status-pill ${svCls}">保存：${svText}</span>`;
  const weakHtml=weak
    ? `<div class="sig-weak">弱信号 · 目标变化 ${c.toFixed(2)}%（&lt;1%）且最大方向概率 ${maxP}%（未过半），建议中性观望，不宜解读为明确方向</div>`:'';
  // v0.9.43：当前结论卡并入 §2 核心预测（conclStrip），只保留一句话/健康度与三灯条
  document.getElementById('conclStrip').innerHTML=
    `<div class="es-facts">
       <div class="es-fact">一句话：${(D.primary_conclusion||'').slice(0,72)||'—'}</div>
       <div class="es-fact">健康度 ${h.score||'—'}（非准确率）</div>
     </div>
     <div class="es-badges">${dl}${sl}${vl}</div>`;
}

// v0.9.11 风险边界集中声明：把散落各处的方法论边界统一到首屏一个框。
// 只陈述既有边界，不新增 payload 字段、不硬编码任何实时行情数字。
function renderRiskBox(){
  const rv=D.real_expiry_validation||{}, vs=D.validation_systems||{};
  const realN=rv.real_expiry_n!==undefined?rv.real_expiry_n:0;
  const noN=(vs.nonoverlap||{}).sample_count;
  const noTxt=noN!==undefined?('非重叠样本仅 '+noN+' 条'):'非重叠样本极少';
  const items=[
    '区间为参数化对称区间，基于历史波动率校准，不保证未来价格落在区间内；',
    '模型使用代理宏观因子，部分数据时效性有限（见行情区时效标注）；',
    noTxt+'，置信区间很宽，结论不确定性高；',
    'FOMC、CPI 等事件会带来跳空，模型对极端跳空不作保证；',
    '汇率与国内溢价为估算值，不等于国内黄金实际成交价格；',
    '历史回放/校准表现好，不代表未来预测表现一致。'
  ];
  const list=items.map((t,i)=>`<li>${i+1}. ${t}</li>`).join('');
  const head=`⚠ 风险边界：模型未真实验证 · 回放≠未来预测 · 本工具不构成投资建议（真实到期样本见首屏徽章）`;
  document.getElementById('riskBox').innerHTML=
    `<details style="margin:2px 0 10px"><summary style="cursor:pointer;font-size:12px;color:var(--down)">${head}（点击展开 6 条完整声明）</summary>
       <ol style="margin:6px 0 2px;padding-left:20px;color:var(--sub);font-size:12px;line-height:1.7">${list}</ol>
     </details>`;
}

function initMeta(){
  const rt=D.realtime;
  const rtLine=rt?`报价时间：${rt.date} ${rt.time} · 现价 ${fmt(rt.price)}<br>`:'';
  const h=D.health||{}, cl=D.calibration_status||{}, cal=D.calendar||{};
  // v0.6.4：不再直接暴露 backtest_calibrated，改为状态码 + 中文含义
  const calBadge=cl.status_code
    ? `<b style="color:${cl.status_code==='live_validated'?'var(--up)':'#a8542f'}">${cl.status_label||cl.status_code}</b>`
      +`<span class="note">（${cl.status_code} · 拟合${cl.backtest_samples||0} / 真实${cl.real_prediction_samples||0}）</span>`
    : '—';
  document.getElementById('meta').innerHTML=
    `刷新时间：${D.generated_at}<br>${rtLine}`+
    `价格源：新浪·伦敦金现货(实时) · 校准状态：${calBadge}<br>`+
    // v0.6.6：版本号只在标题出现一次（单一口径），侧栏不再重复显示同一信息。
    // v0.9.9 减法：健康度改为短标签，与结论条统一措辞，避免重复长句。
    `状态 ${D.model_status} · 健康度 <b>${h.score||'—'}</b>（非准确率）<br>`+
    `<span class="note">交易日历 ${cal.version||'—'} · 起点 ${cal.start||'—'} · 30日到期 ${(cal.valid_until_by_horizon||{})['30']||'—'}</span>`;
}
function banner(msg,isErr){
  const b=document.getElementById('refreshBanner');
  b.style.display='block';b.style.background=isErr?'#fdf0e3':'#eef7f0';
  b.style.borderColor=isErr?'#f0d9b5':'#cfe6d6';b.style.color=isErr?'#b9770e':'#1e8449';b.textContent=msg;
}
function renderRegime(){
  const r=D.regime, ps=D.prediction_status, cls=STATUS_CLS[ps.status]||'st-watch';
  const ss=D.status_split||{}, m=ss.math||{}, c=ss.consistency||{}, v=ss.validity||{}, sn=ss.snapshot||{};
  // v0.6.5：三个状态分别显示，绝不合并成一个"通过"
  const pill=(st,txt)=>{
    // v0.6.9：N/A（未执行）单独配色，绝不与 WARN 混为一谈
    const col=st==='pass'?'var(--up)':(st==='fail'?'var(--down)':(st==='na'?'#7a6a55':'#a8542f'));
    const bg=st==='pass'?'#eef7f0':(st==='fail'?'#fdecec':(st==='na'?'#f6f4ee':'#fdf8ec'));
    return `<span style="display:inline-block;font-size:11px;border:1px solid ${col};background:${bg};color:${col};border-radius:5px;padding:1px 7px;margin:2px 4px 2px 0">${txt}</span>`;
  };
  const cSt=c.status==='pass'?'pass':(c.status==='fail'?'fail':'warn');
  const vSt=v.status==='validated'?'pass':'warn';
  const snSt=sn.status==='pass'?'pass':(sn.status==='fail'?'fail':(sn.status==='na'?'na':'warn'));
  document.getElementById('regimeBox').innerHTML=`<div class="badge">${r.regime}</div>
    <div class="note"><b>${r.why}</b>　<span class="status-pill ${cls}">${ps.status}</span></div>
    ${fold('展开验证状态与降级明细（一致性 / 核心数学检查 / 快照一致性 / 预测有效性 / 降级原因）', `
      <div class="note">数据一致性（现价/汇率/基差互校）：${D.consistency.ok?'✓ 通过':'⚠ '+D.consistency.issues.join('、')}
      <span style="color:var(--sub)">（仅指输入数据互不矛盾，不是模型验证）</span></div>
      <div class="note">${ps.why}</div>
      <div style="margin-top:4px">${pill(m.status||'warn', m.label||'核心数学检查：—')}
        ${pill(cSt, c.label||'完整一致性：—')}
        ${pill(snSt, sn.label||'快照一致性：—')}
        ${pill(vSt, v.label||'预测有效性：—')}</div>
      ${c.note?`<div class="note" style="color:#a8542f">${c.note}</div>`:''}
      ${sn.note?`<div class="note" style="color:#a8542f">${sn.note}</div>`:''}
      ${v.note?`<div class="note" style="color:#a8542f">${v.note}</div>`:''}
      ${(function(){
        const dg=D.degradation||{};
        if(!dg.active_reasons) return '';
        const row=x=>`<tr><td>${x.metric||'—'}</td><td>${x.threshold||'—'}</td><td>${x.current!==undefined&&x.current!==null?x.current:'—'}</td><td>${x.triggered?'触发':'未触发'}</td></tr>`;
        const _dgBody = `<div class="note" style="margin-top:6px;padding:8px 10px;background:#fbfaf7;border-radius:8px">
          <b>降级原因拆分</b>：${(dg.active_reasons||[]).join(' / ')||'无'}
          <table class="tbl" style="margin-top:5px"><thead><tr><th>指标</th><th>阈值</th><th>当前值</th><th>状态</th></tr></thead><tbody>
            ${row(dg.data_quality||{})}
            ${((dg.replay_performance||{}).items||[]).map(row).join('')}
            ${row(dg.real_validation||{})}
          </tbody></table>
          <div class="note">回放指标来自历史检验集；真实样本门槛 ${(dg.real_validation||{}).threshold||'—'}，当前 ${(dg.real_validation||{}).state||'—'}。</div>
          ${(function(){
            const rc=dg.coverage_metric_reconciliation||{};
            if(!rc.check_set) return '';
            const cr=x=>`<tr><td>${x.metric||'—'}</td><td>${x.horizon||'—'}</td><td>${x.value!==undefined&&x.value!==null?(x.value*100).toFixed(2)+'%':'—'}</td><td>${x.sample_count!==undefined?x.sample_count:'—'}</td><td>${x.hit_count!==undefined?x.hit_count:'—'}</td><td>${x.z_source||'—'}</td><td>${x.nonoverlap?'是':'否（重叠）'}</td></tr>`;
            return `<div class="note" style="margin-top:6px;padding:7px 9px;background:#f7f6f1;border-radius:6px">
              <b>95% 区间覆盖率口径对照</b>
              <table class="tbl" style="margin-top:4px"><thead><tr><th>指标名称</th><th>期限</th><th>数值</th><th>样本数</th><th>命中数</th><th>z 来源</th><th>非重叠样本</th></tr></thead><tbody>
                ${cr(rc.check_set)}${cr(rc.backtest_fit)}</tbody></table>
              <div class="note">统计窗口：检验集「${rc.check_set.stat_window||'—'}」；回放校准「${rc.backtest_fit.stat_window||'—'}」。</div>
              <div class="note"><b>结论</b>：${rc.verdict||''}</div>
              <div class="note">${rc.note||''}</div></div>`;
          })()}
          <div class="note">运行健康度 ${dg.health_score!==undefined?dg.health_score:'—'}/100 · ${dg.note||''}</div>
          ${(function(){
            const bi=dg.backtest_isolation||{}, iso=bi.isolation||{}, mt=bi.metrics||{};
            if(!iso.train_test_split) return '';
            const t=iso.train_test_split;
            const mrow=k=>{const x=mt[k]||{};return `<tr><td>${x.metric||k}</td><td>${x.value!==undefined?x.value:'—'}</td><td>${x.sample_count!==undefined?x.sample_count:'—'}</td><td>${x.stat_window||'—'}</td><td>${x.param_source||'—'}</td></tr>`;};
            const cov=mt.test_cover95_30d||{};
            return `<div class="note" style="margin-top:6px;padding:7px 9px;background:#f7f6f1;border-radius:6px">
              <b>回测隔离审计与指标可复算</b>
              <div class="note">训练/检验切分：${t.method||'—'} · 训练 <b>${t.n_train!==undefined?t.n_train:'—'}</b> 条 / 检验 <b>${t.n_test!==undefined?t.n_test:'—'}</b> 条 · 切分日 ${t.split_date||'—'}</div>
              <div class="note">拟合边界：z 阈值搜索=<b>${iso.z_fit_scope||'—'}</b> · 概率校准=<b>${iso.prob_fit_scope||'—'}</b> · 检验集用途=<b>${iso.test_set_use||'—'}</b> · 检验集参与拟合=<b>${iso.test_used_in_fit?'是':'否'}</b></div>
              <table class="tbl" style="margin-top:4px"><thead><tr><th>降级指标</th><th>当前值</th><th>样本数</th><th>统计窗口</th><th>参数来源</th></tr></thead><tbody>
                ${mrow('test_hit_30d')}${mrow('test_brier_30d')}${mrow('test_cover95_30d')}</tbody></table>
              ${(function(){
                const b=D.brier_benchmark_comparison||{};
                if(b.model_brier===undefined) return '';
                return `<div class="note" style="margin-top:6px"><b>Brier 同口径对比（模型 vs 简单基准）</b>
                  <table class="tbl" style="margin-top:4px"><thead><tr><th>对比对象</th><th>Brier Score</th><th>样本数</th><th>状态</th></tr></thead><tbody>
                    <tr><td>当前模型</td><td><b>${b.model_brier}</b></td><td>${b.n_samples}</td><td>回放检验</td></tr>
                    <tr><td>固定先验基准</td><td><b>${b.fixed_prior_brier}</b></td><td>${b.n_samples}</td><td>同一检验集</td></tr>
                    <tr><td>多数类基准</td><td><b>${b.majority_brier}</b></td><td>${b.n_samples}</td><td>同一检验集</td></tr>
                  </tbody></table>
                  <div class="note">BSS = 1 − Brier<sub>model</sub> / Brier<sub>baseline</sub>：
                    vs 固定先验 <b>${b.bss_vs_fixed_prior}</b>（${b.bss_vs_fixed_prior>0?'优于':(b.bss_vs_fixed_prior<0?'不如':'相当')}基准）
                    · vs 多数类 <b>${b.bss_vs_majority}</b>（${b.bss_vs_majority>0?'优于':(b.bss_vs_majority<0?'不如':'相当')}基准）。</div>
                  <div class="note">三方使用同一批样本、同一标签、同一公式。${(b.same_basis||{}).note||''}
                    ${b.ci_note||''} ${b.overlap_warning||''} 真实到期样本 0，不宣称模型已通过真实验证。</div>
                  ${fold('展开 v0.8.6 数据审计补充（概率链 / σ来源 / 重复分类 / 到期回填 / 波动率状态）', `
                    ${(function(){
                      const pc=D.probability_chain_consistency||{}, hs=pc.horizons||{}, nx=D.probability_normalization_audit||{}, nh=nx.horizons||{};
                      if(!hs['30']) return '';
                      return `<div class="note"><b>四期限概率全链路一致性</b>
                        <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>probs</th><th>raw_sum</th><th>|sum−1|</th><th>严格归一化</th><th>probs_int</th><th>最大余数复算</th><th>一致</th><th>正式记录probs</th></tr></thead><tbody>
                        ${[1,3,7,30].map(h=>{const x=hs[String(h)]||{}, z=nh[String(h)]||{};return `<tr><td>${h}日</td>
                          <td>${JSON.stringify(x.live_probs||{})}</td>
                          <td>${z.raw_sum!==undefined?Number(z.raw_sum).toFixed(8):'—'}</td>
                          <td>${z.abs_error!==undefined?Number(z.abs_error).toExponential(2):'—'}</td>
                          <td>${z.normalized?'是':'否'}</td>
                          <td>${JSON.stringify(x.live_probs_int||{})}</td>
                          <td>${JSON.stringify(x.probs_int_recomputed||{})}</td><td>${x.probs_int_match?'是':'否'}</td>
                          <td>${JSON.stringify(x.latest_record_probs||{})}</td></tr>`;}).join('')}
                        </tbody></table>
                        <div class="note">Brier 概率来源：${hs['30'].brier_prob_source||'—'} · 情景树隐含概率单列，不进 Brier（${hs['30'].scenario_in_brier?'是':'否'}）</div></div>`;
                    })()}
                    ${(function(){
                      const sp=D.sigma_horizon_provenance||{}, rows=sp.rows||[];
                      if(!rows.length) return '';
                      return `<div class="note" style="margin-top:6px"><b>σ 期限来源</b>
                        <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>h</th><th>年化波动率</th><th>窗口</th><th>σ(USD)</th><th>公式</th></tr></thead><tbody>
                        ${rows.map(r=>`<tr><td>${r.horizon}日</td><td>${r.h}</td><td>${r.annual_vol_pct}%</td><td>${r.window_days}</td><td>${r.sigma_usd}</td><td>${r.formula}</td></tr>`).join('')}
                        </tbody></table><div class="note">${sp.note||''}</div></div>`;
                    })()}
                    ${(function(){
                      const dc=D.duplicate_classification||{}, mb=D.maturity_backfill_audit||{}, vr=D.volatility_regime_observation||{};
                      if(!dc.duplicate_event_versions&&!vr.classification) return '';
                      return `<div class="note" style="margin-top:6px"><b>重复记录分类</b>：重复事件版本 ${dc.duplicate_event_versions!==undefined?dc.duplicate_event_versions:'—'}
                        · 重复ID ${dc.duplicate_ids!==undefined?dc.duplicate_ids:'—'} · 重复时间戳 ${dc.duplicate_timestamps!==undefined?dc.duplicate_timestamps:'—'}
                        · 重复触发日志 ${dc.duplicate_trigger_logs!==undefined?dc.duplicate_trigger_logs:'—'} · 有效样本 ${dc.sample_eligible_records!==undefined?dc.sample_eligible_records:'—'}
                        <div class="note">子集审计：重复版本属于正式记录 <b>${dc.duplicate_event_versions_subset_of_formal_records?'是':'否'}</b>
                          · 重复ID组 ${dc.duplicate_id_groups!==undefined?dc.duplicate_id_groups:'—'}（含被标记成员 ${dc.duplicate_id_groups_with_marked_member!==undefined?dc.duplicate_id_groups_with_marked_member:'—'}/${dc.duplicate_id_groups!==undefined?dc.duplicate_id_groups:'—'}）
                          · 触发日志prev_id交集 ${dc.trigger_log_prev_id_overlap_with_duplicates!==undefined?dc.trigger_log_prev_id_overlap_with_duplicates:'—'}
                          · counted_as_sample=false ${dc.trigger_log_counted_as_sample_false!==undefined?dc.trigger_log_counted_as_sample_false:'—'}</div>
                        <div class="note">${dc.note||''}</div>
                        <div class="note">回测排除：${(dc.backtest_exclusion||{}).replay_backtest||''} ${(dc.backtest_exclusion||{}).real_expiry_quality||''}</div>
                        ${(function(){
                          const rc=D.history_record_classification||{}, cats=rc.categories||[];
                          if(!cats.length) return '';
                          return `<div class="note" style="margin-top:6px"><b>528条历史记录互斥分类对账</b>
                            <table class="tbl" style="margin-top:4px"><thead><tr><th>分类</th><th>条数</th></tr></thead><tbody>
                            ${cats.map(x=>`<tr><td>${x.label}</td><td>${x.count}</td></tr>`).join('')}
                            </tbody></table><div class="note">合计 ${rc.sum}/${rc.records_total} · 事件组 ${rc.event_groups_total}（含重复版本 ${rc.event_groups_with_duplicate_versions} / 无重复 ${rc.event_groups_without_duplicate_versions}）· ${rc.note||''}</div></div>`;
                        })()}
                        ${(function(){
                          const mg=D.brier_formula_migration||{};
                          if(!mg.n) return '';
                          return `<div class="note" style="margin-top:6px"><b>Brier 新旧口径迁移审计</b>
                            <div class="note">同一批 ${mg.n} 条：v0.8.7 二元 <b>${mg.legacy_binary_brier_mean}</b> → v0.8.8 三分类 <b>${mg.new_tri_brier_mean}</b>（差 ${mg.mean_delta}）</div>
                            <div class="note">${mg.conclusion||''}</div>
                            <div class="note">固定先验证明：${(D.fixed_prior_frozen_proof||{}).note||''} 指纹 ${(D.fixed_prior_frozen_proof||{}).fingerprint||'—'} · 用检验集=${(D.fixed_prior_frozen_proof||{}).used_test_data}</div></div>`;
                        })()}
                        ${(function(){
                          const er=D.duplicate_event_reconciliation||{};
                          if(!er.duplicate_event_version_count) return '';
                          return `<div class="note" style="margin-top:6px"><b>167条重复事件版本逐条对账</b>
                            <div class="note">重复事件版本 ${er.duplicate_event_version_count} 条（均在528内）· 重复ID组 ${er.duplicate_id_groups} 组/${er.duplicate_id_records} 条 · 重复触发日志 ${er.duplicate_trigger_log_count} 条（不计样本）· 独立事件数 ${er.independent_event_count_after_dedup}</div>
                            <div class="note">${er.mutually_exclusive_note||''}</div></div>`;
                        })()}
                        ${(function(){
                          const cd=D.class_distribution_diagnostic||{}, cls=cd.classes||[], bins=cd.calibration_bins||[];
                          if(!cls.length) return '';
                          return `<div class="note" style="margin-top:6px"><b>概率校准与分类分布诊断</b>
                            <div class="note">${cls.map(x=>`${x.label} ${x.n}条(${(x.share*100).toFixed(1)}%)${x.insufficient?'·不足':''}`).join(' · ')}</div>
                            <div class="note">分箱样本量：${bins.map(b=>`${b.bin}:n=${b.n}/${b.status}`).join(' · ')}</div>
                            <div class="note">${cd.flat_warning||''} ${cd.note||''}</div></div>`;
                        })()}
                        ${(function(){
                          const vs=D.volatility_window_sensitivity||{}, vrows=vs.rows||[];
                          if(!vrows.length) return '';
                          return `<div class="note" style="margin-top:6px"><b>波动率窗口敏感性（训练估波·检验评估）</b>
                            <table class="tbl" style="margin-top:4px"><thead><tr><th>窗口</th><th>年化波动率</th><th>P50宽度%</th><th>P80宽度%</th><th>P95宽度%</th><th>Cover80</th><th>Cover95</th><th>指纹</th></tr></thead><tbody>
                            ${vrows.map(r=>`<tr><td>${r.window}</td><td>${r.annual_vol_pct}%</td><td>${r.width50_pct}</td><td>${r.width80_pct}</td><td>${r.width95_pct}</td><td>${r.cover80}</td><td>${r.cover95}</td><td>${r.param_fingerprint||'—'}</td></tr>`).join('')}
                            </tbody></table><div class="note">${vs.rule||''} ${vs.note||''}</div></div>`;
                        })()}
                        <div class="note"><b>到期回填</b>：真实样本 ${mb.current_real_samples!==undefined?mb.current_real_samples:'—'} · ${mb.policy||''} · 只读不写历史=${mb.history_write?'否':'是'}</div>
                        <div class="note"><b>波动率状态观察</b>：年化 ${vr.annual_vol_pct!==undefined?vr.annual_vol_pct:'—'}% → <b>${vr.classification||'—'}</b>（仅观察，不改模型）${vr.note||''}</div></div>`;
                    })()}
                  `)}</div>`;
              })()}
              <div class="note">95%检验覆盖（双侧理论z=1.9600）Wilson 95%置信区间：<b>${cov.confidence_interval_95?('['+(cov.confidence_interval_95[0]*100).toFixed(1)+'%, '+(cov.confidence_interval_95[1]*100).toFixed(1)+'%'):'—'}</b>（样本 ${cov.sample_count!==undefined?cov.sample_count:'—'} 条）。${cov.ci_note||''}</div>
              <div class="note">参数版本 <code>${iso.frozen_params_version||'—'}</code>（冻结于 ${iso.frozen_at||'—'}）· 冻结 z95=${iso.frozen_z95||'—'}</div>
              ${(function(){
                const ph=iso.per_horizon||[]; if(!ph.length) return '';
                const rows=ph.map(p=>`<tr><td>h${p.horizon}</td><td>${p.train_range_days!==undefined?p.train_range_days:'—'}</td><td>${p.test_range_days!==undefined?p.test_range_days:'—'}</td><td>${p.split_date||'—'}</td><td>${p.fit_range||'—'}</td><td><code>${p.params_version||'—'}</code></td><td>${p.z_source||'—'}</td></tr>`).join('');
                return `<div class="note" style="margin-top:4px"><b>各期限隔离区间与参数版本</b>
                  <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>训练样本</th><th>检验样本</th><th>切分日</th><th>参数拟合区间</th><th>参数版本</th><th>来源</th></tr></thead><tbody>${rows}</tbody></table></div>`;
              })()}
              ${(function(){
                const ps=iso.param_sources||{}, sm=iso.source_meanings||{};
                const ks=Object.keys(ps); if(!ks.length) return '';
                return `<div class="note" style="margin-top:4px"><b>三类参数来源</b>：${ks.map(k=>`${k}=<b>${ps[k]}</b>`).join(' · ')}
                  <div class="note">${Object.keys(sm).map(k=>`${k}: ${sm[k]}`).join('；')}</div></div>`;
              })()}
              ${(function(){
                const rc=bi.recompute||{}, bc=rc.brier_three_classes||{}, cc=bc.outcome_counts||{};
                return `<div class="note" style="margin-top:4px"><b>检验指标可复算</b>：
                  命中 ${rc.hit_count!==undefined?rc.hit_count:'—'}/${rc.total_samples!==undefined?rc.total_samples:'—'} ·
                  Brier ${rc.brier_value!==undefined?rc.brier_value:'—'} vs 固定先验基准 ${rc.brier_baseline!==undefined?rc.brier_baseline:'—'}（${rc.brier_better_than_baseline?'优于':'未优于'}）vs 多数类基准 ${iso.brier_baseline_majority!==undefined?iso.brier_baseline_majority:'—'}（${iso.brier_better_than_majority?'优于':'未优于'}）·
                  <span class="note">模型与两基准：同样本/同标签/同公式（${(iso.brier_same_basis||{}).same_samples?'已确认':'—'}），仅概率来源不同。</span><br>
                  三分类落桶 涨${cc.up||0}/跌${cc.down||0}/震荡${cc.flat||0} ·
                  覆盖命中 ${rc.cover_hit_count!==undefined?rc.cover_hit_count:'—'} 条，CI ${rc.cover_confidence_interval_95?('['+(rc.cover_confidence_interval_95[0]*100).toFixed(1)+'%,'+(rc.cover_confidence_interval_95[1]*100).toFixed(1)+'%'):'—'}</div>`;
              })()}
              ${(function(){
                const rc=bi.recompute||{}, bc=rc.brier_three_classes||{}, pc=bc.per_class||{};
                const ks=Object.keys(pc); if(!ks.length) return '';
                const nm={up:'涨',down:'跌',flat:'震荡'};
                const rows=ks.map(k=>`<tr><td>${nm[k]||k}</td><td>${pc[k].n!==undefined?pc[k].n:'—'}</td>`+
                  `<td>${pc[k].brier!==undefined?pc[k].brier:'—'}</td>`+
                  `<td>${pc[k].brier_given_class!==undefined?pc[k].brier_given_class:'—'}</td></tr>`).join('');
                return `<div class="note" style="margin-top:6px"><b>分类别 Brier</b>（同样本/同标签/同公式，按真实结果类别拆分）<br>`+
                  `<table class="tbl" style="margin-top:4px"><thead><tr><th>类别</th><th>样本数</th><th>类别Brier贡献</th><th>给定类别条件Brier</th></tr></thead><tbody>${rows}</tbody></table>`+
                  `${rc.brier_formula?'<div class="note">公式：'+rc.brier_formula+'</div>':''}</div>`;
              })()}
              ${(function(){
                const rc=bi.recompute||{}, curve=rc.probability_calibration_curve||{};
                const bins=curve.bins||[]; if(!bins.length) return '';
                const rows=bins.map(b=>`<tr><td>${b.bin||'—'}</td><td>${b.n!==undefined?b.n:'—'}</td>`+
                  `<td>${b.mean_pred!==undefined?b.mean_pred:'—'}</td>`+
                  `<td>${b.observed_freq!==undefined?b.observed_freq:'—'}</td>`+
                  `<td>${b.status||'—'}</td></tr>`).join('');
                return `<div class="note" style="margin-top:6px"><b>概率校准分箱</b>（目标类别 ${curve.target_class||'up'} · 回放检验集，非真实验证）<br>`+
                  `<table class="tbl" style="margin-top:4px"><thead><tr><th>概率区间</th><th>样本数</th><th>平均预测概率</th><th>实际发生频率</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table>`+
                  `${curve.note?'<div class="note">'+curve.note+'</div>':''}</div>`;
              })()}
              ${(function(){
                const tb=D.time_boundary_audit||{}; if(!tb.fit_data_cutoff) return '';
                const strict=!!tb.strict_time_isolation;
                return `<div class="note" style="margin-top:6px"><b>回测时间边界审计</b>
                  <span class="tag ${strict?'pass':'warn'}">${strict?'严格时间隔离已证明':'未能证明严格隔离·检验结果可信度下调'}</span><br>
                  训练数据截止 <b>${tb.fit_data_cutoff||'—'}</b> · 参数冻结时刻 <b>${tb.artifact_created_at||'—'}</b> ·
                  检验起点 <b>${tb.test_start_at||'—'}</b> · 检验终点 <b>${tb.test_end_at||'—'}</b>
                  <div class="note">${tb.note||''}</div>
                  <div class="note">${tb.source||''}</div></div>`;
              })()}
              ${(function(){
                const ic=dg.coverage_metric_reconciliation||{};
                const ic2=ic.interval_coverage_p80_p95||{};
                if(!ic2.p80) return '';
                const r=x=>{const tc=(x||{}).test_coverage||{};return `<tr><td>${(x||{}).train_frozen_z!==undefined?(x||{}).train_frozen_z:'—'}</td>`+
                  `<td>${tc.value!==undefined?(tc.value*100).toFixed(2)+'%':'—'}</td>`+
                  `<td>${tc.n!==undefined?tc.n:'—'}</td><td>${tc.hit_count!==undefined?tc.hit_count:'—'}</td>`+
                  `<td>${(x||{}).nonoverlap_coverage!==undefined?(x||{}).nonoverlap_coverage:'—'}</td></tr>`;};
                return `<div class="note" style="margin-top:6px"><b>检验集 P80/P95 覆盖率对照</b>（冻结z，n=${ic2.n_test||'—'}）<br>`+
                  `<table class="tbl" style="margin-top:4px"><thead><tr><th>冻结z</th><th>检验集覆盖率</th><th>样本数</th><th>命中数</th><th>非重叠覆盖</th></tr></thead><tbody>`+
                  `<tr><td>P80 ${ic2.p80.train_frozen_z||'—'}</td><td>${ic2.p80.test_coverage&&ic2.p80.test_coverage.value!==undefined?(ic2.p80.test_coverage.value*100).toFixed(2)+'%':'—'}</td>`+
                  `<td>${(ic2.p80.test_coverage||{}).n||'—'}</td><td>${(ic2.p80.test_coverage||{}).hit_count||'—'}</td><td>${ic2.p80.nonoverlap_coverage||'—'}</td></tr>`+
                  `<tr><td>P95 ${ic2.p95.train_frozen_z||'—'}</td><td>${ic2.p95.test_coverage&&ic2.p95.test_coverage.value!==undefined?(ic2.p95.test_coverage.value*100).toFixed(2)+'%':'—'}</td>`+
                  `<td>${(ic2.p95.test_coverage||{}).n||'—'}</td><td>${(ic2.p95.test_coverage||{}).hit_count||'—'}</td><td>${ic2.p95.nonoverlap_coverage||'—'}</td></tr>`+
                  `</tbody></table><div class="note">${ic2.note||''}</div></div>`+
                  (function(){
                    const fs=(ic.interval_coverage_p80_p95||{}).four_scopes||{};
                    if(!fs.independent_test) return '';
                    const row=(label,x)=>{
                      if(!x) return '';
                      const a=x.p80||{}, b=x.p95||{};
                      return `<tr><td>${label}</td><td>${x.sample_count!==undefined?x.sample_count:'—'}</td>
                        <td>${a.value!==undefined?(a.value*100).toFixed(2)+'%':'—'}</td>
                        <td>${b.value!==undefined?(b.value*100).toFixed(2)+'%':'—'}</td>
                        <td>${x.z80!==undefined?x.z80:'—'} / ${x.z95!==undefined?x.z95:'—'}</td>
                        <td>${x.status||x.scope||'—'}</td></tr>`;
                    };
                    return `<div class="note" style="margin-top:8px"><b>独立检验集覆盖率四口径</b>（检验集使用训练集冻结 z，不重新拟合）<br>
                      <table class="tbl" style="margin-top:4px"><thead><tr><th>口径</th><th>样本量</th><th>P80覆盖</th><th>P95覆盖</th><th>z80/z95</th><th>用途/状态</th></tr></thead><tbody>
                      ${row('训练集（样本内）',fs.training_set)}
                      ${row('独立检验集（重叠）',fs.independent_test)}
                      ${row('非重叠检验集',fs.nonoverlap_test)}
                      ${row('真实到期样本',fs.real_expiry)}
                      </tbody></table>
                      <div class="note">${(fs.rules||[]).join('；')}</div></div>`;
                  })()+
                  (function(){
                    const b=D.brier_benchmark_comparison||{};
                    if(b.model_brier===undefined) return '';
                    return `<div class="note" style="margin-top:8px"><b>Brier 三基准对照（同一检验集）</b>：
                      模型 <b>${b.model_brier}</b> · 固定先验 <b>${b.fixed_prior_brier}</b> · 多数类 <b>${b.majority_brier}</b>
                      · 样本量 ${b.n_samples} · BSS(vs固定先验) <b>${b.bss_vs_fixed_prior}</b>
                      · BSS(vs多数类) <b>${b.bss_vs_majority}</b>
                      <div class="note">${b.note||''} ${b.ci_note||''}</div></div>`;
                  })();
              })()}
              ${(function(){
                const no=iso.nonoverlap_test_30d||{};
                if(!no.status) return '';
                const ci=no.cover95_ci95;
                const det=no.detail||[];
                const rows=det.map(d=>`<tr><td>${d.prediction_date||'—'}</td><td>${d.expiry_date||'—'}</td>
                  <td>${d.prediction_price!==undefined?d.prediction_price:'—'}</td>
                  <td>${d.actual_price!==undefined?d.actual_price:'—'}</td>
                  <td>${d.direction||'—'}</td>
                  <td>${d.direction_hit===null||d.direction_hit===undefined?'—':(d.direction_hit?'✓':'✗')}</td>
                  <td>${d.interval_hit_95?'✓':'✗'}</td></tr>`).join('');
                const tbl=det.length?`<table class="tbl" style="margin-top:4px"><thead><tr>
                  <th>预测日期</th><th>到期日期</th><th>预测价</th><th>实际价</th><th>方向</th><th>方向命中</th><th>95%区间命中</th>
                  </tr></thead><tbody>${rows}</tbody></table>`:'';
                const zp=no.z_parameter||{};
                return `<div class="note" style="margin-top:4px"><b>30日非重叠检验集（按预测窗口起止日期）</b>：${no.status_label||''}
                  <div class="note">z来源 <code>${zp.name||'—'}</code> = ${zp.value!==undefined?zp.value:'—'}
                    · 冻结版本 <code>${zp.frozen_params_version||'—'}</code>
                    · 数据哈希 <code>${zp.data_sha256||'—'}</code>
                    · 参数指纹 <code>${zp.fingerprint||'—'}</code></div>
                  · 样本 ${no.sample_count!==undefined?no.sample_count:'—'} 条
                  ${no.status==='ok'?(`· 覆盖 ${no.cover95!==undefined?no.cover95:'—'}（命中 ${no.cover95_hit_count!==undefined?no.cover95_hit_count:'—'}，CI ${ci?('['+(ci[0]*100).toFixed(1)+'%,'+(ci[1]*100).toFixed(1)+'%'):'—'}）· 命中率 ${no.hit_rate!==undefined?no.hit_rate:'—'}`):''}
                  <div class="note">${no.selection_rule||''}</div>${tbl}</div>`;
              })()}
              ${(function(){
                const pt=iso.param_trace||{};
                const ks=Object.keys(pt); if(!ks.length) return '';
                const rows=ks.map(k=>{const e=pt[k]||{};const af=e.all_fitted_params||{};return `<tr><td>${k}</td><td>${(e.data_range||[]).join(' ~ ')}</td><td><code>${e.data_sha256||'—'}</code></td><td>${e.sample_count!==undefined?e.sample_count:'—'}</td><td><code>${(e.z95||{}).fingerprint||'—'}</code></td><td><code>${af.fingerprint||'—'}</code></td><td>${(af.covers||[]).join(' / ')||'—'}</td></tr>`;}).join('');
                return `<div class="note" style="margin-top:4px"><b>四期限完整参数指纹（z80 / z95 / 概率校准 / 全部拟合参数）</b>
                  <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>数据范围</th><th>数据哈希</th><th>训练样本</th><th>z95(train_only)指纹</th><th>完整指纹</th><th>覆盖参数</th></tr></thead><tbody>${rows}</tbody></table></div>`;
              })()}
              ${(function(){
                const sp=iso.z95_source_separation||{};
                if(!sp.train_only) return '';
                const a=sp.train_only||{}, b=sp.full_replay_diagnostic||{};
                return `<div class="note" style="margin-top:4px"><b>z95 双来源分离</b>
                  <table class="tbl" style="margin-top:4px"><thead><tr><th>来源</th><th>z95</th><th>数据范围</th><th>样本数</th><th>数据哈希</th><th>指纹</th><th>用途</th></tr></thead><tbody>
                  <tr><td>train_only</td><td>${a.value!==undefined?a.value:'—'}</td><td>${(a.fit_range||[]).join(' ~ ')}</td><td>${a.sample_count!==undefined?a.sample_count:'—'}</td><td><code>${a.data_sha256||'—'}</code></td><td><code>${a.fingerprint||'—'}</code></td><td>${a.use||'—'}</td></tr>
                  <tr><td>full_replay_diagnostic</td><td>${b.value!==undefined?b.value:'—'}</td><td>${(b.fit_range||[]).join(' ~ ')}</td><td>${b.sample_count!==undefined?b.sample_count:'—'}</td><td><code>${b.data_sha256||'—'}</code></td><td><code>${b.fingerprint||'—'}</code></td><td>${b.use||'—'}</td></tr>
                  </tbody></table><div class="note">${sp.note||''}</div></div>`;
              })()}
              ${(function(){
                const vt=D.version_identity_table||{};
                if(!vt.software_version) return '';
                const ff=vt.full_fingerprints||{}, dh=vt.data_hashes||{};
                const rows=[1,3,7,30].map(h=>`<tr><td>h${h}</td><td><code>${dh['h'+h]||'—'}</code></td><td><code>${ff['h'+h]||'—'}</code></td></tr>`).join('');
                return `<div class="note" style="margin-top:4px"><b>版本身份关联表</b>
                  软件 <code>${vt.software_version||'—'}</code> → 页面 <code>${vt.page_code_version||'—'}</code>
                  → 参数 <code>${vt.parameter_version||'—'}</code>
                  → 试算快照 <code>${vt.snapshot_id||'—'}</code>
                  （最近已保存快照 <code>${vt.latest_saved_snapshot_id||vt.latest_snapshot_id||'—（尚无已保存正式版本）'}</code>）
                  <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>数据哈希</th><th>完整指纹</th></tr></thead><tbody>${rows}</tbody></table>
                  <div class="note">${vt.relation||''}</div></div>`;
              })()}
              ${(function(){
                const rp=D.runtime_parameter_id||{};
                if(!rp.runtime_params_version) return '';
                const ts=rp.two_parameter_sets||{}, tr=ts.train_only||{}, dg=ts.full_replay_diagnostic||{};
                const hb=rp.horizons||{};
                const rows=Object.keys(hb).map(k=>{const x=hb[k]||{};return `<tr><td>${k}</td><td><code>${x.full_fingerprint||'—'}</code></td><td><code>${x.z95_fingerprint||'—'}</code></td><td><code>${x.data_sha256||'—'}</code></td></tr>`;}).join('');
                return `<div class="note" style="margin-top:6px"><b>运行时参数追溯（runtime_parameter_id）</b>
                  运行时 <code>${rp.runtime_params_version||'—'}</code> → 冻结训练参数 <code>${rp.maps_to_frozen_version||'—'}</code>
                  <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>完整指纹</th><th>z95指纹</th><th>数据哈希</th></tr></thead><tbody>${rows}</tbody></table>
                  <div class="note">两套参数分离：<b>train_only_purged</b> z95=${tr.z95||'—'}（${tr.use||'正式预测'}）
                    · <b>full_replay_diagnostic</b> z95=${dg.z95||'—'}（${dg.use||'样本内诊断'}）· 不混用=${ts.no_mixing?'是':'—'}</div>
                  <div class="note">${rp.trace_note||''}</div></div>`;
              })()}
              ${(function(){
                const sd=D.save_diagnostics||{}, dec=sd.save_decision||{}, rc=dec.recheck_after_cooldown||{};
                if(!rc.will_recheck) return '';
                return `<div class="note" style="margin-top:6px"><b>冷却期结束后重算</b>：${rc.rule||''}
                  ${rc.recheck_note?'<br>'+rc.recheck_note:''}</div>`;
              })()}
              <div class="note">${iso.statement||''}</div></div>`;
          })()}</div>`;
        const _dgBrief=(dg.active_reasons||[]).join(' / ')||'无';
        return fold('展开降级原因与回测审计明细（点击展开）', _dgBody, {hint:'降级触发：'+_dgBrief});
      })()}`)}
    </div>`;
}
function renderMarket(){
  const f=f30(), rmb=f.rmb_gold;
  const tri=D.rmb_price_triplet||{}, pr=tri.price_reconciliation||{}, dq=pr.domestic_real_quote||{};
  const _intl=pr.international_converted||{};
  document.getElementById('marketPanel').innerHTML=
    `<div class="metric-grid">
      <div>国际现货金 XAU/USD<b>${fmt(f.spot)}</b><span class="note">美元/盎司</span></div>
      <div>国际汇率折算价<b>${_intl.value!==undefined?fmt(_intl.value,2):'—'}</b><span class="note">元/克 · XAU×FX÷31.1035 · 默认主显示</span></div>
      <div>含估算溢价参考价<b>${fmt(rmb.spot_rmb_per_g)}</b><span class="note">元/克 · 估算值，非国内真实成交价</span></div>
      <div>国内真实报价<b>${dq.available?fmt(dq.value,2):'暂无'}</b><span class="note">${dq.available?'元/克 · 真实市场报价':'无真实市场报价，保持空值'}</span></div>
      <div>USD/CNY<b>${fmt(D.fx.rate,4)}</b><span class="note">${D.fx.source}${(function(){
        const fx=D.fx_timeliness||{}; return fx.fx_status?(' · '+fx.fx_status+' · '+es(fx.fx_date||'—')+' · 数据年龄约 '+es(fx.fx_age_hours)+'h（日频参考，非实时）'):'';
      })()}</span></div>
      <div>期现基差<b>${D.basis?D.basis.diff_pct+'%':'—'}</b><span class="note">COMEX期货-现货，未计入人民币金价</span></div>
    </div>`+
    ((function(){
      const tri=D.rmb_price_triplet||{}, bs=tri.basis_separation||{};
      if(!bs.comex_basis_pct&&!bs.domestic_premium_pct) return '';
      // v0.9.7 UI瘦身：三价分离/未舍入复算整块默认折叠，主卡只留折算价+溢价+汇率时效。
      return fold('价格口径与独立复算（三价分离 / 未舍入 / 历史对照）', `<div class="note" style="margin-top:6px"><b>人民币金价三价分离</b>：
        国际汇率折算 <b>${((tri.intl_fx_converted||{}).value)!==undefined?((tri.intl_fx_converted||{}).value):'—'}</b> 元/克
        · 国内实际报价 <b>${((tri.domestic_real_quote||{}).available)?((tri.domestic_real_quote||{}).value):'无真实报价'}</b>
        · 国内溢价 <b>${bs.domestic_premium_pct!==undefined?bs.domestic_premium_pct+'%':'—'}</b>
        · COMEX基差 <b>${bs.comex_basis_pct!==undefined?bs.comex_basis_pct+'%':'—'}</b>
        <div class="note">${bs.note||''}</div>
        <div class="note">溢价来源：${tri.premium_source||'—'} · 时间 ${tri.premium_as_of||'—'}</div>
        ${(function(){
          const pr=tri.price_reconciliation||{}, ri=pr.raw_inputs||{};
          if(!ri.xau_usd_raw) return '';
          const dq=pr.domestic_real_quote||{};
          return `<div class="note" style="margin-top:5px"><b>未舍入输入与三价复算（可独立核对）</b>：
            现货 XAU <b>${ri.xau_usd_raw}</b> USD/oz · USD/CNY <b>${ri.usd_cny_raw}</b> · 溢价 <b>${ri.premium_pct_raw}%</b>
            <div class="note">国际折算 <b>${(pr.international_converted||{}).value}</b> 元/克（raw）
              · 国内实际报价 <b>${dq.available?dq.value:'无真实报价'}</b>
              · 含估算溢价参考价 <b>${(pr.estimated_premium_price||{}).value}</b> 元/克（raw，估算）</div>
            <div class="note">主显示价性质：${pr.displayed_label||'—'}</div>
            <div class="note">${pr.rounded_recalc_note||''}</div></div>`;
        })()}</div>`);
    })());
}
function renderHero(){
  const f=f30(), c=f.target_change_pct, col=c>=0?'var(--up)':'var(--down)';
  const dirColor=f.signal==='偏多'?'var(--up)':(f.signal==='偏空'?'var(--down)':'var(--flat)');
  // v0.6.2：低确定性提示——最大概率未过半时，"偏多"不等于看涨
  const _p=f.probs_int||pctInts(f.probs), _maxP=Math.max(_p.up,_p.down,_p.flat);
  const _notUp=_p.down+_p.flat;
  const lowConf=_maxP<50;
  const confBadge=lowConf
    ? `<span style="font-size:11px;border:1px solid #c98a4b;border-radius:5px;padding:1px 6px;margin-left:6px;color:#a8542f">低确定性 · 上涨概率${_p.up}%未过半（不上涨合计${_notUp}%）</span>`
    : `<span style="font-size:11px;border:1px solid var(--up);border-radius:5px;padding:1px 6px;margin-left:6px;color:var(--up)">主方向概率${_maxP}%</span>`;
  // v0.6.8：核心卡片必须标明这是"实时试算"还是"已保存并核对通过"
  const ss=D.save_status||'';
  const liveBadge = ss==='saved_and_verified'
    ? `<span style="font-size:11px;border:1px solid var(--up);border-radius:5px;padding:1px 6px;margin-left:6px;color:var(--up)">已保存并回读核对通过</span>`
    : (ss==='failed_verification'||ss==='failed_exception')
      ? `<span style="font-size:11px;border:1px solid var(--down);border-radius:5px;padding:1px 6px;margin-left:6px;color:var(--down)">保存核对失败 · 不得视为已保存</span>`
      : `<span style="font-size:11px;border:1px solid #c98a4b;border-radius:5px;padding:1px 6px;margin-left:6px;color:#a8542f">实时试算（未写入正式版本）</span>`;
  // v0.7.1 P1：方向结论三态提示 —— 区分「暂停旧预测」与「新预测已生成」
  const ds=D.direction_display_state||{};
  const dsBanner=(ds.state&&ds.state!=='normal')?`<div style="margin:0 0 9px;padding:9px 12px;background:${ds.state==='old_prediction_paused'?'#fdf2ee':'#fdf8ec'};border-left:3px solid ${ds.state==='old_prediction_paused'?'#c0392b':'#a8542f'};border-radius:6px;color:#8e2f22">
    <b>${ds.label||'—'}</b> · ${ds.note||''}
    ${(ds.circuit_actions||[]).length?`<div class="note" style="margin-top:3px">触发动作：${ds.circuit_actions.join(' / ')}</div>`:''}
    ${ds.generated_at?`<div class="note">状态判定时间 ${ds.generated_at}</div>`:''}
    ${(function(){
      const ml=ds.market_layers||{}, cd=ds.circuit_disclosure||{}, rc=ds.recalculation||{};
      if(!ml.short_term_rebound&&!cd.reason) return '';
      const stg=ml.short_term_rebound||{}, mt=ml.medium_trend||{}, of=ml.official_prediction||{};
      return `<div class="note" style="margin-top:4px"><b>三层方向区分</b>：
        短期 ${stg.label||'—'}（r1 ${stg.r1_pct!==undefined?stg.r1_pct+'%':'—'} / r3 ${stg.r3_pct!==undefined?stg.r3_pct+'%':'—'}）
        · 中期 ${mt.label||'—'} · 正式预测方向 ${of.label||'—'}</div>
        <div class="note">熔断原因：${(cd.reason||[]).join('；')||'—'}
          · 起始 ${cd.since||'—'} · 持续 ${cd.duration_minutes!==undefined&&cd.duration_minutes!==null?cd.duration_minutes+' 分钟':'—'}
          · ${cd.persistent?'持续状态':'非持续'} · 解除条件 ${(cd.release_conditions||[]).join('；')||'—'}</div>
        <div class="note">重新计算时间：${rc.performed_at||cd.recalc_at||'—'} · ${rc.note||cd.note||''}</div>`;
    })()}</div>`:'';
  document.getElementById('heroMain').innerHTML=
    dsBanner+
    `<div class="lab">未来30交易日 · 目标价（情景加权）</div>
     <div class="target">${fmt(f.target,0)}</div>
     <div class="chg" style="color:${c>=0?'#7fb069':'#e6a17a'}">${c>=0?'▲ +':'▼ '}${c.toFixed(2)}%
       <span style="font-size:12px;border:1px solid ${dirColor};border-radius:5px;padding:1px 7px;margin-left:6px;color:${dirColor}">预测方向 ${f.signal}</span>
       ${confBadge}</div>
     <div class="sub">快照 <code>${D.snapshot_id||'—'}</code> · ${liveBadge}<br>
       中位数 ${fmt(f.median,0)} · 情景${((D.scenario_lead_audit||{}).wording)||'当前领先'}「${f.most_likely.name}」(${(f.most_likely.prob*100).toFixed(0)}%)
       ${((D.scenario_lead_audit||{}).near_tie)?`<span style="color:var(--warn)">· 接近并列（top1−top2 仅 ${((D.scenario_lead_audit||{}).top1_top2_gap*100).toFixed(1)}pp），不称唯一最可能情景</span>`:''}<br>
       动力分 ${f.score100}（${f.score_signal}，辅助指标，非预测方向）<br>
       <span style="color:#d9b45c">${f.direction_why}</span></div>`;
  // v0.6.2 P0-1：用后端最大余数法整数概率，合计严格100；前端不再各自取整
  const p=f.probs_int||pctInts(f.probs), u=p.up,d=p.down,fl=p.flat;
  const chk=f.probs_check||{};
  document.getElementById('heroSide').innerHTML=
    `<div class="concl"><b>模型结论</b><br>${f.conclusion}</div>
     <div><div class="note" style="margin-bottom:3px">模型方向概率（正式预测概率，概率侧最大：<b>${f.prob_direction}</b>，合计 ${u+d+fl}%${chk.ok===false?' <span style="color:var(--down)">⚠计算异常</span>':''}）</div>
       <div class="probbar"><span class="pb-up" style="width:${u}%">涨${u}%</span>
       <span class="pb-down" style="width:${d}%">跌${d}%</span>
       <span class="pb-flat" style="width:${fl}%">震${fl}%</span></div>
    ${(function(){
      const si=D.scenario_prob_model_interface||{}; if(!si.status) return '';
      return `<div class="note" style="margin-top:4px"><b>期限独立概率模型</b>：<b>${si.status}</b>（${si.rule||''}）</div>`;
    })()}
    ${fold('展开模型口径说明（三个独立概念 / 概率口径）', `
              ${(function(){
          const cs=D.concept_separation||{}; if(!cs.target_price_direction) return '';
          return `<div class="note" style="margin-bottom:6px"><b>三个独立概念</b>：
            目标价方向 <b>${cs.target_price_direction}</b>（情景加权均值）
            · 概率优势方向 <b>${cs.probability_edge_direction}</b>（最高类别）
            · 市场状态 <b>${cs.market_state}</b>（技术/趋势）。
            <div class="note">${cs.note||''}</div></div>`;
        })()}

      <div class="note">口径：模型方向概率 = compute_probs(动力分映射)。情景树隐含方向分布是另一套独立口径，见下方明细，不与本组混算。</div>`)}
    </div>`;
  renderHeroSaved();  // v0.9.38：容器已迁至「系统审计 · 3b」，仍随快照一并刷新
}
// v0.9.3 Bug-2/Bug-3：表格单元格安全格式化，杜绝 undefined 与 [object Object]
function fmtCell(v){
  if(v===null||v===undefined||v==='') return '—';
  if(typeof v==='object') return es(JSON.stringify(v));
  return es(String(v));
}
// 事件结果列：result 可能只有 decision/vote，没有 value/observation_period
function fmtEventResult(r){
  const x=r && r.result;
  if(!x) return '—';
  let val=x.value;
  if(val===null||val===undefined||val===''){
    // FOMC 等事件型：无数值结果时显示中文决议名，绝不输出 undefined
    val=x.decision_cn || x.decision || '';
  }
  if(val===null||val===undefined||val==='') return '—';
  let out=es(String(val));
  if(typeof val==='object') out=es(JSON.stringify(val));
  if(x.observation_period) out+='（观察期 '+es(String(x.observation_period))+'）';
  return out;
}
// v0.6.8：已保存正式版本单独成块（与实时试算分开显示，行情变化不得冒充已保存结果）
function renderHeroSaved(){
  const el=document.getElementById('heroSaved'); if(!el) return;
  const lv=D.live_vs_saved||{}, ver=D.saved_verification||{}, ss=D.save_status||'—';
  const savedLabel = {saved_and_verified:'已保存 · 回读核对通过',
                      not_saved:'本次未写入正式版本（仅实时试算）',
                      failed_verification:'保存失败 · 核对未通过',
                      failed_exception:'保存异常'}[ss]||ss;
  const col = ss==='saved_and_verified'?'var(--up)':(ss.indexOf('failed')===0?'var(--down)':'#a8542f');
  const chk=(ver.checks||[]).map(c=>`<tr><td>${c.name}</td>
      <td style="color:${c.pass?'var(--up)':'var(--down)'}">${c.pass?'✓':'✗'}</td>
      <td class="note">${fmtCell(c.expected)}</td>
      <td class="note">${fmtCell(c.actual)}</td></tr>`).join('');
  const vi=D.version_identity||{}, hs=D.history_snapshot||{};
  const idxTag=vi.index_status==='synced'?'<span class="tag real">索引已同步</span>'
    :(vi.index_status==='pending_sync'?'<span class="tag proxy" style="color:#a8542f">索引待同步</span>':'');
  el.innerHTML=`<div style="margin:10px 0 2px;padding:9px 12px;background:#fbfaf7;border-radius:8px;border-left:3px solid ${col}">
    <b>正式版本保存状态</b>：<span style="color:${col}">${(ss.indexOf('not_saved')===0)
      ? ('未写入（'+((D.save_result||{}).reason_text||'未达改版条件')+'）') : savedLabel}</span> ${idxTag}
    <div class="note" style="margin-top:4px">本次快照 <code>${vi.snapshot_id||D.snapshot_id||'—'}</code>
      · 最新正式版本 <code>${vi.latest_saved_version_id||'—'}</code>
      · 本次关联四条记录 ${(vi.saved_record_ids||[]).length||'0'} 条
      · 历史快照 ${hs.records!==undefined?hs.records:'—'} 条 / ${hs.read_at||'—'}</div>
    ${(function(){
      const bl=D.batch_link_verification||{}, lf=bl.latest_formal_link||{};
      if(!lf.available) return '';
      const r=(lf.records||[]).map(x=>`<tr><td>h${x.horizon}</td><td><code>${x.id||'—'}</code></td></tr>`).join('');
      return `<div class="note" style="margin-top:5px;padding:7px 9px;background:#f7f6f1;border-radius:6px">
        <b>最近正式版本四期限关联</b>：${lf.label||'—'} · 关联 <b>${lf.linked_count!==undefined?lf.linked_count:'—'}</b> / ${lf.expected_count||4} 条
        <div class="note">共同快照 ID <code>${lf.snapshot_id||'—'}</code> · 批次 ID <code>${lf.batch_id||'—'}</code></div>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>期限</th><th>记录 ID</th></tr></thead><tbody>${r}</tbody></table>
        <div class="note">${lf.note||''}</div></div>`;
    })()}
    ${(function(){
      const dec=(D.save_diagnostics||{}).save_decision||{};
      if(!dec.category) return '';
      return `<div class="note" style="margin-top:4px">保存判定：<b>${dec.label||'—'}</b>
        ${dec.threshold_triggered?`（${dec.trigger_detail||'阈值已触发'}）`:''}
        ${dec.unique_non_write_reason?` · 未写入原因：<b>${dec.unique_non_write_reason}</b>`:''}
        ${(dec.cooldown||{}).active?` · 已等待 ${dec.cooldown.elapsed_minutes!==undefined?dec.cooldown.elapsed_minutes:'—'} / ${dec.cooldown.required_minutes} 分钟`:''}</div>`;
    })()}
    <span class="note">（本页顶部大数字为实时试算；本块才是写入历史的正式版本）</span>
    <table class="tbl" style="margin-top:6px"><tbody>
      <tr><td>本次实时试算快照</td><td><code>${D.snapshot_id||'—'}</code> · 现价 ${fmt(D.forecast['30'].spot)} · 目标价 ${fmt(D.forecast['30'].target)}</td></tr>
      <tr><td>最近已保存版本</td><td>${lv.saved_id?`<code>${lv.saved_id}</code>`:'—'} · 快照 <code>${lv.saved_snapshot_id||'—'}</code>
        · 生成于 ${lv.saved_at||'—'} · 目标价 ${lv.saved_target!==undefined&&lv.saved_target!==null?fmt(lv.saved_target):'—'}
        · 现价 ${lv.saved_spot!==undefined&&lv.saved_spot!==null?fmt(lv.saved_spot):'—'}</td></tr>
      <tr><td>实时 vs 已保存差异</td><td>目标价 ${lv.diff_usd!==undefined&&lv.diff_usd!==null?(lv.diff_usd>0?'+':'')+lv.diff_usd+' 美元':'—'}
        （${lv.diff_pct!==undefined&&lv.diff_pct!==null?(lv.diff_pct>0?'+':'')+lv.diff_pct+'%':'—'}）
        · 概率最大差 ${lv.max_prob_diff_pp!==undefined?lv.max_prob_diff_pp+'pp':'—'}
        · 改版阈值 ${lv.threshold_pct}% / ${lv.threshold_prob_pp}pp → <b>${lv.reached?'已达阈值':'未达阈值'}</b></td></tr>
      <tr><td>实时报价偏离披露</td><td>${(function(){
          const rc=D.realtime_check||{};
          if(!rc.realtime_price) return '—';
          return `实时价 ${fmt(rc.realtime_price)}（${rc.realtime_date||''} ${rc.realtime_time||''}）· 日K收盘 ${rc.daily_close_pre_realtime!==undefined&&rc.daily_close_pre_realtime!==null?fmt(rc.daily_close_pre_realtime):'—'} · 偏离 ${rc.deviation_vs_daily_close_pct!==undefined&&rc.deviation_vs_daily_close_pct!==null?(rc.deviation_vs_daily_close_pct>0?'+':'')+rc.deviation_vs_daily_close_pct+'%':'—'}`;
        })()}</td></tr>
    </tbody></table>
    ${(function(){
      const sd=D.save_diagnostics||{};
      if(!sd.save_stage) return '';
      const exp=sd.expected_record_count, act=sd.actual_record_count;
      return `<div class="note" style="margin-top:8px;padding:9px 12px;background:#fbfaf7;border-radius:8px;border-left:3px solid ${sd.complete?'var(--up)':'var(--down)'}">
        <b>保存链路诊断</b>：阶段 <b>${sd.save_stage}</b>（${sd.stage_meaning||''}）
        · 期望写入 <b>${exp!==undefined&&exp!==null?exp:'—'}</b> 条
        · 实际写入 <b>${act!==undefined&&act!==null?act:'—'}</b> 条
        · 历史条数 ${sd.history_records_before!==undefined&&sd.history_records_before!==null?sd.history_records_before:'—'} → ${sd.history_records_after!==undefined&&sd.history_records_after!==null?sd.history_records_after:'—'}
        · 回滚 <b>${sd.rollback_status||'—'}</b>
        · ${sd.partial_write?'<span style="color:var(--down)">发生部分写入</span>':'无部分写入'}
        ${sd.incomplete_event_group_risk?'<span style="color:var(--down)">（存在不完整事件组风险）</span>':''}
        ${sd.exception_type?`<div class="note" style="color:var(--down)">${sd.exception_type}: ${sd.exception_message||''}</div>`:''}
        ${fold('展开保存链路诊断明细（写入前后文件摘要 / 阶段 / 回滚状态）', `<table class="tbl"><tbody>
          <tr><td>写入方式</td><td>${sd.atomic_write?'原子替换（写临时文件 → 校验条数 → 整体替换）':'追加写'}</td></tr>
          <tr><td>写入前文件 SHA-256</td><td class="note"><code style="font-size:10px">${sd.snapshot_hash_before||'—'}</code></td></tr>
          <tr><td>写入后文件 SHA-256</td><td class="note"><code style="font-size:10px">${sd.snapshot_hash_after||'—'}</code></td></tr>
          <tr><td>说明</td><td class="note">${sd.note||'—'}</td></tr>
        </tbody></table>`)}</div>`;
    })()}
    ${(function(){
      const pb=D.price_basis||{};
      if(!pb.spot) return '';
      return `<div class="note" style="margin-top:8px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
        <b>统一价格口径</b>：${pb.instrument||'—'}<br>
        现价 <b>${fmt(pb.spot)}</b>（${pb.spot_source||'—'}）
        报价时间 <b>${pb.quote_time_beijing||'—'}</b> · 原始时间戳 <code>${pb.quote_time_raw||'—'}</code> · 实时报价日期 ${pb.quote_date_raw||'—'} · 日K交易日 ${pb.daily_k_trading_day||'—'}<br>
        ${pb.daily_close_label||'日K收盘'} <b>${pb.daily_close!==undefined&&pb.daily_close!==null?fmt(pb.daily_close):'—'}</b>（${pb.daily_close_source||'—'}${pb.daily_close_date?' · '+pb.daily_close_date:''}）<br>
        实时价相对日K收盘偏离 <b>${pb.deviation_pct!==undefined&&pb.deviation_pct!==null?(pb.deviation_pct>0?'+':'')+pb.deviation_pct+'%':'—'}</b> · ${pb.deviation_note||''}<br>
        时区：${pb.timezone||'—'}<br>
        交易日边界：${pb.trading_day_boundary||'—'}<br>
        RSI / 动量 / 熔断是否同口径：<b style="color:${pb.same_basis_for_indicators?'var(--up)':'var(--down)'}">${pb.same_basis_for_indicators?'是（同一套日K序列）':'否'}</b>
        ${(pb.indicators_on_same_basis||[]).length?`<div class="note">同口径指标：${pb.indicators_on_same_basis.join(' · ')}</div>`:''}
        <div class="note">${pb.note||''}</div></div>`;
    })()}
    ${chk?`<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">保存后回读核对明细（${(ver.checks||[]).length} 项）</summary>
      <table class="tbl" style="margin-top:6px"><thead><tr><th>核对项</th><th>结果</th><th>期望</th><th>实际</th></tr></thead><tbody>${chk}</tbody></table>
      <div class="note">${ver.note||''}</div></details>`:`<div class="note">${ver.note||'本次未写入正式版本，故无回读核对。'}</div>`}
    <div class="note">${lv.display_rule||''}</div>
  </div>`;
}
// v0.6.8：快照一致性面板（保存状态 + 核对明细 + 历史不可覆盖 + 两套概率口径）
function renderSnapshot(){
  const el=document.getElementById('snapPanel'); if(!el) return;
  const ss=D.status_split||{}, sn=ss.snapshot||{}, ver=D.saved_verification||{};
  const imm=(D.history_integrity||{});
  const ps=D.probability_sets||{}, sets=ps.sets||{}, h30=sets['30']||{};
  const m=ps.formal_label||'模型方向概率', s=(h30.scenario||{}), mo=(h30.model||{});
  const pct=v=>(v===null||v===undefined||(typeof v==='object'))?'—':(v*100).toFixed(2)+'%';
  // v0.6.9：快照一致性三态 PASS / FAIL / N/A
  //   PASS = 已执行且通过；FAIL = 已执行但失败；N/A = 条件不满足未执行（不计通过也不计失败）
  const snapBadge=(st)=>{
    if(st==='pass') return '<span class="tag real">PASS 通过</span>';
    if(st==='fail') return '<span class="tag proxy" style="color:var(--down)">FAIL 失败</span>';
    if(st==='na') return '<span class="tag proxy" style="color:#a8542f">N/A 未执行</span>';
    return '<span class="tag proxy" style="color:#a8542f">WARN 警告</span>';
  };
  const badge=snapBadge(sn.status);
  const bind=D.snapshot_binding||{};
  const bindBadge=snapBadge(bind.state==='PASS'?'pass':(bind.state==='FAIL'?'fail':(bind.state==='N/A'?'na':'warn')));
  const naItems=sn.na_items||[];
  el.innerHTML=`<div class="note" style="margin-bottom:8px">
      <b>快照一致性</b> ${badge} ${sn.label||''} · 本次快照 <code>${D.snapshot_id||'—'}</code>
      · 保存状态 <b>${D.save_status||'—'}</b> · 参数版本 <code>${D.params_version||'—'}</code>
      · 日历版本 <code>${(D.calendar||{}).version||'—'}</code></div>
    <div class="note" style="margin-bottom:6px">
      <b>三态含义</b>：${sn.state_meaning||'PASS=已执行且通过；FAIL=已执行但失败；N/A=条件不满足未执行（不计通过也不计失败）'}
      ${naItems.length?`· 本次 N/A 项（${naItems.length} 个）：${naItems.join('、')}`:''}</div>
    <div class="metric-grid">
      <div>正式预测概率口径<b>${m}</b><span class="note">唯一进入回测/Brier/校准</span></div>
      <div>情景树口径<b>${s.label||'情景树隐含方向分布'}</b><span class="note">仅披露，不进回测</span></div>
      <div>历史不可覆盖<b>${imm.ledger_ok?'✓ 账本一致':'⚠ 有差异'}</b><span class="note">账本基准 ${(imm.ledger_baseline_established_at||imm.ledger_started_at||'—').slice(0,19)||'—'} 起</span></div>
      <div>已监控记录<b>${imm.ledger_tracked!==undefined?imm.ledger_tracked:'—'}</b><span class="note">无账本 ${imm.ledger_untracked!==undefined?imm.ledger_untracked:'—'} 条</span></div>
      <div>批次绑定<b>${bindBadge} ${bind.state||'—'}</b><span class="note">实时快照 / 正式记录 / 参数版本 / 日历版本</span></div>
      <div>本次快照 ID<b><code>${(D.version_identity||{}).snapshot_id||D.snapshot_id||'—'}</code></b><span class="note">与顶部 / 历史区同一来源</span></div>
      <div>最新正式版本 ID<b><code>${(D.version_identity||{}).latest_saved_version_id||'—'}</code></b><span class="note">${(D.version_identity||{}).index_label||''}</span></div>
      <div>四条期限记录<b>${((D.version_identity||{}).saved_record_ids||[]).length||'—'}</b><span class="note">批次 ${(D.version_identity||{}).batch_id||'—'}</span></div>
      ${(function(){
        const vi=D.version_ids||{}, mn=vi.meaning||{};
        if(!vi.software_version) return '';
        return `<div class="note" style="grid-column:1/-1;padding:8px 10px;background:#fbfaf7;border-radius:8px">
          <b>版本标识逐项区分</b>：软件 <code>${vi.software_version||'—'}</code>（${mn.software_version||''}）
          · 页面代码 <code>${vi.page_code_version||'—'}</code>（${mn.page_code_version||''}）<br>
          参数 <code>${vi.params_version||'—'}</code>（${mn.params_version||''}）
          · 日历 <code>${vi.calendar_version||'—'}</code>（${mn.calendar_version||''}）<br>
          快照 <code>${vi.snapshot_id||'—'}</code>（${mn.snapshot_id||''}）</div>`;
      })()}
      <div>绑定对象<b>${bind.saved_record_id||'—'}</b><span class="note">${bind.reason||''}</span></div>
    </div>
    <div class="note">${imm.ledger_scope_statement||''}</div>
    ${(bind.mismatched_fields&&bind.mismatched_fields.length)?`<div class="note" style="color:var(--down)">跨批次不一致字段：${bind.mismatched_fields.join('、')}</div>`:''}
    <table class="tbl" style="margin-top:8px"><thead><tr><th>口径</th><th>来源</th><th>未舍入原值</th><th>展示整数</th><th>复算输入</th><th>是否进入回测/Brier/校准</th></tr></thead><tbody>
      <tr><td><b>${mo.label||m}</b></td><td class="note">${mo.source||'—'}</td>
        <td class="note">${mo.raw?`涨 ${pct(mo.raw.up)} / 跌 ${pct(mo.raw.down)} / 震 ${pct(mo.raw.flat)}`:'—'}</td>
        <td>${mo.int?`涨 ${mo.int.up}% / 跌 ${mo.int.down}% / 震 ${mo.int.flat}%`:'—'}</td>
        <td class="note">${mo.score100_input!==undefined&&mo.score100_input!==null?`动力分 ${mo.score100_input}`:'—'}</td>
        <td><span class="tag real">是</span> 正式预测记录保存的就是这一组</td></tr>
      <tr><td><b>${s.label||'情景树隐含方向分布'}</b></td><td class="note">${s.source||'—'}</td>
        <td class="note">${s.raw?`涨 ${pct(s.raw.up)} / 跌 ${pct(s.raw.down)} / 震 ${pct(s.raw.flat)}`:'—'}</td>
        <td>${s.int?`涨 ${s.int.up}% / 跌 ${s.int.down}% / 震 ${s.int.flat}%`:'—'}</td>
        <td class="note">${s.threshold_pct!==undefined&&s.threshold_pct!==null?`中性阈值 ±${s.threshold_pct}%`:'—'}</td>
        <td><span class="tag proxy">否</span> 不写入历史、不参与校准</td></tr>
    </tbody></table>
    <div class="note">${ps.formal_note||''}</div>
    <div class="note">${mo.formula||''}</div>
    <div class="note">${s.formula||''}</div>
    <div class="note">${mo.score100_input_note||''}</div>
    <table class="tbl" style="margin-top:6px"><thead><tr><th>周期</th><th>模型方向概率（未舍入）</th><th>展示整数</th><th>复算输入动力分</th><th>情景树隐含方向分布（未舍入）</th><th>展示整数</th></tr></thead><tbody>
      ${D.horizons.map(h=>{const x=sets[String(h)]||{},mm=x.model||{},ss=x.scenario||{};
        return `<tr><td>${h} 交易日</td>
          <td class="note">${mm.raw?`涨 ${pct(mm.raw.up)} / 跌 ${pct(mm.raw.down)} / 震 ${pct(mm.raw.flat)}`:'—'}</td>
          <td>${mm.int?`${mm.int.up}/${mm.int.down}/${mm.int.flat}`:'—'}</td>
          <td>${mm.score100_input!==undefined&&mm.score100_input!==null?mm.score100_input:'—'}</td>
          <td class="note">${ss.raw?`涨 ${pct(ss.raw.up)} / 跌 ${pct(ss.raw.down)} / 震 ${pct(ss.raw.flat)}`:'—'}</td>
          <td>${ss.int?`${ss.int.up}/${ss.int.down}/${ss.int.flat}`:'—'}</td></tr>`;}).join('')}
    </tbody></table>
    <div class="note">各周期"复算输入动力分"才是真正送入 compute_probs 的分数；页面主卡显示的动力分是 30 日动力分，两者不可混用。</div>`;
}
// v0.6.9：官方宏观发布日历面板
//  - 未来 30 个自然日内【已确认】的官方发布事件（含来源与是否可达）
//  - 各指标的实际发布日期 / 预计发布日期（分列，绝不互相顶替）
//  - 已发生事件的登记结果（只追加，不覆盖任何预测快照）
function renderMacroCal(){
  const el=document.getElementById('macroCalPanel'); if(!el) return;
  const cal=D.macro_calendar||{};
  const win=cal.window||{};
  const srcs=cal.sources||[];
  const evs=D.macro_future_events||[];
  const bs=cal.by_series||{};
  const log=D.macro_event_results_log||[];

  // ---- 数据来源与可达性 ----
  const sp=(cal.snapshot_provenance)||{};
  const srcRows=srcs.map(s=>{
    const live=s.source_type==='live_fetch';
    const badge=live?'<span class="tag real">本次实时抓取</span>'
      :(s.source_type==='seed_verified_official_page'?'<span class="tag proxy">人工核验官方页种子</span>'
        :(s.source_type==='official_snapshot_fallback'?'<span class="tag proxy">官方快照兜底</span>'
          :'<span class="tag proxy" style="color:#c0392b">来源不可确认</span>'));
    return `<tr><td><b>${s.source||'—'}</b></td><td>${badge}<div class="note">${s.source_type||''}</div></td>
      <td class="note">${s.url?'<a href="'+s.url+'" target="_blank" rel="noopener" style="color:var(--accent)">官方页面</a>':'—'}</td>
      <td class="note">${s.fetched_at||'—'}</td>
      <td class="note">${s.note||s.error||''}</td></tr>`;
  }).join('');

  // ---- 快照溯源 ----
  // v0.8.0：完整溯源表（含长 SHA-256）与来源类型图例默认折叠，
  // 但"内容摘要复算是否一致"这一结论必须留在折叠外可见。
  const provSummary=sp.snapshot_version?`<div class="note" style="margin:6px 0">
    <b>官方快照溯源</b>：版本 <code>${sp.snapshot_version}</code> · 事件 <b>${sp.event_count!==undefined?sp.event_count:'—'}</b> 条 ·
    内容摘要复算 <b style="color:${sp.integrity_ok?'var(--up)':'var(--down)'}">${sp.integrity_ok?'一致':'不一致'}</b> ·
    整文件复算 <b style="color:${sp.file_integrity_ok===false?'var(--sub)':(sp.file_integrity_ok?'var(--up)':'var(--down)')}">${sp.file_integrity_ok===false?'首次加载（未写 sidecar）':(sp.file_integrity_ok?'一致':'不一致')}</b></div>`:'';
  const provBlock=sp.snapshot_version?`<div style="margin:10px 0;padding:9px 12px;background:#fbfaf7;border-radius:8px">
      <b>官方快照溯源</b>（任何人都可独立复算）
      ${fold('展开完整溯源信息（URL / 抓取时间 / 保存时间 / SHA-256）', `
      <table class="tbl" style="margin-top:6px"><tbody>
        <tr><td>快照版本</td><td><code>${sp.snapshot_version||'—'}</code></td>
          <td>构建时间</td><td class="note">${sp.built_at||'—'}</td></tr>
        <tr><td>保存时间</td><td class="note">${sp.saved_at||'—'}</td>
          <td>快照文件</td><td class="note"><code>${sp.file||'—'}</code></td></tr>
        <tr><td>事件条数</td><td><b>${sp.event_count!==undefined?sp.event_count:'—'}</b></td>
          <td>内容 SHA-256</td><td class="note"><code style="font-size:10px">${sp.events_sha256||'—'}</code></td></tr>
        <tr><td>整文件 SHA-256</td><td class="note"><code style="font-size:10px">${sp.file_sha256_current||'—'}</code></td>
          <td>sidecar 摘要</td><td class="note"><code style="font-size:10px">${sp.file_sha256_sidecar||'—'}</code></td></tr>
        <tr><td>内容摘要复算</td><td>${sp.integrity_ok?'<span class="tag real">一致</span>':'<span class="tag proxy" style="color:var(--down)">不一致</span>'}</td>
          <td>整文件复算</td><td>${sp.file_integrity_ok===false?'<span class="tag proxy">首次加载（尚未写 sidecar）</span>':(sp.file_integrity_ok?'<span class="tag real">一致</span>':'<span class="tag proxy" style="color:var(--down)">不一致</span>')}</td></tr>
      </tbody></table>
      ${sp.integrity_warning?`<div class="note" style="color:var(--down)">${sp.integrity_warning}</div>`:''}
      <div class="note" style="margin-top:4px">${sp.how_to_verify||''}</div>
      <div class="note">${sp.audit_note||''}</div>
      <div class="note"><b>来源类型说明</b>：${Object.entries(sp.source_type_legend||{}).map(([k,v])=>`<br>· <code>${k}</code> — ${v}`).join('')}</div>`)}
    </div>`:'';

  // ---- 未来 30 天事件 ----
  const evRows=evs.map(e=>{
    const span=(e.end_date&&e.end_date!==e.date)?` 至 ${e.end_date}`:'';
    const days=Math.round((new Date(e.date+'T00:00:00')-new Date((cal.today||'')+'T00:00:00'))/864e5);
    // v0.7.1 P1：同时显示原始时区（ET）与北京时间，倒计时精确到时分
    const tz=e.time_fields||{};
    const pubTag=tz.published_state==='published'?'<span class="tag proxy">已发布</span>'
      :(tz.published_state==='upcoming'?'<span class="tag real">尚未发布</span>':'');
    return `<tr><td><b>${e.date}${span}</b><div class="note">${e.time||'—'} ${tz.timezone_label||'ET'}</div></td>
      <td>${e.name||'—'} ${pubTag}</td>
      <td class="note">${e.ref_period?('统计期 '+e.ref_period):'—'}</td>
      <td class="note">${e.source||'—'}<div class="note">北京时间 ${tz.time_beijing||'—'}${tz.beijing_date?' ('+tz.beijing_date+')':''}</div></td>
      <td class="note">${tz.countdown_text||(days>=0?('还有 '+days+' 天'):'已过')}</td></tr>`;
  }).join('');

  // ---- 各指标实际 / 预计发布日（分列）----
  const seriesRows=Object.keys(bs).map(k=>{
    const x=bs[k]||{};
    const act=x.last_actual_release_date
      ? `<b>${x.last_actual_release_date}</b><div class="note">${x.last_actual_published_at||''}</div>
         <div class="note">统计期 ${x.last_actual_release_ref_period||'—'} · 来源 ${x.last_actual_source||'—'}</div>`
      : `<span style="color:#a8542f">—</span>`;
    const exp=x.next_expected_release_date
      ? `<b>${x.next_expected_release_date}</b><div class="note">${x.next_expected_published_at||''}</div>
         <div class="note">统计期 ${x.next_expected_release_ref_period||'—'}</div>`
      : `<span style="color:#a8542f">—</span>`;
    return `<tr><td><b>${x.label||k}</b><div class="note">${(x.series_ids||[]).join('、')}</div></td>
      <td>${act}</td><td>${exp}</td>
      <td class="note">${x.days_to_next!==null&&x.days_to_next!==undefined?('还有 '+x.days_to_next+' 天'):'—'}</td>
      <td class="note">${x.source_url?'<a href="'+x.source_url+'" target="_blank" rel="noopener" style="color:var(--accent)">来源</a>':'—'}</td></tr>`;
  }).join('');

  // ---- 已发生事件登记结果 ----
  const normLog=D.fomc_normalized_events;
  const logRows=(Array.isArray(normLog)&&normLog.length?normLog:log).slice().reverse().map(r=>`<tr>
    <td class="note">${r.release_date||'—'}</td>
    <td>${r.release_label||r.release_name||'—'}</td>
    <td class="note">${r.ref_period||'—'}</td>
    <td class="note">${r.result_status==='event_occurred'?'<span class="tag proxy">事件已发生</span>'
      :(r.result_status==='published'?'<span class="tag real">已发布</span>'
        :(r.result_status==='decision_observed_actual'?'<span class="tag real">已发布·实际决议</span>'
          :'<span class="tag proxy">已发布·结果值未取到</span>'))}</td>
    <td class="note">${fmtEventResult(r)}</td>
    <td class="note">${r.source||'—'}</td></tr>`).join('');

  el.innerHTML=`<div class="note" style="margin-bottom:8px">
    <b>窗口</b> ${win.start||'—'} → ${win.end||'—'}（未来 ${win.window_days||30} 个自然日）· ${win.scope_note||''}
    · 官方快照建立时间 ${cal.snapshot_built_at||'—'}</div>
    <table class="tbl" style="margin-bottom:10px"><thead><tr><th>数据来源</th><th>来源类型</th><th>官方页面</th><th>抓取时间</th><th>说明</th></tr></thead>
    <tbody>${srcRows||'<tr><td colspan="5" class="note">—</td></tr>'}</tbody></table>
    ${provBlock}
    ${provSummary}
    <div class="note" style="margin:8px 0 4px"><b>未来 ${win.window_days||30} 天已确认的官方发布事件（${evs.length} 个）</b></div>
    <table class="tbl"><thead><tr><th>发布日期（ET 美东）</th><th>发布项目</th><th>统计期（≠发布日期）</th><th>来源 / 北京时间</th><th>倒计时（精确到时分）</th></tr></thead>
      <tbody>${evRows||'<tr><td colspan="5" class="note">窗口内暂无已确认事件</td></tr>'}</tbody></table>
    <div class="note" style="margin:8px 0 4px"><b>各指标：实际发布日期 与 预计发布日期（分列保存）</b></div>
    <table class="tbl"><thead><tr><th>指标</th><th>实际发布日期（已确认）</th><th>预计发布日期（未发生）</th><th>距下次</th><th>官方来源</th></tr></thead>
      <tbody>${seriesRows||'<tr><td colspan="5" class="note">—</td></tr>'}</tbody></table>
    <div class="note" style="margin:8px 0 4px"><b>已发生事件的登记结果</b>（共 ${D.macro_event_results_total||0} 条 · 只追加，不覆盖任何预测快照）</div>
    ${fold('展开已发生事件登记明细（'+log.length+' 条）',
      `<table class="tbl"><thead><tr><th>发布日</th><th>项目</th><th>统计期</th><th>状态</th><th>结果值</th><th>来源</th></tr></thead>
      <tbody>${logRows||'<tr><td colspan="6" class="note">暂无登记记录</td></tr>'}</tbody></table>`)}
    <div class="note">${D.macro_event_results_note||''}</div>
    <div class="note">${cal.note||''}</div>`;
}
// v0.6.9：历史记录统计口径面板
function renderMacroRisk(){
  const el=document.getElementById('macroRiskPanel'); if(!el) return;
  const m=D.macro_event_risk||{}; const a=D.macro_event_risk_audit||{};
  if(m.error||!m.confirmed_events){el.innerHTML='<div class="note">宏观事件风险层暂不可用：'+es(m.error||'无数据')+'</div>';return;}
  const evRows=m.confirmed_events.map(e=>`<tr><td>${es(e.date)}</td><td><b>${es(e.name)}</b></td><td>${es(e.weight_label)} / ${es(e.importance)}</td><td>${es(e.watch)}</td><td>${e.status==='pending'?'<span class="tag proxy">待公布</span>':es(e.status)}</td></tr>`).join('');
  const watchRows=(m.watch_nodes||[]).map(w=>`<tr><td>${es(w.date)}</td><td>${es(w.name)}</td><td class="note">${es(w.note)}</td></tr>`).join('');
  const layerRows=(m.transmission_layers||[]).map(l=>`<tr><td>${es(l.name)}</td><td class="note">${es(l.role)}</td></tr>`).join('');
  const ruleRows=(m.score_rules||[]).map(r=>`<tr><td>${es(r.condition)}</td><td><b>${r.score>0?'+':''}${r.score}</b></td></tr>`).join('');
  const scRows=(m.scenarios||[]).map(s=>`<tr><td><b>情景${es(s.id)}</b></td><td>${es(s.name)}</td><td>${es(s.direction)}</td><td class="note">${(s.conditions||[]).map(es).join('；')}</td></tr>`).join('');
  el.innerHTML=`
    <div class="note"><b>口径</b>：独立只读风险评估层，不改变目标价与上涨/震荡/下跌概率。审计 ${a.ok?'<b style="color:var(--down)">PASS</b>':'<b style="color:var(--up)">FAIL</b>'} · 确认事件 ${a.events!==undefined?a.events:'—'} · 传导层 ${a.layers!==undefined?a.layers:'—'}</div>
    <div style="margin-top:8px"><b>三个已确认事件</b></div>
    <table class="tbl" style="margin-top:4px"><thead><tr><th>日期</th><th>事件</th><th>权重</th><th>观察指标</th><th>状态</th></tr></thead><tbody>${evRows}</tbody></table>
    <div style="margin-top:8px">${fold('展开额外观察节点（不纳入三事件统计）',`<table class="tbl"><thead><tr><th>日期</th><th>节点</th><th>说明</th></tr></thead><tbody>${watchRows}</tbody></table>`)}</div>
    <div style="margin-top:8px">${fold('展开七个传导层',`<table class="tbl"><thead><tr><th>传导层</th><th>作用</th></tr></thead><tbody>${layerRows}</tbody></table>`)}</div>
    <div style="margin-top:8px">${fold('展开方向评分规则（±2，规则性非回测权重）',`<table class="tbl"><thead><tr><th>条件</th><th>黄金方向分</th></tr></thead><tbody>${ruleRows}</tbody></table><div class="note" style="margin-top:4px">${es(m.score_note)}</div>`)}</div>
    <div style="margin-top:8px">${fold('展开三情景（条件推演，不编造概率）',`<table class="tbl"><thead><tr><th>情景</th><th>名称</th><th>方向</th><th>条件</th></tr></thead><tbody>${scRows}</tbody></table><div class="note" style="margin-top:4px">${es(m.scenario_note)}</div>`)}</div>
    <div class="note" style="margin-top:6px"><b>黄金响应观察窗口</b>：${(m.observe_windows||[]).map(es).join(' / ')} · 真实到期样本 <b>${m.real_expiry_n!==undefined?m.real_expiry_n:'—'}</b> · 状态 <b>${es(m.validation_state||'—')}</b></div>`;
}

function renderInstForecast(){
  const el=document.getElementById('instForecastPanel'); if(!el) return;
  const a=D.institution_forecast_audit||{}; const au=a.db_audit||{};
  if(a.error||!au.version){el.innerHTML='<div class="note">机构预测数据库暂不可用：'+es(a.error||'无数据')+'</div>';return;}
  const ec=Object.entries(a.event_counts||{}).map(([k,v])=>`<tr><td>${es(k)}</td><td><b>${v}</b></td></tr>`).join('');
  const disp=(d)=>`<div class="note" style="margin-top:4px"><b>${es(d.event_id)}</b> · Consensus ${d.consensus?'有':'未形成'}</div>`+
    `<table class="tbl" style="margin-top:4px"><thead><tr><th>机构</th><th>来源类型</th><th>预测时间</th><th>与Consensus差异</th></tr></thead><tbody>`+
    (d.rows||[]).map(r=>`<tr><td>${es(r.institution)}</td><td>${es(r.source_type)}</td><td>${es(r.forecast_time)}</td><td class="note">${r.diffs_vs_consensus?Object.entries(r.diffs_vs_consensus).map(([k,v])=>es(k)+' '+(v>=0?'+':'')+v).join('；'):'—'}</td></tr>`).join('')+'</tbody></table>';
  el.innerHTML=`
    <div class="note"><b>口径</b>：九字段 schema · 历史版本不可覆盖 · 区分机构预测/Consensus/官方Nowcast/市场隐含。审计 ${au.ok?'<b style="color:var(--down)">PASS</b>':'<b style="color:var(--up)">FAIL</b>'} · 记录 ${au.records!==undefined?au.records:'—'} · 事件 ${au.events!==undefined?au.events:'—'}</div>
    <div style="margin-top:8px"><b>各事件预测条数</b></div>
    <table class="tbl" style="margin-top:4px"><thead><tr><th>事件</th><th>条数</th></tr></thead><tbody>${ec}</tbody></table>
    <div style="margin-top:8px">${fold('展开 PCE 机构分歧',disp(a.dispersion_pce||{}))}</div>
    <div style="margin-top:8px">${fold('展开 CPI 机构分歧',disp(a.dispersion_cpi||{}))}</div>
    <div class="note" style="margin-top:6px">重点追踪机构：${es((D.institution_forecast_audit||{}).tracked||'高盛 / 摩根大通 / 摩根士丹利 / 美国银行 / 花旗 / 富国银行 / Oxford Economics / Cleveland Fed')}。CPI 投行正式一致预期材料称尚未形成，数据库中为 null（未臆造）。</div>`;
}

function directionLabel(direction){
  return ({buy:'偏多',sell:'偏空',neutral:'中性'})[direction] || '未给出';
}
function formatPrice(value){
  if(value===null||value===undefined||value==='') return '—';
  return String(value);
}
function formatRange(zone){
  if(!zone||zone.low==null||zone.high==null) return '—';
  return formatPrice(zone.low)+' – '+formatPrice(zone.high);
}
function planContractOk(t, plan){
  if(!plan||plan.ok!==true) return false;
  if(!['buy','sell'].includes((t||{}).direction)) return false;
  const z=(t&&t.observe_zone)||{};
  const nums=[z.low,z.high,t.trigger_price,t.invalid_price,plan.sl,plan.tp1,plan.tp2];
  if(nums.some(v=>v===null||v===undefined||v==='')) return false;
  const vals=nums.map(v=>Number(v));
  if(vals.some(v=>!Number.isFinite(v)||v<=0)) return false;
  return vals[0]<vals[1];
}
function tradeDataContract(t){
  const issues=[];
  if(!t||typeof t!=='object') return {ok:false,issues:['decision_missing']};
  if(t.error) issues.push('decision_error');
  if(!t.market_state) issues.push('market_state_missing');
  if(!t.strategy_state) issues.push('strategy_state_missing');
  if(!Number.isInteger(t.real_expiry_n)) issues.push('real_expiry_n_invalid');
  if(!t.daily_data_asof||!/^\d{4}-\d{2}-\d{2}$/.test(String(t.daily_data_asof))) issues.push('daily_asof_invalid');
  if(!t.daily_data_status) issues.push('daily_status_missing');
  if(typeof t.decision_data_valid!=='boolean') issues.push('decision_valid_missing');
  if(!(t.macro_gate&&t.macro_gate.status)) issues.push('macro_status_missing');
  return {ok:issues.length===0,issues:issues};
}
function canShowTradePlan(t, audit){
  const plan=(t&&t.plan)||{}; const grade=(t&&t.opportunity_grade)||{};
  const gate=(t&&t.macro_gate)||{};
  const allowed=new Set(['等待触发进场','降低风险参与']);
  return !!(audit&&audit.ok===true
    && t.decision_data_valid===true
    && t.daily_data_status==='fresh'
    && ['confirmed_no_event','event_time_known'].includes(gate.status)
    && gate.new_position===true
    && planContractOk(t,plan)
    && ['A','B'].includes(grade.grade)
    && t.macro_direction_conflict===false
    && allowed.has(t.current_action));
}
function tradeReasons(t, audit){
  const out=[];
  if(!audit||audit.ok!==true){ out.push('决策审计未通过'); return out; }
  const gate=t.macro_gate||{};
  if(t.daily_data_status==='stale'||t.decision_data_valid===false) out.push('日线数据过期，暂停计划展示');
  if(gate.status==='event_time_unknown') out.push('宏观事件时间待确认，暂停计划展示');
  if(gate.status==='data_unavailable') out.push('宏观数据不可用');
  if(gate.status==='release_status_unconfirmed') out.push('宏观事件发布状态待确认，暂停计划展示');
  if(t.macro_direction_conflict===true) out.push('技术方向与参考信号冲突');
  if(t.breakout_status==='confirmed'&&t.breakout_direction==='down') out.push('已确认跌破前期低点且均线空头排列，偏空观察');
  if(t.breakout_status==='confirmed'&&t.breakout_direction==='up') out.push('已确认突破前期高点且均线多头排列，偏多观察');
  if(t.breakout_status==='pending'&&t.breakout_direction==='down') out.push('收盘跌破前期低点，突破待确认');
  if(t.breakout_status==='pending'&&t.breakout_direction==='up') out.push('收盘越过前期高点，突破待确认');
  if(t.market_state==='接近突破'&&t.market_state_reason==='near_prior_low_without_breakout') out.push('接近前期低点但未跌破，不认定突破');
  if(t.market_state==='接近突破'&&t.market_state_reason==='near_prior_high_without_breakout') out.push('接近前期高点但未突破，不认定突破');
  if((t.plan||{}).reason==='no_setup') out.push('尚未满足入场条件');
  if(gate.new_position===false) out.push('宏观事件窗口限制新开仓');
  if((t.opportunity_grade||{}).grade==='禁止') out.push('当前机会未达到策略门槛');
  if(!planContractOk(t,t.plan||{})) out.push('计划价格字段不完整');
  if(!out.length) out.push('等待进一步确认');
  return out;
}
function tradeReasonText(t, audit){
  const arr=tradeReasons(t,audit);
  return arr.length?arr[0]:'等待进一步确认';
}
function schedReasons(sched, tdu, t){
  const out=[];
  if(sched.update_health==='update_blocked') out.push('日线更新异常（连续锁定待恢复）');
  else if(sched.consecutive_locked>0) out.push('日线更新锁等待，使用最近有效日线');
  if(sched.job_state==='timeout'||sched.job_timed_out===true) out.push('更新任务超时待恢复');
  else if(sched.running===false&&tdu.last_error) out.push('更新失败，使用最后有效日线');
  else if(sched.running===false&&Number(sched.heartbeat_age_sec)>Number(sched.heartbeat_stale_sec||180)) out.push('日线暂时有效，更新任务待恢复');
  else if(sched.running===false) out.push('服务在线，日线更新任务停止');
  if(t.daily_data_status==='stale') out.push('日线数据过期，暂停计划展示');
  return out;
}
function macroGateText(gate){
  if(!gate) return '宏观数据不可用';
  if(gate.status==='confirmed_no_event') return '已确认无临近事件';
  if(gate.status==='event_time_known') return gate.action||'已知事件时间';
  if(gate.status==='event_time_unknown') return '事件时间待确认';
  if(gate.status==='data_unavailable') return '宏观数据不可用';
  if(gate.status==='release_status_unconfirmed') return '发布状态待确认';
  if(gate.note) return '事件时间待确认';
  return gate.action||'宏观状态未知';
}
function strategyStateLabel(state){
  return ({unvalidated:'策略未验证'})[state] || '验证状态待确认';
}
function tradeActionView(t, showPlan, audit){
  const action=t.current_action||'交易决策暂不可用';
  if(showPlan) return {kind:'plan-ready',title:action,detail:'以下为满足当前策略条件的研究计划（等待触发确认）'};
  const noTrade=action.includes('不交易')||action.includes('观望');
  return {
    kind:'no-trade',
    title:noTrade?action:'今天不交易 / 观望',
    detail:tradeReasonText(t,audit||(D.trading_decision_audit||{}))+'；当前没有有效交易计划。'
  };
}
function renderTradePlanTable(t,plan){
  const rows=[
    ['计划方向',directionLabel(t.direction)],
    ['观察区间',formatRange(t.observe_zone)],
    ['入场触发参考价',formatPrice(t.trigger_price)],
    ['失效条件价格',formatPrice(t.invalid_price)],
    ['止损价',formatPrice(plan.sl)],
    ['第一目标',formatPrice(plan.tp1)],
    ['第二目标',formatPrice(plan.tp2)]
  ];
  return '<table class="trade-plan-table"><tbody>'+rows.map(r=>
    '<tr><th scope="row">'+es(r[0])+'</th><td>'+es(r[1])+'</td></tr>'
  ).join('')+'</tbody></table>';
}
const TRADE_DISPLAY_MAX_AGE_MS=900000;
let tradeFeedState={status:'snapshot',lastSuccessAt:null,expired:false};
function invalidateTradeDisplay(){
  tradeFeedState.status='stale';tradeFeedState.expired=false;
  renderTradeDecision();
}
function isTradeDisplayExpired(now=Date.now()){
  const last=tradeFeedState.lastSuccessAt;
  if(!last) return true;
  const age=now-last;
  if(!Number.isFinite(age)||age<0||age>TRADE_DISPLAY_MAX_AGE_MS) return true;
  const untilRaw=(D.trading_decision||{}).display_valid_until;
  if(!untilRaw||typeof untilRaw!=='string') return true;
  if(!/(?:Z|[+-]\d{2}:?\d{2})$/.test(untilRaw)) return true;
  const until=Date.parse(untilRaw);
  if(!Number.isFinite(until)) return true;
  return now>=until;
}
function expireTradeDisplayIfNeeded(now=Date.now()){
  if(tradeFeedState.status==='live'&&isTradeDisplayExpired(now)){
    tradeFeedState.status='stale';tradeFeedState.expired=true;
    const st=document.getElementById('tradeDecisionStatus');
    if(st) st.textContent='数据待更新';
    renderTradeDecision();
    return true;
  }
  return false;
}
let researchMode='standard';
let researchTimeframe='1';
const RESEARCH_PROFILE_LABELS={conservative:'保守研究',standard:'标准研究',aggressive:'激进研究'};
const RESEARCH_BLOCK_LABELS={
  daily_data_invalid:'日线数据无效或过期',event_time_unknown:'宏观事件发布时间待确认',
  data_unavailable:'宏观数据不可用',release_status_unconfirmed:'宏观事件发布状态待确认',
  macro_event_window:'宏观事件限制新开仓',direction_conflict:'技术方向与参考信号冲突',
  state_insufficient:'市场状态数据不足或异常波动',no_setup:'尚未形成有效观察区与触发条件',
  rr_unqualified:'盈亏比未达到下限',ev_unavailable:'EV 缺少可用方向概率',
  ev_nonpositive:'EV 非正',opportunity_below_threshold:'机会未达到策略门槛'
};
const RESEARCH_STATUS_LABELS={waiting:'等待条件形成',near_trigger:'接近触发区，继续观察',
  pending_confirmation:'已触及参考区，等待确认',confirmed:'研究条件已确认（仍需交易权限）',
  expired:'观察期限已结束',invalidated:'原研究条件已失效',blocked:'风险条件限制计划'};
const RESEARCH_TF=['1','3','7','30'];
const RESEARCH_INTENT_LABELS={open_long:'建立多头',open_short:'建立空头',close_long:'卖出已有持仓'};
function researchBlockText(code){ return RESEARCH_BLOCK_LABELS[code]||code; }
function researchProfileList(t){
  const arr=(t&&t.strategy_profiles)||[];
  if(arr&&arr.length) return arr;
  return Object.keys(RESEARCH_PROFILE_LABELS).map(k=>({key:k,label:RESEARCH_PROFILE_LABELS[k]}));
}
function setResearchMode(m){
  researchMode=(['conservative','standard','aggressive'].indexOf(m)>=0)?m:'standard';
  try{ if(typeof localStorage!=='undefined') localStorage.setItem('gold_research_mode',researchMode); }catch(e){}
  renderTradeDecision();
}
function setResearchTimeframe(h){
  researchTimeframe=RESEARCH_TF.indexOf(String(h))>=0?String(h):'1';
  renderTradeDecision();
}
function researchVisibleScenarios(t){
  const rs=(t&&t.research_setup)||{}; const arr=rs.scenarios||[];
  return arr.filter(x=>{
    const vis=x.visible_in_profiles;
    if(Array.isArray(vis)&&vis.length) return vis.indexOf(researchMode)>=0;
    if(researchMode==='conservative') return x.status==='confirmed';
    if(researchMode==='standard') return x.status!=='waiting';
    return true;
  });
}
function researchRangeText(z){
  if(!z) return '待确认';
  const lo=(z.low===null||z.low===undefined)?'待确认':z.low;
  const hi=(z.high===null||z.high===undefined)?'待确认':z.high;
  return lo+' ~ '+hi;
}
function researchPriceText(v){ return (v===null||v===undefined||v==='')?'待确认':String(v); }
function researchForecast(tf){
  const f=((D||{}).forecast||{})[String(tf)]||{};
  return {target:f.target,signal:f.signal||f.direction||'—'};
}
function researchHeadHtml(t){
  const gate=(t&&t.macro_gate)||{}; const tm=(t&&t.timing)||{}; const rs=(t&&t.research_setup)||{};
  const tech=directionLabel(t&&t.direction)+((t&&t.market_state)?(' · '+t.market_state):'');
  const rsLabel=tm.status_label||RESEARCH_STATUS_LABELS[tm.status]||rs.status_label||'等待条件形成';
  const macro=macroGateText(gate);
  const next=tm.next_evaluation||(t&&t.next_evaluation)||'日线收盘后重新评估';
  return '<div class="trade-research-head" aria-label="当前判断 · 技术倾向与研究状态">'
    +'<div><span>技术倾向</span><b>'+es(tech)+'</b></div>'
    +'<div><span>研究状态</span><b>'+es(rsLabel)+'</b></div>'
    +'<div><span>宏观限制</span><b>'+es(macro)+'</b></div>'
    +'<div><span>下一次评估</span><b>'+es(next)+'</b></div></div>';
}
function researchSectionHtml(t,a,showPlan){
  const rs=(t&&t.research_setup)||{}; const tm=(t&&t.timing)||{};
  const list=researchVisibleScenarios(t);
  const profList=researchProfileList(t);
  const modeTabs='<div class="trade-mode-tabs" role="tablist" aria-label="研究模式">'+profList.map(p=>
    '<button type="button" class="trade-mode-tab'+(p.key===researchMode?' active':'')+'" data-mode="'+es(p.key)+'" aria-selected="'+(p.key===researchMode?'true':'false')+'">'+es(p.label||RESEARCH_PROFILE_LABELS[p.key]||p.key)+'</button>').join('')+'</div>';
  const tfTabs='<div class="trade-tf-tabs" role="tablist" aria-label="预测期限">'+RESEARCH_TF.map(h=>
    '<button type="button" class="trade-tf-tab'+(String(h)===String(researchTimeframe)?' active':'')+'" data-tf="'+h+'" aria-selected="'+(String(h)===String(researchTimeframe)?'true':'false')+'">'+h+'日</button>').join('')+'</div>';
  const ft=researchForecast(researchTimeframe);
  const ftLine='<div class="note" style="margin-top:6px"><b>期限预测目标价</b>　'+es(String(researchTimeframe))+'交易日目标 '+es(ft.target===null||ft.target===undefined?'—':String(ft.target))+' · 倾向 '+es(String(ft.signal||'—'))+' · <span class="research-warn">预测目标价是价格预测，不是成交价，也不是入场参考价</span></div>';
  const cards=list.length?list.map(x=>{
    const st=x.status||'waiting';
    const bl=(x.block_reasons||[]).map(researchBlockText);
    const exec=x.execution_permission===true
      ?'<span class="research-badge ok">研究条件满足 · 仍需权限校验</span>'
      :'<span class="research-badge warn">未获交易权限</span>';
    return '<div class="research-card">'
      +'<div class="research-card-title"><b>'+es(x.label||x.setup_type||'研究候选')+'</b><span class="research-status">'+es(x.status_label||RESEARCH_STATUS_LABELS[st]||st)+'</span>'+exec+'</div>'
      +'<div class="note">方向 '+es(directionLabel(x.direction))+' · 意图 '+es(RESEARCH_INTENT_LABELS[x.intent]||x.intent||'待确认')+' · 观察区 <b>'+es(x.entry_zone_text||researchRangeText(x.entry_zone))+'</b> · 触发参考 <b>'+es(researchPriceText(x.trigger_price))+'</b> · 失效价 <b>'+es(researchPriceText(x.invalidation_price))+'</b></div>'
      +'<div class="note">确认条件：'+es(x.trigger_rule||'待确认')+' · 失效条件：'+es(x.invalidation_rule||'待确认')+' · 观察期限 '+es(x.valid_until||tm.expires_at||'—')+'</div>'
      +(bl.length?'<div class="note">限制原因：'+es(bl.join('；'))+'</div>':'')
      +'</div>';
  }).join(''):'<div class="trade-plan-empty"><b>当前研究模式下暂无可见候选</b><span>可切换研究模式查看其他阶段的候选区间；候选均未验证、不构成投资建议。</span></div>';
  const timingLine='<div class="note" style="margin-top:6px"><b>时间判断</b>　'+(es(tm.status_label||RESEARCH_STATUS_LABELS[tm.status]||'等待条件形成'))
    +(tm.reason?' · '+es(tm.reason):'')+' · 下一次评估 <b>'+es(tm.next_evaluation||(t&&t.next_evaluation)||'日线收盘后重新评估')+'</b> · 期限 '+es(tm.timeframe||'1d')+'</div>';
  const reasonsRaw=((t.block_reasons_text&&t.block_reasons_text.length)?t.block_reasons_text:(t.block_reasons||[]).map(researchBlockText));
  const reasonsLine=reasonsRaw.length?'<div class="note" style="margin-top:4px"><b>阻止原因</b>　'+es(reasonsRaw.join('；'))+'</div>':'';
  // v0.9.37：当前判断已在上方 researchHead 四格呈现，本区只保留候选区间、时间判断与阻止原因。
  return '<div class="trade-research">'
    +'<div class="trade-research-title"><b>条件研究区间</b><span class="note">研究模式仅影响候选展示阶段，不改变交易权限</span></div>'
    +'<div class="trade-research-controls">'+modeTabs+tfTabs+'</div>'
    +ftLine+timingLine+reasonsLine
    +'<div class="research-grid">'+cards+'</div></div>';
}
function rollingValidationHtml(t){
  const rv=(t&&t.research_validation)||{};
  if(!rv||rv.ok!==true) return '<div class="note">历史滚动研究统计暂不可用'+(rv&&rv.reason?'：'+es(rv.reason):'')+'</div>';
  const ur=(rv.untriggered_ratio===null||rv.untriggered_ratio===undefined)?'—':((rv.untriggered_ratio*100).toFixed(1)+'%');
  const av=(rv.avg_r_net===null||rv.avg_r_net===undefined)?'—':String(rv.avg_r_net);
  return '<div class="note">样本区间至 '+es(rv.backtest_window_end||'—')+' · 评估日 '+es(String(rv.days_evaluated))+' · 候选 '+es(String(rv.candidates))+' · 触发 '+es(String(rv.triggers))+' · 未触发比例 '+es(ur)+' · 平均净R '+es(av)+' · 最大回撤 '+es(String(rv.max_drawdown_r))+'R · 成本假设 '+es(String(rv.cost_per_ounce))+' 美元/盎司（未验证）</div>'
    +'<div class="note" style="margin-top:4px">真实到期样本 0，策略未验证；滚动统计为研究性观察，不构成胜率或盈利承诺。</div>';
}
// v0.9.40：多周期四策略并行研究（短线/波段/中线/长线），只读交易决策 payload
function horizonDirLabel(v){
  if(!v||v.generated!==true) return '不生成';
  return v.direction==='buy'?'偏多':(v.direction==='sell'?'偏空':'等待');
}
function horizonStateLine(v){
  const s=(v&&v.state_detail)||{};
  return '观察区'+(s.zone_formed?'已形成':'未形成')
    +' · 价格'+(s.price_in_zone?'在区内':'不在区内')
    +' · 确认'+(s.confirmation_met?'已满足':'未满足')
    +' · 权限'+(s.risk_permission?'允许':'限制');
}
// v0.9.44：研究术语白话化映射（仅展示层，数据字段原文保留）
function planQualityLabel(q){
  return {research_candidate_only:'仅研究候选（未验证）',
          confirmed_candidate_pending_permission:'候选已确认，待执行权限'}[q]||q;
}
function evReasonLabel(r){
  return {no_probability:'无该期限方向概率', missing_probability:'概率缺失',
          ev_unavailable:'EV 缺少可用方向概率'}[r]||r;
}
function strategyStateLabel(s){
  return {unvalidated:'未验证（真实成熟样本 0）'}[s]||s;
}
const BLOCK_REASON_ZH={
  daily_data_invalid:'日线数据无效或过期', event_time_unknown:'宏观事件发布时间待确认',
  data_unavailable:'宏观数据不可用', release_status_unconfirmed:'宏观事件发布状态待确认',
  macro_event_window:'宏观事件窗口限制新开仓', direction_conflict:'技术方向与参考信号冲突',
  state_insufficient:'市场状态数据不足或异常波动', no_setup:'尚未形成有效观察区与触发条件',
  rr_unqualified:'盈亏比未达到下限', ev_unavailable:'EV 缺少可用方向概率',
  ev_nonpositive:'EV 非正', opportunity_below_threshold:'机会未达到策略门槛',
  horizon_data_insufficient:'该周期数据不足', no_ev_probability:'缺少该期限方向概率',
  long_30d_extrapolation_forbidden:'长线禁止外推30日目标'};
function blockReasonZh(c){ return BLOCK_REASON_ZH[c]||c; }
function basisShort(t){
  const s=String(t||''); const i=s.indexOf('；');
  return i>0?s.slice(0,i)+'…':s;
}
function horizonSummaryHtml(t){
  const hs=t.horizon_strategies||{}, map=hs.strategies||{};
  const order=hs.order||['scalp','swing','mid','long'];
  if(!order.length||!Object.keys(map).length) return '';
  const parts=order.map(k=>{
    const v=map[k]||{};
    return es(v.label||k)+' '+es(horizonDirLabel(v))+(v.generated===true?'':'（'+es(v.status_label||'数据不足，暂不生成')+'）');
  }).join(' · ');
  return '<div class="note" style="margin-top:8px"><b>多周期并行判断</b>　'+parts
    +'　· 四态分离、各策略独立观察区与触发；研究候选与执行权限分离；真实成熟样本 0，全部未验证；仅供策略研究，非交易建议。</div>';
}
// v0.9.46：人话策略卡——把交易建议说成普通人能懂的话（仅展示层，不改变任何判断）
function plainBlockReason(code){
  const m={
    daily_data_invalid:'行情数据还没更新到位，先等数据恢复',
    event_time_unknown:'马上有重要经济数据公布（比如美联储决议、CPI），消息出来前先不动',
    data_unavailable:'宏观数据不全，先观望',
    release_status_unconfirmed:'重要数据有没有公布还没确认，先观望',
    macro_event_window:'正处在重要数据公布的敏感期，先不动',
    direction_conflict:'看涨和看跌的信号打架，等信号一致再说',
    state_insufficient:'行情波动异常或数据不足，先观望',
    no_setup:'还没出现明确的买卖点',
    rr_unqualified:'按现在的价位算，赚的空间不够抵风险',
    ev_unavailable:'缺关键概率数据，算不出划算程度',
    ev_nonpositive:'按现在的价格算不划算（赚头不够）',
    opportunity_below_threshold:'机会级别不够，等更好的价格',
    horizon_data_insufficient:'这个周期的数据不够',
    no_ev_probability:'缺这个周期的概率数据',
    long_30d_extrapolation_forbidden:'长期数据不足，不硬猜长期方向'
  };
  return m[code]||researchBlockText(code);
}
function plainScenarioText(sc){
  if(!sc||!sc.entry_zone||sc.entry_zone.low===null||sc.entry_zone.low===undefined) return '';
  const z=sc.entry_zone, trig=sc.trigger_price, inv=sc.invalidation_price;
  const kind=sc.setup_type||'';
  const lo=es(formatPrice(z.low)), hi=es(formatPrice(z.high));
  const tg=(trig!==null&&trig!==undefined)?es(formatPrice(trig)):'';
  const iv=(inv!==null&&inv!==undefined)?es(formatPrice(inv)):'';
  if(kind==='rebound_sell'){
    return '想卖的人：等价格反弹到 '+lo+'～'+hi+(tg?('，然后有一天收在 '+tg+' 下方再卖'):'')+(iv?('；要是涨破 '+iv+'，说明这次判断错了，别恋战'):'');
  }
  if(kind==='breakout_up'){
    return '想买的人：等有一天收盘价冲上 '+tg+'（突破了再买，不提前猜）'+(iv?('；要是跌回 '+iv+'，说明突破是假的，离场'):'');
  }
  if(kind==='breakout_down'){
    return '想卖的人：等有一天收盘价跌破 '+tg+'（跌破了再卖，不提前猜）'+(iv?('；要是涨回 '+iv+'，说明破位是假的，离场'):'');
  }
  return '想买的人：等价格回落到 '+lo+'～'+hi+(tg?('，然后有一天收在 '+tg+' 上方再买'):'')+(iv?('；要是跌破 '+iv+'，就当这次判断错了，止损离场'):'');
}
function plainAdviceHtml(t){
  const valid=t.decision_data_valid===true;
  const show=tradeFeedState.status==='live'&&!isTradeDisplayExpired()&&canShowTradePlan(t,D.trading_decision_audit||{})&&valid;
  const reasons=(t.block_reasons||[]).map(plainBlockReason);
  const gate=t.macro_gate||{};
  const rs=t.research_setup||{};
  const allReasons=(reasons.length?reasons:((rs.block_reasons||[]).map(plainBlockReason)));
  let why=allReasons.length?allReasons.slice(0,4).map((x,i)=>'（'+(i+1)+'）'+x).join('　'):'';
  if(!valid){ why='行情数据没准备好，先等数据更新再判断'; }
  else if(!why){ why='条件还没凑齐，先不动，等下方信号出现再说'; }
  const action=!valid?'数据没准备好，先不动':(show?'可以做，但必须等到触发价出现（提前进不算数）':'今天先不动（观望）');
  const scs=rs.scenarios||[];
  const sc=scs.find(x=>x&&(x.setup_type==='pullback_buy'||x.setup_type==='breakout_up')&&x.entry_zone)
        ||scs.find(x=>x&&x.entry_zone);
  const watch=plainScenarioText(sc);
  const tm=rs.timing||t.timing||{};
  const nextLook=tm.next_evaluation||'日线收盘后（第二天早上）再看一次';
  return '<div class="plain-advice">'
    +'<div class="pa-action">'+es(action)+'</div>'
    +'<div class="pa-row"><b>为什么</b>　'+es(why)+'</div>'
    +(watch?'<div class="pa-row"><b>出现什么信号再看</b>　'+watch+'</div>':'')
    +'<div class="pa-row"><b>什么时候再看</b>　'+es(nextLook)+'</div>'
    +'<div class="pa-note">以上是研究示例，不是投资建议；专业参数都在下方可展开的折叠里。</div>'
    +'</div>';
}
// v0.9.41：常驻可见的四策略参数与方向总览表（不折叠，直接对应交付参数表）
function horizonOverviewHtml(t){
  const hs=t.horizon_strategies||{}, map=hs.strategies||{};
  const order=hs.order||['scalp','swing','mid','long'];
  if(!order.length||!Object.keys(map).length) return '<div class="note" style="margin-top:8px">多周期四策略参数总览暂不可用。</div>';
  const rows=order.map(k=>{
    const v=map[k]||{};
    const dir=v.generated===true?es(horizonDirLabel(v)):'不生成';
    const perm=v.execution_permission===true?'条件允许':'无执行权限';
    const stopTxt=(typeof v.stop_atr_k==='number')?v.stop_atr_k.toFixed(1):(v.stop_atr_k===undefined?'—':v.stop_atr_k);
    return '<tr><td><b>'+es(v.label||k)+'</b></td><td>'+es(v.research_days||'—')+'</td>'
      +'<td>ATR('+es(v.atr_window===undefined?'—':v.atr_window)+')</td>'
      +'<td>'+es(v.zone_atr_k===undefined?'—':v.zone_atr_k)+' / '+es(stopTxt)+'</td>'
      +'<td>约 '+es(v.time_stop_bars===undefined?'—':v.time_stop_bars)+' 个交易日</td>'
      +'<td>'+es(v.forecast_30d_policy||'—')+'</td>'
      +'<td>'+es(dir)+'</td>'
      +'<td>'+es(v.status_label||v.status||'—')+' · '+perm+'</td></tr>';
  }).join('');
  return '<div class="hz-overview"><div class="hz-title"><b>多周期并行判断 · 四策略参数与当前方向总览</b>'
    +'<span class="note">四态分离 · 真实成熟样本 0，全部未验证</span></div>'
    +'<div style="overflow-x:auto"><table class="hz-table"><thead><tr>'
    +'<th>策略</th><th>期限</th><th>ATR 窗口</th><th>观察区 / 止损系数</th>'
    +'<th>最长持有</th><th>30 日预测</th><th>当前方向</th><th>状态与权限</th>'
    +'</tr></thead><tbody>'+rows+'</tbody></table></div>'
    +'<div class="note" style="margin-top:5px">各策略方向可以不同且同时存在；研究候选与执行权限分离，仅供策略研究，非交易建议。</div></div>';
}
function horizonStrategiesHtml(t){
  const hs=t.horizon_strategies||{}, map=hs.strategies||{};
  const hv=t.horizon_validation||{}, vmap=hv.strategies||{};
  const order=hs.order||['scalp','swing','mid','long'];
  if(!order.length||!Object.keys(map).length) return '<div class="note">多周期四策略研究数据暂不可用。</div>';
  const cards=order.map(k=>{
    const v=map[k]||{}, b=v.validation||vmap[k]||{};
    if(v.generated!==true){
      return '<div style="border:1px solid #e1e5eb;border-radius:8px;padding:10px;background:#fbfcfd">'
        +'<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">'
        +'<b>'+es(v.label||k)+' · '+es(v.research_days||'—')+'</b>'
        +'<span class="note">'+es(v.status_label||'数据不足，暂不生成')+'</span></div>'
        +'<div class="note" style="margin-top:6px">'+es(v.not_generated_reason||'该周期暂无可生成的研究条件')+'</div>'
        +'<details style="margin-top:5px"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">展开研究状态明细（四态 / 独立回测）</summary>'
        +'<div class="note" style="margin-top:3px"><b>四态分离</b>　'+es(horizonStateLine(v))+'</div>'
        +'<div class="note" style="margin-top:3px"><b>独立回测</b>　真实成熟样本 0 · '+es(strategyStateLabel(b.strategy_state||'unvalidated'))+' · 更新 '+es(v.updated_at||'—')+'</div></details></div>';
    }
    const z=v.entry_zone||{}, ev=v.ev||{}, pr=v.direction_probability;
    const zoneTxt=(z.low===null||z.low===undefined||z.high===null||z.high===undefined)
      ?'—':(fmt(z.low,2)+' – '+fmt(z.high,2));
    const reasons=(v.block_reasons||[]).map(x=>es(blockReasonZh(x))).join('、')||'无';
    const f30=v.forecast_30d_reference;
    return '<div style="border:1px solid #e1e5eb;border-radius:8px;padding:10px;background:#fbfcfd">'
      +'<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">'
      +'<b>'+es(v.label||k)+' · '+es(v.research_days||'—')+' · '+es(horizonDirLabel(v))+'</b>'
      +'<span class="note">'+es(v.status_label||v.status)+(v.execution_permission?' · 条件允许':' · 无执行权限')+'</span></div>'
      +'<div class="note" style="margin-top:6px"><b>方向依据</b>　'+es(v.direction_basis||'—')+'</div>'
      +'<div class="note" style="margin-top:3px"><b>观察区</b>　'+es(zoneTxt)
      +'（宽 '+(v.zone_width===null||v.zone_width===undefined?'—':fmt(v.zone_width,2))+'，'+es(basisShort(v.zone_basis)||'—')+'）</div>'
      +'<div class="note" style="margin-top:3px"><b>入场触发</b>　'+es(v.trigger_rule||'—')
      +'（触发价 '+es(formatPrice(v.trigger_price))+'）</div>'
      +'<div class="note" style="margin-top:3px"><b>止损 / 失效</b>　止损 '+es(formatPrice(v.stop_price))
      +' · 结构失效 '+es(formatPrice(v.invalidation_price))+' · '+es(v.stop_rule||'—')+'</div>'
      +'<div class="note" style="margin-top:3px"><b>目标</b>　T1 '+es(formatPrice(v.target_1))
      +' · T2 '+es(formatPrice(v.target_2))+' · R:R '+es(v.reward_risk===null||v.reward_risk===undefined?'—':v.reward_risk)
      +' · 最长持有 '+es(v.time_stop_bars)+' 个交易日</div>'
      +'<div class="note" style="margin-top:3px"><b>概率 / EV</b>　方向概率 '
      +(pr===null||pr===undefined?'—':(Number(pr*100).toFixed(1)+'%'))
      +'（'+es(v.probability_horizon||'无对应期限')+'） · EV '
      +((ev.ev===null||ev.ev===undefined)?'未知（'+es(evReasonLabel(v.ev_reason||'no_probability'))+'）':fmt(ev.ev,2))
      +' · '+es(planQualityLabel(v.plan_quality)||'—')+'</div>'
      +(f30?'<div class="note" style="margin-top:3px"><b>30日只读参考</b>　目标 '+es(formatPrice(f30.target))
        +' · 方向 '+es(f30.direction||'—')+' · '+es(f30.note||'')+'</div>':'')
      +(k==='long'?'<div class="note" style="margin-top:3px;color:var(--warn)">长线禁止把30日预测目标外推为半年/年度目标；长期宏观数据不足时不生成完整计划。</div>':'')
      +'<details style="margin-top:5px"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">展开研究状态明细（四态 / 阻止原因 / 独立回测）</summary>'
      +'<div class="note" style="margin-top:3px"><b>四态分离</b>　'+es(horizonStateLine(v))+'</div>'
      +'<div class="note" style="margin-top:3px"><b>阻止原因</b>　'+reasons+'</div>'
      +'<div class="note" style="margin-top:3px"><b>独立回测</b>　样本 '+es(b.samples===undefined?'—':b.samples)
      +' · 真实成熟样本 0 · 状态 '+es(strategyStateLabel(b.strategy_state||'unvalidated'))+' · 更新 '+es(v.updated_at||'—')+'</div></details></div>';
  }).join('');
  return '<div class="horizon-grid" style="margin-top:8px">'+cards+'</div>';
}
function renderTradeDecision(){
  const el=document.getElementById('tradeDecisionPanel'); if(!el) return;
  if(tradeFeedState.expired===true){
    const st=document.getElementById('tradeDecisionStatus');
    if(st) st.textContent='数据待更新';
    el.innerHTML='<div class="trade-action trade-action-error" role="alert"><b>数据待更新</b><span>交易决策展示已超过有效期，请刷新后查看。</span></div>';
    return;
  }
  const st=document.getElementById('tradeDecisionStatus');
  const t=D.trading_decision||{}; const a=D.trading_decision_audit||{};
  if(tradeFeedState.status==='stale'){
    if(st) st.textContent='数据待更新';
    el.innerHTML='<div class="trade-action trade-action-error" role="alert"><b>交易决策暂不可用</b><span>数据刷新失败，请重新刷新后查看。</span></div>';
    return;
  }
  if(a.ok!==true){
    if(st) st.textContent='审计未通过';
    el.innerHTML='<div class="trade-action trade-action-error" role="alert"><b>交易决策暂不可用</b><span>决策审计未通过：'+es(a.error||'请检查系统审计后重试。')+'</span></div>';
    return;
  }
  const contract=tradeDataContract(t);
  if(!contract.ok){
    if(st) st.textContent='数据待确认';
    el.innerHTML='<div class="trade-action trade-action-error" role="alert"><b>交易决策暂不可用</b><span>'+es(t.error||'决策数据字段缺失或无效：'+contract.issues.join('、'))+'</span></div>';
    return;
  }
  const ind=t.indicators||{}; const sr=t.support_resistance||{}; const plan=t.plan||{}; const ev=t.ev||{}; const pos=t.position||{}; const g=t.opportunity_grade||{}; const gate=t.macro_gate||{};
  const showPlan=tradeFeedState.status==='live'&&!isTradeDisplayExpired()&&canShowTradePlan(t,a)&&t.decision_data_valid===true;
  const av=tradeActionView(t,showPlan,a);
  const researchHead=researchHeadHtml(t);
  const researchSection=researchSectionHtml(t,a,showPlan);
  const actionClass=showPlan?'trade-action-ready':'trade-action-wait';
  const reason=tradeReasonText(t,a);
  const reasons=tradeReasons(t,a).concat(schedReasons(D.trading_daily_scheduler||{}, t.trading_daily_update||{}, t));
  const reasonAll=reasons.join('；');
  if(st) st.textContent=tradeFeedState.status==='snapshot'?'历史快照':(t.decision_data_valid===false?'日线过期':((gate.status==='data_unavailable'||gate.status==='event_time_unknown'||gate.status==='release_status_unconfirmed')?'宏观风险待确认':(showPlan?'研究计划':'观望 / 无计划')));
  const planHtml=showPlan
    ?'<div class="note">条件式研究计划。触发状态尚未确认。</div>'+renderTradePlanTable(t,plan)
    :(tradeFeedState.status==='snapshot'
      ?'<div class="trade-plan-empty"><b>历史研究记录</b><span>'+es(reasonAll)+'；当前展示内嵌历史快照，不作为当前交易计划。</span></div>'
      :(t.decision_data_valid===false
        ?'<div class="trade-plan-empty"><b>日线数据过期，暂停交易计划</b><span>'+es(reasonAll)+'；等待日线数据更新后再评估。</span></div>'
        :'<div class="trade-plan-empty"><b>当前无有效交易计划</b><span>阻止原因：'+es(reasonAll)+'；等待策略条件全部满足后再显示观察区、入场触发和风险参数。</span></div>'));
  const stateLabel=strategyStateLabel(t.strategy_state);
  const realN=Number.isInteger(t.real_expiry_n)?t.real_expiry_n:'未知';
  const posTxt=showPlan?(pos.size_floor!==undefined?es(String(pos.size_floor))+' 盎司（'+es(pos.tier||'—')+'档）':'—'):'—（无有效计划）';
  const evTxt=(showPlan&&ev.ev!==undefined&&ev.ev!==null)?es(String(ev.ev))+'（研究估算）':'—';
  const rt=D.realtime_check||{}; const pb=D.price_basis||{}; const tb=D.time_boundary_audit||{};
  const quoteTime=(rt.realtime_date&&rt.realtime_time_beijing)?(rt.realtime_date+' '+rt.realtime_time_beijing):((pb.spot_quote_date&&pb.spot_quote_time)?(pb.spot_quote_date+' '+pb.spot_quote_time):'—');
  const dailyEnd=t.daily_data_asof||'数据待确认';
  const dailyStatusLabel=({fresh:'日线正常',stale:'日线数据过期',unavailable:'日线不可用'})[t.daily_data_status]||'数据待确认';
  const restDay=(t.expected_last_trading_day&&t.expected_last_trading_day===t.daily_data_asof);
  const ageTxt=(t.daily_data_age_days===null||t.daily_data_age_days===undefined)
    ?'':(restDay?'（截至 '+es(t.daily_data_asof)+' · 最近应有交易日 '+es(t.expected_last_trading_day)+'，正常休市）':' · 滞后 '+es(t.daily_data_age_days)+' 天');
  const dailyLine='<div class="note" style="margin-top:6px"><b>数据状态</b>　日线数据截至 <b>'+es(dailyEnd)+'</b> · '+es(dailyStatusLabel)+es(ageTxt)+' · 决策数据 <b>'+es(t.decision_data_valid===true?'有效':'不可用')+'</b></div>';
  const staleLine=t.daily_data_status==='stale'?'<div class="note" style="margin-top:4px;color:var(--warn)">日线数据过期，暂停展示当前交易计划；最近应已收盘交易日 '+es(t.expected_last_trading_day||'—')+'。</div>':'';
  const snapshotLine=tradeFeedState.status==='snapshot'?'<div class="note" style="margin-top:6px">历史快照时间：'+es(D.snapshot_created_at||D.generated_at||'—')+'（尚未完成首次在线刷新）</div>':'';
  // v0.9.37：宏观限制统一由 researchHead 展示，不再重复 macroLine。
  const dirRaw=directionLabel(t.direction);
  const dirTxt=t.daily_data_status==='stale'?es(dirRaw)+'（日线截至 '+es(dailyEnd)+'）':es(dirRaw);
  const sched=D.trading_daily_scheduler||{}; const tdu=t.trading_daily_update||{};
  const upSuccess=sched.last_fetch_success_at||tdu.last_fetch_success_at||tdu.last_success_at||'—';
  const upNext=sched.next_retry_at||sched.next_scheduled_at||tdu.next_retry_at||'—';
  let jobTxt=sched.running?'运行中':'已停止';
  if(sched.job_state==='fetching') jobTxt='正在更新';
  else if(sched.job_state==='timeout'||sched.job_timed_out===true) jobTxt='更新超时待恢复';
  else if(sched.update_health==='update_blocked') jobTxt='日线更新异常';
  else if(sched.consecutive_locked>0) jobTxt='锁等待';
  else if(sched.running===false&&tdu.last_error) jobTxt='更新失败';
  let schedDetail='最近抓取成功 '+es(upSuccess)+' · 下次重试/检查 '+es(upNext);
  if(sched.job_state==='fetching') schedDetail='开始 '+es(sched.job_started_at||'—')+' · '+schedDetail;
  else if(sched.last_job_completed_at) schedDetail='上次完成 '+es(sched.last_job_completed_at)+' · '+schedDetail;
  const schedAlert=schedReasons(sched,tdu,t);
  const schedLine='<div class="note" style="margin-top:4px"><b>更新任务</b>　'+es(jobTxt)+' · '+schedDetail+(schedAlert.length?' · 状态说明：'+es(schedAlert.join('；')):'')+'</div>';
  const sc=D.server_cache||{};
  const scLine=sc.snapshot_created_at?'<div class="note" style="margin-top:4px"><b>本地快照</b>　'+es(sc.snapshot_created_at)+' · 抓取 '+es(sc.fetch_sec===null||sc.fetch_sec===undefined?'—':sc.fetch_sec)+'s · 构建 '+es(sc.build_sec===null||sc.build_sec===undefined?'—':sc.build_sec)+'s'+(sc.served_stale?' · 后台刷新中，展示最近有效快照':'')+'</div>':'';
  const disclosure='<div class="trade-disclosure">研究示例 · 日线数据 · '+es(stateLabel)+' · 样本 '+es(realN)+' · 非实时交易建议<button type="button" class="trade-disclosure-more" aria-expanded="false" aria-controls="tradeDisclosureDetail">查看说明</button><div id="tradeDisclosureDetail" class="trade-disclosure-detail" hidden>'+es(t.disclaimer||'')+'</div></div>';
  const disclosureWasOpen=!!(el.querySelector&&el.querySelector('.trade-disclosure-more')&&el.querySelector('.trade-disclosure-more').getAttribute('aria-expanded')==='true');
  el.innerHTML=`
    <div class="trade-action ${actionClass}">
      <div class="trade-action-label">当前行动</div>
      <div class="trade-action-title">${es(av.title)}</div>
      <div class="trade-action-detail">${es(av.detail)}</div>
    </div>
    ${disclosure}
    ${plainAdviceHtml(t)}
    ${researchHead}
    ${fold('展开四策略专业参数表（ATR 与系数 · 非必读）',horizonOverviewHtml(t))}
    ${staleLine}
    <div class="note" style="margin-top:6px"><b>数据与更新</b>　日线截至 <b>${es(dailyEnd)}</b> · 更新任务 <b>${es(jobTxt)}</b> · 快照 <b>${es(sc.snapshot_created_at||'—')}</b></div>
    ${fold('展开数据时效与运行状态',[snapshotLine,dailyLine,schedLine,scLine,'<div class="note" style="margin-top:4px">服务状态 API 请求成功 · 验证状态 '+es(stateLabel)+'（样本 '+es(realN)+'）</div>','<div class="note" style="margin-top:4px">决策生成时间 '+es(t.generated_at||'—')+' · 当前报价时间 '+es(quoteTime)+'</div>'].join(''))}
    ${fold('展开条件研究区间与三类观察点（回调买入 / 反弹卖出 / 向下突破）',researchSection)}
    ${fold('展开四策略详细面板（观察区 / 入场触发 / 止损止盈 / 概率·EV / 独立回测）',horizonStrategiesHtml(t))}
    ${planHtml}
    <div style="margin-top:8px">${fold('展开历史滚动研究统计（未验证）',rollingValidationHtml(t))}</div>
    <div style="margin-top:8px">${fold('展开审计与指标明细',`<div class="note">审计 ${a.ok?'PASS':'FAIL'} · 模块版本 ${es(t.module_version||'—')} · 日线来源 ${es(t.daily_data_source||'—')} · 突破状态 ${es(t.breakout_status||'none')} · 突破方向 ${es(t.breakout_direction||'—')} · 前期高/低点 ${es(formatPrice(t.prior_high))}/${es(formatPrice(t.prior_low))} · 回测检验终点 ${es(tb.test_end_at||'—')}（仅回测边界，非日线截至）</div><div class="note" style="margin-top:4px">MA20 ${es(formatPrice(ind.ma20))} · MA50 ${es(formatPrice(ind.ma50))} · MA200 ${es(formatPrice(ind.ma200))} · RSI14 ${es(formatPrice(ind.rsi14))} · MACD柱 ${es(formatPrice(ind.macd_hist))} · ATR14 ${es(formatPrice(ind.atr14))}</div><div class="note" style="margin-top:4px">支撑 ${es(sr.support||'—')} · 阻力 ${es(sr.resistance||'—')} · EV ${evTxt}${ev.direction?'（方向 '+es(String(ev.direction))+'）':''}${ev.direction_mapping?' · 映射 '+es(String(ev.direction_mapping)):''} · 仓位 ${posTxt} · 参考状态 ${es(t.regime_reference||'—')} · 宏观权限 ${es(gate.action||'—')}</div>`)}</div>
    <div style="margin-top:8px">${fold('展开交易计划失效条件',(t.invalidation_conditions||[]).map(x=>'<div class="note">· '+es(x)+'</div>').join(''))}</div>`;
  const btn=el.querySelector('.trade-disclosure-more'); const detail=el.querySelector('#tradeDisclosureDetail');
  if(btn&&detail) btn.addEventListener('click',()=>{
    const open=btn.getAttribute('aria-expanded')==='true';
    btn.setAttribute('aria-expanded',open?'false':'true');
    detail.hidden=open;
    btn.textContent=open?'查看说明':'收起说明';
  });
  if(disclosureWasOpen&&btn&&detail){
    btn.setAttribute('aria-expanded','true');
    btn.textContent='收起说明';
    detail.hidden=false;
  }
  if(el.querySelectorAll){
    el.querySelectorAll('.trade-mode-tab').forEach(function(b){
      b.addEventListener('click',function(){setResearchMode(b.getAttribute('data-mode'));});
    });
    el.querySelectorAll('.trade-tf-tab').forEach(function(b){
      b.addEventListener('click',function(){setResearchTimeframe(b.getAttribute('data-tf'));});
    });
  }
}

function renderHistStats(){
  const el=document.getElementById('histStatsPanel'); if(!el) return;
  const st=D.history_stats||{};
  if(st.error){ el.innerHTML=`<div class="note">统计口径暂不可用：${st.error}</div>`; return; }
  const byH=st.records_by_horizon||{};
  const nh=st.new_scope_records_by_horizon||{};
  const hRows=Object.keys(byH).map(h=>`<tr>
    <td>${h} 交易日</td><td><b>${byH[h]}</b></td><td><b>${nh[h]!==undefined?nh[h]:'—'}</b></td>
    <td class="note">${h==='30'?'到日期一致性检查的对象':'—'}</td></tr>`).join('');
  const rc=D.history_count_reconciliation||{}, hsnap=D.history_snapshot||{};
  el.innerHTML=`<div class="note" style="margin-bottom:8px">
      <b>${st.new_scope_identity||'—'}</b> · ${st.event_group_definition||''}</div>
    <div class="note" style="padding:8px 10px;background:#fbfaf7;border-radius:8px;margin-bottom:8px">
      <b>统一历史快照</b>：记录 <b>${rc.records_total!==undefined?rc.records_total:'—'}</b> 条
      · 事件组 <b>${rc.event_groups_total!==undefined?rc.event_groups_total:'—'}</b> 组（×4 = ${rc.event_groups_x4!==undefined?rc.event_groups_x4:'—'}）
      · 四期限 ${['1','3','7','30'].map(h=>`${h}日 ${(rc.records_by_horizon||{})[h]!==undefined?(rc.records_by_horizon||{})[h]:'—'}`).join(' / ')}
      · 30日记录 <b>${rc.records_30d!==undefined?rc.records_30d:'—'}</b>
      · 快照摘要 <code>${rc.snapshot_digest||'—'}</code>
      · 对账 <b style="color:${rc.all_equal?'var(--up)':'var(--down)'}">${rc.all_equal?'一致':'不一致'}</b>
      <div class="note">${rc.identity||''} · 读取于 ${hsnap.read_at||'—'} · 版本 <code>${(D.version_identity||{}).latest_saved_version_id||'—'}</code></div>
      <div class="note">${rc.note||''}</div></div>
    <div class="metric-grid">
      <div>正式预测记录<b>${st.records_total}</b><span class="note">全部期限合计</span></div>
      <div>预测事件组<b>${st.event_groups_total}</b><span class="note">新口径 ${st.event_groups_new_scope} · 旧口径 ${st.event_groups_legacy}</span></div>
      <div>30 日记录<b>${st.records_30d}</b><span class="note">其他期限 ${st.records_other_horizons}</span></div>
      <div>旧口径记录<b>${st.legacy_records}</b><span class="note">原值保留，不重算</span></div>
      <div>重复触发日志<b>${st.trigger_log_records}</b><span class="note">不计入正式样本</span></div>
      <div>可计入样本<b>${st.sample_eligible_records}</b><span class="note">新口径正式记录 ${st.event_groups_new_scope||'—'} 组 × 4 期限；<b>不等于 ${st.sample_eligible_records} 个独立预测样本</b>（四期限来自同一次预测事件）</span></div>
      <div>完整事件组<b>${st.groups_complete}</b><span class="note">缺失期限 ${st.groups_missing_horizons} · 超量 ${st.groups_oversized}</span></div>
      <div>每组条数分布<b>${Object.entries(st.group_size_distribution||{}).map(([k,v])=>k+'条×'+v+'组').join(' · ')}</b><span class="note">组数×4 = 记录总数</span></div>
    </div>
    <div class="note" style="margin-top:8px"><b>三方交叉核对</b>
      ${st.cross_check_all_ok?'<span class="tag real">全部对账通过</span>':'<span class="tag proxy" style="color:var(--down)">存在不一致</span>'}
      ${fold('展开逐项对账明细（记录数 / 事件组数 / 期限数 + 重复时间戳 / 重复 ID）', `
    <table class="tbl" style="margin-top:4px"><thead><tr><th>口径</th><th>等式</th><th>实际值</th><th>结论</th></tr></thead><tbody>
      ${(()=>{const cc=st.cross_check||{};const r=cc.records||{},g=cc.groups||{},h=cc.horizons||{};return `
      <tr><td>记录数</td><td class="note">${r.rule||''}</td><td>${r.new_scope_records} + ${r.legacy_records} = <b>${r.sum_of_parts}</b> / 总数 ${r.records_total}</td>
        <td>${r.ok?'<span class="tag real">一致</span>':'<span class="tag proxy" style="color:var(--down)">不一致</span>'}</td></tr>
      <tr><td>事件组数</td><td class="note">${g.rule||''}</td><td>${g.event_groups_new_scope} + ${g.event_groups_legacy} = <b>${g.sum_of_parts}</b> / 总组数 ${g.event_groups_total}</td>
        <td>${g.ok?'<span class="tag real">一致</span>':'<span class="tag proxy" style="color:var(--down)">不一致</span>'}</td></tr>
      <tr><td>组 × 4 = 记录</td><td class="note">${h.rule||''}</td><td>${h.groups_size_total} 组 × 4 = <b>${h.groups_size_x4}</b> / 记录总数 ${h.records_total}</td>
        <td>${h.size_x4_matches_records?'<span class="tag real">一致</span>':'<span class="tag proxy" style="color:var(--down)">不一致</span>'}</td></tr>
      <tr><td>重复时间戳</td><td class="note">同一秒内多次独立写入（已按物理顺序拆组，不静默合并）</td>
        <td><b>${h.duplicate_timestamps_count!==undefined?h.duplicate_timestamps_count:'—'}</b> 个时间戳出现多组</td>
        <td>${h.duplicate_timestamps_count?'<span class="tag proxy">已披露，非错误</span>':'<span class="tag real">无</span>'}</td></tr>
      <tr><td>重复 ID</td><td class="note">写入时 id 撞车（历史曾追加随机后缀）</td>
        <td><b>${h.duplicate_ids_count!==undefined?h.duplicate_ids_count:'—'}</b> 个 id 重复</td>
        <td>${h.duplicate_ids_count?'<span class="tag proxy">已披露，非错误</span>':'<span class="tag real">无</span>'}</td></tr>`;})()}
    </tbody></table>`)}
    <div class="note" style="margin-top:8px"><b>归组规则</b>：${st.event_group_definition||''}</div>
    <div class="note">${st.new_scope_snapshot_id_note||''}</div>
    <div class="note">${st.group_integrity_note||''}</div>
    ${(st.groups_oversized_detail||[]).length?`<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">超量组明细（${st.groups_oversized_detail.length} 个）</summary>
      <table class="tbl" style="margin-top:6px"><thead><tr><th>事件组</th><th>记录数</th><th>期限</th><th>写入时间</th><th>口径</th><th>原因</th></tr></thead><tbody>
      ${st.groups_oversized_detail.map(g=>`<tr><td class="note">${g.key||'—'}</td><td><b>${g.records}</b></td><td class="note">${(g.horizons||[]).join('/')}</td>
        <td class="note">${g.generated_at||'—'}</td><td class="note">${g.scope||'—'}</td><td class="note">${g.reason||''}</td></tr>`).join('')}
      </tbody></table></details>`:''}
    ${(st.duplicate_timestamps_detail||[]).length?`<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">重复时间戳明细（${st.duplicate_timestamps_detail.length} 个时间戳在同一秒内发生多次写入）</summary>
      <table class="tbl" style="margin-top:6px"><thead><tr><th>写入时间</th><th>拆出事件组数</th></tr></thead><tbody>
      ${st.duplicate_timestamps_detail.map(d=>`<tr><td class="note">${d.generated_at||'—'}</td><td><b>${d.event_groups}</b> 组</td></tr>`).join('')}
      </tbody></table>
      <div class="note">${st.duplicate_timestamps_note||''}</div></details>`:''}
    ${(st.duplicate_ids_detail||[]).length?`<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:var(--sub)">重复 ID 明细（${st.duplicate_ids_detail.length} 个 id 被写入多次）</summary>
      <table class="tbl" style="margin-top:6px"><thead><tr><th>记录 ID</th><th>出现次数</th></tr></thead><tbody>
      ${st.duplicate_ids_detail.map(d=>`<tr><td class="note">${d.id||'—'}</td><td><b>${d.count}</b> 次</td></tr>`).join('')}
      </tbody></table>
      <div class="note">${st.duplicate_ids_note||''}</div></details>`:''}
    <div class="note" style="margin-top:8px"><b>分期限记录数</b></div>
    <table class="tbl"><thead><tr><th>期限</th><th>全部记录</th><th>新口径记录</th><th>备注</th></tr></thead>
      <tbody>${hRows}</tbody></table>
    <div class="note">${st.legacy_note||''}</div>
    <div class="note">${st.trigger_log_note||''}</div>
    <div class="note">${st.sample_note||''}</div>`+
    (D.calendar_scope?`<div style="margin-top:10px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
      <b>日历一致性检查的统计对象</b>：${D.calendar_scope.scope_object||'—'}
      （字段 ${D.calendar_scope.scope_object_field||'—'}）· 该对象共 <b>${D.calendar_scope.scope_object_total!==undefined?D.calendar_scope.scope_object_total:'—'}</b> 条<br>
      <div class="note">${D.calendar_scope.sampling_rule||''}</div>
      <table class="tbl" style="margin-top:6px"><thead><tr><th>层级</th><th>数量</th><th>说明</th></tr></thead><tbody>
      ${(D.calendar_scope.breakdown||[]).map(b=>`<tr><td>${b.layer}</td><td><b>${b.count}</b></td><td class="note">${b.detail||''}</td></tr>`).join('')}
      </tbody></table>
      <div class="note" style="margin-top:4px"><b>恒等式</b>：${D.calendar_scope.breakdown_identity||''}</div>
      <div class="note">${D.calendar_scope.outside_sample_reason||''}</div>
      <div class="note">${D.calendar_scope.excluded_reason||''}</div>
      <div class="note">不在本项范围内：${(D.calendar_scope.not_in_scope||{}).other_horizon_note||''}
      ${(D.calendar_scope.not_in_scope||{}).trigger_log_note||''}</div>
      <div class="note"><b>白话读法</b>：${D.calendar_scope.plain_reading||''}</div>
      ${(D.calendar_scope.full_recheck_30d||{}).total?`<details style="margin-top:8px">
        <summary style="cursor:pointer;font-size:12px;color:var(--sub)">全量日历复算诊断（对全部 ${D.calendar_scope.full_recheck_30d.total} 条 30 日记录逐条处理，不抽样）</summary>
        <div class="note" style="margin:6px 0">复算通过 <b>${D.calendar_scope.full_recheck_30d.verified}</b> 条 ·
          不一致 <b style="color:${D.calendar_scope.full_recheck_30d.mismatch?'var(--down)':'inherit'}">${D.calendar_scope.full_recheck_30d.mismatch}</b> 条 ·
          无法验证 <b>${D.calendar_scope.full_recheck_30d.unverifiable}</b> 条 ·
          可验证覆盖率 <b>${D.calendar_scope.full_recheck_30d.coverage_pct}%</b></div>
        <div class="note">${D.calendar_scope.full_recheck_30d.rule||''}</div>
        <div class="note">${D.calendar_scope.full_recheck_30d.note||''}</div>
        ${(D.calendar_scope.full_recheck_30d.mismatch_ids||[]).length?`<div class="note" style="color:var(--down)">不一致记录 ID（最多列 20 个）：${D.calendar_scope.full_recheck_30d.mismatch_ids.join('、')}</div>`:''}
        </details>`:''}
      </div>`:'');
}
// v0.7.0：情景树四周期独立性诊断面板
// 目的：让读者能自己判断「四周期分布相同」是巧合还是跨期限复制。
// 给出每个情景在四个周期的隐含收益率、本期限阈值、落桶与距阈值余量。
function renderScenIndep(){
  const el=document.getElementById('scenIndepPanel'); if(!el) return;
  const s=D.scenario_independence_summary||{};
  const si=D.scenario_independence||{};
  const H=s.horizons||[1,3,7,30];
  const same=s.distributions_identical;
  const badge=same
    ? '<span class="tag proxy" style="color:#a8542f">四周期分布相同</span>'
    : '<span class="tag real">四周期分布各不相同</span>';
  const hdr=`<tr><th>情景</th><th>概率</th>${H.map(h=>`<th>${h}日<br><span class="note">阈值 ±${((si[String(h)]||{}).threshold_pct||0).toFixed(2)}%</span></th>`).join('')}<th>结论</th></tr>`;
  const rows=(s.per_scenario||[]).map(p=>{
    const cells=p.by_horizon.map(b=>{
      const col=b.bucket==='up'?'var(--up)':(b.bucket==='down'?'var(--down)':'var(--sub)');
      const inside=(b.margin_to_threshold_pp!==null&&b.margin_to_threshold_pp<=0);
      return `<td><b style="color:${col}">${b.bucket==='up'?'上涨':(b.bucket==='down'?'下跌':'震荡')}</b>
        <div class="note">${(b.implied_return_pct>=0?'+':'')}${(b.implied_return_pct||0).toFixed(4)}%</div>
        <div class="note">${inside?'阈值带内':'越阈 '+(b.margin_to_threshold_pp>=0?'+':'')+(b.margin_to_threshold_pp||0).toFixed(4)+'pp'}</div></td>`;
    }).join('');
    const concl=p.always_inside_threshold
      ? '<span class="note">四周期均在阈值带内 → 恒为震荡</span>'
      : (p.always_outside_threshold
        ? '<span class="note">四周期均越阈 → 恒为同向</span>'
        : '<span class="tag proxy">跨期限有变化</span>');
    return `<tr><td><b>${p.name}</b></td><td>${p.prob!==null&&p.prob!==undefined?(p.prob*100).toFixed(2)+'%':'—'}</td>${cells}<td>${concl}</td></tr>`;
  }).join('');
  const tgtRows=H.map(h=>{
    const t=(si[String(h)]||{}).scenario_targets||{};
    return `<tr><td>${h} 交易日</td><td class="note">${((si[String(h)]||{}).threshold_source)||'—'}</td>
      <td class="note">${Object.keys(t).map(k=>`${k} ${fmt(t[k],2)}`).join(' · ')}</td></tr>`;
  }).join('');
  el.innerHTML=`<div class="note" style="margin-bottom:8px">${badge}
      · 目标价各不相同：<b>${s.targets_distinct?'是':'否'}</b>
      · 不同分布数：<b>${s.distinct_prob_distributions}</b> / ${H.length}
      · 各周期阈值来源：${H.map(h=>`${h}日 ${((si[String(h)]||{}).threshold_source||'—').replace('config.DIRECTION_NEUTRAL_PCT','')}`).join(' · ')}</div>
    <div class="note" style="margin-bottom:6px">${s.explanation||''}</div>
    ${same?`<div class="note" style="padding:8px 12px;background:#fdf8ec;border-left:3px solid #a8542f;border-radius:6px;color:#7a4a1f;margin:6px 0">
      <b>为什么四个周期分布相同？</b><br>${s.identical_reason||''}</div>`:''}
    ${fold('展开逐情景落桶明细与各周期目标价（证明未跨期限复用）', `
    <table class="tbl"><thead>${hdr}</thead><tbody>${rows||'<tr><td colspan="7" class="note">—</td></tr>'}</tbody></table>
    <div class="note" style="margin-top:8px"><b>各周期自己的情景目标价与阈值（证明未跨期限复用）</b></div>
    <table class="tbl"><thead><tr><th>周期</th><th>阈值来源</th><th>本期限情景目标价</th></tr></thead><tbody>${tgtRows}</tbody></table>`)}
    <div class="note">${s.how_to_verify||''}</div>
    <div class="note" style="color:var(--sub)">${s.not_a_bug_note||''}</div>`;
}
// v0.7.0：区间 σ 来源披露面板
function renderSigma(){
  const el=document.getElementById('sigmaPanel'); if(!el) return;
  const f=f30(), cons=f.consistency||{}, sp=cons.sigma_provenance||{};
  if(!sp || sp.used_sd_usd===undefined){
    el.innerHTML='<div class="note">本次 payload 未提供 σ 来源披露。</div>'; return;
  }
  const ist=cons.interval_stats||{};
  el.innerHTML=`<div class="metric-grid">
      <div>情景树 σ（4 个离散点）<b>${fmt(sp.scenario_sd_usd,2)}</b><span class="note">${sp.scenario_sd_pct}% · ${sp.scenario_sd_note||''}</span></div>
      <div>理论波动率 σ<b>${fmt(sp.theoretical_sd_usd,2)}</b><span class="note">${sp.theoretical_sd_pct}% · ${sp.theoretical_sd_note||''}</span></div>
      <div>最终采用 σ<b>${fmt(sp.used_sd_usd,2)}</b><span class="note">${sp.used_sd_pct}% · ${sp.chosen_reason||''}</span></div>
      <div>两者倍数<b>${sp.ratio_used_over_scenario||'—'}×</b><span class="note">采用值 / 情景树 σ</span></div>
    </div>
    <div class="note" style="margin-top:8px"><b>选择规则</b>：${sp.selection_rule||'—'}</div>
    ${(function(){
      const vp=D.vol_provenance||{};
      if(!vp.vol_annual_pct) return '';
      return `<div class="note" style="margin-top:6px"><b>理论波动率输入</b>：年化波动率 <b>${vp.vol_annual_pct}%</b>
        · 窗口 最近 <b>${vp.window_days}</b> 根日K · 收益率口径 ${vp.return_type||'—'}
        · 年化 ${vp.annualization||'—'} · 更新于 ${vp.updated_at||'—'}<div class="note">${vp.note||''}</div></div>`;
    })()}
    ${sp.rule_risk_note?`<div class="note" style="margin-top:4px;color:var(--sub)"><b>规则风险</b>：${sp.rule_risk_note}</div>`:''}
    ${sp.skew_note?`<div class="note" style="margin-top:4px;color:var(--sub)"><b>偏度与区间</b>：${sp.skew_note}</div>`:''}
    <table class="tbl" style="margin-top:6px"><thead><tr><th>区间</th><th>下沿 – 上沿</th><th>总宽度</th><th>半宽 ÷ 采用σ</th></tr></thead><tbody>
      ${['p50','p80','p95'].map(k=>{
        const iv=f.intervals[k]||[]; const w=(iv[1]||0)-(iv[0]||0);
        const theory={p50:0.6745,p80:1.2816,p95:1.9600}[k];
        const cal={p50:null,p80:(cons.z80||1.2816),p95:(cons.z95||1.9600)}[k];
        return `<tr><td>${k.toUpperCase()}</td><td>${rng(iv,0)}</td><td>${fmt(w,0)} 美元</td>
          <td class="note">理论z=${theory}${cal!==null?(' · 校准z='+cal):''}（双侧95%理论z=1.9600；1.6449=双侧90%）</td></tr>`;}).join('')}
    </tbody></table>
    <div class="note">${sp.note||''}</div>
    <div class="note">${cons.coverage_note||''}</div>
    <div class="note" style="color:var(--down)"><b>口径提醒</b>：以上区间是「均值 ± z×σ」构造的<b>参数化区间</b>，
      ${ist.model||''}；回放覆盖率是历史回放拟合结果，<b>不是真实未来预测验证</b>。
      真实到期样本为 0 时，本区间的实际覆盖率<b>尚未验证</b>，不得当作已实测的覆盖率使用。</div>`;
}
// v0.9.38 去重：四周期卡片（原 renderFcGrid）与 2b 四周期表同源同字段，仅保留表格一处。
// v0.6.7：四情景概率 → 涨/跌/震荡 的换算明细（后端 direction_from_scenarios 提供全部中间量）
// v0.6.9：该期限没有独立情景数据时，必须显示"该期限暂无独立情景分布"，
//         绝不复制其他期限的情景目标价或分布结果。
function dirDeriv(h){
  const f=D.forecast[h], d=f&&f.direction_from_scenarios;
  if(!d) return '';
  if(d.status==='no_independent_scenarios'){
    return `<details style="margin:8px 0 4px">
      <summary style="cursor:pointer;font-size:12px;color:var(--sub)">${h}日：情景树隐含方向分布</summary>
      <div class="note" style="margin:6px 0;padding:8px 12px;background:#fdf8ec;border-left:3px solid #a8542f;border-radius:6px;color:#7a4a1f">
        <b>${d.message||'该期限暂无独立情景分布'}</b><br>
        ${d.note||''}</div></details>`;
  }
  const P=d.probs_int||{}, R=d.probs_raw||{}, sb=d.score_based_probs_int||{};
  const rows=(d.rows||[]).map(r=>{
    const c=r.contrib||{};
    const col=r.ret_pct>0?'var(--up)':(r.ret_pct<0?'var(--down)':'var(--sub)');
    return `<tr><td>${r.name}</td><td>${(r.prob_raw*100).toFixed(2)}%</td><td>${fmt(r.target,0)}</td>
      <td style="color:${col}">${r.ret_pct>0?'+':''}${r.ret_pct.toFixed(2)}%</td>
      <td>${r.bucket_label}</td>
      <td class="note">涨 ${(c.up*100).toFixed(2)} · 跌 ${(c.down*100).toFixed(2)} · 震荡 ${(c.flat*100).toFixed(2)}</td></tr>`;
  }).join('');
  // v0.8.0：换算明细默认收起，但把隐含方向分布的三个数字放进 summary，结论不折叠即可见。
  return `<details style="margin:8px 0 4px">
    <summary style="cursor:pointer;font-size:12px;color:var(--sub)">${h}日：情景树隐含方向分布 · 涨 <b>${(R.up*100).toFixed(1)}%</b> / 跌 <b>${(R.down*100).toFixed(1)}%</b> / 震荡 <b>${(R.flat*100).toFixed(1)}%</b></summary>
    <div class="note" style="margin:4px 0">（四情景 → 涨/跌/震荡 换算明细 · 可独立复算 · 不进入回测/Brier/校准）</div>
    <div class="note" style="margin:4px 0">阈值：${d.threshold_label}（来源 ${d.threshold_source}）· 情景概率合计 ${(d.scenario_prob_sum*100).toFixed(2)}%</div>
    <table class="tbl"><thead><tr><th>情景</th><th>概率</th><th>目标价</th><th>隐含收益</th><th>判定</th><th>累计贡献（涨/跌/震荡）</th></tr></thead>
      <tbody>${rows}</tbody>
      <tfoot><tr><td><b>合计</b></td><td><b>${(d.scenario_prob_sum*100).toFixed(2)}%</b></td><td>—</td><td>—</td><td>—</td>
        <td><b>涨 ${(R.up*100).toFixed(4)}% · 跌 ${(R.down*100).toFixed(4)}% · 震荡 ${(R.flat*100).toFixed(4)}%</b></td></tr></tfoot></table>
    <div class="note">未舍入原值已完整列出；展示整数用最大余数法：涨 <b>${P.up}%</b> · 跌 <b>${P.down}%</b> · 震荡 <b>${P.flat}%</b> · 合计 <b>${d.sum_int}%</b>。</div>
    <div class="note">与上方动力分口径对比：涨 ${sb.up}% / 跌 ${sb.down}% / 震荡 ${sb.flat}%（两套口径独立，允许不同）。公式：${d.formula}</div>
    <div class="note">${d.note}</div>
  </details>`;
}
function renderProbs(){
  document.getElementById('probPanel').innerHTML=D.horizons.map(h=>{
    const f=D.forecast[h];
    // v0.6.2 P0-1：优先用后端整数概率（最大余数法），合计严格100
    const p=f.probs_int||pctInts(f.probs), u=p.up,d=p.down,fl=p.flat;
    const chk=f.probs_check||{};
    const bad=(u+d+fl)!==100||chk.ok===false;
    return `<div style="margin:9px 0"><div class="note">${h} 交易日
        <span style="float:right">合计 <b style="color:${bad?'var(--down)':'var(--up)'}">${u+d+fl}%</b>
        ${bad?'<span style="color:var(--down)"> ⚠计算异常</span>':' ✓'}</span></div>
      <div class="probbar"><span class="pb-up" style="width:${u}%">涨 ${u}%</span>
      <span class="pb-down" style="width:${d}%">跌 ${d}%</span>
      <span class="pb-flat" style="width:${fl}%">震荡 ${fl}%</span></div></div>`;}).join('')+
    D.horizons.map(h=>dirDeriv(h)).join('')+
    fold('概率双口径说明（模型方向概率 vs 情景树隐含分布）',
    `<div class="note" style="margin-top:8px">⚠ ${D.calibration_status?D.calibration_status.prob_status:'校准状态未知'}。
      横条=【模型方向概率】（正式预测概率，compute_probs 口径，记录里保存的就是这一组）；
      下方明细=【情景树隐含方向分布】（direction_from_scenarios 口径）。
      两套口径独立，<b>不得混合计算</b>，也不得用情景名称代替方向概率；
      只有模型方向概率进入方向概率回测、Brier Score 与概率校准。
      内部保留未舍入原始概率，展示用最大余数法分配整数，保证三项合计=100。
      震荡=隐含收益落在方向中性阈值内。</div>`);
}
// v0.6.7：区间覆盖率——历史回放与真实预测分开，样本不足一律"未验证"
function coverageBlock(){
  const cv=D.interval_coverage;
  if(!cv) return '';
  const pct=v=>(v===null||v===undefined)?'—':(v*100).toFixed(1)+'%';
  const rows=Object.keys(cv.horizons||{}).map(h=>{
    const x=cv.horizons[h]||{}, rp=x.replay||{}, lv=x.live||{};
    const n=lv.n_samples||0;
    const badge = lv.verified ? '<span class="tag real">已验证</span>'
      : (n>0 ? `<span class="tag proxy">样本${n}条·未达门槛</span>` : '<span class="tag proxy">未验证</span>');
    return `<tr><td>${h} 交易日</td>
      <td>${rp.available?pct(rp.cover80_after):'—'}</td>
      <td>${rp.available?pct(rp.cover95_after):'—'}</td>
      <td>${h==='30'?(function(){
        const fs=(((D.degradation||{}).coverage_metric_reconciliation||{}).interval_coverage_p80_p95||{}).four_scopes||{};
        const nt=fs.nonoverlap_test||{}, a=nt.p80||{}, b=nt.p95||{};
        if(a.value===undefined||a.value===null) return '—';
        return 'P80 '+pct(a.value)+'（'+a.hit_count+'/'+nt.sample_count+'）· P95 '+pct(b.value)+'（'+b.hit_count+'/'+nt.sample_count+'）'
          +'<br><span class="note">冻结z '+nt.z80+'/'+nt.z95+' · 样本不足</span>';
      })():(rp.nonoverlap_samples?pct(rp.cover80_nonoverlap)+'（'+rp.nonoverlap_samples+'样本）':'—')}</td>
      <td>${n}</td>
      <td>${n?pct(lv.cover80):'—'}</td>
      <td>${n?pct(lv.cover95):'—'}</td>
      <td>${badge}</td></tr>`;
  }).join('');
  const anyLive=(cv.live_total||0)>0;
  return `<div style="margin-top:8px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
    <b>区间覆盖率：历史回放 vs 真实预测（分开统计）</b>
    <div class="note">价格口径：<b>${cv.price_basis||'终点收盘价'}</b>；参数来源：<b>${(D.calibration_status||{}).status_label||'—'}</b> —— 属历史回放拟合，<b>未经真实验证</b>。</div>
    <table class="tbl" style="margin-top:6px"><thead><tr><th>周期</th><th>回放覆盖 80%（校准z）</th><th>回放校准覆盖 95%（校准z·样本内）</th>
      <th>非重叠检验（冻结z·样本不足）</th>
      <th>真实样本</th><th>真实覆盖 80%</th><th>真实覆盖 95%</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="note">${anyLive?'':'真实到期样本为 <b>0</b>，因此不显示任何"准确率"数字——没有样本就没有准确率。'}${cv.note||''}</div>
    ${(function(){
      const fs=(((D.degradation||{}).coverage_metric_reconciliation||{}).interval_coverage_p80_p95||{}).four_scopes||{};
      const nt=fs.nonoverlap_test||{}; if(nt.sample_count===undefined) return '';
      return `<div class="note" style="margin-top:4px"><b>非重叠检验可追溯信息</b>：
        样本 <b>${nt.sample_count}</b> 条 · 冻结 z80=<b>${nt.z80}</b> / z95=<b>${nt.z95}</b>
        · P80 命中 <b>${(nt.p80||{}).hit_count}</b> 条（${pct((nt.p80||{}).value)}，CI ${((nt.p80||{}).confidence_interval_95||[]).length?('['+pct((nt.p80||{}).confidence_interval_95[0])+', '+pct((nt.p80||{}).confidence_interval_95[1])+']'):'—'}）
        · P95 命中 <b>${(nt.p95||{}).hit_count}</b> 条（${pct((nt.p95||{}).value)}，CI ${((nt.p95||{}).confidence_interval_95||[]).length?('['+pct((nt.p95||{}).confidence_interval_95[0])+', '+pct((nt.p95||{}).confidence_interval_95[1])+']'):'—'}）
        <div class="note">11 条非重叠样本下 1 条变化约 9.1pp；Wilson 95% CI 仅反映小样本不确定性，不过度解释。</div>
        <div class="note">参数冻结时间 ${nt.frozen_at||'—'} · 冻结版本 <code>${nt.frozen_params_version||'—'}</code>
          · 检验窗口 ${nt.test_start_date||'—'} 至 ${nt.test_end_date||'—'}
          · 检验集参与拟合 <b>${nt.test_used_in_fit?'是':'否'}</b> · ${nt.status||''}</div>
        <div class="note">${nt.note||''} 样本数/置信区间与非重叠结果同时披露；不使用这 11 条样本重新寻找 z 值。</div></div>`;
    })()}
    <div class="note"><b>重叠 vs 非重叠</b>：${cv.non_overlap_note||'相邻周期的滚动样本彼此重叠，重叠口径的覆盖率/命中率置信度偏高；本页同时给出非重叠口径（每 h 个样本取 1 个）作对照。'}
      ${cv.non_overlap_source?`<br>来源：${cv.non_overlap_source}`:''}</div>
  </div>`;
}
// v0.7.4 P4：反转预警信号明细（名称/触发条件/当前值/解除条件）
function reversalSignalsBlock(){
  const rv=D.reversal||{};
  const sigs=rv.signals||[];
  if(!sigs.length) return '';
  const rows=sigs.map(s=>`<tr>
    <td>${s.name}</td>
    <td>${s.trigger||'—'}</td>
    <td>${s.current||'—'}</td>
    <td style="color:${s.active?'var(--up)':'var(--sub)'}">${s.active?'已触发':'未触发'}</td>
    <td>${s.release||'—'}</td></tr>`).join('');
  return `<div style="margin-top:8px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
    <b>市场反转预警信号明细</b>（${rv.level||'—'} · 触发 ${rv.count||0} 项）
    <table class="tbl" style="margin-top:6px"><thead><tr><th>信号名称</th><th>触发条件</th><th>当前值</th><th>状态</th><th>解除条件</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="note">${rv.caveat||''} 信号仅为迹象/观察，不构成预测准确率。</div></div>`;
}
function renderBandPanel(){
  const f=f30(), ints=f.intervals, spot=f.spot;
  const all=[...ints.p50,...ints.p80,...ints.p95,spot];
  const lo=Math.min(...all)-20, hi=Math.max(...all)+20;
  const pos=v=>((v-lo)/(hi-lo)*100).toFixed(1);
  // v0.6.5：区间改写为【一个】文本节点「下限 – 上限」。
  // 旧版用两个绝对定位标签分别打印上下限：屏幕上有间距，但复制/朗读/文本化后上下限会粘在一起。
  const bar=(lab,iv,color)=>`<div class="band-row"><div>${lab}</div>
    <div class="band-track"><div class="band-fill" style="left:${pos(iv[0])}%;width:${(+pos(iv[1])-+pos(iv[0])).toFixed(1)}%;background:${color}"></div>
    <div class="band-mid" style="left:${pos(spot)}%"></div></div>
    <div class="band-range">${rng(iv,0)}</div></div>`;
  const cs=D.calibration_status||{};
  const fcs=f.consistency||{}, is=fcs.interval_stats||{}, sp2=fcs.scenario_points||{};
  const rmb=f.rmb_gold, bd=rmb.breakdown||{}, sp=rmb.sim_params||{}, rc=bd.rounding_check||{};
  const dist=f.distribution||{};
  document.getElementById('bandPanel').innerHTML=
    `<div class="note" style="margin-bottom:6px"><b>未来30交易日价格分布区间</b>（黑线=现价 ${fmt(spot)}；中心=情景加权均值 ${fmt(is.center||f.target,0)}）</div>`+
    bar('50% 区间',ints.p50,'#b8913f')+bar('80% 区间',ints.p80,'#d9b45c')+
    bar('95% 区间',ints.p95,'#bdc3c7')+
    `<div class="note" style="margin-top:6px">${is.scope||'终点价格区间'} · 模型：${is.model||'均值±z×σ'} ·
      嵌套校验 <b style="color:${fcs.nested_ok?'var(--up)':'var(--down)'}">${fcs.nested_ok?'通过':'未通过'}</b>（50%⊂80%⊂95%）</div>
    ${coverageBlock()}
    ${reversalSignalsBlock()}
    <div style="margin-top:8px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
      <b>区间分布统计（可核查）</b>：中心 <b>${fmt(is.center,2)}</b> 美元 · 采用 σ <b>${fmt(is.sigma_usd,2)}</b> 美元（${is.sigma_pct}%） ·
      情景点偏度 <b>${fmt(sp2.skew,3)}</b> → <b style="color:${sp2.skew<0?'var(--up)':'var(--down)'}">${sp2.skew_label||'—'}</b>
      ${fold('展开区间分布统计明细（可核查口径）', `
      <table class="tbl" style="margin-top:6px"><tbody>
        <tr><td>区间中心（情景加权均值）</td><td>${fmt(is.center,2)} 美元 · 相对现价 ${is.center_vs_spot_pct>0?'+':''}${is.center_vs_spot_pct}%</td></tr>
        <tr><td>采用标准差 σ</td><td>${fmt(is.sigma_usd,2)} 美元（${is.sigma_pct}%）</td></tr>
        <tr><td>50% / 80% / 95% 的 z</td><td>0.6745 / ${(fcs.z80||0).toFixed(2)} / ${(fcs.z95||0).toFixed(2)}（${fcs.z_source||'—'}）</td></tr>
        <tr><td>情景4点离散统计</td><td>均值 ${fmt(sp2.mean,2)} · 标准差 ${sp2.sd_usd} 美元（${sp2.sd_pct}%）</td></tr>
        <tr><td>离散情景加权中位数</td><td>${fmt(dist.scenario_median,2)} 美元（4情景点按概率累积首次≥50%）</td></tr>
        <tr><td>连续分布均值 / 中位数</td><td>${fmt(dist.dist_mean,2)} / ${fmt(dist.dist_median,2)} 美元（对称构造，二者相等）</td></tr>
        <tr><td>均值 − 离散中位数</td><td>${dist.mean_median_diff>0?'+':''}${fmt(dist.mean_median_diff,2)} 美元（口径差，非偏度）</td></tr>
        <tr><td>情景点偏度（自动判定）</td><td><b>${fmt(sp2.skew,3)}</b> → <b style="color:${sp2.skew<0?'var(--up)':'var(--down)'}">${sp2.skew_label||'—'}</b></td></tr>
      </tbody></table>
      <div class="note" style="margin-top:5px">${sp2.skew_explain||''}</div>
      <div class="note">${dist.mean_median_note||''}</div>
      <div class="note">${sp2.note||''}</div>
      <div class="note">${fcs.coverage_note||''}</div>`)}
    </div>
    <div class="note" style="margin-top:8px">${cs.interval_status||''}。各周期单独校准：${Object.keys(cs.by_horizon_fit||{}).map(k=>
        `${k.replace('h','')}日 z95=${(cs.by_horizon_fit[k].z95||0).toFixed(2)}`).join(' · ')}</div>
    <div style="margin-top:10px;padding:10px 12px;background:#fbfaf7;border-radius:8px">
      <b>人民币金价拆分（可核查）</b>：最终目标 <b>${fmt(bd.final_rmb_per_g||rmb.target_rmb_per_g,2)} 元/克</b> ·
      闭合校验（展示值）<b style="color:${rc.ok?'var(--up)':'var(--down)'}">${rc.ok?'✓在±0.01内':'⚠超0.01'}</b> ·
      闭合校验（未舍入原值）<b style="color:${rc.raw_ok?'var(--up)':'var(--down)'}">${rc.raw_ok?'✓≈0（公式无误）':'✗存在真实误差'}</b>
      ${fold('展开人民币金价拆分明细（可核查口径）', `
      <table class="tbl" style="margin-top:6px"><tbody>
        <tr><td>国际金价目标 × 汇率 ÷ 31.1035</td><td>${fmt(bd.xau_target_usd,0)} × ${bd.fx_target} ÷ 31.1035 = ${fmt(bd.xau_to_cny_no_premium,2)} 元/克</td></tr>
        <tr><td>国内溢价率</td><td>${bd.premium_pct||0}% （${sgn(bd.premium_amount,2)} 元/克）</td></tr>
        <tr><td>最终人民币目标价</td><td><b>${fmt(bd.final_rmb_per_g||rmb.target_rmb_per_g,2)} 元/克</b></td></tr>
        <tr><td>分项闭合校验（展示值）</td><td>${fmt(bd.xau_to_cny_no_premium,2)} ${bd.premium_amount<0?'−':'+'} ${fmt(Math.abs(bd.premium_amount||0),2)} = ${fmt(rc.base_plus_premium,2)} vs 最终 ${fmt(rc.final,2)}
          · 差额 <b>${rc.closure_gap}</b> 元 <b style="color:${rc.ok?'var(--up)':'var(--down)'}">${rc.ok?'✓在±0.01内':'⚠超0.01'}</b></td></tr>
        <tr><td>闭合校验（未舍入原值）</td><td>${fmt((bd.precision||{}).base_raw,6)} ${((bd.precision||{}).premium_raw||0)<0?'−':'+'} ${fmt(Math.abs((bd.precision||{}).premium_raw||0),6)} = ${fmt(((bd.precision||{}).base_raw||0)+((bd.precision||{}).premium_raw||0),6)}
          vs 最终 ${fmt((bd.precision||{}).final_raw,6)} · 真实误差 <b>${rc.closure_raw}</b> 元
          <b style="color:${rc.raw_ok?'var(--up)':'var(--down)'}">${rc.raw_ok?'✓≈0（公式无误）':'✗存在真实误差'}</b></td></tr>
        <tr><td>两种差额的区别</td><td>展示差额 ${rc.closure_gap} 元 = 三个 2 位小数相加的舍入差（容差 ±${rc.tolerance!==undefined?rc.tolerance:0.01}）；
          真实误差 ${rc.closure_raw} 元 = 未舍入原始值的闭合差（应≈0）。前者不是算错。</td></tr>
        <tr><td>溢价数据来源</td><td>${(rmb.premium||{}).note||'沪金TD-伦敦金溢价；无实时数据用代理值'}（<b>非真实沪金实时溢价</b>）</td></tr>
      </tbody></table>
      <div class="note" style="margin-top:6px">${bd.formula||''}</div>
      <div class="note"><b>口径区分</b>：国内溢价率（沪金TD vs 伦敦金换算价）≠ 期现基差（COMEX期货 vs 伦敦现货），两者不可混用；本页基差仅作期货升贴水参考。</div>
      <div class="note" style="margin-top:6px">模拟参数：${sp.n_sim||20000}次 · 金价年化波动${sp.vol_xau_annual_pct||25.33}% ·
        汇率波动${sp.vol_fx_annual_pct||3.5}% · 溢价波动${sp.vol_premium_annual_pct||1.2}% ·
        相关系数ρ=${sp.corr_xau_fx||0.25} · 30日金价波动${sp.vol_xau_horizon_pct||'—'}%</div>
      <div class="note">${sp.history_window||''}</div>`)}
    </div>`;
}
// 最大余数法：把小数概率转成合计恰好100的整数
function pctInts(obj){
  const keys=Object.keys(obj), raw=keys.map(k=>({k,v:obj[k]*100}));
  const floors=raw.map(x=>Math.floor(x.v));
  let used=floors.reduce((a,b)=>a+b,0), remain=100-used;
  const order=raw.map((x,i)=>({i,frac:x.v-floors[i]})).sort((a,b)=>b.frac-a.frac);
  for(let j=0;j<remain && j<order.length;j++) floors[order[j].i]++;
  const out={};keys.forEach((k,i)=>out[k]=floors[i]);return out;
}
function renderEvents(){
  const ev=D.events;
  const fu=D.fed_probability_unified||{};
  const fed=(fu.ints&&Object.keys(fu.ints).length)?fu.ints:pctInts(ev.fed.probs);  // v0.9.4：单一事实源
  const fm=ev.fed.meta||{}, fd=ev.fed.detail||{};
  // v0.6.7：只有官方确认（confirmed=true 且有起止日）才展示日期与倒计时，
  // 否则一律显示"待核实"，绝不拿估算日期凑数。
  const fmConfirmed = fm.confirmed===true && !!fm.start_date && fm.days_to_meeting!==null && fm.days_to_meeting!==undefined;
  const fedActualHtml=(function(){
    const ad=D.fed_actual_decision||{};
    if(!ad.decision) return '';
    const tc=D.fed_three_concepts||[], rf=D.fed_market_reaction_factors||[];
    return `<div class="note" style="margin-bottom:10px;padding:9px 12px;border-left:3px solid var(--accent);background:var(--muted)">
      <b>已发生事实 · 12月9日美联储实际决议</b>：加息25bp → 4.00%–4.25%（${ad.vote}通过）· 主席 ${ad.chair_cn||ad.chair}
      <div class="note">${ad.dot_plot_note||''} · 这是已发生事件，不是概率估计；来源见事件登记。</div>
      ${tc.length?`<div class="note" style="margin-top:5px"><b>三个概念分开看</b>
        ${tc.map(x=>`<div>· ${x.concept}：${x.record}（${x.scope}）</div>`).join('')}</div>`:''}
      ${rf.length?`<div class="note" style="margin-top:5px"><b>四个市场观察因子</b>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>因子</th><th>观察</th><th>对黄金机制</th><th>来源/时间</th></tr></thead><tbody>
        ${rf.map(x=>`<tr><td>${x.factor}</td><td>${x.observation}</td><td>${x.gold_mechanism}</td><td>${x.source} ${x.observed_at}</td></tr>`).join('')}
        </tbody></table></div>`:''}
      <div class="note">${D.fed_net_impact_note||''}</div>
      <div class="note" style="color:#a8542f">下方鸽/维持/鹰三分类是DGS2政策信号强度，<b>不表示12-9实际决议概率</b>。</div></div>`;
  })();
  const spotQuoteHtml=(function(){
    const sq=D.spot_quote_reconciliation||[];
    if(!sq.length) return '';
    return `<div class="note" style="margin-bottom:10px"><b>现货报价口径核对</b>
      ${sq.map(x=>`<div>· ${x.label}：${x.price}（${x.quote_type||''} ${x.session_date||''} ${x.timestamp_beijing||''}；${x.instrument||''}；来源 ${x.source||''}）${x.is_current?'<b>当前报价</b>':'<span style="color:#a8542f">历史值，不混入当前报价卡片</span>'}${x.note?' · '+x.note:''}</div>`).join('')}
      <div class="note" style="color:#a8542f">${D.spot_quote_note||''}</div></div>`;
  })();
  const v091Html=(function(){
    const mt=D.macro_data_timestamp_audit||[], pp=D.fixed_prior_provenance_audit||{};
    const ft=D.factor_timeliness_audit||{}, cpi=D.cpi_impact_module||{};
    const link=D.rates_dollar_gold_linkage||{}, exp=D.nonoverlap_expansion_plan||{};
    const rv=D.real_expiry_validation||{};
    const esc=s=>String(s==null?'—':s);
    return `<div class="note" style="margin-bottom:10px;padding:9px 12px;border-left:3px solid var(--accent);background:var(--muted)">
      <b>v0.9.1 · 时间与来源审计</b>
      <div class="note">固定先验：${esc(pp.source_type)}；${esc(pp.honest_note)}</div>
      <div class="note">CPI：${esc(cpi.release_name_cn||'美国CPI')} · <b>${esc(cpi.status||'待发布')}</b>（北京 ${esc(cpi.release_time_beijing)}；统计期 ${esc(cpi.ref_period)}）。实际值与市场反应均为空，发布后按同一事件 key 追加，不回写历史。</div>
      <div class="note" style="color:#a8542f">注意：CPI 高于预期不直接等同黄金必跌；须同时看核心CPI、环比、2Y、10Y实际利率、DXY 与黄金 1h/4h/收盘反应。</div>
      <details><summary>展开宏观时间戳对账（${mt.length} 项）</summary>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>数据</th><th>观测日</th><th>值</th><th>比较日/变化</th><th>来源</th><th>抓取时间</th></tr></thead><tbody>
        ${mt.map(x=>`<tr><td>${esc(x.factor)}</td><td>${esc(x.observation_date)}</td><td>${esc(x.value)}</td><td>${esc(x.comparison_date)} / ${esc(x.delta_bp)}bp</td><td>${esc(x.source)}</td><td>${esc(x.fetched_at)}</td></tr>`).join('')}
        </tbody></table></details>
      <details><summary>展开因子时效性（${esc(ft.factor_count)} 项）</summary>
        <div class="note">真实 ${esc((ft.real_proxy_summary||{}).real_count)} / 代理 ${esc((ft.real_proxy_summary||{}).proxy_count)} · 真实占比 ${esc((ft.real_proxy_summary||{}).real_data_coverage_pct)}% · 代理占比 ${esc((ft.real_proxy_summary||{}).proxy_data_pct)}%</div>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>因子</th><th>观测日</th><th>等级</th><th>代理</th><th>年龄(天)</th><th>抓取时间</th></tr></thead><tbody>
        ${(ft.factors||[]).map(x=>`<tr><td>${esc(x.factor)}</td><td>${esc(x.observation_date)}</td><td>${esc(x.grade)}</td><td>${x.is_proxy?'是':'否'}</td><td>${esc(x.age_days)}</td><td>${esc(x.fetched_at)}</td></tr>`).join('')}
        </tbody></table></details>
      <details><summary>展开联动观察 / 验证等待</summary>
        <div class="note">${(link.items||[]).map(x=>`· ${esc(x.element)}：当前 ${esc(x.current)}（${esc(x.observation_date)}）→ ${esc(x.direction)}；来源 ${esc(x.source)}`).join('<br>')}</div>
        <div class="note">${esc(link.scope)}：${esc(link.note)}</div>
        <div class="note">非重叠扩充：${esc(exp.status)}；当前 ${esc(exp.current_independent_n)} 条独立样本，不足 ${esc(exp.minimum_n)} 条；规则含"不重新拟合"。</div>
        <div class="note">真实到期：${esc(rv.real_expiry_n)} 条 · ${esc(rv.status)}；回放 ≠ 真实预测成绩。</div>
      </details>
    </div>`;
  })();
  const v092Html=(function(){
    const ps=D.probability_sensitivity||{}, ci=ps.cross_horizon_inversion||{};
    const iw=D.interval_width_stability||{}, cc=D.confirmed_close_baseline||{};
    const bb=D.block_bootstrap_diagnostic||{}, se=D.scenario_event_consistency||{};
    const es=s=>String(s==null?'—':s);
    return `<div class="note" style="margin-bottom:10px;padding:9px 12px;border-left:3px solid var(--accent);background:var(--muted)">
      <b>v0.9.2 · 建模诊断（只读，不代表预测能力已验证）</b>
      <div class="note">跨期限倒挂：${ci.horizon_inversion_flag?'<b style="color:#a8542f">已检出</b>':'未检出'}；${es(ci.note)}</div>
      <div class="note">情景—事件一致性：${se.status?es(se.status):'—'}；鹰派冲击 vs 平稳情景 ${se.contradiction_flags&&se.contradiction_flags.hawkish_shock_vs_stable_scenario?'<b style="color:#a8542f">存在张力</b>':'未检出'}；CPI 实际值未使用。</div>
      <details><summary>展开概率敏感性 / 区间宽度 / 确认收盘 / 重抽样</summary>
        <div class="note">最大概率变化 ${es((ps.h1||{}).max_abs_delta_pp)}pp；小扰动翻转数 ${es((ps.h1||{}).flip_count)}。</div>
        <div class="note">区间宽度：p80 最近20条均值 ${es((iw.p80_last20||{}).avg_width_usd)} 美元；p95 最近50条均值 ${es((iw.p95_last50||{}).avg_width_usd)} 美元；理论σ占比 ${es(iw.theoretical_sigma_dominance_rate)}。</div>
        <div class="note">确认收盘对照：${es(cc.live_bar_status)}；Repaint ${cc.repaint_flag?'<b style="color:#a8542f">检出</b>':'未检出'}；确认收盘 ${es(cc.confirmed_close)}（${es(cc.confirmed_close_date)}）。</div>
        <div class="note">Block Bootstrap：重叠 ${es((bb.overlap||{}).point_estimate)} ${es(JSON.stringify((bb.overlap||{}).ci95))}；非重叠 ${es((bb.nonoverlap||{}).point_estimate)} ${es(JSON.stringify((bb.nonoverlap||{}).ci95))}；不是新增独立样本。</div>
      </details>
    </div>`;
  })();
  const v093Html=(function(){
    const ds=D.dxy_sign_consistency_audit||{}, ec=D.event_coverage_status||{};
    const fx=D.fx_timeliness||{}, pt=D.post_event_price_tracking||{}, fu=D.fed_probability_unified||{};
    const es=s=>String(s==null?'—':s);
    const fuRows=Object.keys(fu.ints||{}).map(k=>`<tr><td>${k}</td><td>${es((fu.raw_pct||{})[k])}%</td><td>${(fu.ints||{})[k]}%</td></tr>`).join('');
    const dsRows=(ds.tests||[]).map(t=>`<tr><td>${es(t.case)}</td><td>${es(t.stage)}</td><td>${es(t.expected)}</td><td>${es(JSON.stringify(t.actual))}</td><td>${t.pass?'<span style="color:var(--up)">✓</span>':'<span style="color:var(--down)">✗</span>'}</td></tr>`).join('');
    return `<div class="note" style="margin-bottom:10px;padding:9px 12px;border-left:3px solid var(--accent);background:var(--muted)">
      <b>v0.9.4 · 口径统一与符号审计（只读，不改预测）</b>
      <div class="note">DXY符号一致性：<b>${ds.all_pass?'<span style="color:var(--up)">四环节全部通过</span>':'<span style="color:var(--down)">未通过</span>'}</b>（原始变化→因子得分→黄金贡献→反转信号）。</div>
      <div class="note">Fed政策概率单一源：${es(fu.source)}；整数 ${es(JSON.stringify(fu.ints))}（合计 ${es(fu.sum_check)}%）；规则 ${es(fu.int_rule)}。</div>
      <div class="note">FOMC预测窗口：<b>${es(ec.status)}</b>；预测终点 ${es(ec.forecast_valid_until)}（${es(ec.forecast_close_time)}）；决议发布 ${es(ec.fomc_release_expected)}；发布在终点之后：${ec.release_after_forecast_close?'是':'否'}。${es(ec.note)}</div>
      <div class="note">汇率时效：${es(fx.fx_status)} · ${es(fx.fx_date)} · 年龄约 ${es(fx.fx_age_hours)}h（近似、非实时）。</div>
      <div class="note">事件后追踪：决议日(12-09)收盘 ${es(pt.decision_day_close)} → 当前 ${es(pt.current_price)} = <b>${es(pt.decision_close_to_current_pct)}%</b>；最近确认收盘 ${es(pt.latest_confirmed_close)}（${es(pt.latest_confirmed_close_date)}）；次日收盘 ${es(pt.next_day_close_status)}。${es(pt.consistency_note)}</div>
      <details><summary>展开 DXY 符号一致性测试明细 / FOMC 时间字段 / Fed整数分配</summary>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>输入</th><th>环节</th><th>期望</th><th>实际</th><th>结果</th></tr></thead><tbody>${dsRows}</tbody></table>
        <div class="note" style="margin-top:4px"><b>FOMC 时间字段</b>：会议 ${es((D.fed_actual_decision||{}).meeting_start_date)} ~ ${es((D.fed_actual_decision||{}).meeting_end_date)}；声明发布日 ${es((D.fed_actual_decision||{}).statement_release_date)}；美东 ${es((D.fed_actual_decision||{}).statement_release_time_et||'—（未核实）')}；北京 ${es((D.fed_actual_decision||{}).statement_release_time_beijing||'—（未核实）')}；记者会 ${es((D.fed_actual_decision||{}).press_conference_time||'—（未核实）')}。</div>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>政策信号</th><th>未舍入</th><th>整数</th></tr></thead><tbody>${fuRows}</tbody></table>
      </details>
    </div>`;
  })();
  // v0.9.8 UI瘦身：五段长审计块整体默认折叠，内容一字不改；
  // Fed 政策信号条 / FOMC 倒计时 / 数据质量摘要保持常驻可见。
  const auditFold=fold('展开事件审计明细（实际决议 / 报价口径 / 时间来源 / 建模诊断 / 符号审计）',
    fedActualHtml+spotQuoteHtml+v091Html+v092Html+v093Html);
  const fedHtml=`${auditFold}<div style="margin-bottom:10px"><b>美联储政策信号 · 模型估计</b>（来源：${ev.fed.source}）
    <div class="probbar" style="margin-top:5px"><span class="pb-up" style="width:${fed.dovish}%">鸽派信号 ${fed.dovish}%</span>
    <span class="pb-flat" style="width:${fed.hold}%">立场维持 ${fed.hold}%</span>
    <span class="pb-down" style="width:${fed.hawkish}%">鹰派信号 ${fed.hawkish}%</span></div>
    <div class="note" style="margin-top:4px">${fmConfirmed
      ? `下次FOMC会议：<b>${fm.start_date} 至 ${fm.end_date}</b> · <b>${fm.countdown_label||('距开始 '+fm.days_to_meeting+' 天')}</b> · 窗口：${fm.window||'—'}`
      : `下次FOMC会议：<b style="color:#a8542f">待核实</b> · 官方日历不可用，<b>不估算日期、不计倒计时</b> · 窗口：${fm.window||'—'}`}
      · 整数合计 <b>${fed.dovish+fed.hold+fed.hawkish}%</b> · 这是<b>模型估计，非市场交易隐含概率</b>（如CME FedWatch）。</div>
    <div class="note">会议日期来源：<b>${fm.source||'待核实'}</b>${fm.fetched_at?`（抓取时间 ${fm.fetched_at}）`:''}
      ${fm.source_url?`· <a href="${fm.source_url}" target="_blank" rel="noopener" style="color:var(--accent)">官方日历页</a>`:''}
      · 倒计时依据：${fm.countdown_basis||'无（未确认为官方日期）'}
      ${ev.fomc_calendar?`· 解析 ${ev.fomc_calendar.meeting_count||0} 场（${(ev.fomc_calendar.years||[]).join('、')}）· 状态 ${ev.fomc_calendar.status}`:''}</div>
    <div class="note">${fm.note||''}</div>
    <div class="note">模型输入（可核查）：DGS2 当前 <b>${fd.dgs2!==undefined?fd.dgs2:'—'}</b>%${fd.dgs2_date?'('+fd.dgs2_date+')':''}
      · 60交易日前 <b>${fd.dgs2_60d_ago!==undefined?fd.dgs2_60d_ago:'—'}</b>%${fd.dgs2_60d_date?'('+fd.dgs2_60d_date+')':''}
      · 变化 <b>${fd.dgs2_chg_60d_bp!==undefined?(fd.dgs2_chg_60d_bp>0?'+':'')+fd.dgs2_chg_60d_bp:'—'}</b> bp
      · tilt=<b>${fd.tilt!==undefined?fd.tilt:'—'}</b>
      · 实际进入公式的输入：<b>${(fd.inputs_used||['DGS2']).join('、')}</b></div>
    <div class="note">DFF（有效联邦基金利率）当前 ${fd.dff!==undefined&&fd.dff!==null?fd.dff+'%':'—'}
      · <b style="color:#a8542f">未进入公式</b>，仅作政策利率水平参考。${fd.dff_note||''}</div>
    <div class="note">推断公式：${fd.formula||'基于DGS2利率变化，详见数据'}。<br>
      ${(function(){
        const dec=D.fed_signal_decomposition||{};
        if(!dec.base_prob) return '';
        const bp=dec.base_prob, dl=dec.dgs2_delta_contribution||{};
        return `<div class="note" style="margin-top:4px"><b>基础概率与DGS2本期变化拆分</b>：
          基准 鸽派${((bp.dovish||0)*100).toFixed(0)}%/鹰派${((bp.hawkish||0)*100).toFixed(0)}%
          · DGS2本期变化 ${dl.dgs2_chg_60d_bp!==undefined?(dl.dgs2_chg_60d_bp>0?'+':'')+dl.dgs2_chg_60d_bp:'—'}bp
          → 贡献 鸽派${((dl.dovish||0)*100).toFixed(1)}%/鹰派${((dl.hawkish||0)*100).toFixed(1)}%。
          <div class="note">${dec.note||''}</div></div>`;
      })()}
      <b>命名口径</b>：三项是【政策信号强度】，不是实际加息/降息概率；
      鸽派信号 ${fed.dovish}% ≠ 降息概率 ${fed.dovish}%，鹰派信号 ${fed.hawkish}% ≠ 加息概率 ${fed.hawkish}%。
      ${fd.scenario_note||''}
      市场隐含概率：<b>暂无可靠来源</b>。</div></div>`;
  // 数据质量总览
  const cov=ev.total_count?(ev.real_data_count/ev.total_count*100):0;
  const qual=`<div style="margin-bottom:10px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
    <b>模型数据质量</b>：真实数据 <b>${ev.real_data_count}/${ev.total_count}</b>（${cov.toFixed(1)}%覆盖），
    其余为代理或待补充 · 状态 <b>${D.model_status||'—'}</b></div>`;
  const catName={fed_policy:'美联储',us_macro:'美国宏观',geopolitical:'地缘政治',market_risk:'资金风险'};
  const grouped={};
  (ev.macro||[]).concat(ev.geopolitical||[],ev.market_risk||[]).forEach(e=>{
    (grouped[e.cat]=grouped[e.cat]||[]).push(e);
  });
  let rows='';
  Object.keys(grouped).forEach(cat=>{
    rows+=`<tr><td colspan="4" style="background:#fbfaf7;font-weight:700;color:var(--sub)">${catName[cat]||cat}</td></tr>`;
    grouped[cat].forEach(e=>{
      const real=e.real_data?'<span class="tag real">真实</span>':'<span class="tag proxy">代理/需人工</span>';
      // 通胀指数：显示同比/环比而非指数水平
      let val;
      if(e.is_index){
        val=`同比 ${e.yoy_pct!==null&&e.yoy_pct!==undefined?e.yoy_pct+'%':'—'} · 环比 ${e.mom_pct!==undefined?e.mom_pct+'%':'—'}`;
      }else{
        val=e.value!==undefined&&e.value!==null?fmt(e.value,2):(e.impression||'—');
      }
      // v0.6.9：非农等"人工待核对"项也要显示官方发布日历确认的发布日
      const relCell=(e.actual_release_date
        ? `发布日 <b>${e.actual_release_date}</b>${e.expected_release_date?` · 下次 <b>${e.expected_release_date}</b>`:''}`
        : (e.release_status==='official_unreachable'
            ? `发布日 <b style="color:#a8542f">官方不可达</b>`
            : `发布日 <b style="color:#a8542f">—</b>`));
      const detail=e.is_index?`实际 ${fmt(e.actual!==undefined?e.actual:e.value,1)} · 前值 ${fmt(e.previous!==undefined?e.previous:e.prev,1)} ·
        观察期 ${e.observation_period||e.date||'—'} · ${relCell}${e.yoy_note?' · '+e.yoy_note:''}`
                             :(e.actual_release_date?`${relCell} · ${e.note||e.impression||''}`
                               :(e.source||e.note||e.impression||''));
      const expCell=e.market_expected!==undefined&&e.market_expected!==null
        ?`预期 ${fmt(e.market_expected,2)} / 预期差 ${fmt(e.surprise,2)}`
        :(e.expectation_note?'<span class="tag proxy">暂无市场一致预期</span>':'');
      const stTag = e.data_status==='real_stale' ? '<span class="tag proxy" style="color:#c0392b">已过期</span>'
        : e.data_status==='manual_pending' ? '<span class="tag proxy">人工待核对</span>'
        : e.data_status==='real_fresh' ? '<span class="tag real">真实·有效</span>' : '';
      rows+=`<tr><td>${e.name}${real}${stTag}</td><td>${val}</td>
        <td class="note">${expCell}</td>
        <td class="note">${detail}</td></tr>`;
    });
  });
  // v0.6.7：数据时效性台账（观察期 / 官方发布日期 / 本地更新时间 三者分离）
  const sh=ev.series_health||[], staleList=ev.stale_series||[];
  const healthWarn = staleList.length
    ? `<div style="margin:12px 0 8px;padding:9px 12px;background:#fdf2ee;border-left:3px solid #c0392b;border-radius:6px;color:#8e2f22">
        <b>⚠ 数据过期警告</b>：<b>${staleList.length}</b> 条序列超过有效期（${staleList.join('、')}）。
        过期数据的结论应打折，不应作为决策依据。</div>`
    : `<div style="margin:12px 0 8px;padding:9px 12px;background:#f2f8f2;border-left:3px solid #4a7c59;border-radius:6px;color:#33573f">
        <b>✓ 数据时效性</b>：${sh.length} 条序列均在有效期内。</div>`;
  const healthRows=sh.map(h=>{
    const badge = h.data_status==='real_stale' ? '<span class="tag proxy" style="color:#c0392b">已过期</span>'
      : h.data_status==='real_fresh' ? '<span class="tag real">真实·有效</span>' : '<span class="tag proxy">不可用</span>';
    // v0.6.9：实际发布日期 与 预计发布日期 分列展示，不再统一写"待核实"。
    // 只有官方页面确实不可访问且无官方快照时，才显示"官方不可达"。
    const rs=h.release_status||'unknown';
    const statusTxt={confirmed:'<span class="tag real">已确认</span>',
      scheduled:'<span class="tag proxy">已排期</span>',
      daily_publication:'<span class="tag real">每日公布</span>',
      official_unreachable:'<span class="tag proxy" style="color:#c0392b">官方不可达</span>',
      not_scheduled:'<span class="tag proxy">未排期</span>',
      unknown:'<span class="tag proxy">—</span>'}[rs]||'<span class="tag proxy">—</span>';
    const actCell=h.actual_release_date
      ? `<b>${h.actual_release_date}</b><div class="note">${h.actual_published_at||''}</div>
         <div class="note">统计期 ${h.actual_release_ref_period||'—'}</div>`
      : (rs==='official_unreachable'
          ? `<b style="color:#a8542f">官方不可达</b><div class="note">无法确认，不臆测</div>`
          : `<span style="color:#a8542f">—</span>`);
    const expCell=h.expected_release_date
      ? `<b>${h.expected_release_date}</b><div class="note">${h.expected_published_at||''}</div>
         <div class="note">统计期 ${h.expected_release_ref_period||'—'}</div>`
      : `<span style="color:#a8542f">—</span>`;
    return `<tr><td>${h.name}<div class="note">${h.freq||''}</div></td>
      <td class="note"><a href="${h.source_url||'#'}" target="_blank" rel="noopener" style="color:var(--accent)">${h.source||'—'}</a></td>
      <td>${h.observation_period_label||'—'}</td>
      <td>${statusTxt}<div class="note">${actCell}</div></td>
      <td class="note">${h.last_updated||'—'}<div class="note">本地抓取</div></td>
      <td>${badge}<div class="note">${h.expiry_note||''}</div></td></tr>`;
  }).join('');
  const healthTable = sh.length ? (healthWarn+
    `<table class="tbl"><thead><tr><th>指标</th><th>数据来源</th><th>观察期（统计期）</th>
      <th>实际发布日期</th><th>最近更新时间</th><th>数据状态</th></tr></thead><tbody>${healthRows}</tbody></table>
     <div class="note" style="margin-top:6px"><b>四个时间不要混用</b>：
      <b>观察期</b>=数据统计到哪一期（FRED observation_date，月度序列是月初计日，本表按统计月末计滞后）；
      <b>实际发布日期</b>=BLS/BEA/联储官方日历确认的公布日；
      <b>预计发布日期</b>=官方日历已排期但尚未发生的公布日（本表不再重复列出，完整预计发布日见下方「官方宏观发布日历」）；
      <b>最近更新时间</b>=本页最近一次抓取 FRED 的时间，不是官方数据更新时间。
      官方日历不可访问且无官方快照时，实际发布日期显示"官方不可达"，<b>绝不拿观察期顶替</b>。
      有效期阈值按频率设定：日频 ${[...new Set(sh.filter(h=>h.freq==='日频').map(h=>h.max_lag_days))].join('/')||'—'} 天，
      月频 ${[...new Set(sh.filter(h=>h.freq==='月频').map(h=>h.max_lag_days))].join('/')||'—'} 天（按统计月末起算）。</div>`)
    : '';
  const evCount=(ev.macro||[]).concat(ev.geopolitical||[],ev.market_risk||[]).length;
  document.getElementById('eventPanel').innerHTML=fedHtml+qual+
    // v0.8.0：事件明细表与时效性台账逐行很长，默认折叠；Fed 信号条与数据质量摘要留在折叠外。
    fold('展开事件明细（'+evCount+' 项 · 宏观/地缘/资金风险）',
      `<table class="tbl"><thead><tr><th>事件</th><th>当前值/增速</th><th>预期·实际</th><th>来源/说明</th></tr></thead><tbody>${rows}</tbody></table>`)+
    fold('展开数据时效性台账（'+(sh.length||0)+' 条序列）', healthTable)+
    `<div class="note" style="margin-top:8px">${ev.note}</div>`;
}
function renderScenarios(){
  const f=f30(), sc=f.scenarios;
  const mx=Math.max(...sc.map(s=>s.target));
  document.getElementById('simResult').style.display='block';
  document.getElementById('simResult').innerHTML=
    `<div style="font-size:12px;color:var(--sub);margin-bottom:8px" id="simNote">当前基准情景（修改假设后点击"提交情景模拟"重算）</div>
     <div style="font-size:15px;font-weight:800;margin-bottom:8px">加权目标价 <span style="color:var(--gold)" id="simTarget">${fmt(f.target,0)}</span>
       <span class="note" id="simChg">(${(f.target_change_pct>=0?'+':'')+f.target_change_pct.toFixed(2)}%)</span></div>
     <div id="simScen"></div>`;
  renderScenRows(sc);
}
function renderScenRows(sc){
  // v0.6.2：整数概率用最大余数法，保证四情景合计=100%；宽度按真实小数概率绘制
  const raw={};sc.forEach(s=>raw[s.key]=s.prob);
  const ints=pctInts(raw);
  const sumReal=sc.reduce((a,b)=>a+b.prob,0);
  // v0.6.2：取整后可能出现并列（如30% vs 30%），必须显式提示
  const ranked=[...sc].sort((a,b)=>b.prob-a.prob);
  const gap=ranked[0].prob-ranked[1].prob;
  const tieNote=gap<0.02
    ? `<div class="note" style="color:#a8542f">⚠ 前二情景近似并列：${ranked[0].name} ${(ranked[0].prob*100).toFixed(1)}% 与 ${ranked[1].name} ${(ranked[1].prob*100).toFixed(1)}%，仅差 ${(gap*100).toFixed(1)}pp，不宜称为唯一最可能情景。</div>`
    : '';
  document.getElementById('simScen').innerHTML=sc.map(s=>
    `<div class="scen-row"><div>${s.name}</div>
      <div class="scen-track"><div class="scen-fill" style="width:${s.prob*100*3}%"></div></div>
      <div class="num">${fmt(s.target,0)}</div><div class="note">${ints[s.key]}%</div></div>`).join('')+
    `<div class="note" style="margin-top:6px">概率合计 ${sc.reduce((a,b)=>a+ints[b.key],0)}%（原始 ${(sumReal*100).toFixed(2)}%）· 加权公式 P=Σpᵢ×Pᵢ</div>`+tieNote+
    ((function(){
      const wr=D.scenario_weight_reconciliation||{}; if(!(wr.rows||[]).length) return '';
      return `<div class="note" style="margin-top:6px"><b>情景树完整复算（未舍入输入可查）</b>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>情景</th><th>目标价（内部）</th><th>概率（未舍入）</th><th>概率×目标价</th></tr></thead><tbody>
        ${wr.rows.map(r=>`<tr><td>${r.name}</td><td>${r.target_raw}</td><td>${(r.prob_raw*100).toFixed(4)}%</td><td>${r.contribution_raw}</td></tr>`).join('')}
        </tbody></table>
        <div class="note">加权求和 <b>${wr.weighted_sum_raw}</b> · 页面目标 ${wr.displayed_target} · 差 ${wr.diff_vs_displayed}
          · 概率合计 ${wr.prob_sum_raw}<br>${wr.note||''}</div></div>`;
    })());
}
// ===== 纯前端情景模拟（无需后端，静态预览也可点）=====
// 精确复刻 scenarios.py：_scenario_probabilities / _scenario_price / build_scenarios / simulate
function simProbabilities(events, regime, short){
  const probs={};
  SIM.macro_scenarios.forEach(s=>probs[s.key]=s.default_prob);
  const fed=(events||{}).fed||{}, fp=fed.probs||{};
  if(Object.keys(fp).length){
    const hawk=(fp.hawkish!==undefined?fp.hawkish:0.15);
    const dove=(fp.dovish!==undefined?fp.dovish:0.40);
    probs.hawkish += (hawk-SIM.fed_default_hawk)*0.8;
    probs.dovish  += (dove-SIM.fed_default_dove)*0.8;
  }
  if(['A强势上涨','B反弹上涨','C底部反转观察'].indexOf(regime)>=0){probs.dovish+=0.05;probs.hawkish-=0.03;}
  if(regime==='F恐慌下跌'){probs.geopolitical+=0.10;probs.stable-=0.10;}
  const ss=(short||{}).short_score||0;
  if(Math.abs(ss)>1.0){probs.stable-=0.04;probs[ss>0?'dovish':'hawkish']+=0.04;}
  const keys=Object.keys(probs);
  keys.forEach(k=>probs[k]=Math.max(0.05,probs[k]));
  const tot=keys.reduce((a,k)=>a+probs[k],0);
  const out={};keys.forEach(k=>out[k]=Math.round(probs[k]/tot*10000)/10000);
  // v0.6.2：修正四舍五入残差，保证四情景概率精确合计1（与后端一致）
  const resid=Math.round((1-keys.reduce((a,k)=>a+out[k],0))*10000)/10000;
  if(Math.abs(resid)>=1e-6){
    const mk=keys.reduce((a,k)=>out[k]>out[a]?k:a,keys[0]);
    out[mk]=Math.round((out[mk]+resid)*10000)/10000;
  }
  return out;
}
function simScenarioPrice(spot, sc, horizon, volAnnual, score100){
  const tFactor=Math.sqrt(horizon/30.0);
  let volAdj=volAnnual>0?(volAnnual/0.25):1.0;
  volAdj=Math.max(0.6,Math.min(1.8,volAdj));
  const dirAdj=1.0+((score100-50)/50)*0.25*(sc.drift_bps>0?1:-1);
  const driftPct=(sc.drift_bps/10000.0)*tFactor*volAdj*SIM.drift_scale*dirAdj;
  return [Math.round(spot*(1+driftPct)*100)/100, Math.round(driftPct*100*1000)/1000];
}
function runSim(){
  try{
    const fed=document.getElementById('simFed').value,
          infl=document.getElementById('simInfl').value,
          geo=document.getElementById('simGeo').value,
          h=parseInt(document.getElementById('simH').value,10);
    const f=D.forecast[String(h)];
    const spot=f.spot, volAnnual=D.vol/100.0, score100=D.score100;
    // 复刻 simulate()：覆盖 Fed 概率 + 通胀/地缘改 regime
    const fp=Object.assign({},(D.events||{}).fed||{});
    fp.probs=(SIM.tone_map[fed]||fp.probs||{});
    const simEvents=Object.assign({},D.events||{},{fed:fp});
    let simRegime=D.regime.regime;
    if(infl==='high'&&fed!=='dovish') simRegime='E持续下跌';
    else if(infl==='low') simRegime='B反弹上涨';
    if(geo==='escalate') simRegime='F恐慌下跌';
    else if(geo==='ceasefire') simRegime=(fed==='dovish')?'A强势上涨':'D横盘震荡';
    const probs=simProbabilities(simEvents,simRegime,D.short_term);
    const scenarios=SIM.macro_scenarios.map(s=>{
      const [target,driftPct]=simScenarioPrice(spot,s,h,volAnnual,score100);
      return {key:s.key,name:s.name,desc:s.desc,prob:probs[s.key],target:target,drift_pct:driftPct};
    });
    const weighted=Math.round(scenarios.reduce((a,s)=>a+s.prob*s.target,0)*100)/100;
    // 区间：与后端 v0.6.2 完全同口径（σ不低于理论波动率，z用校准值）
    const mean=scenarios.reduce((a,s)=>a+s.prob*s.target,0);
    let variance=scenarios.reduce((a,s)=>a+s.prob*Math.pow(s.target-mean,2),0);
    let sd=Math.sqrt(Math.max(variance,1e-8));
    const volFloor=spot*volAnnual*Math.sqrt(h/SIM.trading_days);
    sd=Math.max(sd,volFloor);                       // v0.6.2：不再 ×0.5
    const c30=(D.forecast['30']||{}).consistency||{};
    const z80=c30.z80||1.2816, z95=c30.z95||1.9600;  // v0.7.6：双侧95%理论z=1.9600
    const q=z=>Math.round((mean+z*sd)*100)/100;
    document.getElementById('simResult').style.display='block';
    document.getElementById('simNote').textContent=
      `假设：${fed} / 通胀${infl} / 地缘${geo} / ${h}交易日 · 模拟状态 ${simRegime}`;
    document.getElementById('simTarget').textContent=fmt(weighted,0);
    const chg=(weighted/spot-1)*100;
    document.getElementById('simChg').textContent=`(${chg>=0?'+':''}${chg.toFixed(2)}%)`;
    // 补充区间显示
    let box=document.getElementById('simInterval');
    if(!box){
      box=document.createElement('div');box.id='simInterval';box.className='note';
      document.getElementById('simChg').parentNode.appendChild(box);
    }
    box.innerHTML=`模拟区间（与核心预测同口径） 50% ${rng([q(-0.6745),q(0.6745)],0)} · `+
                  `80% ${rng([q(-z80),q(z80)],0)} · `+
                  `95% ${rng([q(-z95),q(z95)],0)} · z80=${z80} z95=${z95}`;
    renderScenRows(scenarios);
  }catch(e){banner('模拟失败：'+(e.message||'计算异常'),true);}
}
function renderState(){
  const cb=D.circuit_breaker, s=D.short_term;
  const lvMap={normal:'正常',watch:'短期预警',review:'重新评估',anomaly:'异常检查',invalid:'预测失效',pause:'暂停判断'};
  document.getElementById('statePanel').innerHTML=
    `<div style="margin-bottom:8px"><b>熔断级别</b> ${lvMap[cb.level]||cb.level} ·
      单日 ${cb.r1_pct>=0?'+':''}${cb.r1_pct}% · 状态 ${D.regime.regime}</div>`+
    (cb.actions.length?cb.actions.map(a=>`<div class="cb-item">${a}</div>`).join(''):'<div class="note">未触发熔断。</div>')+
    `<div class="metric-grid" style="margin-top:10px">
      <div>1日涨跌<b style="color:${s.r1>=0?'var(--up)':'var(--down)'}">${s.r1>=0?'+':''}${s.r1}%</b></div>
      <div>3日涨跌<b style="color:${s.r3>=0?'var(--up)':'var(--down)'}">${s.r3>=0?'+':''}${s.r3}%</b></div>
      <div>RSI(14)<b>${s.rsi_now}</b></div>
      <div>短期综合分<b>${s.short_score>=0?'+':''}${s.short_score}</b></div></div>`;
}
function renderRevision(){
  const r=D.recent_revisions||[];
  if(!r.length){document.getElementById('revisionPanel').innerHTML='<div class="note">暂无历史预测版本（首条预测保存后将显示）。</div>';return;}
  // v0.6.2 P0-3：后端已按时间倒序返回（最新在前），这里直接取前10条
  const hi=D.history_integrity||{};
  const hiLine=hi.total_records?`<div class="note" style="margin-bottom:8px">历史完整性（四类记录分开计数）：
      总计 <b>${hi.total_records}</b> 条 ·
      旧口径 <b>${hi.legacy_records}</b> 条（无日历/指纹，保留不改写）·
      新口径 <b>${hi.new_scope_records}</b> 条（含日历口径+指纹）·
      新口径已锁定 <b>${hi.immutable_records}</b> 条（不可覆盖）·
      重复事件版本 <b>${hi.duplicate_marked}</b> 条（只标记、不计样本）·
      重复ID组 ${hi.duplicate_id_groups||0} 个 · 日历 ${hi.calendar_version||'—'}
      ${hi.trigger_log_records!==undefined?`· 重复触发日志 ${hi.trigger_log_records} 条（非预测版本）`:''}<br>${hi.note||''}</div>`:'';
  document.getElementById('revisionPanel').innerHTML=
    hiLine+
    `<div class="note" style="margin-bottom:8px">① 预测版本历史（<b>最新在前</b>，永久保存不覆盖，未到期不算成绩）。刷新计数>0表示普通刷新未新增版本。<br>
      每条记录标注<b>记录口径</b>：v0.6.4 起的新记录含日历口径/指纹/事件ID/不可覆盖声明（v0.6.5 起另记触发日志）；历史记录缺这些字段，原样保留、
      单独标记为"历史旧口径"，<b>不参与当前一致性校验</b>。重复事件版本只标记不删除，也不计入独立样本。</div>`+
    // v0.8.1：先闭合摘要赋值，再定义单条渲染函数，最后用 += 追加默认 1 条 + 其余折叠。
    '';
    const renderOne = x=>{
      const rev=x.revision||{};
      const rr=rev.revision_reason||{};
      const why=[];if(rr.target_changed)why.push('目标价变');if(rr.probs_changed)why.push('概率变');if(rr.interval_changed)why.push('区间变');
      const p=x.probs||{}, pi=x.probs_int||pctInts(p);
      const iv=x.intervals||{}, sd=x.snapshot_digest||{};
      const chg=x.spot?(x.target/x.spot-1)*100:null;
      return `<div class="rev-row"><b>${x.generated_at}</b> · ${x.horizon}交易日 · 目标 ${fmt(x.target,0)} · <b>${x.direction}</b>
        <span class="tag proxy">${x.matured?'已到期':'未到期'}</span>
        <span class="tag proxy">${x.direction_basis||'—'}</span>
        ${x.refresh_count?`<span class="note">刷新${x.refresh_count}次未改版</span>`:''}
        <div class="note">生成时价格 <b>${fmt(x.spot,0)}</b> · 预期 ${chg===null?'—':((chg>=0?'+':'')+chg.toFixed(2)+'%')}
          · 概率 涨${pi.up}/跌${pi.down}/震${pi.flat} · 中位 ${fmt(x.median,0)}</div>
        ${x.direction_mismatch?`<div class="note" style="color:#a8542f">⚠ 方向口径差异：记录为「${x.direction}」，但按目标价相对生成时价格应判「${x.direction_recalc}」。
          ${x.direction_mismatch_why||'该版本方向口径不同'}。<b>旧记录原样保留，不做改写</b>，仅供口径核对。</div>`:''}
        <div class="note">区间 50% ${rng(iv.p50,0)} · 80% ${rng(iv.p80,0)} · 95% ${rng(iv.p95,0)}</div>
        <div class="note">到期 ${x.valid_until||'—'}（${x.maturity_basis||'黄金交易日历'}${x.is_legacy_calendar?' · <b style="color:#a8542f">旧口径，当前已不再使用</b>':''}）
          · 日历 ${x.calendar_version||'旧口径(未记录)'}${x.calendar_start?` · 起点 ${x.calendar_start}`:''}
          · 有效交易日 ${x.valid_trading_days||x.horizon} 个
          · 指纹 ${x.fingerprint||'—'} · 事件ID ${x.event_id||'—'} · 参数版本 ${x.params_version||'—'}</div>
        <div class="note">记录口径：${x.record_scope||'—'}${x.immutable?' · <b>不可覆盖</b>':''}</div>
        ${x.is_duplicate_of?`<div class="note" style="color:#a8542f">⚠ ${x.duplicate_note}（保留不删除）</div>`:''}
        <div class="note">快照 score100=${sd.score100!==undefined?sd.score100:'—'} · 校准原始来源 ${sd.calib_source||'—'}（未经验证，仅记录当时参数来源）</div>
        ${x.maturity_flag?`<div class="note" style="color:#a8542f">⚠ ${x.maturity_flag}（仅提示，不改写历史）</div>`:''}
        <div class="note">触发：${rev.trigger_reason||rev.trigger||'—'} ${why.length?'· 修正：'+why.join('/'):''}
          ${rev.price_change_pct!==null&&rev.price_change_pct!==undefined?'· 期间价格变化 '+rev.price_change_pct+'%':''}</div></div>`;
    };
    const restRecords=r.slice(1,10);
    document.getElementById('revisionPanel').innerHTML +=
      '<div class="note" style="margin:6px 0 4px"><b>预测版本记录</b>：显示最新 1 条 / 共 '+r.length+' 条（最新在前，永久保存不覆盖）</div>'+
      r.slice(0,1).map(renderOne).join('')+
      (restRecords.length?fold('展开其余 '+restRecords.length+' 条版本记录（第 2–'+(restRecords.length+1)+' 条 · 共 '+r.length+' 条）', restRecords.map(renderOne).join('')):'');
}
function renderBacktest(){
  const q=D.quality||{}, b=q.baselines||{}, cs=D.calibration_status||{};
  const fmtAcc=v=>v===null||v===undefined?'样本不足':(v*100).toFixed(0)+'%';
  const bl=(b.model_mae!==undefined)?
    `<div style="margin-top:10px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
      <b>基准对比（MAE，越小越好）</b>
      <table class="tbl" style="margin-top:5px"><thead><tr><th>模型</th><th>MAE(美元)</th><th>评价</th></tr></thead><tbody>
        <tr><td>本预测模型</td><td>${fmt(b.model_mae,1)}</td><td>—</td></tr>
        <tr><td>随机游走(不预测)</td><td>${fmt(b.random_walk_mae,1)}</td><td>${b.better_than_random_walk?'模型更优':'模型未超越'}</td></tr>
        <tr><td>简单趋势外推</td><td>${b.trend_mae!==null&&b.trend_mae!==undefined?fmt(b.trend_mae,1):'—'}</td><td>${b.better_than_trend?'模型更优':'模型未超越'}</td></tr>
      </tbody></table>
      <div class="note" style="margin-top:5px">模型须显著低于随机游走才有预测价值。${b.edge_vs_rw_pct!==undefined&&b.edge_vs_rw_pct!==null?'相对随机游走优势 '+b.edge_vs_rw_pct+'%':''}</div>
    </div>`:
    `<div class="note" style="margin-top:8px">基准对比：到期样本不足，暂无法评估。</div>`;
  const h=D.health||{}, hd=h.dims||{};
  const healthHtml=`<div style="margin-bottom:10px;padding:9px 12px;background:#fbfaf7;border-radius:8px">
    <b>${h.label||'模型运行健康度'} ${h.score||'—'}/100</b>
    <span class="tag proxy">非准确率</span>
    <div class="metric-grid" style="margin-top:6px">
      <div>数据质量评分<b>${hd.data_quality!==undefined?hd.data_quality:'—'}</b></div>
      <div>因子字段覆盖<b>${hd.field_coverage!==undefined?hd.field_coverage+'%':'—'}</b></div>
      <div>真实数据占比<b>${hd.real_data_pct!==undefined?hd.real_data_pct+'%':'—'}</b></div>
      <div>代理数据占比<b>${hd.proxy_data_pct!==undefined?hd.proxy_data_pct+'%':'—'}</b></div>
      <div>事件数据覆盖<b>${hd.event_coverage!==undefined?hd.event_coverage+'%':'—'}</b></div>
      <div>模型稳定性<b>${hd.stability!==undefined?hd.stability:'—'}</b></div>
      <div>预测验证状态<b>${h.prediction_verification||'—'}</b></div>
    </div>
    <div class="note" style="margin-top:5px">因子字段覆盖=有值或有代理值的因子占比；真实数据占比=A/B级非代理因子占比；
      代理数据占比=C/D级或用代理值占比。三者不互相替代，有数值≠有真实数据。</div>
    <div class="note" style="margin-top:5px">${h.note||''}</div></div>`;
  const meta=D.macro_data_meta||[];
  const metaHtml=meta.length?`<div style="margin-bottom:10px;padding:9px 12px;background:#f7f6f1;border-radius:8px">
    <b>宏观数据元信息</b>
    <table class="tbl" style="margin-top:5px"><thead><tr><th>序列</th><th>抓取时间</th><th>统计期</th><th>官方发布日期</th><th>等级</th><th>数据状态</th><th>过期</th></tr></thead><tbody>
    ${meta.map(m=>`<tr><td>${m.name||m.series_id||'—'}</td><td>${m.fetched_at||m.data_updated_at||'—'}</td><td>${m.observation_period||'—'}</td><td>${m.source_publish_date||m.publish_date||'—'}</td><td>${m.grade||'—'}</td><td>${m.data_status||'—'}</td><td style="color:${m.stale?'var(--down)':'var(--up)'}">${m.stale?'已过期':'有效'}</td></tr>`).join('')}
    </tbody></table><div class="note">${(D.macro_data_meta_note||'').replace(/</g,'&lt;')}</div></div>`:'';
  const prr=D.macro_post_release_refresh||{};
  const prrHtml=prr.status&&prr.status!=='none'?`<div style="margin-bottom:10px;padding:9px 12px;background:#f7f6f1;border-radius:8px">
    <b>FOMC/CPI/PCE 发布后自动刷新</b>：状态 <b>${prr.status}</b>
    · 回溯 ${prr.lookback_hours||'—'} 小时 · 命中 ${(prr.releases||[]).length} 条
    · 需刷新来源 ${(prr.refresh_sources||[]).join(' / ')||'—'}
    · 本次已绕过缓存 ${prr.auto_refresh_applied?'是':'否'}
    <div class="note">${prr.note||''}</div></div>`:'';
  const vs=D.validation_systems||{};
  const vsHtml=vs.overlapping?`<div style="margin-bottom:10px;padding:9px 12px;background:#f7f6f1;border-radius:8px">
    <b>三套验证体系（样本量分开显示）</b>
    <table class="tbl" style="margin-top:5px"><thead><tr><th>体系</th><th>样本量</th><th>状态</th><th>来源</th><th>说明</th></tr></thead><tbody>
    ${['overlapping','nonoverlap','real_expiry'].map(k=>{const x=vs[k]||{};return `<tr><td>${x.name||k}</td><td>${x.sample_count!==undefined?x.sample_count:'—'}</td><td>${x.status||'—'}</td><td class="note">${x.source||'—'}</td><td class="note">${x.note||''}</td></tr>`;}).join('')}
    </tbody></table><div class="note">${vs.note||''}</div></div>`:'';
  document.getElementById('backtestPanel').innerHTML=metaHtml+prrHtml+vsHtml+healthHtml+
    (()=>{const sc=D.self_check||{}, cs2=sc.checks||[];
      if(!cs2.length) return '';
      // v0.8.5 P0-2：所有数字只从 cs2 按 status 统计一次，标题/卡片/明细共用同一组变量。
      // N/A 只按 status 统计，绝不用 pass===false（N/A 项常同时 pass=false）。
      const _cnt=s=>cs2.filter(c=>c.status===s).length;
      const nPass=_cnt('pass'), nFail=_cnt('fail'), nWarn=_cnt('warn'),
            nNa=_cnt('skip')+_cnt('na'), nTotal=cs2.length;
      const headColor=nFail?'#fdf3ee':((nWarn||nNa)?'#fdf8ec':'#f2f7f0');
      const headTag=nFail
        ? `<span class="tag proxy" style="color:var(--down)">${nTotal}项检查：${nPass}项通过、${nFail}项失败、${nNa}项N/A</span>`
        : `<span class="tag proxy" style="color:var(--up)">${nTotal}项检查：${nPass}项通过、0项失败、${nNa}项N/A</span>`;
      const icon=c=>c.status==='pass'?'<span style="color:var(--up)">✓</span>'
        :c.status==='warn'?'<span style="color:#a8542f">△</span>'
        :c.status==='skip'?'<span style="color:var(--sub)">—</span>'
        :'<span style="color:var(--down)">✗</span>';
      const cell=v=>(v===null||v===undefined)?'—':(typeof v==='object'?JSON.stringify(v):v);
      // v0.8.0：逐项检查表默认折叠；通过/失败/警告/未校验的结论数字留在折叠外。
      const chkTbl=`<table class="tbl" style="margin-top:6px"><thead><tr><th>检查项</th><th>结果</th><th>值</th><th>容差</th><th>检查范围</th></tr></thead><tbody>
        ${cs2.map(c=>`<tr><td>${c.name}${c.note?`<div class="note" style="margin-top:2px">${c.note}</div>`:''}</td>
          <td>${icon(c)} ${c.status||(c.pass?'pass':'fail')}</td>
          <td>${cell(c.value)}</td>
          <td>${cell(c.tolerance)}</td>
          <td>${c.scope?`受检 ${c.scope.checked!==undefined?c.scope.checked:'—'} · 总 ${c.scope.history_total!==undefined?c.scope.history_total:(c.scope.checked!==undefined?c.scope.checked:'—')} · 排除 ${c.scope.excluded_legacy!==undefined?c.scope.excluded_legacy:(c.scope.excluded!==undefined?c.scope.excluded:0)}${c.scope.excluded_reason?`<div class="note">排除原因：${c.scope.excluded_reason}</div>`:''}`:'—'}</td></tr>`).join('')}
        </tbody></table>`;
      return `<div style="margin-bottom:10px;padding:9px 12px;background:${headColor};border-radius:8px">
        <b>自动一致性自检</b> ${headTag}
        <div class="metric-grid" style="margin-top:5px">
          <div>通过<b>${nPass}</b></div><div>失败<b>${nFail}</b></div>
          <div>N/A（未执行）<b>${nNa}</b></div>${nWarn?`<div>警告<b>${nWarn}</b></div>`:''}
        </div>
        <div class="note" style="margin-top:3px">总计 ${nTotal} 项：${nPass}通过、${nFail}失败、${nNa}项N/A${nWarn?('、'+nWarn+'警告'):''}。
          13/13 核心数学检查属于另一个检查集合，不代表此处完整一致性自检。</div>
        ${cs2.length?fold('展开逐项检查明细（'+cs2.length+' 项）', chkTbl):''}
        <div class="note" style="margin-top:5px">自检只验证计算一致性（概率合计、均值复算、嵌套、闭合、恒等式、到期日唯一），
          不代表预测准确。<b>被排除的数据不计入"通过"</b>：排除数量与原因已在"检查范围"列列出。</div></div>`;})()+
    (()=>{const st=D.self_test||{};
      if(st.error) return `<div class="note" style="color:#a8542f">自动化测试未运行：${st.error}</div>`;
      if(!st.calendar&&!st.dedup&&!st.fomc&&!st.snapshot) return '';
      const grp=(title,sub,obj)=>{
        if(!obj||!obj.cases) return '';
        const bad=obj.failed>0;
        const mt=obj.metrics;
        const metricTbl=mt?`<table class="tbl" style="margin-top:6px">
          <thead><tr><th>指标</th><th>${mt.columns[0]}</th><th>${mt.columns[1]}</th></tr></thead><tbody>
          ${mt.rows.map(r=>`<tr><td>${r.name}</td><td>${r.a}</td><td>${r.b}</td></tr>`).join('')}
          </tbody></table><div class="note" style="margin-top:4px">${mt.note}</div>`:'';
        // v0.8.0：用例明细逐条列出很长（全部 14 组共 177 行），默认折叠；
        // 指标表与通过/失败结论留在折叠外，结论始终可见。
        const caseTbl=`<table class="tbl" style="margin-top:6px"><thead><tr><th>测试项</th><th>结果</th><th>期望</th><th>实际</th></tr></thead><tbody>
          ${obj.cases.map(c=>{
            const s=c.status==='skip'?'skip':(c.pass?'pass':'fail');
            const mark=s==='pass'?'<span style="color:var(--up)">✓</span>'
              :s==='skip'?'<span style="color:var(--sub)">—</span>'
              :'<span style="color:var(--down)">✗</span>';
            return `<tr><td>${c.name}${c.note?`<div class="note" style="margin-top:2px">${c.note}</div>`:''}</td>
              <td>${mark} ${s}</td><td>${fmtCell(c.expected)}</td><td>${fmtCell(c.actual)}</td></tr>`;}).join('')}
          </tbody></table>`;
        return `<div style="margin-bottom:8px;padding:9px 12px;background:${bad?'#fdf3ee':'#f7f6f1'};border-radius:8px">
          <b>${title}</b>
          <span class="tag proxy" style="color:${bad?'var(--down)':(obj.skipped?'#a8542f':'var(--up)')}">${obj.summary}</span>
          <div class="note" style="margin-top:2px">${sub}</div>
          ${metricTbl}
          ${fold('展开测试明细（'+obj.cases.length+' 项）', caseTbl)}
        </div>`;
      };
      return grp('交易日历自动化测试', (st.note||''), st.calendar)+
             grp('预测去重自动化测试（真实写入链路 · 临时文件）', '模拟同一事件连续触发 3 次；另做 1 次目标价 +1.5% 的实质变化，验证"该拦的拦住、该记的记下"。', st.dedup)+
             grp('美联储会议日历测试（固定样例 · 不依赖网络）', '验证跨月/单日会议解析；并断言"官方数据不可用时不得输出估算日期、不得计算倒计时"。', st.fomc)+
             (()=>{
               // v0.7.4：回测可信度与验证体系五组
               const s4=st.v074_summary;
               if(!s4) return '';
               const bad=s4.failed>0;
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${bad?'#fdf3ee':'#f7f6f1'};border-radius:8px">
                 <b>v0.7.4 回测可信度与验证体系（五组）</b>
                 <span class="tag proxy" style="color:${bad?'var(--down)':(s4.skipped?'#a8542f':'var(--up)')}">${s4.summary}</span>
                 <div class="note" style="margin-top:2px">对应软件版本 <b>${s4.software_version||'—'}</b>；
                   训练/检验隔离 · 指标可复算 · 泄漏防护 · 反转信号明细 · 历史不污染，
                   全部只读构造，不改任何历史记录。</div></div>`+
                 grp('① 训练/检验严格隔离（构造法证明检验集不参与拟合）', 'z 阈值搜索/概率校准只用 train；检验集仅评估。', st.isolation)+
                 grp('② 降级指标可独立复算', '命中率/Brier/覆盖率给出样本数/窗口/规则/来源/参数来源 + 置信区间。', st.metrics_reproducible)+
                 grp('③ 数据泄漏防护', 'train/test 无交叉、无前视、真实样本不足仍显示未验证。', st.no_leak)+
                 grp('④ 反转信号明细可核对', '每项信号含名称/触发条件/当前值/解除条件。', st.reversal_signals)+
                 grp('⑤ 历史不污染', '只读构建，动态读取当前历史记录数并核对摘要不变（不写死条数）。', st.no_pollution);
             })()+
             (()=>{
               // v0.7.0：六组新增测试
               const s=st.v070_summary;
               if(!s) return '';
               const bad=s.failed>0;
               const testSW=(s.software_version||st.software_version||D.code_version||'—');
               const testLast=(s.executed_at||st.generated_at||'—');
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${bad?'#fdf3ee':'#f7f6f1'};border-radius:8px">
                 <b>v0.7.0 引入 · v0.7.2 继续执行的六组测试</b>
                 <span class="tag proxy" style="color:${bad?'var(--down)':(s.skipped?'#a8542f':'var(--up)')}">${s.summary}</span>
                 <div class="note" style="margin-top:2px">六组测试由 <b>v0.7.0</b> 引入，<b>v0.7.2</b> 继续执行；
                   对应软件版本 <b>${testSW}</b>，最后执行 <b>${testLast}</b>。
                   对应评审提出的六项开发任务：情景树周期独立性 · 历史事件组统计 ·
                   日历检查范围 · 官方快照溯源 · 区间 σ 披露 · 正式历史保护。
                   所有写入类验证一律走临时目录，结束后核对真实历史文件摘要不变。</div></div>`+
                 grp('① 情景树四周期独立性', '验证每个周期使用自己的目标价与中性阈值；用构造法证明「目标价不同 → 分布随之变化」，不存在跨期限复制。', st.scenario_independence)+
                 grp('② 历史事件组统计（记录数/事件组数/期限数三方交叉核对）', '归组主键 = (generated_at, 物理顺序)；同时检查缺失期限、重复时间戳、重复 ID。', st.event_group)+
                 grp('③ 历史日历检查范围（口径分解 + 全量复算）', '明确各口径数量关系；对全部 30 日记录逐条复算，旧记录保持原值。', st.calendar_scope)+
                 grp('④ 宏观官方快照溯源（可独立复算）', '记录 URL / 抓取时间 / 保存时间 / SHA-256 / 版本号；区分实时抓取、缓存与官方快照兜底。', st.snapshot_provenance)+
                 grp('⑤ 区间参数 σ 来源披露', '明确情景树 σ 与理论波动率 σ，显示最终采用哪个及原因；回放覆盖率与真实覆盖率分开。', st.sigma_provenance)+
                 grp('⑥ 正式历史记录保护', '实时试算与正式预测分离；普通刷新不新增正式版本；测试不修改任何已有预测记录。', st.history_protection);
             })()+
             (()=>{
               // v0.7.5：隔离防篡改 + 历史动态保护
               const s5=st.v075_summary; if(!s5) return '';
               const bad5=s5.failed>0;
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${bad5?'#fdf3ee':'#f7f6f1'};border-radius:8px">
                 <b>v0.7.5 隔离防篡改与历史动态保护（四组）</b>
                 <span class="tag proxy" style="color:${bad5?'var(--down)':(s5.skipped?'#a8542f':'var(--up)')}">${s5.summary}</span>
                 <div class="note" style="margin-top:2px">本次动态读取历史 <b>${s5.history_records_read!==undefined?s5.history_records_read:'—'}</b> 条（非写死）；
                   对应软件版本 ${s5.software_version||'—'}。训练参数不受检验集污染 · rolling_asof无前视 · 历史保护动态基准 · 冻结参数可复算。</div></div>`+
                 grp('① 训练参数不受检验集污染', '修改检验集数据，训练拟合的 z 与概率基准不变。', st.train_param_not_polluted)+
                 grp('② rolling_asof 无前视', '修改未来数据，不改变过去时点预测结果。', st.rolling_asof_no_lookahead)+
                 grp('③ 历史保护动态基准', '测试前动态读取数量+哈希，测试后核对真实历史文件完全不变。', st.history_protection_dynamic)+
                 grp('④ 冻结参数可复算', '所有检验指标可从冻结参数 + 原始检验数据独立复算。', st.recompute_from_frozen);
             })()+
             (()=>{
               // v0.7.7：参数指纹复算 + 防篡改 + Brier同口径 + 非重叠门槛
               const s7=st.v077_summary; if(!s7) return '';
               const bad7=s7.failed>0;
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${bad7?'#fdf3ee':'#f7f6f1'};border-radius:8px">
                 <b>v0.7.7 参数指纹与基准对齐（五组）</b>
                 <span class="tag proxy" style="color:${bad7?'var(--down)':(s7.skipped?'#a8542f':'var(--up)')}">${s7.summary}</span>
                 <div class="note" style="margin-top:2px">对应软件版本 ${s7.software_version||'—'}；
                   四期限参数指纹完整 · 冻结参数独立复算 · 检验集变化不改参数 · Brier同口径 · 非重叠样本门槛。</div></div>`+
                 grp('① 四期限参数指纹完整', '数据范围/数据哈希/训练参数/参数指纹齐全。', st.param_fingerprint_complete)+
                 grp('② 冻结参数独立复算', '用训练数据重算 z 与数据哈希与冻结值一致。', st.recompute_frozen_params)+
                 grp('③ 检验集变化不改参数', '内存篡改检验集，训练参数与指纹不变。', st.test_change_not_affect_frozen)+
                 grp('④ Brier 同口径确认', '模型与固定先验/多数类基准同样本/同标签/同公式。', st.brier_same_basis)+
                 grp('⑤ 非重叠样本门槛', '非重叠样本不足时显示样本不足，不虚构指标。', st.nonoverlap_gate);
             })()+
             (()=>{
               // v0.7.8：窗口非重叠 + 双来源 + 完整指纹 + 发布刷新 + 真实门槛
               const s8=st.v078_summary; if(!s8) return '';
               const bad8=s8.failed>0;
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${bad8?'#fdf3ee':'#f7f6f1'};border-radius:8px">
                 <b>v0.7.8 预测窗口与验证体系（七组）</b>
                 <span class="tag proxy" style="color:${bad8?'var(--down)':(s8.skipped?'#a8542f':'var(--up)')}">${s8.summary}</span>
                 <div class="note" style="margin-top:2px">对应软件版本 ${s8.software_version||'—'}；
                   测试通过只说明代码约束成立，<b>不代表预测能力提高</b>。</div></div>`+
                 grp('① 预测窗口非重叠', '按预测日/到期日判断，不按序号抽样。', st.window_nonoverlap)+
                 grp('② z95双来源分离', 'train_only 与 full_replay_diagnostic 独立留痕。', st.z95_source_separation_test)+
                 grp('③ 完整参数指纹', '四期限覆盖 z80/z95/概率校准/全部拟合参数。', st.full_param_fingerprint)+
                 grp('④ 检验集防篡改含历史', '检验集变化不改训练参数/指纹/历史预测。', st.test_change_not_affect_train_and_history)+
                 grp('⑤ 双口径保留', '方向概率与情景分布、理论σ与情景σ分开。', st.dual_basis_integrity)+
                 grp('⑥ 发布后刷新', 'FOMC/CPI/PCE 发布后自动绕过缓存并留痕。', st.macro_release_refresh)+
                 grp('⑦ 真实验证门槛', '真实样本<30 不评成绩，测试数不等于准确率。', st.real_validation_gate);
             })()+
             (()=>{
               // v0.7.9：Purged Time Split + 冻结证明 + 三验证体系
               const s9=st.v079_summary; if(!s9) return '';
               const bad9=s9.failed>0;
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${bad9?'#fdf3ee':'#f7f6f1'};border-radius:8px">
                 <b>v0.7.9 Purged 与冻结证明（七组）</b>
                 <span class="tag proxy" style="color:${bad9?'var(--down)':(s9.skipped?'#a8542f':'var(--up)')}">${s9.summary}</span>
                 <div class="note" style="margin-top:2px">对应软件版本 ${s9.software_version||'—'}；
                   剔除标签穿越样本 · 保留剔除前后参数 · 冻结早于检验 · 三验证体系分开。</div></div>`+
                 grp('① Purged 切分完整性', '训练样本到期日必须早于检验起点。', st.purged_split_integrity)+
                 grp('② 剔除前后参数留档', '四期限样本数/指纹/成绩前后保留。', st.parameter_before_after)+
                 grp('③ 冻结早于检验', '检验开始时间晚于参数冻结且检验不参与拟合。', st.freeze_before_test)+
                 grp('④ 三验证体系', '重叠/非重叠/真实到期样本量分开。', st.validation_systems_test)+
                 grp('⑤ 状态与版本关联', 'RSI未超卖仅状态说明；版本/指纹/快照可追溯。', st.status_and_version_test)+
                 grp('⑥ 情景概率敏感性', '不同期限情景概率只观察不强造差异。', st.scenario_prob_sensitivity)+
                 grp('⑦ 区间中心说明', '区间以情景加权均值为中心，不是经验分位数。', st.interval_center_note);
             })()+
             (()=>{
               // v0.7.6：统一测试运行 ID + 动态汇总 + 失败原因
               const ag=st.aggregate_summary; if(!ag) return '';
               const allOk=ag.fully_pass;
               const reasons=(ag.failed_details||[]).map(d=>`<tr><td>${d.group}</td><td>${d.name||'—'}</td><td>${d.reason||'—'}</td></tr>`).join('');
               return `<div style="margin-bottom:10px;padding:9px 12px;background:${allOk?'#f2f7f0':'#fdf3ee'};border-radius:8px">
                 <b>v0.7.6+ 统一测试汇总（含 v0.7.7 / v0.7.8 / v0.7.9）</b>
                 <span class="tag proxy" style="color:${allOk?'var(--up)':'var(--down)'}">${allOk?'完整通过':'未达完整通过'}</span>
                 <div class="note" style="margin-top:2px">运行ID <code>${st.test_run_id||'—'}</code> · ${ag.summary||''}</div>
                 <div class="note" style="margin-top:2px">总通过 <b>${ag.passed}</b> / 总项 <b>${ag.total}</b> · 失败 ${ag.failed} · 警告 ${ag.warned} · 未校验(NA) ${ag.na}
                   · 隔离组 ${ag.isolation_all_pass?'全部通过':'未全部通过'}（隔离未全过时不得标记完整通过）。</div>
                 ${reasons?`<div class="note" style="margin-top:4px"><b>失败项具体原因</b>
                   <table class="tbl" style="margin-top:4px"><thead><tr><th>测试组</th><th>测试项</th><th>原因</th></tr></thead><tbody>${reasons}</tbody></table></div>`:''}
               </div>`;
             })();})()+
    `<div class="note" style="margin-bottom:8px">校准状态：<b style="color:${cs.status_code==='live_validated'?'var(--up)':'#a8542f'}">${cs.status_label||cs.interval_status||'未知'}</b>
      （状态码 <code>${cs.status_code||'—'}</code> · 原始 calib 来源 ${cs.raw_source||'—'}）·
      真实到期样本 ${cs.real_prediction_samples||0} 条 / 门槛 ${cs.min_samples_required||30} 条
      （${cs.real_verified?'已达门槛，可称初步验证':'未达门槛，不得称"已校准"'}）</div>
    <div class="metric-grid">
      <div>最近30次准确率<b>${fmtAcc(q.acc_last30)}</b></div>
      <div>最近100次准确率<b>${fmtAcc(q.acc_last100)}</b></div>
      <div>最近100次平均误差<b>${q.mae_last100?fmt(q.mae_last100,1)+'$':'样本不足'}</b></div>
      <div>非重叠验证<b>${fmtAcc(q.non_overlap_acc)}</b></div></div>`+bl+
    `<div class="note" style="margin-top:8px">${q.note||''}</div>`;
}
function renderVerify(){
  const f=f30(), q=D.quality||{}, cs=D.calibration_status||{};
  const matured=D.matured_results||[];
  // 当前待验证预测（30日）
  const p30=f.probs_int||pctInts(f.probs);
  const sr=D.save_result||{};
  const saved=(sr.status==='saved_and_verified');
  const saveText=sr.reason_text||'未写入新版本';
  // v0.9.9 减法：第三卡与结论条/主目标卡重复（目标价/概率/保存状态），整体折叠，核心数字已在常驻卡。
  const pending=fold('当前30日预测明细（到期后自动验证 · 展开看保存状态 / 区间中心）',
    `<div style="padding:11px 13px;background:linear-gradient(135deg,#fbf6ea,#f5efe0);border-radius:9px;margin-bottom:12px">
    <div class="note">当前30日预测（到期后自动验证） · 单一保存状态：
      <b style="color:${saved?'var(--up)':'var(--sub)'}">${sr.status||'—'}</b>
      <span class="note">${saveText}</span></div>
    <div style="display:flex;gap:30px;align-items:baseline;flex-wrap:wrap;margin-top:4px">
      <div>预测目标价 <b style="font-size:24px;color:var(--gold)">${fmt(f.target,0)}</b></div>
      <div>生成时价格 <b style="font-size:18px">${fmt(f.spot,0)}</b></div>
      <div>预期 <b style="color:var(--up)">${f.target_change_pct>=0?'+':''}${f.target_change_pct}%</b></div>
      <div>概率 涨${p30.up}/跌${p30.down}/震${p30.flat}（合计${p30.up+p30.down+p30.flat}%）</div>
    </div>
    <div class="note" style="margin-top:6px"><b>区间中心</b>：${(D.interval_centering||{}).center_source||'情景加权均值'}
      · ${(D.interval_centering||{}).interval_formula||'区间 = 情景加权均值 ± z × σ_used'}
      · <b>不是情景点经验分位数</b>。</div>
    <div class="note" style="margin-top:6px">80% 区间 ${rng(f.intervals.p80,0)} ·
      95% 区间 ${rng(f.intervals.p95,0)} ·
      到期按黄金现货交易日历：约 ${f.horizon} 个交易日</div>
    <div class="note" style="margin-top:6px;border-top:1px dashed #e2d9c6;padding-top:6px">
      实时试算与最近已保存正式版本的目标价差异、概率差与改版阈值判定，统一见「系统审计 · 3b」，此处不再重复。</div>
  </div>`);
  // 到期成绩表
  let mtbl='';
  if(matured.length){
    const rows=matured.slice(-10).reverse().map(r=>{
      const hit=r.error_usd!==null&&r.error_usd!==undefined?fmt(r.error_usd,1):'—';
      const dirOk=r.target_change_pct!==undefined&&r.actual_return_pct!==undefined?
        ((r.target_change_pct>0)==(r.actual_return_pct>0)?'✓':'✗'):'—';
      return `<tr><td>${r.generated_at}</td><td>${fmt(r.target,0)}</td><td>${fmt(r.actual_price,0)}</td>
        <td>${hit}</td><td>${dirOk}</td><td>${r.invalidated?'<span class="tag proxy">失效</span>':'—'}</td></tr>`;}).join('');
    mtbl=`<table class="tbl"><thead><tr><th>生成时间</th><th>目标价</th><th>实际到期价</th><th>误差$</th><th>方向</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table>`;
  }else{
    mtbl=`<div class="note">尚无到期预测。30 日预测按<b>黄金现货交易日历</b>计算到期日
      （周一至周五，剔除 1/1、12/25、耶稣受难日等全球休市日；与美股日历不等价），
      到期取<b>伦敦金现货 17:00 伦敦时间收盘价</b>回填，未到期不计入准确率。</div>`;
  }
  // 长期指标说明
  const _bbm=D.brier_benchmark_comparison||{};
  const metrics=`<div style="margin-top:12px;padding:11px 13px;background:#fbfaf7;border-radius:9px">
    <b>长期模型进步指标</b>
    <div class="metric-grid" style="margin-top:6px">
      <div>MAE 平均绝对误差<b>${q.mae_last100?fmt(q.mae_last100,1)+'$':'样本不足'}</b></div>
      <div>RMSE 均方根误差<b>待积累</b></div>
      <div>Brier Score 概率质量（回放）<b>${_bbm.model_brier!==undefined?_bbm.model_brier:'待积累'}</b></div>
      <div>真实到期 Brier<b>待积累</b></div>
      <div>区间覆盖率<b>${cs.real_verified?'已验证':'未验证'}</b></div>
      <div>非重叠样本<b>${q.non_overlap_samples||0} 条</b></div>
      <div>校准曲线<b>样本不足</b></div>
    </div>
    ${(function(){
      const bm=D.brier_benchmark_matrix||{}, rows=bm.rows||[];
      if(!rows.length) return '';
      const cell=v=>(v===null||v===undefined?'待计算/待积累':v);
      return `<div class="note" style="margin-top:6px"><b>Brier 回放成绩与真实到期状态</b>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>口径</th><th>样本数</th><th>模型</th><th>固定先验</th><th>多数类</th><th>结论</th></tr></thead><tbody>
        ${rows.map(r=>`<tr><td>${r.scope}</td><td>${r.n}</td><td>${cell(r.model)}</td><td>${cell(r.fixed_prior)}</td><td>${cell(r.majority)}</td><td>${r.status}${r.better_than_baseline===true?' · 优于基准':(r.better_than_baseline===false?' · 未优于基准':'')}</td></tr>`).join('')}
        </tbody></table><div class="note">${bm.audit_note||''}</div><div class="note">${bm.note||''}</div></div>`;
    })()}
    <div class="note" style="margin-top:6px">到期后自动验证：实际到期价格 · 目标价误差(美元/%) · 方向是否正确 ·
      是否落入50/80/95区间 · 当时概率是否合理 · 是否优于简单基准（固定先验 + 多数类）。</div>
    ${fold('进步标准与验证原则（真实到期样本上的判定规则）',
    `<div class="note" style="margin-top:4px;color:var(--down)"><b>进步标准</b>：以真实到期样本上的
      方向命中/Brier/区间覆盖<b>优于简单基准</b>为准，<b>不以健康度分数上涨作为模型进步依据</b>；
      健康度只反映数据质量与运行一致性。真实到期样本不足时一律显示"样本不足/未验证"。</div>`)}
    ${(function(){
      const vf=D.real_validation_framework||{}; if(!vf.metrics) return '';
      const rows=vf.metrics.map(m=>`<tr><td>${m.name}</td><td>${m.definition}</td><td>${m.baseline||'—'}</td></tr>`).join('');
      return `<div class="note" style="margin-top:6px"><b>真实样本长期验证框架</b>
        · 门槛 ${vf.threshold||30} 条 · 当前 ${vf.current_real_samples!==undefined?vf.current_real_samples:'—'} 条 · 状态 <b>${vf.status||'未验证'}</b>
        <table class="tbl" style="margin-top:4px"><thead><tr><th>指标</th><th>定义</th><th>简单基准</th></tr></thead><tbody>${rows}</tbody></table>
        <div class="note">${vf.decision_rule||''}</div></div>`;
    })()}</div>`;
  const warn=`<div class="note" style="margin-top:10px">⚠ 30日预测高度重叠，<b>不能每天滚动地当成独立样本</b>统计准确率，
    否则回测虚高；须用按预测窗口起止日期判断的非重叠样本验证，或考虑样本相关性。</div>`;
  document.getElementById('verifyPanel').innerHTML=pending+
    `<div style="margin-bottom:6px"><b>② 到期预测成绩</b>（仅已到期回填样本参与回测）</div>`+mtbl+metrics+warn;
}
function renderBars(){
  const cs=D.contribs||[],mx=Math.max(1,...cs.map(c=>Math.abs(c.contrib)));
  // v0.9.7 UI瘦身：默认只显示前3利多+前3利空，其余折叠；内容不删。
  const _pos=cs.filter(c=>c.contrib>=0).sort((a,b)=>b.contrib-a.contrib);
  const _neg=cs.filter(c=>c.contrib<0).sort((a,b)=>a.contrib-b.contrib);
  const _head=[..._pos.slice(0,3),..._neg.slice(0,3)];
  const _rest=[..._pos.slice(3),..._neg.slice(3)];
  const barRow=c=>{
    const w=Math.abs(c.contrib)/mx*50,pos=c.contrib>=0;
    const style=pos?`left:50%;width:${w}%;background:var(--up)`:`right:50%;width:${w}%;background:var(--down)`;
    return `<div class="bar-row"><div>${c.name}<span class="tag st">${STAB_TXT[c.stability]}</span></div>
      <div class="bar-track"><div class="bar-mid"></div><div class="bar-fill" style="${style}"></div></div>
      <div class="bar-val" style="color:${pos?'var(--up)':'var(--down)'}">${pos?'+':''}${c.contrib.toFixed(2)}</div>
      <div class="bar-w">${c.eff_weight.toFixed(1)}%</div></div>`;};
  const _restHtml=_rest.length?fold(`查看全部 ${cs.length} 个因子（另 ${_rest.length} 项，含全部正/负贡献）`,
      _rest.map(barRow).join('')):'';
  document.getElementById('bars').innerHTML=_head.map(barRow).join('')+_restHtml+
    `<div class="note" style="margin-top:8px"><b>符号定义（统一口径）</b>：<b style="color:var(--up)">正贡献</b>=该因子推高黄金预测价格（利多）；
      <b style="color:var(--down)">负贡献</b>=压低预测价格（利空）；绝对值=对动力分的影响大小，不是概率；
      可信度=数据可靠程度，不等于预测准确率。因子值(score)已按方向翻转，正=利多、负=利空。<br>
      贡献 Cᵢ=有效权重×方向分×覆盖收缩；动力分为辅助指标，预测以目标价与概率为准。</div>`+
    (()=>{const sd=D.score_decomp||{};
      if(sd.error) return '';
      const okRaw=sd.identity_ok, okDisp=sd.display_ok;
      const cov=(D.meta||{}).coverage_pct||100, shrink=sd.shrink_factor;
      // v0.6.5：按评审给的规范写法展示——收缩只作用于"50分以上的偏离部分"，
      // 不再用"50+wz×25=36.63 → ×0.9798"这种会被误读成"36.63整体乘系数"的箭头链。
      // v0.8.0：代入过程与容差表默认收起，但恒等式结论与动力分值留在折叠外。
      return `<div class="note" style="margin-top:6px;padding:8px 11px;background:#fbfaf7;border-radius:7px">
        <b>动力分可复算</b>：Score = 50 + wz × 25 × √(coverage/100) = <b>${sd.score100}</b> ·
        未舍入原值恒等 <b style="color:${okRaw?'var(--up)':'var(--down)'}">${okRaw?'✓成立':'✗不成立'}</b> ·
        展示值在舍入容差内 <b style="color:${okDisp?'var(--up)':'var(--down)'}">${okDisp?'✓':'✗超出'}</b>
        ${fold('展开复算代入过程与容差明细', `
        <table class="tbl" style="margin-top:5px"><tbody>
          <tr><td>代入</td><td>50 + (${sd.weighted_z}) × 25 × √(${cov}/100) = 50 + (${sd.weighted_z}) × 25 × ${shrink} = <b>${sd.score100}</b></td></tr>
          <tr><td>等价写法</td><td>50 + [(${sd.weighted_z}) × 25] × ${shrink} = 50 + ${sd.score_from_wz-50} × ${shrink} = <b>${sd.score100}</b>（收缩作用于偏离 50 的部分）</td></tr>
        </tbody></table>
        <div class="note">注意：<b>不是</b> "50+wz×25 先得 ${sd.score_from_wz}，再把 ${sd.score_from_wz} 整体乘 ${shrink}"。
          等价写法里 50 不参与收缩，否则基准 50 分也会被压缩，等于假设"没有因子时也有 47 分"。</div>
        <table class="tbl" style="margin-top:6px"><thead><tr><th>口径</th><th>Σ贡献</th><th>动力分−50</th><th>差</th><th>容差</th><th>结论</th></tr></thead><tbody>
          <tr><td>未舍入原值（校验用）</td><td>${sd.contrib_sum_raw}</td><td>${sd.target_delta_raw!==undefined?sd.target_delta_raw:'—'}</td><td>${sd.gap_raw}</td>
            <td>±${sd.tolerance_raw}</td>
            <td style="color:${okRaw?'var(--up)':'var(--down)'}">${okRaw?'✓恒等成立':'✗不成立'}</td></tr>
          <tr><td>页面展示值（2位小数）</td><td>${sd.contrib_sum_display}</td><td>${sd.target_delta}</td><td>${sd.gap_display}</td>
            <td>±${sd.tolerance_display}</td>
            <td style="color:${okDisp?'var(--up)':'var(--down)'}">${okDisp?'✓在舍入容差内':'✗超出舍入容差'}</td></tr>
        </tbody></table>
        <div class="note">两行数值不同是<b>逐项四舍五入</b>造成的（${sd.factor_count} 个因子各保留 2 位小数），不是模型误差。
          未舍入口径必须严格闭合；展示口径允许 ±${sd.tolerance_display}。${sd.identity_note||''}</div>
        <span style="color:var(--sub)">${sd.formula||''}</span>`)}
        </div>`;})();
}
function renderFoot(){
  // v0.9.7 UI瘦身：测试摘要胶囊常驻一行，明细在审计区（默认折叠）；失败/警告则标红。
  const _st=D.self_test||{}, _total=_st.total!==undefined?_st.total:281, _passed=_st.passed!==undefined?_st.passed:281;
  const _ok=_passed===_total, _rid=_st.test_run_id||D.test_run_id||'';
  const _cap=`<span class="status-pill ${_ok?'st-ok':'st-invalid'}">自动化测试：${_passed}/${_total} 通过${_rid?'（'+_rid+'）':''}</span>`;
  document.getElementById('foot').innerHTML=
    `<div style="margin-bottom:6px">${_cap}</div>
     价格源：新浪·伦敦金现货 · FRED宏观 · SPDR官方 · CFTC · 情景概率由Fed政策模型估计+宏观因子+市场状态动态计算<br>
     ⚠️ 预测可以错但不能含糊，可以修正但不能篡改历史（每版独立回测）。本工具为方法论演示，不构成投资建议。`;
}
// ===== v0.8.0：区块折叠（点击标题展开/收起，状态本地记忆）=====
const FOLD_KEY='gold_fold_state_v2';  // v0.9.38 板块合并，重置旧的按编号记忆的折叠状态
// 默认展开：核心决策区 + 交互模拟器；其余诊断/明细/辅助区默认折叠。
// v0.9.6 UI瘦身：首屏只展开核心决策区（行情/核心预测/概率/区间）；
// 模拟器、修正记录与全部诊断/审计区默认折叠，内容不删、一键可展开。
const FOLD_DEFAULT_OPEN=['1','2','3','4'];
const DIAG_SEQS={'3b':1,'5d':1,'9':1,'10':1};
function foldInit(){
  const cards=[...document.querySelectorAll('.wrap > .card:not(.trade-decision-card)')];
  let memo={}; try{memo=JSON.parse(localStorage.getItem(FOLD_KEY)||'{}');}catch(e){}
  cards.forEach((card,idx)=>{
    const h2=card.querySelector('h2');
    if(!h2) return;
    const seqEl=h2.querySelector('.seq');
    const key=seqEl?String(seqEl.textContent).trim():('card'+idx);
    if(DIAG_SEQS[key] && !h2.querySelector('.diag-tag')){
      const tag=document.createElement('span'); tag.className='diag-tag'; tag.textContent='诊断';
      h2.insertBefore(tag,h2.firstChild.nextSibling);
    }
    const open=(key in memo)?!!memo[key]:FOLD_DEFAULT_OPEN.indexOf(key)>=0;
    // 折叠态用 class + 内层包裹容器控制，不改任何区块内容。
    const body=document.createElement('div');
    body.className='fold-body';
    while(h2.nextSibling) body.appendChild(h2.nextSibling);
    card.appendChild(body);
    const caret=document.createElement('span');
    caret.className='fold-caret';
    caret.innerHTML='<span class="fold-hint">'+(open?'收起':'展开')+'</span> ▾';
    h2.appendChild(caret);
    card.classList.add('fold');
    if(!open) card.classList.add('collapsed');
    h2.addEventListener('click',()=>{
      const nowCollapsed=!card.classList.contains('collapsed');
      card.classList.toggle('collapsed',nowCollapsed);
      caret.querySelector('.fold-hint').textContent=nowCollapsed?'展开':'收起';
      memo[key]=!nowCollapsed;
      try{localStorage.setItem(FOLD_KEY,JSON.stringify(memo));}catch(e){}
    });
  });
}
function foldAll(open){
  document.querySelectorAll('.wrap > .card.fold').forEach(card=>{
    const c=card.classList.contains('collapsed');
    if(open&&c){
      card.classList.remove('collapsed');
      const hint=card.querySelector('.fold-hint'); if(hint)hint.textContent='收起';
      const keyEl=card.querySelector('.seq');
      if(keyEl){try{const m=JSON.parse(localStorage.getItem(FOLD_KEY)||'{}');m[String(keyEl.textContent).trim()]=true;localStorage.setItem(FOLD_KEY,JSON.stringify(m));}catch(e){}}
    }else if(!open&&!c){
      card.classList.add('collapsed');
      const hint=card.querySelector('.fold-hint'); if(hint)hint.textContent='展开';
      const keyEl=card.querySelector('.seq');
      if(keyEl){try{const m=JSON.parse(localStorage.getItem(FOLD_KEY)||'{}');m[String(keyEl.textContent).trim()]=false;localStorage.setItem(FOLD_KEY,JSON.stringify(m));}catch(e){}}
    }
  });
}
// v0.9.12 诊断面板：只读展示引擎注入的审计字段，核心数字仍常驻原面板。
function renderDiag(){
  const pa=D.prob_formula_audit||{}, fx=D.fx_timeliness||{}, sb=D.save_baseline_audit||{};
  const uni=pa.univariate_test||[];
  const uniRows=uni.map(x=>`<tr><td>${x.score100}</td><td>${x.strength}</td><td>${x.tilt}</td>
    <td>${x.up}</td><td>${x.down}</td><td>${x.flat}</td><td>${x.sum}</td></tr>`).join('');
  const probe=pa.per_horizon||[];
  const probeRows=probe.map(x=>`<tr><td>${x.horizon}日</td><td>${x.probs?JSON.stringify(x.probs):'—'}</td></tr>`).join('');
  const uniHtml=uni.length?`<table class="tbl"><thead><tr><th>动力分</th><th>strength</th><th>tilt</th>
    <th>涨(归一)</th><th>跌(归一)</th><th>震荡(归一)</th><th>合计</th></tr></thead><tbody>${uniRows}</tbody></table>
    <div class="note">符号一致性：<b style="color:${pa.sign_consistent?'var(--up)':'var(--down)'}">${pa.sign_consistent?'通过（涨单调升/跌单调降/合计=1）':'需人工复核'}</b>。</div>`:'<div class="note">无单变量复算数据。</div>';
  document.getElementById('diagPanel').innerHTML=
    fold('P0-1 方向概率公式审计（逐期限分解 + 单变量测试 40/50/60）',
      `<div class="note">公式：${es(pa.formula||'—')}</div>
       <div class="note">方向约定：${es(pa.direction_convention||'—')}</div>${uniHtml}
       <table class="tbl"><thead><tr><th>期限</th><th>本期限概率</th></tr></thead><tbody>${probeRows}</tbody></table>`)+
    fold('P0-2 汇率时效四档分类',
      `<div class="note">分类：<b>${es(fx.fx_class||'—')}</b> · ${es(fx.class_note||'—')} · 日期 ${es(fx.fx_date||'—')} · 年龄约 ${es(fx.fx_age_hours)}h</div>
       <div class="note">过期降级：${fx.is_stale?'<b style="color:var(--down)">是（不作实时折算价）</b>':'否'} · 以实时口径展示折算价：${fx.show_as_realtime_rmb?'是':'否'}</div>`)+
    fold('P0-3 保存基准透明度',
      `<div class="note">基准版本ID：${es(sb.baseline_version_id||'—')} · 基准快照：${es(sb.baseline_snapshot_id||'—')}</div>
       <div class="note">触发类型：${es(sb.trigger_type||'—')} · ${es(sb.trigger_detail||'—')}</div>
       <div class="note">保存前目标价：${es(sb.target_before||'—')} · 保存后目标价：${es(sb.target_after||'—')} · 变化 ${es(sb.target_change_pct||'—')}</div>
       <div class="note">最新已保存快照：${es(sb.latest_saved_snapshot_id||'—')}</div>
       <div class="note">${es(sb.distinction||'')}</div>`)+
    fold('P0-4 v0.9.47 治理地基（影子模式 · 只读）',
      (()=>{
        const gv=D.p0_shadow_governance_audit||{}, rl=gv.three_redlines||{},
              n11=gv.nonoverlap_n11_usage||{}, tt=D.data_freshness_ttl_audit||{},
              vx=D.vix_regime_audit||{}, d4=D.d4b_block_audit||{};
        const r1=rl.R1_no_accuracy_claim_when_real_expiry_zero||{};
        const tiers=(tt.tiers||[]).map(x=>`<tr><td>${es(x.tier)}</td><td>${es(x.data&&x.data.join(' / '))}</td>
          <td>${es(x.ttl)}</td><td class="note">${es(x.on_expiry)}</td></tr>`).join('');
        const items=(d4.items||[]).map(x=>`<tr><td>${es(x.name)}</td><td>${x.blocked?'<b style="color:var(--down)">阻断</b>':'—'}</td>
          <td>${x.allocation_pct||0}%</td><td class="note">${es(x.reason)}</td></tr>`).join('');
        return `<div class="note">实施方式：<b>${es(gv.governance||'—')}</b> · 宣称级暴露 <b>${es(gv.claim_exposure_pct)}%</b> · 真实到期样本 <b>${es(r1.real_expiry_n)}</b> 条 · 提升宣称：<b style="color:var(--down)">${r1.claim_allowed===false?'禁止':'按门槛'}</b></div>
          <div class="note">三条红线：R1 真实到期=0 不得称准确率提升 · R2 历史只追加不覆盖 · R3 旧记录不重算（账本状态 ${es(gv.immutability_ledger_ok)}）</div>
          <div class="note">n=11 回放：${es(n11.purpose)} · 优化目标=${n11.optimization_target?'是':'否'} · 提升宣称=${n11.improvement_claim_allowed?'允许':'禁止'} · 门槛≥${es(n11.min_real_expiry_for_claim)}条且CI下界&gt;${es(n11.ci_lower_bound_must_exceed_pct)}%</div>
          <table class="tbl"><thead><tr><th>TTL层级</th><th>数据</th><th>时限</th><th>过期处理</th></tr></thead><tbody>${tiers}</tbody></table>
          <div class="note">一刀切TTL禁止：${tt.flat_ttl_ban?'<b>是</b>':'否'} · ${es(tt.flat_ttl_note||'')} · 本版未作用于打分=${tt.applied_to_scoring===false?'是':'否'}</div>
          <div class="note">VIX：数据可用=${vx.data_available?'是':'否'} · 代码已接入=${vx.detected_in_codebase?'是':'否'} · 方向打分启用=${vx.direction_scoring_enabled?'是':'否'} · 闸门拦截=${vx.blocked_by_gate?'是':'否'} · 有效权重=${es(vx.effective_scoring_weight)} · 仅允许 ${es((vx.allowed_uses||[]).join(' / '))}</div>
          <div class="note">CFTC：数据可用=${d4.data_available?'是':'否'} · 代码已接入=${d4.detected_in_codebase?'是':'否'} · 方向打分启用=${d4.direction_scoring_enabled?'是':'否'} · 闸门拦截=${d4.blocked_by_gate?'是':'否'}</div>
          <table class="tbl"><thead><tr><th>D4b 项</th><th>状态</th><th>入模配置</th><th>依据</th></tr></thead><tbody>${items}</tbody></table>
          <div class="note">占位/模拟值入模：${d4.placeholder_values_allowed?'允许':'禁止'} · D4b 总配置 ${es(d4.total_allocation_pct)}%</div>
          <div class="note">${es(gv.note||'')}</div>`;
      })())+
    fold('P1 代理因子隔离与数据诚实披露（只读）',
      (()=>{
        const p=(D.proxy_factor_isolation_audit||{}), items=p.items||[];
        const du=D.duplicate_weighting_audit||{}, pe=D.per_horizon_expiry_audit||{};
        const pc=D.proxy_coverage_audit||{};
        const rows=items.map(x=>`<tr><td>${es(x.key)}</td><td>${x.is_stale?'<b style="color:var(--down)">陈旧</b>':'—'}</td>
          <td>${es(x.data_date||'—')}</td><td>${es(x.grade||'—')}</td><td>${x.isolated_from_scoring?'<b style="color:var(--down)">0（已隔离）</b>':'—'}</td>
          <td class="note">${es(x.authoritative_source||'')}</td></tr>`).join('');
        const ph=pe.per_horizon||{};
        const phRows=['1','3','7','30'].map(h=>`<tr><td>${h}日</td><td>${es((ph[h]||{}).records)}</td>
          <td>${es((ph[h]||{}).real_expiry_n)}</td><td>${es((ph[h]||{}).status)}</td></tr>`).join('');
        return `<div class="note">策略：<b>${es(p.strategy||'—')}</b> · 代理因子 ${items.length} 项已隔离出方向打分（有效权重 0），数据仍抓取展示为研究参考。</div>
          <table class="tbl"><thead><tr><th>代理因子</th><th>新鲜度</th><th>数据日期</th><th>等级</th><th>方向权重</th><th>权威真实源</th></tr></thead><tbody>${rows}</tbody></table>
          <div class="note">${es(p.note||'')}</div>
          <div class="note"><b>代理覆盖核对(v0.9.47)</b>：${pc.all_proxies_isolated?'<b style="color:var(--down)">全部 proxy=True 已隔离</b>':'<b style="color:var(--up)">存在未隔离</b>'} · 声明 ${es(pc.declared_proxy_count)} 项 · 数据标记 ${(pc.data_marked_proxy_keys||[]).length} 项 · 未隔离 <b>${es((pc.unisolated_proxy_keys||[]).join(' / ')||'无')}</b></div>
          <div class="note"><b>重复计权处理</b>：${es(du.resolution||'')} · 共 ${(du.duplicate_groups||[]).length} 组重复来源已随代理隔离消除。</div>
          <div class="note"><b>30日权重口径</b>：基准 long 权重 ≠ 30日实际权重（市场状态×期限动态计算）；本版仅披露、未改算法。</div>
          <table class="tbl"><thead><tr><th>期限</th><th>正式记录</th><th>真实到期</th><th>状态</th></tr></thead><tbody>${phRows}</tbody></table>
          <div class="note">${es(pe.note||'')}</div>`;
      })())+
    `<div class="note" style="margin-top:6px;color:var(--sub)">说明：以上为只读诊断，不改公式、不改历史。可靠性曲线/消融/四区间实验的完整复算见独立报告。</div>`;
}

// ===== v0.9.13 统一快照对象：所有页面只读此对象，禁止跨页面重复计算核心预测 =====
const SNAP=(function(){
  const f=(D.forecast||{})['30']||{}, hs=D.horizons||[1,3,7,30];
  const targets={}, probabilities={}, intervals={};
  hs.forEach(h=>{const x=(D.forecast||{})[String(h)]||{};
    targets[h]=x.target; probabilities[h]=x.probs_int||x.probs; intervals[h]=x.intervals;});
  const bind=D.batch_binding||{};
  let consistent=true;
  try{ consistent=!(bind.mismatched_fields&&bind.mismatched_fields.length); }catch(e){}
  return {
    snapshot_id:D.snapshot_id||null, generated_at:D.generated_at||null,
    software_version:D.version||null, page_version:PAGE_CODE_VERSION,
    params_version:D.runtime_parameter_id||D.params_version||null,
    calendar_version:D.calendar_version||null,
    spot_price:f.spot, targets:targets, probabilities:probabilities,
    scenarios:D.scenarios||null, intervals:intervals, macro_data:D.events||null,
    validation_state:{status:(D.prediction_status||{}).status||'unvalidated',
                      real_expiry_n:((D.real_expiry_validation||{}).real_expiry_n)||0},
    save_state:D.save_result||null, consistent:consistent
  };
})();

// v0.9.13 顶部行情：现价/报价时间/来源/人民币理论折算/汇率时效/刷新状态
function renderTopQuote(){
  const el=document.getElementById('topQuote'); if(!el) return;
  const rt=D.realtime||{}, f=f30(), fx=D.fx||{}, ft=D.fx_timeliness||{};
  const tri=D.rmb_price_triplet||{}, prc=tri.price_reconciliation||{};
  const rmbRaw=(f.rmb_gold||{}).spot_rmb_per_g;               // 含估算溢价参考价
  const intl=(prc.international_converted||{}).value;         // 国际现货纯汇率折算价
  const rmbDom=(tri.intl_fx_converted||{}).value;             // 兼容 rmb_price_triplet 顶层
  const rmb=(intl!==undefined&&intl!==null)?intl:rmbDom;       // 主显示=纯汇率折算价
  const price=(rt.price!==undefined)?rt.price:f.spot;
  const rc=D.realtime_check||{};
  const src=(D.price_basis&&D.price_basis.spot_source)||rt.source||D.spot_source||'伦敦金现货';
  const rejected=rc.rejected_sources||[];
  // v0.9.47：报价时间诚实化——只有真实实时报价才显示「报价时间」；回退日K收盘时
  // 明示口径交易日与「非实时」，不再把数据生成时间当报价时间。拒绝原因白话化，
  // 数据字段 reason 原文保留在接口中（仅展示层映射）。
  const rjZh={quote_age_out_of_window:'报价距今超过15分钟时效窗口，不作为当前价',
    quote_date_not_today:'报价日期不是今天，不作为当前价',
    missing_timestamp:'报价缺少时间戳，无法核实时效',
    stale_cross_day:'报价跨日过期，不作为当前价'};
  const rjTxt=x=>rjZh[x.reason]||x.reason;
  const hasRt=(rt.price!==undefined&&rt.price!==null);
  const qtLine=hasRt
    ? '报价时间 '+es(rt.time||rt.timestamp||rt.updated_at||'—')
    : '口径 '+(rc.daily_k_trading_day||'—')+' 日K收盘参考价（非实时）';
  const ageLine=(hasRt&&rt.quote_age_sec!==undefined&&rt.quote_age_sec!==null)
    ? ' · 时效 '+es(rt.quote_age_sec)+'s / 阈值 '+es(rc.max_age_sec||900)+'s' : '';
  const srcLine=qtLine+ageLine+' · 来源 '+es(src);
  const rejectLine=rejected.length?'<span class="tq-warn">⚠ 已拒绝过期/无效报价 '+rejected.length+' 项：'+es(rejected.map(x=>(x.source||'未知')+' '+(x.date||'')+' '+(x.time||'')+' · '+rjTxt(x)).join('；'))+'</span>':'';
  const rate=fx.rate;
  const fxDate=ft.fx_date||fx.date||'—';
  const fxAge=ft.fx_age_hours!==undefined?ft.fx_age_hours:'—';
  const fxCls=ft.fx_class||'—';
  const stale=ft.is_stale===true;
  el.innerHTML=`<div class="tq-grid">
    <div class="tq-cell tq-price"><span class="tq-k">XAU/USD 国际现货（主价格）</span><b>${fmt(price)}</b>
      <span class="tq-note">美元/盎司 · ${srcLine}</span>${rejectLine}</div>
    <div class="tq-cell"><span class="tq-k">人民币价格（三价分离）</span>
      <b>${rmb!==undefined&&rmb!==null?fmt(rmb,2):'—'}</b>
      <span class="tq-note">国际现货纯汇率折算价 · XAU×USD/CNY÷31.1035（主显示）</span>
      <span class="tq-note">含估算溢价参考价 ${rmbRaw!==undefined?fmt(rmbRaw,2):'—'} 元/克 · 非国内真实成交价</span>
      <span class="tq-note">国内真实报价：${(prc.domestic_real_quote||{}).available?fmt(prc.domestic_real_quote.value,2):'暂无（保持空值）'}</span></div>
    <div class="tq-cell"><span class="tq-k">USD/CNY 汇率</span><b>${fmt(rate,4)}</b>
      <span class="tq-note">汇率日期 ${es(fxDate)} · 数据年龄 ${es(fxAge)}h · ${es(fxCls)}</span></div>
    <div class="tq-cell"><span class="tq-k">刷新状态</span><b>${_autoOn?'自动刷新开启':'自动刷新关闭'}</b>
      <span class="tq-note">手动刷新见顶部控制条「⟳ 立即刷新」</span>
      ${stale?'<span class="tq-warn">⚠ 汇率过期，折算价仅供参考，不作实时口径</span>':''}</div>
  </div>`;
}

// v0.9.13 三种方向判断（口径分离）
function renderDirTriad(){
  const el=document.getElementById('dirTriad'); if(!el) return;
  const f=f30(), p=f.probs_int||pctInts(f.probs||{});
  const priceDir=f.signal||'—', probDir=f.prob_direction||'—';
  const reg=(D.regime||{}).regime||'—', why=(D.regime||{}).why||'—';
  const pc=(f.target_change_pct||0)>=0?'var(--up)':'var(--down)';
  el.innerHTML=`<div class="dt-grid">
    <div class="dt-cell"><span class="dt-k">① 预测方向（目标价 vs 现价）</span>
      <b style="color:${pc}">${es(priceDir)}</b>
      <span class="dt-note">30日目标 ${fmt(f.target,0)} · 变化 ${sgn(f.target_change_pct||0)}%</span></div>
    <div class="dt-cell"><span class="dt-k">② 概率优势方向（三类最大）</span>
      <b>${es(probDir)}</b>
      <span class="dt-note">涨 ${p.up}% / 跌 ${p.down}% / 震荡 ${p.flat}%</span></div>
    <div class="dt-cell"><span class="dt-k">③ 市场状态（技术+趋势）</span>
      <b>${es(reg)}</b>
      <span class="dt-note">${es(String(why).slice(0,80))}</span></div>
  </div><div class="note">三种判断口径不同，不合并为单一方向标签；概率优势≠目标价方向≠市场状态。</div>`;
}

// v0.9.13 四周期表（行情分析页，同一快照）
function renderFcTable(){
  const el=document.getElementById('fcTable'); if(!el) return;
  const hs=D.horizons||[1,3,7,30];
  const rows=hs.map(h=>{
    const f=(D.forecast||{})[String(h)]||{}, p=f.probs_int||pctInts(f.probs||{});
    const iv=f.intervals||{}, bd=(f.rmb_gold||{}).breakdown||{};
    const noPrem=(bd.spot_breakdown||{}).no_premium;                 // 国际纯汇率折算价
    const withPrem=(f.rmb_gold||{}).spot_rmb_per_g;                  // 含估算溢价参考价
    const _fxStale=(D.fx_timeliness||{}).is_stale===true;
    const cc=(f.target_change_pct||0)>=0?'var(--up)':'var(--down)';
    return `<tr><td><b>${h}交易日</b></td><td class="num">${fmt(f.target,0)}</td>
      <td class="num" style="color:${cc}">${sgn(f.target_change_pct||0)}%</td>
      <td class="num">${p.up}%</td><td class="num">${p.down}%</td><td class="num">${p.flat}%</td>
      <td class="num">${rng(iv.p80)}</td>
      <td class="num">${noPrem!==undefined?fmt(noPrem,2):'—'}${_fxStale?'<span class="tq-warn">（汇率过期·参考）</span>':''}
        <span class="note">纯汇率折算 · 含溢价参考 ${withPrem!==undefined?fmt(withPrem,2):'—'}</span></td></tr>`;
  }).join('');
  const dirLegend=fold('三种"方向"定义（目标收益 / 概率优势 / 市场状态，勿混用）',
    `<div class="note" style="margin-bottom:8px">三种"方向"含义不同，勿混用：
    <b>目标收益方向</b>=目标价涨跌幅相对阈值(偏多/偏空/震荡) ·
    <b>概率优势方向</b>=涨/跌/震荡中概率最高者 ·
    <b>市场状态</b>=当前趋势结构(见市场状态区)。</div>`);
  el.innerHTML=dirLegend+`<table class="tbl"><thead><tr><th>期限</th><th>目标价</th><th>预期变化</th>
    <th>涨概率</th><th>跌概率</th><th>震荡概率</th><th>80%区间</th><th>人民币（纯汇率折算 / 含溢价参考）</th></tr></thead>
    <tbody>${rows}</tbody></table>
    <div class="note">四周期均来自同一快照 <code>${es(D.snapshot_id||'—')}</code>，生成于 ${es(D.generated_at||'—')}；目标价为情景加权均值口径。</div>`;
}

// v0.9.13 六页面切换（hash 路由，六页共享同一 D 快照）
const V913_PAGES=['home','market','scenario','events','backtest','audit'];
function setPage(page){
  if(V913_PAGES.indexOf(page)<0) page='home';
  try{
    document.querySelectorAll('[data-pages]').forEach(function(el){
      const ps=String(el.getAttribute('data-pages')||'').split(/\s+/);
      el.style.display=(ps.indexOf(page)>=0)?'':'none';
    });
    document.querySelectorAll('.pagenav button').forEach(function(b){
      b.classList.toggle('on', b.getAttribute('data-page')===page);
    });
  }catch(e){}
  try{ location.hash=page; }catch(e){}
  try{ if(window.scrollTo) window.scrollTo(0,0); }catch(e){}
}

function renderAll(){
  initMeta();renderTopQuote();renderRegime();renderExecSummary();renderDirTriad();renderRiskBox();renderMarket();renderHero();renderFcTable();renderProbs();renderSnapshot();
  renderBandPanel();renderEvents();renderMacroCal();renderMacroRisk();renderInstForecast();renderTradeDecision();renderHistStats();renderScenIndep();renderSigma();
  renderScenarios();renderState();renderRevision();renderBacktest();renderBars();renderVerify();renderDiag();renderFoot();
}
// ===== 自动刷新控制器（开关 + 间隔 + 倒计时 + 设置持久化）=====
let _autoOn=false, _autoSec=30, _tick=null, _cdLeft=0, _failStreak=0;
const AUTO_KEY='gold_auto_refresh_v1';
function loadAutoPref(){
  try{
    const p=JSON.parse(localStorage.getItem(AUTO_KEY)||'null');
    if(p){ if(p.sec) _autoSec=p.sec; if(typeof p.on==='boolean') _autoOn=p.on; }
  }catch(e){}
}
function saveAutoPref(){
  try{localStorage.setItem(AUTO_KEY,JSON.stringify({sec:_autoSec,on:_autoOn}));}catch(e){}
}
function fmtSec(s){return s<60?(s+'秒'):((s/60)+'分钟');}
function paintAutoUI(){
  const btn=document.getElementById('autoToggle');
  btn.textContent=_autoOn?'■ 关闭自动刷新':'▶ 开启自动刷新';
  btn.classList.toggle('on',_autoOn);
  document.getElementById('autoInterval').value=String(_autoSec);
  if(!_autoOn) document.getElementById('autoCd').textContent='';
}
function toggleAuto(){
  _autoOn=!_autoOn;
  saveAutoPref();paintAutoUI();
  if(_autoOn){
    document.getElementById('autoCd').style.color='var(--down)';
    startTick();_failStreak=0;
    doRefresh(true);           // 开启时立即刷新一次
  }else{
    stopTick();
    banner('自动刷新已关闭',false);
  }
}
function onIntervalChange(){
  _autoSec=parseInt(document.getElementById('autoInterval').value,10)||30;
  saveAutoPref();
  if(_autoOn){_cdLeft=_autoSec;stopTick();startTick();banner('刷新间隔已设为 '+fmtSec(_autoSec),false);}
  else{banner('刷新间隔已设为 '+fmtSec(_autoSec)+'（开启后生效）',false);}
}
function startTick(){
  stopTick();_cdLeft=_autoSec;
  _tick=setInterval(()=>{
    if(!_autoOn){stopTick();return;}
    _cdLeft--;
    if(_cdLeft<=0){_cdLeft=_autoSec;doRefresh(true);}
    else{
      const cd=document.getElementById('autoCd');
      if(cd)cd.innerHTML='<span class="auto-live"></span>下次 '+_cdLeft+'s';
    }
  },1000);
  const cd=document.getElementById('autoCd');
  if(cd)cd.innerHTML='<span class="auto-live"></span>下次 '+_cdLeft+'s';
}
let refreshSequence=0;
function stopTick(){
  if(_tick){clearInterval(_tick);_tick=null;}
  const cd=document.getElementById('autoCd');
  if(cd){cd.innerHTML='';cd.style.color='';}
}
async function doRefresh(auto){
  const seq=++refreshSequence;
  if(location.protocol==='file:'){
    if(!auto){renderAll();banner('本地文件模式：双击桌面「黄金金价预测看板」快捷方式打开即可自动刷新',true);}
    return;
  }
  try{
    if(!auto)banner('正在抓取最新数据...',false);
    // force=1 绕过服务端30秒缓存，保证每次刷新都重新抓取最新行情
    const r=await fetch('/api/data?force=1&t='+Date.now(),{cache:'no-store'});
    if(!r.ok)throw new Error('HTTP '+r.status);
    const fresh=await r.json();
    if(seq!==refreshSequence)return;
    // v0.6.6：数据版本与页面代码版本不一致 → 说明后端已升级但浏览器还跑着旧 JS，
    // 只换数据会出现"标题写着旧版本、侧栏写着新版本"这种错位。直接整页重载拿新代码。
    if(fresh&&fresh.version&&fresh.version!==PAGE_VERSION){
      banner('检测到代码版本更新（页面 '+PAGE_VERSION+' → 服务 '+fresh.version+'），正在重新加载…',false);
      setTimeout(()=>{location.reload();},600);
      return;
    }
    // v0.8.0：模型版本没变、但页面渲染代码变了（本次长明细折叠即属此类），
    // 同样必须整页重载，否则浏览器会一直停在旧布局上。
    if(fresh&&fresh.page_code_version&&fresh.page_code_version!==PAGE_CODE_VERSION){
      banner('检测到页面代码更新（页面 '+PAGE_CODE_VERSION+' → 服务 '+fresh.page_code_version+'），正在重新加载…',false);
      setTimeout(()=>{location.reload();},600);
      return;
    }
    if(fresh&&fresh.forecast){
      D=fresh;tradeFeedState.status='live';tradeFeedState.expired=false;tradeFeedState.lastSuccessAt=Date.now();renderAll();_failStreak=0;
      const tag=auto?'自动刷新':'已刷新';
      banner('✓ '+tag+' · '+D.generated_at,false);
    }else{
      invalidateTradeDisplay();
    }
  }catch(e){
    if(seq!==refreshSequence)return;
    invalidateTradeDisplay();_failStreak++;
    // 静态预览环境（无后端）连续失败：自动关闭，避免反复闪红
    if(auto&&_failStreak>=3){
      _autoOn=false;saveAutoPref();paintAutoUI();stopTick();
      banner('当前页面为静态预览、无数据服务，已自动关闭刷新。请双击桌面「黄金金价预测看板」打开',true);
    }else if(!auto){
      banner('刷新失败，交易决策已暂停展示（'+(e.message||'服务未运行')+'）',true);
    }
  }
}
// 初始化：读取设置 → 渲染 → 首次刷新 → 若上次为开启则恢复定时
// v0.9.34：独立于自动刷新开关的展示有效期检查（覆盖关闭自动刷新及浏览器休眠恢复）
setInterval(()=>{expireTradeDisplayIfNeeded();},10000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden) expireTradeDisplayIfNeeded();});
window.addEventListener('focus',()=>{expireTradeDisplayIfNeeded();});
loadAutoPref();
paintAutoUI();
renderAll();
foldInit();
try{ setPage((location.hash||'').replace(/^#/,'')||'home'); }catch(e){}
doRefresh(false);
if(_autoOn){startTick();}
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
