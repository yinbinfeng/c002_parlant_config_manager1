#!/usr/bin/env python3
"""
step_extract_canned_obs.py
文件格式: Python 源码

Step 6.5: Canned Response 和 Observation 提取步骤
- 从 Step3 全局 guidelines 和 Step5 局部 guidelines 中提取 canned response 和 observation
- 生成独立的 parlant 格式文件
- 更新原 guideline JSON 中的引用映射

执行顺序：在 Step6（边缘场景）之后、Step7（配置组装）之前执行
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import json
import traceback

from json_repair import repair_json

from ..utils.domain_lexicon import is_domain, scenario_detector_tokens, theme_script
from ..utils.logger import logger
from ..utils.parlant_element_policy import generate_sop_observations_enabled, generate_agent_observations_enabled


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def _load_json_file(path: Path) -> Tuple[Optional[dict], Optional[str]]:
    """加载JSON文件"""
    try:
        raw = path.read_text(encoding="utf-8")
        return repair_json(raw, return_objects=True), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _save_json_file(path: Path, data: dict) -> None:
    """保存JSON文件"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_existing_canned_lookup(step3_dir: Path) -> Dict[str, dict]:
    """从 Step3 现有 canned 文件构建 id->payload 索引。"""
    lookup: Dict[str, dict] = {}
    step3_canned_file = step3_dir / "agent_canned_responses.json"
    if not step3_canned_file.exists():
        return lookup
    data, err = _load_json_file(step3_canned_file)
    if err or not isinstance(data, dict):
        return lookup
    for item in _ensure_list(data.get("agent_canned_responses", [])):
        if not isinstance(item, dict):
            continue
        cr_id = str(item.get("canned_response_id", "")).strip()
        if not cr_id:
            continue
        lookup[cr_id] = item
    return lookup


_GENERIC_GREET_SCRIPT = "您好，这里是客服中心，请问您今天主要想咨询哪一项内容？"


def _derive_canned_semantic_key(canned_response_id: str) -> str:
    """提取 canned_response_id 的语义键，用于跨 agent 前缀对齐。

    使用 ``_cr_`` 之后的语义部分（如 ``fs_cr_greet_001`` 与 ``global_cr_greet_001``
    都归一到 ``greet_001``），从而让仅命名空间前缀不同、语义相同的话术互相复用。
    纯数字后缀（如 ``*_cr_001``）无语义区分度，退回完整 id 以避免跨 guideline 误复用。
    """
    cr_id = str(canned_response_id or "").strip().lower()
    if not cr_id:
        return ""
    marker = "_cr_"
    idx = cr_id.find(marker)
    if idx >= 0:
        suffix = cr_id[idx + len(marker):].strip("_")
        if suffix and not suffix.replace("_", "").isdigit():
            return suffix
        prefix = cr_id[:idx].strip("_")
        if prefix:
            return prefix
        return cr_id
    parts = [p for p in cr_id.split("_") if p]
    if len(parts) >= 2:
        return "_".join(parts[-2:])
    return cr_id


def _derive_canned_content_from_guideline(guideline: dict) -> str:
    """当缺少预置话术内容时，从 guideline 动作字段生成兜底文案。"""
    if not isinstance(guideline, dict):
        return ""
    action = str(guideline.get("action", "") or "").strip()
    if action:
        return action
    condition = str(guideline.get("condition", "") or "").strip()
    if condition:
        return f"当前触发条件：{condition}。请按规范执行对应服务动作。"
    return ""


