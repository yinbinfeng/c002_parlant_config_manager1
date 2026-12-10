"""Bind SOP-grounded variables without changing Journey topology."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator, Mapping, MutableMapping, Sequence


_REFERENCE_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_GENERIC_LABEL_RE = re.compile(r"^(?:x+|([a-z])\1{1,3})$", re.IGNORECASE)
_ALIAS_GENERIC_TOKENS = {
    "customer", "cancer", "insurance", "installment", "available", "current",
    "recruiting", "service", "time", "summary",
}


def _semantic_tokens(variable_id: str) -> set[str]:
    normalized = str(variable_id or "").lower().replace("surname", "last_name")
    normalized = normalized.replace("last4", "last_four").replace("plan", "package")
    normalized = normalized.replace("promotion", "offer").replace("title", "name")
    normalized = normalized.replace("organization", "provider").replace("institution", "provider")
    normalized = normalized.replace("benefits", "benefit")
    normalized = normalized.replace("position", "job_name")
    return set(normalized.split("_")) - _ALIAS_GENERIC_TOKENS - {""}


def _is_generic_marker(marker: str) -> bool:
    label = str(marker or "").strip("{}【】 ")
    return bool(label and _GENERIC_LABEL_RE.fullmatch(label))


def _same_grounded_field(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    for field in ("source_marker", "source_literal"):
        left_value = str(left.get(field) or "")
        right_value = str(right.get(field) or "")
        if left_value and right_value and left_value != right_value:
            return False
    left_node = str(left.get("source_node_id") or "")
    right_node = str(right.get("source_node_id") or "")
    if left_node and right_node and left_node != right_node:
        shared_span = str(left.get("source_span") or right.get("source_span") or "")
        if not shared_span or not all(
            shared_span in str(item.get("source_evidence") or "")
            for item in (left, right)
        ):
            return False
    left_span = str(left.get("source_span") or "")
    right_span = str(right.get("source_span") or "")
    if left_span and right_span and left_span != right_span:
        return False
    left_evidence = re.sub(r"[\W_]+", "", str(left.get("source_evidence") or ""))
    right_evidence = re.sub(r"[\W_]+", "", str(right.get("source_evidence") or ""))
    if not left_evidence or not right_evidence or not (
        left_evidence in right_evidence or right_evidence in left_evidence
    ):
        return False
    left_tokens = _semantic_tokens(str(left.get("id") or ""))
    right_tokens = _semantic_tokens(str(right.get("id") or ""))
    return bool(left_tokens and right_tokens and (
        left_tokens <= right_tokens or right_tokens <= left_tokens
    ))


def prepare_canned_scenario_variables(
    agent_root: Path, candidates: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Use explicit global-rule declarations for canned template arguments."""
    prepared = [dict(item) for item in candidates if isinstance(item, Mapping)]
    known_ids = {str(item.get("id") or "") for item in prepared}
    notes: list[str] = []
    guideline_file = agent_root / "01_agent_rules" / "agent_guidelines.json"
    try:
        guideline_payload = json.loads(guideline_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return prepared, notes
    declarations = {
        str(item.get("variable_id") or ""): item
        for item in guideline_payload.get("variables") or []
        if isinstance(item, Mapping) and str(item.get("variable_id") or "")
    }
    if not declarations:
        return prepared, notes

    journey_frames: list[tuple[str, str, str]] = []
    for path in _resource_files(agent_root):
        if not path.as_posix().endswith("/sop.json"):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for state in payload.get("sop_states") or []:
            if not isinstance(state, Mapping):
                continue
            for field in ("instruction", "chat_state"):
                text = str(state.get(field) or "")
                for match in _REFERENCE_RE.finditer(text):
                    variable_id = match.group(1)
                    if variable_id in known_ids:
                        journey_frames.append((
                            variable_id,
                            re.sub(r"\W", "", text[max(0, match.start() - 12):match.start()])[-4:],
                            re.sub(r"\W", "", text[match.end():match.end() + 12])[:5],
                        ))

    for path in _resource_files(agent_root):
        if not path.as_posix().endswith(("/agent_canned_responses.json", "/sop_canned_responses.json")):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        changed = False
        for key in ("agent_canned_responses", "sop_canned_responses"):
            for item in payload.get(key) or []:
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "")
                original_content = content
                for match in list(_REFERENCE_RE.finditer(original_content)):
                    variable_id = match.group(1)
                    if variable_id in known_ids or variable_id not in declarations:
                        continue
                    left = re.sub(r"\W", "", original_content[max(0, match.start() - 12):match.start()])[-4:]
                    right = re.sub(r"\W", "", original_content[match.end():match.end() + 12])[:5]
                    aliases = {
                        existing_id for existing_id, before, after in journey_frames
                        if len(left) >= 2 and len(right) >= 3
                        and before.endswith(left) and after.startswith(right)
                    }
                    if len(aliases) == 1:
                        alias = next(iter(aliases))
                        content = content.replace("{{" + variable_id + "}}", "{{" + alias + "}}")
                        if isinstance(item.get("field_dependencies"), list):
                            item["field_dependencies"] = [
                                alias if str(value) == variable_id else value
                                for value in item["field_dependencies"]
                            ]
                        notes.append(f"canned_alias:{variable_id}->{alias}")
                        changed = True
                        continue
                    declaration = declarations[variable_id]
                    prepared.append({
                        "id": variable_id,
                        "description": str(declaration.get("description") or ""),
                        "availability": "pre_dialogue",
                        "availability_evidence": "global_guideline_variable",
                        "value_source": "pre_call_input",
                        "source_evidence": str(declaration.get("description") or ""),
                    })
                    known_ids.add(variable_id)
                    notes.append(f"canned_declared:{variable_id}")
                if content != str(item.get("content") or ""):
                    item["content"] = content
        if changed:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return prepared, list(dict.fromkeys(notes))


