#!/usr/bin/env python3
"""Business text helpers: dedupe, safety state resolution, placeholder detection."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

GENERIC_PLACEHOLDER_INSTRUCTION = "请按本节点业务目标执行并以用户明确反馈作为完成判定。"
GENERIC_PLACEHOLDER_INSTRUCTION_EN = (
    "Execute this state's business goal and treat explicit customer feedback as the completion signal."
)
DEFAULT_EXIT_CONDITION = "完成当前节点目标并满足进入下一节点的条件"
DEFAULT_EXIT_CONDITION_EN = "Complete this state's goal and satisfy conditions to proceed to the next state."

# Gate 阈值 80；短标签目标远低于该值，避免 raw SOP 长句当节点名。
NODE_DISPLAY_NAME_MAX_LEN = 40
_NODE_SCRIPT_SPLIT_RE = re.compile(
    r"(?:参考话术|话术|示例话术|标准话术)\s*[:：]?",
    re.IGNORECASE,
)
_NODE_LABEL_SUFFIX_RE = re.compile(
    r"(?:\s*(?:话术|示例话术|标准话术|参考话术|触发条件|分支处理|分支条件|子节点|步骤说明|流程说明))+\s*$",
    re.IGNORECASE,
)
_NODE_META_SUFFIX_RE = re.compile(
    r"\s*[（(][^（）()]{0,40}(?:共\d+个子节点|子节点|步骤|阶段|环节|说明|流程)[^（）()]*[）)]\s*$"
)
_NODE_PREFIX_NUM_RE = re.compile(
    r"^\s*(?P<num>\d+(?:\.\d+){1,4}|[一二三四五六七八九十百]+、|"
    r"[（(][一二三四五六七八九十\d]+[）)]|\d+[、.．]\s*)"
)
_KEEP_IN_SHORT_NAME_RE = re.compile(
    r"(?:\d+\s*(?:分钟|小时|天|次|秒)|审计留痕|留痕)"
)
_LEADING_QUANTITY_NAME_RE = re.compile(
    r"^(?P<quantity>\d+(?:[.．]\d+)?\s*(?:分钟|小时|天|次|秒|元|个月|年(?!度)|月(?!份)|周|"
    r"minutes?|hours?|days?|times?|attempts?|years?|months?|weeks?))"
    r"[\s:：-]*(?P<body>.+)$",
    re.IGNORECASE,
)
_LEADING_NUMBERED_NAME_RE = re.compile(
    r"^\d+(?:[.．]\d+)*(?:[\s、.．:：)）\]】-]+)(?P<body>.+)$"
)
_LEADING_COMPACT_NUMBER_RE = re.compile(
    r"^(?P<number>\d+(?:[.．]\d+)*)(?P<body>\D.+)$"
)


def _truncate_display_name(text: str, *, max_len: int) -> str:
    """Shorten Latin labels without leaving a chopped word or parenthesis."""
    if len(text) <= max_len:
        return text
    candidate = text
    # Parenthetical qualifiers are the first thing to drop from compact UI labels.
    without_qualifier = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", candidate).strip()
    if without_qualifier:
        candidate = without_qualifier
    if len(candidate) <= max_len:
        return candidate
    if re.search(r"[A-Za-z]", candidate):
        boundary = candidate[: max_len + 1].rsplit(" ", 1)[0].rstrip(" -/:([")
        if len(boundary) >= max(12, max_len // 2):
            return boundary
    return candidate[: max_len - 1].rstrip(" ，,、；;：:-") + "…"


def normalize_non_numeric_leading_display_name(raw: str) -> str:
    """Ensure a display label does not begin with a digit without losing quantities."""
    text = " ".join(str(raw or "").split()).strip()
    if not text or not text[0].isdigit():
        return text

    quantity_match = _LEADING_QUANTITY_NAME_RE.match(text)
    if quantity_match:
        body = quantity_match.group("body").strip(" ，,、；;：:-")
        quantity = quantity_match.group("quantity").strip()
        return f"{body} ({quantity})" if body else "业务处理"

    numbered_match = _LEADING_NUMBERED_NAME_RE.match(text)
    if numbered_match:
        body = numbered_match.group("body").strip(" ，,、；;：:-")
        return body or "业务处理"

    compact_match = _LEADING_COMPACT_NUMBER_RE.match(text)
    if compact_match:
        body = compact_match.group("body").strip(" ，,、；;：:-")
        number = compact_match.group("number").strip()
        return f"{body} ({number})" if body else "业务处理"

    return "业务处理"


def shorten_node_display_name(
    raw: str,
    *,
    max_len: int = NODE_DISPLAY_NAME_MAX_LEN,
    section_path: str = "",
    keep_section_path_prefix: bool = False,
) -> str:
    """Compress SOP-line node names into short display labels (no script bodies).

    Default strips numeric prefixes and 「若客户…」条件句头，只保留动作/阶段短标签。
    """
    text = " ".join(str(raw or "").split()).strip()
    if not text:
        return ""
    # Drop script tails first — they belong to fixed_scripts / key_info.
    text = _NODE_SCRIPT_SPLIT_RE.split(text, maxsplit=1)[0].strip(" ，,、；;：:")
    # Quoted speech is a script body, not a stage title (avoids 告知客户"亲亲…).
    if re.search(r'[“”「」『』"]', text):
        text = re.split(r'[“”「」『』"]', text, maxsplit=1)[0].strip(" ，,、；;：:")
    # Drop arrow tails: prefer action side when pattern is 「若…则 -> 动作」
    if "->" in text or "→" in text:
        parts = re.split(r"(?:->|→)", text, maxsplit=1)
        left = parts[0].strip()
        right = parts[1].strip() if len(parts) > 1 else ""
        if right and len(right) >= 2:
            text = right
        elif left.startswith(("若", "如果", "当")) and len(left) >= 4:
            text = left
    # Prefer first clause.
    text = re.split(r"[，,。；;：:]", text, maxsplit=1)[0].strip()
    text = re.sub(r"^(?:则|并|且)\s*", "", text).strip()
    dangling_paren = re.search(r"[（(][^）)]*$", text)
    if dangling_paren:
        text = text[: dangling_paren.start()].strip(" ，,、；;：:")
    text = _NODE_META_SUFFIX_RE.sub("", text).strip(" ，,、；;：:")
    text = _NODE_LABEL_SUFFIX_RE.sub("", text).strip(" ，,、；;：:")
    # Strip leading numeric / 若客户 条件头 → 业务短名
    text = _NODE_PREFIX_NUM_RE.sub("", text).strip()
    text = re.sub(
        r"^(?:若|如果|当)(?:客户|用户|访客)?(?:表示|表达|回复|选择|以|为|是)?",
        "",
        text,
    ).strip(" ，,、：:")
    if not text:
        text = "业务处理"
    prefix = str(section_path or "").strip() if keep_section_path_prefix else ""
    if keep_section_path_prefix and not prefix:
        m = _NODE_PREFIX_NUM_RE.match(str(raw or ""))
        if m:
            prefix = m.group("num").strip()
    if keep_section_path_prefix and prefix and not text.startswith(prefix):
        core = _NODE_PREFIX_NUM_RE.sub("", text).strip()
        budget = max(8, max_len - len(prefix) - 1)
        if len(core) > budget:
            core = core[: budget - 1] + "…"
        text = f"{prefix} {core}".strip()
    # Preserve source tokens before deciding the final truncation boundary.
    text = _restore_kept_short_tokens(
        str(raw or ""), text, max_len=max(max_len, len(text))
    )
    if len(text) > max_len:
        text = _restore_kept_short_tokens(
            str(raw or ""),
            _truncate_display_name(text, max_len=max_len),
            max_len=max_len,
        )
    text = normalize_non_numeric_leading_display_name(text)
    if len(text) > max_len:
        text = _truncate_display_name(text, max_len=max_len)
    return text


def _restore_kept_short_tokens(original: str, short: str, *, max_len: int) -> str:
    """Keep quantity digits and terminal keywords that shortening would otherwise drop."""
    text = str(short or "").strip()
    src = " ".join(str(original or "").split())
    if not text:
        return text
    qty = re.match(r"^(\d+)(分钟|小时|天|次|秒)", src)
    if qty and not text.startswith(qty.group(1)) and text.startswith(qty.group(2)):
        text = qty.group(1) + text
    for match in _KEEP_IN_SHORT_NAME_RE.finditer(src):
        token = re.sub(r"\s+", "", match.group(0))
        compact = re.sub(r"\s+", "", text)
        if token and token not in compact:
            if token[0].isdigit():
                text = token + text.lstrip("…")
            elif len(text) + len(token) <= max_len:
                text = text.rstrip("…") + token
            else:
                text = text[: max(1, max_len - len(token))].rstrip("…") + token
    if len(text) > max_len:
        text = text[:max_len]
    return text


def _extract_script_fragments(raw: str) -> List[str]:
    text = str(raw or "")
    parts = _NODE_SCRIPT_SPLIT_RE.split(text, maxsplit=1)
    if len(parts) < 2:
        # quoted spans in the whole line
        quotes = re.findall(r"[‘'\"「](.{8,}?)[’'\"」]", text)
        return [q.strip() for q in quotes if q.strip()]
    tail = parts[1].strip(" ，,、；;：:")
    quotes = re.findall(r"[‘'\"「](.{4,}?)[’'\"」]", tail)
    if quotes:
        return [q.strip() for q in quotes if q.strip()]
    return [tail] if tail else []


def _ensure_listish_key_info(existing: Any, additions: List[str]) -> Any:
    add = [a for a in additions if a and str(a).strip()]
    if not add:
        return existing
    if isinstance(existing, list):
        out = [str(x).strip() for x in existing if str(x).strip()]
        for a in add:
            if a not in out:
                out.append(a)
        return out
    cur = str(existing or "").strip()
    if not cur:
        return add if len(add) > 1 else add[0]
    for a in add:
        if a not in cur:
            cur = f"{cur}；{a}" if cur else a
    return cur


def apply_short_node_names_preserving_semantics(
    nodes: List[Dict[str, Any]],
    *,
    max_len: int = NODE_DISPLAY_NAME_MAX_LEN,
    name_key: str = "node_name",
    keep_section_path_prefix: bool = False,
) -> List[Dict[str, Any]]:
    """Shorten overlong display names; park full-line semantics into instruction/key_info.

    Boundary: ``state_name/node_name`` is a short label only. Condition/action/scripts
    must live in transitions / instruction / key_info (and semantic map upstream).
    """
    out: List[Dict[str, Any]] = []
    for raw in nodes:
        if not isinstance(raw, dict):
            continue
        node = dict(raw)
        long_name = str(node.get(name_key) or node.get("node_name") or node.get("state_name") or "").strip()
        if not long_name:
            out.append(node)
            continue
        section_path = str(node.get("section_path") or "").strip()
        short = shorten_node_display_name(
            long_name,
            max_len=max_len,
            section_path=section_path,
            keep_section_path_prefix=keep_section_path_prefix,
        )
        if not short:
            short = long_name[:max_len]
        # Preserve semantics before replacing the label.
        if len(long_name) > max_len or short != long_name:
            scripts = _extract_script_fragments(long_name)
            action_part = _NODE_SCRIPT_SPLIT_RE.split(long_name, maxsplit=1)[0].strip(" ，,、；;：:")
            instr = str(node.get("instruction") or "").strip()
            if (not instr or len(instr) < 20) and action_part and action_part != short:
                # Keep action/condition prose in instruction when missing.
                node["instruction"] = action_part
            if scripts:
                node["node_key_info"] = _ensure_listish_key_info(node.get("node_key_info"), scripts)
            elif not str(node.get("node_key_info") or "").strip() and action_part and len(action_part) > len(short):
                node["node_key_info"] = action_part
        node[name_key] = short
        if name_key != "node_name" and "node_name" in node:
            # Keep node_name aligned when shortening state_name copies.
            node["node_name"] = short
        if "title" in node and len(str(node.get("title") or "")) > max_len:
            node["title"] = short
        out.append(node)
    return out


def _display_name_uniqueness_key(text: str) -> str:
    return re.sub(r"[\s,.;:()\[\]{}<>/\\|\"'`~!@#$%^&*_+=?，。；：、（）【】《》]+", "", str(text or "")).lower()


def _node_identifier(node: Dict[str, Any], id_key: str) -> str:
    for key in (id_key, "state_id", "node_id", "id"):
        value = str(node.get(key) or "").strip()
        if value:
            return value
    return ""


def _scope_candidates(node: Dict[str, Any], by_id: Dict[str, Dict[str, Any]], id_key: str) -> List[str]:
    candidates: List[str] = []
    section_path = str(node.get("section_path") or "").strip()
    if section_path:
        candidates.append(section_path)
    parent_id = str(node.get("parent_node_id") or "").strip()
    seen: Set[str] = set()
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = by_id.get(parent_id)
        if not parent:
            break
        parent_section = str(parent.get("section_path") or "").strip()
        if parent_section:
            candidates.append(parent_section)
        parent_id = str(parent.get("parent_node_id") or "").strip()
    identifier = _node_identifier(node, id_key)
    if identifier:
        candidates.append(identifier)

    unique: List[str] = []
    for item in candidates:
        compact = re.sub(r"\s+", "", str(item or ""))
        if compact and compact not in unique:
            unique.append(compact)
    return unique


def _scoped_display_name(base: str, scope: str, *, max_len: int) -> str:
    prefix = f"S{scope}"
    budget = max(4, max_len - len(prefix) - 1)
    core = str(base or "").strip()
    if len(core) > budget:
        core = _truncate_display_name(core, max_len=budget)
    candidate = f"{prefix} {core}".strip()
    if len(candidate) > max_len:
        candidate = candidate[:max_len].rstrip(" -_:.,;")
    return normalize_non_numeric_leading_display_name(candidate)


def uniquify_node_display_names_by_scope(
    nodes: List[Dict[str, Any]],
    *,
    max_len: int = NODE_DISPLAY_NAME_MAX_LEN,
    name_key: str = "state_name",
    id_key: str = "state_id",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Make display labels unique using structural scope only.

    The function is deterministic and idempotent: it changes only duplicated
    normalized labels, keeps graph identifiers and transitions untouched, and
    uses section paths, parent lineage, and stable node ids as the only
    disambiguators.
    """

    out = [dict(node) for node in nodes if isinstance(node, dict)]
    by_id = {
        _node_identifier(node, id_key): node
        for node in out
        if _node_identifier(node, id_key)
    }
    groups: Dict[str, List[int]] = {}
    for index, node in enumerate(out):
        key = _display_name_uniqueness_key(str(node.get(name_key) or ""))
        if key:
            groups.setdefault(key, []).append(index)

    duplicate_indices = {
        index
        for indices in groups.values()
        if len(indices) > 1
        for index in indices
    }
    if not duplicate_indices:
        return out, []

    used = {
        _display_name_uniqueness_key(str(node.get(name_key) or ""))
        for index, node in enumerate(out)
        if index not in duplicate_indices
        and _display_name_uniqueness_key(str(node.get(name_key) or ""))
    }
    patches: List[str] = []
    for indices in groups.values():
        if len(indices) <= 1:
            continue
        for index in indices:
            node = out[index]
            original = str(node.get(name_key) or "").strip()
            if not original:
                continue
            identifier = _node_identifier(node, id_key) or str(index)
            chosen = ""
            for scope in _scope_candidates(node, by_id, id_key):
                candidate = _scoped_display_name(original, scope, max_len=max_len)
                key = _display_name_uniqueness_key(candidate)
                if key and key not in used:
                    chosen = candidate
                    break
            if not chosen:
                chosen = _scoped_display_name(original, identifier, max_len=max_len)
                suffix = 1
                while _display_name_uniqueness_key(chosen) in used:
                    suffix += 1
                    chosen = _scoped_display_name(
                        original,
                        f"{identifier}-{suffix}",
                        max_len=max_len,
                    )
            node[name_key] = chosen
            if name_key != "node_name" and "node_name" in node:
                node["node_name"] = chosen
            if "title" in node and _display_name_uniqueness_key(str(node.get("title") or "")) == _display_name_uniqueness_key(original):
                node["title"] = chosen
            used.add(_display_name_uniqueness_key(chosen))
            patches.append(f"unique_{name_key}:{identifier}")
    return out, patches


