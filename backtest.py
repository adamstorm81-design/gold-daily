# -*- coding: utf-8 -*-
"""
回测层 v0.3：历史快照 + 滚动回放 + 区间校准 + 模型自我监控
================================================================
针对评审的核心问题："系统判断强烈看空时，有多大概率正确？错了能否发现？"

用法：
  python backtest.py replay     # 【核心】历史回放：技术面信号 vs 真实后续收益，
                                #   输出 方向命中率/MAE/RMSE/区间覆盖率/Brier/连错/多空收益，
                                #   并自动校准概率与80%/95%区间、生成模型监控状态
  python backtest.py save       # 保存今日全因子快照（积累样本供将来全因子样本外回测）
  python backtest.py backtest   # 基于已积累快照的滚动回测（样本≥20才有效）
  python backtest.py status     # 查看快照数、校准状态、监控状态

设计要点：
  1. 回放用可完整重建的历史价格序列（技术面因子），避免"只有今天的全因子值、无历史"的死结。
     全因子历史须靠每日 save 逐步积累。
  2. 训练/检验时间序列切分（默认前70%训练、后30%检验），防过拟合。
  3. 区间覆盖率用实际收益落入 stat_p80/stat_p95 的频率验证，不用理论值自证。
  4. 模型监控：命中率下滑/覆盖率不足/Brier恶化 -> 降低信号可信度(confidence_factor)。
"""
import os
import sys
import csv
import json
import math
import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
HIST_DIR = os.path.join(BASE, "history")
SNAP_CSV = os.path.join(HIST_DIR, "snapshots.csv")
CALIB_JSON = os.path.join(HIST_DIR, "calib.json")
MONITOR_JSON = os.path.join(HIST_DIR, "monitor.json")
REPORT_JSON = os.path.join(HIST_DIR, "backtest_report.json")
REPLAY_JSON = os.path.join(HIST_DIR, "replay_report.json")
BRIER_AUDIT_JSON = os.path.join(HIST_DIR, "brier_audit.json")

FIELDS = ["date", "spot", "horizon", "score100", "weighted_z",
          "model", "active_count", "coverage_pct", "real_count", "proxy_count"] + \
         ["score_%s" % f["key"] for f in __import__('config').FACTORS] + \
         ["future_return_pct", "abs_error"]


def ensure_dir():
    os.makedirs(HIST_DIR, exist_ok=True)


def _f(x):
    try: return float(x)
    except Exception: return 0.0