def _resource_files(agent_root: Path) -> Iterator[Path]:
    for path in sorted(agent_root.rglob("*.json")):
        relative = path.relative_to(agent_root).as_posix()
        if relative.endswith(("/sop.json", "/agent_guidelines.json", "/sop_guidelines.json", "/agent_canned_responses.json", "/sop_canned_responses.json")):
            yield path


def _fields(payload: Any, relative: str) -> Iterator[tuple[MutableMapping[str, Any], str, str, str]]:
    if not isinstance(payload, dict):
        return
    if relative.endswith("/sop.json"):
        for state in payload.get("sop_states") or []:
            if not isinstance(state, dict):
                continue
            node_id = str(state.get("source_node_id") or state.get("state_id") or "")
            if isinstance(state.get("instruction"), str):
                yield state, "instruction", node_id, "journey_instruction"
            if isinstance(state.get("chat_state"), str):
                yield state, "chat_state", node_id, "journey_chat_state"
    elif relative.endswith(("/agent_guidelines.json", "/sop_guidelines.json")):
        for key in ("agent_guidelines", "sop_scoped_guidelines", "guidelines"):
            for guideline in payload.get(key) or []:
                if not isinstance(guideline, dict):
                    continue
                node_ids = guideline.get("target_node_ids") or guideline.get("node_ids") or []
                node_id = str(node_ids[0]) if len(node_ids) == 1 else ""
                for field in ("condition", "action"):
                    if isinstance(guideline.get(field), str):
                        yield guideline, field, node_id, f"guideline_{field}"
    elif relative.endswith(("/agent_canned_responses.json", "/sop_canned_responses.json")):
        for key in ("agent_canned_responses", "sop_canned_responses", "canned_responses"):
            for response in payload.get(key) or []:
                if not isinstance(response, dict) or not isinstance(response.get("content"), str):
                    continue
                source = response.get("fixed_script_source")
                node_id = str(source.get("node_id") or "") if isinstance(source, dict) else ""
                yield response, "content", node_id, "canned_template"


