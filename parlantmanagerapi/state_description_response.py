"""Natural-language state context for the API3 response copy."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any


_SCRIPT_LABEL = re.compile(r"(?:固定|参考|统一|标准)话术\s*[:：]?")
_ROUTE_MARKER = re.compile(r"(?:→|->|跳转\[|流转至\[|转入\[)")


def _sentence(value: str, language: str = "zh") -> str:
    value = value.strip().rstrip(".。！？!?；; ")
    punctuation = "." if language.startswith(("en", "ko")) else "。"
    return f"{value}{punctuation}" if value else ""


def _action(state: dict[str, Any]) -> str:
    metadata = state.get("metadata") or {}
    source = metadata.get("source_contract") or {}
    if not isinstance(source, dict):
        source = {}
    action = str(source.get("action") or state.get("chat_state") or "").strip()
    action = re.sub(r"^执行动作\s*[:：]\s*", "", action)
    if "话术" in action or "“" in action or "”" in action:
        return ""
    action = _SCRIPT_LABEL.split(action, maxsplit=1)[0].strip(" ；;。\n")
    if "\n" in action:
        action = action.split("\n", 1)[0].strip()
    if _ROUTE_MARKER.search(action):
        return ""
    return action


def _additional_context(original: str, chat_state: str) -> str:
    detail = ""
    for marker in ("补充要点：", "Additional context:", "補足事項：", "보충 사항:"):
        if marker in original:
            detail = original.split(marker, 1)[-1]
            break
    if not detail and not original.startswith(
        ("作为主流程起始环节", "进入上下文：", "As the first state", "Entry context:", "メインフローの開始状態", "流入コンテキスト：")
    ):
        detail = original
    if not detail:
        return ""
    fragments: list[str] = []
    for raw in re.split(r"[；;]|(?<=[。！？!?])\s*", detail):
        fragment = raw.strip(" 。！？!?；;\n")
        if (
            not fragment
            or _ROUTE_MARKER.search(fragment)
            or _SCRIPT_LABEL.search(fragment)
            or fragment in chat_state
            or fragment in fragments
        ):
            continue
        fragments.append(fragment)
    return "；".join(fragments)


def _route_text(condition: str, destination: str, language: str) -> str:
    if language.startswith("en"):
        return f'If "{condition}", continue to "{destination}".'
    if language.startswith("ja"):
        return f"「{condition}」の場合は「{destination}」へ進みます。"
    if language.startswith("ko"):
        return f'"{condition}"인 경우 "{destination}"로 진행합니다.'
    return f"若出现“{condition}”，则转入「{destination}」。"


def _describe_state(
    state: dict[str, Any],
    *,
    route_source: dict[str, Any],
    incoming: list[tuple[str, str]],
    state_names: dict[str, str],
    journey_names: dict[str, str],
    language: str,
) -> str:
    title = str(state.get("title") or state.get("id") or "").strip()
    original = str(state.get("description") or "")
    action = _action(state)
    details = _additional_context(original, str(state.get("chat_state") or ""))
    parts: list[str] = []
    shown_incoming = incoming[:3]
    remaining_incoming = len(incoming) - len(shown_incoming)

    if language.startswith("en"):
        parts.append(_sentence(f'This state handles "{title}"', language))
        if action:
            parts.append(_sentence(f"Its main task is to {action}", language))
        if shown_incoming:
            entries = "; ".join(f'"{condition}" from "{source}"' for source, condition in shown_incoming)
            suffix = f" and {remaining_incoming} other upstream conditions" if remaining_incoming else ""
            parts.append(f"It is entered after {entries}{suffix}.")
        if details:
            parts.append(_sentence(f"Additional requirements: {details}", language))
    elif language.startswith("ja"):
        parts.append(f"本ノードは「{title}」を担当します。")
        if action:
            parts.append(_sentence(f"主な対応は{action}", language))
        if shown_incoming:
            entries = "、".join(f"「{source}」で「{condition}」" for source, condition in shown_incoming)
            suffix = f"、ほか{remaining_incoming}件の上流条件" if remaining_incoming else ""
            parts.append(f"{entries}{suffix}の場合に本ノードへ進みます。")
        if details:
            parts.append(_sentence(f"補足事項：{details}", language))
    elif language.startswith("ko"):
        parts.append(f'이 노드는 "{title}" 업무를 담당합니다.')
        if action:
            parts.append(_sentence(f"주요 업무는 {action}", language))
        if shown_incoming:
            entries = ", ".join(f'"{source}"에서 "{condition}"' for source, condition in shown_incoming)
            suffix = f", 그 밖의 상위 조건 {remaining_incoming}개" if remaining_incoming else ""
            parts.append(f"{entries}{suffix}인 경우 이 노드로 진입합니다.")
        if details:
            parts.append(_sentence(f"추가 사항: {details}", language))
    else:
        parts.append(f"本节点负责「{title}」相关事务。")
        if action and not action.endswith("时"):
            parts.append(_sentence(f"主要执行{action}"))
        if shown_incoming:
            entries = "、".join(f"在「{source}」出现“{condition}”" for source, condition in shown_incoming)
            parts.append(f"{entries}时进入本节点。")
            if remaining_incoming:
                parts.append(f"另有{remaining_incoming}条上游条件也可进入本节点。")
        if details:
            parts.append(_sentence(f"还需注意：{details}"))

    routes: list[str] = []
    for transition in route_source.get("transitions") or []:
        if not isinstance(transition, dict):
            continue
        condition = str(transition.get("condition") or "").strip()
        target = str(transition.get("to") or "").strip()
        journey = str(transition.get("journey") or "").strip()
        destination = state_names.get(target, target) if target else journey_names.get(journey, journey)
        if not condition or not destination:
            return original
        route = _route_text(condition, destination, language)
        if route not in routes:
            routes.append(route)
    if routes:
        parts.extend(routes)
    elif language.startswith("en"):
        parts.append("There are no outgoing transitions from this state.")
    elif language.startswith("ja"):
        parts.append("本ノードからの遷移はありません。")
    elif language.startswith("ko"):
        parts.append("이 노드에서 나가는 전이는 없습니다.")
    else:
        parts.append("本节点没有后续流转，完成当前处理后结束本流程。")
    return " ".join(parts)


def rewrite_state_descriptions_for_response(
    definition: dict[str, Any], *, route_source: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Archive exact descriptions, then describe duties and actual graph routes."""
    journeys = (definition.get("journeys") or {}).get("journeys") or []
    source_journeys = ((route_source or definition).get("journeys") or {}).get("journeys") or []
    source_by_journey = {
        str(journey.get("id") or ""): journey
        for journey in source_journeys if isinstance(journey, dict)
    }
    language = str((definition.get("agent") or {}).get("default_language") or "zh-CN").lower()
    journey_names = {
        str(journey.get("id") or ""): str(journey.get("title") or journey.get("id") or "")
        for journey in journeys if isinstance(journey, dict)
    }
    for journey in journeys:
        if not isinstance(journey, dict):
            continue
        states = [state for state in journey.get("states") or [] if isinstance(state, dict)]
        source_journey = source_by_journey.get(str(journey.get("id") or ""), journey)
        source_states = [
            state for state in source_journey.get("states") or [] if isinstance(state, dict)
        ]
        source_by_id = {str(state.get("id") or ""): state for state in source_states}
        state_names = {
            str(state.get("id") or ""): str(state.get("title") or state.get("id") or "")
            for state in states
        }
        incoming: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for source in source_states:
            for edge in source.get("transitions") or []:
                if not isinstance(edge, dict):
                    continue
                target = str(edge.get("to") or "").strip()
                condition = str(edge.get("condition") or "").strip()
                if target in state_names and condition:
                    entry = (state_names[str(source.get("id") or "")], condition)
                    if entry not in incoming[target]:
                        incoming[target].append(entry)
        for state in states:
            original = str(state.get("description") or "")
            metadata = state.get("metadata")
            if not isinstance(metadata, dict):
                continue
            # Keep the archival field stable if response shaping is repeated.
            if "description" in metadata:
                continue
            metadata["description"] = original
            if not language.startswith(("zh", "en", "ja", "ko")):
                continue
            rewritten = _describe_state(
                state,
                route_source=source_by_id.get(str(state.get("id") or ""), state),
                incoming=incoming.get(str(state.get("id") or ""), []),
                state_names=state_names,
                journey_names=journey_names,
                language=language,
            )
            if rewritten:
                state["description"] = rewritten
    return definition
