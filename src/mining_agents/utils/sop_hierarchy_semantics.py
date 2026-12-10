"""Deterministic semantic annotations for formatted SOP source nodes."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from .journey_quality_config import hierarchy_semantic_pattern

_SCRIPT_LABEL_RE = re.compile(
    r"(?:^|[\r\n，,。；;]|\s)\s*"
    r"(?:参考话术|示例话术|标准话术|固定话术|对话话术|提示话术|再见话术|挽留话术|话术)"
    r"\s*\d*\s*(?:[:：]|(?=[“”‘’'\"「」『』]))\s*",
    re.IGNORECASE,
)
_QUOTE_CHAR_RE = re.compile(r"[“”‘’'\"「」『』]")
_QUOTE_PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"', "'": "'"}
_TERMINAL_RE = re.compile(
    "(?:"
    + hierarchy_semantic_pattern(
        "terminal_pattern",
        r"(礼貌结束|结束对话|结束流程|礼貌挂机|挂机|再见|先不打扰|转人工|人工客服|人工处理)",
    )
    + r")|(?:transfer(?:red)? to (?:a )?human(?: agent| support)?|human customer service|"
      r"end (?:the )?(?:conversation|flow)|close (?:the )?(?:conversation|flow)|farewell|goodbye)",
    re.IGNORECASE,
)
_HANDOFF_RE = re.compile(
    "(?:"
    + hierarchy_semantic_pattern(
        "handoff_pattern",
        r"(转人工|人工客服|人工处理)",
    )
    + r")|(?:transfer(?:red)? to (?:a )?human(?: agent| support)?|human customer service)",
    re.IGNORECASE,
)
_END_RE = re.compile(
    "(?:"
    + hierarchy_semantic_pattern(
        "end_pattern",
        r"(挂机|再见|结束|先不打扰)",
    )
    + r")|(?:end (?:the )?(?:conversation|flow)|close (?:the )?(?:conversation|flow)|farewell|goodbye)",
    re.IGNORECASE,
)
_RETENTION_RE = re.compile(
    "(?:"
    + hierarchy_semantic_pattern(
        "retention_pattern",
        r"(挽留|挽回|再考虑|保留意向|解决顾虑|消除顾虑|分析原因|探询.*顾虑)",
    )
    + r")|(?:retention|retain|reconsider|consider it again|address (?:the )?concern)",
    re.IGNORECASE,
)
_REJECTION_RE = re.compile(
    "(?:"
    + hierarchy_semantic_pattern(
        "rejection_pattern",
        r"(拒绝|婉拒|不接受|不同意|暂不办理|暂缓|不考虑|顾虑)",
    )
    + r")|(?:declines?|refuses?|rejects?|does not agree|not interested|concern)",
    re.IGNORECASE,
)
_OUTCOME_RE = re.compile(
    r"(仍(?:然)?[^；;。]{0,24}(?:进入|转人工|结束|挂机)|否则|无进一步询问|有进一步询问|"
    r"接受[^；;。]{0,20}(?:进入|继续)|进入\s*\d|otherwise|still (?:insists?|requests?)|"
    r"proceed(?:s)? to|transfer(?:red)? to (?:a )?human|end (?:the )?(?:conversation|flow))",
    re.IGNORECASE,
)
_CONDITION_RE = re.compile(
    r"((?:若|如果|如(?=(?:客户|用户|系统|该|此|未|已|不|存在|满足))|"
    r"当(?=(?:客户|用户|系统|该|此|出现|发生))).{1,100}?|"
    r"(?:[^，,；;。：:\r\n]{1,40})(?=则)|"
    r"(?:if|when|unless)\b.{1,160}?)(?=则|，|,|\bthen\b|[.;]|$)",
    re.IGNORECASE,
)
_UNTARGETED_CONTINUE_RE = re.compile(
    r"(?:继续(?:办理|处理|沟通)?\s*$|(?:继续|进入)(?:下一步|后续)(?:节点|步骤|流程|阶段|环节)?|"
    r"(?:continue|proceed)(?: to)? (?:the )?(?:next|subsequent) (?:node|step|flow|stage))",
    re.IGNORECASE,
)
_BRANCH_ACTION_RE = re.compile(
    r"(?:告知|提示|说明|发送|呈现|播报|引导|询问|请客户|建议|安抚|回答|处理|"
    r"inform|prompt|explain|send|display|guide|ask|suggest|answer|handle|transfer|direct)",
    re.IGNORECASE,
)
_STAY_ACTION_RE = re.compile(
    r"(?:请问|重新选择|再次选择|继续选择|继续询问|等待.{0,20}(?:补充|回复|确认|更新)|"
    r"补充.{0,20}(?:后|再).{0,12}(?:检查|核验|确认)|只能.{0,16}(?:单个|逐一).{0,12}(?:办理|选择)|"
    r"ask again|select again|continue selecting|only be done on a per-contract basis)",
    re.IGNORECASE,
)
_EXTERNAL_ACTION_RE = re.compile(
    r"(?:超链接|跳转到.{0,16}页面|(?:APP|应用).{0,16}办理|联系.{0,16}(?:电话|热线|合作方)|"
    r"hyperlink|jump to .{0,24}page|go to .{0,24}app|contact .{0,24}(?:number|partner|company))",
    re.IGNORECASE,
)
_SEQUENTIAL_CHILD_RE = re.compile(
    r"(第二次|再次(?:挽留|询问|确认)|仍然|仍旧|继续坚持|后续步骤|下一步判断|随后|"
    r"second|again|still|continues? to insist|subsequent step|next step|then)",
    re.IGNORECASE,
)
_DECISION_CONTAINER_RE = re.compile(
    r"(判断|分类|按下列|不同话术|不同方式|数量|结束对话|determine|classify|type|number|count)",
    re.IGNORECASE,
)
_BRANCH_CHILD_RE = re.compile(
    r"^(?:(?:若|如果|如|当)\s*\S+|(?:客户|用户|商家|商户|系统|属于|不属于|已完成|未完成|肯定|否定|拒绝|大于|小于|只有|同时存在)|"
    r"(?:if|when|unless)\b|(?:the )?(?:customer|system|contract)\b)",
    re.IGNORECASE,
)
_SECTION_PREFIX_RE = re.compile(r"^\s*\d+(?:\.\d+)*\s*")
_NEGATED_REFERENCE_RE = re.compile(
    r"(?:严禁|禁止|不要|别|不得|不准|勿|无需|不用|不必|不要再|不再|不能再|不可再|禁止再|严禁再)\s*$",
    re.IGNORECASE,
)
_TITLE_ROUTE_HINT_RE = re.compile(
    r"^(?:进入|返回|回到|转入|跳转|继续|根据|确认后|话术|说明|直接进入|节点\s*\d|若|如果|当)",
    re.IGNORECASE,
)
_NUMERIC_ADDITIONAL_TARGET_RE = re.compile(
    r"(?:\s*(?:、|/|\\/|或|和|及|以及|并|兼|与)\s*(?:节点\s*)?"
    r"(?P<section>\d+(?:\.\d+){0,4})(?![\d.%％]))",
    re.IGNORECASE,
)
_NUMERIC_REFERENCE_RE = re.compile(
    r"(?:进入|转入|回到|返回|跳转到|从(?:流程|步骤)|继续(?:下一步|后续)?|下一步|->|→|"
    r"proceed(?:s)? to|continue(?:s)? to|enter(?:s)?|return(?:s)? to|restart(?:s)? from(?: flow)?)\s*"
    r"(?:节点\s*)?(?P<section>\d+(?:\.\d+){0,4})(?![\d.])",
    re.IGNORECASE,
)
_NAMED_REFERENCE_RE = re.compile(
    r"(?:进入|转入|回到|返回|跳转到|继续(?:后续)?|则进入|"
    r"proceed(?:s)? to|continue(?:s)? to|enter(?:s)?|return(?:s)? to|restart(?:s)? from)\s*"
    r"(?P<target>[^，,；;。.]{2,80}?(?:流程|阶段|环节|flow|stage|process))",
    re.IGNORECASE,
)
_ARROW_RE = re.compile(r"(?:->|→)\s*(?P<target>.+)$")
_ANSWER_ROUTING_PLACEHOLDER_RE = re.compile(
    r"(?:根据|按照|按).{0,16}(?:回答|回复|选择|结果).{0,16}"
    r"(?:对应|相应|匹配)?(?:节点|分支|流程)|"
    r"(?:进入|转入).{0,8}(?:对应|相应|匹配)(?:节点|分支|流程)",
    re.IGNORECASE,
)
_SLOT_RES = (
    re.compile(r"#[^#\r\n]{1,80}#"),
    re.compile(r"\{[^{}\r\n]{1,80}\}"),
    re.compile(r"\[[^\[\]\r\n]{1,80}\]"),
    re.compile(r"\bXXX(?:APP|公司|联系电话)?\b", re.IGNORECASE),
    re.compile(r"\bxx(?:市|区|县|地名|地址)(?:xx(?:市|区|县|地名|地址))*\b", re.IGNORECASE),
)


def _compact(value: Any) -> str:
    return re.sub(r"[\s，,。；;：:（）()【】\[\]{}<>《》‘’“”'\"#]+", "", str(value or "")).lower()


def _node_text(node: Dict[str, Any]) -> str:
    return str(
        node.get("source_body")
        or node.get("node_key_info")
        or node.get("instruction")
        or node.get("node_name")
        or ""
    ).strip()


def extract_sop_slots(text: str) -> List[str]:
    """Extract source placeholders without interpreting them as Markdown."""
    found: List[Tuple[int, str]] = []
    source = str(text or "")
    for pattern in _SLOT_RES:
        for match in pattern.finditer(source):
            found.append((match.start(), match.group(0)))
    found.sort(key=lambda item: item[0])
    output: List[str] = []
    seen: set[str] = set()
    for _, value in found:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            output.append(value)
    return output


def _matching_quote_end(text: str, start: int) -> int:
    opening = text[start]
    closing = _QUOTE_PAIRS[opening]
    if opening == closing:
        return text.find(closing, start + 1)
    depth = 1
    for index in range(start + 1, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return -1


def _clean_script_segment(segment: str) -> str:
    value = str(segment or "").strip(" \t\r\n，,：:；;")
    if not value:
        return ""
    closing_quote = _QUOTE_PAIRS.get(value[0])
    if closing_quote:
        closing = _matching_quote_end(value, 0)
        if closing >= 4:
            return value[1:closing].strip()
        value = value[1:]
    control = re.search(r"(?:[。；;]\s*|[”’‘'\"]\s*)(?=(?:若|如果|当|客户|用户))", value)
    if control:
        value = value[:control.start()]
    # 规范化 node_key_info 使用“完整话术。；内部说明”拼接不同语义块。
    # 该结构边界与业务领域无关，必须在进入 canned response 前截断。
    generated_boundary = re.search(r"[。！？!?]\s*[；;]", value)
    if generated_boundary:
        value = value[: generated_boundary.start() + 1]
    return value.strip(" \t，,。；;：:‘’“”'\"「」")


def is_fixed_script_candidate(value: str) -> bool:
    """Reject route fragments and joined alternatives masquerading as speech."""
    text = str(value or "").strip()
    return bool(
        len(text) >= 4
        and "→" not in text
        and "->" not in text
        and not re.search(r"\s/\s", text)
    )


def extract_fixed_scripts(text: str) -> List[str]:
    """Extract one or more scripts even when Chinese quote marks are unbalanced."""
    source = str(text or "")
    labels = list(_SCRIPT_LABEL_RE.finditer(source))
    scripts: List[str] = []
    for idx, match in enumerate(labels):
        end = labels[idx + 1].start() if idx + 1 < len(labels) else len(source)
        script = _clean_script_segment(source[match.end():end])
        if is_fixed_script_candidate(script):
            scripts.append(script)

    # Pair matching quote marks; adjacent closing/opening quotes may enclose a route, not speech.
    index = 0
    while index < len(source):
        closing_quote = _QUOTE_PAIRS.get(source[index])
        if not closing_quote:
            index += 1
            continue
        closing = _matching_quote_end(source, index)
        if closing < 0:
            index += 1
            continue
        prefix = source[max(0, index - 48):index]
        value = source[index + 1:closing].strip()
        speech_context = re.search(
            r"(?:告知|呈现|播报|发送|给出|提示|回复|说出|使用话术|机器人)\s*[:：，,]?\s*$"
            r"|(?:客户|用户).{0,24}(?:时|后)[，,:：]?\s*$"
            r"|(?:→|->)\s*(?:客户|用户).{0,24}(?:→|->)\s*$",
            prefix,
        )
        if speech_context and is_fixed_script_candidate(value) and not re.match(r"^(?:若|如果|当)", value):
            scripts.append(value)
        index = closing + 1

    output: List[str] = []
    seen: set[str] = set()
    for script in scripts:
        key = _compact(script)
        if key and key not in seen:
            seen.add(key)
            output.append(script)
    return output


def derive_execution_instruction(node: Dict[str, Any]) -> str:
    """Describe the node action and retain its exact source scripts."""
    def without_section(value: Any) -> str:
        return re.sub(
            r"^(?:节点\s*)?\d+(?:\.\d+)*\s*[.、)）:：]?\s*",
            "",
            str(value or "").strip(),
        ).strip(" ，,。")

    source = str(node.get("source_body") or node.get("node_key_info") or "").strip()
    scripts = _merge_fixed_scripts(
        node.get("fixed_scripts"),
        [] if str(node.get("hierarchy_kind") or "") == "bracketed_node"
        else extract_fixed_scripts(source),
    )

    def with_scripts(action: str) -> str:
        missing = [script for script in scripts if script not in action]
        return "；".join(
            part for part in [action, *(f"固定话术：“{script}”" for script in missing)] if part
        )

    name = without_section(node.get("node_name") or node.get("title"))
    name = re.split(r"\s*(?:话术\s*\d*\s*[:：]|->|→)", name, maxsplit=1)[0]
    name = re.split(r"[；;。]", name, maxsplit=1)[0].strip()
    explicit = str(node.get("instruction") or "").strip()
    if explicit and without_section(explicit) not in {
        without_section(source),
        without_section(node.get("node_key_info")),
        name,
    }:
        return with_scripts(explicit)

    actions: List[str] = []
    for clause in re.split(r"[；;\n]+", source):
        clause = clause.strip(" ，,。")
        if not clause or _SCRIPT_LABEL_RE.search(clause):
            continue
        if "→" in clause or "->" in clause:
            continue
        if re.search(r"(?:进入|转入|跳转|返回|回到)\s*节点\s*\d", clause):
            continue
        if clause and clause != name and clause not in actions:
            actions.append(clause)
    if actions:
        return with_scripts("；".join(actions[:2]))
    if (
        re.search(r"(?:流程|阶段|环节|flow|stage|process)$", name, re.I)
        and not scripts
        and not node.get("transitions")
    ):
        return ""
    return with_scripts(name)


def preserve_confirmed_node_scripts(
    refined: Dict[str, Any], confirmed: Dict[str, Any]
) -> Dict[str, Any]:
    """Keep confirmed source utterances when a later planner rewrites prose."""
    node = dict(refined)
    scripts = _confirmed_node_scripts(confirmed)
    if not scripts:
        return node
    node["fixed_scripts"] = scripts
    confirmed_instruction = str(confirmed.get("instruction") or "").strip()
    if _instruction_preserves_scripts(confirmed_instruction, scripts):
        node["instruction"] = confirmed_instruction
        return node
    current = str(node.get("instruction") or "").strip()
    if _instruction_preserves_scripts(current, scripts):
        return node
    action = _instruction_action_without_scripts(
        node.get("instruction"), scripts, fallback=str(node.get("node_name") or "")
    )
    node["instruction"] = _render_instruction_with_scripts(action, scripts)
    return node


def _confirmed_node_scripts(node: Dict[str, Any]) -> List[str]:
    explicit_scripts = extract_fixed_scripts(str(node.get("instruction") or ""))
    source = str(node.get("source_body") or node.get("node_key_info") or "").strip()
    scripts = _merge_fixed_scripts(explicit_scripts, extract_fixed_scripts(source))
    return scripts if scripts else [
        script for script in _merge_fixed_scripts(node.get("fixed_scripts"), [])
        if is_fixed_script_candidate(script)
    ]


def _instruction_preserves_scripts(instruction: str, scripts: Sequence[str]) -> bool:
    text = str(instruction or "").strip()
    return bool(
        text
        and "反馈分支：" not in text
        and "→" not in text
        and "->" not in text
        and all(text.count(script) == 1 for script in scripts)
    )


def _instruction_action_without_scripts(
    instruction: Any, scripts: Sequence[str], *, fallback: str
) -> str:
    text = str(instruction or "").strip()
    text = text.split("反馈分支：", 1)[0].strip().rstrip("；; ")
    label = re.search(
        r"(?:参考|示例|标准|固定|对话|提示|再见|挽留)?话术\s*\d*\s*[:：]",
        text,
    )
    if label:
        text = text[: label.start()]
    else:
        for script in scripts:
            text = text.replace(f"“{script}”", "").replace(script, "")
        if re.search(r"[“‘「『][^”’」』]*$", text):
            text = re.split(r"[“‘「『]", text, maxsplit=1)[0]
    text = re.sub(
        r"[，,；;]?\s*(?:并)?(?:使用|播报|说出)(?:以下)?\s*$",
        "",
        text,
    ).strip(" ，,；;\n")
    return text or str(fallback or "").strip()


def _render_instruction_with_scripts(action: str, scripts: Sequence[str]) -> str:
    script_line = "固定话术：" + "；".join(f"“{script}”" for script in scripts)
    return "\n".join(part for part in (action, script_line) if part)


def restore_confirmed_scripts_in_journey(
    journey: Dict[str, Any], backbone_nodes: Sequence[Dict[str, Any]]
) -> Tuple[Dict[str, Any], List[str]]:
    """Restore exact confirmed utterances after all Journey content mutators."""
    result = dict(journey)
    source_by_id = {
        str(node.get("node_id") or ""): node
        for node in backbone_nodes
        if isinstance(node, dict) and node.get("node_id")
    }
    patches: List[str] = []
    states: List[Dict[str, Any]] = []
    for original in result.get("sop_states") or []:
        if not isinstance(original, dict):
            continue
        state = dict(original)
        state_id = str(state.get("state_id") or "")
        source = source_by_id.get(state_id) or {}
        scripts = _confirmed_node_scripts(source)
        if scripts:
            metadata = dict(state.get("metadata") or {})
            contract = dict(metadata.get("source_contract") or {})
            contract["fixed_scripts"] = list(scripts)
            current_instruction = str(state.get("instruction") or "").strip()
            source_instruction = str(source.get("instruction") or "").strip()
            source_choice = metadata.get("source_choice_route")
            if _instruction_preserves_scripts(source_instruction, scripts):
                instruction = source_instruction
            elif _instruction_preserves_scripts(current_instruction, scripts):
                instruction = current_instruction
            else:
                action = _instruction_action_without_scripts(
                    current_instruction, scripts,
                    fallback=str(state.get("state_name") or source.get("node_name") or ""),
                )
                instruction = _render_instruction_with_scripts(action, scripts)
            choice_instruction = (
                str(source_choice.get("instruction") or "").strip()
                if isinstance(source_choice, dict) else ""
            )
            if choice_instruction and choice_instruction not in instruction:
                instruction = (instruction.rstrip() + "\n" + choice_instruction).strip()
            action = _instruction_action_without_scripts(
                instruction, scripts,
                fallback=str(state.get("state_name") or source.get("node_name") or ""),
            )
            contract["action"] = action
            metadata["source_contract"] = contract
            state["metadata"] = metadata
            rebuilt_chat = f"执行动作：{instruction}"
            for field, value in (("instruction", instruction), ("chat_state", rebuilt_chat)):
                if str(state.get(field) or "").strip() != value:
                    patches.append(f"{state_id}.{field}")
                state[field] = value
        else:
            chat_state = str(state.get("chat_state") or "").strip()
            if "反馈分支：" in chat_state:
                action_text = chat_state.split("反馈分支：", 1)[0].strip().rstrip("；; ")
                state["chat_state"] = action_text or str(state.get("instruction") or "").strip()
                patches.append(f"{state_id}.chat_state")
        states.append(state)
    result["sop_states"] = states
    return result, patches


def restore_conditional_scripts_in_journey(
    journey: Dict[str, Any], manifest: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """Reattach a sourced customer condition to its existing quoted reply."""
    result = dict(journey)
    states = [dict(state) for state in result.get("sop_states") or [] if isinstance(state, dict)]
    by_id = {str(state.get("state_id") or ""): state for state in states}
    patches: List[str] = []

    def signature(text: str) -> str:
        without_slots = re.sub(
            r"\{\{[^{}]+\}\}|\{[^{}]+\}|【[^】]+】", "SLOTPLACEHOLDER", text
        )
        return _compact(without_slots)

    for requirement in (manifest or {}).get("requirements") or []:
        if not isinstance(requirement, dict) or requirement.get("type") != "fixed_script":
            continue
        state_id = str(requirement.get("expected_scope") or "")
        condition = str(requirement.get("condition") or "").strip()
        source_script = str(requirement.get("text") or "").strip()
        script_key = signature(source_script)
        state = by_id.get(state_id)
        if not state or not condition or not script_key:
            continue
        if requirement.get("extractor") != "numbered_local_script_v1":
            source_quote = str((requirement.get("source_ref") or {}).get("quote") or "")
            if condition not in source_quote or source_script not in source_quote:
                continue
            existing = " ".join(str(state.get(field) or "") for field in ("instruction", "chat_state"))
            if script_key in signature(existing):
                continue
            addition = f"{condition}时，使用话术：“{source_script}”"
            for field in ("instruction", "chat_state"):
                current = str(state.get(field) or "").rstrip()
                state[field] = (current + "\n" + addition).strip()
                patches.append(f"{state_id}.{field}")
            continue
        instruction = str(state.get("instruction") or "")
        matches: List[str] = []
        index = 0
        while index < len(instruction):
            if instruction[index] not in _QUOTE_PAIRS:
                index += 1
                continue
            end = _matching_quote_end(instruction, index)
            if end < 0:
                index += 1
                continue
            candidate = instruction[index + 1:end]
            if signature(candidate) == script_key:
                matches.append(instruction[index:end + 1])
            index = end + 1
        if not matches:
            source_script = str(requirement.get("text") or "")
            source_slots = list(re.finditer(r"\{\{[^{}]+\}\}|\{[^{}]+\}|【[^】]+】", source_script))
            if len(source_slots) == 1:
                fragments = [
                    _compact(source_script[:source_slots[0].start()]),
                    _compact(source_script[source_slots[0].end():]),
                ]
                truncated = []
                for quoted in re.finditer(r"[“\"](?P<body>[^”\"]+)[”\"]", instruction):
                    body = quoted.group("body")
                    bound_slots = re.findall(r"\{\{[^{}]+\}\}", body)
                    if len(bound_slots) != 1:
                        continue
                    body_parts = re.split(r"\{\{[^{}]+\}\}", body, maxsplit=1)
                    if not any(
                        len(part) >= 4 and part in fragment
                        for part in (_compact(body_parts[0]), _compact(body_parts[1]))
                        for fragment in fragments
                    ):
                        continue
                    if any(
                        len(part) >= 4 and part not in script_key
                        for part in (_compact(body_parts[0]), _compact(body_parts[1]))
                    ):
                        continue
                    rendered = (
                        source_script[:source_slots[0].start()]
                        + bound_slots[0]
                        + source_script[source_slots[0].end():]
                    )
                    truncated.append((quoted.group(0), f"“{rendered}”"))
                if len(truncated) == 1:
                    old_quote, full_quote = truncated[0]
                    for field in ("instruction", "chat_state"):
                        current = str(state.get(field) or "")
                        if current.count(old_quote) != 1:
                            continue
                        replacement = f"{condition}时，使用固定话术：{full_quote}"
                        state[field] = re.sub(
                            r"(?:原文)?固定话术：\s*$",
                            "",
                            current.split(old_quote, 1)[0],
                        ) + replacement + current.split(old_quote, 1)[1]
                        patches.append(f"{state_id}.{field}")
                    continue
        if len(matches) != 1:
            continue
        quoted_script = matches[0]
        for field in ("instruction", "chat_state"):
            current = str(state.get(field) or "")
            if condition in current or quoted_script not in current:
                continue
            label = re.compile(r"(?:原文)?固定话术：\s*" + re.escape(quoted_script))
            replacement = f"{condition}时，使用固定话术：{quoted_script}"
            revised = label.sub(replacement, current, count=1)
            if revised == current:
                revised = current.replace(
                    quoted_script, f"{condition}时，使用话术：{quoted_script}", 1
                )
            state[field] = revised
            patches.append(f"{state_id}.{field}")
    result["sop_states"] = states
    return result, patches


def validate_restored_chat_states(
    journey: Dict[str, Any], backbone_nodes: Sequence[Dict[str, Any]]
) -> List[str]:
    """Check the published chat text after source-script restoration."""
    source_by_id = {
        str(node.get("node_id") or ""): node
        for node in backbone_nodes
        if isinstance(node, dict) and node.get("node_id")
    }
    issues: List[str] = []
    for state in journey.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        state_id = str(state.get("state_id") or "")
        scripts = _confirmed_node_scripts(source_by_id.get(state_id) or {})
        if not scripts:
            continue
        chat_state = str(state.get("chat_state") or "")
        for script in scripts:
            if chat_state.count(script) != 1:
                issues.append(f"{state_id}: fixed script must occur exactly once in chat_state")
        if "→" in chat_state or "->" in chat_state:
            issues.append(f"{state_id}: route marker leaked into chat_state")
    return issues


def _merge_fixed_scripts(existing: Any, extracted: Sequence[str]) -> List[str]:
    """保留结构化话术，并按规范化文本合并显式标签提取结果。"""

    values = existing if isinstance(existing, list) else []
    output: List[str] = []
    seen: set[str] = set()
    for raw in [*values, *extracted]:
        value = str(raw or "").strip()
        key = _compact(value)
        if value and key and key not in seen:
            seen.add(key)
            output.append(value)
    return output


def _children_map(nodes: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    output: Dict[str, List[str]] = {}
    ids = {str(node.get("node_id") or "") for node in nodes}
    for node in nodes:
        node_id = str(node.get("node_id") or "")
        parent_id = str(node.get("parent_node_id") or "")
        if node_id and parent_id in ids:
            output.setdefault(parent_id, []).append(node_id)
    return output


def _strip_section_prefix(text: str) -> str:
    return _SECTION_PREFIX_RE.sub("", str(text or ""), count=1).strip()


def _child_relation(parent: Dict[str, Any], children: Sequence[Dict[str, Any]]) -> str:
    """Classify numbered children as alternatives or ordered substeps.

    Numbering alone is not enough: ``3.1/3.2/3.3`` often describes an ordered
    workflow, while ``1.2.1/1.2.2`` may be mutually exclusive outcomes.
    """
    if not children:
        return ""
    child_ids = {str(child.get("node_id") or "") for child in children}
    explicit_branches = {
        str(edge.get("target_state_id") or "")
        for edge in parent.get("transitions") or []
        if isinstance(edge, dict)
        and edge.get("source") == "sop_explicit_branch_list"
        and str(edge.get("evidence") or "").strip()
    }
    if len(explicit_branches & child_ids) >= 2:
        return "branch"
    child_texts = [_strip_section_prefix(_node_text(child)) for child in children]
    parent_text = _strip_section_prefix(_node_text(parent))
    nonempty = [text for text in child_texts if text]
    sequential_hits = sum(1 for text in nonempty if _SEQUENTIAL_CHILD_RE.search(text))
    branch_hits = sum(1 for text in nonempty if _BRANCH_CHILD_RE.search(text))
    # A single sequential marker must not hide exclusive 客户/系统 outcomes
    # (e.g. 3.4.1 点击卡片 vs 3.4.2 坚持立即结清).
    if sequential_hits and sequential_hits >= max(1, branch_hits) and sequential_hits == len(nonempty):
        return "sequence"
    if sequential_hits and not branch_hits:
        return "sequence"
    if _DECISION_CONTAINER_RE.search(parent_text):
        return "branch"
    if branch_hits >= 2 or (nonempty and all(_BRANCH_CHILD_RE.search(text) for text in nonempty)):
        return "branch"
    return "sequence"


def _condition_before(text: str, position: int) -> str:
    prefix = str(text or "")[:position]
    # Prefer the complete business clause immediately before the route. The
    # legacy regex stops on commas inside examples such as （如：“是的”“对”）
    # and used to emit half a quote as the transition condition.
    quote_closers = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"', "'": "'"}
    closer_to_opener = {closer: opener for opener, closer in quote_closers.items()}
    quote_stack: List[str] = []
    paren_depth = 0
    clause_start = -1
    for index, char in enumerate(prefix):
        if char in quote_closers:
            if char in {'"', "'"} and quote_stack and quote_stack[-1] == char:
                quote_stack.pop()
            else:
                quote_stack.append(char)
            continue
        if char in closer_to_opener and quote_stack and quote_stack[-1] == closer_to_opener[char]:
            quote_stack.pop()
            continue
        if quote_stack:
            continue
        if char in "（(":
            paren_depth += 1
            continue
        if char in "）)":
            paren_depth = max(0, paren_depth - 1)
            continue
        if paren_depth == 0 and char in "；;。\n":
            clause_start = index
    nearby = prefix[clause_start + 1 :].strip(" ，,：:")
    masked_nearby = _mask_quoted_content(nearby)
    if (
        re.match(r"\s*(?:->|→)", str(text or "")[position:])
        and 2 <= len(nearby) <= 120
        and re.search(r"(?:仍|再次|已|未|无|没有|成功|失败|拒绝|同意|确认)", masked_nearby)
        and not _SCRIPT_LABEL_RE.search(nearby)
    ):
        return re.sub(r"^(?:若|如果|当)\s*", "", nearby).strip()
    arrows = list(re.finditer(r"(?:->|→)", masked_nearby))
    if arrows:
        arrow = arrows[-1]
        head = nearby[: arrow.start()].strip(" ，,：:")
        head = re.sub(r"^(?:若|如果|当)\s*", "", head).strip()
        tail = nearby[arrow.end() :].strip(" ，,：:")
        option = re.split(r"[，,]", tail)[-1].strip(" ，,：:")
        if re.fullmatch(r"(?:进入|转入|返回|回到|跳转到?|节点|第)", option):
            option = ""
        needs_inherited_actor = bool(
            re.match(r"^(?:回答|回复|选择|表示)", head)
        )
        if (
            head
            and not needs_inherited_actor
            and not _SCRIPT_LABEL_RE.search(head)
            and len(head) <= 140
            and len(option) <= 60
        ):
            return f"{head}且{option}" if option else head
    # Nested route lists commonly omit the repeated actor, for example:
    # “商家无法确认页面……若回答‘立即签约’→进入节点3.5”. The nearest
    # “若回答/若回复” clause owns the route and inherits the latest explicit
    # actor instead of inheriting the outer “无法确认” condition.
    implicit_answer_markers = list(
        re.finditer(
            r"(?:若|如果|当)\s*(?:仍\s*)?(?:回答|回复|选择|表示)",
            masked_nearby,
        )
    )
    if implicit_answer_markers:
        marker = implicit_answer_markers[-1]
        actors = list(
            re.finditer(
                r"(?:客户|用户|商家|商户|接听人)",
                masked_nearby[: marker.start()],
            )
        )
        if not actors:
            actors = list(
                re.finditer(
                    r"(?:客户|用户|商家|商户|接听人)",
                    _mask_quoted_content(prefix[: clause_start + 1]),
                )
            )
        actor = actors[-1].group(0) if actors else "客户"
        complete = nearby[marker.start() :].strip(" ，,：:")
        complete = re.sub(r"^(?:若|如果|当)\s*", "", complete).strip()
        complete = re.split(r"(?:->|→)", complete, maxsplit=1)[0].strip(" ，,：:")
        if complete and len(complete) <= 180:
            return actor + complete
    markers = list(
        re.finditer(
            r"(?:若|如果|当)?\s*(?:客户|用户|商家|商户|接听人|系统|页面|查询结果)",
            masked_nearby,
        )
    )
    if markers:
        complete = nearby[markers[-1].start() :].strip(" ，,：:")
        complete = re.sub(r"^(?:若|如果|当)\s*", "", complete).strip()
        if complete.startswith(("“", '"', "「", "『")):
            after_script = re.search(
                r"[”\"」』]\s*((?:若|如果|当)?\s*"
                r"(?:客户|用户|商家|商户|接听人|系统|页面|查询结果).*)$",
                complete,
            )
            if after_script:
                complete = after_script.group(1).strip()
        complete = re.split(r"(?:->|→)", complete, maxsplit=1)[0].strip(" ，,：:")
        if complete and len(complete) <= 180:
            return complete
    masked_prefix = _mask_quoted_content(prefix)
    matches = list(_CONDITION_RE.finditer(masked_prefix))
    if matches:
        start, end = matches[-1].span(1)
        condition = prefix[start:end].strip()
        if condition.startswith(("“", '"', "「", "『")):
            after_script = re.search(
                r"[”\"」』]\s*((?:若|如果|当)?\s*"
                r"(?:客户|用户|商家|商户|接听人|系统|页面|查询结果).*)$",
                condition,
            )
            if after_script:
                condition = after_script.group(1).strip()
        if re.fullmatch(r"(?:若|如果)?\s*(?:是|否)|否则", condition):
            decisions = list(
                re.finditer(
                    r"(?:判断|确认|核验|检查|查询)\s*"
                    r"(?P<subject>[^，,。；;：:\n]{2,80}?)\s*是否\s*"
                    r"(?P<predicate>[^，,。；;：:\n]{0,60})",
                    prefix[: matches[-1].start()],
                )
            )
            if decisions:
                decision = decisions[-1]
                subject = decision.group("subject").strip()
                predicate = decision.group("predicate").strip()
                basis = f"{subject}{predicate}".strip()
                negative = bool(re.search(r"(?:否|否则)$", condition))
                if basis:
                    return (
                        f"系统或客户确认{basis}不成立"
                        if negative
                        else f"系统或客户确认{basis}成立"
                    )
        return condition
    return "本节点处理完成"


def _is_terminal_reference_target(text: str) -> bool:
    value = str(text or "").strip()
    return bool(value and (_TERMINAL_RE.search(value) or _END_RE.search(value) or _HANDOFF_RE.search(value)))


def _arrow_target_has_explicit_resolution(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    if _ANSWER_ROUTING_PLACEHOLDER_RE.search(value):
        return True
    if _NUMERIC_REFERENCE_RE.search(value) or _NAMED_REFERENCE_RE.search(value):
        return True
    return _is_terminal_reference_target(value)


def _arrow_named_target_phrase(text: str) -> str:
    """Return the named target part of an arrow chain after script text."""
    value = str(text or "").strip(" ，,；;。")
    if not value:
        return ""
    parts = [part.strip(" ，,；;。") for part in re.split(r"(?:->|→)", value) if part.strip(" ，,；;。")]
    for part in reversed(parts or [value]):
        if _SCRIPT_LABEL_RE.match(part):
            continue
        if _arrow_target_has_explicit_resolution(part):
            return ""
        return _SCRIPT_LABEL_RE.split(part, maxsplit=1)[0].strip(" ，,；;。")
    return ""


def _is_negated_reference_context(text: str, position: int) -> bool:
    prefix = str(text or "")[:position]
    window = prefix[-24:]
    return bool(_NEGATED_REFERENCE_RE.search(window))


def _title_basis_text(text: str) -> str:
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return ""
    arrow = re.search(r"(?:->|→)", value)
    if not arrow:
        return value
    left, right = re.split(r"(?:->|→)", value, maxsplit=1)
    left = left.strip()
    right = right.strip()
    right_head = re.split(r"[，,。；;：:]", right, maxsplit=1)[0].strip()
    if right_head and _TITLE_ROUTE_HINT_RE.search(right_head):
        return left or right
    if left and len(left) >= len(right_head or ""):
        return left
    return right or left


def _numeric_reference_sections(text: str, start: int) -> List[str]:
    window = str(text or "")[start:]
    cut = len(window)
    for sep in ("，", ",", "；", ";", "。", "\n"):
        pos = window.find(sep)
        if pos != -1 and pos < cut:
            cut = pos
    window = window[:cut]
    first = re.search(r"(?:节点\s*)?(?P<section>\d+(?:\.\d+){0,4})(?![\d.%％])", window)
    if not first:
        return []
    sections: List[str] = [first.group("section")]
    for match in _NUMERIC_ADDITIONAL_TARGET_RE.finditer(window[first.end() :]):
        section = match.group("section")
        if section not in sections:
            sections.append(section)
    return sections


def _target_core(text: str) -> str:
    value = str(text or "")
    value = _SCRIPT_LABEL_RE.split(value, maxsplit=1)[0]
    value = re.sub(
        r"^(?:则|并|继续|进入|转入|回到|返回|后续|下一步|proceed(?:s)? to|continue(?:s)? to|"
        r"enter(?:s)?|return(?:s)? to|restart(?:s)? from)\s*",
        "",
        value,
        flags=re.IGNORECASE,
    ).strip()
    value = re.sub(r"(?:流程|阶段|环节|flow|stage|process)\s*$", "", value, flags=re.IGNORECASE).strip()
    return _compact(value)


def _match_named_target(
    query: str,
    *,
    source_id: str,
    nodes: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    query_core = _target_core(query)
    if len(query_core) < 4:
        return {}, False
    ranked: List[Tuple[float, Dict[str, Any]]] = []
    parent_ids = {
        str(item.get("parent_node_id") or "")
        for item in nodes
        if str(item.get("parent_node_id") or "")
    }
    for node in nodes:
        node_id = str(node.get("node_id") or "")
        if not node_id or node_id == source_id:
            continue
        # Named references resolve to declarations/containers, not another branch
        # sentence that happens to repeat the same target phrase.
        if int(node.get("level") or 1) > 1 and node_id not in parent_ids:
            continue
        candidates = list(
            dict.fromkeys(
                candidate
                for candidate in (
                    _target_core(node.get("node_name")),
                    _target_core(node.get("title")),
                    _target_core(_node_text(node)),
                )
                if candidate
            )
        )
        if not candidates:
            continue
        candidate_scores: List[float] = []
        for candidate in candidates:
            if candidate.startswith(query_core) or query_core.startswith(candidate):
                candidate_scores.append(1.0)
            elif query_core in candidate or candidate in query_core:
                candidate_scores.append(
                    min(len(query_core), len(candidate))
                    / max(len(query_core), len(candidate))
                    + 0.35
                )
            else:
                qgrams = {
                    query_core[i : i + 2]
                    for i in range(max(0, len(query_core) - 1))
                }
                cgrams = {
                    candidate[i : i + 2]
                    for i in range(max(0, len(candidate) - 1))
                }
                candidate_scores.append(
                    len(qgrams & cgrams) / max(1, len(qgrams))
                )
        score = max(candidate_scores)
        if int(node.get("level") or 1) <= 1:
            score += 0.08
        ranked.append((score, node))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked or ranked[0][0] < 0.62:
        return {}, False
    ambiguous = len(ranked) > 1 and abs(ranked[0][0] - ranked[1][0]) < 0.08
    return ({} if ambiguous else ranked[0][1]), ambiguous


def _initial_condition_label(text: str, *, has_children: bool) -> str:
    source = _title_basis_text(text)
    condition = re.match(
        r"(?:(?:若|如果|如|当)|(?:if|when|unless))?\s*(?P<cond>[^，,。；;：:.]{2,48})",
        source,
        re.IGNORECASE,
    )
    value = condition.group("cond").strip() if condition else ""
    value = re.sub(r"^(?:客户|用户)以", "", value)
    if "表示肯定" in value or value in {"肯定", "客户肯定"}:
        return "客户肯定回应"
    if "拒绝" in value:
        if has_children:
            return "拒绝原因判断"
        if re.search(r"挽留|顾虑", source):
            return "客户拒绝挽留"
    if value:
        return value[:20]
    return "条件分支处理"


def _terminal_class(text: str) -> str:
    source = str(text or "")
    if _HANDOFF_RE.search(source):
        return "handoff"
    if _END_RE.search(source):
        return "end"
    return ""


def _mask_quoted_content(text: str) -> str:
    """Mask paired quote spans so customer-facing copy is not parsed as control flow."""
    source = str(text or "")
    chars = list(source)
    pairs = {"“": "”", "‘": "’", "「": "」", "『": "』"}
    closing = {right: left for left, right in pairs.items()}
    stack: List[Tuple[str, int]] = []
    straight_start: Dict[str, int] = {}
    spans: List[Tuple[int, int]] = []
    for index, char in enumerate(source):
        if char in {'"', "'"}:
            if char in straight_start:
                spans.append((straight_start.pop(char), index))
            else:
                straight_start[char] = index
            continue
        if char in pairs:
            stack.append((char, index))
            continue
        if char in closing and stack:
            for stack_index in range(len(stack) - 1, -1, -1):
                opener, start = stack[stack_index]
                if opener != closing[char]:
                    continue
                del stack[stack_index:]
                if not stack:
                    spans.append((start, index))
                break
    for start, end in spans:
        for pos in range(start, end + 1):
            if chars[pos] not in "\r\n":
                chars[pos] = " "
    return "".join(chars)


def _terminal_branches(text: str) -> List[Dict[str, str]]:
    output: List[Dict[str, str]] = []
    control_text = _mask_quoted_content(text)
    clauses = re.split(r"[；;。]|(?<=[.!?])\s+", control_text)
    for clause_index, clause in enumerate(clauses):
        if not _TERMINAL_RE.search(clause):
            continue
        # A named/numeric "enter the closing flow" reference must keep its
        # explicit target instead of being collapsed into an immediate sink.
        if _NAMED_REFERENCE_RE.search(clause) or _NUMERIC_REFERENCE_RE.search(clause):
            continue
        conditions = list(_CONDITION_RE.finditer(clause))
        if not conditions:
            continue
        # A line-leading condition defines the parent -> child branch; it is not
        # another terminal edge from inside the child state. Nested/later clauses are.
        condition = conditions[-1]
        if clause_index == 0 and condition.start() == 0 and len(conditions) == 1:
            continue
        output.append(
            {
                "condition": condition.group(1).strip(),
                "terminal_class": _terminal_class(clause),
                "evidence": clause.strip(),
            }
        )
    return output


def _conditional_outcomes(text: str) -> List[Dict[str, str]]:
    """Extract nested conditional outcomes that do not have a named target.

    The line-leading condition usually represents the parent-to-child edge. Later
    conditions inside the same numbered item represent outcomes owned by that
    state and must not be replaced with a generic document-order fallthrough.
    """
    output: List[Dict[str, str]] = []
    control_text = _mask_quoted_content(text)
    outcome_index = 0
    for clause_index, clause_match in enumerate(re.finditer(r"[^；;。]+", control_text)):
        clause = clause_match.group(0)
        original_clause = str(text or "")[clause_match.start() : clause_match.end()]
        conditions = list(_CONDITION_RE.finditer(clause))
        for condition_index, match in enumerate(conditions):
            prefix = clause[: match.start()].strip(" ，,：:")
            if clause_index == 0 and condition_index == 0 and not prefix:
                # The numbered item's leading condition is handled by its parent.
                continue
            action_end = (
                conditions[condition_index + 1].start()
                if condition_index + 1 < len(conditions)
                else len(clause)
            )
            control_action = clause[match.end() : action_end].strip(" ，,：:")
            control_action = re.sub(r"^(?:则|那么)\s*", "", control_action).strip()
            original_action = original_clause[match.end() : action_end].strip(" ，,：:")
            original_action = re.sub(r"^(?:则|那么)\s*", "", original_action).strip()
            if not control_action:
                continue
            control_evidence = clause[match.start() : action_end].strip(" ，,：:")
            evidence = original_clause[match.start() : action_end].strip(" ，,：:")
            # Explicit references and explicit end/handoff outcomes are compiled
            # by reference_edges / terminal_branches respectively.
            named_reference = _NAMED_REFERENCE_RE.search(control_evidence)
            named_target = (
                str(named_reference.group("target") or "").strip()
                if named_reference
                else ""
            )
            if (
                _NUMERIC_REFERENCE_RE.search(control_evidence)
                or (
                    named_reference
                    and not re.search(r"^(?:下一步|后续)(?:流程|阶段|环节)?$", named_target)
                )
                or _ARROW_RE.search(control_evidence)
                or _TERMINAL_RE.search(control_action)
            ):
                continue
            if _UNTARGETED_CONTINUE_RE.search(control_action):
                outcome_type = "continue"
            elif not _BRANCH_ACTION_RE.search(control_action):
                continue
            elif _STAY_ACTION_RE.search(original_action):
                outcome_type = "stay"
            elif _EXTERNAL_ACTION_RE.search(control_action):
                outcome_type = "external"
            else:
                outcome_type = "stop"
            outcome_index += 1
            output.append(
                {
                    "outcome_id": f"outcome_{outcome_index:02d}",
                    "condition": match.group(1).strip(),
                    "action": original_action or control_action,
                    "outcome_type": outcome_type,
                    "evidence": evidence,
                }
            )
    return output


def _dedupe_reference_edges(edges: Iterable[Dict[str, str]]) -> List[Dict[str, str]]:
    output: List[Dict[str, str]] = []
    seen: set[Tuple[str, str]] = set()
    for edge in edges:
        target = str(edge.get("target_section_path") or "")
        condition = str(edge.get("condition") or "")
        key = (target, _compact(condition))
        if target and key not in seen:
            seen.add(key)
            output.append(edge)
    return output


def annotate_hierarchy_semantics(
    nodes: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Annotate formatted source nodes and resolve evidence-backed stage references."""
    output = [dict(node) for node in nodes if isinstance(node, dict)]
    by_section = {
        str(node.get("section_path") or "").strip(): node
        for node in output
        if str(node.get("section_path") or "").strip()
    }
    # Some business SOPs use display labels such as ``节点6`` while their
    # parsed section_path follows a different outline. Resolve those labels as
    # first-class aliases instead of silently falling back to document order.
    by_node_label: Dict[str, List[Dict[str, Any]]] = {}
    for candidate in output:
        label_text = " ".join(
            str(candidate.get(key) or "")
            for key in ("node_name", "title", "source_body")
        )
        label_match = re.search(r"(?:^|[\s：:])节点\s*(\d+(?:\.\d+){0,4})(?![\d.])", label_text)
        if label_match:
            by_node_label.setdefault(label_match.group(1), []).append(candidate)
        # Markdown headings keep their structural path as H1/H2, while SOP
        # prose commonly refers to the visible heading number ("节点2"). Add
        # that source number as an alias without changing hierarchy metadata.
        if str(candidate.get("hierarchy_kind") or "").strip().lower() == "markdown_heading":
            heading_label = str(
                candidate.get("source_body")
                or candidate.get("node_name")
                or candidate.get("title")
                or ""
            ).strip()
            heading_match = re.match(
                r"^(?:#{1,6}\s*)?(\d+(?:\.\d+){0,4})(?=$|[\s.、)）:：*])",
                heading_label,
            )
            if heading_match:
                by_node_label.setdefault(heading_match.group(1), []).append(candidate)
    children = _children_map(output)
    by_id = {
        str(node.get("node_id") or ""): node
        for node in output
        if str(node.get("node_id") or "")
    }
    diagnostics: List[Dict[str, Any]] = []

    for node in output:
        node_id = str(node.get("node_id") or "")
        section = str(node.get("section_path") or "")
        text = _node_text(node)
        is_source_completion = (
            str(node.get("hierarchy_kind") or "").strip().lower()
            in {"source_completion", "source_terminal"}
        )
        if str(node.get("hierarchy_kind") or "").strip().lower() == "source_terminal":
            node["is_end_state"] = True
            node["transitions"] = []
        node["source_unit_id"] = section or node_id
        node["source_body"] = text
        node["fixed_scripts"] = _merge_fixed_scripts(
            node.get("fixed_scripts"),
            extract_fixed_scripts(text),
        )
        node["slots"] = extract_sop_slots(text)
        # Source-completion answers carry explicit structured topology. Their
        # in-node exception guidance must not be reinterpreted as graph edges.
        node["terminal_branches"] = [] if is_source_completion else _terminal_branches(text)
        node["branch_outcomes"] = [] if is_source_completion else _conditional_outcomes(text)
        for index, outcome in enumerate(node["branch_outcomes"], start=1):
            outcome["outcome_id"] = f"{section or node_id}:outcome:{index:02d}"

        reference_edges: List[Dict[str, str]] = []
        unresolved: List[str] = []
        unresolved_advisories: List[str] = []
        if is_source_completion:
            for transition in node.get("transitions") or []:
                if not isinstance(transition, dict):
                    continue
                target = by_id.get(str(transition.get("target_state_id") or "")) or {}
                target_section = str(target.get("section_path") or "").strip()
                condition = str(transition.get("condition") or "").strip()
                if target_section and condition:
                    reference_edges.append(
                        {
                            "target_section_path": target_section,
                            "condition": condition,
                            "evidence": condition,
                            "reference_kind": "source_completion_explicit",
                        }
                    )
        for match in ([] if is_source_completion else _NUMERIC_REFERENCE_RE.finditer(text)):
            if _is_negated_reference_context(text, match.start()):
                continue
            target_sections = _numeric_reference_sections(text, match.start())
            if not target_sections:
                continue
            for target_section in target_sections:
                target_node = by_section.get(target_section)
                if target_node is None:
                    label_matches = by_node_label.get(target_section) or []
                    if len(label_matches) == 1:
                        target_node = label_matches[0]
                resolved_section = str((target_node or {}).get("section_path") or "").strip()
                if resolved_section and resolved_section != section:
                    reference_edges.append(
                        {
                            "target_section_path": resolved_section,
                            "condition": _condition_before(text, match.start()),
                            "evidence": match.group(0),
                            "reference_kind": (
                                "numeric" if target_section in by_section else "node_label"
                            ),
                        }
                    )
                elif target_section != section:
                    unresolved_advisories.append(match.group(0))

        arrow = None if is_source_completion else _ARROW_RE.search(text)
        if arrow:
            raw_target = str(arrow.group("target") or "")
            target_phrase = _arrow_named_target_phrase(raw_target)
            if (
                target_phrase
                and not _arrow_target_has_explicit_resolution(raw_target)
                and not _is_negated_reference_context(text, arrow.start())
            ):
                target, ambiguous = _match_named_target(target_phrase, source_id=node_id, nodes=output)
                target_section = str(target.get("section_path") or "")
                if target and target_section:
                    reference_edges.append(
                        {
                            "target_section_path": target_section,
                            "condition": _condition_before(text, arrow.start()),
                            "evidence": arrow.group(0)[:180],
                            "reference_kind": "arrow",
                        }
                    )
                elif not _is_terminal_reference_target(target_phrase):
                    unresolved.append(arrow.group(0)[:180] + (" (ambiguous)" if ambiguous else ""))

        for match in ([] if is_source_completion else _NAMED_REFERENCE_RE.finditer(text)):
            if _is_negated_reference_context(text, match.start()):
                continue
            target_phrase = match.group("target").strip()
            numeric_target = re.search(r"\d+(?:\.\d+){1,4}", target_phrase)
            if numeric_target and numeric_target.group(0) in by_section:
                # Numeric reference extraction above is authoritative and must not
                # produce a second named-reference diagnostic for the same phrase.
                continue
            if _compact(target_phrase) in {"后续流程", "后续节点流程", "下一步流程"}:
                continue
            target, ambiguous = _match_named_target(target_phrase, source_id=node_id, nodes=output)
            target_section = str(target.get("section_path") or "")
            if target and target_section:
                reference_edges.append(
                    {
                        "target_section_path": target_section,
                        "condition": _condition_before(text, match.start()),
                        "evidence": match.group(0),
                        "reference_kind": "named",
                    }
                )
            elif len(_target_core(target_phrase)) >= 4 and not _is_terminal_reference_target(target_phrase):
                unresolved.append(match.group(0) + (" (ambiguous)" if ambiguous else ""))

        reference_edges = _dedupe_reference_edges(reference_edges)
        node["reference_edges"] = reference_edges
        node["reference_section_paths"] = list(
            dict.fromkeys(edge["target_section_path"] for edge in reference_edges)
        )

        has_children = bool(children.get(node_id))
        mixed_exit_text = bool(
            _TERMINAL_RE.search(text)
            and re.search(
                r"(?:进入|转入|继续|回到|返回|跳转到|proceed|continue|return)",
                text,
                re.IGNORECASE,
            )
        )
        whole_terminal = (
            bool(node.get("is_end_state"))
            or (bool(_TERMINAL_RE.search(text))
            and not node["terminal_branches"]
            and not reference_edges
            and not mixed_exit_text)
        )
        parent = by_id.get(str(node.get("parent_node_id") or "")) or {}
        parent_is_terminal_container = bool(
            parent and re.search(r"(结束|终止|收尾|挂机|closing|wrap.?up)", _node_text(parent), re.IGNORECASE)
        )
        if has_children:
            role = "decision" if re.search(r"(判断|若|按下列|类型|数量|结束对话|determine|if\b|type|number|count)", text, re.IGNORECASE) else "stage"
        elif whole_terminal:
            role = "terminal"
        elif reference_edges and (arrow or re.search(r"(?:进入|转入|回到|返回|从流程|proceed|continue|enter|return|restart)", text, re.IGNORECASE)):
            role = "branch_route"
        elif parent_is_terminal_container:
            role = "terminal"
        elif str(node.get("parent_node_id") or ""):
            role = "branch_action"
        elif int(node.get("level") or 1) <= 1:
            role = "stage"
        else:
            role = "policy"
        node["semantic_role"] = role

        for evidence in unresolved:
            diagnostics.append(
                {
                    "code": "UNRESOLVED_STAGE_REFERENCE",
                    "severity": "blocker",
                    "node_id": node_id,
                    "section_path": section,
                    "evidence": evidence,
                }
            )
        for evidence in unresolved_advisories:
            diagnostics.append(
                {
                    "code": "MISSING_REFERENCED_STAGE",
                    "severity": "advisory",
                    "node_id": node_id,
                    "section_path": section,
                    "evidence": evidence,
                }
            )
        if (
            not has_children
            and _REJECTION_RE.search(text)
            and _RETENTION_RE.search(text)
            and not _OUTCOME_RE.search(text)
        ):
            diagnostics.append(
                {
                    "code": "BRANCH_OUTCOME_UNSPECIFIED",
                    "severity": "advisory",
                    "node_id": node_id,
                    "section_path": section,
                    "evidence": text[:220],
                }
            )

    for parent_id, child_ids in children.items():
        parent = by_id.get(parent_id)
        if not parent:
            continue
        child_nodes = [by_id[child_id] for child_id in child_ids if child_id in by_id]
        relation = _child_relation(parent, child_nodes)
        if relation:
            parent["child_relation"] = relation

    # Replace only ambiguous/duplicate display labels; source_body retains the original text.
    name_counts = Counter(_compact(node.get("node_name")) for node in output if _compact(node.get("node_name")))
    for node in output:
        key = _compact(node.get("node_name"))
        if not key or name_counts[key] < 2:
            continue
        role = str(node.get("semantic_role") or "")
        if role in {"branch_route", "branch_action", "decision"}:
            label = _initial_condition_label(
                _node_text(node),
                has_children=bool(children.get(str(node.get("node_id") or ""))),
            )
            if label and not re.search(r"话术|[“”‘’'\"「」『』]", label):
                node["node_name"] = label
                node["title"] = label

    # Last-resort disambiguation is source-backed and stable, never a similarity merge.
    final_counts = Counter(_compact(node.get("node_name")) for node in output if _compact(node.get("node_name")))
    for node in output:
        key = _compact(node.get("node_name"))
        if key and final_counts[key] > 1:
            section = str(node.get("section_path") or node.get("node_id") or "")
            node["node_name"] = f"{node.get('node_name')}（{section}）"
            node["title"] = node["node_name"]

    return output, diagnostics


__all__ = [
    "annotate_hierarchy_semantics",
    "extract_fixed_scripts",
    "extract_sop_slots",
]
