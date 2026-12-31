# -*- coding: utf-8 -*-
"""
配置层：权重、因子方向、数据可信度、预测周期 —— 四者分开管理
================================================================
本文件只存放"参数与元数据"，不含任何计算逻辑。
修改权重/方向/可信度/周期，只需改这里，不必动 engine.py 和 gold_mvp.py。
"""

# ------------------------------------------------------------
# 1. 数据源配置
# ------------------------------------------------------------
EM_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

SINA_XAU_URL = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
                "var%20_XAU=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU")
# v0.6：伦敦金现货实时报价（日内秒级更新，用于覆盖日K的close，解决"刷新数据不变"）
SINA_XAU_RT_URL = "https://hq.sinajs.cn/list=hf_XAU"
SINA_XAG_URL = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
                "var%20_XAG=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAG")
SINA_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}
SINA_FX_URL = "https://hq.sinajs.cn/list=fx_susdcny"
SINA_FX_JPY = "https://hq.sinajs.cn/list=fx_susdjpy"     # 日元，用于套息平仓代理
SINA_AUTD = "https://hq.sinajs.cn/list=gds_AUTD"        # 上海金TD，用于区域溢价
FRANKFURTER_FX = "https://api.frankfurter.app/latest?from=USD&to=CNY"
COINGECKO_BTC = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd&include_24hr_change=true"

COMEX_GOLD_SEC = "101.GC00Y"   # 仅用于期现基差对比

# 实际利率（10Y TIPS）与 SPDR 黄金 ETF 持仓
FRED_DFII10_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFII10"
FRED_T10YIE_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=T10YIE"   # 通胀预期 breakeven
FRED_DGS2_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS2"       # 2Y美债，Fed路径代理
FRED_DFF_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFF"         # 联邦基金利率
CFTC_COT_TXT = "https://www.cftc.gov/dea/newcot/deafut.txt"                     # CFTC持仓周报
SPDR_ARCHIVE_URL = ("https://api.spdrgoldshares.com/api/v1/historical-archive"
                    "?product=gld&exchange=NYSE&lang=en")
SPDR_API_HEADERS = {"User-Agent":"Mozilla/5.0",
                    "Origin":"https://www.spdrgoldshares.com",
                    "Referer":"https://www.spdrgoldshares.com/"}

# LIVE 行情（东方财富 secid）
LIVE_MARKETS = {
    "dxy":    {"secid": "100.UDI",   "name": "美元指数"},
    "silver": {"secid": "101.SI00Y", "name": "COMEX白银"},
    "copper": {"secid": "101.HG00Y", "name": "COMEX铜"},
    "oil":    {"secid": "102.CL00Y", "name": "NYMEX原油"},
}

TROY_OZ_TO_GRAM = 31.1034768  # 金衡盎司 -> 克，用于人民币金价换算

# ------------------------------------------------------------
# 2. 因子类别（三套模型的分组依据）
# ------------------------------------------------------------
CATEGORIES = {
    "tech_momentum": "技术面/动量",
    "usd_rates_fed": "美元/实际利率/Fed",
    "funds_flow":    "ETF/COMEX资金",
    "geopolitical":  "地缘/VIX/信用",
    "structural":    "央行购金/去美元化",
    "supply_other":  "供需/通胀/其他",
}

# 三套模型的类别权重（用户确认的第一版基准）
# 键 = 模型；值 = {类别: 权重%}，每套合计 100
MODEL_CATEGORY_WEIGHTS = {
    "short":  {"tech_momentum":30, "usd_rates_fed":40, "funds_flow":15,
               "geopolitical":8,  "structural":2,  "supply_other":5},
    "medium": {"tech_momentum":15, "usd_rates_fed":35, "funds_flow":15,
               "geopolitical":10, "structural":10, "supply_other":15},
    "long":   {"tech_momentum":5,  "usd_rates_fed":20, "funds_flow":10,
               "geopolitical":10, "structural":25, "supply_other":30},
}
MODEL_LABELS = {"short":"短期模型", "medium":"中期模型", "long":"长期模型"}

# 预测周期 -> 推荐模型（UI 可覆盖）
HORIZONS = [1, 3, 7, 30]
HORIZON_DEFAULT_MODEL = {1:"short", 3:"short", 7:"medium", 30:"medium"}

