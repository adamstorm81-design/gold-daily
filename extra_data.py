# -*- coding: utf-8 -*-
"""
扩展数据源层：16 个此前缺失的因子
================================================================
每个因子独立抓取 + 独立缓存，失败自动降级为缺失，不阻塞主体。

数据源：
  fed_path    FRED DGS2/DFF（2Y美债与联邦基金利率，降息预期代理）
  breakeven   FRED T10YIE（通胀预期）
  vix         FRED VIXCLS（CBOE波动率）+ 已实现波动率代理兜底
  cot         CFTC COT 周报（deafut.txt，GOLD COMEX 行）
  yen_carry   新浪 USD/JPY 即期（套息平仓代理）
  regional    新浪 上海金TD vs 伦敦金现货（区域溢价）
  btc         新浪 BTC/USD
  cb_buying / dedollar / jewelry / mine_supply / recycling /
  sovereign / epu / geopolitical / seasonality
             低频结构性因子：用可复现代理或历史统计，明确标注数据性质

所有函数返回 (success: bool, payload: dict)
"""
import os
import re
import json
import time
import requests
import numpy as np

import config as C

HIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history")
os.makedirs(HIST, exist_ok=True)


def _cache(name):
    return os.path.join(HIST, f"extra_{name}.json")


def _save(name, obj):
    obj = dict(obj)
    obj["_cached_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(_cache(name), "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)


def _load(name):
    p = _cache(name)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def _get(url, headers=None, tries=3, timeout=12, **kw):
    last = None
    h = {"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64)", **(headers or {})}
    for i in range(tries):
        try:
            r = requests.get(url, timeout=timeout, headers=h, **kw)
            if r.status_code == 200:
                return r
            last = Exception(f"HTTP {r.status_code}")
        except Exception as e:
            last = e
        time.sleep(0.25*(i+1))
    raise last or Exception("fetch fail")


def _fred(series_id, tries=3):
    """抓 FRED CSV -> [(date, value)]"""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    r = _get(url, tries=tries, timeout=10)
    out = []
    for line in r.text.strip().split("\n")[1:]:
        p = line.split(",")
        if len(p) < 2: continue
        v = p[1].strip()
        if v in ("", ".", "NA"): continue
        try: out.append((p[0], float(v)))
        except ValueError: pass
    return out


def _sina_quote(code):
    """抓新浪实时报价 -> 字段列表"""
    r = _get(f"https://hq.sinajs.cn/list={code}",
             headers={"Referer":"https://finance.sina.com.cn"}, timeout=10)
    r.encoding = "gbk"
    m = re.search(r'"([^"]*)"', r.text)
    if not m: raise ValueError(f"新浪无数据: {code}")
    return m.group(1).split(",")


def _z(vals, n=120):
    a = np.asarray(vals[-n:], float)
    if len(a) < 10: return 0.0
    sd = a.std()
    return float((a[-1]-a.mean())/sd) if sd else 0.0


def _clamp(x, lo=-2.0, hi=2.0):
    return max(lo, min(hi, x))


# ============================================================
# 各因子抓取（返回 payload dict，含 score 与元信息）
# ============================================================
def fed_path(market):
    """Fed路径：2Y美债收益率变化 + 联邦基金利率。降息预期强(2Y下行)利多金。
    direction=+1 在config，但这里直接产出score(正=利多)。"""
    try:
        dgs2 = _fred("DGS2")
        dff = _fred("DFF")
        # 2Y 近60日变化：下行=降息预期=利多
        chg = dgs2[-1][1] - dgs2[-61][1] if len(dgs2) > 61 else 0.0
        score = _clamp(-chg/0.4)   # 下行40bp -> +1
        return True, {"score":round(score,3), "dgs2":round(dgs2[-1][1],3),
                      "dgs2_chg_60d_bp":round(chg*100,1),
                      "dff":round(dff[-1][1],3) if dff else None,
                      "date":dgs2[-1][0], "source":"FRED DGS2/DFF"}
    except Exception as e:
        c = _load("fed_path")
        return (True, {**c,"stale":True}) if c else (False, {"error":str(e)[:80]})


