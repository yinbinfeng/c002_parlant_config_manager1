"""领域词表（domain_lexicon）配置加载。

硬编码治理：
- 跨行业污染词、行业白名单、场景探测器词表统一从 `system_config.yaml`
  的 `domain_lexicon` 段读取；配置缺失时回退到内置默认值。
- 主题锚词 / 主题兜底话术 / 行业探测规则亦收口于此；汽车专属词仅在
  检测到汽车域时覆盖通用模板。
内置默认值禁止写入具体客户名；品牌名仅作竞品匹配锚词，不写入通用话术。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple

_DOMAIN_LEXICON_CACHE: Dict[str, Any] | None = None

_DEFAULT_CONTAMINATION_TERMS: List[str] = [
    "挂号", "退号", "号源", "就诊", "就诊卡", "院区", "科室", "医生",
    "住客", "客房", "航班", "舱位", "退换货", "物流",
    "保险", "保单", "续保", "投保", "理赔", "退保", "挽留", "欠款",
    "insurance", "policy", "premium", "claim", "underwriting", "retention",
    "车型", "试驾", "购车", "首付", "月供", "提前结清", "违约金", "贷款", "授信",
]

_DEFAULT_INDUSTRY_ALLOW_RULES: List[Dict[str, List[str]]] = [
    {
        "detect": ["保险", "insurance", "承保", "保单", "理赔"],
        "allow": [
            "保险", "保单", "续保", "投保", "理赔", "退保", "挽留",
            "insurance", "policy", "premium", "claim", "underwriting", "retention",
            "coverage", "policyholder",
        ],
    },
    {
        "detect": ["汽车", "automotive", "贷款", "loan", "车型", "vehicle", "金融", "购车", "试驾"],
        "allow": ["车型", "试驾", "购车", "首付", "月供", "提前结清", "违约金",
                  "vehicle", "loan", "financing"],
    },
]

_DEFAULT_SCENARIO_DETECTORS: Dict[str, List[str]] = {
    "finance_settlement": ["贷款", "结清", "借据", "违约金", "消费金融", "提前还款",
                           "账户安全", "身份验证", "两要素", "financial_loan", "identity_verify"],
    "insurance_outbound": ["保险", "外呼", "投保", "理赔", "继保", "续保", "保険", "クーリング"],
}

# 域探测关键词（用于话术模板分层 / step4 行业推断）
_DEFAULT_DOMAIN_DETECT: Dict[str, List[str]] = {
    "automotive": ["汽车", "automotive", "车型", "vehicle", "试驾", "购车", "车主", "用车", "换车", "提车"],
    "insurance": ["保险", "insurance", "续保", "保单", "理赔", "退保", "承保"],
    "banking": ["银行", "开户", "账户", "转账", "bank", "kyc", "信用卡", "征信"],
    "finance": ["贷款", "loan", "金融", "finance", "提前结清", "违约金"],
    "medical": ["医疗", "问诊", "挂号", "处方", "医院", "doctor", "clinic"],
    "airline": ["机票", "航班", "改签", "退票", "值机", "flight", "airline"],
    "ecommerce": ["电商", "下单", "售后", "退货", "物流", "order", "refund"],
}

# 通用主题锚词（领域中性）
_BASE_THEME_ANCHORS: List[Tuple[str, Tuple[str, ...]]] = [
    ("wechat", ("企业微信", "企微", "微信", "官方账号")),
    ("fund_insufficient", ("优惠", "金融方案", "分期", "定金", "抵扣", "权益", "太贵", "资金", "预算")),
    ("silence", ("还在吗", "听得到", "沉默", "无回应", "唤醒")),
    ("location", ("区县", "地标", "门店", "所在城市", "哪个区", "行政区", "地址")),
    ("competitor", ("竞品", "对比", "优势", "友商", "其他品牌", "竞争对手")),
    ("greet", ("开场", "来电目的", "外呼", "来意", "接通", "首次应答", "首次建立", "问候", "自我介绍")),
    ("termination", ("别再打", "停止联系", "禁呼", "拉黑", "报警", "结束通话", "不再打扰", "尊重您的意愿", "不再联系", "终止联系", "礼貌结束", "祝您生活愉快", "祝您生活幸福", "感谢您的时间", "感谢您的接听")),
    ("privacy", ("定位", "个人信息", "授权", "隐私", "用途")),
    ("retention", ("挽留", "顾虑", "再看看", "考虑一下", "犹豫")),
]

# 域叠加锚词（仅扩充匹配面，不单独注入话术）
_DOMAIN_THEME_ANCHOR_OVERLAYS: Dict[str, List[Tuple[str, Tuple[str, ...]]]] = {
    "automotive": [
        ("fund_insufficient", ("首付", "月供")),
        ("already_bought_non_brand", ("换车", "已购车", "车主", "提车", "置购", "置换", "用车体验")),
        ("competitor", ("蔚来", "特斯拉", "小鹏", "比亚迪", "理想")),
    ],
}

# 通用主题兜底话术（领域中性）
_NEUTRAL_THEME_SCRIPTS: Dict[str, str] = {
    "competitor": "每款产品都有各自的特点，我更侧重为您介绍咱们产品的优势，其他方案您也可以多方对比参考。",
    "already_bought": "了解到您目前已有相关产品，想请教您后续是否有升级或增购的打算？我可以为您对齐适配方案与权益。",
    "fund": "理解您的预算顾虑，我先为您说明当前主推方案的优惠与费用要点，供您参考。",
    "fund_disclosure": "我先按合同条款为您逐项说明方案的费用构成与适用条件，您确认无误后我们再继续办理。",
    "greet_product_interest": "，想了解一下您目前是否有相关需求或感兴趣的产品",
}

# 汽车域覆盖话术（仅 is_domain(corpus,'automotive') 时启用）
_AUTOMOTIVE_THEME_SCRIPTS: Dict[str, str] = {
    "competitor": "每款车型都有各自的特点，我更侧重为您介绍咱们产品的优势，其他品牌您也可以多方对比参考。",
    "already_bought": "了解到您目前已有爱车，想请教您后续是否有换车或增购的打算？我可以为您介绍适配的车型与权益。",
    "fund": "理解您的预算顾虑，我先为您说明当前主推车型的优惠政策与金融方案要点，供您参考。",
    "fund_disclosure": "我先按合同条款为您逐项说明金融方案的首付、月供与费用构成，您确认无误后我们再继续办理。",
    "greet_product_interest": "，想了解一下您目前是否有购车计划或感兴趣的车型",
}

# step4 行业推断规则（label, detect_tokens）
_DEFAULT_INDUSTRY_INFER_RULES: List[Dict[str, Any]] = [
    {"label": "banking", "detect": ["银行", "开户", "账户", "现金卡", "在留卡", "转账", "bank", "account opening", "kyc"]},
    {"label": "insurance", "detect": ["保险", "续保", "保单", "理赔", "退保", "premium", "insurance"]},
    {"label": "medical", "detect": ["医疗", "问诊", "挂号", "处方", "医院", "doctor", "patient", "clinic"]},
    {"label": "airline", "detect": ["机票", "航班", "改签", "退票", "值机", "flight", "airline", "boarding"]},
    {"label": "ecommerce", "detect": ["电商", "下单", "售后", "退货", "物流", "order", "refund", "shopping"]},
    {"label": "banking", "detect": ["贷款", "信用卡", "征信", "loan", "credit"]},
    {"label": "debt_collection", "detect": ["催收", "欠款", "逾期", "还款", "collection", "overdue", "debt"]},
    {"label": "automotive", "detect": ["汽车", "车型", "试驾", "购车", "automotive", "vehicle"]},
]

# step2 DeepResearch 标签推导
_DEFAULT_RESEARCH_INDUSTRY_PATTERNS: List[Tuple[str, str]] = [
    (r"保险|insurance", "保险"),
    (r"银行|bank", "银行"),
    (r"医疗|hospital|health", "医疗"),
    (r"电商|e-commerce|shopping", "电商"),
    (r"教育|education|school", "教育"),
    (r"旅游|travel|hotel", "旅游"),
    (r"金融|finance|loan", "金融"),
    (r"物流|logistics|delivery", "物流"),
    (r"汽车|car|auto|vehicle", "汽车"),
]

_DEFAULT_RESEARCH_SCENARIO_PATTERNS: List[Tuple[str, str]] = [
    (r"外呼|outbound|电话营销", "外呼营销"),
    (r"客服|customer service|客户服务", "客服"),
    (r"投诉|complaint", "投诉处理"),
    (r"挽留|retention|挽回", "挽留"),
    (r"续保|renewal", "续保"),
    (r"理赔|claim", "理赔"),
    (r"预约|appointment|booking", "预约"),
    (r"咨询|consultation|inquiry", "咨询"),
    (r"贷款|loan", "贷款"),
    (r"试驾|test drive", "试驾"),
]

_DEFAULT_CANNED_MINE_KEYWORDS: List[str] = [
    "合规", "隐私", "个人信息", "投诉", "退订", "拒绝", "外呼", "营销", "保险", "理赔", "金融", "披露",
]


def _load_domain_lexicon() -> Dict[str, Any]:
    global _DOMAIN_LEXICON_CACHE
    if _DOMAIN_LEXICON_CACHE is not None:
        return _DOMAIN_LEXICON_CACHE
    block: Dict[str, Any] = {}
    try:
        from .config_loader import get_config_loader

        cfg = get_config_loader().load_system_config() or {}
        raw = cfg.get("domain_lexicon")
        if isinstance(raw, dict):
            block = raw
    except Exception:
        block = {}
    _DOMAIN_LEXICON_CACHE = block
    return block


def _str_list(value: Any, default: List[str]) -> List[str]:
    if isinstance(value, list):
        items = [str(x).strip() for x in value if str(x or "").strip()]
        if items:
            return items
    return list(default)


def contamination_terms() -> List[str]:
    return _str_list(_load_domain_lexicon().get("contamination_terms"), _DEFAULT_CONTAMINATION_TERMS)


def industry_allow_rules() -> List[Tuple[List[str], List[str]]]:
    """返回 [(detect_tokens, allow_tokens)] 列表。"""
    raw = _load_domain_lexicon().get("industry_allow_rules")
    rules_src = raw if isinstance(raw, list) and raw else _DEFAULT_INDUSTRY_ALLOW_RULES
    rules: List[Tuple[List[str], List[str]]] = []
    for item in rules_src:
        if not isinstance(item, dict):
            continue
        detect = _str_list(item.get("detect"), [])
        allow = _str_list(item.get("allow"), [])
        if detect and allow:
            rules.append((detect, allow))
    if not rules:
        rules = [(r["detect"], r["allow"]) for r in _DEFAULT_INDUSTRY_ALLOW_RULES]
    return rules


def scenario_detector_tokens(name: str) -> List[str]:
    raw = _load_domain_lexicon().get("scenario_detectors")
    block = raw.get(name) if isinstance(raw, dict) else None
    return _str_list(block, _DEFAULT_SCENARIO_DETECTORS.get(name, []))


def allowed_terms_for_corpus(corpus: str) -> List[str]:
    """按行业 detect→allow 规则，返回该业务语料允许保留的污染词表词汇。"""
    text = str(corpus or "")
    low = text.lower()
    allowed: List[str] = []
    for detect, allow in industry_allow_rules():
        if any((d in text) or (d.lower() in low) for d in detect):
            allowed.extend(allow)
    seen = set()
    out: List[str] = []
    for term in allowed:
        if term not in seen:
            seen.add(term)
            out.append(term)
    return out


def domain_detect_tokens(domain_key: str) -> List[str]:
    raw = _load_domain_lexicon().get("domain_detect")
    block = raw.get(domain_key) if isinstance(raw, dict) else None
    return _str_list(block, _DEFAULT_DOMAIN_DETECT.get(domain_key, []))


def detect_domains(corpus: str) -> List[str]:
    """从语料探测命中的业务域键（如 automotive / insurance）。"""
    text = str(corpus or "")
    low = text.lower()
    keys = list(_DEFAULT_DOMAIN_DETECT.keys())
    raw = _load_domain_lexicon().get("domain_detect")
    if isinstance(raw, dict) and raw:
        keys = list(dict.fromkeys(list(raw.keys()) + keys))
    hit: List[str] = []
    for key in keys:
        tokens = domain_detect_tokens(key)
        if any((t in text) or (t.lower() in low) for t in tokens):
            hit.append(key)
    return hit


def is_domain(corpus: str, domain_key: str) -> bool:
    return domain_key in detect_domains(corpus)


def _merge_theme_anchors(
    base: Sequence[Tuple[str, Tuple[str, ...]]],
    overlays: Sequence[Tuple[str, Tuple[str, ...]]],
) -> Tuple[Tuple[str, Tuple[str, ...]], ...]:
    bucket: Dict[str, List[str]] = {}
    order: List[str] = []
    for key, anchors in list(base) + list(overlays):
        if key not in bucket:
            bucket[key] = []
            order.append(key)
        for a in anchors:
            if a not in bucket[key]:
                bucket[key].append(a)
    return tuple((k, tuple(bucket[k])) for k in order)


def theme_anchors(*, include_domain_overlays: bool = True) -> Tuple[Tuple[str, Tuple[str, ...]], ...]:
    """主题锚词表：通用层 + 配置增量 +（可选）各域叠加层。"""
    base: List[Tuple[str, Tuple[str, ...]]] = list(_BASE_THEME_ANCHORS)
    # 配置增量（system_config.domain_lexicon.theme_anchors）——业务扩展写配置，不改代码
    raw_base = _load_domain_lexicon().get("theme_anchors")
    if isinstance(raw_base, list):
        for item in raw_base:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            anchors = _str_list(item.get("anchors"), [])
            if key and anchors:
                base.append((key, tuple(anchors)))
    overlays: List[Tuple[str, Tuple[str, ...]]] = []
    if include_domain_overlays:
        for items in _DOMAIN_THEME_ANCHOR_OVERLAYS.values():
            overlays.extend(items)
        raw = _load_domain_lexicon().get("theme_anchor_overlays")
        if isinstance(raw, dict):
            for items in raw.values():
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    key = str(item.get("key") or "").strip()
                    anchors = _str_list(item.get("anchors"), [])
                    if key and anchors:
                        overlays.append((key, tuple(anchors)))
    return _merge_theme_anchors(base, overlays)


def theme_script(script_key: str, corpus: str = "") -> str:
    """按域返回主题兜底话术：汽车域覆盖，否则通用中性模板。"""
    key = str(script_key or "").strip()
    if is_domain(corpus, "automotive"):
        auto = _AUTOMOTIVE_THEME_SCRIPTS.get(key)
        if auto:
            return auto
        raw_auto = (_load_domain_lexicon().get("theme_scripts_automotive") or {})
        if isinstance(raw_auto, dict) and raw_auto.get(key):
            return str(raw_auto[key])
    raw = (_load_domain_lexicon().get("theme_scripts_neutral") or {})
    if isinstance(raw, dict) and raw.get(key):
        return str(raw[key])
    return _NEUTRAL_THEME_SCRIPTS.get(key, "")


def industry_infer_rules() -> List[Tuple[str, List[str]]]:
    """step4 行业推断：[(label, detect_tokens), ...]。"""
    raw = _load_domain_lexicon().get("industry_infer_rules")
    src = raw if isinstance(raw, list) and raw else _DEFAULT_INDUSTRY_INFER_RULES
    out: List[Tuple[str, List[str]]] = []
    for item in src:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        detect = _str_list(item.get("detect"), [])
        if label and detect:
            out.append((label, detect))
    return out or [(r["label"], r["detect"]) for r in _DEFAULT_INDUSTRY_INFER_RULES]


def research_industry_patterns() -> List[Tuple[str, str]]:
    raw = _load_domain_lexicon().get("research_industry_patterns")
    if isinstance(raw, list) and raw:
        out: List[Tuple[str, str]] = []
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((str(item[0]), str(item[1])))
            elif isinstance(item, dict) and item.get("pattern") and item.get("label"):
                out.append((str(item["pattern"]), str(item["label"])))
        if out:
            return out
    return list(_DEFAULT_RESEARCH_INDUSTRY_PATTERNS)


def research_scenario_patterns() -> List[Tuple[str, str]]:
    raw = _load_domain_lexicon().get("research_scenario_patterns")
    if isinstance(raw, list) and raw:
        out: List[Tuple[str, str]] = []
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((str(item[0]), str(item[1])))
            elif isinstance(item, dict) and item.get("pattern") and item.get("label"):
                out.append((str(item["pattern"]), str(item["label"])))
        if out:
            return out
    return list(_DEFAULT_RESEARCH_SCENARIO_PATTERNS)


def canned_mine_keywords() -> List[str]:
    return _str_list(_load_domain_lexicon().get("canned_mine_keywords"), _DEFAULT_CANNED_MINE_KEYWORDS)


def _sanitize_cross_domain_text(value: Any, *, approved_corpus: str) -> Tuple[str, List[str]]:
    text = str(value or "")
    approved = set(allowed_terms_for_corpus(approved_corpus))
    blocked = [term for term in contamination_terms() if term and term not in approved]
    if not blocked or not text:
        return text, []
    parts = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", text)
    kept: List[str] = []
    removed: List[str] = []
    for part in parts:
        if any(term in part for term in blocked):
            removed.append(part.strip())
        else:
            kept.append(part)
    return "".join(kept).strip(), removed


def sanitize_generated_items_cross_domain(
    items: List[Dict[str, Any]],
    *,
    approved_corpus: str,
    text_fields: Tuple[str, ...],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Remove clauses containing unapproved configured domain vocabulary."""

    output: List[Dict[str, Any]] = []
    audit: List[str] = []
    for index, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        row = dict(item)
        for field in text_fields:
            cleaned, removed = _sanitize_cross_domain_text(
                row.get(field), approved_corpus=approved_corpus
            )
            if removed:
                row[field] = cleaned
                audit.extend(f"item[{index}].{field}: removed `{part}`" for part in removed)
        output.append(row)
    return output, audit


def sanitize_main_sop_cross_domain(
    journey: Dict[str, Any], *, approved_corpus: str
) -> Tuple[Dict[str, Any], List[str]]:
    """Sanitize narrative fields while preserving IDs and graph topology."""

    output = dict(journey or {})
    key = "main_sop_nodes" if isinstance(output.get("main_sop_nodes"), list) else "sop_states"
    nodes = []
    audit: List[str] = []
    for index, item in enumerate(output.get(key) or []):
        if not isinstance(item, dict):
            continue
        node = dict(item)
        for field in ("node_name", "instruction", "node_key_info", "description"):
            if field not in node:
                continue
            cleaned, removed = _sanitize_cross_domain_text(
                node.get(field), approved_corpus=approved_corpus
            )
            if removed:
                node[field] = cleaned
                audit.extend(f"node[{index}].{field}: removed `{part}`" for part in removed)
        nodes.append(node)
    output[key] = nodes
    return output, audit