# ------------------------------------------------------------
# 3. 因子定义
# ------------------------------------------------------------
# 字段说明：
#   key          唯一标识
#   name         显示名
#   base_weight  第一版基准权重（用户给的表，合计100）
#   category     所属类别（对应三套模型分组）
#   direction    原始指标->score 的方向：+1 指标升利多 / -1 指标升利空
#                 （score 统一语义：正=利多黄金；snapshot 因子的 value 已是 score，direction 仅备注）
#   stability    方向稳定性：stable(稳定) / conditional(条件) / unstable(不稳定)
#                 -> 影响有效权重：1.0 / 0.75 / 0.5
#   corr_group   共线性群组，同组因子同时活跃时互相降权，避免重复计权
#   cred         数据可信度：'live'(有数据,参与) / 'snapshot_missing'(无数据,不参与)
#                实际可用性由 engine 中 scores 是否含该 key 决定（抓取失败自动降级为缺失）
#   decay        数据更新频率：fast(日) / slow(季度,慢衰减)
#   data_freq    数据周期说明
#   note         备注
#
# 【共线性群组说明】
#   'usd_rates' = DXY、实际利率、Fed路径 —— 三者高度相关。
#     降权公式：同组 k 个因子活跃时，每个有效权重 *= 1/(1+(k-1)*rho)，rho=0.6。
#     这样避免"同一件事被算三次"。
#   'precious'  = 白银/黄金 相对强弱（内部子项）

FACTORS = [
    # --- LIVE 实时因子 ---
    dict(key="gold_tech", name="黄金动量/技术面", base_weight=10, category="tech_momentum",
         direction=1, stability="stable", corr_group=None, cred="live", decay="fast",
         data_freq="日", note="60日趋势+20日动量+RSI14，由XAU现货实时计算"),
    dict(key="dxy", name="美元指数 DXY", base_weight=13, category="usd_rates_fed",
         direction=-1, stability="conditional", corr_group="usd_rates", cred="live", decay="fast",
         data_freq="日", note="120日Z-score；避险时美元与金可能同涨，方向条件性"),
    dict(key="silver_copper", name="白银/铜轮动", base_weight=2, category="supply_other",
         direction=1, stability="unstable", corr_group=None, cred="live", decay="fast",
         data_freq="日", note="已拆分：贵金属相对强弱(银/金比) + 工业金属强弱(铜)；方向不稳定，权重减半"),
    dict(key="oil", name="原油(通胀代理)", base_weight=1, category="supply_other",
         direction=1, stability="unstable", corr_group=None, cred="live", decay="fast",
         data_freq="日", note="间接代理：油价涨既可能推通胀(利多)也可能引发加息(利空)，仅1%"),

    # --- 宏观/低频因子（真实源或可复现代理，抓取失败自动降级为缺失） ---
    dict(key="real_rate", name="实际利率(10Y TIPS)", base_weight=17, category="usd_rates_fed",
         direction=-1, stability="stable", corr_group="usd_rates", cred="live", decay="fast",
         data_freq="日", source_hint="FRED DFII10(已接入)", note="极高权重；已接真实数据，与DXY共线降权"),
    dict(key="fed_path", name="Fed政策路径", base_weight=12, category="usd_rates_fed",
         direction=1, stability="conditional", corr_group="usd_rates", cred="live", decay="fast",
         data_freq="日", source_hint="CME FedWatch", note="降息预期已部分反映在实际利率中，不可简单叠加"),
    dict(key="etf", name="ETF持仓(SPDR)", base_weight=6, category="funds_flow",
         direction=1, stability="stable", corr_group=None, cred="live", decay="fast",
         data_freq="日", source_hint="SPDR GLD官方归档(已接入)", note="已接真实数据：GLD持仓吨数60日变化，流入利多"),
    dict(key="cot", name="COMEX投机净头寸", base_weight=4, category="funds_flow",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="fast",
         data_freq="周", source_hint="CFTC COT", note="拥挤度过高压制，方向条件性"),
    dict(key="cb_buying", name="央行购金", base_weight=7, category="structural",
         direction=1, stability="stable", corr_group=None, cred="live", decay="slow",
         data_freq="季度", source_hint="World Gold Council", note="长期结构性因子，慢衰减，不做日内更新"),
    dict(key="dedollar", name="去美元化", base_weight=3, category="structural",
         direction=1, stability="stable", corr_group=None, cred="live", decay="slow",
         data_freq="季度/年度", source_hint="IMF COFER", note="长期结构性因子，慢衰减"),
    dict(key="breakeven", name="通胀预期(Breakeven)", base_weight=4, category="supply_other",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="fast",
         data_freq="日", source_hint="FRED T10YIE", note="通胀预期升利多，但需结合实际利率"),
    dict(key="geopolitical", name="地缘冲突指数", base_weight=4, category="geopolitical",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="slow",
         data_freq="周/事件", source_hint="GPR Index / 新闻NLP", note="事件驱动，脉冲式衰减"),
    dict(key="vix", name="VIX风险压力", base_weight=2, category="geopolitical",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="fast",
         data_freq="日", source_hint="CBOE", note="避险利多，但极端时流动性危机可能同跌"),
    dict(key="sovereign", name="主权信用风险", base_weight=2, category="geopolitical",
         direction=1, stability="stable", corr_group=None, cred="live", decay="slow",
         data_freq="月度", source_hint="CDS利差", note="债务担忧利多"),
    dict(key="epu", name="政策不确定(EPU)", base_weight=2, category="geopolitical",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="slow",
         data_freq="月度", source_hint="policyuncertainty.com", note="不确定性利多"),
    dict(key="jewelry", name="金饰需求", base_weight=3, category="supply_other",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="slow",
         data_freq="季度", source_hint="WGC需求报告", note="高价通常抑制需求"),
    dict(key="mine_supply", name="矿产供给", base_weight=2, category="supply_other",
         direction=-1, stability="stable", corr_group=None, cred="live", decay="slow",
         data_freq="季度", source_hint="USGS/矿企季报", note="供给增加利空"),
    dict(key="recycling", name="回收金供应", base_weight=1, category="supply_other",
         direction=-1, stability="stable", corr_group=None, cred="live", decay="slow",
         data_freq="季度", source_hint="WGC", note="回收增加利空"),
    dict(key="yen_carry", name="日元套息平仓", base_weight=1, category="supply_other",
         direction=1, stability="unstable", corr_group=None, cred="live", decay="fast",
         data_freq="周", source_hint="CFTC日元净头寸", note="套息平仓避险利多，方向不稳定"),
    dict(key="btc", name="比特币资金分流", base_weight=1, category="supply_other",
         direction=-1, stability="unstable", corr_group=None, cred="live", decay="fast",
         data_freq="日", source_hint="CoinGecko", note="分流利空，但避险时可能同涨，方向不稳定"),
    dict(key="seasonality", name="季节性", base_weight=1, category="supply_other",
         direction=1, stability="unstable", corr_group=None, cred="live", decay="slow",
         data_freq="年度", source_hint="历史统计", note="弱因子，方向不稳定"),
    dict(key="regional", name="区域溢价(沪-伦)", base_weight=2, category="supply_other",
         direction=1, stability="conditional", corr_group=None, cred="live", decay="fast",
         data_freq="日", source_hint="SGE vs LBMA", note="上海溢价反映实物需求"),
]