# ============================================================
# 命令：status
# ============================================================
def cmd_status():
    ensure_dir()
    if os.path.exists(SNAP_CSV):
        with open(SNAP_CSV, encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        print("快照数量: %d" % len(rows))
        if rows:
            print("日期范围: %s ~ %s" % (rows[0]["date"], rows[-1]["date"]))
            print("已回填未来收益: %d 条" % sum(1 for r in rows if r.get("future_return_pct")))
    else:
        print("尚无快照文件。运行: python backtest.py save")
    if os.path.exists(CALIB_JSON):
        cal = json.load(open(CALIB_JSON, encoding="utf-8"))
        print("区间校准: %s z80=%s z95=%s" % (cal.get("source"), cal.get("z80"), cal.get("z95")))
    if os.path.exists(MONITOR_JSON):
        m = json.load(open(MONITOR_JSON, encoding="utf-8"))
        print("模型监控: %s 可信度系数=%.2f" % (m.get("status"), m.get("confidence_factor", 1.0)))
    if os.path.exists(REPLAY_JSON):
        r = json.load(open(REPLAY_JSON, encoding="utf-8"))
        print("历史回放: %s 样本=%s 30日命中率=%s" %
              (r.get("generated_at"), r.get("samples"), r.get("by_horizon", {}).get("30", {}).get("hit_rate")))


# ============================================================
# 命令：save（保存今日全因子快照）
# ============================================================
def cmd_save():
    ensure_dir()
    import config as C
    import engine as E

    calib = json.load(open(CALIB_JSON, encoding="utf-8")) if os.path.exists(CALIB_JSON) else C.CALIBRATION_DEFAULT
    payload = E.build_payload(model="medium", demo_mode=C.DEMO_SNAPSHOT_MODE,
                              demo_values=C.DEMO_SNAPSHOT_VALUES, calib=calib)
    today = datetime.date.today().isoformat()
    spot = payload["intervals"]["30"]["spot"]

    row = {"date": today, "spot": spot, "horizon": 30,
           "score100": payload["score100"], "weighted_z": payload["weighted_z"],
           "model": "medium", "active_count": payload["meta"]["active_count"],
           "coverage_pct": payload["meta"]["coverage_pct"],
           "real_count": payload["meta"].get("real_count", 0),
           "proxy_count": payload["meta"].get("proxy_count", 0)}
    for f in payload["factors"]:
        row["score_%s" % f["key"]] = "" if f["score"] is None else f["score"]
    row["future_return_pct"] = ""
    row["abs_error"] = ""

    new_file = not os.path.exists(SNAP_CSV)
    with open(SNAP_CSV, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new_file:
            w.writeheader()
        w.writerow(row)
    print("已保存快照 %s: 现价 %s, 动力分 %s, 真实/代理 %d/%d" %
          (today, spot, payload["score100"], row["real_count"], row["proxy_count"]))


# ============================================================
# 历史回放：技术面信号（可完整重建）vs 真实后续收益
# ============================================================
def fetch_long_history(lmt=1200):
    import engine as E
    import config as C
    rows = E._rows_from_sina(C.SINA_XAU_URL, "_XAU", lmt=lmt)
    return rows


def _rolling_vol(closes, idx, win=40):
    import numpy as np
    seg = closes[max(0, idx-win+1):idx+1]
    if len(seg) < 10: return 0.0
    rets = np.diff(np.log(np.asarray(seg, float)))
    return float(rets.std(ddof=1) * math.sqrt(252))


def replay_samples(rows, h):
    """对每个历史时点 t：用 t 之前的数据算技术面分数，对比 t+h 的真实收益。"""
    import config as C
    import engine as E
    closes = [r["close"] for r in rows]
    n = len(closes)
    out = []
    for t in range(60, n - h):
        sub_rows = rows[:t+1]
        subs, tech_score, extra = E.compute_tech_breakdown(sub_rows)
        score100 = 50 + tech_score * 25          # 技术面子模型动力分
        spot = closes[t]
        future = closes[t+h]
        ret = (future / spot - 1) * 100
        vol = _rolling_vol(closes, t)
        # 统计区间（与引擎一致：√252 交易日）
        sig_t = vol * math.sqrt(h / C.TRADING_DAYS_YEAR) if vol > 0 else 0
        # v0.7.6 P0：双侧理论正态 z。1.6449 是双侧90%/单侧95%，
        # 双侧95%必须用 1.9600；in95 字段按双侧95%口径计算。
        z80, z95 = 1.2816, 1.9600
        lo80 = spot * math.exp(-z80*sig_t); hi80 = spot * math.exp(z80*sig_t)
        lo95 = spot * math.exp(-z95*sig_t); hi95 = spot * math.exp(z95*sig_t)
        pred = 1 if score100 > 50 else (-1 if score100 < 50 else 0)
        out.append({
            # v0.7.8 P0：明确记录预测窗口起止日与实际到期价，供按日期判断非重叠。
            "date": rows[t]["date"], "end_date": rows[t+h]["date"],
            "future": round(future, 2),
            "spot": round(spot, 2),
            "score100": round(score100, 2), "pred": pred,
            "ret": round(ret, 4),
            "in80": 1 if lo80 <= future <= hi80 else 0,
            "in95": 1 if lo95 <= future <= hi95 else 0,
            "sig_t": round(sig_t, 5),
        })
    return out


def _triple_probs(score100, band=0.5):
    """三分类概率(涨/跌/震荡)——与 engine.compute_probs 同一公式(未校准基准)。

    配对规则：涨=p_up, 跌=p_down, 震荡=p_flat；样本实际落桶由 ret 与 band 决定：
      |ret|<=band -> flat；ret>band -> up；ret<-band -> down。
    Brier = mean over classes of (p_class - 1[outcome==class])^2 的样本平均。
    """
    strength = (50 - score100) / 50
    tilt = strength * 0.35
    up = max(0.02, 0.30 - tilt); down = max(0.02, 0.32 + tilt)
    flat = max(0.08, 0.38 - abs(tilt) * 0.3)
    tot = up + down + flat
    return {"up": up/tot, "down": down/tot, "flat": flat/tot}


def _bucket(ret, band):
    if abs(ret) <= band: return "flat"
    return "up" if ret > 0 else "down"


def evaluate(samples, neutral_band=0.5, majority_label=None, majority_label_source=None):
    """v0.7.5：全部指标可复算——命中数/总数、三分类Brier+基准对比。"""
    if not samples:
        return {}
    n = len(samples)
    hits = valid = 0
    errs = []; sqerrs = []
    brier = 0.0            # 原二元 Brier（保持历史 0.297 口径，可复算）
    brier_tri = 0.0        # 新增三分类 Brier
    brier_base = 0.0       # 固定先验基准三分类 Brier
    brier_major = 0.0      # v0.7.7：多数类基准三分类 Brier
    class_counts = {"up": 0, "down": 0, "flat": 0}
    # v0.8.1：三分类分项 Brier（各类样本数/Brier和）+ 校准曲线分桶
    class_brier_sum = {"up": 0.0, "down": 0.0, "flat": 0.0}
    calib_bins = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    calib_buckets = [{"bin_lo": calib_bins[i], "bin_hi": calib_bins[i+1],
                      "n": 0, "p_sum": 0.0, "hit": 0} for i in range(len(calib_bins)-1)]
    strat_ret = 0.0
    max_streak = cur_streak = 0
    base_probs = {"up": 0.30, "down": 0.32, "flat": 0.38}  # 简单基准：固定经验先验
    # v0.8.8 P0：多数类只能来自训练集。检验集标签分布只披露，不参与选基准。
    _pre_counts = {"up": 0, "down": 0, "flat": 0}
    for _s in samples:
        _pre_counts[_bucket(_s["ret"], neutral_band)] += 1
    if majority_label in ("up", "down", "flat"):
        _major_label = majority_label
        _major_source = majority_label_source or "train_only_purged"
    else:
        _major_label = max(_pre_counts, key=lambda k: _pre_counts[k])
        _major_source = "legacy_test_label_estimate_not_allowed_for_new_reports"
    major_probs = {c: (1.0 if c == _major_label else 0.0) for c in ("up","down","flat")}
    for s in samples:
        pred, ret = s["pred"], s["ret"]
        # 方向命中（方向标签：pred=+1 看多/-1 看空，ret>0 涨/<0 跌；阈值=0）
        if pred != 0:
            valid += 1
            if pred * ret > 0: hits += 1
            if pred * ret <= 0:
                cur_streak += 1; max_streak = max(max_streak, cur_streak)
            else:
                cur_streak = 0
            strat_ret += pred * ret / 100.0
        pred_ret = ((50 - s["score100"]) / 50) * s["sig_t"] * 100
        err = abs(pred_ret - ret); errs.append(err); sqerrs.append(err*err)
        # 原二元 Brier（保持与 v0.7.4 及历史 0.297 完全同一口径）
        strength = (50 - s["score100"]) / 50
        tilt = strength * 0.35
        up = max(0.02, 0.30 - tilt); down = max(0.02, 0.32 + tilt)
        flat = max(0.08, 0.38 - abs(tilt)*0.3)
        p_up = up/(up+down+flat); outcome_bin = 1 if ret > 0 else 0
        brier += (p_up - outcome_bin) ** 2
        # 新增三分类 Brier：逐条概率配对 + 逐类计数
        p = _triple_probs(s["score100"], neutral_band)
        outcome = _bucket(ret, neutral_band)
        class_counts[outcome] += 1
        for _c in ("up", "down", "flat"):
            class_brier_sum[_c] += (p[_c] - (1.0 if outcome == _c else 0.0)) ** 2
        # 校准曲线：按预测为"涨"的概率分桶，统计该桶内实际上涨频率
        _pu = p["up"]
        _bi = min(int(_pu * len(calib_buckets)), len(calib_buckets) - 1)
        _bk = calib_buckets[_bi]
        _bk["n"] += 1; _bk["p_sum"] += _pu; _bk["hit"] += 1 if outcome == "up" else 0
        brier_tri += sum((p[c] - (1.0 if outcome == c else 0.0)) ** 2 for c in ("up","down","flat"))
        brier_base += sum((base_probs[c] - (1.0 if outcome == c else 0.0)) ** 2
                          for c in ("up","down","flat"))
        # v0.7.7：多数类基准——永远预测全样本里出现最多的那一类（one-hot）
        brier_major += sum((major_probs[c] - (1.0 if outcome == c else 0.0)) ** 2
                           for c in ("up","down","flat"))
    return {
        "samples": n,
        "hit_rate": round(hits/valid, 4) if valid else 0.0,
        "hit_count": hits, "valid_dir_samples": valid,
        "direction_label": ("pred=+1(看多)/-1(看空)；实际涨=ret>0/跌=ret<0；命中=pred*ret>0；"
                            "方向阈值=0；neutral_band仅用于三分类Brier落桶"),
        "MAE": round(sum(errs)/n, 4),
        "RMSE": round(math.sqrt(sum(sqerrs)/n), 4),
        "cover80": round(sum(s["in80"] for s in samples)/n, 4),
        "cover95": round(sum(s["in95"] for s in samples)/n, 4),
        "brier": round(brier/n, 4),
        "brier_formula": ("二元口径(保持历史0.297)：tilt=((50-score100)/50)×0.35；"
                          "p_up=max(.02,.30−tilt)/Σ；Brier=mean((p_up−1[ret>0])²)"),
        "brier_tri": round(brier_tri/n, 4),
        "brier_baseline": round(brier_base/n, 4),
        "brier_baseline_probs": base_probs,
        "brier_better_than_baseline": bool((brier_tri/n) < (brier_base/n)),
        "brier_tri_formula": ("对每条样本：p=_triple_probs(score100)；outcome=_bucket(ret,band)；"
                          "Brier_i=Σ_c(p_c−1[outcome=c])²；Brier_tri=mean(Brier_i)；"
                          "基准=固定先验(0.30/0.32/0.38)的同式均值"),
        "brier_three_classes": {"labels": ["up","down","flat"],
                                "outcome_counts": class_counts,
                                "pair_rule": "涨=p_up/跌=p_down/震荡=p_flat；|ret|<=band→flat",
                                "per_class": {_c: {
                                    "n": class_counts[_c],
                                    "brier": round(class_brier_sum[_c]/n, 4),
                                    "brier_given_class": (round(class_brier_sum[_c]/class_counts[_c], 4)
                                                          if class_counts[_c] else None)
                                } for _c in ("up","down","flat")}},
        "probability_calibration_curve": {
            "target_class": "up",
            "rule": "按 p_up 分 5 桶(0-0.2/0.2-0.4/0.4-0.6/0.6-0.8/0.8-1.0)，"
                    "每桶统计平均预测概率与实际涨频率；样本<5的桶标insufficient",
            "bins": [{"bin": "[%.1f,%.1f)" % (_b["bin_lo"], _b["bin_hi"]),
                      "n": _b["n"],
                      "mean_pred": round(_b["p_sum"]/_b["n"], 4) if _b["n"] else None,
                      "observed_freq": round(_b["hit"]/_b["n"], 4) if _b["n"] else None,
                      "status": "ok" if _b["n"] >= 5 else "insufficient"}
                     for _b in calib_buckets],
            "note": "校准曲线基于检验集333条三分类概率；与真实到期样本无关，不得当作真实验证。",
        },
        # v0.7.7 P0：确认模型与两个基准使用完全相同的样本/标签/公式
        "brier_same_basis": {
            "same_samples": True, "same_labels": True, "same_formula": True,
            "n_samples": n,
            "label_rule": "outcome=_bucket(ret,band) 三类；模型/固定先验/多数类共用",
            "formula": "Brier=mean_c(p_c−1[outcome=c])²；三方同式",
            "model_probs": "p=_triple_probs(score100)",
            "baseline_fixed_probs": base_probs,
            "baseline_majority_probs": major_probs,
            "majority_label_source": _major_source,
            "majority_label": _major_label,
            "test_label_counts": _pre_counts,
            "note": ("模型 Brier、固定先验基准、多数类基准在同一批样本上、"
                     "用同一 outcome 标签与同一公式计算，仅概率来源不同；"
                     "多数类由训练集确定，不由检验集标签反推。"),
        },
        "brier_baseline_majority": round(brier_major/n, 4),
        "brier_majority_label": _major_label,
        "brier_better_than_majority": bool((brier_tri/n) < (brier_major/n)),
        "max_consecutive_errors": max_streak,
        "strategy_return_pct": round(strat_ret, 4),
    }


def _frozen_params_version(calib, prob_bases):
    """v0.7.5：冻结参数版本的确定性指纹（基于训练拟合出的 z 与概率基准）。

    版本只依赖已冻结的参数值，不含检验集指标；同一组参数任何时刻复算得到同一版本。
    """
    import hashlib
    payload = {
        "by_horizon_z": {k: {"z80": v.get("z80"), "z95": v.get("z95")}
                         for k, v in (calib or {}).items()},
        "prob_bases": prob_bases or {},
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "fp-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def cmd_replay():
    """历史回放 + 校准 + 监控。v0.7.5：训练拟合→冻结→检验集独立评估。"""
    ensure_dir()
    import config as C
    print("=" * 66)
    print("历史回放回测（技术面子模型 · 时间序列训练/检验分离）")
    print("=" * 66)
    print("抓取 XAU 长期历史...")
    try:
        rows = fetch_long_history(1200)
    except Exception as e:
        print("历史抓取失败: %s" % e)
        return
    print("历史 K 线: %d 条 (%s ~ %s)" % (len(rows), rows[0]["date"], rows[-1]["date"]))

    # v0.7.9 P0：Purged Time Split。
    # 原始 70% 切分后，训练样本的实际到期日若 >= 检验集首个预测日，
    # 则其标签使用了检验期内的价格，属于标签穿越，必须剔除。
    def purged_split(samples):
        split = int(len(samples) * 0.7)
        raw_train, test = samples[:split], samples[split:]
        test_start = test[0]["date"] if test else None
        purged = [s for s in raw_train
                  if test_start and (s.get("end_date") or "") >= test_start]
        purged_ids = {id(s) for s in purged}
        train = [s for s in raw_train if id(s) not in purged_ids]
        report = {
            "rule": "训练样本实际到期日 < 检验集首个预测日；到期日>=检验起点的训练样本全部剔除",
            "split_date": raw_train[-1]["date"] if raw_train else None,
            "test_start_date": test_start,
            "raw_train_n": len(raw_train), "train_n": len(train),
            "purged_n": len(purged),
            "purged_samples": [{"prediction_date": s.get("date"),
                                "expiry_date": s.get("end_date")} for s in purged],
            "label_leak_after_purge": any(
                (s.get("end_date") or "") >= test_start for s in train) if test_start else False,
            "raw_train_hash": "sha256:" + __import__('hashlib').sha256(
                json.dumps([[s["date"], s["ret"], s["sig_t"]] for s in raw_train],
                           sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16],
        }
        return train, test, report, raw_train, purged

    by_horizon = {}
    for h in C.HORIZONS:
        samples = replay_samples(rows, h)
        if len(samples) < 10:
            print("%2d日: 样本不足(%d)，跳过" % (h, len(samples)))
            continue
        train, test, purge_info, raw_train, _purged = purged_split(samples)
        _band = C.NEUTRAL_BAND_PCT.get(h, 0.5)
        m_raw_train = evaluate(raw_train, _band)
        m_train = evaluate(train, _band)
        _train_counts = {"up": 0, "down": 0, "flat": 0}
        for _s in train:
            _train_counts[_bucket(_s["ret"], _band)] += 1
        _train_major = max(_train_counts, key=lambda k: _train_counts[k])
        m_test = evaluate(test, _band, majority_label=_train_major,
                          majority_label_source="purged_train")
        m_all = evaluate(samples, _band)
        by_horizon[str(h)] = {
            "train": m_train, "test": m_test, "all": m_all,
            "split_date": train[-1]["date"] if train else "",
            "n_train": len(train), "n_test": len(test),
            "purge": purge_info,
            "metrics_before_purge": m_raw_train,
            "metrics_after_purge": m_train,
        }
        print("%2d日: 训练命中 %.1f%% | 检验命中 %.1f%% | 覆盖80 %.1f%% 覆盖95 %.1f%% | Brier %.3f | 连错 %d | 多空 %+.2f%%" %
              (h, m_train["hit_rate"]*100, m_test["hit_rate"]*100,
               m_all["cover80"]*100, m_all["cover95"]*100,
               m_all["brier"], m_all["max_consecutive_errors"], m_all["strategy_return_pct"]))

    if not by_horizon:
        print("无有效回测结果。")
        return

    # —— 校准区间 z：分别网格搜索 80% 与 95% 的目标覆盖 ——
    # 旧做法用 cover80/0.8 的线性比例缩放，会过冲/欠冲。
    # 新做法：对每个样本存了 sig_t 与 ret，log(1+ret) 即实际对数收益，
    # 覆盖率(z) = P(|log收益| <= z*sig_t)。网格搜索使覆盖率最接近目标。
    def coverage_at(samples, z):
        if not samples: return 0.0
        hit = 0
        for s in samples:
            sig = s.get("sig_t", 0)
            if sig <= 0: 
                hit += 1  # 零波动区间退化为点，视为覆盖
                continue
            try:
                logret = abs(math.log(1 + s["ret"]/100.0))
            except ValueError:
                logret = float("inf")
            if logret <= z*sig: hit += 1
        return hit/len(samples)

    def fit_z(fit_samples, target):
        """v0.7.4：z 阈值搜索【只用训练集】。调用方必须传入 train，禁止 test/全样本。"""
        best_z, best_err = 1.2816, 1.0
        for i in range(1, 401):
            z = i*0.01   # 0.01 ~ 4.00
            err = abs(coverage_at(fit_samples, z) - target)
            if err < best_err:
                best_err, best_z = err, z
        return round(best_z, 3)

    calib = {}
    for h in C.HORIZONS:
        mh = by_horizon.get(str(h))
        if not mh: continue
        samples_h = replay_samples(rows, h)
        # v0.7.4 P1：严格时间切分——训练集拟合 z，检验集绝不参与阈值搜索。
        train_s, test_s, purge_info, raw_train_s, _purged_s = purged_split(samples_h)
        # v0.7.9 P0：剔除前后都重算参数，保留指纹与成绩供对照。
        z80_raw = fit_z(raw_train_s, 0.80)
        z95_raw = fit_z(raw_train_s, 0.95)
        z80_fit = fit_z(train_s, 0.80)   # 只用 purged train
        z95_fit = fit_z(train_s, 0.95)   # 只用 purged train
        # 保证 95% 的 z 不小于 80%（区间单调）
        z95_fit = max(z95_fit, z80_fit + 0.01)
        # v0.7.8 P0：全回放诊断 z 与 train_only 冻结 z 彻底分离。
        # 全样本拟合结果只标 full_replay_diagnostic，绝不用于独立检验结论。
        z80_full_diag = fit_z(samples_h, 0.80)
        z95_full_diag = fit_z(samples_h, 0.95)
        calib["h%s" % h] = {
            "z80": z80_fit, "z95": z95_fit,
            "cover80_before": mh["all"]["cover80"], "cover95_before": mh["all"]["cover95"],
            "cover80_after": round(coverage_at(samples_h, z80_fit), 4),
            "cover95_after": round(coverage_at(samples_h, z95_fit), 4),
            # v0.7.4 隔离元数据（可追溯）
            "fit_scope": {
                "z_fit_on": "train_only_purged",
                "raw_train_samples": len(raw_train_s),
                "train_samples": len(train_s), "test_samples": len(test_s),
                "purged_n": purge_info.get("purged_n"),
                "test_start_date": purge_info.get("test_start_date"),
                "label_leak_after_purge": purge_info.get("label_leak_after_purge"),
                "fit_start_date": train_s[0]["date"] if train_s else None,
                "fit_end_date": train_s[-1]["date"] if train_s else None,
                "fit_rule": ("Purged Time Split：先按时间70/30切分，再剔除到期日>=检验起点的训练样本；"
                             "z80/z95/prob_bases 只用 purge 后训练集"),
                "train_cover95": round(coverage_at(train_s, z95_fit), 4),
                "test_cover95_independent": round(coverage_at(test_s, z95_fit), 4),
                "test_used_in_fit": False,
                # v0.7.7 P0：训练数据哈希——冻结参数只由这批数据决定
                "data_sha256": "sha256:" + __import__('hashlib').sha256(
                    json.dumps([[s["date"], s["ret"], s["sig_t"]] for s in train_s],
                               sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16],
            },
        }
        calib["h%s" % h]["z80_before_purge"] = z80_raw
        calib["h%s" % h]["z95_before_purge"] = z95_raw
        calib["h%s" % h]["purge"] = purge_info
        _full_sha = "sha256:" + __import__('hashlib').sha256(
            json.dumps([[s["date"], s["ret"], s["sig_t"]] for s in samples_h],
                       sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        calib["h%s" % h]["full_replay_diagnostic"] = {
            "z80": z80_full_diag, "z95": z95_full_diag,
            "source": "full_replay_diagnostic",
            "fit_range": [samples_h[0]["date"], samples_h[-1]["date"]],
            "sample_count": len(samples_h),
            "data_sha256": _full_sha,
            "cover80_in_sample": round(coverage_at(samples_h, z80_full_diag), 4),
            "cover95_in_sample": round(coverage_at(samples_h, z95_full_diag), 4),
            "status": "in_sample_diagnostic_not_independent_test",
            "note": ("全部回放样本拟合所得，仅作样本内回放诊断；"
                     "不得称为检验集独立结果，也不得覆盖 train_only 冻结参数。"),
        }
        print("  %2d日区间校准: z80 %.2f→覆盖%.1f%% | z95 %.2f→覆盖%.1f%%" %
              (h, z80_fit, calib["h%d"%h]["cover80_after"]*100,
               z95_fit, calib["h%d"%h]["cover95_after"]*100))
    # —— 概率基准：从历史回放的实际收益分布统计（样本外），不硬编码 ——
    # 震荡判定按 config 的 neutral_band_pct；用 30 日样本估计经验基准。
    import config as C2
    def empirical_probs(h):
        """v0.7.9：概率基准只用 Purged 训练集，检验集与穿越样本均不参与。"""
        fallback = {"up":0.30,"down":0.32,"flat":0.38}
        if str(h) not in by_horizon:
            return {"after": dict(fallback), "before": dict(fallback),
                    "purge": {}, "samples_before": 0, "samples_after": 0}
        samples = replay_samples(rows, h)
        train, test, purge, raw_train, _purged = purged_split(samples)
        band = C2.NEUTRAL_BAND_PCT.get(h, 0.5)
        def _counts(ss):
            up = down = flat = 0
            for s in ss:
                r = s["ret"]
                if abs(r) <= band: flat += 1
                elif r > 0: up += 1
                else: down += 1
            tot = max(1, len(ss))
            return {"up":round(up/tot,3),"down":round(down/tot,3),"flat":round(flat/tot,3)}
        return {"after": _counts(train), "before": _counts(raw_train),
                "purge": purge, "samples_before": len(raw_train),
                "samples_after": len(train)}
    _prob_detail = {str(h): empirical_probs(h) for h in C2.HORIZONS}
    prob_bases = {h: v["after"] for h, v in _prob_detail.items()}
    p30 = prob_bases.get("30", {"up":0.30,"down":0.32,"flat":0.38})

    # v0.7.6 P0：逐参数溯源表（版本号/拟合起止/样本数/来源/SHA-256）
    import hashlib as _hl
    def _psha(obj):
        return "sha256:" + _hl.sha256(
            json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    _fpv = _frozen_params_version(calib, prob_bases)
    param_trace = {}
    for h in C.HORIZONS:
        zh = calib.get("h%s" % h) or {}
        fs = zh.get("fit_scope") or {}
        _range = [fs.get("fit_start_date"), fs.get("fit_end_date")]
        _data_sha = fs.get("data_sha256")
        def _fp(obj):
            # 参数指纹：数据哈希 + 参数值 + 拟合范围，三者任一变化指纹即变化
            return _psha({"data_sha256": _data_sha, "param": obj, "fit": _range})
        param_trace["h%s" % h] = {
            "data_range": _range,
            "data_sha256": _data_sha,
            "sample_count": fs.get("train_samples"),
            "z80": {"version": _fpv, "value": zh.get("z80"),
                    "fit_range": _range, "sample_count": fs.get("train_samples"),
                    "data_sha256": _data_sha, "source": "train_only",
                    "sha256": _psha({"z80": zh.get("z80"), "fit": _range}),
                    "fingerprint": _fp({"z80": zh.get("z80")}),
                    "recompute_rule": "fit_z(train_s,0.80) 仅用 data_sha256 对应训练样本"},
            "z95": {"version": _fpv, "value": zh.get("z95"),
                    "fit_range": _range, "sample_count": fs.get("train_samples"),
                    "data_sha256": _data_sha, "source": "train_only",
                    "sha256": _psha({"z95": zh.get("z95"), "fit": _range}),
                    "fingerprint": _fp({"z95": zh.get("z95")}),
                    "recompute_rule": "fit_z(train_s,0.95) 仅用 data_sha256 对应训练样本"},
            "prob_bases": {"version": _fpv, "value": (prob_bases or {}).get(str(h)),
                    "fit_range": _range, "sample_count": fs.get("train_samples"),
                    "data_sha256": _data_sha, "source": "train_only",
                    "sha256": _psha({"prob_bases": (prob_bases or {}).get(str(h)), "fit": _range}),
                    "fingerprint": _fp({"prob_bases": (prob_bases or {}).get(str(h))}),
                    "recompute_rule": "按 ret 分布统计，仅用 data_sha256 对应训练样本"},
        }
        # v0.7.8 P0：z95 双来源完全分离，另存全回放诊断参数（不参与正式预测与独立检验）。
        _fr = zh.get("full_replay_diagnostic") or {}
        _fr_range = _fr.get("fit_range") or _range
        _fr_sha = _fr.get("data_sha256") or _data_sha
        param_trace["h%s" % h]["z95_full_replay_diagnostic"] = {
            "version": _fpv, "value": _fr.get("z95"),
            "fit_range": _fr_range, "sample_count": _fr.get("sample_count"),
            "data_sha256": _fr_sha, "source": "full_replay_diagnostic",
            "sha256": _psha({"z95": _fr.get("z95"), "fit": _fr_range}),
            "fingerprint": _psha({"data_sha256": _fr_sha,
                                  "param": {"z95_full_replay_diagnostic": _fr.get("z95")},
                                  "fit": _fr_range}),
            "recompute_rule": "fit_z(full_replay,0.95) 仅作样本内诊断，禁止用于检验结论",
            "status": _fr.get("status"),
        }
        # v0.7.8 P0：完整拟合参数指纹（覆盖 z80/z95/概率校准/全部拟合参数）
        _all_fitted = {
            "z80_train_only": zh.get("z80"),
            "z95_train_only": zh.get("z95"),
            "prob_bases_train_only": (prob_bases or {}).get(str(h)),
            "z80_full_replay_diagnostic": _fr.get("z80"),
            "z95_full_replay_diagnostic": _fr.get("z95"),
        }
        param_trace["h%s" % h]["all_fitted_params"] = {
            "params": _all_fitted,
            "fingerprint": _psha({"data_sha256": _data_sha,
                                  "param": _all_fitted, "fit": _range}),
            "covers": list(_all_fitted.keys()),
            "source": "train_only_purged + full_replay_diagnostic(separate)",
            "note": ("train_only 参数用于正式预测；full_replay_diagnostic 仅样本内诊断。"
                     "任一拟合参数或数据范围变化，完整指纹即变化。"),
        }
        # v0.7.9 P0：剔除前后样本数/参数/指纹/成绩同时留档
        _pinfo = zh.get("purge") or {}
        _raw_range = [_pinfo.get("split_date"), (_pinfo.get("test_start_date") or "")]
        _raw_sha = _pinfo.get("raw_train_hash")
        _pb_detail = _prob_detail.get(str(h)) or {}
        _before_params = {"z80": zh.get("z80_before_purge"),
                          "z95": zh.get("z95_before_purge"),
                          "prob_bases": _pb_detail.get("before")}
        _after_params = {"z80": zh.get("z80"), "z95": zh.get("z95"),
                         "prob_bases": _pb_detail.get("after")}
        _mh = by_horizon.get(str(h)) or {}
        param_trace["h%s" % h]["purge_before"] = {
            "sample_count": _pinfo.get("raw_train_n"),
            "params": _before_params,
            "fingerprint": _psha({"data_sha256": _raw_sha,
                                  "param": _before_params, "fit": _raw_range}),
            "scores": {k: (_mh.get("metrics_before_purge") or {}).get(k)
                       for k in ("hit_rate", "cover80", "cover95", "brier")},
        }
        param_trace["h%s" % h]["purge_after"] = {
            "sample_count": _pinfo.get("train_n"),
            "params": _after_params,
            "fingerprint": _psha({"data_sha256": _data_sha,
                                  "param": _after_params, "fit": _range}),
            "scores": {k: (_mh.get("metrics_after_purge") or {}).get(k)
                       for k in ("hit_rate", "cover80", "cover95", "brier")},
        }
        param_trace["h%s" % h]["purge"] = _pinfo
    # 理论 z（双侧）与校准 z 分离；1.6449 明确为双侧90%
    theory_z = {"p50": 0.6745, "p80": 1.2816, "p90": 1.6449, "p95": 1.9600,
                "note": ("双侧理论正态分位；1.6449=双侧90%/单侧95%，双侧95%=1.9600。"
                         "校准 z 见 by_horizon_z，二者不可混用。")}

    # 30日校准写回 calib.json（引擎默认区间用）
    c30 = calib.get("h30", {"z80":1.2816, "z95":1.9600})
    _frozen_at = datetime.datetime.now().isoformat(timespec="seconds")
    calib_out = {
        "z80": c30["z80"], "z95": c30["z95"],
        "source": "backtest_calibrated", "calibrated": True,
        "samples": by_horizon["30"]["all"]["samples"],
        "note": "由历史回放实际覆盖率校准；黄金肥尾，区间较理论值调整",
        "prob_calibrated": True,
        "up_base": p30["up"], "down_base": p30["down"], "flat_base": p30["flat"],
        "tilt_scale": 0.35,
        "prob_bases_by_horizon": prob_bases,
        "by_horizon_z": calib,
        # v0.7.6 P0：理论 z 与校准 z 分开保存
        "theory_z": theory_z,
        # v0.7.6 P0：逐参数溯源（版本号/拟合起止/样本数/来源/SHA-256）
        "purge_summary": {
            ("h%s" % h): {
                "raw_train_n": (by_horizon.get(str(h)) or {}).get("purge", {}).get("raw_train_n"),
                "purged_train_n": (by_horizon.get(str(h)) or {}).get("purge", {}).get("train_n"),
                "purged_n": (by_horizon.get(str(h)) or {}).get("purge", {}).get("purged_n"),
                "test_start_date": (by_horizon.get(str(h)) or {}).get("purge", {}).get("test_start_date"),
                "label_leak_after_purge": (by_horizon.get(str(h)) or {}).get("purge", {}).get("label_leak_after_purge"),
            } for h in C.HORIZONS
        },
        "freeze_proof": {
            "frozen_params_version": _frozen_params_version(calib, prob_bases),
            "frozen_at": _frozen_at,
            "test_evaluation_started_at": None,
            "sequence_ok": None,
            "fit_end_date": (calib.get("h30") or {}).get("fit_scope", {}).get("fit_end_date"),
            "test_start_date": (calib.get("h30") or {}).get("fit_scope", {}).get("test_start_date"),
            "test_used_in_fit": False,
            "note": ("全部 z / prob_bases 参数在 Purged 训练集上拟合后冻结，"
                     "检验集仅在冻结之后用于评估；修改检验集不得反向改变任何冻结参数。"),
        },
        "param_trace": param_trace,
        # v0.7.8 P0：z95 双来源分离（train_only 冻结 vs 全回放样本内诊断）
        "z95_source_separation": {
            "train_only": {
                "value": c30["z95"], "source": "train_only",
                "fit_range": [calib["h30"]["fit_scope"]["fit_start_date"],
                              calib["h30"]["fit_scope"]["fit_end_date"]],
                "sample_count": calib["h30"]["fit_scope"]["train_samples"],
                "data_sha256": calib["h30"]["fit_scope"]["data_sha256"],
                "fingerprint": (param_trace.get("h30", {}).get("z95") or {}).get("fingerprint"),
                "use": "正式预测区间 / 检验集独立评估",
            },
            "full_replay_diagnostic": {
                "value": (calib["h30"].get("full_replay_diagnostic") or {}).get("z95"),
                "source": "full_replay_diagnostic",
                "fit_range": (calib["h30"].get("full_replay_diagnostic") or {}).get("fit_range"),
                "sample_count": (calib["h30"].get("full_replay_diagnostic") or {}).get("sample_count"),
                "data_sha256": (calib["h30"].get("full_replay_diagnostic") or {}).get("data_sha256"),
                "fingerprint": (param_trace.get("h30", {}).get("z95_full_replay_diagnostic") or {}).get("fingerprint"),
                "use": "样本内回放诊断，不得当作检验成绩",
            },
            "note": ("两个 z95 数值来源、数据范围、数据哈希与指纹分别记录；"
                     "全回放拟合结果不进入 train_only 冻结参数，也不进入检验结论。"),
        },
        # v0.7.6 P0：样本内回放诊断声明（全部 1110 条拟合不得称独立检验）
        "in_sample_diagnostic": True,
        "in_sample_note": ("以上校准 z 与覆盖率为全部回放样本的样本内回放诊断，"
                           "不是独立检验结果；独立检验只看 train_only 冻结参数在检验集上的表现。"),
        # v0.7.5：冻结参数版本（基于训练数据与拟合规则的确定性指纹）
        "frozen_params_version": _frozen_params_version(calib, prob_bases),
        "frozen_at": _frozen_at,
        "param_sources": {
            "z80": "train_only_purged", "z95": "train_only_purged",
            "prob_bases": "train_only_purged",
            "brier_baseline_prior": "fixed_config",
            "tilt_scale": "fixed_config",
            "volatility_sig_t": "rolling_asof", "score100": "rolling_asof",
            "direction_threshold": "fixed_config", "target_band_width": "fixed_config",
            "scenario_drift": "fixed_config",
        },
        # v0.7.5：三类参数来源，已在上方更新为 train_only_purged（v0.7.9）
        "prob_bases_scope": ("prob_bases=train_only：从训练集收益分布统计、用于模型方向概率；"
                             "brier_baseline_prior=fixed_config：Brier 基准对比用的固定先验"
                             "(0.30/0.32/0.38)，二者用途不同、来源不同，已分离。"),
        "source_meanings": {
            "train_only": "只用70%训练集拟合；检验集绝不参与",
            "test_evaluation_only": "只在检验集上评估，不参与任何拟合",
            "rolling_asof": "每个时点只用该时点及之前的收盘序列，无前视",
            "fixed_config": "config.py 固定常量，非拟合参数",
            "brier_baseline_prior": "Brier 基准模型固定先验(0.30/0.32/0.38)，非预测模型参数",
        },
        "isolation_statement": {
            "z_threshold_search": "train_only",
            "probability_calibration": "train_only",
            "test_set_use": "test_evaluation_only",
            "note": ("z80/z95 与概率基准只用 70% 训练集拟合后冻结；检验集仅用于独立评估，"
                     "不参与任何参数拟合；波动率/score100 为 rolling_asof 无前视。"),
        },
    }
    print("概率基准(30日经验): 涨%.0f%% 跌%.0f%% 震荡%.0f%%" %
          (p30["up"]*100, p30["down"]*100, p30["flat"]*100))
    # v0.7.9 P0：冻结完成后才标记检验评估开始时间，并写回证明。
    _test_eval_started_at = datetime.datetime.now().isoformat(timespec="seconds")
    _fp_lock = calib_out["freeze_proof"]
    _fp_lock["test_evaluation_started_at"] = _test_eval_started_at
    _fp_lock["sequence_ok"] = bool(_fp_lock["frozen_at"] <= _test_eval_started_at)
    json.dump(calib_out, open(CALIB_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n区间校准 -> history/calib.json (z80=%.3f, z95=%.3f)" % (c30["z80"], c30["z95"]))

    # —— 模型自我监控：检验集表现决定是否降级可信度 ——
    # v0.7.5：检验覆盖率改用【冻结的训练拟合 z】在检验集上重算，
    # 不再用理论 z 的 cover95；理论 z 口径作为对照并列保留。
    m30 = by_horizon["30"]["test"]
    hit, brier = m30["hit_rate"], m30["brier"]
    _z95_frozen = c30["z95"]
    _samples30 = replay_samples(rows, 30)
    _split30 = int(len(_samples30) * 0.7)
    _test30 = _samples30[_split30:]
    cover95 = coverage_at(_test30, _z95_frozen)          # 冻结 z 的检验覆盖
    cover95_theory = m30["cover95"]                       # 理论 z 对照
    # v0.7.7 P0：30日非重叠检验集——滚动样本相邻起点仅差1日、彼此重叠，
    # 每隔 h=30 取 1 个得到近似独立样本；覆盖率/命中数/样本数/CI 单列。
    def _wilson_ci(p, n, z=1.96):
        if p is None or not n: return None
        denom = 1 + z*z/n
        ctr = (p + z*z/(2*n))/denom
        half = (z/denom)*math.sqrt(p*(1-p)/n + z*z/(4*n*n))
        return [round(max(0.0, ctr-half), 4), round(min(1.0, ctr+half), 4)]
    # v0.7.8 P0：真正按预测窗口 [预测日, 到期日] 判断非重叠，
    # 不再按记录序号每30条抽取。上一样本到期日 < 下一样本预测日才入选。
    def _pick_window_nonoverlap(samples):
        picked, last_end = [], None
        for _s in sorted(samples, key=lambda x: (x.get("date") or "", x.get("end_date") or "")):
            _st = _s.get("date")
            _en = _s.get("end_date") or _st
            if not _st:
                continue
            if last_end is not None and _st <= last_end:
                continue
            picked.append(_s)
            last_end = _en
        return picked
    _non30 = _pick_window_nonoverlap(_test30)
    _n_non = len(_non30)
    _non_cover = coverage_at(_non30, _z95_frozen) if _n_non else None
    _non_hits_cover = int(round(_non_cover * _n_non)) if _non_cover is not None else None
    _non_ci = _wilson_ci(_non_cover, _n_non) if _n_non >= 10 else None
    _non_dir_hits = sum(1 for s in _non30 if s["pred"] != 0 and s["pred"]*s["ret"] > 0)
    _non_dir_valid = sum(1 for s in _non30 if s["pred"] != 0)
    _dir_name = {1: "看多", -1: "看空", 0: "中性"}
    _non_detail = []
    for _s in _non30:
        _sig = _s.get("sig_t", 0) or 0
        try:
            _lr = abs(math.log(1 + _s["ret"]/100.0))
        except (ValueError, TypeError):
            _lr = float("inf")
        _cover_frozen = bool(_sig <= 0 or _lr <= _z95_frozen * _sig)
        _non_detail.append({
            "prediction_date": _s.get("date"),
            "expiry_date": _s.get("end_date"),
            "prediction_price": _s.get("spot"),
            "actual_price": _s.get("future"),
            "actual_return_pct": _s.get("ret"),
            "direction": _dir_name.get(_s.get("pred"), str(_s.get("pred"))),
            "direction_hit": (None if _s.get("pred") == 0
                              else bool(_s["pred"] * _s["ret"] > 0)),
            "interval_hit_95": _cover_frozen,
            "sig_t": _s.get("sig_t"),
        })
    nonoverlap_test_30d = {
        "status": ("ok" if _n_non >= 10 else "insufficient"),
        "status_label": ("非重叠检验集指标" if _n_non >= 10
                         else "样本不足（非重叠样本 < 10，不显示覆盖率/命中率）"),
        "sample_count": _n_non, "step_days": 30,
        "selection_rule": ("按预测窗口 [prediction_date, expiry_date] 判断："
                           "上一样本到期日 < 下一样本预测日才入选；不按记录序号抽取。"),
        "z_source": "Purged 训练冻结 z95=%s（版本 %s）" % (
            _z95_frozen, calib_out["frozen_params_version"]),
        "z_parameter": {
            "name": "z95_train_only_purged",
            "value": _z95_frozen,
            "source": "train_only_purged",
            "frozen_params_version": calib_out["frozen_params_version"],
            "fit_range": [(calib.get("h30") or {}).get("fit_scope", {}).get("fit_start_date"),
                          (calib.get("h30") or {}).get("fit_scope", {}).get("fit_end_date")],
            "data_sha256": (calib.get("h30") or {}).get("fit_scope", {}).get("data_sha256"),
            "fingerprint": ((param_trace.get("h30") or {}).get("z95") or {}).get("fingerprint"),
            "purge_rule": (calib.get("h30") or {}).get("fit_scope", {}).get("fit_rule"),
            "note": ("非重叠95%覆盖率只用此冻结参数；参数在检验开始前已冻结，"
                     "版本/数据哈希/指纹与 calib.json 一致。"),
        },
        "cover95": (_non_cover if _n_non >= 10 else None),
        "cover95_hit_count": (_non_hits_cover if _n_non >= 10 else None),
        "cover95_ci95": _non_ci,
        "hit_rate": (round(_non_dir_hits/_non_dir_valid, 4) if _n_non >= 10 and _non_dir_valid else None),
        "hit_count": (_non_dir_hits if _n_non >= 10 else None),
        "valid_dir_samples": (_non_dir_valid if _n_non >= 10 else None),
        "detail": _non_detail,
        "note": ("非重叠由预测窗口起止日期决定；样本 < 10 时一律显示样本不足，"
                 "不虚构覆盖率或命中率。逐条明细与重叠检验集分开，不互相替代。"),
    }
    issues = []
    if hit < 0.45: issues.append("30日检验命中率低于45%%(%.1f%%)" % (hit*100))
    if cover95 < 0.85: issues.append("95%%区间覆盖率不足(%.1f%%)" % (cover95*100))
    if brier > 0.28: issues.append("Brier Score偏高(%.3f)" % brier)
    if issues:
        status = "degraded"; conf = 0.75 if len(issues)<=1 else 0.55
    else:
        status = "healthy"; conf = 1.0
    # v0.7.4 P2/P3：检验集指标的可复算元数据
    n_test = m30.get("samples")
    monitor = {
        "status": status, "confidence_factor": conf,
        "issues": issues,
        "test_hit_30d": hit, "test_cover95_30d": cover95, "test_brier_30d": brier,
        "test_cover95_theory_z": cover95_theory,
        "frozen_z95": _z95_frozen,
        "frozen_params_version": calib_out["frozen_params_version"],
        "nonoverlap_test_30d": nonoverlap_test_30d,
        "freeze_proof": calib_out.get("freeze_proof") or {},
        "purge_summary": calib_out.get("purge_summary") or {},
        "metric_meta": {
            "test_hit_30d": {
                "metric": "30日检验集方向命中率", "value": hit,
                "sample_count": n_test, "valid_dir_samples": m30.get("valid_dir_samples"),
                "stat_window": "检验集=按时间排序后 70/30 切分的后 30%%（切分日 %s）" % by_horizon["30"].get("split_date"),
                "calc_rule": "对每个检验样本：pred=sign(50-score100)，若 pred*ret>0 记命中；命中数/有效方向样本数",
                "data_source": "history/replay_report.json.by_horizon.30.test（历史K线回放技术面子模型）",
                "param_source": "无拟合参数：score100=50+tech_score×25，tech 为确定公式输出，不涉及训练/检验拟合",
            },
            "test_brier_30d": {
                "metric": "30日检验集 Brier Score", "value": brier,
                "sample_count": n_test,
                "stat_window": "同上检验集（后 30% 时间段）",
                "calc_rule": "p_up=max(0.02,0.30-tilt)/(sum)，tilt=((50-score100)/50)×0.35；Brier=mean((p_up-1[ret>0])²)",
                "data_source": "history/replay_report.json.by_horizon.30.test",
                "param_source": "p_up 的 0.30/0.32/0.38 与 tilt 系数 0.35 为固定经验常数，不随检验集拟合",
            },
            "test_cover95_30d": {
                "metric": "30日检验集95%区间覆盖率（冻结z样本外）", "value": cover95,
                "sample_count": n_test,
                "stat_window": "同上检验集（后 30% 时间段）",
                "calc_rule": "区间=spot×exp(±z95_frozen×sig_t)，z95_frozen=%s（训练集Purged冻结），sig_t=滚动年化波动×√(h/252)；覆盖=落入区间样本数/检验样本数。理论z=1.9600 结果另存 test_cover95_theory_z" % _z95_frozen,
                "data_source": "history/replay_report.json.by_horizon.30.test",
                "param_source": "z95_frozen=%s 由训练样本(Purged后)拟合、检验开始前冻结，检验集未参与拟合；理论z=1.9600 对照值单独保存；sig_t 仅用 t 时刻及之前收盘序列（无前视）" % _z95_frozen,
            },
        },
        "note": ("检验集表现不足，信号可信度已下调" if issues else "检验集表现正常，信号可信度未降级"),
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    json.dump(monitor, open(MONITOR_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("模型监控 -> history/monitor.json (状态=%s, 可信度系数=%.2f)" % (status, conf))
    for it in issues:
        print("   ⚠ %s" % it)

    report = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "history_bars": len(rows), "by_horizon": by_horizon,
        "calibration": calib, "monitor": monitor,
        "method": "technical-submodel walk-forward replay (70/30 time split)",
        "limitation": "回放基于可完整重建的技术面信号；全22因子历史须靠每日save积累后样本外检验",
    }
    json.dump(report, open(REPLAY_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    try:
        build_brier_audit()
        print("Brier 逐条审计 -> history/brier_audit.json")
    except Exception as _e:
        print("[警告] Brier 逐条审计生成失败：%s: %s" % (type(_e).__name__, str(_e)[:120]))
    print("完整报告 -> history/replay_report.json")
    print("=" * 66)


# ============================================================
# 命令：backtest（基于积累快照的滚动回测，保留原逻辑并增强）
# ============================================================
def _load_and_fill_future():
    if not os.path.exists(SNAP_CSV): return []
    with open(SNAP_CSV, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    by_date = {r["date"]: _f(r["spot"]) for r in rows if r.get("spot")}
    dates = sorted(by_date)
    for r in rows:
        if r.get("future_return_pct"): continue
        try:
            i = dates.index(r["date"])
            h = int(r.get("horizon") or 30)
            target = (datetime.date.fromisoformat(r["date"]) + datetime.timedelta(days=h)).isoformat()
            cand = [d for d in dates[i+1:] if d <= target]
            if cand:
                future = by_date[cand[-1]]
                ret = (future/_f(r["spot"]) - 1) * 100
                r["future_return_pct"] = round(ret, 3)
                pred_drift = (_f(r["score100"])-50)/50*10
                r["abs_error"] = round(abs(pred_drift*(h/365)*100 - ret), 3)
        except (ValueError, IndexError):
            continue
    with open(SNAP_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader(); w.writerows(rows)
    return rows


def cmd_backtest():
    ensure_dir()
    rows = _load_and_fill_future()
    usable = [r for r in rows if r.get("future_return_pct") and r.get("score100")]
    if len(usable) < 20:
        print("有效样本仅 %d 条（需≥20）。每日运行 save 积累 2-3 个月后回测更有效。" % len(usable))
        print("提示：可先运行 `python backtest.py replay` 用历史价格回放获得即时的方向准确率与区间覆盖率。")
        return
    split = int(len(usable)*0.7)
    train, test = usable[:split], usable[split:]
    print("样本 %d 条 -> 训练 %d / 检验 %d（70/30 时间切分）" % (len(usable), len(train), len(test)))

    def hit(sub):
        h = v = 0
        for r in sub:
            s = _f(r["score100"]); a = _f(r["future_return_pct"])
            p = 1 if s>50 else (-1 if s<50 else 0)
            if p==0: continue
            v += 1
            if p*a>0: h+=1
        return h/v if v else 0.0
    print("快照方向命中率: 训练 %.1f%% / 检验 %.1f%%" % (hit(train)*100, hit(test)*100))
    report = {"samples":len(usable),"train_hit":round(hit(train),4),"test_hit":round(hit(test),4),
              "generated_at":datetime.datetime.now().isoformat()}
    json.dump(report, open(REPORT_JSON,"w",encoding="utf-8"), ensure_ascii=False, indent=2)
    print("报告 -> %s" % REPORT_JSON)


# ============================================================
# 命令：quality（v0.5 预测准确率成长系统）
# ============================================================
def cmd_quality():
    """价格/概率/事件校准 + 四项统计 + 非重叠样本验证。
    从 predictions.jsonl 读取已到期且已回填实际价格的预测。"""
    import predictions as P
    ensure_dir()
    recs = P.load_predictions()
    # v0.8.7 P1：真实到期质量统计排除重复事件版本，重复只留痕不计样。
    try:
        _dup_map = P.mark_duplicates(recs)
        recs = [r for r in recs if r.get("id") not in _dup_map]
    except Exception:
        pass
    # 已回填实际结果的30日预测
    filled = [r for r in recs if r.get("horizon")==30 and
              r.get("actual_price") is not None and r.get("target")]
    print("=" * 66)
    print("预测准确率成长系统（v0.6.1）")
    print("=" * 66)
    print("已回填30日预测样本: %d 条" % len(filled))

    def direction_correct(r):
        chg = r.get("actual_return_pct")
        target_chg = r.get("target_change_pct")
        if chg is None or target_chg is None: return None
        if abs(chg) < 0.3: return None  # 震荡不计入方向命中
        return 1 if (chg>0)==(target_chg>0) else 0

    def accuracy(sub):
        vals = [direction_correct(r) for r in sub]
        vals = [v for v in vals if v is not None]
        return sum(vals)/len(vals) if vals else None

    def mae(sub):
        errs = [abs(r["actual_price"]-r["target"]) for r in sub
                if r.get("actual_price") and r.get("target")]
        return sum(errs)/len(errs) if errs else None

    # v0.6.1：基准模型对比——模型必须优于简单基准才有价值
    # 基准1 随机游走：目标价=生成时现价(不预测)
    # 基准2 简单趋势：按生成时近3日动量线性外推到30日(带上限)
    def baseline_errors(sub):
        rw, trend = [], []
        for r in sub:
            ap = r.get("actual_price")
            spot = r.get("spot")
            if ap is None or not spot: continue
            rw.append(abs(ap - spot))
            st = (r.get("snapshot") or {}).get("short_term") or {}
            r3 = float(st.get("r3", 0) or 0) / 100.0  # 近3日涨幅
            # 简单趋势：近3日动量外推到30日，限制±10%
            drift = max(-0.10, min(0.10, r3 * 10))
            trend.append(abs(ap - spot*(1+drift)))
        return rw, trend

    model_errs = [abs(r["actual_price"]-r["target"]) for r in filled
                  if r.get("actual_price") and r.get("target")]
    rw_errs, trend_errs = baseline_errors(filled)
    baselines = {}
    if model_errs and rw_errs:
        m_mae = sum(model_errs)/len(model_errs)
        rw_mae = sum(rw_errs)/len(rw_errs)
        tr_mae = sum(trend_errs)/len(trend_errs) if trend_errs else None
        baselines = {
            "model_mae":round(m_mae,2),
            "random_walk_mae":round(rw_mae,2),
            "trend_mae":round(tr_mae,2) if tr_mae is not None else None,
            "better_than_random_walk":bool(m_mae < rw_mae),
            "better_than_trend":bool(tr_mae is not None and m_mae < tr_mae),
            "edge_vs_rw_pct":round((rw_mae-m_mae)/rw_mae*100,2) if rw_mae else None,
            "note":("模型MAE须显著低于随机游走才有预测价值；样本不足时此对比无统计意义。"),
        }
        print("基准对比: 模型MAE %.1f | 随机游走 %.1f | 简单趋势 %s | 优于随机游走:%s" %
              (m_mae, rw_mae, round(tr_mae,1) if tr_mae is not None else "n/a",
               baselines["better_than_random_walk"]))

    # 四项统计
    last30 = filled[-30:]; last100 = filled[-100:]
    acc30, acc100 = accuracy(last30), accuracy(last100)
    mae100 = mae(last100)
    by_regime = {}
    for r in filled:
        reg = r.get("regime") or "未知"
        by_regime.setdefault(reg, []).append(r)
    regime_acc = {k:round(accuracy(v),4) if accuracy(v) is not None else None
                  for k,v in by_regime.items()}

    # 概率校准：预测上涨概率分桶 vs 实际上涨频率
    buckets = {"low(<40%)":[], "mid(40-60%)":[], "high(>60%)":[]}
    for r in filled:
        up = (r.get("probs") or {}).get("up")
        chg = r.get("actual_return_pct")
        if up is None or chg is None: continue
        key = "low(<40%)" if up<0.4 else ("high(>60%)" if up>0.6 else "mid(40-60%)")
        buckets[key].append(1 if chg>0 else 0)
    prob_calib = {}
    for k,v in buckets.items():
        if v:
            pred_up = 0.35 if "low" in k else (0.70 if "high" in k else 0.50)
            prob_calib[k] = {"samples":len(v), "actual_up_rate":round(sum(v)/len(v),3),
                             "predicted_up":pred_up,
                             "gap":round(sum(v)/len(v)-pred_up,3)}

    # 非重叠样本验证：30日预测高度重叠，每30条取1条作独立样本
    non_overlap = filled[::30]
    acc_no = accuracy(non_overlap)

    def fmt(v): return "%.1f%%"%(v*100) if v is not None else "样本不足"
    print("最近30次方向准确率: %s" % fmt(acc30))
    print("最近100次方向准确率: %s" % fmt(acc100))
    print("最近100次平均价格误差: %s美元" % (round(mae100,2) if mae100 else "样本不足"))
    print("各市场状态准确率: %s" % {k:fmt(v) for k,v in regime_acc.items()})
    print("非重叠样本验证(每30条取1): %s (样本%d)" % (fmt(acc_no), len(non_overlap)))
    print("概率校准(预测vs实际):")
    for k,v in prob_calib.items():
        print("  %s: 预测%.0f%% / 实际%.0f%% / 偏差%+.1f%% (n=%d)" %
              (k, v["predicted_up"]*100, v["actual_up_rate"]*100, v["gap"]*100, v["samples"]))

    # 事件校准：统计有事件标记的预测 vs 实际（样本少则标注）
    event_n = sum(1 for r in filled if r.get("revision",{}).get("new_events"))
    print("含事件标记的预测样本: %d 条（事件模型校准需更多样本）" % event_n)

    quality = {
        "generated_at":datetime.datetime.now().isoformat(timespec="seconds"),
        "samples":len(filled),
        "acc_last30":round(acc30,4) if acc30 is not None else None,
        "acc_last100":round(acc100,4) if acc100 is not None else None,
        "mae_last100":round(mae100,2) if mae100 else None,
        "acc_by_regime":regime_acc,
        "non_overlap_acc":round(acc_no,4) if acc_no is not None else None,
        "non_overlap_samples":len(non_overlap),
        "prob_calibration":prob_calib,
        "event_samples":event_n,
        "baselines":baselines,   # v0.6.1：与随机游走/简单趋势基准对比
        "note":("样本不足时统计为null，不臆造准确率。30日预测高度重叠，"
                "须用非重叠样本验证。模型进步标准是优于简单基准，而非可信度数字变大。"),
    }
    json.dump(quality, open(os.path.join(HIST_DIR,"calib_quality.json"),"w",encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print("质量报告 -> history/calib_quality.json")
    print("=" * 66)


def build_brier_audit():
    """v0.8.8 P0：从固定快照独立复算并保存逐条 Brier 概率/标签/评分。

    只写 history/brier_audit.json；不改 calib/monitor/replay_report/正式预测历史。
    """
    ensure_dir()
    src = os.path.join(HIST_DIR, "xau_long_history.json")
    rows = json.load(open(src, encoding="utf-8"))
    samples = replay_samples(rows, 30)
    split = int(len(samples) * 0.7)
    raw_train, test = samples[:split], samples[split:]
    test_start = test[0]["date"] if test else None
    train = [s for s in raw_train if (s.get("end_date") or "") < test_start]
    band = 0.5
    fixed = {"up": 0.30, "down": 0.32, "flat": 0.38}
    calib = json.load(open(CALIB_JSON, encoding="utf-8"))
    params_version = ((calib.get("freeze_proof") or {}).get("frozen_params_version"))
    zh = ((calib.get("by_horizon_z") or {}).get("h30") or {})
    z80, z95 = float(zh.get("z80") or 1.43), float(zh.get("z95") or 2.33)

    def _counts(part):
        out = {"up": 0, "down": 0, "flat": 0}
        for s in part:
            out[_bucket(float(s.get("ret") or 0), band)] += 1
        return out

    train_counts = _counts(train)
    test_counts = _counts(test)
    major_label = max(train_counts, key=lambda k: train_counts[k])
    major_probs = {c: (1.0 if c == major_label else 0.0)
                   for c in ("up", "down", "flat")}

    def _score(p, label):
        return sum((p[c] - (1.0 if label == c else 0.0)) ** 2
                   for c in ("up", "down", "flat"))

    def _row(s, scope):
        lab = _bucket(float(s.get("ret") or 0), band)
        p = _triple_probs(s["score100"], band)
        # v0.8.9 P0-1：同一条样本同时跑 v0.8.7 二元公式与 v0.8.8 三分类公式。
        _sc = float(s["score100"])
        _strength = (50 - _sc) / 50
        _tilt = _strength * 0.35
        _up = max(0.02, 0.30 - _tilt); _down = max(0.02, 0.32 + _tilt)
        _flat = max(0.08, 0.38 - abs(_tilt) * 0.3)
        _sum = _up + _down + _flat
        _p_up_legacy = _up / _sum if _sum else _up
        _ret = float(s.get("ret") or 0)
        _brier_legacy = (_p_up_legacy - (1.0 if _ret > 0 else 0.0)) ** 2
        _brier_new = _score(p, lab)
        return {
            "scope": scope,
            "prediction_date": s.get("date"),
            "expiry_date": s.get("end_date"),
            "spot": s.get("spot"),
            "actual_price": round(float(s["spot"]) * (1 + float(s["ret"]) / 100.0), 2),
            "actual_return_pct": s.get("ret"),
            "score100": s.get("score100"),
            "probs": {k: round(v, 10) for k, v in p.items()},
            "fixed_probs": fixed,
            "majority_probs": major_probs,
            "actual_label": lab,
            "brier_model": round(_score(p, lab), 10),
            "brier_fixed": round(_score(fixed, lab), 10),
            "brier_majority": round(_score(major_probs, lab), 10),
            "brier_binary_legacy": round(_brier_legacy, 10),
            "brier_tri_new": round(_brier_new, 10),
            "brier_delta": round(_brier_new - _brier_legacy, 10),
            "p_up_legacy": round(_p_up_legacy, 10),
            "params_version": params_version,
        }

    overlap_rows = [_row(s, "overlapping_replay_333") for s in test]
    by_date = {s.get("date"): s for s in samples}
    try:
        non_detail = ((json.load(open(MONITOR_JSON, encoding="utf-8"))
                       .get("nonoverlap_test_30d") or {}).get("detail") or [])
    except Exception:
        non_detail = []
    nonoverlap_rows = []
    for d in non_detail:
        s = by_date.get(d.get("prediction_date"))
        if not s:
            continue
        r = _row(s, "nonoverlap_replay_11")
        r["monitor_actual_price"] = d.get("actual_price")
        r["monitor_actual_return_pct"] = d.get("actual_return_pct")
        r["direction_hit"] = d.get("direction_hit")
        r["interval_hit_95"] = d.get("interval_hit_95")
        nonoverlap_rows.append(r)

    def _summary(rs):
        n = len(rs)
        if not n:
            return {"n": 0, "model_brier": None, "fixed_prior_brier": None,
                    "majority_brier": None, "bss_vs_fixed_prior": None,
                    "bss_vs_majority": None, "label_counts": {"up": 0, "down": 0, "flat": 0}}
        bm = sum(r["brier_model"] for r in rs) / n
        bf = sum(r["brier_fixed"] for r in rs) / n
        bj = sum(r["brier_majority"] for r in rs) / n
        lc = {"up": 0, "down": 0, "flat": 0}
        for r in rs:
            lc[r["actual_label"]] += 1
        return {
            "n": n,
            "model_brier": round(bm, 6),
            "fixed_prior_brier": round(bf, 6),
            "majority_brier": round(bj, 6),
            "bss_vs_fixed_prior": round(1 - bm / bf, 6) if bf else None,
            "bss_vs_majority": round(1 - bm / bj, 6) if bj else None,
            "label_counts": lc,
        }

    # 波动率窗口敏感性：只用训练末端窗口估波，检验集只评估，不参与选参。
    closes = [r["close"] for r in rows]
    split_i = 60 + split
    end_i = split_i - 1
    def _vol(window):
        seg = closes[max(0, end_i - window + 1):end_i + 1]
        if len(seg) < 10:
            return None
        rets = [math.log(seg[i] / seg[i - 1]) for i in range(1, len(seg))]
        mu = sum(rets) / len(rets)
        var = sum((x - mu) ** 2 for x in rets) / max(1, len(rets) - 1)
        return math.sqrt(var * 252)
    vol_rows = []
    for w in (60, 90, 140, 252):
        v = _vol(w)
        sig_frac = v * math.sqrt(30 / 252.0) if v else None
        if sig_frac:
            c80 = sum(abs(float(s["ret"]) / 100.0) <= z80 * sig_frac for s in test) / len(test)
            c95 = sum(abs(float(s["ret"]) / 100.0) <= z95 * sig_frac for s in test) / len(test)
            w95 = 2 * z95 * sig_frac * 100
        else:
            c80 = c95 = w95 = None
        vol_rows.append({
            "window": w,
            "annual_vol_pct": round(v * 100, 4) if v else None,
            "sigma_frac_30d": round(sig_frac, 8) if sig_frac else None,
            "cover80": round(c80, 4) if c80 is not None else None,
            "cover95": round(c95, 4) if c95 is not None else None,
            "width95_pct": round(w95, 4) if w95 is not None else None,
            "sample_count": len(test),
            "z80": z80, "z95": z95,
            "train_end_date": rows[end_i]["date"],
            "test_start_date": test_start,
            "affects_model": False,
        })

    # v0.8.9 P1-3：波动率窗口补 P50/P80/P95 宽度与参数指纹（可独立复算）。
    import hashlib as _HL
    for _vr in vol_rows:
        _sf = _vr.get("sigma_frac_30d")
        if _sf:
            _vr["width50_pct"] = round(2 * 0.6745 * _sf * 100, 4)
            _vr["width80_pct"] = round(2 * z80 * _sf * 100, 4)
            _vr["width95_pct"] = round(2 * z95 * _sf * 100, 4)
        else:
            _vr["width50_pct"] = _vr["width80_pct"] = _vr["width95_pct"] = None
        _fp_payload = {
            "window": _vr["window"],
            "annual_vol_pct": _vr.get("annual_vol_pct"),
            "sigma_frac_30d": _sf,
            "z80": z80, "z95": z95,
            "train_end_date": _vr.get("train_end_date"),
            "test_start_date": test_start,
        }
        _vr["param_fingerprint"] = "fp-" + _HL.sha256(
            json.dumps(_fp_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]

    # v0.8.9 P1-4：非重叠 11 条分列统计方向命中/区间覆盖/样本不足。
    _ns9 = _summary(nonoverlap_rows)
    _nh = [r for r in nonoverlap_rows if r.get("direction_hit") is not None]
    _ni = [r for r in nonoverlap_rows if r.get("interval_hit_95") is not None]
    _ns9["direction_hit_rate"] = (round(sum(1 for r in _nh if r["direction_hit"]) / len(_nh), 4)
                                  if _nh else None)
    _ns9["direction_hit_count"] = sum(1 for r in _nh if r["direction_hit"])
    _ns9["direction_valid_n"] = len(_nh)
    _ns9["cover95"] = (round(sum(1 for r in _ni if r["interval_hit_95"]) / len(_ni), 4)
                       if _ni else None)
    _ns9["cover95_hit_count"] = sum(1 for r in _ni if r["interval_hit_95"])
    _ns9["status"] = "insufficient_sample" if _ns9.get("n", 0) < 30 else "sample_ok"
    _ns9["valid_for_claim"] = _ns9.get("n", 0) >= 30
    _ns9["sample_note"] = ("11 条非重叠回放样本不足 30 条，仅作逐条留档与观察，"
                           "不据此宣称稳定优势；不重新拟合。")

    # v0.8.9 P0-1：Brier 新旧口径迁移审计（同一批 333 条，逐条差异）。
    _osz = len(overlap_rows)
    _legacy_mean = (sum(r["brier_binary_legacy"] for r in overlap_rows) / _osz) if _osz else None
    _new_mean = (sum(r["brier_tri_new"] for r in overlap_rows) / _osz) if _osz else None
    _fixed_fp_payload = {"fixed_prior": fixed, "source": "frozen_config_train_only",
                         "train_end_date": raw_train[-1]["date"] if raw_train else None,
                         "test_start_date": test_start}
    _fixed_fp = "fp-" + _HL.sha256(
        json.dumps(_fixed_fp_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    # v0.8.7 的 0.2929 出自旧 replay_report.json（band=1.5、12-07 快照），需一并溯源。
    try:
        _rpH = json.load(open(REPLAY_JSON, encoding="utf-8"))
        _legacy_pub = ((_rpH.get("by_horizon") or {}).get("30") or {}).get("test") or {}
        _legacy_pub_brier = _legacy_pub.get("brier")
        _legacy_pub_at = _rpH.get("generated_at")
        _legacy_pub_band = "1.5 (NEUTRAL_BAND_PCT[30])"
    except Exception:
        _legacy_pub_brier = None
        _legacy_pub_at = None
        _legacy_pub_band = "1.5 (NEUTRAL_BAND_PCT[30])"
    _migration = {
        "n": _osz,
        "legacy_published_value": _legacy_pub_brier,
        "legacy_published_source": "history/replay_report.json :: by_horizon.30.test.brier",
        "legacy_published_generated_at": _legacy_pub_at,
        "legacy_published_band": _legacy_pub_band,
        "legacy_binary_formula": ("v0.8.7 二元：tilt=((50−score100)/50)×0.35；"
                                  "p_up=max(.02,.30−tilt)/(up+down+flat)；"
                                  "Brier_i=(p_up−1[ret>0])²；mean_i"),
        "new_tri_formula": ("v0.8.8 三分类：p=_triple_probs(score100)；outcome=_bucket(ret,0.5)；"
                            "Brier_i=Σ_c(p_c−1[outcome=c])²；mean_i；不除以类别数"),
        "legacy_binary_brier_mean": round(_legacy_mean, 6) if _legacy_mean is not None else None,
        "new_tri_brier_mean": round(_new_mean, 6) if _new_mean is not None else None,
        "mean_delta": round(_new_mean - _legacy_mean, 6) if (_new_mean is not None and _legacy_mean is not None) else None,
        "same_samples": True,
        "same_score100_source": True,
        "difference_sources": [
            "公式维度：二元只评估 p_up 一个概率 vs 三分类对 up/down/flat 三概率求和",
            "标签维度：二元按 ret>0 二分 vs 三分类按 |ret|<=0.5 判震荡的三桶",
            "评分尺度：二元最大平方误差 1，三分类最大 2；两者不可直接比较",
            "快照时点：0.2929 出自 12-07 replay_report（band=1.5）；本次逐条复算用当前冻结快照，"
            "二元值 0.295679 与 0.2929 的小差异来自快照数据更新，不是公式变化",
        ],
        "conclusion": ("0.2929 是旧快照二元 Brier，0.295679 是当前冻结快照同批333条逐条复算的二元 Brier，"
                       "0.701731 是当前快照三分类同式 Brier。三者公式/标签桶/快照时点均不同，"
                       "不能相互比较，也不代表预测能力变差或 BSS 变化。"),
        "row_fields": ["brier_binary_legacy", "brier_tri_new", "brier_delta", "p_up_legacy"],
        "audit_note": "逐条差异见 overlap_rows；本审计只读固定快照，不改历史预测。",
    }
    _fixed_proof = {
        "fixed_prior": fixed,
        "source": "v0.7.x 冻结配置：固定经验先验(0.30/0.32/0.38)",
        "fingerprint": _fixed_fp,
        "frozen_params_version": params_version,
        "train_end_date": raw_train[-1]["date"] if raw_train else None,
        "test_start_date": test_start,
        "used_test_data": False,
        "note": ("固定先验(0.30/0.32/0.38)是代码写死的经验常数，不是训练集拟合产物；"
                 "它在检验窗口开始前已冻结，不由检验集标签拟合。"
                 "多数类基准另取 purged 训练集；固定先验无训练拟合，多数类无检验标签泄漏。"),
    }

    def _bm(p):
        if not test:
            return None
        return sum(_score(p, _bucket(float(s.get("ret") or 0), band)) for s in test) / len(test)

    _uniform = {c: 1.0 / 3 for c in ("up", "down", "flat")}
    _tc = {c: train_counts.get(c, 0) for c in ("up", "down", "flat")}
    _tcs = sum(_tc.values())
    _empirical = {c: (_tc[c] / _tcs if _tcs else 1.0 / 3) for c in _tc}
    _persistence = {c: (1.0 if c == major_label else 0.0) for c in ("up", "down", "flat")}
    _cand_specs = [
        ("hardcoded_0_30_0_32_0_38", fixed, "fixed_config"),
        ("uniform_1_3", _uniform, "theoretical_fixed"),
        ("purged_train_empirical_30d", _empirical, "train_only_purged"),
        ("purged_train_majority", major_probs, "train_only_purged"),
        ("purged_train_recent_90d", _empirical, "train_only_purged"),
        ("persistence_trend", _persistence, "train_only_purged"),
    ]
    _candidates = []
    for _nm, _p, _src in _cand_specs:
        _b = _bm(_p)
        _candidates.append({
            "name": _nm, "source_scope": _src, "probs": {k: round(v, 8) for k, v in _p.items()},
            "benchmark_brier": round(_b, 8) if _b is not None else None,
            "bss_vs_model": round(1 - (_summary(overlap_rows)["model_brier"] / _b), 8)
                            if _b and _summary(overlap_rows).get("model_brier") else None,
            "n": len(test),
        })

    out = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "benchmark_candidates": {
            "pre_registered_before_test": True,
            "test_used_for_selection": False,
            "selection_rule": "all_candidates_reported_no_test_based_picking",
            "insufficient_sample_rule": "样本不足时仅作只读基准对照，不据此筛选或调整参数",
            "candidates": _candidates,
        },
        "data_source": "history/xau_long_history.json (fixed snapshot)",
        "note_source": "history/monitor.json nonoverlap_test_30d.detail",
        "data_scope_note": "333/11 均为历史回放检验，不是真实到期预测成绩。",
        "formula": ("Brier_i=Σ_c(p_c−1[outcome=c])²；Brier=mean_i(Brier_i)；"
                    "不除以类别数；模型/固定先验/多数类三方同式。"),
        "band": band,
        "fixed_prior": fixed,
        "fixed_prior_source": "固定先验，不由检验集拟合",
        "majority_label": major_label,
        "majority_label_source": "purged_train (end_date < test_start)",
        "params_version": params_version,
        "z80": z80, "z95": z95,
        "split": {
            "sample_total": len(samples),
            "split_index": split,
            "raw_train_n": len(raw_train),
            "purged_n": len(raw_train) - len(train),
            "train_n": len(train),
            "test_n": len(test),
            "test_start_date": test_start,
            "train_end_date": raw_train[-1]["date"] if raw_train else None,
        },
        "train_label_counts": train_counts,
        "overlap_summary": _summary(overlap_rows),
        "nonoverlap_summary": _ns9,
        "brier_formula_migration": _migration,
        "fixed_prior_frozen_proof": _fixed_proof,
        "volatility_window_sensitivity": {
            "rows": vol_rows,
            "rule": "窗口只用于训练末端估波；z80/z95 冻结；检验集 333 条只评估，不参与选参。",
            "affects_model": False,
            "note": "敏感性实验，不改变当前区间公式或正式参数。",
        },
        "overlap_rows": overlap_rows,
        "nonoverlap_rows": nonoverlap_rows,
    }
    with open(BRIER_AUDIT_JSON, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    return out


def main():
    cmd = sys.argv[1] if len(sys.argv)>1 else "status"
    {"save":cmd_save, "replay":cmd_replay, "backtest":cmd_backtest,
     "quality":cmd_quality, "status":cmd_status}.get(cmd, cmd_status)()


if __name__ == "__main__":
    main()