def _bind_text(text: str, candidate: Mapping[str, Any], *, kind: str, node_id: str) -> str:
    variable_id = str(candidate.get("id") or "")
    reference = "{{" + variable_id + "}}"
    if candidate.get("prepared_work_address_binding") and kind == "journey_chat_state":
        action = re.split(r"固定话术[：:]|原文话术[：:]", text, maxsplit=1)[0]
        if reference not in action:
            for phrase in ("工作地址", "工作城市", "详细地址变量"):
                if phrase in action:
                    return text.replace(phrase, phrase + " " + reference, 1)
    source_node_id = str(candidate.get("source_node_id") or "")
    marker = str(candidate.get("source_marker") or "")
    span = str(candidate.get("source_span") or "")
    generic_marker = _is_generic_marker(marker)
    if (
        marker == "{XXX}"
        and variable_id in {"resident_name", "customer_name"}
        and "您是{XXX}本人" in str(candidate.get("source_evidence") or "")
    ):
        bound = (
            text.replace("您是{XXX}本人", "您是" + reference + "本人")
            .replace("请问{XXX}在家", "请问" + reference + "在家")
            .replace("您知道{XXX}的联系方式", "您知道" + reference + "的联系方式")
        )
        if bound != text:
            return bound
    role_anchor = str(candidate.get("source_role_anchor") or "")
    if marker and role_anchor and role_anchor + marker in text:
        return text.replace(role_anchor + marker, role_anchor + reference)
    hint = str(candidate.get("binding_hint") or "").strip()
    if (
        marker
        and marker in hint
        and hint != marker
        and hint in text
        and (not source_node_id or not node_id or source_node_id == node_id)
    ):
        return text.replace(hint, hint.replace(marker, reference))
    if (
        variable_id in {"account_last_four", "account_tail_number"}
        and marker == "{XXXX}"
        and "尾号{XXXX}的账户" in span
    ):
        bound = text.replace(
            "尾号{XXXX}的账户", "尾号" + reference + "的账户"
        ).replace("尾号{XXXX}账户", "尾号" + reference + "账户")
        if bound != text:
            return bound
    if marker and span and marker in span and span not in text:
        before_marker, after_marker = span.rsplit(marker, 1)
        left_match = re.search(r"([\u4e00-\u9fff]{2,6})$", before_marker)
        right_match = re.match(r"([\u4e00-\u9fffA-Za-z]{1,3})", after_marker)
        if left_match and right_match:
            role_span = left_match.group(1) + marker + right_match.group(1)
            if role_span in text:
                return text.replace(
                    role_span,
                    left_match.group(1) + reference + right_match.group(1),
                )
    if marker and candidate.get("scoped_marker"):
        if span and marker in span and span != marker:
            before_marker, after_marker = span.split(marker, 1)
            shared_ids = candidate.get("shared_marker_ids") or []
            for other_id in shared_ids:
                other_reference = "{{" + str(other_id) + "}}"
                wrong_span = before_marker + other_reference + after_marker
                if before_marker and wrong_span in text:
                    return text.replace(wrong_span, before_marker + reference + after_marker)
        if span == marker:
            for anchor in (str(candidate.get("binding_hint") or ""), str(candidate.get("source_evidence") or "")):
                if anchor and marker in anchor and anchor != marker and anchor in text:
                    return text.replace(anchor, anchor.replace(marker, reference))
            return text
        if span and marker in span and span in text:
            return text.replace(span, span.replace(marker, reference))
        without_marker = span.replace(marker, "") if marker in span else ""
        if (
            without_marker and not span.startswith(marker)
            and text.count(without_marker) == 1
        ):
            return text.replace(without_marker, span.replace(marker, reference), 1)
        return text
    if marker and span and span != marker and marker in span:
        if span in text:
            return text.replace(span, span.replace(marker, reference))
        if text.count(marker) > 1 and not generic_marker:
            return text
    if marker and not generic_marker and marker in text:
        if text.count(marker) > 1:
            if "X月X日" in marker:
                return text
            if candidate.get("unique_named_marker"):
                return text.replace(marker, reference)
            contexts = {
                (
                    (re.search(r"[\u4e00-\u9fff]{1,4}$", text[:match.start()]) or [""])[0],
                    (re.match(r"[\u4e00-\u9fff]{1,2}", text[match.end():]) or [""])[0],
                )
                for match in re.finditer(re.escape(marker), text)
            }
            if len(contexts) != 1 or sum(map(len, next(iter(contexts)))) < 2:
                return text
        return text.replace(marker, reference)
    script = str(candidate.get("source_script") or "")
    if marker and not generic_marker and script and marker in script:
        without_marker = script.replace(marker, "")
        if without_marker and without_marker in text:
            return text.replace(without_marker, script.replace(marker, reference), 1)
    literal = str(candidate.get("source_literal") or "")
    if literal == "XXX":
        if span and literal in span and span in text:
            return text.replace(span, span.replace(literal, reference), 1)
        return text
    if literal and literal in text:
        return text.replace(literal, reference)
    if source_node_id and node_id and source_node_id != node_id:
        return text
    if marker and span and marker in span:
        if span in text:
            return text.replace(span, span.replace(marker, reference))
        without_marker = span.replace(marker, "")
        if without_marker and without_marker in text:
            return text.replace(without_marker, span.replace(marker, reference), 1)
    if reference in text:
        return text
    hint = str(candidate.get("binding_hint") or "").strip()
    if candidate.get("semantic_anchor_binding") and kind == "journey_chat_state":
        action_text = re.split(r"固定话术[：:]|原文话术[：:]", text, maxsplit=1)[0]
        if hint not in action_text:
            return text
    if (
        hint
        and hint in text
        and source_node_id
        and node_id == source_node_id
        and kind in {"journey_chat_state", "guideline_action", "guideline_condition"}
    ):
        # Preserve the generated sentence; only attach a runtime field to its existing subject.
        return text.replace(hint, hint + " " + reference, 1)
    return text


