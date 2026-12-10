"""Branch journey state instruction 收敛：对齐 Parlant chat_state 语义。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from .sentence_shape import looks_truncated_sentence

_DEFAULT_MAX_INSTRUCTION_CHARS = 72
_DEFAULT_MAX_DESCRIPTION_CHARS = 160

_TOOL_VAR_PATTERNS = (
    # 仅剥离"基于/运用/使用/调用 xxx_tool/_retriever"式机器引用——
    # 工具后缀必须存在且为 ASCII 标识符，否则中文正常动宾（"使用双因素认证"）会被误吃（§24 R2-F1）
    re.compile(r"(?:基于|运用|使用|调用)\s*[A-Za-z0-9_]+(?:_retriever|_tool)(?:\s*获取)?[^，。；]*", re.I),
    re.compile(r"\b\w+(_retriever|_tool)\b", re.I),
    # 仅剥离"写入/更新/设置 xxx 变量|标记"式变量操作——变量/标记后缀必须存在
    re.compile(r"(写入|更新|设置)\s*[`']?[A-Za-z0-9_]+[`']?\s*(?:变量|标记)", re.I),
    re.compile(r"\b(customer_need_direction|risk_disclaimer_played|cooling_off_explained|escalation_triggered)\b", re.I),
    re.compile(r"[：:]\s*区分[^。；]+", re.I),
)

_STEP_ENUM_RE = re.compile(
    r"(首先|然后|接着|其次|再次|最后|同步|同时)[，,]?"
)
_ACTION_DETAIL_RE = re.compile(
    r"(?:询问|告知|说明|引导|提示|查询|核对|确认|记录|展示|播报|"
    r"转接|提交|执行|等待|读取|填写|选择|点击|完成信号|完成标准)"
)
_CONDITION_NARRATIVE_RE = re.compile(
    r"^(?:若|如果|如|当|客户(?:表示|回复|选择|拒绝|要求)|"
    r"用户(?:表示|回复|选择|拒绝|要求)|系统(?:显示|返回|检测))"
)


def resolve_main_instruction_policy(cfg: Dict[str, Any]) -> Dict[str, Any]:
    block = (cfg or {}).get("main_instruction_policy") or {}
    if not isinstance(block, dict):
        block = {}
    # §24 A4：主 journey instruction 契约升级为「完整句、吸收全部动作要点与信息项」，
    # 默认上限 48→200 且不再强制单句——完整性优先于简短，半句截断视为缺陷（step8 判红）。
    return {
        "enabled": bool(block.get("enabled", True)),
        "max_instruction_chars": int(block.get("max_instruction_chars") or 200),
        "max_description_chars": int(block.get("max_description_chars") or 200),
        "move_overflow_to_description": bool(block.get("move_overflow_to_description", True)),
        "strip_tool_and_variable_names": bool(block.get("strip_tool_and_variable_names", True)),
        "prefer_imperative_one_sentence": bool(block.get("prefer_imperative_one_sentence", False)),
    }


def resolve_branch_instruction_policy(pipeline_cfg: Dict[str, Any]) -> Dict[str, Any]:
    block = (pipeline_cfg or {}).get("branch_instruction_policy") or {}
    if not isinstance(block, dict):
        block = {}
    return {
        "enabled": bool(block.get("enabled", True)),
        "max_instruction_chars": int(block.get("max_instruction_chars") or _DEFAULT_MAX_INSTRUCTION_CHARS),
        "max_description_chars": int(block.get("max_description_chars") or _DEFAULT_MAX_DESCRIPTION_CHARS),
        "move_overflow_to_description": bool(block.get("move_overflow_to_description", True)),
        "strip_tool_and_variable_names": bool(block.get("strip_tool_and_variable_names", True)),
        "prefer_imperative_one_sentence": bool(block.get("prefer_imperative_one_sentence", True)),
    }


def _strip_introduces_corruption(original: str, stripped: str) -> bool:
    """剥离产物是否引入了原文没有的残句特征（"。，"/悬空引号/截断句型）。"""
    for marker in ("。，", "，。", "。,"):
        if marker in stripped and marker not in original:
            return True
    for lq, rq in (("‘", "’"), ("“", "”"), ("「", "」")):
        if stripped.count(lq) != stripped.count(rq) and original.count(lq) == original.count(rq):
            return True
    return looks_truncated_sentence(stripped) and not looks_truncated_sentence(original)


def _strip_tool_variable_noise(text: str) -> str:
    out = str(text or "").strip()
    original = out
    for pat in _TOOL_VAR_PATTERNS:
        out = pat.sub("", out)
    out = re.sub(r"\s+", " ", out).strip(" ，,；;")
    # 剥离守卫（§24 R2-F1）：剥离产物若引入新残句/悬空引号，放弃剥离保留原文——
    # 宁可残留少量机器词，也不制造句法损坏。
    # 仅在仍有实质剩余内容时启用守卫；整句皆为机器引用被整体剥离（剩空/纯标点）属预期行为。
    if out != original and out.strip("。！？!?.；; ，,") and _strip_introduces_corruption(original, out):
        return original
    return out


def _first_sentence_clauses(text: str, *, max_chars: int) -> str:
    """保留首个完整句；完整优先于长度——宁可超上限也不产出半句截断（§24 A2/A4）。"""
    t = str(text or "").strip()
    if not t:
        return ""
    for sep in ("。", "；", ";", "\n"):
        if sep in t:
            t = t.split(sep)[0].strip()
            if sep == "。" and t:
                t += "。"  # 保留句号收尾（§24 A4：完整句契约）
            break
    if len(t) > max_chars:
        cut = t[: max_chars - 1]
        fragment = ""
        for sep in ("，", ",", "、", " "):
            idx = cut.rfind(sep)
            if idx >= max(12, max_chars // 2):
                fragment = cut[:idx].strip()
                break
        # 截断守卫：逗号截断产物若是半句（缺谓词/悬空枚举/连接词收尾），
        # 保留完整首句（允许超过 max_chars）——完整句优先级高于长度上限
        if fragment and len(fragment) >= 20 and not looks_truncated_sentence(fragment):
            t = fragment
    return t


def simplify_parlant_instruction(
    instruction: str,
    description: str = "",
    *,
    max_instruction_chars: int = _DEFAULT_MAX_INSTRUCTION_CHARS,
    max_description_chars: int = _DEFAULT_MAX_DESCRIPTION_CHARS,
    strip_tool_and_variable_names: bool = True,
    move_overflow_to_description: bool = True,
) -> Tuple[str, str]:
    """
    Parlant chat_state：instruction = 本态要执行的简短动作；长解释放入 description。
    """
    instr = str(instruction or "").strip()
    desc = str(description or "").strip()
    if strip_tool_and_variable_names:
        instr = _strip_tool_variable_noise(instr)
    overflow = ""
    if len(instr) > max_instruction_chars:
        kept = _first_sentence_clauses(instr, max_chars=max_instruction_chars)
        if kept and instr.startswith(kept):
            overflow = instr[len(kept) :].strip(" 。；;")
        else:
            overflow = instr[max_instruction_chars:].strip()
        instr = kept
    if not instr and description:
        instr = _first_sentence_clauses(description, max_chars=max_instruction_chars)
        overflow = description[len(instr) :].strip() if len(description) > len(instr) else ""
    if move_overflow_to_description and overflow:
        desc = f"{overflow} {desc}".strip() if desc else overflow
    if desc and len(desc) > max_description_chars:
        desc = desc[: max_description_chars - 1].rstrip() + "…"
    if len(instr) > max_instruction_chars:
        # 完整句守卫：只在句边界切分，禁止字符级暴力截断；单句超长则整句保留（§24 A2）
        boundary = max(
            instr.rfind("。", 0, max_instruction_chars),
            instr.rfind("；", 0, max_instruction_chars),
        )
        if boundary >= max(20, max_instruction_chars // 2):
            overflow_tail = instr[boundary + 1 :].strip()
            instr = instr[: boundary + 1].rstrip()
            if move_overflow_to_description and overflow_tail:
                desc = f"{overflow_tail} {desc}".strip() if desc else overflow_tail
    return instr, desc


def _detailed_main_instruction(
    instruction: str,
    node_key_info: str,
    *,
    max_chars: int,
) -> str:
    base = str(instruction or "").strip()
    if not base:
        base = _first_sentence_clauses(node_key_info, max_chars=max_chars)
    clauses = [base] if base else []
    compact = re.sub(r"\s+", "", base)
    for raw_clause in re.split(r"[；;。\n]+", str(node_key_info or "")):
        clause = raw_clause.strip(" ，,")
        if (
            not clause
            or _CONDITION_NARRATIVE_RE.match(clause)
            or not _ACTION_DETAIL_RE.search(clause)
        ):
            continue
        compact_clause = re.sub(r"\s+", "", clause)
        if not compact_clause or compact_clause in compact or compact in compact_clause:
            continue
        candidate = "；".join([*clauses, clause])
        if len(candidate) > max_chars:
            continue
        clauses.append(clause)
        compact += compact_clause
        if len(clauses) >= 3:
            break
    return "；".join(clauses).strip()


def polish_branch_sop_states(
    states: List[Dict[str, Any]],
    *,
    policy: Dict[str, Any] | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    cfg = resolve_branch_instruction_policy(policy or {})
    if not cfg.get("enabled"):
        return states, []
    patches: List[str] = []
    out: List[Dict[str, Any]] = []
    max_i = int(cfg["max_instruction_chars"])
    max_d = int(cfg["max_description_chars"])
    for st in states:
        if not isinstance(st, dict):
            continue
        row = dict(st)
        if (
            str(row.get("hierarchy_kind") or "").strip().lower()
            == "source_completion"
        ):
            full_instruction = str(
                row.get("node_key_info") or row.get("instruction") or ""
            ).strip()
            if full_instruction:
                if str(row.get("instruction") or "") != full_instruction:
                    patches.append(
                        f"{row.get('state_id')}:instruction "
                        f"{len(str(row.get('instruction') or ''))}→{len(full_instruction)}"
                    )
                row["instruction"] = full_instruction
            out.append(row)
            continue
        old_i = str(row.get("instruction") or "")
        old_d = str(row.get("description") or "")
        new_i, new_d = simplify_parlant_instruction(
            old_i,
            old_d,
            max_instruction_chars=max_i,
            max_description_chars=max_d,
            strip_tool_and_variable_names=bool(cfg["strip_tool_and_variable_names"]),
            move_overflow_to_description=bool(cfg["move_overflow_to_description"]),
        )
        if new_i != old_i or new_d != old_d:
            patches.append(
                f"{row.get('state_id')}:instruction {len(old_i)}→{len(new_i)}"
            )
        row["instruction"] = new_i
        if new_d:
            row["description"] = new_d
        elif "description" in row and not new_d:
            row.pop("description", None)
        out.append(row)
    return out, patches


def polish_main_sop_states(
    states: List[Dict[str, Any]],
    *,
    policy: Dict[str, Any] | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """主 journey：instruction 仅保留单节点目标句，细则沉入 description（由 guideline/observation 承接）。"""
    cfg = resolve_main_instruction_policy(policy or {})
    if not cfg.get("enabled"):
        return states, []
    patches: List[str] = []
    out: List[Dict[str, Any]] = []
    max_i = int(cfg["max_instruction_chars"])
    max_d = int(cfg["max_description_chars"])
    for st in states:
        if not isinstance(st, dict):
            continue
        row = dict(st)
        if (
            str(row.get("hierarchy_kind") or "").strip().lower()
            == "source_completion"
        ):
            full_instruction = str(
                row.get("node_key_info") or row.get("instruction") or ""
            ).strip()
            if full_instruction:
                if str(row.get("instruction") or "") != full_instruction:
                    patches.append(
                        f"{row.get('state_id')}:instruction "
                        f"{len(str(row.get('instruction') or ''))}→{len(full_instruction)}"
                    )
                row["instruction"] = full_instruction
            out.append(row)
            continue
        old_i = str(row.get("instruction") or "")
        old_d = str(row.get("description") or "")
        scripts = (
            ((row.get("metadata") or {}).get("source_contract") or {}).get("fixed_scripts")
            or []
        )
        if scripts and all(str(script) in old_i for script in scripts):
            out.append(row)
            continue
        hierarchy_kind = str(row.get("hierarchy_kind") or "").strip().lower()
        if hierarchy_kind:
            old_i = _detailed_main_instruction(
                old_i,
                str(row.get("node_key_info") or ""),
                max_chars=max_i,
            )
        new_i, new_d = simplify_parlant_instruction(
            old_i,
            old_d,
            max_instruction_chars=max_i,
            max_description_chars=max_d,
            strip_tool_and_variable_names=bool(cfg["strip_tool_and_variable_names"]),
            move_overflow_to_description=bool(cfg["move_overflow_to_description"]),
        )
        if cfg.get("prefer_imperative_one_sentence") and new_i:
            for sep in ("，然后", "；", "并且", "同时", "接着"):
                if sep in new_i:
                    head = new_i.split(sep, 1)[0].strip()
                    tail = new_i.split(sep, 1)[1].strip()
                    if head and len(head) <= max_i:
                        new_i = head
                        if tail:
                            new_d = f"{tail} {new_d}".strip() if new_d else tail
                    break
        if new_i != old_i or new_d != old_d:
            patches.append(f"{row.get('state_id')}:instruction {len(old_i)}→{len(new_i)}")
        row["instruction"] = new_i
        if new_d:
            row["description"] = new_d
        elif "description" in row and not new_d:
            row.pop("description", None)
        out.append(row)
    return out, patches


def clamp_branch_sop_state_count(
    states: List[Dict[str, Any]],
    *,
    max_states: int,
    min_states: int = 3,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    子 journey state 数超蓝图上限时裁剪（保留 entry + exit，截断中间态并连续重编号）。
    避免 Step5 合规 step5_journey_state_count_out_of_range 导致线上 500。
    """
    notes: List[str] = []
    rows = [dict(s) for s in states if isinstance(s, dict)]
    n = len(rows)
    if n <= max_states:
        return rows, notes
    if n < min_states:
        return rows, notes

    entry = rows[0]
    end_idx = n - 1
    for i, st in enumerate(rows):
        if st.get("is_end_state"):
            end_idx = i
            break
    end = rows[end_idx]
    middle = [st for i, st in enumerate(rows) if i not in (0, end_idx)]
    keep_mid = max(0, max_states - 2)
    trimmed = [entry] + middle[:keep_mid]
    if end_idx != 0:
        trimmed.append(end)
    if len(trimmed) > max_states:
        trimmed = trimmed[:max_states]
        if end_idx != 0 and trimmed[-1].get("state_id") != end.get("state_id"):
            trimmed[-1] = end

    out: List[Dict[str, Any]] = []
    for i, st in enumerate(trimmed):
        row = dict(st)
        row["state_id"] = f"branch_state_{i:03d}"
        out.append(row)
    notes.append(f"clamped_states {n}->{len(out)} max={max_states}")
    return out, notes