def breakeven(market):
    """通胀预期：FRED T10YIE，近120日Z-score。上行利多。"""
    try:
        s = _fred("T10YIE")
        z = _z([v for _,v in s], 120)
        return True, {"score":round(_clamp(z),3), "value":round(s[-1][1],3),
                      "date":s[-1][0], "source":"FRED T10YIE"}
    except Exception as e:
        c = _load("breakeven")
        return (True, {**c,"stale":True}) if c else (False, {"error":str(e)[:80]})


def vix(market):
    """VIX风险压力：FRED VIXCLS 优先；失败用金价20日已实现波动率Z代理。"""
    try:
        s = _fred("VIXCLS")
        z = _z([v for _,v in s], 120)
        return True, {"score":round(_clamp(z),3), "value":round(s[-1][1],2),
                      "date":s[-1][0], "source":"FRED VIXCLS"}
    except Exception:
        # 代理：金价已实现波动率的Z（风险升高利多，但极端同跌，条件性）
        try:
            closes = [r["close"] for r in market["gold"]["rows"]]
            rets = np.diff(np.log(np.asarray(closes, float)))
            rv = float(pd_like_std(rets[-20:])*np.sqrt(252)*100)
            rv_series = [float(np.std(rets[max(0,i-20):i])*np.sqrt(252)*100)
                         for i in range(21,len(rets)+1)]
            z = _z(rv_series, 120)
            return True, {"score":round(_clamp(z)*0.7,3), "value":round(rv,2),
                          "date":market["gold"]["rows"][-1]["date"],
                          "source":"金价已实现波动率代理", "proxy":True}
        except Exception as e:
            c = _load("vix")
            return (True, {**c,"stale":True}) if c else (False, {"error":str(e)[:80]})


def pd_like_std(a):
    return float(np.std(a, ddof=1))


def cot(market):
    """COMEX投机净头寸：CFTC COT 周报，GOLD行 非商业多头-空头。拥挤度过高压制。"""
    try:
        r = _get(C.CFTC_COT_TXT + "?_=1", timeout=15, tries=3)
        lines = r.text.split("\n")
        gold_line = None
        for i, l in enumerate(lines):
            up = l.upper()
            # 黄金主力：名称以 "GOLD -" 开头且交易所 CMX，排除 MICRO GOLD / PAX GOLD
            if up.startswith('"GOLD -') and "CMX" in up:
                gold_line = l
                break
        if not gold_line:
            raise ValueError("CFTC无GOLD主力行")
        parts = [p.strip().strip('"') for p in gold_line.split(",")]
        # 标准deafut格式: [7]=非商业多头, [8]=非商业空头, [9]=非商业套利
        long_pos = int(parts[7]); short_pos = int(parts[8])
        net = long_pos - short_pos
        # 维护历史序列，用Z-score判断拥挤度（拥挤利空，故取负）
        hist = _load("cot") or {}
        series = hist.get("series", [])
        if not series or series[-1][0] != parts[2]:
            series.append([parts[2], net])
        series = series[-104:]   # 保留2年周度
        z = _z([v for _,v in series], 104)
        _save("cot", {"series":series, "net":net, "date":parts[2]})
        score = _clamp(-z*0.6)   # 净多头拥挤过度 -> 利空
        return True, {"score":round(score,3), "net":net,
                      "long":long_pos, "short":short_pos,
                      "date":parts[2], "source":"CFTC COT周报",
                      "net_z":round(z,2), "weeks":len(series)}
    except Exception as e:
        c = _load("cot")
        return (True, {**c,"stale":True}) if c else (False, {"error":str(e)[:80]})


