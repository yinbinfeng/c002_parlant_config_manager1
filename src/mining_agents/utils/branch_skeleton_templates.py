"""Blueprint-driven branch skeleton templates (F+B): archetype → states + edges topology."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

ARCHETYPE_INTENT_CLARIFICATION = "intent_clarification"
ARCHETYPE_MULTI_PATH = "multi_path_processing"
ARCHETYPE_GENERIC = "generic"

_VALID_ARCHETYPES = frozenset(
    {ARCHETYPE_INTENT_CLARIFICATION, ARCHETYPE_MULTI_PATH, ARCHETYPE_GENERIC}
)

_FINANCE_SETTLEMENT_MARKERS = (
    "结清",
    "贷款",
    "还款",
    "借据",
    "消费金融",
    "提前结清",
    "电子协议",
    "违约金",
)

_ECOMMERCE_MULTI_PATH_MARKERS = (
    "咨询",
    "投诉",
    "订单",
    "套餐变更",
    "退订",
    "开户",
)


def is_finance_settlement_business(*parts: str) -> bool:
    blob = " ".join(str(p or "").strip() for p in parts)
    return any(m in blob for m in _FINANCE_SETTLEMENT_MARKERS)


def is_ecommerce_multi_path_business(*parts: str) -> bool:
    """是否属于「咨询/投诉/订单」三路径客服场景（才适合 multi_path 硬骨架）。"""
    blob = " ".join(str(p or "").strip() for p in parts)
    if is_finance_settlement_business(blob):
        return False
    return sum(1 for m in _ECOMMERCE_MULTI_PATH_MARKERS if m in blob) >= 2


def business_supports_archetype_skeleton(
    archetype: str,
    *,
    business_desc: str = "",
    business_scenario: str = "",
) -> bool:
    """仅当业务语义与内置原型一致时才允许套硬编码骨架。"""
    archetype = str(archetype or ARCHETYPE_GENERIC).strip()
    if archetype == ARCHETYPE_GENERIC:
        return False
    blob = f"{business_desc} {business_scenario}"
    if archetype == ARCHETYPE_MULTI_PATH:
        return is_ecommerce_multi_path_business(blob)
    if archetype == ARCHETYPE_INTENT_CLARIFICATION:
        # 意图澄清原型偏外呼/泛客服；金融结清场景走 LLM 骨架
        return not is_finance_settlement_business(blob)
    return False


def resolve_use_archetype_skeleton(
    pipeline_cfg: Dict[str, Any],
    *,
    business_desc: str = "",
    business_scenario: str = "",
    branch_archetype: str = ARCHETYPE_GENERIC,
) -> bool:
    """
    branch_skeleton_mode:
      - llm: 始终 LLM 设计拓扑（推荐，不硬编码业务路径）
      - archetype: 始终套内置原型（仅调试/兼容）
      - auto: 仅业务与 archetype 一致时用原型，否则 LLM
    兼容旧键 use_archetype_skeleton=true/false。
    """
    cfg = pipeline_cfg if isinstance(pipeline_cfg, dict) else {}
    mode = str(cfg.get("branch_skeleton_mode") or "").strip().lower()
    if not mode:
        legacy = cfg.get("use_archetype_skeleton")
        if legacy is False:
            mode = "llm"
        elif legacy is True:
            mode = "archetype"
        else:
            mode = "llm"

    if mode == "llm":
        return False
    if mode == "archetype":
        return branch_archetype != ARCHETYPE_GENERIC
    # auto
    return business_supports_archetype_skeleton(
        branch_archetype,
        business_desc=business_desc,
        business_scenario=business_scenario,
    )


def infer_branch_archetype(
    *,
    node_id: str,
    node_name: str = "",
    branch_activation_conditions: Optional[List[str]] = None,
    blueprint_entry: Optional[Dict[str, Any]] = None,
    business_desc: str = "",
    business_scenario: str = "",
) -> str:
    """Resolve branch_archetype from blueprint entry or heuristics (default generic → LLM skeleton)."""
    biz_blob = f"{business_desc} {business_scenario}"
    if isinstance(blueprint_entry, dict):
        raw = str(blueprint_entry.get("branch_archetype") or "").strip()
        if raw in _VALID_ARCHETYPES and raw != ARCHETYPE_GENERIC:
            if business_supports_archetype_skeleton(
                raw,
                business_desc=business_desc,
                business_scenario=business_scenario,
            ):
                return raw
            return ARCHETYPE_GENERIC

    blob = " ".join(branch_activation_conditions or []) + " " + (node_name or "") + " " + biz_blob
    nid = str(node_id or "").strip()

    if is_finance_settlement_business(blob):
        return ARCHETYPE_GENERIC

    if any(k in blob for k in ("分路径", "订单办理", "套餐变更", "退订")) and is_ecommerce_multi_path_business(
        blob
    ):
        return ARCHETYPE_MULTI_PATH
    if any(k in blob for k in ("模糊", "意图澄清", "多意图")) and not is_finance_settlement_business(
        blob
    ):
        return ARCHETYPE_INTENT_CLARIFICATION
    return ARCHETYPE_GENERIC


def _state(
    idx: int,
    *,
    name: str,
    role: str,
    purpose: str,
    is_end: bool = False,
) -> Dict[str, Any]:
    sid = f"branch_state_{idx:03d}"
    row: Dict[str, Any] = {
        "state_id": sid,
        "state_name": name,
        "state_role": role,
        "role_purpose": purpose,
        "is_end_state": is_end,
    }
    if is_end:
        row["return_to_parent"] = True
    return row


def _edge(
    fr: str,
    to: str,
    *,
    kind: str = "happy",
    hint: str,
) -> Dict[str, Any]:
    return {
        "from": fr,
        "to": to,
        "edge_kind": kind,
        "condition_hint": hint,
    }


def build_skeleton_from_archetype(
    archetype: str,
    *,
    node_name: str = "",
    parent_state_id: str = "",
) -> Dict[str, Any]:
    """Build full skeleton dict (states, edges, fork_state_ids) for known archetypes."""
    archetype = str(archetype or ARCHETYPE_GENERIC).strip()
    title_suffix = (node_name or parent_state_id or "分支")[:24]

    if archetype == ARCHETYPE_INTENT_CLARIFICATION:
        s0 = _state(
            0,
            name="意图可判性检查",
            role="gate_intent",
            purpose="判断用户意图是否已可归类；未清晰前不得要求用户重复选择式澄清",
        )
        s1 = _state(
            1,
            name="选择式澄清",
            role="clarify_intent",
            purpose="仅当意图仍模糊时，用选择式提问区分咨询、投诉或订单",
        )
        s2 = _state(
            2,
            name="意图分类深化",
            role="classify_intent",
            purpose="对已明确或澄清后的意图做细分（如投诉敏感词、强绑争议等）",
        )
        s3 = _state(
            3,
            name="输出意图标签",
            role="label_intent",
            purpose="生成标准化意图标签并准备回归主流程",
        )
        s4 = _state(4, name="回归主流程", role="return_parent", purpose="结束子旅程并回挂主节点", is_end=True)
        states = [s0, s1, s2, s3, s4]
        edges = [
            _edge(
                s0["state_id"],
                s1["state_id"],
                hint="用户表述仍模糊，无法归类为咨询、投诉或订单中的任一类",
            ),
            _edge(
                s0["state_id"],
                s2["state_id"],
                hint="用户已能明确表达单一意图类型，或出现可识别关键词",
            ),
            _edge(
                s1["state_id"],
                s2["state_id"],
                hint="用户已完成选择式澄清并指向某一类意图",
            ),
            _edge(
                s2["state_id"],
                s3["state_id"],
                hint="意图细分完成，可输出标准化标签",
            ),
            _edge(
                s3["state_id"],
                s4["state_id"],
                hint="意图标签已确认，可回归主流程下一节点",
            ),
        ]
        return {
            "need_branch": True,
            "branch_archetype": archetype,
            "sop_title": f"{title_suffix}·意图澄清分支",
            "sop_description": (
                "在用户意图模糊或含敏感词时激活：先判清晰/模糊，再澄清或分类，"
                "输出意图标签后回归主流程。禁止在已明确意图后再次做模糊澄清。"
            ),
            "states": states,
            "edges": edges,
            "fork_state_ids": [s0["state_id"]],
        }

    if archetype == ARCHETYPE_MULTI_PATH:
        s0 = _state(0, name="诉求确认", role="confirm_scope", purpose="确认当前诉求范围与信息是否充分")
        s1 = _state(
            1,
            name="意图澄清",
            role="clarify_scope",
            purpose="多意图混合时分离优先处理项",
        )
        s2 = _state(
            2,
            name="路径分叉",
            role="path_fork",
            purpose="按咨询、投诉、订单三类互斥分流",
        )
        s3 = _state(3, name="咨询应答", role="path_consult", purpose="信息查询与合规解答")
        s4 = _state(4, name="投诉受理", role="path_complaint", purpose="工单登记与升级")
        s5 = _state(5, name="订单办理", role="path_order", purpose="订单类操作与复核")
        s6 = _state(6, name="结果归集", role="return_parent", purpose="汇总处理结果并回归主流程", is_end=True)
        states = [s0, s1, s2, s3, s4, s5, s6]
        edges = [
            _edge(s0["state_id"], s1["state_id"], hint="诉求存在多义或需补充关键信息"),
            _edge(s1["state_id"], s2["state_id"], hint="已明确单一业务类型，进入路径分叉"),
            _edge(
                s2["state_id"],
                s3["state_id"],
                hint="用户请求属于信息查询类需求",
            ),
            _edge(
                s2["state_id"],
                s4["state_id"],
                hint="用户表达不满并要求记录投诉工单",
            ),
            _edge(
                s2["state_id"],
                s5["state_id"],
                hint="用户提出套餐变更、开户或退订等订单操作",
            ),
            _edge(s3["state_id"], s6["state_id"], hint="咨询路径处理完成"),
            _edge(s4["state_id"], s6["state_id"], hint="投诉路径处理完成"),
            _edge(s5["state_id"], s6["state_id"], hint="订单路径处理完成"),
        ]
        return {
            "need_branch": True,
            "branch_archetype": archetype,
            "sop_title": f"{title_suffix}·分路径处理",
            "sop_description": (
                "按咨询、投诉、订单互斥分路径处理；各路径独立完成后归集回归主流程，"
                "禁止在并行路径之间横向串联跳转。"
            ),
            "states": states,
            "edges": edges,
            "fork_state_ids": [s2["state_id"]],
        }

    return {
        "need_branch": True,
        "branch_archetype": ARCHETYPE_GENERIC,
        "states": [],
        "edges": [],
        "fork_state_ids": [],
    }


def blueprint_branch_state_roles(blueprint_entry: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    if not isinstance(blueprint_entry, dict):
        return []
    roles = blueprint_entry.get("branch_state_roles")
    if not isinstance(roles, list):
        return []
    out: List[Dict[str, str]] = []
    for item in roles:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("state_id") or "").strip()
        role = str(item.get("role") or "").strip()
        if sid and role:
            out.append({"state_id": sid, "role": role})
    return out