def _restore_missing_branch_scripts(
    payload: MutableMapping[str, Any], candidates: Sequence[Mapping[str, Any]]
) -> bool:
    states = [
        state for state in payload.get("sop_states") or []
        if isinstance(state, dict)
    ]
    changed = False
    for candidate in candidates:
        marker = str(candidate.get("source_marker") or "")
        span = str(candidate.get("source_span") or "")
        evidence = str(candidate.get("source_evidence") or "")
        if not marker or not evidence:
            continue
        matches: list[tuple[dict[str, Any], str, str]] = []
        for state in states:
            source_node_id = str(candidate.get("source_node_id") or "")
            node_id = str(state.get("source_node_id") or state.get("state_id") or "")
            if source_node_id and source_node_id != node_id:
                continue
            source = str(state.get("node_key_info") or "")
            if marker not in source or (span and marker in span and span not in source):
                continue
            for match in re.finditer(
                r"(?:^|[；;])\s*-\s*([^：:；;]{2,16})[：:]\s*[“\"]([^”\"]+)[”\"]",
                source,
            ):
                label, script = match.groups()
                if marker in script and evidence.strip("。 ") in script:
                    matches.append((state, label.strip(), script))
            for script in re.findall(r'[“"]([^”"]+)[”"]', source):
                if marker not in script:
                    continue
                if span and marker in span and span != marker and span not in script:
                    continue
                if evidence.strip("。 ") not in script and not (span != marker and span and span in script):
                    continue
                matches.append((state, "", script))
        unique = {
            (str(state.get("state_id") or ""), script): (state, label, script)
            for state, label, script in matches
        }
        if not unique and candidate.get("availability_evidence") == "outbound_sop_slot" and span != marker:
            for state in states:
                source_node_id = str(candidate.get("source_node_id") or "")
                node_id = str(state.get("source_node_id") or state.get("state_id") or "")
                if source_node_id and source_node_id != node_id:
                    continue
                source = str(state.get("node_key_info") or "")
                if source.count("参考话术：") != 1:
                    continue
                conditions = [
                    match for clause in re.split(r"[。；;]", source)
                    if (match := re.search(
                        r"(?P<condition>客户[^，,]{2,40}?)时(?:可)?使用"
                        r"(?P<topic>[^，,]{0,25})(?:话术|表达)",
                        clause,
                    ))
                ]
                had_source_conditions = bool(conditions)
                topic = span.split(marker, 1)[0].rstrip("至为的，, ")
                if len(conditions) > 1:
                    conditions = [
                        match for match in conditions
                        if len(topic) >= 2 and topic in match.group("topic")
                    ]
                if len(conditions) == 1:
                    response_condition = conditions[0].group("condition").strip()
                elif not had_source_conditions:
                    inbound = {
                        str(edge.get("condition") or "").strip()
                        for prior in states for edge in prior.get("transitions") or []
                        if isinstance(edge, Mapping)
                        and str(edge.get("target_state_id") or "") == node_id
                        and not re.search(r"已完成|处理完成|进入节点", str(edge.get("condition") or ""))
                    }
                    response_condition = next(iter(inbound)) if len(inbound) == 1 else ""
                else:
                    response_condition = ""
                if len(response_condition) < 4:
                    continue
                reference_text = source.split("参考话术：", 1)[1]
                for option in re.split(r"\s+/\s+", reference_text):
                    script = option.strip(" ；;“”\"\n")
                    if len(script) < 6 or not span or span not in script or marker not in script:
                        continue
                    unique[(str(state.get("state_id") or ""), script)] = (
                        state, "reference:" + response_condition, script
                    )
        if len(unique) != 1:
            continue
        state, label, script = next(iter(unique.values()))
        reference = "{{" + str(candidate.get("id") or "") + "}}"
        for field in ("instruction", "chat_state"):
            current = state.get(field)
            if (
                not isinstance(current, str)
                or marker in current or reference in current or script in current
                or (label and not label.startswith("reference:") and label not in current)
            ):
                continue
            prefix = (
                f"{label.split(':', 1)[1]}时，参考话术" if label.startswith("reference:")
                else f"{label}时使用固定话术" if label else "原文固定话术"
            )
            state[field] = current.rstrip() + f"\n{prefix}：“{script}”"
            changed = True
    return changed


def _retired_explicit_literal(
    candidate: Mapping[str, Any], states: Sequence[Mapping[str, Any]]
) -> bool:
    if candidate.get("availability_evidence") != "explicit_sop_literal":
        return False
    literal = str(candidate.get("source_literal") or "").strip()
    if not literal or candidate.get("source_marker"):
        return False
    source_node_id = str(candidate.get("source_node_id") or "").strip()
    if not source_node_id:
        return False
    scoped = [
        state for state in states
        if str(state.get("source_node_id") or state.get("state_id") or "") == source_node_id
    ]
    if not scoped or any(
        literal in str(state.get(field) or "")
        for state in scoped for field in ("instruction", "chat_state")
    ):
        return False
    for state in scoped:
        context = " ".join(
            str(state.get(field) or "") for field in ("node_key_info", "description")
        )
        for match in re.finditer(re.escape(literal), context):
            nearby = context[max(0, match.start() - 12):match.end() + 24]
            if re.search(r"暂停使用|不得照读|禁止照读|不再使用|已作废|(?:仅)?为占位符", nearby):
                return True
    return False