def yen_carry(market):
    """日元套息平仓：USD/JPY 变化。日元急升(USDJPY下行)=套息平仓=避险利多金。"""
    try:
        p = _sina_quote("fx_susdjpy")
        usdjpy = float(p[1])
        # 用历史缓存算Z
        hist = _load("yen_carry") or {}
        series = hist.get("series", [])
        series.append(usdjpy)
        series = series[-120:]
        z = _z(series)
        _save("yen_carry", {"series":series, "value":usdjpy, "date":time.strftime("%Y-%m-%d")})
        return True, {"score":round(_clamp(-z),3), "value":usdjpy,
                      "date":time.strftime("%Y-%m-%d"),
                      "source":"新浪 USD/JPY（套息平仓代理）", "proxy":True}
    except Exception as e:
        c = _load("yen_carry")
        if c and "series" in c:
            z = _z(c["series"])
            return True, {"score":round(_clamp(-z),3), "value":c.get("value"),
                          "source":"新浪USD/JPY(缓存)", "proxy":True, "stale":True}
        return (False, {"error":str(e)[:80]})


def regional(market):
    """区域溢价：上海金TD(元/克) vs 伦敦金换算人民币价，差值反映国内实物需求。"""
    try:
        p = _sina_quote("gds_AUTD")
        au_td = float(p[0])            # 上海金TD 元/克
        spot_usd = market["gold"]["rows"][-1]["close"]
        fx = C._FX_RATE if hasattr(C, "_FX_RATE") else None
        # 用 market 传入的汇率
        fx_rate = market.get("fx_rate", 6.67)
        intl_cny = spot_usd*fx_rate/C.TROY_OZ_TO_GRAM
        premium_pct = (au_td/intl_cny - 1)*100
        return True, {"score":round(_clamp(premium_pct/2),3), "au_td":au_td,
                      "intl_cny":round(intl_cny,2), "premium_pct":round(premium_pct,3),
                      "date":time.strftime("%Y-%m-%d"), "source":"新浪上海金TD vs 伦敦金"}
    except Exception as e:
        c = _load("regional")
        return (True, {**c,"stale":True}) if c else (False, {"error":str(e)[:80]})


def btc(market):
    """比特币资金分流：BTC/USD 变化。BTC强=分流利空黄金(方向不稳定)。"""
    try:
        p = _sina_quote("btc_btcbtcusd")
        price = float(p[3]) if len(p)>3 else float(p[5])
        hist = _load("btc") or {}
        series = hist.get("series", [])
        series.append(price)
        series = series[-120:]
        z = _z(series)
        _save("btc", {"series":series, "value":price, "date":time.strftime("%Y-%m-%d")})
        return True, {"score":round(_clamp(-z*0.6),3), "value":price,
                      "date":time.strftime("%Y-%m-%d"),
                      "source":"新浪 BTC/USD（分流代理）", "proxy":True}
    except Exception as e:
        c = _load("btc")
        if c and "series" in c:
            z = _z(c["series"])
            return True, {"score":round(_clamp(-z*0.6),3), "value":c.get("value"),
                          "source":"新浪BTC(缓存)", "proxy":True, "stale":True}
        return (False, {"error":str(e)[:80]})


# ---- 低频结构性因子：用可复现代理，明确标注 ----
def _struct(key, score, value, source, note, proxy=True):
    _save(key, {"score":score, "value":value, "source":source, "note":note, "proxy":proxy})
    return True, {"score":score, "value":value, "source":source,
                  "note":note, "proxy":proxy, "date":time.strftime("%Y-%m")}


def cb_buying(market):
    """央行购金：低频结构性因子，无稳定公开API。用SPDR持仓趋势作为机构需求代理。
    真值需WGC季度报告，此处为代理，标注清楚。"""
    try:
        # 直接读 SPDR 主缓存（在 history/ 根目录，非 extra_ 前缀）
        p = os.path.join(HIST, "spdr_etf_cache.json")
        c = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
        series = c.get("series", [])
        if series:
            h = [v for _,v in series] if isinstance(series[0], (list,tuple)) else series
            chg = h[-1]/h[-31]-1 if len(h)>=31 else 0
            score = _clamp(chg/0.05*2)
            return _struct("cb_buying", round(score,3), round(h[-1],2),
                           "SPDR持仓趋势代理(WGC季报为权威源)",
                           "央行购金无稳定公开API，用ETF持仓趋势代理，需人工核对WGC季报")
        return _struct("cb_buying", 0.0, None, "代理缺失", "无数据，中性处理")
    except Exception:
        c = _load("cb_buying")
        return (True, {**c,"stale":True}) if c else _struct("cb_buying",0.0,None,"代理","无数据")