# 校验基准权重合计
assert sum(f["base_weight"] for f in FACTORS) == 100, "基准权重合计必须为100"

# ------------------------------------------------------------
# 4. 共线性与稳定性的权重折扣参数
# ------------------------------------------------------------
CORR_RHO = 0.6                      # 共线群组内假设相关度
STABILITY_FACTOR = {"stable":1.0, "conditional":0.75, "unstable":0.5}

# v0.6.2：陈旧数据（缓存/抓取失败回退）的额外权重衰减。
# 陈旧数据仍可能包含方向信息，但不应与当日新鲜数据同权。
STALE_WEIGHT_DECAY = 0.30

# ------------------------------------------------------------
# 4b. 【v0.3 新增】数据质量分级 —— 与因子方向完全独立
# ------------------------------------------------------------
# 四个独立维度：来源等级 / 新鲜度 / 方向稳定性 / 完整性。
# 来源等级(grade) 决定可信度折扣；不要把"代理"当"真实"同等对待。
# 这是工程初始参数，须由历史回测误差重新校准，不应永久固定。
GRADE_CONF = {
    "A": 1.00,   # 官方原始数据：FRED / CFTC / WGC / SPDR 官方归档
    "B": 0.85,   # 可靠公开行情：新浪 / 东方财富 / 交易所公开数据
    "C": 0.45,   # 间接代理：用波动率/价格位置等推测（地缘/EPU/央行购金代理等）
    "D": 0.15,   # 人工输入 / 演示快照 / 未经验证
}
GRADE_NAME = {
    "A": "官方原始", "B": "公开行情", "C": "间接代理", "D": "演示/人工",
}
# 每个因子的来源等级（与 direction/stability 正交）
FACTOR_GRADE = {
    "gold_tech":"B", "dxy":"B", "silver_copper":"B", "oil":"B",
    "real_rate":"A", "fed_path":"A", "etf":"A", "cot":"A",
    "breakeven":"A", "vix":"A", "regional":"B", "yen_carry":"B", "btc":"B",
    "cb_buying":"C", "dedollar":"C", "geopolitical":"C", "sovereign":"C",
    "epu":"C", "jewelry":"C", "mine_supply":"C", "recycling":"C",
    "seasonality":"C",
}
# 新鲜度维度：由 engine 在运行时根据 staleness 判定（live/stale/quarterly）
# 完整性维度：由 engine 根据历史样本长度判定（full/partial/missing）