def _bind_scenario_variables_once(
    agent_root: Path,
    candidates: Sequence[Mapping[str, Any]],
    *,
    max_variables: int = 20,
    commit: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Stage and validate binding edits, then write only changed resources."""
    staged: dict[Path, dict[str, Any]] = {}
    usages: dict[str, list[str]] = {}
    issues: list[str] = []
    bindings: list[dict[str, str]] = []
    suppressed_literals: list[dict[str, str]] = []
    normalized: list[dict[str, Any]] = []
    prebound_aliases: list[dict[str, str]] = []
    for raw in candidates:
        if not isinstance(raw, Mapping) or not raw.get("id"):
            continue
        item = dict(raw)
        prior = next((
            accepted for accepted in normalized
            if str(accepted.get("source_marker") or "") == str(item.get("source_marker") or "")
            and str(accepted.get("source_literal") or "") == str(item.get("source_literal") or "")
            and _same_grounded_field(accepted, item)
        ), None)
        if prior is not None:
            prebound_aliases.append({"id": str(item["id"]), "retained_id": str(prior["id"])})
            continue
        normalized.append(item)
    for item in normalized:
        marker = str(item.get("source_marker") or "")
        item["unique_named_marker"] = bool(
            marker
            and len(re.findall(r"[\u4e00-\u9fff]", marker)) >= 2
            and sum(str(other.get("source_marker") or "") == marker for other in normalized) == 1
        )
        item["scoped_marker"] = bool(marker and any(
            other is not item and other.get("source_marker") == marker
            and other.get("source_span") != item.get("source_span")
            for other in normalized
        ))
        item["shared_marker_ids"] = [
            str(other.get("id") or "")
            for other in normalized
            if other is not item and other.get("source_marker") == marker
            and other.get("source_span") != item.get("source_span")
        ] if marker else []
        item["prepared_work_address_binding"] = bool(
            item.get("id") in {"work_address", "work_addresses", "work_address_list"}
            and item.get("availability") == "pre_dialogue"
            and "工作地址" in str(item.get("source_evidence") or "")
            and "去重" in str(item.get("source_evidence") or "")
        )
    known_ids = {str(item["id"]) for item in normalized}
    alias_ids = {
        item["id"]: item["retained_id"] for item in prebound_aliases
    }
    reference_aliases: list[dict[str, str]] = []

    def canonical_reference(variable_id: str, context: str = "") -> str:
        if variable_id in known_ids:
            return variable_id
        if variable_id in alias_ids:
            return alias_ids[variable_id]
        if (
            variable_id in {"service_organization", "service_provider_name"}
            and "我是{{" + variable_id + "}}的智能助手" in context
        ):
            if any(item.get("service_organization_alias_blocked") for item in normalized):
                return variable_id
            provider_matches = [
                item for item in normalized
                if (marker := str(item.get("source_marker") or ""))
                and (
                    "我是" + marker + "的智能助手" in str(item.get("source_evidence") or "")
                    or any(
                        "我是" + marker + "的智能助手" in str(state.get("node_key_info") or "")
                        for state in sop_states
                    )
                )
            ]
            if len(provider_matches) == 1:
                return str(provider_matches[0]["id"])
        tokens = _semantic_tokens(variable_id)
        matches = [
            item for item in normalized
            if (item.get("source_marker") or item.get("source_literal") or item.get("source_span"))
            and len(tokens) >= 2 and tokens <= _semantic_tokens(str(item["id"]))
        ]
        return str(matches[0]["id"]) if len(matches) == 1 else variable_id

    sop_states: list[Mapping[str, Any]] = []
    for sop_path in _resource_files(agent_root):
        if not sop_path.as_posix().endswith("/sop.json"):
            continue
        try:
            sop_payload = json.loads(sop_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        sop_states.extend(
            state for state in sop_payload.get("sop_states") or [] if isinstance(state, Mapping)
        )
    for candidate in normalized:
        if (
            candidate.get("availability") != "pre_dialogue"
            or candidate.get("source_marker")
            or candidate.get("source_literal")
        ):
            continue
        hint = str(candidate.get("binding_hint") or "")
        anchor_match = re.search(r"([\u4e00-\u9fff]{4})$", hint)
        anchor = anchor_match.group(1) if anchor_match else ""
        if not anchor or anchor not in str(candidate.get("source_evidence") or ""):
            continue
        matches = []
        phrases = (anchor, hint) if re.search(r"[、及和+]", hint) else (hint, anchor)
        for phrase in phrases:
            matches = [
                state for state in sop_states
                if phrase in re.split(
                    r"固定话术[：:]|原文话术[：:]",
                    str(state.get("chat_state") or ""), maxsplit=1,
                )[0]
            ]
            if matches:
                break
        if not matches:
            span = str(candidate.get("source_span") or "")
            parts = [part.strip() for part in re.split(r"[、及和]", span) if part.strip()]
            subject = re.sub(r"(?:金额|数值|信息)$", "", parts[-1]) if len(parts) >= 2 else ""
            contexts = parts[:-1]
            if len(subject) >= 2 and contexts and all(len(part) >= 2 for part in contexts):
                matches = [
                    state for state in sop_states
                    if subject in str(state.get("chat_state") or "")
                    and all(part in str(state.get("chat_state") or "") for part in contexts)
                ]
                if len(matches) == 1:
                    phrase = subject
        if len(matches) != 1:
            continue
        candidate["source_node_id"] = str(matches[0].get("source_node_id") or matches[0].get("state_id") or "")
        candidate["binding_hint"] = phrase
        candidate["semantic_anchor_binding"] = True

    for path in _resource_files(agent_root):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            issues.append(f"variable_resource_unreadable:{path}:{type(error).__name__}")
            continue
        relative = path.relative_to(agent_root).as_posix()
        changed = (
            _restore_missing_branch_scripts(payload, normalized)
            if relative.endswith("/sop.json") else False
        )
        for owner, field, node_id, kind in _fields(payload, relative):
            before = str(owner[field])
            def resolve_reference(match: re.Match[str]) -> str:
                original_id = match.group(1)
                resolved_id = canonical_reference(original_id, before)
                if resolved_id != original_id:
                    reference_aliases.append({
                        "resource": relative, "field": field,
                        "id": original_id, "retained_id": resolved_id,
                    })
                return "{{" + resolved_id + "}}"

            after = _REFERENCE_RE.sub(resolve_reference, before)
            for candidate in normalized:
                after = _bind_text(after, candidate, kind=kind, node_id=node_id)
            if after != before:
                owner[field] = after
                changed = True
                bindings.append({"resource": relative, "node_id": node_id, "field": field})
            if kind == "canned_template":
                dependencies = [
                    canonical_reference(str(value), before)
                    for value in owner.get("field_dependencies") or []
                ]
                for variable_id in _REFERENCE_RE.findall(after):
                    if variable_id in known_ids and variable_id not in dependencies:
                        dependencies.append(variable_id)
                if dependencies != list(owner.get("field_dependencies") or []):
                    owner["field_dependencies"] = dependencies
                    changed = True
            for variable_id in _REFERENCE_RE.findall(after):
                if variable_id not in known_ids:
                    issues.append(f"undeclared_variable_reference:{relative}:{field}:{variable_id}")
                else:
                    usages.setdefault(variable_id, []).append(f"{relative}:{node_id}:{field}")
        if changed:
            staged[path] = payload

    kept: list[dict[str, Any]] = []
    duplicate_aliases: list[dict[str, str]] = list(prebound_aliases)
    for candidate in normalized:
        variable_id = str(candidate["id"])
        locations = list(dict.fromkeys(usages.get(variable_id) or []))
        if not locations:
            alias = next((
                other for other in normalized
                if other is not candidate
                and usages.get(str(other.get("id") or ""))
                and _same_grounded_field(candidate, other)
            ), None)
            if alias is not None:
                duplicate_aliases.append({
                    "id": variable_id, "retained_id": str(alias["id"]),
                })
                continue
            if _retired_explicit_literal(candidate, sop_states):
                suppressed_literals.append({
                    "id": variable_id,
                    "reason": "confirmed_source_literal_not_executable",
                })
                continue
            marker = str(candidate.get("source_marker") or "")
            if (
                marker
                and candidate.get("availability") == "pre_dialogue"
                and marker in str(candidate.get("source_evidence") or "")
                and any(
                    marker in str(state.get("node_key_info") or "")
                    for state in sop_states
                )
            ):
                issues.append(f"source_slot_unbound:{variable_id}")
            if candidate.get("required"):
                issues.append(f"required_variable_unbound:{variable_id}")
            continue
        metadata = {
            "value_source": candidate.get("value_source"),
            "agent_scenario": candidate.get("scenario"),
            "availability": candidate.get("availability"),
            "availability_evidence": candidate.get("availability_evidence"),
        }
        record = {
                "id": variable_id,
                "name": variable_id,
                "title": variable_id,
                "description": str(candidate.get("description") or ""),
                "scope": "global" if any("agent_guidelines.json" in loc for loc in locations) else "node",
                "metadata": metadata,
            }
        record["values"] = []
        kept.append(record)

    if len(kept) > max_variables:
        issues.append(f"variable_limit_exceeded:{len(kept)}:{max_variables}")
    report = {
        "candidate_count": len(normalized),
        "retained_count": len(kept),
        "usages": {key: list(dict.fromkeys(value)) for key, value in usages.items()},
        "bindings": bindings,
        "duplicate_aliases": duplicate_aliases,
        "reference_aliases": list({
            (item["resource"], item["field"], item["id"], item["retained_id"]): item
            for item in reference_aliases
        }.values()),
        "suppressed_literals": suppressed_literals,
        "issues": list(dict.fromkeys(issues)),
    }
    if commit:
        for path, payload in staged.items():
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return kept, report


def _failed_candidate_ids(issues: Sequence[str], known: set[str]) -> set[str]:
    bad: set[str] = set()
    for issue in issues:
        parts = str(issue).split(":")
        if len(parts) < 2:
            continue
        if parts[0] == "required_variable_unbound":
            if parts[1] in known:
                bad.add(parts[1])
    return bad


def journey_binding_quality_regressions(
    before: Mapping[str, Any], after: Mapping[str, Any], *, threshold: int = 85
) -> list[str]:
    from .main_sop_quality_gate import validate_main_sop_quality

    previous = validate_main_sop_quality(dict(before), threshold=threshold)
    current = validate_main_sop_quality(dict(after), threshold=threshold)
    issues: list[str] = []
    if int(current.get("score", 0)) < int(previous.get("score", 0)):
        issues.append(
            f"journey_quality_score_regressed:{previous.get('score')}:{current.get('score')}"
        )
    previous_errors = {
        (str(item.get("rule_id") or ""), str(item.get("state_id") or ""))
        for item in previous.get("issues") or []
        if isinstance(item, Mapping) and item.get("severity") == "error"
    }
    for item in current.get("issues") or []:
        if not isinstance(item, Mapping) or item.get("severity") != "error":
            continue
        signature = (str(item.get("rule_id") or ""), str(item.get("state_id") or ""))
        if signature not in previous_errors:
            issues.append(f"journey_quality_new_error:{signature[0]}:{signature[1]}")
    before_states = {
        str(item.get("state_id") or ""): item
        for item in before.get("sop_states") or [] if isinstance(item, Mapping)
    }
    after_states = {
        str(item.get("state_id") or ""): item
        for item in after.get("sop_states") or [] if isinstance(item, Mapping)
    }
    for state_id, old in before_states.items():
        new = after_states.get(state_id)
        if new is None:
            issues.append(f"journey_state_removed:{state_id}")
            continue
        for field in ("instruction", "chat_state", "exit_condition"):
            if str(old.get(field) or "").strip() and not str(new.get(field) or "").strip():
                issues.append(f"journey_field_cleared:{state_id}:{field}")
        old_edges = [item for item in old.get("transitions") or [] if isinstance(item, Mapping)]
        new_edges = [item for item in new.get("transitions") or [] if isinstance(item, Mapping)]
        old_targets = [
            (str(item.get("target_state_id") or item.get("to") or ""), str(item.get("journey") or ""))
            for item in old_edges
        ]
        new_targets = [
            (str(item.get("target_state_id") or item.get("to") or ""), str(item.get("journey") or ""))
            for item in new_edges
        ]
        if old_targets != new_targets:
            issues.append(f"journey_topology_changed:{state_id}")
        for index, old_edge in enumerate(old_edges):
            if index >= len(new_edges):
                break
            if old_edge != new_edges[index]:
                issues.append(f"journey_transition_changed:{state_id}:{index}")
    for state_id in after_states.keys() - before_states.keys():
        issues.append(f"journey_state_added:{state_id}")
    return list(dict.fromkeys(issues))


def bind_scenario_variables(
    agent_root: Path,
    candidates: Sequence[Mapping[str, Any]],
    *,
    max_variables: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Commit valid candidates independently and retain all failures in the report."""
    original = [dict(item) for item in candidates if isinstance(item, Mapping) and item.get("id")]
    provider_candidates = [
        item for item in original
        if (marker := str(item.get("source_marker") or ""))
        and (
            str(item.get("id") or "").endswith("provider_name")
            or re.search(r"公司|机构|局", marker)
        )
    ]
    if len(provider_candidates) > 1:
        for item in original:
            item["service_organization_alias_blocked"] = True
    active = original
    all_issues: list[str] = []
    rejected: set[str] = set()
    while active:
        _kept, trial = _bind_scenario_variables_once(
            agent_root, active, max_variables=max_variables
        )
        all_issues.extend(trial["issues"])
        bad = _failed_candidate_ids(
            trial["issues"], {str(item["id"]) for item in active}
        )
        if not bad:
            break
        rejected.update(bad)
        active = [item for item in active if str(item["id"]) not in bad]
    kept, report = _bind_scenario_variables_once(
        agent_root, active, max_variables=max_variables, commit=True
    )
    report["candidate_count"] = len(original)
    report["rejected_ids"] = sorted(rejected)
    report["issues"] = list(dict.fromkeys([*all_issues, *report["issues"]]))
    return kept, report


def audit_scenario_agent_variables(agent_root: Path, variables: Sequence[Mapping[str, Any]]) -> list[str]:
    """Check declared variables against actual Journey, Guideline, and Canned reads."""
    declared = {str(item.get("id") or "") for item in variables if isinstance(item, Mapping)}
    referenced: set[str] = set()
    issues: list[str] = []
    for path in _resource_files(agent_root):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        relative = path.relative_to(agent_root).as_posix()
        for owner, field, _node_id, _kind in _fields(payload, relative):
            for variable_id in _REFERENCE_RE.findall(str(owner.get(field) or "")):
                referenced.add(variable_id)
                if variable_id not in declared:
                    issues.append(f"undeclared_variable_reference:{relative}:{field}:{variable_id}")
        if relative.endswith("/sop.json") and isinstance(payload, dict):
            for state in payload.get("sop_states") or []:
                if not isinstance(state, Mapping):
                    continue
                for edge in state.get("transitions") or []:
                    if not isinstance(edge, Mapping):
                        continue
                    if _REFERENCE_RE.search(str(edge.get("condition") or "")) or edge.get("variable_conditions"):
                        issues.append(f"journey_transition_variable_binding_forbidden:{state.get('state_id')}")
    issues.extend(f"unused_variable:{variable_id}" for variable_id in sorted(declared - referenced))
    return list(dict.fromkeys(issues))


def audit_final_scenario_variables(definition: Mapping[str, Any]) -> list[str]:
    """Validate only fields consumed by the published five-block Definition."""
    variable_section = definition.get("variables") or {}
    variables = variable_section.get("variables") or [] if isinstance(variable_section, Mapping) else []
    declared = {
        str(item.get("name") or "")
        for item in variables
        if isinstance(item, Mapping) and str(item.get("name") or "")
    }
    referenced: set[str] = set()
    issues: list[str] = []

    def record(text: Any, location: str) -> None:
        for variable_id in _REFERENCE_RE.findall(str(text or "")):
            referenced.add(variable_id)
            if variable_id not in declared:
                issues.append(f"undeclared_variable_reference:{location}:{variable_id}")

    journey_section = definition.get("journeys") or {}
    for journey in journey_section.get("journeys") or [] if isinstance(journey_section, Mapping) else []:
        if not isinstance(journey, Mapping):
            continue
        for state in journey.get("states") or []:
            if not isinstance(state, Mapping):
                continue
            state_id = str(state.get("id") or "")
            record(state.get("chat_state"), f"state:{state_id}:chat_state")
            for transition in state.get("transitions") or []:
                if isinstance(transition, Mapping):
                    if _REFERENCE_RE.search(str(transition.get("condition") or "")) or transition.get("variable_conditions"):
                        issues.append(f"journey_transition_variable_binding_forbidden:state:{state_id}")
    guideline_section = definition.get("guidelines") or {}
    for guideline in guideline_section.get("guidelines") or [] if isinstance(guideline_section, Mapping) else []:
        if not isinstance(guideline, Mapping):
            continue
        guideline_id = str(guideline.get("id") or "")
        record(guideline.get("condition"), f"guideline:{guideline_id}:condition")
        record(guideline.get("action"), f"guideline:{guideline_id}:action")
    canned_section = definition.get("canned_responses") or {}
    for response in canned_section.get("responses") or [] if isinstance(canned_section, Mapping) else []:
        if not isinstance(response, Mapping):
            continue
        response_id = str(response.get("id") or "")
        template_refs = set(_REFERENCE_RE.findall(str(response.get("template") or "")))
        record(response.get("template"), f"canned:{response_id}:template")
        dependencies = {str(value) for value in response.get("field_dependencies") or []}
        for missing in sorted(template_refs - dependencies):
            issues.append(f"canned_dependency_missing:{response_id}:{missing}")
    issues.extend(f"unused_variable:{variable_id}" for variable_id in sorted(declared - referenced))
    return list(dict.fromkeys(issues))