class ScopedDisplayNameUniquifier:
    """Deterministic structural display-name uniquifier for SOP states."""

    def __init__(
        self,
        *,
        max_len: int = NODE_DISPLAY_NAME_MAX_LEN,
        name_key: str = "state_name",
        id_key: str = "state_id",
    ) -> None:
        self.max_len = max_len
        self.name_key = name_key
        self.id_key = id_key

    def uniquify(self, nodes: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
        return uniquify_node_display_names_by_scope(
            nodes,
            max_len=self.max_len,
            name_key=self.name_key,
            id_key=self.id_key,
        )

    __call__ = uniquify


_LOW_SIGNAL_ANSWERS = frozenset(
    {
        "yes",
        "y",
        "no",
        "n",
        "ok",
        "okay",
        "确认",
        "是",
        "好",
        "同意",
        "true",
        "false",
    }
)


def is_low_signal_clarification_answer(answer: str) -> bool:
    s = str(answer or "").strip().lower()
    if not s:
        return True
    if s in _LOW_SIGNAL_ANSWERS:
        return True
    return len(s) < 8


def build_api_business_text_bundle(
    *,
    industry: str = "",
    industry_desc: str = "",
    use_case: str = "",
    use_case_desc: str = "",
) -> Dict[str, str]:
    """将接口 1/2/3 的 industry/useCase 字段规范为 pipeline context 可用的文本包。"""
    ind = str(industry or "").strip()
    ind_desc = str(industry_desc or "").strip()
    uc = str(use_case or "").strip()
    uc_desc = str(use_case_desc or "").strip()
    business_desc = f"{ind}。{ind_desc}".strip("。 ").strip()
    business_scenario = f"{uc}。{uc_desc}".strip("。 ").strip()
    return {
        "industry": ind,
        "industry_desc": ind_desc,
        "use_case": uc,
        "use_case_desc": uc_desc,
        "business_desc": business_desc,
        "business_scenario": business_scenario,
    }


def dedupe_business_text(*parts: str) -> str:
    """Merge business description parts and remove obvious repeated substrings."""
    chunks: List[str] = []
    for p in parts:
        t = str(p or "").strip()
        if t and t not in chunks:
            chunks.append(t)
    if not chunks:
        return ""
    merged = "。".join(chunks)
    # Remove immediate duplicate phrases (20+ chars)
    for _ in range(4):
        prev = merged
        merged = re.sub(r"(.{20,}?)\1+", r"\1", merged)
        if merged == prev:
            break
    merged = re.sub(r"[。]{2,}", "。", merged)
    return merged.strip()


def cjk_ratio(text: str) -> float:
    s = str(text or "")
    if not s:
        return 1.0
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", s))
    letter_count = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", s))
    if letter_count <= 0:
        return 1.0
    return float(cjk_count) / float(letter_count)


def is_placeholder_instruction(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return True
    if t in {GENERIC_PLACEHOLDER_INSTRUCTION, GENERIC_PLACEHOLDER_INSTRUCTION_EN}:
        return True
    if t in {DEFAULT_EXIT_CONDITION, DEFAULT_EXIT_CONDITION_EN}:
        return False
    if t.startswith("按本节点「") and "用户明确反馈" in t:
        return True
    if t.startswith("Execute this state's business goal"):
        return True
    return False


def is_generic_exit_condition(text: str) -> bool:
    t = str(text or "").strip()
    if not t or t == DEFAULT_EXIT_CONDITION:
        return True
    return bool(
        re.search(
            r"(?:用户已明确确认本步处理完成.*(?:满足|进入).*下一|"
            r"完成当前节点目标并满足进入下一节点的条件|"
            r"complete\s+(?:the\s+)?current\s+(?:state|step).*(?:next|proceed))",
            t,
            re.IGNORECASE,
        )
    )


def ordered_main_state_ids(states: List[dict]) -> List[str]:
    return [
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    ]


def terminal_main_state_id(states: List[dict]) -> str:
    ids = ordered_main_state_ids(states)
    return ids[-1] if ids else ""


_CONFIRM_GATE_NAME_RE = re.compile(
    r"(?:人工|转接|转人工|承接|升级|是否).{0,8}确认|确认.{0,8}(?:人工|转接|承接|是否)"
)


def is_confirm_gate_name(name: str) -> bool:
    """True only for confirm-before-handoff gates, not closing 结果确认/审计留痕."""
    return bool(_CONFIRM_GATE_NAME_RE.search(str(name or "")))


def _terminal_class_from_text(text: str) -> str:
    value = str(text or "")
    handoff_value = re.sub(
        r"(?:禁止|不得|不要|不再|无需|不必|不能|不可|严禁|避免).{0,16}"
        r"(?:转人工|人工转接|工单转接|人工客服|人工处理|人工服务|人工支持|人工坐席|"
        r"人工承接|人工升级|创建工单|转接人工|handoff)",
        "",
        value,
        flags=re.I,
    )
    appointment_value = re.sub(
        r"(?:禁止|不得|不要|不再|无需|不必|不能|不可|严禁|避免).{0,16}"
        r"(?:预约|登记预约|预约办理|预约回电|回电预约|appointment)",
        "",
        value,
        flags=re.I,
    )
    if re.search(
        r"(转人工|人工转接|工单转接|人工客服|人工处理|人工服务|人工支持|人工坐席|"
        r"人工承接|人工升级|创建工单|转接人工|handoff)",
        handoff_value,
        re.I,
    ):
        return "handoff"
    if re.search(r"(预约|登记预约|预约办理|appointment)", appointment_value, re.I):
        return "appointment"
    if re.search(r"(明确拒绝|拒绝办理|不再联系|勿扰|reject)", value, re.I):
        return "reject"
    if re.search(
        r"(安全收尾|礼貌收尾|收尾|礼貌结束|结束对话|结束通话|结果确认与审计|审计留痕|再见|close|\bend\b)",
        value,
        re.I,
    ):
        return "end"
    return ""


def _terminal_class_from_name(name: str) -> str:
    """Name-only terminal class. Handoff confirmation gates are not terminals."""
    label = str(name or "").strip()
    if not label:
        return ""
    cls = _terminal_class_from_text(label)
    if cls == "handoff" and is_confirm_gate_name(label):
        return ""
    return cls


def main_sop_terminal_class(value: Dict[str, Any] | str) -> str:
    """Classify terminal semantics from explicit flag or node name only.

    Instruction/body is ignored: a mid-flow node that mentions 「结束通话」
    as an outbound target must not become a terminal.
    """
    if not isinstance(value, dict):
        return _terminal_class_from_name(str(value or ""))

    explicit = str(value.get("semantic_terminal_class") or "").strip().lower()
    if explicit in {"end", "handoff", "appointment", "reject"}:
        name = str(value.get("state_name") or value.get("node_name") or "").strip()
        if explicit == "handoff" and is_confirm_gate_name(name):
            return ""
        return explicit
    if value.get("is_end_state") is True:
        name = str(value.get("state_name") or value.get("node_name") or "").strip()
        text = " ".join(
            str(value.get(key) or "")
            for key in ("node_key_info", "instruction", "exit_condition", "description")
        )
        cls = _terminal_class_from_name(name) or _terminal_class_from_text(text)
        if cls in {"handoff", "appointment", "reject"}:
            return cls
        return "end"

    name = str(value.get("state_name") or value.get("node_name") or "").strip()
    return _terminal_class_from_name(name)


def resolve_main_sop_terminal_state_id(
    states: List[dict],
    terminal_class: str,
) -> str:
    """Resolve one terminal by semantic class, preferring explicit end states."""
    wanted = str(terminal_class or "").strip().lower()
    candidates = [
        state
        for state in states
        if isinstance(state, dict) and main_sop_terminal_class(state) == wanted
    ]
    if not candidates:
        return ""
    explicit = [state for state in candidates if state.get("is_end_state") is True]
    pool = explicit or [
        state for state in candidates if not list(state.get("transitions") or [])
    ] or candidates
    selected = pool[-1]
    return str(selected.get("state_id") or selected.get("node_id") or "").strip()


def resolve_main_sop_safety_state_id(
    states: List[dict],
    *,
    terminal_class: str = "end",
) -> str:
    """Resolve an early-exit target by terminal semantics, not list position."""
    state_ids = ordered_main_state_ids(states)
    if not state_ids:
        return ""
    resolved = resolve_main_sop_terminal_state_id(states, terminal_class)
    if resolved:
        return resolved
    if terminal_class != "end":
        return ""
    last_state = next(
        (
            state
            for state in reversed(states)
            if str(state.get("state_id") or state.get("node_id") or "").strip()
            == state_ids[-1]
        ),
        {},
    )
    return state_ids[-1] if main_sop_terminal_class(last_state) in {"", "end"} else ""


def resolve_close_target_state_id(nodes: List[dict]) -> str:
    """Prefer explicit end/safety-named node; else last node id."""
    items = [n for n in nodes if isinstance(n, dict)]
    if not items:
        return ""
    last_id = str(items[-1].get("node_id") or items[-1].get("state_id") or "").strip()
    for n in reversed(items):
        name = str(n.get("node_name") or n.get("state_name") or "")
        if any(tok in name for tok in ("安全收尾", "礼貌收尾", "礼貌结束", "结束对话", "结束通话")):
            sid = str(n.get("node_id") or n.get("state_id") or "").strip()
            if sid:
                return sid
    return last_id


def node_allows_p0_close(node: Dict[str, Any]) -> bool:
    """仅真叶子/显式收口阶段允许 P0 无边关终态；规则来自 system_config.main_journey_p0。"""
    if not isinstance(node, dict):
        return False
    from .journey_quality_config import (
        p0_close_name_re,
        p0_continue_hint_re,
        p0_terminal_hint_re,
    )

    name = str(node.get("node_name") or node.get("state_name") or "")
    blob = "\n".join(
        [
            name,
            str(node.get("node_key_info") or ""),
            str(node.get("instruction") or ""),
            str(node.get("exit_condition") or ""),
        ]
    )
    close_re = p0_close_name_re()
    if close_re and close_re.search(name):
        return True
    continue_re = p0_continue_hint_re()
    if continue_re and continue_re.search(blob):
        return False
    terminal_re = p0_terminal_hint_re()
    if terminal_re and terminal_re.search(blob):
        return True
    return False


def derive_close_transition_condition(
    node: Dict[str, Any],
    *,
    primary_language: str = "zh-CN",
) -> str:
    """Build a closing-edge condition from exit_condition / node context (no sequential template)."""
    exit_c = str(node.get("exit_condition") or "").strip()
    # Prefer customer-observable fragment from exit_condition.
    for seg in re.split(r"[；;。\n→]+", exit_c):
        s = seg.strip(" ，,、：:|-")
        if not s:
            continue
        if any(s.startswith(p) for p in ("客户", "用户", "若客户", "若用户", "当客户", "当用户")):
            return s[:80]
        if "拒绝" in s or "同意" in s or "完成" in s or "结束" in s:
            if not s.startswith(("坐席", "客服", "系统应", "必须")):
                return (("客户" + s) if not s.startswith("客户") else s)[:80]
    name = str(node.get("node_name") or node.get("state_name") or "").strip()
    if primary_language.lower().startswith("en"):
        return "This state's business goal is complete; proceed to polite closure."
    if name:
        short = re.split(r"[，,。：:]", name, maxsplit=1)[0].strip()[:24]
        if short:
            return f"已完成本节点「{short}」业务目标，进入礼貌收尾"
    return "本节点业务目标已完成，进入礼貌收尾"


def ensure_nonterminal_transitions_close_to_end(
    refined_sop: Dict[str, Any],
    *,
    primary_language: str = "zh-CN",
) -> Dict[str, Any]:
    """P0: 真叶子/显式收口且无出边 → 关终态；中间业务态空边不静默补礼貌收尾。

    Never invent sequential sibling edges (e.g. 1.2.1→1.2.2).
    """
    if not isinstance(refined_sop, dict):
        return refined_sop
    out = dict(refined_sop)
    nodes = [dict(n) for n in (out.get("main_sop_nodes") or []) if isinstance(n, dict)]
    if len(nodes) < 2:
        out["main_sop_nodes"] = nodes
        return out
    valid_ids = {str(n.get("node_id") or "").strip() for n in nodes if str(n.get("node_id") or "").strip()}
    close_id = resolve_close_target_state_id(nodes)
    if not close_id or close_id not in valid_ids:
        close_id = str(nodes[-1].get("node_id") or "").strip()

    try:
        from .main_sop_hierarchy_graph import node_is_explicit_end
    except Exception:  # pragma: no cover
        def node_is_explicit_end(node: Dict[str, Any]) -> bool:  # type: ignore
            return False

    blocked: List[str] = []
    for idx, node in enumerate(nodes):
        sid = str(node.get("node_id") or "").strip()
        if not sid:
            continue
        planned = normalize_planned_transitions(
            node.get("transitions"),
            valid_ids=valid_ids,
            self_id=sid,
        )
        # 列表末 / 收口目标：无出边；但若已有子分流边则保留（如「礼貌结束」父节点→完成/未完成）
        if idx == len(nodes) - 1 or sid == close_id:
            if planned:
                node["transitions"] = planned
            else:
                node["transitions"] = []
            continue
        if node_is_explicit_end(node):
            if planned:
                node["transitions"] = planned
            else:
                node["transitions"] = []
            continue
        if planned:
            node["transitions"] = planned
            continue
        if not node_allows_p0_close(node):
            node["transitions"] = []
            blocked.append(sid)
            continue
        cond = derive_close_transition_condition(node, primary_language=primary_language)
        node["transitions"] = [
            {"target_state_id": close_id, "condition": cond, "source": "p0_close"}
        ]
    if blocked:
        notes = list(out.get("assembly_notes") or []) if isinstance(out.get("assembly_notes"), list) else []
        notes.append("p0_blocked_empty_transitions:" + ",".join(blocked[:12]))
        out["assembly_notes"] = notes
    out["main_sop_nodes"] = nodes
    return out


def normalize_planned_transitions(
    raw: Any,
    *,
    valid_ids: Optional[Set[str]] = None,
    self_id: str = "",
) -> List[Dict[str, Any]]:
    """Normalize edges while retaining branch-specific response metadata."""
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        target = str(
            item.get("target_state_id") or item.get("target") or item.get("to") or ""
        ).strip()
        condition = str(item.get("condition") or item.get("trigger") or "").strip()
        if not target or not condition:
            continue
        if self_id and target == self_id:
            continue
        if valid_ids is not None and target not in valid_ids:
            continue
        cond_key = re.sub(r"\s+", "", condition.lower())
        key = f"{target}::{cond_key}"
        if key in seen:
            continue
        seen.add(key)
        edge = {"target_state_id": target, "condition": condition}
        src = str(item.get("source") or "").strip()
        if src:
            edge["source"] = src
        for key in (
            "canned_responses",
            "bind_canned_response_ids",
            "response_mode",
            "branch_action",
            "fixed_script_source",
            "source_requirement_id",
            "source_ref",
            "metadata",
        ):
            if key not in item:
                continue
            value = item.get(key)
            if key == "metadata" and not isinstance(value, dict):
                continue
            edge[key] = value
        out.append(edge)
    return out


def upsert_planned_transition(
    transitions: List[Dict[str, str]],
    *,
    target: str,
    condition: str,
) -> List[Dict[str, str]]:
    """Append a missing branch contract, preserving distinct same-target conditions."""
    target = str(target or "").strip()
    condition = str(condition or "").strip()
    if not target or not condition:
        return transitions
    condition_key = re.sub(r"\s+", "", condition.lower())
    for item in transitions:
        if (
            str(item.get("target_state_id") or "").strip() == target
            and re.sub(
                r"\s+",
                "",
                str(item.get("condition") or "").strip().lower(),
            )
            == condition_key
        ):
            return transitions
    transitions.append({"target_state_id": target, "condition": condition})
    return transitions


def materialize_transitions_from_branch_conditions(
    refined_sop: Dict[str, Any],
) -> Dict[str, Any]:
    """Ensure node.transitions are populated from planned edges / branch_conditions.

    Priority:
    1) Keep/normalize existing ``main_sop_nodes[].transitions``
    2) Upsert missing edges from ``sop_semantic_map.branch_conditions``
       (each item: node_id, target_node_id, condition|quote)
    """
    if not isinstance(refined_sop, dict):
        return refined_sop
    out = dict(refined_sop)
    nodes = [dict(n) for n in (out.get("main_sop_nodes") or []) if isinstance(n, dict)]
    if not nodes:
        return out
    valid_ids = {str(n.get("node_id") or "").strip() for n in nodes if str(n.get("node_id") or "").strip()}
    by_id = {str(n.get("node_id") or "").strip(): n for n in nodes if str(n.get("node_id") or "").strip()}

    for node in nodes:
        sid = str(node.get("node_id") or "").strip()
        node["transitions"] = normalize_planned_transitions(
            node.get("transitions"),
            valid_ids=valid_ids,
            self_id=sid,
        )

    sem = out.get("sop_semantic_map") if isinstance(out.get("sop_semantic_map"), dict) else {}
    for item in sem.get("branch_conditions") or []:
        if not isinstance(item, dict):
            continue
        src = str(
            item.get("node_id")
            or item.get("from_node_id")
            or item.get("source_node_id")
            or ""
        ).strip()
        tgt = str(
            item.get("target_node_id")
            or item.get("to_node_id")
            or item.get("target_state_id")
            or item.get("target")
            or ""
        ).strip()
        cond = str(
            item.get("condition") or item.get("quote") or item.get("content") or ""
        ).strip()
        if not src or not tgt or not cond or src not in by_id or tgt not in valid_ids or src == tgt:
            continue
        src_node = by_id[src]
        src_node["transitions"] = upsert_planned_transition(
            list(src_node.get("transitions") or []),
            target=tgt,
            condition=cond,
        )

    out["main_sop_nodes"] = nodes

    # 有格式层级：确定性父子/汇合构图；扁平：仅清空列表末节点出边后走 P0
    try:
        from .main_sop_hierarchy_graph import (
            apply_deterministic_hierarchy_transitions,
            is_hierarchical_main_sop,
        )

        if is_hierarchical_main_sop(nodes):
            out = apply_deterministic_hierarchy_transitions(out)
        else:
            last_id = str(nodes[-1].get("node_id") or "").strip() if nodes else ""
            if last_id and last_id in by_id:
                by_id[last_id]["transitions"] = []
    except Exception:
        last_id = str(nodes[-1].get("node_id") or "").strip() if nodes else ""
        if last_id and last_id in by_id:
            by_id[last_id]["transitions"] = []

    # P0：仍空的非终态 → 收口到终态/安全收尾（禁止顺序兄弟串）
    return ensure_nonterminal_transitions_close_to_end(out)


def merge_main_sop_node_fieldwise(
    seed_node: Dict[str, Any],
    refined_node: Dict[str, Any],
    *,
    lock_node_name: bool = True,
) -> Dict[str, Any]:
    """Field-wise merge: refined non-empty wins; seed fills gaps (G3)."""
    seed_node = seed_node if isinstance(seed_node, dict) else {}
    refined_node = refined_node if isinstance(refined_node, dict) else {}
    out: Dict[str, Any] = {
        "node_id": seed_node.get("node_id") or refined_node.get("node_id"),
    }
    if lock_node_name:
        out["node_name"] = seed_node.get("node_name") or refined_node.get("node_name") or ""
    else:
        out["node_name"] = (
            refined_node.get("node_name") or seed_node.get("node_name") or ""
        )
    # Prefer a short refined label when seed is a raw SOP long line.
    seed_name = str(seed_node.get("node_name") or "").strip()
    refined_name = str(refined_node.get("node_name") or "").strip()
    if (
        refined_name
        and seed_name
        and len(seed_name) > NODE_DISPLAY_NAME_MAX_LEN
        and len(refined_name) <= NODE_DISPLAY_NAME_MAX_LEN
    ):
        out["node_name"] = refined_name
    for field in (
        "node_key_info",
        "instruction",
        "exit_condition",
        "exit_condition_examples",
        "node_order",
    ):
        rv = refined_node.get(field)
        sv = seed_node.get(field)
        if isinstance(rv, str) and rv.strip():
            out[field] = rv.strip()
        elif isinstance(rv, (dict, list)):
            out[field] = rv
        elif rv not in (None, ""):
            out[field] = str(rv).strip()
        elif isinstance(sv, str) and sv.strip():
            out[field] = sv.strip()
        elif isinstance(sv, (dict, list)):
            out[field] = sv
        elif sv not in (None, ""):
            out[field] = str(sv).strip()
    # Prefer refined planned transitions; fall back to seed when refined has none.
    self_id = str(out.get("node_id") or "").strip()
    refined_tr = normalize_planned_transitions(refined_node.get("transitions"), self_id=self_id)
    seed_tr = normalize_planned_transitions(seed_node.get("transitions"), self_id=self_id)
    if refined_tr:
        out["transitions"] = refined_tr
    elif seed_tr:
        out["transitions"] = seed_tr
    for field in ("node_contract", "child_generation_anchor"):
        if isinstance(refined_node.get(field), dict):
            out[field] = refined_node[field]
        elif isinstance(seed_node.get(field), dict):
            out[field] = seed_node[field]
    # Source hierarchy/semantic evidence is structural authority and must survive
    # a Step3 field-wise fallback. The graph compiler can re-derive rich lists.
    for field in (
        "section_path",
        "level",
        "parent_node_id",
        "hierarchy_kind",
        "semantic_role",
        "source_unit_id",
        "source_body",
        "source_line_start",
        "source_line_end",
        "source_column",
        "reference_section_paths",
        "reference_edges",
        "fixed_scripts",
        "slots",
        "terminal_branches",
        "branch_outcomes",
        "semantic_terminal_class",
        "source_unit_ids",
            "source_span",
            "branch_marker",
        "runtime_action",
        "runtime_directive",
        "business_outcome",
        "control_type",
        "is_end_state",
        "source_outcome_id",
        "source_outcome_node_id",
        "synthetic_source_backed",
    ):
        value = seed_node.get(field)
        if value in (None, "", [], {}):
            value = refined_node.get(field)
        if value not in (None, "", [], {}):
            out[field] = value
    return out