# ------------------------------------------------------------
# 4c. 【v0.3 新增】预测周期权重矩阵（独立于模型切换）
# ------------------------------------------------------------
# 关键：不要让 30 日模型简单把 1 日结果 ×30。
# 每个预测周期(交易日)有独立的类别权重，合计 100。
# 用户给的 1/3/7/30 因子期限表 -> 聚合到类别层的初始建议：
#   1日  重短动量+美元+VIX；30日 重实际利率/Fed+央行购金+供需。
HORIZON_CATEGORY_WEIGHTS = {
    1:  {"tech_momentum":30, "usd_rates_fed":35, "funds_flow":8,
         "geopolitical":18, "structural":2,  "supply_other":7},
    3:  {"tech_momentum":22, "usd_rates_fed":35, "funds_flow":12,
         "geopolitical":15, "structural":4,  "supply_other":12},
    7:  {"tech_momentum":16, "usd_rates_fed":33, "funds_flow":16,
         "geopolitical":11, "structural":9,  "supply_other":15},
    30: {"tech_momentum":10, "usd_rates_fed":30, "funds_flow":15,
         "geopolitical":10, "structural":20, "supply_other":15},
}
assert all(abs(sum(v.values())-100)<1e-6 for v in HORIZON_CATEGORY_WEIGHTS.values()), \
    "每个周期类别权重必须合计100"

# 【v0.4 新增】动态周期权重：不同市场状态下，同一周期的类别权重不同。
# 核心：不让固定30日模型永远用历史下跌数据解释未来。
# 键 = 市场状态(A~F)，值 = 该状态下基础类别权重（再叠加周期微调）。
REGIME_CATEGORY_WEIGHTS = {
    "A强势上涨": {"tech_momentum":35, "usd_rates_fed":25, "funds_flow":20,
                 "geopolitical":5,  "structural":5,  "supply_other":10},
    "B反弹上涨": {"tech_momentum":30, "usd_rates_fed":25, "funds_flow":20,
                 "geopolitical":8,  "structural":5,  "supply_other":12},
    "C底部反转观察": {"tech_momentum":25, "usd_rates_fed":20, "funds_flow":25,
                   "geopolitical":12, "structural":6,  "supply_other":12},
    "D横盘震荡": {"tech_momentum":20, "usd_rates_fed":30, "funds_flow":15,
                 "geopolitical":12, "structural":10, "supply_other":13},
    "E持续下跌": {"tech_momentum":25, "usd_rates_fed":35, "funds_flow":15,
                 "geopolitical":10, "structural":8,  "supply_other":7},
    "F恐慌下跌": {"tech_momentum":10, "usd_rates_fed":15, "funds_flow":5,
                 "geopolitical":35, "structural":5,  "supply_other":30},
}
assert all(abs(sum(v.values())-100)<1e-6 for v in REGIME_CATEGORY_WEIGHTS.values()), \
    "每个市场状态类别权重必须合计100"

# 市场对短期优先的加成：在 A/B/C/F 状态，1/3日周期额外提高技术面与短期动量权重
SHORT_TERM_BOOST_REGIMES = ["A强势上涨","B反弹上涨","C底部反转观察","F恐慌下跌"]
SHORT_TERM_BOOST_HORIZONS = [1, 3]

# 周期 -> 默认模型（UI 覆盖用；引擎默认改用 HORIZON_CATEGORY_WEIGHTS）
HORIZON_DEFAULT_MODEL = {1:"short", 3:"short", 7:"medium", 30:"long"}

