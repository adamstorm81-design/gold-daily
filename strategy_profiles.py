# -*- coding: utf-8 -*-
"""
v0.9.36 交易研究档案（独立只读展示配置）
================================================================
三档研究模式只控制「研究候选的展示与确认阶段」，**不改变交易权限**：
- 交易权限仍由数据时效、宏观事件门控、方向冲突等独立条件判断；
- 预测算法、概率映射、冻结快照、历史账本均不读取、不修改本配置；
- 所有价格、方向与条件均为策略研究示例，不构成投资建议；
- 真实到期样本 0，策略维持 unvalidated。

模式说明：
- conservative 保守研究：仅展示已确认的研究条件（require_confirmation=True，不展示待确认候选）；
- standard 标准研究：展示观察区与待确认条件（回调/反弹/突破），确认后才具备触发资格；
- aggressive 激进研究：提前展示研究区间与假设，明确未确认，不改变数据与宏观限制。
激进档的具体阈值需要经过历史验证，本版仅做展示分层，不承诺任何收益或胜率。
"""
PROFILE_VERSION = "v0.9.36"

STRATEGY_PROFILES = {
    "conservative": {
        "key": "conservative",
        "label": "保守研究",
        "require_confirmation": True,
        "show_pending_setups": False,
        "show_early_setups": False,
        "visible_statuses": ["confirmed"],
        "description": "仅展示已确认的研究条件；未确认的候选不展示，等待日线收盘确认。",
    },
    "standard": {
        "key": "standard",
        "label": "标准研究",
        "require_confirmation": True,
        "show_pending_setups": True,
        "show_early_setups": False,
        "visible_statuses": ["near_trigger", "pending_confirmation", "confirmed"],
        "description": "展示观察区与待确认条件（回调/反弹/突破），仅已确认条件具备触发资格。",
    },
    "aggressive": {
        "key": "aggressive",
        "label": "激进研究",
        "require_confirmation": False,
        "show_pending_setups": True,
        "show_early_setups": True,
        "visible_statuses": ["waiting", "near_trigger", "pending_confirmation", "confirmed",
                             "expired", "invalidated"],
        "description": "提前展示可能形成机会的研究区间与假设，明确未确认，不改变数据与宏观限制。",
    },
}

DEFAULT_PROFILE = "standard"
PROFILE_ORDER = ["conservative", "standard", "aggressive"]
PROFILE_NOTE = ("研究模式只影响候选机会的展示阶段，不改变交易权限；"
                "所有条件与价格均为研究示例，未验证、不构成投资建议。")


def normalize_profile(name):
    """非法/缺失档案名回退到标准研究。"""
    s = str(name or "").strip().lower()
    if s in STRATEGY_PROFILES:
        return s
    for k, v in STRATEGY_PROFILES.items():
        if s and (s == str(v.get("label", "")).lower() or s in k):
            return k
    return DEFAULT_PROFILE


def get_profile(name=None):
    key = normalize_profile(name)
    p = dict(STRATEGY_PROFILES[key])
    p["visible_statuses"] = list(p.get("visible_statuses") or [])
    p["note"] = PROFILE_NOTE
    return p


def profile_list():
    return [get_profile(k) for k in PROFILE_ORDER]


def visible_statuses(name=None):
    return set(get_profile(name).get("visible_statuses") or [])


def visible_in_profiles(status):
    """某结构状态在哪些研究模式下可见。"""
    st = str(status or "")
    return [k for k in PROFILE_ORDER if st in set(STRATEGY_PROFILES[k]["visible_statuses"])]


def self_test_cases():
    cases = []
    def add(name, ok, expected, actual):
        cases.append({"name": name, "pass": bool(ok), "expected": expected, "actual": actual})
    add("三档研究模式齐全", all(k in STRATEGY_PROFILES for k in ("conservative", "standard", "aggressive")),
        "3 profiles", sorted(STRATEGY_PROFILES.keys()))
    add("研究模式字段完整",
        all(all(f in STRATEGY_PROFILES[k] for f in ("label", "require_confirmation",
                                                     "show_pending_setups", "visible_statuses"))
            for k in STRATEGY_PROFILES),
        "fields present", sorted(STRATEGY_PROFILES.keys()))
    add("非法模式回退标准研究", normalize_profile("unknown") == DEFAULT_PROFILE
        and normalize_profile(None) == DEFAULT_PROFILE, DEFAULT_PROFILE, normalize_profile("unknown"))
    add("激进模式可见状态多于保守模式",
        len(visible_statuses("aggressive")) > len(visible_statuses("conservative")),
        "aggressive>conservative",
        {"aggressive": sorted(visible_statuses("aggressive")),
         "conservative": sorted(visible_statuses("conservative"))})
    add("展示模式不改变交易权限字段",
        all("execution_permission" not in STRATEGY_PROFILES[k] for k in STRATEGY_PROFILES),
        "no execution_permission in profiles", True)
    return cases