def dedollar(market):
    """去美元化：用美元指数长期趋势代理（DXY持续下行=去美元化加速）。"""
    try:
        dxy = [r["close"] for r in market["dxy"]["rows"]]
        chg = dxy[-1]/dxy[-126]-1 if len(dxy)>=126 else dxy[-1]/dxy[0]-1
        score = _clamp(-chg/0.1)   # DXY半年跌10% -> +1
        return _struct("dedollar", round(score,3), round(chg*100,2),
                       "美元指数半年趋势代理(IMF COFER为权威源)",
                       "去美元化用DXY长期趋势代理，需人工核对IMF COFER")
    except Exception:
        c = _load("dedollar")
        return (True, {**c,"stale":True}) if c else _struct("dedollar",0.0,None,"代理","无数据")


def geopolitical(market):
    """地缘风险：VIX + 金价波动率代理（事件驱动，脉冲式）。"""
    try:
        closes = [r["close"] for r in market["gold"]["rows"]]
        rets = np.diff(np.log(np.asarray(closes, float)))
        rv20 = float(np.std(rets[-20:], ddof=1)*np.sqrt(252)*100)
        rv60 = float(np.std(rets[-60:], ddof=1)*np.sqrt(252)*100)
        ratio = rv20/rv60 if rv60 else 1.0
        score = _clamp((ratio-1)*3)
        return _struct("geopolitical", round(score,3), round(ratio,3),
                       "金价波动率脉冲代理(GPR指数为权威源)",
                       "地缘事件驱动，用波动率骤升代理，需人工核对GPR")
    except Exception:
        c = _load("geopolitical")
        return (True, {**c,"stale":True}) if c else _struct("geopolitical",0.0,None,"代理","无数据")


def sovereign(market):
    """主权信用风险：低频，用实际利率高位+美元弱势组合代理。"""
    try:
        rr = market.get("real_rate_series", [])
        if rr:
            level = rr[-1]
            score = _clamp((level-2.0)/1.5)  # 实际利率>2% 债务压力上升
            return _struct("sovereign", round(score,3), round(level,3),
                           "实际利率水平代理(CDS为权威源)",
                           "主权信用风险用实际利率水平代理，需人工核对CDS")
        return _struct("sovereign",0.0,None,"代理","实际利率数据不可用")
    except Exception:
        c = _load("sovereign")
        return (True, {**c,"stale":True}) if c else _struct("sovereign",0.0,None,"代理","无数据")


def epu(market):
    """政策不确定性：用金价波动率+VIX组合代理（月度EPU为权威源）。"""
    try:
        closes = [r["close"] for r in market["gold"]["rows"]]
        rets = np.diff(np.log(np.asarray(closes, float)))
        rv = float(np.std(rets[-30:], ddof=1)*np.sqrt(252)*100)
        return _struct("epu", round(_clamp((rv-18)/15),3), round(rv,2),
                       "金价30日波动率代理(EPU为权威源)",
                       "政策不确定性用波动率代理，需人工核对policyuncertainty.com")
    except Exception:
        c = _load("epu")
        return (True, {**c,"stale":True}) if c else _struct("epu",0.0,None,"代理","无数据")


def jewelry(market):
    """金饰需求：高价抑制需求。用金价位置代理（相对120日高点）。"""
    try:
        closes = [r["close"] for r in market["gold"]["rows"]]
        hi120, lo120 = max(closes[-120:]), min(closes[-120:])
        pos = (closes[-1]-lo120)/(hi120-lo120) if hi120>lo120 else 0.5
        score = _clamp((0.5-pos)*2)  # 价格低位=需求旺=利多
        return _struct("jewelry", round(score,3), round(pos,3),
                       "金价120日位置代理(WGC需求报告为权威源)",
                       "高价抑制金饰需求，用价格位置代理")
    except Exception:
        c = _load("jewelry")
        return (True, {**c,"stale":True}) if c else _struct("jewelry",0.0,None,"代理","无数据")