# ------------------------------------------------------------
# 4d. 【v0.3 新增】权重上限机制（防归一化后被动放大）
# ------------------------------------------------------------
MAX_SINGLE_FACTOR_WEIGHT = 18.0   # 单因子有效权重上限%（技术面先压到18）
MAX_CORR_GROUP_WEIGHT = 45.0      # 同一共线组(usd_rates)总权重上限%
MAX_PROXY_TOTAL_WEIGHT = 40.0     # C级代理因子总权重上限%
MAX_SINGLE_SOURCE_WEIGHT = 45.0   # 单一数据源依赖上限%（如全部来自FRED）

# ------------------------------------------------------------
# 4e. 【v0.3 新增】技术面拆分与共线性降权
# ------------------------------------------------------------
# 用户指出：gold_tech 的 r60/r20/RSI 是同一件事（下跌动量）被算三次。
# 拆成 4 个子因子，各自独立计算，再按共线性降权合成一个 gold_tech score。
TECH_SUBFACTOR_WEIGHTS = {
    "trend": 0.30,       # 趋势：MA20/MA60 斜率、价格相对均线
    "momentum": 0.25,    # 动量：20/60日收益率（与趋势相关）
    "oscillator":0.30,   # 超买超卖：RSI14、RSI背离、布林带位置
    "volatility":0.15,   # 波动率：ATR、已实现波动率变化
}
TECH_SUB_CORR = 0.5      # 趋势 与 动量 的相关度假设 -> 两者互相降权
OVERSOLD_RSI = 32        # RSI 低于此值视为超卖，触发反转观察
OVERBOUGHT_RSI = 68

# ------------------------------------------------------------
# 4f. 【v0.3 新增】反转预警规则
# ------------------------------------------------------------
# 只提示"反转迹象"，不等于"反转确认"。超卖≠马上上涨。
REVERSAL_RULES = [
    "rsi_oversold", "rsi_bullish_divergence", "macd_hist_rising",
    "price_above_ma20", "dxy_weak", "real_rate_falling", "etf_inflow",
]

# ------------------------------------------------------------
# 5. 区间生成与校准
# ------------------------------------------------------------
DRIFT_AT_FULL_SCORE = 0.35          # 动力分满分(100)对应的年化漂移（放大以增强周期区分度）
Z_SCORES = {"z80":1.2816, "z95":1.6449}

# 实用目标区间：每个预测周期的"区间总宽度"（美元/盎司），用于主展示。
# 用户设定：短期约50，30日最多100。统计95%区间另作参考，不再作为主区间。
TARGET_BAND_WIDTH = {1:50, 3:60, 7:80, 30:100}
# 统计区间仍保留（作为参考，诚实标注其真实置信水平）
STAT_BAND_ENABLED = True

# 【v0.3 修正】交易日口径：期权/波动率年化用 252 交易日，不是 365 自然日。
# 统计区间 sigma_h = vol_annual * sqrt(h / 252)，h 为交易日数。
TRADING_DAYS_YEAR = 252

# 【v0.3 新增】三套区间并存，用途不同，必须明确区分：
#   band        = 模型目标区间（人为设定的方向性交易区间，主展示）
#   stat_p80    = 80% 统计区间（历史波动率/回测残差，常规波动范围）
#   stat_p95    = 95% 统计区间（极端波动风险范围）
BAND_KINDS = {
    "band":"模型目标区间(方向性)", "stat_p80":"80%统计区间(常规波动)",
    "stat_p95":"95%统计区间(极端风险)",
}
# 震荡判定：未来 h 交易日收益落在 ±neutral_band_pct 内视为"震荡"
NEUTRAL_BAND_PCT = {1:0.3, 3:0.5, 7:0.8, 30:1.5}
# v0.6.1：预测方向专用中性阈值（独立于 NEUTRAL_BAND_PCT，后者用于区间中性带）。
# 30日阈值收窄到0.6%，使中枢+0.9%左右的目标价判为"偏多"，与概率/结论方向一致。
DIRECTION_NEUTRAL_PCT = {1:0.25, 3:0.4, 7:0.6, 30:0.6}