def _looks_like_customer_facing_script(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    conversational_markers = [
        "您好",
        "你好",
        "请问",
        "抱歉",
        "感谢",
        "我来",
        "我先",
        "请您",
        "请稍候",
        "为您",
        "您可以",
        "理解您的需求",
    ]
    if any(m in s for m in conversational_markers):
        return True
    if "您" in s and any(k in s for k in ("可以", "请", "我们", "协助", "处理")):
        return True
    s_low = s.lower()
    english_markers = (
        "thank you",
        "thanks for",
        "please",
        "may i",
        "could you",
        "would you",
        "hello",
        "hi,",
        "this is",
        "calling from",
        "before we continue",
        "appreciate your",
    )
    if any(m in s_low for m in english_markers):
        return True
    if re.search(r"\b(you|your|we|our)\b", s_low) and len(s) >= 24:
        return True
    return False


_INTERNAL_STRATEGY_PREFIXES = ("以", "优先", "主动", "使用", "引导", "不得", "必须", "确保", "依据", "通过", "避免直接")


def _looks_like_internal_strategy_text(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    if _looks_like_customer_facing_script(s) and "您" in s and not any(s.startswith(p) for p in _INTERNAL_STRATEGY_PREFIXES):
        return False
    if any(s.startswith(p) for p in _INTERNAL_STRATEGY_PREFIXES):
        return True
    if any(k in s for k in ("策略", "引导客户", "区分其", "避免直接", "通过选择式")):
        return True
    if any(
        marker in s
        for marker in (
            "取外呼任务中的",
            "即视为确认成功",
            "即成功",
            "开场白必须原样",
            "必须原样播报",
            "节点绑定的固定话术",
            "确认商家身份,播报开场白",
            "确认商家身份，播报开场白",
            "确认商家身份；播报开场白",
        )
    ):
        return True
    return False


def _derive_greet_customer_script(guideline: dict) -> str:
    """Turn greet guideline action into a customer-facing opening script."""
    action = str((guideline or {}).get("action") or "").strip()
    condition = str((guideline or {}).get("condition") or "").strip()
    gid = str((guideline or {}).get("guideline_id") or "").lower()
    merged = f"{action} {condition} {gid}"

    if (
        action
        and _looks_like_customer_facing_script(action)
        and "您" in action
        and len(action) >= 18
        and not _looks_like_internal_strategy_text(action)
        and not _contains_internal_process_terms(action)
    ):
        # 「指令：话术」复合形态时只取话术尾部，避免内部指令外泄
        m = re.match(r"^[^，。！？]{2,14}[：:]\s*[‘’'\"「」]?(.+?)[‘’'\"「」]?$", action)
        tail = str(m.group(1) or "").strip() if m else ""
        if tail and "您" in tail and len(tail) >= 8:
            return tail
        if "：" not in action and ":" not in action:
            return action

    opener = "您好"
    if any(k in merged for k in ("外呼", "来电", "致电", "接听")):
        opener = "您好，感谢您接听我们的来电"

    segments: List[str] = [opener]
    product_keys = ("感兴趣", "需求")
    if is_domain(merged, "automotive"):
        product_keys = ("购车", "车型", "试驾", "用车", "感兴趣", "需求")
    if any(k in merged for k in product_keys):
        segments.append(theme_script("greet_product_interest", merged))
    elif any(k in merged for k in ("活动", "促销", "优惠")):
        segments.append("，今天联系您是想向您介绍一下近期的优惠活动")
    elif any(k in merged for k in ("咨询", "诉求", "帮助")):
        segments.append("，请问今天主要想咨询哪方面")

    if any(k in merged for k in ("城市", "所在城市", "地区", "区县")):
        segments.append("，也方便确认一下您所在的城市")
    elif any(k in merged for k in ("目的", "来电目的", "说明来意", "自我介绍")):
        segments.append("，向您简要说明一下本次联系的目的")

    script = "".join(segments)
    if len(script) < 22:
        script = f"{opener}，请问现在方便聊几句吗？"
    elif not script.endswith(("？", "?", "。")):
        script += "，请问现在方便聊几句吗？"
    return script


def _contains_internal_process_terms(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    internal_terms = (
        "暂停推进",
        "主动提醒",
        "重新确认优先级",
        "暂停办理流程",
        "自动查询",
        "系统查询",
        "系统判定",
        "触发",
        "幂等",
        "重试机制",
        "操作快照",
        "比对操作",
        "重复扣费",
        "重复预约",
        "触发风控",
        "命中策略",
        "回填字段",
        "写入状态",
        "更新变量",
        "同步上下文",
        "调用工具",
        "调用检索器",
        "guideline",
        "observation",
        "retriever",
        "tool",
        "处理节点",
        "执行步骤",
    )
    return any(term in s for term in internal_terms)


def _guideline_context_blob(guideline: dict) -> str:
    if not isinstance(guideline, dict):
        return ""
    parts = [
        guideline.get("action"),
        guideline.get("condition"),
        guideline.get("description"),
        guideline.get("guideline_id"),
    ]
    return " ".join(str(p or "").strip() for p in parts if str(p or "").strip())


def _is_finance_settlement_context(text: str) -> bool:
    low = str(text or "").lower()
    return any(k in text or k.lower() in low for k in scenario_detector_tokens("finance_settlement"))


def _looks_like_cross_domain_finance_template(text: str) -> bool:
    s = str(text or "").strip()
    return bool(s) and ("账户安全" in s and "身份核验" in s)


def _is_insurance_outbound_context(text: str) -> bool:
    low = str(text or "").lower()
    return any(k in text or k.lower() in low for k in scenario_detector_tokens("insurance_outbound"))


def _extract_quoted_customer_script(guideline: dict) -> str:
    """从 guideline.description 提取引号/书名号内的可直接播报话术。

    排除「命中样例/非命中/示例」语境——那些是客户话语样例而非客服话术。
    """
    desc = str((guideline or {}).get("description") or "").strip()
    if not desc:
        return ""
    if any(k in desc for k in ("命中样例", "非命中", "样例", "示例", "命中例")):
        return ""
    patterns = (
        r"「([^」]{8,200})」",
        r"『([^』]{8,200})』",
        r"[\"“]([^\"”]{8,200})[\"”]",
    )
    for pat in patterns:
        m = re.search(pat, desc)
        if m:
            candidate = str(m.group(1) or "").strip()
            if not candidate or _looks_like_internal_strategy_text(candidate):
                continue
            # 第一人称客户陈述（无「您」且以「我/咱」开头）不是客服话术
            if "您" not in candidate and re.match(r"^(我|咱|俺|本人)", candidate):
                continue
            return candidate
    return ""


def _looks_like_action_echo(content: str, action: str) -> bool:
    s = str(content or "").strip()
    act = str(action or "").strip()
    if not s:
        return False
    if s.startswith("好的，我来为您处理"):
        return True
    if act and (s == act or s.endswith(act) or act in s and len(s) <= len(act) + 12):
        return True
    return False


def _rewrite_instruction_to_script(guideline: dict, content: str) -> str:
    """将内部执行指令改写为面向客户的固定话术。"""
    s = str(content or "").strip()
    action = str((guideline or {}).get("action", "") or "").strip()
    condition = str((guideline or {}).get("condition", "") or "").strip()
    merged = _guideline_context_blob(guideline)

    quoted = _extract_quoted_customer_script(guideline)
    if quoted:
        return quoted

    from ..utils.canned_guideline_binding import (
        _THEME_ANCHORS,
        _canned_anchor_hits,
        _guideline_theme_key,
        _is_generic_opening,
        _looks_like_customer_utterance_echo,
    )

    if s and _looks_like_customer_utterance_echo(s, guideline):
        s = ""
    if s:
        # 保留分支对齐门：主题已知时要求锚词或主题词命中；泛开场只允许 greet 语境。
        _theme = _guideline_theme_key(guideline, "")
        if _theme:
            _low = s.lower()
            _anchor_ok = any(
                a.lower() in _low
                for key, anchors in _THEME_ANCHORS
                if key == _theme
                for a in anchors
            )
            if not _anchor_ok and _canned_anchor_hits(s, guideline) < 2:
                s = ""
            elif _is_generic_opening(s) and _theme != "greet":
                s = ""
        elif _is_generic_opening(s):
            s = ""
        elif _canned_anchor_hits(s, guideline) < 2:
            # 主题未知的 guideline 同样要求主题词重合，避免无关种子内容透传。
            s = ""
    if (
        _looks_like_customer_facing_script(s)
        and not _contains_internal_process_terms(s)
        and not _looks_like_internal_strategy_text(s)
        and not _looks_like_action_echo(s, action)
        and not (_looks_like_cross_domain_finance_template(s) and _is_insurance_outbound_context(merged))
    ):
        return s
    if not s or _looks_like_action_echo(s, action):
        s = action or condition

    if any(k in merged for k in ("冲突", "矛盾", "优先级", "重新确认")):
        return "我发现您提供的信息有些不一致。为了避免误操作，请您再确认一下以哪一项为准。"
    if any(k in merged for k in ("幂等", "重试", "操作快照", "重复扣费", "重复预约", "接口延迟")):
        return "我先为您核查当前处理状态，再确认是否可以继续办理，请稍候。"
    if any(k in merged for k in ("手机号", "手机号码", "联系电话", "联系方式", "号码")) and any(
        k in merged for k in ("索要", "获取", "收集", "提供", "记录", "留下")
    ):
        return "麻烦您提供一下负责人的联系电话，我记录后方便后续联系。"
    if any(k in merged for k in ("转人工", "人工客服", "升级处理", "转接", "投诉", "上级")):
        if any(k in merged for k in ("禁止", "不得", "不允许", "严禁", "无需", "无须")):
            return "我这边先按当前流程继续为您处理，不做额外转接。"
        return "理解您的需求，我这边为您转接相关负责人继续处理，请稍候。"
    if any(k in merged for k in ("录音", "録音", "录音告知", "录音提示")):
        return "本次通话将录音用于服务质量提升，请问可以继续吗？"
    if any(k in merged for k in ("隐私", "敏感信息", "身份证", "银行卡", "个人信息", "信息用途", "征得同意")):
        return "为保护您的隐私，请不要在通话中透露身份证号、银行卡号等敏感信息，我们办理业务不需要这些内容。"
    if any(k in merged for k in ("停止联系", "别再打", "不要再打", "拉黑", "禁呼", "不再联系", "终止联系", "停止拨打")):
        return "好的，我们尊重您的意愿，今后不再打扰您，祝您生活愉快。"
    if any(k in merged for k in ("竞品", "对比", "贬低", "中立铺垫", "友商", "竞对", "竞争对手", "其他品牌", "competitor", "disparagement")):
        return theme_script("competitor", merged)
    if any(k in merged for k in ("企业微信", "企微", "微信", "官方账号", "wechat")):
        return "后续服务由企业微信专员为您对接，方便的话我引导您添加我们的企业微信，您看可以吗？"
    if any(k in merged for k in ("沉默", "无回应", "唤醒", "还在吗", "听得到")):
        return "您好，您还在吗？能听到我说话吗？"
    if any(k in merged for k in ("换车", "已购车", "车主", "提车", "置换", "用车体验", "已有产品", "升级")):
        return theme_script("already_bought", merged)
    if any(k in merged for k in ("太贵", "资金", "预算", "金融方案", "优惠", "分期", "首付", "月供", "finance")):
        if any(k in merged for k in ("披露", "条款", "合同", "disclosure", "clause", "告知", "说明")):
            return theme_script("fund_disclosure", merged)
        return theme_script("fund", merged)
    if any(k in merged for k in ("合规", "监管", "披露", "法定", "风险提示", "合同依据", "合同条款", "disclosure", "contractual", "compliance")):
        return "为确保您的权益，我先向您完整说明相关合规与风险提示信息，您确认后我们再继续办理。"
    if any(k in merged for k in ("区县", "地标", "门店", "所在城市", "行政区")):
        return "为了给您推荐最近的门店，方便告知您所在的区县或附近地标吗？"
    if any(k in merged for k in ("坐席身份", "工号", "你是谁", "公司叫什么", "所属品牌", "agent_identity")):
        return "您好，我是品牌官方客服顾问，工号可随时为您核实，本次由我为您服务，请您放心。"
    if any(k in merged for k in ("核验", "验证", "本人确认", "开场", "来电目的", "外呼")):
        derived = _derive_greet_customer_script(guideline)
        if derived:
            return derived
        return "为了确认是您本人，我先为您完成身份核验，请您配合提供必要信息。"
    if any(k in merged for k in ("金额", "费用", "价格", "成本", "计算", "核算", "收益", "回报率")):
        return "我来为您核对相关金额或费用明细，并说明计算依据，请稍候。"
    if any(k in merged for k in ("办理路径", "线上", "线下", "材料清单", "办理指引")):
        return "我来为您说明办理路径与所需材料，请按指引操作。"
    if any(k in merged for k in ("结束", "收尾", "挂机", "不打扰", "再见", "通话结束")):
        return "好的，那我就不继续打扰您了，感谢您的接听，再见。"
    if any(k in merged for k in ("安抚", "歉意", "情绪", "不满", "抱怨", "顾虑", "犹豫", "挽留")):
        return "非常理解您的顾虑，我先不推进办理，我们按您方便的节奏来。"
    if any(k in merged for k in ("问候", "首次", "打招呼", "自我介绍", "来电目的", "外呼")):
        return _derive_greet_customer_script(guideline)
    if any(k in merged for k in ("澄清需求", "澄清意图", "澄清客户", "优先澄清", "确认需求", "确认意图")):
        return "为了更准确地协助您，我先确认一下您的具体诉求，请问您当前最想优先处理哪一项？"
    if any(k in merged for k in ("资料", "送付", "发送", "文档")):
        return "我可以先把详细资料发给您，您看方便通过短信还是邮件接收？"
    if any(k in merged for k in ("时间不方便", "不方便继续", "改天", "下次再聊", "稍后联系")):
        return "好的，那我先不继续占用您的时间，等您方便时再联系即可。"
    if any(k in merged for k in ("预约", "跟进", "改日", "二次", "回访")):
        return "那我帮您预约一个方便的时间再联系，请您告诉我合适的时段。"
    if any(k in merged for k in ("结束", "收尾", "确认", "归档")):
        return "感谢您的接听，我把今天确认的要点再跟您复述一下，祝您生活愉快。"

    return "我先按规范为您说明下一步安排，请您听我简单介绍几句。"


def _marker_has_token(marker: str, token: str) -> bool:
    """匹配 ID/文本 token；短英文词用词边界，避免 guide 命中 guideline。"""
    tok = str(token or "").strip().lower()
    if not tok:
        return False
    if tok.startswith("_") and tok.endswith("_"):
        return tok in marker
    if re.fullmatch(r"[a-z]+", tok):
        return bool(re.search(rf"(?<![a-z]){re.escape(tok)}(?![a-z])", marker))
    return tok in marker


def _infer_script_type_from_ids(guideline: dict, canned_response_id: str) -> str:
    gid = str((guideline or {}).get("guideline_id", "") or "").lower()
    cid = str(canned_response_id or "").lower()
    marker = f"{gid} {cid}"
    mapping = [
        ("greet", ("_greet_", "greet", "welcome", "问候")),
        ("verify", ("_verify_", "identity", "kyc", "核验", "身份")),
        ("compliance", ("_compliance_", "compliance", "regulatory", "监管", "合规", "披露", "风险提示")),
        ("clarify", ("_clarify_", "clarify", "intent", "澄清", "意图", "需求确认")),
        ("policy", ("_policy_", "policy", "disclose", "条款", "政策", "规则", "限制")),
        ("status", ("_status_", "status", "state", "核查", "状态", "受理", "进度")),
        ("amount", ("_amount_", "calc", "quote", "金额", "费用", "价格", "成本")),
        ("procedure", ("_procedure_", "guide", "path", "流程", "办理", "材料")),
        ("soothe", ("_soothe_", "angry", "complaint", "安抚", "情绪")),
        ("transfer", ("_transfer_", "human", "escalate", "转人工", "升级")),
        ("retain", ("_retain_", "retain", "retention", "挽留", "留资", "促销")),
        ("location", ("_location_", "location", "address", "city", "城市", "地址", "区县")),
    ]
    for kind, tokens in mapping:
        if any(_marker_has_token(marker, t) for t in tokens):
            return kind
    return ""


def _script_by_type(script_type: str) -> str:
    """按 canned/guideline id 语义类型返回通用客户话术，避免跨 guideline 误复用。"""
    scripts = {
        "greet": _GENERIC_GREET_SCRIPT,
        "policy": "我先为您说明当前业务规则、适用条件和限制事项，请您确认。",
        "amount": "我来为您核对相关金额或费用明细，请稍候。",
        "status": "我先为您核查当前处理状态，再确认是否可以继续办理，请稍候。",
        "retain": "理解您的顾虑，我先为您补充说明相关要点，方便您再作考虑。",
        "location": "为了给您更准确的推荐，请问您目前所在的城市或区县是哪里？",
        "verify": "为了确认是您本人，我先为您完成身份核验，请您配合提供必要信息。",
        "compliance": "为确保您的权益，我先向您完整说明相关合规与风险提示信息，您确认后我们再继续办理。",
        "clarify": "为了更准确地协助您，我先确认一下您的具体诉求，请问您当前最想优先处理哪一项？",
        "transfer": "理解您的需求，我这边为您转接相关负责人继续处理，请稍候。",
        "procedure": "我来为您说明办理路径与所需材料，请按指引操作。",
        "soothe": "非常理解您的顾虑，我先不推进办理，我们按您方便的节奏来。",
    }
    return scripts.get(script_type, "")


def _normalize_canned_content(guideline: dict, content: str, canned_response_id: str = "") -> str:
    s = str(content or "").strip()
    ctx = _guideline_context_blob(guideline)
    if _looks_like_cross_domain_finance_template(s) and _is_insurance_outbound_context(ctx):
        s = ""
    script_type = _infer_script_type_from_ids(guideline, canned_response_id)
    # 通用问候模板被误绑到非 greet guideline 时，强制按当前 guideline 重新生成。
    if s == _GENERIC_GREET_SCRIPT and script_type != "greet":
        s = ""
    if not s:
        s = _derive_canned_content_from_guideline(guideline)

    if script_type == "greet":
        if not s or s == _GENERIC_GREET_SCRIPT or _looks_like_internal_strategy_text(s):
            derived = _derive_greet_customer_script(guideline)
            if derived:
                return derived
        if _looks_like_customer_facing_script(s) and not _looks_like_internal_strategy_text(s):
            return s

    by_type = _script_by_type(script_type)
    if by_type and script_type != "greet" and (
        (not _looks_like_customer_facing_script(s))
        or _contains_internal_process_terms(s)
        or _looks_like_internal_strategy_text(s)
    ):
        from ..utils.canned_guideline_binding import _canned_matches_guideline

        if _canned_matches_guideline(by_type, guideline, canned_response_id):
            return by_type
    return _rewrite_instruction_to_script(guideline, s)


def build_canned_candidate_pool(
    guidelines: List[dict],
    *,
    id_prefix: str = "biz_llm_cr",
) -> List[dict]:
    """为 selective binding 构建未绑定候选池（不落盘到最终包，绑定后由 prune 裁剪）。"""
    pool: List[dict] = []
    seen: Set[str] = set()
    seq = 0
    for g in guidelines or []:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id") or "").strip()
        if not gid:
            continue
        seq += 1
        cid = f"{id_prefix}_{seq:03d}"
        while cid in seen:
            seq += 1
            cid = f"{id_prefix}_{seq:03d}"
        seen.add(cid)
        action = str(g.get("action") or "").strip()
        pool.append(
            {
                "canned_response_id": cid,
                "content": _normalize_canned_content(g, action, cid),
                "bind_guideline_ids": [],
            }
        )
    return pool


def prune_unbound_canned_responses(
    guidelines: List[dict],
    canned: List[dict],
) -> List[dict]:
    """仅保留仍被 guideline 绑定的 canned，避免为生成而生成落盘。"""
    bound_ids: Set[str] = set()
    for g in guidelines or []:
        if not isinstance(g, dict):
            continue
        for cid in _ensure_list(g.get("bind_canned_response_ids")):
            token = str(cid or "").strip()
            if token:
                bound_ids.add(token)
    kept: List[dict] = []
    for cr in canned or []:
        if not isinstance(cr, dict):
            continue
        cid = str(cr.get("canned_response_id") or "").strip()
        if cid and cid in bound_ids:
            kept.append(cr)
    return kept


def refresh_canned_contents_from_guidelines(
    guidelines: List[dict],
    canned: List[dict],
) -> List[dict]:
    """按绑定的 guideline 重新规范化 canned content，去除 action 复述与跨行业模板。"""
    gl_by_id = {
        str(g.get("guideline_id") or "").strip(): g
        for g in guidelines
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }
    refreshed: List[dict] = []
    for cr in canned:
        if not isinstance(cr, dict):
            continue
        item = dict(cr)
        cid = str(item.get("canned_response_id") or "").strip()
        gid = ""
        for bound in _ensure_list(item.get("bind_guideline_ids")):
            bound = str(bound).strip()
            if bound in gl_by_id:
                gid = bound
                break
        if not gid:
            for g in guidelines:
                if not isinstance(g, dict):
                    continue
                binds = [str(x).strip() for x in _ensure_list(g.get("bind_canned_response_ids"))]
                if cid and cid in binds:
                    gid = str(g.get("guideline_id") or "").strip()
                    break
        gl = gl_by_id.get(gid) or {}
        # fixed_scripts 保真对：不做规则规范化覆盖
        if isinstance(item.get("fixed_script_source"), dict):
            refreshed.append(item)
            continue
        item["content"] = _normalize_canned_content(gl, str(item.get("content") or ""), cid)
        refreshed.append(item)
    return refreshed


def _merge_bind_guideline_ids_from_guidelines(
    canned_responses: List[dict], guidelines_list: List[dict]
) -> None:
    """根据 guidelines 的 bind_canned_response_ids 补全/合并 canned 上的 bind_guideline_ids。

    先拷贝自 sop/agent_canned_responses 的条目若未带 bind_guideline_ids，会因
    「canned 已存在」而跳过 guideline 分支的补充逻辑；此处统一按反向引用回填。
    """
    cr_to_gids: Dict[str, List[str]] = {}
    for gl in guidelines_list:
        if not isinstance(gl, dict):
            continue
        gid = str(gl.get("guideline_id", "") or "").strip()
        if not gid:
            continue
        for cr_id in _ensure_list(gl.get("bind_canned_response_ids", [])):
            key = str(cr_id).strip()
            if not key:
                continue
            bucket = cr_to_gids.setdefault(key, [])
            if gid not in bucket:
                bucket.append(gid)
    for cr in canned_responses:
        if not isinstance(cr, dict):
            continue
        cr_id = str(cr.get("canned_response_id", "") or "").strip()
        if not cr_id:
            continue
        from_gl = cr_to_gids.get(cr_id, [])
        existing = [
            str(x).strip()
            for x in _ensure_list(cr.get("bind_guideline_ids"))
            if str(x).strip()
        ]
        merged: List[str] = []
        seen: Set[str] = set()
        for x in existing + from_gl:
            if x and x not in seen:
                seen.add(x)
                merged.append(x)
        cr["bind_guideline_ids"] = merged


def _extract_canned_responses_from_guidelines(
    guidelines_data: dict,
    scope: str = "global",
    prefix: str = "",
    existing_canned_lookup: Optional[Dict[str, dict]] = None,
) -> Tuple[List[dict], dict]:
    """从guidelines数据中提取canned responses
    
    Args:
        guidelines_data: guidelines JSON数据
        scope: 作用域（global/sop_only）
        prefix: ID前缀
        
    Returns:
        (提取的canned responses列表, 更新后的guidelines数据)
    """
    if not isinstance(guidelines_data, dict):
        return [], guidelines_data
    
    canned_responses = []
    updated_data = dict(guidelines_data)
    
    if scope == "global":
        guidelines_key = "agent_guidelines"
        canned_key = "agent_canned_responses"
    else:
        guidelines_key = "sop_scoped_guidelines"
        canned_key = "sop_canned_responses"
    
    guidelines_list = _ensure_list(guidelines_data.get(guidelines_key, []))
    guideline_ids = {
        str(gl.get("guideline_id", "")).strip()
        for gl in guidelines_list
        if isinstance(gl, dict) and str(gl.get("guideline_id", "")).strip()
    }
    used_canned_ids = {
        str(cr_id).strip()
        for gl in guidelines_list
        if isinstance(gl, dict)
        for cr_id in _ensure_list(gl.get("bind_canned_response_ids", []))
        if str(cr_id).strip()
    }
    existing_canned = _ensure_list(guidelines_data.get(canned_key, []))
    existing_canned_lookup = existing_canned_lookup or {}
    semantic_lookup: Dict[str, dict] = {}
    for existing_id, payload in existing_canned_lookup.items():
        semantic_key = _derive_canned_semantic_key(existing_id)
        if semantic_key and semantic_key not in semantic_lookup:
            semantic_lookup[semantic_key] = payload
    
    for cr in existing_canned:
        if not isinstance(cr, dict):
            continue
        cr_id = cr.get("canned_response_id", "")
        if cr_id and str(cr_id).strip() in used_canned_ids:
            seed_guideline = None
            for gl in guidelines_list:
                if not isinstance(gl, dict):
                    continue
                bind_ids = [str(x).strip() for x in _ensure_list(gl.get("bind_canned_response_ids", []))]
                if str(cr_id).strip() in bind_ids:
                    seed_guideline = gl
                    break
            # 优先采用 Step3 生成/保真后的权威 content（agent_canned_responses.json），
            # 内嵌草稿仅在 lookup 缺失时兜底；fixed_script_source 一并保留。
            from_step3 = existing_canned_lookup.get(str(cr_id).strip()) or {}
            step3_content = str(from_step3.get("content") or "").strip()
            fixed_src = from_step3.get("fixed_script_source")
            item = {
                "canned_response_id": cr_id,
                "content": (
                    step3_content
                    if step3_content
                    else _normalize_canned_content(seed_guideline or {}, cr.get("content", ""), str(cr_id))
                ),
                "language": from_step3.get("language") or cr.get("language", "zh-CN"),
                "bind_guideline_ids": [
                    str(x).strip()
                    for x in _ensure_list(cr.get("bind_guideline_ids", []))
                    if str(x).strip() in guideline_ids
                ],
                "source_sop_id": cr.get("source_sop_id", ""),
                "source_node_id": cr.get("source_node_id", ""),
                "source_node_name": cr.get("source_node_name", ""),
            }
            if isinstance(fixed_src, dict):
                item["fixed_script_source"] = fixed_src
            logger.info(
                f"  extract loop1 {cr_id}: source={'step3_lookup' if step3_content else 'embedded_norm'} "
                f"content={str(item['content'])[:48]}"
            )
            canned_responses.append(item)
    
    for gl in guidelines_list:
        if not isinstance(gl, dict):
            continue
        bind_cr_ids = gl.get("bind_canned_response_ids", [])
        if not bind_cr_ids:
            continue
        for cr_id in bind_cr_ids:
            if not any(cr.get("canned_response_id") == cr_id for cr in canned_responses):
                normalized_cr_id = str(cr_id).strip()
                from_step3 = existing_canned_lookup.get(normalized_cr_id, {})
                if not from_step3:
                    semantic_key = _derive_canned_semantic_key(normalized_cr_id)
                    candidate = semantic_lookup.get(semantic_key, {})
                    # 仅当语义前缀一致时才借用 lookup，避免跨 guideline 串话。
                    if candidate and _derive_canned_semantic_key(
                        str(candidate.get("canned_response_id") or normalized_cr_id)
                    ) == semantic_key:
                        from_step3 = candidate
                content = str(from_step3.get("content", "") or "")
                language = str(from_step3.get("language", "zh-CN") or "zh-CN")
                fixed_src = from_step3.get("fixed_script_source")
                # lookup 已有生成内容时保持原样（已是 Step3 对齐/保真产物）；空内容才规范化
                if not content.strip():
                    content = _normalize_canned_content(gl, content, normalized_cr_id)
                item = {
                    "canned_response_id": cr_id,
                    "content": content,
                    "language": language,
                    "bind_guideline_ids": [gl.get("guideline_id", "")],
                    "source_sop_id": gl.get("source_sop_id", ""),
                    "source_node_id": gl.get("source_node_id", ""),
                    "source_node_name": gl.get("source_node_name", ""),
                    **(
                        {}
                        if content.strip()
                        else {"extraction_note": "从guideline的bind_canned_response_ids提取，需要补充content"}
                    ),
                }
                if isinstance(fixed_src, dict):
                    item["fixed_script_source"] = fixed_src
                logger.info(
                    f"  extract loop2 {cr_id}: source={'step3_lookup' if content.strip() else 'gl_norm'} "
                    f"content={str(item['content'])[:48]}"
                )
                canned_responses.append(item)

    _merge_bind_guideline_ids_from_guidelines(canned_responses, guidelines_list)

    updated_data[canned_key] = []
    
    return canned_responses, updated_data


def _extract_observations_from_guidelines(
    guidelines_data: dict,
    scope: str = "global",
    prefix: str = "",
) -> Tuple[List[dict], dict]:
    """从guidelines数据中提取observations
    
    Args:
        guidelines_data: guidelines JSON数据
        scope: 作用域（global/sop_only）
        prefix: ID前缀
        
    Returns:
        (提取的observations列表, 更新后的guidelines数据)
    """
    if not isinstance(guidelines_data, dict):
        return [], guidelines_data
    
    observations = []
    updated_data = dict(guidelines_data)
    
    if scope == "global":
        obs_key = "agent_observations"
        guidelines_key = "agent_guidelines"
    else:
        obs_key = "sop_observations"
        guidelines_key = "sop_scoped_guidelines"
    
    guidelines_list = _ensure_list(guidelines_data.get(guidelines_key, []))
    guideline_ids = {
        str(gl.get("guideline_id", "")).strip()
        for gl in guidelines_list
        if isinstance(gl, dict) and str(gl.get("guideline_id", "")).strip()
    }
    used_observation_ids = {
        str(dep_id).strip()
        for gl in guidelines_list
        if isinstance(gl, dict)
        for dep_id in _ensure_list(gl.get("dependencies", []))
        if str(dep_id).strip()
    }
    existing_obs = _ensure_list(guidelines_data.get(obs_key, []))
    
    for obs in existing_obs:
        if not isinstance(obs, dict):
            continue
        obs_id = obs.get("observation_id", "")
        if obs_id and str(obs_id).strip() in used_observation_ids:
            observations.append({
                "observation_id": obs_id,
                "condition": obs.get("condition", ""),
                "remark": obs.get("remark", ""),
                "bind_guideline_ids": [
                    str(x).strip()
                    for x in _ensure_list(obs.get("bind_guideline_ids", []))
                    if str(x).strip() in guideline_ids
                ],
                "source_sop_id": obs.get("source_sop_id", ""),
                "source_node_id": obs.get("source_node_id", ""),
                "source_node_name": obs.get("source_node_name", ""),
            })
    
    for gl in guidelines_list:
        if not isinstance(gl, dict):
            continue
        dependencies = gl.get("dependencies", [])
        if not dependencies:
            continue
        guideline_condition = str(gl.get("condition", "") or "").strip()
        guideline_action = str(gl.get("action", "") or "").strip()
        for dep_id in dependencies:
            existing = next((obs for obs in observations if obs.get("observation_id") == dep_id), None)
            if existing is not None:
                if not str(existing.get("condition", "") or "").strip() and guideline_condition:
                    existing["condition"] = guideline_condition
                    existing["remark"] = (
                        str(existing.get("remark", "")).strip()
                        or f"从guideline {gl.get('guideline_id', '')} 的dependencies回填condition"
                    )
                gid = str(gl.get("guideline_id", "") or "").strip()
                if gid:
                    bind_ids = [
                        str(x).strip()
                        for x in _ensure_list(existing.get("bind_guideline_ids"))
                        if str(x).strip()
                    ]
                    if gid not in bind_ids:
                        bind_ids.append(gid)
                    existing["bind_guideline_ids"] = bind_ids
                continue
            condition_seed = guideline_condition or f"触发依赖观察项 {dep_id} 时"
            remark_seed = (
                f"从guideline {gl.get('guideline_id', '')} 的dependencies提取"
                + (f"，对应动作：{guideline_action}" if guideline_action else "")
            )
            observations.append(
                {
                    "observation_id": dep_id,
                    "condition": condition_seed,
                    "remark": remark_seed,
                    "bind_guideline_ids": [gl.get("guideline_id", "")] if gl.get("guideline_id") else [],
                    "source_sop_id": gl.get("source_sop_id", ""),
                    "source_node_id": gl.get("source_node_id", ""),
                    "source_node_name": gl.get("source_node_name", ""),
                    "extraction_note": "从guideline的dependencies提取并自动补全condition",
                }
            )
    
    updated_data[obs_key] = []
    
    return observations, updated_data


def _extract_global_canned_and_observations(
    step3_dir: Path,
    output_dir: Path,
    *,
    extract_observations: bool = True,
) -> Dict[str, Any]:
    """从Step3全局guidelines中提取canned responses和observations
    
    Args:
        step3_dir: Step3输出目录
        output_dir: 本步骤输出目录
        
    Returns:
        提取结果统计
    """
    logger.info("提取全局 canned responses 和 observations...")
    
    result = {
        "global_canned_count": 0,
        "global_observations_count": 0,
        "files_updated": [],
    }
    
    global_guidelines_file = step3_dir / "agent_guidelines.json"
    if not global_guidelines_file.exists():
        logger.warning(f"Step3全局guidelines文件不存在: {global_guidelines_file}")
        return result
    
    data, err = _load_json_file(global_guidelines_file)
    if err or not isinstance(data, dict):
        logger.error(f"加载Step3全局guidelines失败: {err}")
        return result
    
    agent_id = data.get("agent_id", "agent_001")
    existing_canned_lookup = _build_existing_canned_lookup(step3_dir)
    
    canned_responses, updated_data = _extract_canned_responses_from_guidelines(
        data,
        scope="global",
        prefix=agent_id,
        existing_canned_lookup=existing_canned_lookup,
    )
    
    observations: List[dict] = []
    if extract_observations:
        observations, updated_data = _extract_observations_from_guidelines(
            updated_data, scope="global", prefix=agent_id
        )
    else:
        updated_data.pop("agent_observations", None)
        from ..utils.parlant_element_policy import strip_observation_links_from_guidelines

        strip_observation_links_from_guidelines(updated_data.get("agent_guidelines"))

    if canned_responses:
        canned_file = output_dir / "global_canned_responses.json"
        canned_payload = {
            "agent_id": agent_id,
            "remark": "从Step3全局guidelines提取的canned responses",
            "extraction_source": "step3_global_guidelines",
            "extraction_time": datetime.now().isoformat(),
            "agent_canned_responses": canned_responses,
        }
        _save_json_file(canned_file, canned_payload)
        result["global_canned_count"] = len(canned_responses)
        result["files_updated"].append(str(canned_file))
        logger.info(f"提取全局canned responses: {len(canned_responses)} 条 -> {canned_file}")
    
    if observations:
        obs_file = output_dir / "global_observations.json"
        obs_payload = {
            "agent_id": agent_id,
            "remark": "从Step3全局guidelines提取的observations",
            "extraction_source": "step3_global_guidelines",
            "extraction_time": datetime.now().isoformat(),
            "agent_observations": observations,
        }
        _save_json_file(obs_file, obs_payload)
        result["global_observations_count"] = len(observations)
        result["files_updated"].append(str(obs_file))
        logger.info(f"提取全局observations: {len(observations)} 条 -> {obs_file}")
    
    normalized_guidelines_file = output_dir / "global_guidelines.json"
    _save_json_file(normalized_guidelines_file, updated_data)
    result["files_updated"].append(str(normalized_guidelines_file))
    logger.info(
        "已写入Step7清洗后的全局guidelines，Step3源产物保持只读: "
        f"{normalized_guidelines_file}"
    )
    
    return result


def _extract_local_canned_and_observations(
    step5_dir: Path,
    output_dir: Path,
    *,
    extract_observations: bool = True,
) -> Dict[str, Any]:
    """从Step5局部guidelines中提取canned responses和observations
    
    Args:
        step5_dir: Step5输出目录
        output_dir: 本步骤输出目录
        
    Returns:
        提取结果统计
    """
    logger.info("提取局部 canned responses 和 observations...")
    
    result = {
        "local_canned_count": 0,
        "local_observations_count": 0,
        "nodes_processed": 0,
        "files_updated": [],
    }
    
    if not step5_dir.exists():
        logger.warning(f"Step5目录不存在: {step5_dir}")
        return result
    
    local_canned_dir = output_dir / "local_canned_responses"
    local_obs_dir = output_dir / "local_observations"
    
    guidelines_files = sorted(step5_dir.rglob("step5_guidelines_*.json"))
    observations_files = (
        sorted(step5_dir.rglob("sop_observations_*.json")) if extract_observations else []
    )
    
    for gf in guidelines_files:
        node_id = gf.stem.replace("step5_guidelines_", "")
        
        data, err = _load_json_file(gf)
        if err or not isinstance(data, dict):
            logger.warning(f"加载Step5局部guidelines失败: {gf} - {err}")
            continue
        
        if data.get("skipped") is True:
            continue
        
        sop_id = data.get("sop_id", f"branch_{node_id}")
        
        canned_responses, updated_data = _extract_canned_responses_from_guidelines(
            data, scope="sop_only", prefix=sop_id
        )
        
        if canned_responses:
            canned_file = local_canned_dir / f"sop_canned_responses_{node_id}.json"
            canned_payload = {
                "sop_id": sop_id,
                "sop_title": data.get("sop_title", f"分支 {node_id}"),
                "remark": f"从Step5局部guidelines提取的canned responses (节点: {node_id})",
                "extraction_source": "step5_local_guidelines",
                "extraction_time": datetime.now().isoformat(),
                "sop_canned_responses": canned_responses,
            }
            _save_json_file(canned_file, canned_payload)
            result["local_canned_count"] += len(canned_responses)
            result["files_updated"].append(str(canned_file))
            logger.debug(f"提取局部canned responses: {len(canned_responses)} 条 -> {canned_file}")
        
        _save_json_file(gf, updated_data)
        result["files_updated"].append(str(gf))
        result["nodes_processed"] += 1
    
    for of in observations_files:
        node_id = of.stem.replace("sop_observations_", "")
        
        data, err = _load_json_file(of)
        if err or not isinstance(data, dict):
            logger.warning(f"加载Step5 observations失败: {of} - {err}")
            continue
        
        if data.get("skipped") is True:
            continue
        
        sop_id = data.get("sop_id", f"branch_{node_id}")
        observations = _ensure_list(data.get("sop_observations", []))
        
        if observations:
            obs_file = local_obs_dir / f"sop_observations_{node_id}.json"
            obs_payload = {
                "sop_id": sop_id,
                "sop_title": data.get("sop_title", f"分支 {node_id}"),
                "remark": f"从Step5提取的observations (节点: {node_id})",
                "extraction_source": "step5_sop_observations",
                "extraction_time": datetime.now().isoformat(),
                "sop_observations": observations,
            }
            _save_json_file(obs_file, obs_payload)
            result["local_observations_count"] += len(observations)
            result["files_updated"].append(str(obs_file))
            logger.debug(f"提取局部observations: {len(observations)} 条 -> {obs_file}")
        
        updated_data = dict(data)
        updated_data["sop_observations"] = []
        updated_data["extraction_note"] = "observations已提取到独立文件"
        _save_json_file(of, updated_data)
    
    logger.info(
        f"局部提取完成: {result['nodes_processed']} 个节点, "
        f"{result['local_canned_count']} 条canned responses, "
        f"{result['local_observations_count']} 条observations"
    )
    
    return result


def _update_step3_canned_responses_file(
    step3_dir: Path,
    output_dir: Path,
) -> None:
    """Keep Step3 artifacts immutable; Step7 outputs carry extraction metadata."""
    step3_canned_file = step3_dir / "agent_canned_responses.json"
    if step3_canned_file.exists():
        logger.info(
            "Step3 canned responses保持只读，组装时直接合并Step7提取结果: "
            f"{step3_canned_file}"
        )


def build_fixed_script_registry_shadow(context: Dict[str, Any]) -> Dict[str, Any]:
    """Register only source-traceable fixed-script candidates for Step8."""

    shadow = context.get("main_journey_shadow") or {}
    candidates = [
        item
        for item in (shadow.get("fixed_script_candidates") or [])
        if isinstance(item, dict)
    ]
    bundle = context.get("sop_input_bundle_shadow") or {}
    evidence_units = [
        item
        for item in ((bundle.get("evidence_ir") or {}).get("source_units") or [])
        if isinstance(item, dict)
    ]

    def compact(value: Any) -> str:
        return re.sub(r"\s+", "", str(value or ""))

    def normalize_placeholders(value: str) -> str:
        return re.sub(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", r"{\1}", value)

    registered: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for index, candidate in enumerate(candidates, start=1):
        candidate_id = str(
            candidate.get("requirement_id") or f"fixed_script_{index:04d}"
        )
        raw_content = str(candidate.get("text") or "").strip()
        content = normalize_placeholders(raw_content)
        source_ref = str(candidate.get("source_ref") or "").strip()
        matched_ids = []
        for unit in evidence_units:
            unit_id = str(unit.get("source_unit_id") or "")
            quote = str(
                unit.get("source_quote") or unit.get("content") or unit.get("body") or ""
            )
            if (source_ref and source_ref == unit_id) or (
                raw_content and compact(raw_content) in compact(quote)
            ):
                matched_ids.append(unit_id)
        if not content or not matched_ids:
            rejected.append(
                {
                    "candidate_id": candidate_id,
                    "reason": "fixed_script_not_traceable_to_evidence",
                    "content": content,
                    "source_ref": source_ref,
                }
            )
            continue
        condition = str(candidate.get("condition") or "").strip()
        record = {
            "candidate_id": candidate_id,
            "content": content,
            "condition": condition,
            "scope": str(candidate.get("expected_scope") or "").strip(),
            "fidelity_mode": str(candidate.get("fidelity_mode") or "semantic"),
            "source_unit_ids": list(dict.fromkeys(matched_ids)),
            "registration_status": "registered",
        }
        registered.append(record)
    return {
        "schema_version": "1.0",
        "shadow_mode": True,
        "registered": registered,
        "rejected": rejected,
        # Fixed scripts are executed by the owning state's chat_state. Keep
        # this field for the shadow schema, but never create duplicate rules.
        "journey_guideline_seeds": [],
        "metrics": {
            "candidate_count": len(candidates),
            "registered_count": len(registered),
            "rejected_count": len(rejected),
        },
    }


async def step_extract_canned_obs_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    """Step 6.5: Canned Response 和 Observation 提取步骤
    
    从Step3全局guidelines和Step5局部guidelines中提取canned response和observation，
    生成独立的parlant格式文件，并更新原guideline JSON中的引用映射。
    
    Args:
        context: 执行上下文
        orchestrator: Agent编排器
        
    Returns:
        执行结果
    """
    logger.info("Step 6.5: 开始提取 canned responses 和 observations...")
    
    output_base_dir = Path(context.get("output_base_dir", Path(context.get("output_dir", "./output")).parent))
    output_dir = Path(context.get("output_dir", output_base_dir / "step_extract_canned_obs"))
    output_dir.mkdir(parents=True, exist_ok=True)
    
    log_dir = Path(context.get("step_log_dir", output_dir / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    
    step_log_file = log_dir / "step_extract_canned_obs.log"
    
    def _append_log(msg: str):
        with open(step_log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] {msg}\n")
    
    _append_log("Step 6.5 started")
    
    try:
        step3_dir = output_base_dir / "step3_global_rules_and_glossary"
        step5_dir = output_base_dir / "step5_branch_sop_parallel"
        raw_cfg = context.get("config") or {}
        sys_cfg = (
            raw_cfg.get("system_config")
            if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("system_config"), dict)
            else (raw_cfg if isinstance(raw_cfg, dict) else {})
        )
        extract_observations = generate_sop_observations_enabled(sys_cfg) or generate_agent_observations_enabled(sys_cfg)
        if not extract_observations:
            logger.info("Step6.5: generate_sop_observations=false & generate_agent_observations=false，跳过 observations 提取")
        
        if not step3_dir.exists():
            raise ValueError(f"Step3输出目录不存在: {step3_dir}")
        
        global_result = _extract_global_canned_and_observations(
            step3_dir, output_dir, extract_observations=extract_observations
        )
        
        local_result = {"local_canned_count": 0, "local_observations_count": 0, "nodes_processed": 0, "files_updated": []}
        if step5_dir.exists():
            local_result = _extract_local_canned_and_observations(
                step5_dir, output_dir, extract_observations=extract_observations
            )
        
        _update_step3_canned_responses_file(step3_dir, output_dir)

        fixed_script_registry = build_fixed_script_registry_shadow(context)
        fixed_script_registry_file = output_dir / "fixed_script_registry.shadow.json"
        _save_json_file(fixed_script_registry_file, fixed_script_registry)
        
        extraction_report = {
            "generated_at": datetime.now().isoformat(),
            "step": "6.5",
            "description": "Canned Response 和 Observation 提取",
            "global": {
                "canned_responses_count": global_result["global_canned_count"],
                "observations_count": global_result["global_observations_count"],
            },
            "local": {
                "canned_responses_count": local_result["local_canned_count"],
                "observations_count": local_result["local_observations_count"],
                "nodes_processed": local_result["nodes_processed"],
            },
            "total": {
                "canned_responses_count": global_result["global_canned_count"] + local_result["local_canned_count"],
                "observations_count": global_result["global_observations_count"] + local_result["local_observations_count"],
            },
            "output_files": (
                global_result["files_updated"]
                + local_result["files_updated"]
                + [str(fixed_script_registry_file)]
            ),
        }
        
        report_file = output_dir / "extraction_report.json"
        _save_json_file(report_file, extraction_report)
        
        _append_log(f"Extraction completed: {extraction_report['total']}")
        logger.info(
            f"Step 6.5 完成: 提取 {extraction_report['total']['canned_responses_count']} 条canned responses, "
            f"{extraction_report['total']['observations_count']} 条observations"
        )
        
        return {
            "extraction_report": extraction_report,
            "fixed_script_registry_shadow": fixed_script_registry,
            "output_files": [str(report_file)] + extraction_report["output_files"],
            "metadata": {
                "step": "6.5",
                "global_canned_count": global_result["global_canned_count"],
                "global_observations_count": global_result["global_observations_count"],
                "local_canned_count": local_result["local_canned_count"],
                "local_observations_count": local_result["local_observations_count"],
            },
        }
        
    except Exception as e:
        _append_log(f"Step 6.5 failed: {type(e).__name__}: {e}")
        logger.error(f"Step 6.5 执行失败: {e}")
        traceback.print_exc()
        raise