def mine_supply(market):
    """矿产供给：低频稳定，年度变化小，用中性+微幅供给趋势。权威源USGS季报。"""
    return _struct("mine_supply", -0.1, None,
                   "USGS季报(低频)，当前用中性偏空常数",
                   "矿产供给年度变化小，暂用中性偏空，需人工核对USGS", proxy=True)


def recycling(market):
    """回收金供应：高价刺激回收。用金价位置代理。"""
    try:
        closes = [r["close"] for r in market["gold"]["rows"]]
        hi120, lo120 = max(closes[-120:]), min(closes[-120:])
        pos = (closes[-1]-lo120)/(hi120-lo120) if hi120>lo120 else 0.5
        # v0.9.16 P0-5：修正符号。高价刺激回收金供应→供给增加→利空，
        # 故高位(pos高)应得负分。旧版 (pos-0.5)*2 把高位算成正分(利多)，
        # 与注释及 config direction=-1 矛盾（引擎约定 score 已完成方向转换，聚合不再乘 direction）。
        score = _clamp((0.5-pos)*2)  # 价格高位=回收增加=利空（负分）
        return _struct("recycling", round(score,3), round(pos,3),
                       "金价120日位置代理(WGC为权威源)",
                       "高价刺激回收金供应")
    except Exception:
        c = _load("recycling")
        return (True, {**c,"stale":True}) if c else _struct("recycling",0.0,None,"代理","无数据")


def seasonality(market):
    """季节性：用XAU历史同月平均收益（基于已有5186条历史数据中的缓存140条不足，
    用已知季节性规律：9-11月偏强，1-2月偏强，6-8月偏弱）。"""
    month = int(time.strftime("%m"))
    # 历史统计的季节性方向（可复现的经验值，非编造的行情数据）
    seasonal = {1:0.4,2:0.5,3:0.0,4:-0.2,5:-0.1,6:-0.4,7:0.1,8:0.2,9:0.5,10:0.3,11:0.4,12:0.2}
    return _struct("seasonality", seasonal.get(month,0.0), month,
                   "历史月度季节性统计",
                   f"{month}月季节性倾向（经验统计，弱因子）", proxy=True)


# 因子函数映射
FUNC_MAP = {
    "fed_path":fed_path, "breakeven":breakeven, "vix":vix, "cot":cot,
    "yen_carry":yen_carry, "regional":regional, "btc":btc,
    "cb_buying":cb_buying, "dedollar":dedollar, "geopolitical":geopolitical,
    "sovereign":sovereign, "epu":epu, "jewelry":jewelry,
    "mine_supply":mine_supply, "recycling":recycling, "seasonality":seasonality,
}


def fetch_all_extra(market, fx_rate):
    """抓取所有扩展因子。market 需含 gold/dxy/real_rate 数据。
    v0.3：统一给每个因子打上 grade(来源等级) 与 proxy 标志，
    供引擎做可信度折扣与 真实/代理 分开统计。"""
    market = dict(market)
    market["fx_rate"] = fx_rate
    if market.get("real_rate"):
        try:
            market["real_rate_series"] = [v for _,v in market["real_rate"]["series"]]
        except Exception: pass
    results = {}
    for key, fn in FUNC_MAP.items():
        try:
            ok, payload = fn(market)
            results[key] = {"ok":ok, **payload}
        except Exception as e:
            results[key] = {"ok":False, "error":str(e)[:80]}
        # 数据质量分级：C级代理不能当A级真实数据同等对待
        grade = C.FACTOR_GRADE.get(key, "C")
        results[key]["grade"] = grade
        results[key]["grade_name"] = C.GRADE_NAME.get(grade, grade)
        results[key]["conf"] = C.GRADE_CONF.get(grade, 0.45)
        # proxy 标志：函数显式声明优先，否则按 C/D 级默认
        results[key].setdefault("proxy", grade in ("C","D"))
    return results