# 【v0.3 新增】涨跌概率：由动力分映射，须经历史样本外回测校准。
# 未校准时标注 theoretical，不可当真实概率。三概率按周期分别计算。
PROB_METHOD = "signal_z_calibrated"   # theoretical / signal_z_calibrated
PROB_DEFAULT = {1:{"up":0.30,"down":0.45,"flat":0.25},
                3:{"up":0.28,"down":0.48,"flat":0.24},
                7:{"up":0.27,"down":0.50,"flat":0.23},
                30:{"up":0.25,"down":0.55,"flat":0.20}}

# v0.6.8：两套方向概率口径必须分开命名、分开使用，禁止混算。
#   model    = 模型方向概率（compute_probs）：正式预测记录保存的就是这一组，
#              唯一进入方向概率回测 / Brier Score / 概率校准的口径。
#   scenario = 情景树隐含方向分布（direction_from_scenarios）：仅做情景结构披露，
#              不写入历史记录、不参与回测/Brier/校准。
PROB_SET_LABELS = {
    "model": "模型方向概率",
    "scenario": "情景树隐含方向分布",
}
FORMAL_PROB_SET = "model"

# 区间校准参数：MVP 用理论值；回测跑出历史误差后由 backtest.py 覆盖 calib.json
CALIBRATION_DEFAULT = {
    "z80": 1.2816, "z95": 1.6449,
    "source": "theoretical",        # 'theoretical' / 'replay_fitted_unvalidated' / 'live_validated'
    "calibrated": False,
    "note": "理论正态分位数；需回测校准（黄金肥尾，实际区间应更宽）",
}

# v0.6.4：校准状态码（机器可读）+ 中文标签。
# 关键区分：历史回放拟合的参数，不等于经过真实到期预测验证的校准。
CALIB_STATUS_LABELS = {
    "replay_fitted_unvalidated": "历史回放参数拟合 · 未真实验证",
    "insufficient_samples": "真实到期样本不足 · 未验证",
    "live_validated": "真实到期样本已验证",
    "theoretical": "理论值 · 未校准",
}
# 真实到期非重叠样本门槛：达到后才允许把状态切到 live_validated
LIVE_VALIDATION_MIN_SAMPLES = 30

# ------------------------------------------------------------
# 6. 快照模式（演示用）
# ------------------------------------------------------------
# 默认 False：无真实数据的 snapshot 因子标记缺失、不参与计算。
# 置 True 时，使用 DEMO_SNAPSHOT_VALUES 里的示例值参与计算——仅供演示，不可当真实信号。
DEMO_SNAPSHOT_MODE = False
DEMO_SNAPSHOT_VALUES = {
    "real_rate": -0.6, "fed_path": 0.3, "etf": 0.2, "cot": 0.3,
    "cb_buying": 1.2, "dedollar": 0.9, "breakeven": 0.4, "geopolitical": 0.8,
    "vix": 0.3, "sovereign": 0.6, "epu": 0.5, "jewelry": -0.3,
    "mine_supply": -0.1, "recycling": -0.2, "yen_carry": 0.2, "btc": -0.2,
    "seasonality": 0.1, "regional": 0.3,
}

