#!/usr/bin/env python3
"""
step6_edge_cases.py
文件格式: Python 源码

Step 6（v2）: 边缘场景挖掘（子弹 SOP）
- 基于 Step5 的二级分支总结与局部 guideline，生成边缘场景补丁：
  - 生成单节点 edge journey（1 场景 1SOP，单 state）
  - 将边缘场景转为“局部 guideline 补充”注入对应二级 journey 的 sop_guidelines.json
- 支持并发生成
- 产出补充规则与验证报告
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import asyncio
import traceback
import json
import re

from ..utils.file_utils import write_json
from ..utils.logger import logger
from ..utils.business_context import scenario_block_markdown
from ..utils.context_signal_catalog import load_mining_prompt
from ..utils.soft_quota import apply_soft_cap_with_backstop, get_quota_config
from ..utils.runtime_payload_shape import ensure_guideline_description, normalize_sop_guidelines_payload
from ..utils.parlant_journey_shape import _finalize_branch_journey_parlant_shape
from ..utils.child_journey_activation_builder import (
    finalize_child_journey_with_activation,
    resolve_child_activation_sync,
)
from ..utils.child_journey_blueprint import load_child_journey_blueprint
from ..utils.child_sop_deep_research import fetch_child_sop_deep_research_for_node
from ..utils.child_sop_generation_pipeline import (
    enrich_edge_journey_via_llm,
    postprocess_edge_journey_record,
)
from ..utils.child_sop_graph_validator import resolve_child_sop_generation_cfg
from ..utils.step6_edge_policy import resolve_step6_edge_cfg
def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def _norm_text(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s


_EDGE_TITLE_MAX_LEN = 28
_EDGE_SCENE_SHORT_MAX_LEN = 14
_EDGE_NODE_SHORT_MAX_LEN = 12

_SCENE_KEY_SHORT_LABELS: Dict[str, str] = {
    "user_hesitation_or_deferral": "用户犹豫暂缓",
    "missing_required_information": "必要信息缺失",
    "system_or_rule_blocker": "系统规则阻断",
    "user_confirmation_not_established": "关键未确认",
    "user_complaint_or_refusal": "投诉拒联",
    "user_immediate_rejection": "明确拒聊",
}


def _normalize_short_label(text: str, max_len: int) -> str:
    label = re.sub(r"\s+", "", str(text or "").strip())
    label = label.strip("·-—:：，,。.;；")
    if not label:
        return ""
    if len(label) <= max_len:
        return label
    return label[:max_len].rstrip("·-—:：，,。.;；")


def _summarize_description_for_title(description: str, max_len: int) -> str:
    text = str(description or "").strip()
    if not text:
        return ""
    for sep in ("；", ";", "。", ".", "，", ",", "：", ":", "、"):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
            break
    return _normalize_short_label(text, max_len)


def _humanize_scene_key(scene_key: str) -> str:
    key = str(scene_key or "").strip().lower()
    if not key:
        return ""
    if key in _SCENE_KEY_SHORT_LABELS:
        return _SCENE_KEY_SHORT_LABELS[key]
    if re.fullmatch(r"blueprint_edge_\d{3}", key):
        return "蓝图边缘"
    return ""


def _derive_node_short_name(
    node_id: str,
    node_name: str,
    *,
    node_key_info: str = "",
) -> str:
    key_info = str(node_key_info or "").strip()
    if key_info:
        short = _normalize_short_label(key_info, _EDGE_NODE_SHORT_MAX_LEN)
        if short:
            return short
    name = str(node_name or "").strip()
    if name:
        head = re.split(r"[，,、；;]|例如", name, maxsplit=1)[0].strip()
        short = _normalize_short_label(head, _EDGE_NODE_SHORT_MAX_LEN)
        if short:
            return short
    nid = str(node_id or "").strip()
    return nid if nid else "节点"


def _derive_scene_short_title(scene: Dict[str, Any]) -> str:
    explicit = str(scene.get("scene_short_title") or "").strip()
    if explicit:
        short = _normalize_short_label(explicit, _EDGE_SCENE_SHORT_MAX_LEN)
        if short:
            return short
    from_key = _humanize_scene_key(str(scene.get("scene_key") or ""))
    if from_key:
        return from_key
    from_desc = _summarize_description_for_title(
        str(scene.get("scene_description") or ""),
        _EDGE_SCENE_SHORT_MAX_LEN,
    )
    return from_desc or "边缘场景"


def _is_mostly_english_label(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff]", t))
    latin = len(re.findall(r"[A-Za-z]", t))
    return latin >= 6 and latin > cjk


def _scene_short_for_title(
    scene: Dict[str, Any],
    *,
    scene_description: str = "",
) -> str:
    """Prefer Chinese short title; never use English/truncated Latin fragments in sop_title."""
    short = _derive_scene_short_title(scene if isinstance(scene, dict) else {})
    if short and not _is_mostly_english_label(short):
        return short
    desc = str(scene_description or (scene.get("scene_description") if isinstance(scene, dict) else "") or "").strip()
    from_desc = _summarize_description_for_title(desc, _EDGE_SCENE_SHORT_MAX_LEN)
    if from_desc and not _is_mostly_english_label(from_desc):
        return from_desc
    return "边缘场景"


def _compose_edge_sop_title(
    node_short: str,
    scene_short: str,
    *,
    scene_description: str = "",
    max_len: int = _EDGE_TITLE_MAX_LEN,
) -> str:
    node_s = _normalize_short_label(node_short, _EDGE_NODE_SHORT_MAX_LEN) or "节点"
    scene_s = _normalize_short_label(scene_short, _EDGE_SCENE_SHORT_MAX_LEN) or "边缘场景"
    if _is_mostly_english_label(scene_s) and scene_description:
        scene_s = _summarize_description_for_title(scene_description, _EDGE_SCENE_SHORT_MAX_LEN) or "边缘场景"
    # Title = scene-first avoids truncating long node names into garbled "确保操·Thecust…"
    title = f"边缘·{scene_s}"
    if len(title) <= max_len:
        return title
    scene_trimmed = _normalize_short_label(scene_s, max_len - 3) or scene_s[: max_len - 3]
    return f"边缘·{scene_trimmed}"


def _load_global_guideline_texts(step3_dir: Path) -> List[str]:
    """读取 Step3 的 agent_guidelines.json，提取 condition/action 的规范化文本用于启发式去重。"""
    p = step3_dir / "agent_guidelines.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        try:
            from json_repair import repair_json as _rj

            data = _rj(p.read_text(encoding="utf-8"), return_objects=True)
        except Exception:
            return []
    if not isinstance(data, dict):
        return []
    gl = data.get("agent_guidelines") or []
    if not isinstance(gl, list):
        return []
    texts: List[str] = []
    for g in gl:
        if not isinstance(g, dict):
            continue
        texts.append(_norm_text(str(g.get("condition", ""))))
        texts.append(_norm_text(str(g.get("action", ""))))
    return [t for t in texts if t]


def _extract_node_specific_clarification_context(
    clarification_answers_text: str,
    *,
    node_id: str,
    node_name: str,
    max_len: int = 1600,
) -> str:
    raw = str(clarification_answers_text or "").strip()
    if not raw:
        return ""
    try:
        from json_repair import repair_json as _rj
        data = _rj(raw, return_objects=True)
    except Exception:
        data = None
    if isinstance(data, dict) and isinstance(data.get("questions"), list):
        node_tag = node_id.lower()
        node_name_short = (node_name or "").strip()[:20]
        chunks: List[str] = []
        for qa in data.get("questions", []):
            if not isinstance(qa, dict):
                continue
            q = str(qa.get("question") or "")
            a = str(qa.get("answer") or "")
            blob = f"{q}\n{a}"
            if node_tag in blob.lower() or (node_name_short and node_name_short in blob):
                chunks.append(f"Q: {q}\nA: {a}")
        if chunks:
            return ("\n\n".join(chunks))[:max_len]
    return raw[:max_len]


def _build_edge_must_cover_requirements(
    node_id: str,
    business_desc: str,
    *,
    blueprint_entry: Dict[str, Any] | None = None,
    node_specific_clarification: str = "",
) -> List[str]:
    requirements: List[str] = [
        "边缘场景必须是可判定、可观察、可恢复或可安全收尾的偏离情形",
        "不得把主流程中的常规路径伪装成 edge journey",
        "若用户明确撤回、关键条件不成立或出现高风险终止信号，应优先转安全结束而不是回归父流程",
    ]
    if isinstance(blueprint_entry, dict):
        edge_conditions = [
            str(x).strip()
            for x in _ensure_list(blueprint_entry.get("edge_activation_conditions"))
            if str(x).strip()
        ]
        if edge_conditions:
            requirements.append("必须覆盖 blueprint 给出的 edge 激活语义：" + "；".join(edge_conditions[:4]))
        edge_rationale = str(blueprint_entry.get("edge_rationale") or "").strip()
        if edge_rationale:
            requirements.append(f"必须体现该节点需要 edge 的原因：{edge_rationale}")
    clarification = str(node_specific_clarification or "").strip()
    if clarification:
        requirements.append("必须优先遵循当前节点澄清问答中已确认的异常、阻断、失败处理要求：" + clarification[:600])
    if business_desc:
        requirements.append(f"边缘场景必须紧扣当前业务：{str(business_desc).strip()[:160]}")
    return requirements


_EDGE_CASE_FEW_SHOT_EXAMPLE = '''
【Few-Shot 示例：跨行业边缘场景表达方式】

业务描述：以实际输入为准，不得继承本示例中的行业、产品或流程名。

生成的边缘场景类型（示例格式）：
1. missing_required_information / scene_short_title: "必要信息缺失"
   - scene_description: 用户缺少当前节点继续所需的必要信息（完整说明）
   - trigger_examples: ["用户无法提供当前节点必须核验的字段", "用户提供的信息不足以继续处理"]

2. system_or_rule_blocker / scene_short_title: "系统规则阻断"
   - scene_description: 系统状态、权限或业务规则阻止当前节点继续
   - trigger_examples: ["系统返回当前条件不可继续", "规则校验显示需要补充材料或改走替代路径"]

3. user_confirmation_not_established / scene_short_title: "关键未确认"
   - scene_description: 用户尚未确认关键字段、结果或下一步选择
   - trigger_examples: ["用户表示需要再核对", "用户对关键字段提出疑问"]

【边缘场景原则】
- 每个边缘场景代表当前业务节点内可判定的偏离、阻断或异常，不是固定话术
- 场景数量控制在1-3个
- trigger_examples必须具体可判定
- 场景必须来自业务输入、主SOP、澄清问答或 Deep Research
- 如果该节点确实没有需要特别处理的边缘场景，请返回空数组[]，不要为了生成而生成
'''


async def _generate_edge_scenarios_via_agent(
    *,
    business_desc: str,
    business_scenario: str = "",
    node_id: str = "",
    node_name: str,
    main_sop_markdown: str = "",
    clarification_answers_text: str = "",
    deep_research_results: str = "",
    blueprint_entry: Dict[str, Any] | None = None,
    orchestrator,
    max_edge_cases_per_node: int = 1,
) -> List[Dict[str, str]]:
    """通过Agent动态生成边缘场景类型。
    
    策略：
    1. 先让模型判断该节点是否有边缘场景需要处理
    2. 如果有，让模型生成场景类型列表
    3. 如果没有，返回空数组，跳过该节点
    4. 失败时使用预定义场景类型
    5. 所有fallback输出都会标记fallback_source字段
    """
    node_specific_clarification = _extract_node_specific_clarification_context(
        clarification_answers_text,
        node_id=node_id,
        node_name=node_name,
    )
    hard_requirements = _build_edge_must_cover_requirements(
        node_id,
        business_desc,
        blueprint_entry=blueprint_entry,
        node_specific_clarification=node_specific_clarification,
    )
    blueprint_snippet = ""
    if isinstance(blueprint_entry, dict):
        blueprint_snippet = json.dumps(
            {
                "node_id": blueprint_entry.get("node_id"),
                "needs_edge": blueprint_entry.get("needs_edge"),
                "edge_rationale": blueprint_entry.get("edge_rationale"),
                "edge_priority": blueprint_entry.get("edge_priority"),
                "edge_activation_conditions": blueprint_entry.get("edge_activation_conditions"),
                "parent_child_relation": blueprint_entry.get("parent_child_relation"),
                "split_decision_reason": blueprint_entry.get("split_decision_reason"),
            },
            ensure_ascii=False,
        )
    system = load_mining_prompt("edge_scenario_generation_system.txt")
    user_tpl = load_mining_prompt("edge_scenario_generation_user.txt")
    keep_limit = max(1, min(3, int(max_edge_cases_per_node)))
    few_shot = _EDGE_CASE_FEW_SHOT_EXAMPLE
    if system and user_tpl:
        user = (
            user_tpl.replace("{node_id}", str(node_id or ""))
            .replace("{node_name}", str(node_name or ""))
            .replace("{business_desc}", str(business_desc or ""))
            .replace("{business_scenario_block}", scenario_block_markdown(business_scenario))
            .replace("{main_sop_markdown}", (main_sop_markdown or "无")[:1200])
            .replace("{clarification_answers_text}", (clarification_answers_text or "无")[:1200])
            .replace("{node_specific_clarification}", node_specific_clarification or "无")
            .replace("{hard_requirements_json}", json.dumps(hard_requirements, ensure_ascii=False))
            .replace("{blueprint_snippet}", blueprint_snippet or "无")
            .replace("{deep_research_text}", (deep_research_results or "无")[:1200])
        )
        prompt = f"{system}\n\n{user}\n\n{few_shot}\n\n场景数量上限：{keep_limit}。请只输出 JSON 数组。"
    else:
        prompt = f"判断节点 {node_name} 是否需要 edge 场景；无则返回 []。业务：{business_desc[:500]}"
    
    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="EdgeCaseGenerator")
        agent = orchestrator.agents.get("EdgeCaseGenerator")
        if not agent:
            logger.warning("无法获取EdgeCaseGenerator agent实例，使用fallback预定义场景")
            return _default_edge_scenarios()
        
        response = await agent.call_llm(
            prompt=prompt,
            context={
                "business_desc": business_desc,
                "business_scenario": business_scenario,
                "node_name": node_name,
                "main_sop_markdown": main_sop_markdown,
                "clarification_answers_text": clarification_answers_text,
                "deep_research_results": deep_research_results,
            },
        )
        
        if not response:
            logger.warning("Agent call_llm返回空响应，使用fallback预定义场景")
            return _default_edge_scenarios()
        
        from json_repair import repair_json
        scenarios = repair_json(response.strip(), return_objects=True)
        
        if not isinstance(scenarios, list):
            logger.warning("Agent返回的结果不是有效JSON数组，使用fallback预定义场景")
            return _default_edge_scenarios()
        
        # 模型判断没有边缘场景，返回空数组
        if len(scenarios) == 0:
            logger.info(f"【模型决策】节点[{node_name}]没有需要特别处理的边缘场景")
            return []
        
        valid_scenarios = []
        for sc in scenarios:
            if not isinstance(sc, dict):
                continue
            if not sc.get("scene_key") or not sc.get("scene_description"):
                continue
            if not sc.get("trigger_examples"):
                sc["trigger_examples"] = [f"用户在[{node_name}]节点触发{sc['scene_description']}"]
            valid_scenarios.append({
                "scene_key": str(sc.get("scene_key", "unknown")),
                "scene_short_title": str(sc.get("scene_short_title") or "").strip(),
                "scene_description": str(sc.get("scene_description", "")),
                "trigger_examples": sc.get("trigger_examples", []),
            })
        
        if len(valid_scenarios) == 0:
            logger.info(f"【模型决策】节点[{node_name}]没有有效的边缘场景")
            return []
        
        # 统一约束：若模型生成边缘场景，则每个节点仅保留 1~N 个（N<=3）
        keep_limit = max(1, min(3, int(max_edge_cases_per_node)))
        if len(valid_scenarios) > keep_limit:
            logger.warning(
                f"节点[{node_name}]边缘场景数量为{len(valid_scenarios)}，超过上限{keep_limit}，已截断为前{keep_limit}个"
            )
            valid_scenarios = valid_scenarios[:keep_limit]

        logger.info(f"Agent动态生成边缘场景成功，场景数: {len(valid_scenarios)}")
        return valid_scenarios
        
    except Exception as e:
        logger.warning(f"Agent动态生成边缘场景失败: {e}，使用fallback预定义场景")
        return _default_edge_scenarios()


def _default_edge_scenarios() -> List[Dict[str, str]]:
    """结构性 fallback：不注入任何行业或通用业务语义。"""
    logger.warning("【FALLBACK】未获得模型/蓝图 edge 场景，返回空列表以避免为生成而生成")
    return []


def _blueprint_edge_scenarios(blueprint_entry: Dict[str, Any] | None) -> List[Dict[str, Any]]:
    if not isinstance(blueprint_entry, dict):
        return []
    if blueprint_entry.get("needs_edge") is not True:
        return []
    conditions = [
        str(x).strip()
        for x in _ensure_list(blueprint_entry.get("edge_activation_conditions"))
        if str(x).strip()
    ]
    if not conditions:
        return []
    scenarios: List[Dict[str, Any]] = []
    for idx, cond in enumerate(conditions[:3], start=1):
        scenarios.append(
            {
                "scene_key": f"blueprint_edge_{idx:03d}",
                "scene_short_title": _summarize_description_for_title(cond, _EDGE_SCENE_SHORT_MAX_LEN),
                "scene_description": cond[:80],
                "trigger_examples": [cond],
            }
        )
    return scenarios


def _is_terminal_edge_scenario(scene: Dict[str, Any]) -> bool:
    """终止性高风险应由主流程转安全结束节点，而不是生成回父流程 edge。"""
    text = " ".join(
        [
            str(scene.get("scene_key") or ""),
            str(scene.get("scene_description") or ""),
            " ".join(str(x) for x in _ensure_list(scene.get("trigger_examples"))),
        ]
    ).lower()
    terminal_keywords = [
        "complaint",
        "rejection",
        "refusal",
        "opt_out",
        "do_not_contact",
        "unsubscribe",
        "投诉",
        "拒绝",
        "拒绝继续办理",
        "停止联系",
        "不要再联系",
        "不要再打",
        "别再打",
        "拉黑",
        "强烈拒绝",
        "明确拒绝",
    ]
    return any(k in text for k in terminal_keywords)


def _is_priority_edge_case(edge: Dict[str, Any]) -> bool:
    node_id = str(edge.get("parent_node_id") or edge.get("parent_state_id") or "").strip()
    text = " ".join(
        [
            str(edge.get("sop_id") or ""),
            str(edge.get("sop_title") or ""),
            str(edge.get("sop_description") or ""),
        ]
    ).lower()
    return node_id == "node_001" and any(
        token in text
        for token in (
            "immediate_rejection",
            "legality",
            "合法",
            "拒绝",
            "停止联系",
            "不想听",
            "质疑",
        )
    )


def _protect_priority_edge_cases(
    selected_edges: List[Dict[str, Any]],
    pre_quota_edges: List[Dict[str, Any]],
    blueprint_by_id: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """软配额后强制保留合规关键 edge（如 node_001 立即拒绝/合法性质疑）。"""
    blueprint_by_id = blueprint_by_id if isinstance(blueprint_by_id, dict) else {}
    out = [e for e in (selected_edges or []) if isinstance(e, dict)]
    seen = {str(e.get("sop_id") or "") for e in out}
    for edge in pre_quota_edges or []:
        if not isinstance(edge, dict):
            continue
        node_id = str(edge.get("parent_node_id") or edge.get("parent_state_id") or "").strip()
        bp = blueprint_by_id.get(node_id) if isinstance(blueprint_by_id.get(node_id), dict) else {}
        is_blueprint_critical = str(bp.get("edge_priority") or "").strip().lower() == "critical"
        if not (is_blueprint_critical or _is_priority_edge_case(edge)):
            continue
        eid = str(edge.get("sop_id") or "")
        if eid and eid not in seen:
            kept = dict(edge)
            kept["keep_mode"] = kept.get("keep_mode") or "protected"
            kept["keep_reason"] = kept.get("keep_reason") or "priority_node001_edge"
            out.append(kept)
            seen.add(eid)
    return out


async def _resolve_edge_scenarios_for_node(
    *,
    node_id: str,
    node_name: str,
    business_desc: str,
    business_scenario: str,
    main_sop_markdown: str,
    clarification_answers_text: str,
    deep_research_results: str,
    blueprint_entry: Dict[str, Any] | None,
    orchestrator,
    use_agent_fallback: bool,
    max_edge_cases_per_node: int,
    step6_cfg: Dict[str, Any],
) -> Tuple[List[Dict[str, str]], bool]:
    """解析边缘场景列表；返回 (scenarios, used_predefined_fallback)。"""
    if step6_cfg.get("skip_scenario_llm_when_no_blueprint_edge") and isinstance(
        blueprint_entry, dict
    ):
        if blueprint_entry.get("needs_edge") is not True:
            logger.info(
                "Step6 跳过场景 LLM（蓝图 needs_edge=false）: node=%s",
                node_id,
            )
            return [], False

    if step6_cfg.get("prefer_blueprint_scenarios"):
        bp_scenarios = _blueprint_edge_scenarios(blueprint_entry)
        if bp_scenarios:
            logger.info(
                "Step6 使用蓝图 edge 场景（跳过 EdgeCaseGenerator）: node=%s count=%d",
                node_id,
                len(bp_scenarios),
            )
            return bp_scenarios, False

    if use_agent_fallback and orchestrator:
        scenarios = await _generate_edge_scenarios_via_agent(
            business_desc=business_desc,
            business_scenario=business_scenario,
            node_id=node_id,
            node_name=node_name,
            main_sop_markdown=main_sop_markdown,
            clarification_answers_text=clarification_answers_text,
            deep_research_results=deep_research_results,
            blueprint_entry=blueprint_entry,
            orchestrator=orchestrator,
            max_edge_cases_per_node=max_edge_cases_per_node,
        )
        if (not scenarios) and isinstance(blueprint_entry, dict) and blueprint_entry.get(
            "needs_edge"
        ) is True:
            scenarios = _blueprint_edge_scenarios(blueprint_entry)
        return scenarios, False

    scenarios = _blueprint_edge_scenarios(blueprint_entry) or _default_edge_scenarios()
    return scenarios, False


async def _build_edge_case_for_node(
    node: Dict[str, Any], 
    main_sop_id: str, 
    business_desc: str,
    orchestrator,
    use_agent_fallback: bool = False,
    business_scenario: str = "",
    main_sop_markdown: str = "",
    clarification_answers_text: str = "",
    deep_research_results: str = "",
    max_edge_cases_per_node: int = 1,
    blueprint_entry: Dict[str, Any] | None = None,
    pipeline_context: Optional[Dict[str, Any]] = None,
    activation_cfg: Optional[Dict[str, Any]] = None,
    audit_dr_dir: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """生成边缘场景SOP。
    
    策略：
    1. 优先使用Agent动态生成场景类型（如果可用）
    2. 失败时使用预定义场景
    3. 输出中会标记fallback_source
    
    Returns:
        (边缘场景SOP列表, 是否使用了fallback)
    """
    await asyncio.sleep(0)
    node_id = node.get("node_id", "node_unknown")
    node_name = node.get("node_name", node_id)
    node_key_info = str(node.get("node_key_info") or node.get("instruction") or "")
    pipe = pipeline_context if isinstance(pipeline_context, dict) else {}
    step6_cfg = pipe.get("step6_edge_cfg") if isinstance(pipe.get("step6_edge_cfg"), dict) else {}
    if not step6_cfg:
        step6_cfg = resolve_step6_edge_cfg(pipe)
    child_sop_cfg = resolve_child_sop_generation_cfg(pipe)
    dr_cfg = child_sop_cfg.get("deep_research") if isinstance(child_sop_cfg.get("deep_research"), dict) else {}
    dr_cfg_edge = dict(dr_cfg)
    dr_cfg_edge["mode"] = step6_cfg.get("edge_deep_research_mode") or dr_cfg.get("mode")
    dr_cfg_edge["max_snippet_chars"] = step6_cfg.get("edge_dr_max_snippet_chars") or dr_cfg.get(
        "max_snippet_chars", 1200
    )
    node_dr_snippet = deep_research_results
    if child_sop_cfg.get("enabled", True) and dr_cfg_edge.get("enabled", True):
        node_clarification = _extract_node_specific_clarification_context(
            clarification_answers_text,
            node_id=str(node_id),
            node_name=str(node_name),
        )
        dr_cache = pipe.setdefault("child_sop_dr_edge_by_node_id", {})
        if isinstance(dr_cache, dict) and str(node_id) in dr_cache:
            node_dr_snippet = str(dr_cache[str(node_id)] or "")
        else:
            node_dr_snippet, dr_meta = await fetch_child_sop_deep_research_for_node(
                orchestrator=orchestrator,
                context=pipe,
                business_desc=business_desc,
                business_scenario=business_scenario,
                node_id=str(node_id),
                node_name=str(node_name),
                node_key_info=node_key_info,
                node_specific_clarification=node_clarification,
                journey_type="edge",
                cfg=dr_cfg_edge,
                audit_output_dir=audit_dr_dir,
            )
            if isinstance(dr_cache, dict):
                dr_cache[str(node_id)] = node_dr_snippet
            pipe.setdefault("child_sop_dr_edge_meta_by_node_id", {})[str(node_id)] = dr_meta

    scenarios, is_fallback = await _resolve_edge_scenarios_for_node(
        node_id=str(node_id),
        node_name=str(node_name),
        business_desc=business_desc,
        business_scenario=business_scenario,
        main_sop_markdown=main_sop_markdown,
        clarification_answers_text=clarification_answers_text,
        deep_research_results=node_dr_snippet,
        blueprint_entry=blueprint_entry if isinstance(blueprint_entry, dict) else None,
        orchestrator=orchestrator,
        use_agent_fallback=use_agent_fallback,
        max_edge_cases_per_node=max_edge_cases_per_node,
        step6_cfg=step6_cfg,
    )
    keep_limit = max(1, min(3, int(max_edge_cases_per_node)))
    if len(scenarios) > keep_limit:
        scenarios = scenarios[:keep_limit]

    items: List[Dict[str, Any]] = []
    for i, sc in enumerate(scenarios, start=1):
        if _is_terminal_edge_scenario(sc):
            logger.info(
                "Skip terminal edge scenario for node[%s]; terminal risks should transition to node_005: %s",
                node_id,
                sc.get("scene_description"),
            )
            continue
        edge_id = f"edge_{node_id}_{sc['scene_key']}_{i:03d}"
        
        trigger_examples = sc.get("trigger_examples", [
            f"用户在[{node_name}]节点触发{sc['scene_description']}",
        ])
        
        instruction = (
            f"识别当前节点「{node_name}」中的边缘场景：{sc['scene_description']}。"
            "仅基于已确认的业务输入、规则校验与用户反馈说明当前状态；"
            "如需补充信息、稍后重试、替代路径或人工协助，先说明原因并取得用户确认；"
            "处理完成后回归父流程或按主流程终止条件结束。"
        )

        scene_desc = sc["scene_description"]
        node_short = _derive_node_short_name(node_id, node_name, node_key_info=node_key_info)
        scene_short = _scene_short_for_title(sc, scene_description=scene_desc)
        edge_title = _compose_edge_sop_title(
            node_short,
            scene_short,
            scene_description=scene_desc,
        )
        journey_rec: Dict[str, Any] = {
            "sop_id": edge_id,
            "sop_type": "edge",
            "parent_sop_id": main_sop_id,
            "parent_node_id": node_id,
            "sop_title": edge_title,
            "sop_description": (
                f"（Parlant / Edge）单节点边缘 Journey：{scene_desc}。"
                f"目的：在主干节点「{node_name}」上当出现该可判定边缘意图时，执行最小必要处置并回归主流程。"
                f"用于局部 guideline 补丁与运行时兜底。"
            ),
            "is_edge_case": True,
            "priority": 1,
            "trigger_conditions": [],
            "sop_states": [
                {
                    "state_id": f"{edge_id}_state_000",
                    "state_name": "边缘场景处理",
                    "state_type": "chat",
                    "instruction": instruction,
                    "description": (
                        "Parlant Chat State：单态收敛边缘处理；完成安抚/选项/记录后必须回归父 journey。"
                    ),
                    "exit_condition": "用户已确认下一步选择，或用户情绪已平复并表示可以继续",
                    "exit_condition_examples": [
                        "用户说：好的，我选第一个",
                        "用户说：没问题了，继续吧",
                        "用户确认理解并同意继续",
                    ],
                    "is_end_state": True,
                    "return_to_parent": True,
                }
            ],
            "fallback_source": "predefined_scenarios" if is_fallback else None,
            "fallback_warning": "此边缘SOP基于预定义场景类型生成，未根据业务特点定制" if is_fallback else None,
        }
        if (
            step6_cfg.get("edge_enrich", True)
            and child_sop_cfg.get("edge_enrich_enabled", True)
            and orchestrator
        ):
            journey_rec = await enrich_edge_journey_via_llm(
                journey=journey_rec,
                orchestrator=orchestrator,
                business_desc=business_desc,
                business_scenario=business_scenario,
                node_id=str(node_id),
                node_name=str(node_name),
                scene_description=str(scene_desc),
                deep_research_snippet=node_dr_snippet,
                node_clarification=_extract_node_specific_clarification_context(
                    clarification_answers_text,
                    node_id=str(node_id),
                    node_name=str(node_name),
                ),
            )
        journey_rec = postprocess_edge_journey_record(journey_rec, pipeline_context=pipe)
        bp_edge_conditions = []
        if isinstance(blueprint_entry, dict):
            bp_edge_conditions = [
                str(x).strip()
                for x in _ensure_list(blueprint_entry.get("edge_activation_conditions"))
                if str(x).strip()
            ]
        edge_conditions = bp_edge_conditions or [f"在主干节点「{node_name}」上检测到边缘意图：{scene_desc}"]
        prescribed_edge = edge_conditions[0] if edge_conditions else ""
        ctx = dict(pipe)
        if node_dr_snippet and not ctx.get("step6_deep_research_results"):
            ctx["step6_deep_research_results"] = node_dr_snippet
        act_cfg = activation_cfg if isinstance(activation_cfg, dict) else {}
        await finalize_child_journey_with_activation(
            journey=journey_rec,
            sop_data={
                "journey_conditions": [prescribed_edge] if prescribed_edge else edge_conditions,
                "journey_activation_trigger_examples": trigger_examples,
            },
            journey_type="edge",
            orchestrator=orchestrator,
            context=ctx,
            activation_cfg=act_cfg,
            node_id=str(node_id),
            node_name=str(node_name),
            node_key_info=node_key_info,
            business_desc=business_desc,
            business_scenario=business_scenario,
            parent_state_id=str(node_id),
            parent_state_summary=str(node_name) or node_key_info,
            primary_language=str(ctx.get("primary_language") or "zh-CN"),
            scene_description=str(scene_desc),
            conditions_fallback_primary=(
                f"在[{node_name}]节点出现与「{scene_desc}」一致的边缘场景，需优先处置后再回归主流程"
            ),
            min_conditions=1,
            prescribed_activation_condition=prescribed_edge,
            prescribed_trigger_examples=trigger_examples,
        )
        if isinstance(blueprint_entry, dict):
            journey_rec["parent_child_relation"] = str(blueprint_entry.get("parent_child_relation") or "")
            journey_rec["split_decision_reason"] = str(blueprint_entry.get("split_decision_reason") or "")
        journey_rec["sop_title"] = edge_title
        pj = journey_rec.get("parlant_journey")
        if isinstance(pj, dict):
            pj["title"] = edge_title
        items.append(journey_rec)
    return items, is_fallback


async def step6_edge_cases_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 6(v2): edge case SOP mining started")

    output_dir = Path(context.get("output_dir", "./output/step6_edge_cases"))
    output_dir.mkdir(parents=True, exist_ok=True)

    # pipeline step 开关检查（system_config.yaml pipeline_steps.step6_edge_cases）
    _raw_ctx_cfg = context.get("config") or {}
    _raw_orch_cfg = getattr(orchestrator, "config", {}) or {}
    _skip_sys = (
        (_raw_ctx_cfg.get("system_config") if isinstance(_raw_ctx_cfg, dict) else {})
        or (_raw_ctx_cfg if isinstance(_raw_ctx_cfg, dict) else {})
        or (_raw_orch_cfg.get("system_config") if isinstance(_raw_orch_cfg, dict) else {})
        or (_raw_orch_cfg if isinstance(_raw_orch_cfg, dict) else {})
        or {}
    )
    from ..utils.pipeline_steps import is_step_enabled as _is_step_enabled
    from ..utils.pipeline_steps import write_step6_skipped_outputs as _write_step6_skipped
    if not _is_step_enabled(_skip_sys, 6):
        logger.info("Step6 skipped (pipeline_steps.step6_edge_cases.enabled=false)")
        return _write_step6_skipped(output_dir=output_dir)

    log_dir = Path(context.get("step_log_dir", output_dir / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    msg_dir = Path(context.get("step_message_archive_dir", output_dir / "message_archive"))
    msg_dir.mkdir(parents=True, exist_ok=True)
    step_log_file = log_dir / "step6_edge_cases.log"
    archive_file = msg_dir / "step6_edge_cases_messages.jsonl"

    def _append_log(msg: str):
        with open(step_log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] {msg}\n")

    def _append_archive(event: str, payload: dict):
        with open(archive_file, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "ts": datetime.now().isoformat(),
                        "event": event,
                        "payload": payload,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    _append_log("Step6 started")

    try:
        main_backbone = context.get("main_sop_backbone", {}) or {}
        if not main_backbone:
            # 兼容从中间步骤启动：回读 Step2 产物
            output_base_dir = Path(context.get("output_base_dir", "./output"))
            candidates = [
                output_base_dir / "step2_requirement_clarification" / "result.json",
                output_base_dir / "step2_objective_alignment_main_sop" / "main_sop_backbone.json",
                output_base_dir / "step2_objective_alignment_main_sop" / "step2_main_sop_backbone.json",
                output_base_dir / "dimension_analysis" / "main_sop_backbone.json",
            ]
            for p in candidates:
                if p.exists():
                    try:
                        main_backbone = json.loads(p.read_text(encoding="utf-8"))
                        _append_log(f"Loaded main_sop_backbone from file: {p}")
                        break
                    except Exception:
                        _append_log(f"Failed to load backbone from: {p}")
        nodes = main_backbone.get("main_sop_nodes", []) or []
        main_nodes_by_id = {
            str(n.get("node_id", "")).strip(): n
            for n in nodes
            if isinstance(n, dict) and str(n.get("node_id", "")).strip()
        }
        _append_archive("input_loaded", {"node_count": len(nodes)})
        if not nodes:
            raise ValueError("Step6 requires main_sop_backbone.main_sop_nodes from Step2")

        # Step6 应基于 Step5 子SOP结果派生边缘场景；仅处理 Step5 实际生成分支的节点。
        step5_dir = output_dir.parent / "step5_branch_sop_parallel"
        step5_active_node_ids: List[str] = []
        if step5_dir.exists():
            for p in sorted(step5_dir.rglob("step5_journeys_*.json")):
                node_id = p.stem.removeprefix("step5_journeys_").strip()
                if not node_id:
                    continue
                data = None
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if isinstance(data, dict) and (data.get("skipped_by_model") is True or data.get("skipped") is True):
                    continue
                step5_active_node_ids.append(node_id)
        step5_active_node_ids = sorted(list(set(step5_active_node_ids)))
        if step5_active_node_ids:
            filtered_nodes: List[Dict[str, Any]] = []
            for node_id in step5_active_node_ids:
                node = main_nodes_by_id.get(node_id)
                if node:
                    filtered_nodes.append(node)
            if filtered_nodes:
                nodes = filtered_nodes
                _append_log(
                    f"Step6 narrowed nodes by Step5 active branches: {len(nodes)} nodes ({', '.join(step5_active_node_ids)})"
                )

        # 蓝图 needs_edge：并集主节点（支持「无 branch 仍需边缘子流程」）
        output_base_dir_bp = output_dir.parent.resolve()
        step3_dir_for_bp = output_base_dir_bp / "step3_global_rules_and_glossary"
        rc = context.get("config") or {}
        ro = getattr(orchestrator, "config", {}) or {}
        sys_for_bp = (
            (rc.get("system_config") if isinstance(rc, dict) else {})
            or (rc if isinstance(rc, dict) else {})
            or (ro.get("system_config") if isinstance(ro, dict) else {})
            or (ro if isinstance(ro, dict) else {})
            or {}
        )
        bp_enabled = bool((sys_for_bp.get("child_journey_blueprint", {}) or {}).get("enabled", True))
        bp_doc_step6 = load_child_journey_blueprint(step3_dir_for_bp) if bp_enabled else None
        edge_blueprint_ids: List[str] = []
        edge_blueprints_by_id: Dict[str, Any] = {}
        if isinstance(bp_doc_step6, dict):
            for item in bp_doc_step6.get("nodes") or []:
                if not isinstance(item, dict):
                    continue
                nid_all = str(item.get("node_id") or "").strip()
                if nid_all:
                    edge_blueprints_by_id[nid_all] = item
                if item.get("needs_edge") is not True:
                    continue
                if nid_all and nid_all != "node_005":
                    edge_blueprint_ids.append(nid_all)
        edge_blueprint_ids = sorted(set(edge_blueprint_ids))
        if edge_blueprint_ids:
            have_ids = {str(n.get("node_id", "")).strip() for n in nodes if isinstance(n, dict)}
            merged_extra: List[Dict[str, Any]] = []
            for nid in edge_blueprint_ids:
                if nid in main_nodes_by_id and nid not in have_ids:
                    merged_extra.append(main_nodes_by_id[nid])
                    have_ids.add(nid)
            if merged_extra:
                nodes = list(nodes) + merged_extra
                _append_log(
                    f"Step6 expanded nodes by blueprint needs_edge: +{len(merged_extra)} ({', '.join(edge_blueprint_ids)})"
                )

        # Debug模式下只处理前2个节点
        debug_mode = context.get("debug_mode", False)
        if debug_mode:
            nodes = nodes[:2]
            logger.info(f"Debug模式：只处理前 {len(nodes)} 个节点的边缘场景")
            _append_log(f"Debug mode: processing only {len(nodes)} nodes")

        main_sop_id = main_backbone.get("sop_id", "main_sop_backbone_v2")
        business_desc = context.get("business_desc", "")
        business_scenario = context.get("business_scenario", "") or ""
        output_base_dir = Path(context.get("output_base_dir", "./output"))
        step1_main_sop_md = output_base_dir / "step1_objective_alignment_main_sop" / "main_sop.md"
        main_sop_markdown = ""
        if step1_main_sop_md.exists():
            try:
                main_sop_markdown = step1_main_sop_md.read_text(encoding="utf-8")
            except Exception:
                main_sop_markdown = ""
        step2_answers_json = output_base_dir / "step2_requirement_clarification" / "step2_clarification_answers.json"
        clarification_answers_text = ""
        if step2_answers_json.exists():
            try:
                clarification_answers_text = step2_answers_json.read_text(encoding="utf-8")
            except Exception:
                clarification_answers_text = ""

        step6_deep_research_results = ""
        deep_research_tool = (
            orchestrator.get_tool("deep_research")
            if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
            else None
        )
        if deep_research_tool is not None:
            try:
                dr_query = (
                    "请基于主SOP、澄清问答与二级分支处理摘要，提炼每个主节点常见边缘场景，"
                    "并给出可判定触发条件与合规处理建议。"
                    f" 业务描述={business_desc}; 场景={business_scenario or 'N/A'}; "
                    f"主SOP摘要={(main_sop_markdown or 'N/A')[:500]}; "
                    f"澄清答案摘要={(clarification_answers_text or 'N/A')[:500]}"
                )
                step6_deep_research_results = str(
                    await deep_research_tool.search(
                        dr_query,
                        audit_output_dir=str(output_dir),
                        caller_agent="Step6_EdgeCases",
                        query_tag="step6_edge_injected_knowledge",
                    )
                )
            except Exception as e:
                logger.warning(f"Step6 deep research failed: {e}")
        
        raw_ctx_cfg = context.get("config") or {}
        raw_orch_cfg = getattr(orchestrator, "config", {}) or {}
        sys_cfg = (
            (raw_ctx_cfg.get("system_config") if isinstance(raw_ctx_cfg, dict) else {})
            or (raw_ctx_cfg if isinstance(raw_ctx_cfg, dict) else {})
            or (raw_orch_cfg.get("system_config") if isinstance(raw_orch_cfg, dict) else {})
            or (raw_orch_cfg if isinstance(raw_orch_cfg, dict) else {})
            or {}
        )
        step6_cfg = resolve_step6_edge_cfg(context)
        max_parallel = int(step6_cfg.get("max_parallel_edge_cases") or 1)
        max_edge_cases_per_node = int(step6_cfg.get("max_edge_cases_per_node") or 1)
        soft_quota_policy = (sys_cfg.get("soft_quota_policy", {}) or {})
        child_act_cfg = dict(sys_cfg.get("child_journey_activation") or {})
        pipeline_ctx = dict(context)
        pipeline_ctx["step6_edge_cfg"] = step6_cfg
        if step6_deep_research_results:
            pipeline_ctx["step6_deep_research_results"] = step6_deep_research_results
        sem = asyncio.Semaphore(max(1, max_parallel))
        logger.info(
            "Step6 edge mining: parallel=%s, per_node=%s, edge_dr_mode=%s, "
            "prefer_blueprint=%s, skip_llm_no_edge=%s, edge_enrich=%s",
            max_parallel,
            max_edge_cases_per_node,
            step6_cfg.get("edge_deep_research_mode"),
            step6_cfg.get("prefer_blueprint_scenarios"),
            step6_cfg.get("skip_scenario_llm_when_no_blueprint_edge"),
            step6_cfg.get("edge_enrich"),
        )
        _append_log(
            f"Parallel edge case limit={max_parallel}, max_edge_cases_per_node={max_edge_cases_per_node}, "
            f"edge_dr_mode={step6_cfg.get('edge_deep_research_mode')}"
        )

        audit_dr_edge_dir = str(output_dir / "child_sop_dr_edge")

        async def _run(node: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
            async with sem:
                return await _build_edge_case_for_node(
                    node=node, 
                    main_sop_id=main_sop_id, 
                    business_desc=business_desc,
                    orchestrator=orchestrator,
                    use_agent_fallback=True,
                    business_scenario=business_scenario,
                    main_sop_markdown=main_sop_markdown,
                    clarification_answers_text=clarification_answers_text,
                    deep_research_results=step6_deep_research_results,
                    max_edge_cases_per_node=max_edge_cases_per_node,
                    blueprint_entry=edge_blueprints_by_id.get(str(node.get("node_id") or "").strip()),
                    pipeline_context=pipeline_ctx,
                    activation_cfg=child_act_cfg,
                    audit_dr_dir=audit_dr_edge_dir,
                )

        grouped = await asyncio.gather(*[_run(n) for n in nodes], return_exceptions=True)
        edge_case_sops: List[Dict[str, Any]] = []
        errors: List[str] = []
        fallback_count = 0
        skipped_by_model_count = 0
        for g in grouped:
            if isinstance(g, Exception):
                errors.append(str(g))
            else:
                sops, is_fallback = g
                edge_case_sops.extend(sops)
                if is_fallback:
                    fallback_count += 1
                # 检查是否被模型跳过（返回空数组）
                if len(sops) == 0 and not is_fallback:
                    skipped_by_model_count += 1
        
        if skipped_by_model_count > 0:
            logger.info(f"【模型决策】共{skipped_by_model_count}个节点被模型判断为没有边缘场景")
            _append_log(f"MODEL_DECISION: {skipped_by_model_count} nodes skipped by model (no edge cases)")
        
        if fallback_count > 0:
            logger.warning(f"【FALLBACK】Step6有{fallback_count}/{len(nodes)}个节点使用了预定义边缘场景")
            _append_log(f"FALLBACK: {fallback_count}/{len(nodes)} nodes used predefined scenarios")

        # 全局 edge 数量软阈值裁剪
        edge_quota_cfg = {
            **get_quota_config(soft_quota_policy, "edge_total"),
            "max_backstop": 0,
            "minimum_keep": 0,
        }
        pre_quota_edge_sops = list(edge_case_sops)
        edge_case_sops, edge_quota_audit = apply_soft_cap_with_backstop(edge_case_sops, edge_quota_cfg)
        edge_case_sops = _protect_priority_edge_cases(edge_case_sops, pre_quota_edge_sops, blueprint_by_id=edge_blueprints_by_id)
        if not edge_case_sops and nodes:
            logger.info("Step6: 无 edge journey 产出（已移除 minimum_edge_guard 硬编码兜底）")
            _append_log("Step6: zero edge journeys after quota (no synthetic guard injected)")
        _append_log(f"Soft quota edge_total audit: {edge_quota_audit}")

        # 启发式去重：读取 Step3 全局 guidelines 的 condition/action 文本
        step3_dir = output_dir.parent / "step3_global_rules_and_glossary"
        global_texts = _load_global_guideline_texts(step3_dir)
        global_set = set(global_texts)

        # 将边缘场景转为局部 guideline 补丁，注入到 Step5 对应 node 的局部 guidelines 文件中
        step5_dir = output_dir.parent / "step5_branch_sop_parallel"
        injected = 0
        deduped = 0
        skipped_by_global_dedupe = 0
        minimum_edge_guideline_injection = int((soft_quota_policy or {}).get("minimum_edge_guideline_injection", 1) or 1)
        for node in nodes:
            node_id = node.get("node_id", "node_unknown")
            guideline_files = sorted([p for p in step5_dir.rglob(f"step5_guidelines_{node_id}.json") if p.is_file()])
            if not guideline_files:
                continue
            gf = guideline_files[0]
            try:
                gdata = json.loads(gf.read_text(encoding="utf-8"))
            except Exception:
                try:
                    from json_repair import repair_json as _rj

                    gdata = _rj(gf.read_text(encoding="utf-8"), return_objects=True)
                except Exception:
                    errors.append(f"failed_to_load_guidelines: {gf}")
                    continue
            if not isinstance(gdata, dict):
                continue
            gl = gdata.get("sop_scoped_guidelines") or []
            if not isinstance(gl, list):
                gl = []

            existing_ids = {x.get("guideline_id") for x in gl if isinstance(x, dict)}

            # 从 edge_case_sops 中取该 node 的 edge 场景，转成 sop_only guideline
            node_edges = [e for e in edge_case_sops if isinstance(e, dict) and e.get("parent_node_id") == node_id]
            edge_node_gl_quota = {
                **get_quota_config(soft_quota_policy, "edge_node_guidelines"),
                "max_backstop": 0,
                "minimum_keep": 0,
            }
            node_edges, edge_node_quota_audit = apply_soft_cap_with_backstop(node_edges, edge_node_gl_quota)
            if edge_node_quota_audit.get("enabled"):
                _append_log(f"Soft quota edge_node_guidelines node={node_id}: {edge_node_quota_audit}")
            injected_this_node = 0
            for e in node_edges:
                scene = str(e.get("sop_title") or e.get("sop_description") or "")
                gid = f"edge_{node_id}_{e.get('sop_id')}_guideline_001"
                if gid in existing_ids:
                    deduped += 1
                    continue
                candidate = {
                    "guideline_id": gid,
                    "scope": "sop_only",
                    "condition": f"在分支流程中触发边缘场景：{scene}",
                    "action": "使用边缘场景处理策略：先同理/安抚→给出合规选项→回归主流程；避免新增与全局重复规则。",
                    "priority": 1,
                    "composition_mode": "FLUID",
                    "bind_canned_response_ids": [],
                    "bind_observation_ids": [],
                    "exclusions": [],
                    "dependencies": [],
                    "source_sop_id": str(e.get("sop_id") or ""),
                    "source_node_id": node_id,
                    "source_node_name": str(node.get("node_name") or node_id),
                }
                candidate = ensure_guideline_description(candidate)

                # 启发式去重：若与全局 condition/action 完全一致（规范化后），跳过注入
                c_norm = _norm_text(str(candidate.get("condition", "")))
                a_norm = _norm_text(str(candidate.get("action", "")))
                if (c_norm and c_norm in global_set) or (a_norm and a_norm in global_set):
                    skipped_by_global_dedupe += 1
                    continue

                gl.append(candidate)
                existing_ids.add(gid)
                injected += 1
                injected_this_node += 1

            if node_edges and injected_this_node < minimum_edge_guideline_injection:
                logger.info(
                    "Step6: node %s 有 edge 但未注入 guideline（已移除 minimum_edge_guideline_guard 模板）",
                    node_id,
                )

            gdata["sop_scoped_guidelines"] = gl
            gdata = normalize_sop_guidelines_payload(gdata)
            gf.write_text(json.dumps(gdata, ensure_ascii=False, indent=2), encoding="utf-8")

        supplementary_rules = {
            "generated_at": datetime.now().isoformat(),
            "note": "Step6 edge cases are injected into Step5 local guidelines (sop_only). This file is trace metadata.",
            "injected_guidelines": injected,
            "deduped_existing": deduped,
            "skipped_by_global_dedupe": skipped_by_global_dedupe,
            "skipped_by_model_count": skipped_by_model_count,
            "soft_quota_edge_total_audit": edge_quota_audit,
        }

        validation_report = {
            "generated_at": datetime.now().isoformat(),
            "node_count": len(nodes),
            "edge_sop_count": len(edge_case_sops),
            "one_scene_one_sop": True,
            "errors": errors,
            "passed": len(errors) == 0,
            "model_decision_info": {
                "nodes_skipped_by_model": skipped_by_model_count,
                "total_nodes": len(nodes),
            },
            "fallback_info": {
                "nodes_with_fallback": fallback_count,
                "total_nodes": len(nodes),
                "fallback_source": "predefined_scenarios" if fallback_count > 0 else None,
            },
        }
        
        if skipped_by_model_count > 0:
            validation_report["model_decision_note"] = f"有{skipped_by_model_count}个节点被模型判断为没有边缘场景，这是正常的模型决策"
        
        if fallback_count > 0:
            validation_report["fallback_warning"] = f"有{fallback_count}个节点的边缘场景使用了预定义模板，未根据业务特点定制"

        write_json(edge_case_sops, str(output_dir / "step6_edge_case_sops.json"))
        write_json(supplementary_rules, str(output_dir / "step6_supplementary_rules.json"))
        write_json(validation_report, str(output_dir / "step6_validation_report.json"))
        _append_archive(
            "output_written",
            {
                "edge_sop_count": len(edge_case_sops),
                "passed": validation_report["passed"],
                "errors": len(errors),
                "skipped_by_model": skipped_by_model_count,
            },
        )

        context["step6_edge_case_sops"] = edge_case_sops
        context["step6_supplementary_rules"] = supplementary_rules

        # Step6 合规门控（最小）：确保 Step5 注入后的 guidelines 文件仍为合法 JSON
        await orchestrator.initialize_agent(agent_type="ComplianceCheckAgent", agent_name="ComplianceCheckAgent")
        step5_dir = output_dir.parent / "step5_branch_sop_parallel"
        changed_guidelines = sorted([p for p in step5_dir.rglob("step5_guidelines_*.json") if p.is_file()])
        compliance_ctx = {
            "stage": "step6_edge_cases",
            "output_dir": str(output_dir),
            "step_num": context.get("step_num"),
            "files": [str(output_dir / "step6_edge_case_sops.json")] + [str(p) for p in changed_guidelines],
        }
        compliance_res = await orchestrator.execute_agent(
            agent_name="ComplianceCheckAgent",
            task="对 Step6 边缘场景产物与注入后的局部 guidelines 做门控校验，不通过则终止",
            context=compliance_ctx,
        )
        from ..utils.compliance_gate import enforce_compliance_gate, sys_cfg_from_context

        enforce_compliance_gate(
            compliance_res if isinstance(compliance_res, dict) else None,
            stage="step6_edge_cases",
            sys_cfg=sys_cfg_from_context(context, orchestrator),
            context=context,
        )

        _append_log("Step6 completed")
        return {
            "step6_edge_case_sops": edge_case_sops,
            "step6_supplementary_rules": supplementary_rules,
            "step6_deep_research_results": (step6_deep_research_results or "")[:12000],
            "output_files": [
                "step6_edge_case_sops.json",
                "step6_supplementary_rules.json",
                "step6_validation_report.json",
                *(_ensure_list((compliance_res or {}).get("output_files")) if isinstance(compliance_res, dict) else []),
            ],
            "metadata": {
                "edge_sop_count": len(edge_case_sops),
                "parallel_limit": max_parallel,
                "errors": len(errors),
                "skipped_by_model_count": skipped_by_model_count,
            },
        }
    except Exception as e:
        _append_log(f"Step6 failed: {type(e).__name__}: {e}")
        _append_archive(
            "error",
            {"error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()},
        )
        raise