# ------------------------------------------------------------
# 7. 【v0.5 新增】未来事件与情景配置
# ------------------------------------------------------------
# 四类未来事件：Fed政策 / 美国宏观 / 地缘 / 资金市场风险
# 每个事件：影响方向(gold影响) / 预期差权重 / 数据可得性
EVENT_CATEGORIES = {
    "fed_policy": "美联储政策",
    "us_macro": "美国宏观数据",
    "geopolitical": "国际地缘政治",
    "market_risk": "资金与市场风险",
}
# 事件清单（未来30交易日需监测）
EVENT_CATALOG = [
    dict(key="fed_rate", cat="fed_policy", name="FOMC利率决议",
         desc="加息/维持/降息；关注与市场的预期差", impact="取决于预期差"),
    dict(key="fed_tone", cat="fed_policy", name="美联储官员讲话",
         desc="鹰派/鸽派倾向", impact="取决于预期差"),
    dict(key="cpi", cat="us_macro", name="美国CPI",
         desc="通胀是否超预期；影响实际利率预期", impact="预期差驱动"),
    dict(key="pce", cat="us_macro", name="美国PCE",
         desc="美联储关注的核心通胀指标", impact="预期差驱动"),
    dict(key="nfp", cat="us_macro", name="非农就业",
         desc="就业强弱影响降息预期", impact="预期差驱动"),
    dict(key="unemployment", cat="us_macro", name="失业率",
         desc="经济是否恶化", impact="弱→利多"),
    dict(key="gdp", cat="us_macro", name="GDP",
         desc="经济增长变化", impact="弱→利多"),
    dict(key="real_rate", cat="us_macro", name="10年期实际利率",
         desc="对黄金的直接定价压力", impact="升→利空"),
    dict(key="ukraine", cat="geopolitical", name="俄乌局势",
         desc="停火→避险溢价下降；升级→利多", impact="双向"),
    dict(key="middle_east", cat="geopolitical", name="中东局势",
         desc="冲突升级或缓和", impact="双向"),
    dict(key="great_power", cat="geopolitical", name="大国关系",
         desc="制裁/贸易/金融风险", impact="紧张→利多"),
    dict(key="military", cat="geopolitical", name="重大军事冲突",
         desc="避险需求及流动性冲击", impact="初期利多/流动性危机先跌"),
    dict(key="usd_surge", cat="market_risk", name="美元突然走强",
         desc="黄金承压", impact="利空"),
    dict(key="yield_surge", cat="market_risk", name="美债收益率上涨",
         desc="实际利率压力", impact="利空"),
    dict(key="etf_outflow", cat="market_risk", name="ETF大规模流出",
         desc="资金面利空", impact="利空"),
    dict(key="equity_crash", cat="market_risk", name="全球股市暴跌",
         desc="避险利多或流动性抛售", impact="双向"),
    dict(key="cb_buying", cat="market_risk", name="央行购金变化",
         desc="中长期供需", impact="增持→利多"),
]

# Fed 政策信号情景（默认概率为工程先验，由 DGS2 推断覆盖；DFF 不参与公式）
# v0.6.4：Fed 三项是【政策信号】强度，不是实际加息/降息概率。
# 原名称"降息/超预期鸽派"容易被读成"降息概率40%"，改为信号口径。
FED_SCENARIOS = [
    dict(key="hawkish", name="鹰派政策信号", gold_dir=-1, default_prob=0.15),
    dict(key="hold",    name="政策立场维持", gold_dir=0,  default_prob=0.45),
    dict(key="dovish",  name="鸽派政策信号", gold_dir=1,  default_prob=0.40),
]
FED_SCENARIO_NOTE = ("三项为【政策信号强度】的模型估计：鸽派信号=声明/点阵图偏鸽或降息倾向增强，"
                     "鹰派信号=偏鹰或加息倾向增强，维持=政策立场不变。"
                     "不等于实际加息/降息的市场概率，也不是CME FedWatch数值。")

# 宏观情景树：每个情景 = 目标价相对现价的方向偏移(年化换算前的 bps 基数) + 默认概率
# 真实概率由 Fed 隐含预期 + 宏观数据 + 地缘状态 + 市场状态动态计算
# drift_bps = 该情景在 30 交易日内的目标涨跌幅（基点，正整数=上涨）
MACRO_SCENARIOS = [
    dict(key="hawkish",  name="鹰派情景", desc="加息预期升温、实际利率上涨",
         drift_bps=-250, default_prob=0.25),
    dict(key="dovish",   name="鸽派情景", desc="降息预期升温、美元走弱",
         drift_bps=+300, default_prob=0.30),
    dict(key="stable",   name="经济平稳情景", desc="利率维持、宏观数据符合预期",
         drift_bps=+20,  default_prob=0.30),
    dict(key="geopolitical", name="地缘风险情景", desc="突发冲突、避险需求上升",
         drift_bps=+420, default_prob=0.15),
]
assert abs(sum(s["default_prob"] for s in MACRO_SCENARIOS)-1.0)<1e-6, \
    "宏观情景默认概率必须合计100%"

# 概率校准：目标价误差的反推系数（由 backtest 校准覆盖）
SCENARIO_DRIFT_SCALE = 1.0   # drift_bps 已按30交易日标定，不再额外折减

# 人民币黄金联合模拟参数
FX_VOL_ANNUAL = 0.035        # USD/CNY 年化波动率（经验值，可由历史校准）
FX_GOLD_CORR = 0.25          # 国际金价与USD/CNY的相关性（经验值）
PREMIUM_MEAN = 0.0           # 国内溢价均值%（可由沪金TD-伦敦金历史校准）
PREMIUM_VOL = 0.012          # 国内溢价的波动率

# 概率校准存储
CALIB_QUALITY_JSON = "calib_quality.json"
