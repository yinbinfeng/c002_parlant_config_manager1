"""SOP-grounded variable candidates for inbound and outbound API requests."""

from __future__ import annotations

import re
import hashlib
import json
from typing import Any, Mapping, Sequence

from .runtime_variable_filter import normalize_variable_identifier
from .scenario_variable_routes import normalized_value
from .sop_document_parser import parse_sop_document
from .sop_requirement_manifest import extract_literal_facts

_SLOT_RE = re.compile(r"\{\{([^{}\n]+)\}\}|(?<!\{)\{([^{}\n]+)\}(?!\})|#([^#\n]{1,40})#|【([^【】\n]+)】")
_GENERIC_SLOT_RE = re.compile(
    r"^(?:x+|([a-z])\1{1,3}|变量|字段|内容|信息|值|\d+)$", re.IGNORECASE
)
_GENERIC_ROLE_RE = re.compile(
    r"([\u4e00-\u9fff]{0,6}(?:姓名|名称|金额|电话|地址|日期|时间|编号|尾号|费率|额度|期数|套餐|城市|称呼|保费|利率))$"
)
_BARE_GENERIC_SLOT_RE = re.compile(
    r"(?P<role>[\u4e00-\u9fff]{0,6}(?:姓名|名称|金额|电话|地址|日期|时间|编号|尾号|费率|额度|期数|套餐|城市|称呼|保费|利率))"
    r"(?P<marker>[A-Z]{2,4})(?![A-Za-z])"
)
_GENERIC_ROLE_IDS = {
    "客户姓名": "customer_name",
    "商家名称": "merchant_name",
    "合同金额": "contract_amount",
    "欠费金额": "arrears_amount",
    "客户电话": "customer_phone",
    "联系电话": "contact_phone",
    "合同尾号": "contract_last_four",
    "身份证尾号": "resident_id_last_four",
}
_DYNAMIC_ANSWER_RE = re.compile(r"随.{0,12}(?:变化|不同)|不同.{0,12}(?:人员|客户|任务)|每次.{0,12}(?:不同|变化)|示例值|变量|动态|不固定")
_FIXED_ANSWER_RE = re.compile(r"固定不变|不是变量|不随.{0,12}变化|所有.{0,12}(?:相同|一样)|统一使用固定")
_ALLOWED_SOURCES = {"pre_call_input", "conversation", "system_lookup"}
_PRE_DIALOGUE_RE = re.compile(
    r"外呼前|拨打前|接通前|来电前|对话前|通话前|随单|任务输入|任务名单|外呼名单|"
    r"绑定脚本|绑定话术|预先.{0,12}提供|会话上下文已|系统预取"
)
_STRONG_PRE_DIALOGUE_RE = re.compile(
    r"外呼前|拨打前|接通前|来电前|对话前|通话前|随单|任务输入|任务名单|外呼名单|"
    r"预先.{0,12}提供|会话上下文已|系统预取"
)
_DURING_DIALOGUE_RE = re.compile(
    r"(?:客户|用户|接听方|候选人).{0,14}(?:提供|选择|表达|反馈|告知|提出|回答|同意|拒绝|说|提到)|"
    r"您(?:说|提到|表示).{0,18}|"
    r"根据(?:客户|用户|您).{0,16}(?:需求|用途|偏好|回答|选择)|"
    r"(?:询问|补问|收集|确认).{0,14}(?:客户|用户|时间|地址|预算|意向)"
)
_RUNTIME_RESULT_RE = re.compile(
    r"支付成功后|办理后|提交后|查询结果|处理结果|操作结果|回执|连接器|"
    r"实时查询|客户选择后|用户选择后|根据(?:客户|用户|您).{0,16}(?:推荐|匹配)"
)
_STATIC_REFERENCE_RE = re.compile(
    r"客服(?:热线|电话)|咨询电话|官方资料|已核实信息|体验建议|支付渠道|"
    r"(?:微信|支付宝).{0,10}(?:营业厅|缴费)|(?:营业厅|缴费).{0,10}(?:微信|支付宝)|"
    r"统一(?:政策|规则|费率)|固定机构"
)
_PREPARED_OUTBOUND_ACTION_RE = re.compile(r"(?:使用|介绍|告知|说明|播报|报出|提供|展示).{0,28}(?:岗位|职责|工作城市|工作地点|地址|候选人|客户|权益|额度|利率|保费)")
_DERIVED_SLOT_RE = re.compile(r"匹配|推荐|已核实|顾虑|具体问题|事项|处理结果")
_EXPLICIT_DYNAMIC_LITERAL_RE = re.compile(
    r"(?:XXX|工号|金额|元|年|月|日|期限|费率|额度|期数|公司|机构|コープ|札幌|热线|\d{4}(?:年|前|$))"
)


def _compact(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").replace("\\n", "\n"))


def _generic_slot_role(span: str, marker: str) -> str:
    before = str(span or "").split(marker, 1)[0]
    before = re.split(r"(?:预先|提供|确认|告知|说明|播报|核对|填写|记录)", before)[-1]
    match = _GENERIC_ROLE_RE.search(before)
    return match.group(1) if match else ""


def _generic_role_id(role: str) -> str:
    return _GENERIC_ROLE_IDS.get(role) or normalize_variable_identifier(role)


def _generic_slot_requested_during_dialogue(text: str, marker: str) -> bool:
    if not marker:
        return False
    return bool(re.search(
        r"(?:请您|客户|用户)(?:提供|填写|选择|告知|说出).{0,24}"
        + re.escape(marker),
        text,
    ))


def _same_slot_occurrence(
    marker: str, span: str, evidence: str, prior: Mapping[str, Any], procedure: str
) -> bool:
    if prior.get("source_marker") != marker:
        return False
    if _compact(procedure).count(_compact(marker)) == 1:
        return True
    prior_span = _compact(prior.get("source_span"))
    current_span = _compact(span)
    if prior_span and current_span and prior_span != _compact(marker) and current_span != _compact(marker) and (
        prior_span in current_span or current_span in prior_span
    ):
        return True
    if marker == "{XXXX}" and all(
        "尾号{XXXX}的账户" in value for value in (prior_span, current_span)
    ):
        return True
    prior_evidence = _compact(prior.get("source_evidence"))
    return bool(current_span and prior_evidence and current_span in prior_evidence
                and prior_evidence.count(_compact(marker)) == 1)


def scenario_input_digest(sop: str, sop_markdown: str, scenario: str) -> str:
    payload = {"sop": sop, "sopMarkdown": sop_markdown, "agentScenario": scenario}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _valid_slot_label(label: str) -> bool:
    value = str(label or "").strip()
    return bool(
        value and len(value) <= 40 and not _GENERIC_SLOT_RE.fullmatch(value)
        and not any(char in value for char in ('"', "'", ":", "：", ",", "，", "[", "]"))
    )


def source_slot_markers(text: str) -> list[str]:
    markers: list[str] = []
    for match in _SLOT_RE.finditer(str(text or "")):
        label = next((part for part in match.groups() if part is not None), "")
        if (_valid_slot_label(label) or _GENERIC_SLOT_RE.fullmatch(label.strip())) and match.group(0) not in markers:
            markers.append(match.group(0))
    for match in _BARE_GENERIC_SLOT_RE.finditer(str(text or "")):
        marker = match.group("marker")
        if len(set(marker.lower())) == 1 and marker not in markers:
            markers.append(marker)
    return markers


def _procedure_text(sop_text: str) -> str:
    source = str(sop_text or "")
    try:
        return str(parse_sop_document(source).procedure_text or "")
    except Exception:
        return source


def _confirmed_literal(literal: str, name: str, questions: Sequence[Any]) -> bool:
    for item in questions:
        if not isinstance(item, Mapping):
            continue
        question = str(item.get("question") or "")
        answer = str(item.get("answer") or "")
        if _FIXED_ANSWER_RE.search(answer):
            continue
        if not _DYNAMIC_ANSWER_RE.search(answer):
            continue
        if literal in question + answer or name in question + answer:
            return True
    return False


def _quoted_script_at(text: str, start: int, end: int) -> str:
    for opening, closing in (("“", "”"), ('"', '"')):
        left = text.rfind(opening, 0, start)
        right = text.find(closing, end)
        if left >= 0 and right >= 0 and right - left <= 600:
            inner = text[left + 1 : right]
            if "\n" not in inner and "\\n" not in inner:
                return inner
    return ""


def _clause_span(text: str, start: int, end: int) -> str:
    separators = "。；;，,、\n"
    left = max((text.rfind(char, 0, start) for char in separators), default=-1) + 1
    right_candidates = [text.find(char, end) for char in separators]
    right = min((position for position in right_candidates if position >= 0), default=len(text))
    return text[left:right].strip()


def _pre_dialogue_decision(
    *, procedure: str, scenario: str, evidence: str, marker: str,
    literal: str, value_source: str, description: str,
    questions: Sequence[Any],
) -> tuple[bool, str, str]:
    """Require source-backed availability before publishing a scenario variable."""
    at = procedure.find(evidence)
    context = procedure[max(0, at - 120):at + len(evidence) + 120] if at >= 0 else evidence
    direct_pre_call = _PRE_DIALOGUE_RE.search(evidence)
    nearby_pre_call = _PRE_DIALOGUE_RE.search(context)
    strong_pre_call = _STRONG_PRE_DIALOGUE_RE.search(evidence)
    if value_source == "conversation" and not strong_pre_call:
        return False, "during_dialogue", "conversation_value"
    if _RUNTIME_RESULT_RE.search(f"{evidence} {description}") and not strong_pre_call:
        return False, "during_dialogue", "runtime_query_or_action_result"
    during_match = _DURING_DIALOGUE_RE.search(evidence)
    if during_match and not strong_pre_call:
        marker_at = evidence.find(marker) if marker else -1
        if not (
            scenario == "outbound" and value_source == "pre_call_input"
            and marker_at >= 0 and marker_at < during_match.start()
        ):
            return False, "during_dialogue", "customer_response_or_choice"
    explicit_literal = bool(
        literal
        and literal in evidence
        and _EXPLICIT_DYNAMIC_LITERAL_RE.search(f"{literal} {evidence} {description}")
    )
    if explicit_literal:
        return True, "pre_dialogue", "explicit_sop_literal"
    if _STATIC_REFERENCE_RE.search(f"{evidence} {description}") and not direct_pre_call:
        return False, "static_reference", "fixed_knowledge_or_standard_contact"
    if direct_pre_call or nearby_pre_call:
        return True, "pre_dialogue", str((direct_pre_call or nearby_pre_call).group(0))
    if scenario == "outbound" and marker and value_source == "pre_call_input":
        return True, "pre_dialogue", "outbound_sop_slot"
    if scenario == "outbound" and marker and value_source == "system_lookup" and "系统显示" in context:
        return True, "pre_dialogue", "outbound_system_snapshot_slot"
    if scenario == "outbound" and literal and _confirmed_literal(literal, description, questions):
        return True, "pre_dialogue", "confirmed_variable_task_literal"
    if (
        scenario == "outbound" and value_source == "pre_call_input"
        and _PREPARED_OUTBOUND_ACTION_RE.search(evidence)
    ):
        return True, "pre_dialogue", "outbound_prepared_sop_fact"
    return False, "unknown", "pre_dialogue_source_unverified"


def _slot_is_dialogue_or_derived(procedure: str, label: str) -> bool:
    value = str(label or "").strip()
    if not value:
        return False
    if _DERIVED_SLOT_RE.search(value):
        return True
    if re.search(r"今天|明天|X月X日", value) and re.search(
        rf"请问您(?:能否|可否|是否|方便).{{0,12}}[{{【]{re.escape(value)}[}}】]",
        procedure,
    ):
        return True
    if "/" in value or "／" in value:
        marker = re.escape(value)
        pattern = (
            rf"(?P<lead>有没有|是否|有无|(?:您|客户|用户).{{0,16}}"
            rf"(?:有|出现|感到|感觉|反馈|说|提到|表示)).{{0,24}}"
            rf"(?P<slot>[{{【]{marker}[}}】])"
        )
        for match in re.finditer(pattern, procedure):
            lead = match.group("lead")
            script = _quoted_script_at(
                procedure, match.start("slot"), match.end("slot")
            )
            alternatives = re.split(r"[/／]", value)
            # A declarative, quoted script can report a prepared value. The
            # alternatives are one slot; they are not customer choices.
            if (
                lead.startswith("您") and lead.endswith("有")
                and script and all(re.match(r"X{1,4}", part.strip(), re.I) for part in alternatives)
                and not re.search(r"请问|询问|是否|有没有|有无|[吗呢？?]", script)
            ):
                continue
            return True
    if len(value) > 12:
        return False
    escaped = re.escape(value)
    return bool(re.search(
        rf"(?:客户|用户|接听方).{{0,18}}(?:说明|提供|回答|选择|补充|修改|表达|点名|提出).{{0,18}}{escaped}|"
        rf"(?:询问|了解|补问).{{0,18}}{escaped}",
        procedure,
    ))


def _is_confirmed_during_dialogue(
    marker: str, procedure: str, questions: Sequence[Any]
) -> bool:
    if not re.fullmatch(r"\{X月X日上午/下午\}", marker):
        return False
    if not re.search(r"已为您确认\s*" + re.escape(marker), procedure):
        return False
    answers = " ".join(
        str(item.get("answer") or item.get("confirmed_answer") or "")
        for item in questions if isinstance(item, Mapping)
    )
    if re.search(r"客户选择后确认|客户.{0,10}选择.{0,12}确认", answers):
        return True
    return bool(re.search(r"请问您方便\s*\{上午/下午\}.*?已为您确认\s*" + re.escape(marker), procedure, re.S))


def _explicit_sop_literal_candidates(
    procedure: str,
    *,
    scenario: str,
    nodes: Sequence[Any],
    existing: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Recover explicit amounts, dates, organizations and XXX company slots deterministically."""
    if scenario not in {"inbound", "outbound"}:
        return []
    specs: list[tuple[str, str, str, str]] = []
    for pattern, variable_id, description in (
        (r"合作方(?:合同)?为(?P<literal>[^，。；;]{2,24}?公司)", "partner_company", "company_name"),
        (r"请到(?P<literal>XXXAPP)(?=（合作方APP）)", "partner_app", "partner_app"),
        (r"联系(?P<literal>XXX)(?=（合作方联系电话）)", "partner_phone", "partner_phone"),
        (r"[「『](?P<literal>[^」』]{2,24})[」』](?=会员|银行卡|客户|本人)", "member_organization", "organization_name"),
        (r"(?:确认是否为|请问是否为|是否为)(?P<literal>[A-Z][A-Za-z0-9]{2,24})(?=银行卡主)", "card_issuer_name", "organization_name"),
        (r"家庭医生[^。；;]{0,32}?电话(?P<literal>\{XXX\})", "family_doctor_phone", "phone"),
        (r"客服热线(?P<literal>\{XXX\})", "customer_service_hotline", "customer_service_hotline"),
        (r"截至(?P<literal>\{X月X日\})", "bill_as_of_date", "bill_as_of_date"),
        (r"(?:请您)?在(?P<literal>\{X月X日\})前处理", "final_action_deadline", "final_action_deadline"),
        (r"目前使用的是(?P<literal>【XX套餐】)", "current_plan_name", "current_plan_name"),
        (r"推荐升级(?P<literal>【XX套餐】)", "recommended_plan_name", "recommended_plan_name"),
        (r"优惠保留至(?P<literal>【X月X日】)", "offer_retention_deadline", "offer_retention_deadline"),
        (r"额度保留至(?P<literal>【X月X日】)", "quota_retention_deadline", "quota_retention_deadline"),
    ):
        if variable_id == "card_issuer_name" and scenario != "outbound":
            continue
        for match in re.finditer(pattern, procedure):
            specs.append((variable_id, match.group("literal"), match.group(0), description))
    for pattern, kind, description in (
        (r"(?:消费|金额|保费|欠费|月费|支付|应付|额度)[^。；;，,]{0,16}?(?P<literal>\d+(?:\.\d+)?\s*(?:元|%))", "amount", "amount"),
        (r"(?:最后缴费期限|缴费期限|截止|优惠至|在)[^。；;，,]{0,16}?(?P<literal>\d{4}(?:年\d{1,2}月\d{1,2}日?|年\d{1,2}月?|年)?|\d{4})", "deadline", "date_or_year"),
    ):
        for match in re.finditer(pattern, procedure):
            literal = re.sub(r"\s+", "", match.group("literal"))
            if kind == "amount":
                variable_id = "premium_amount" if "保费" in match.group(0) else (
                    "arrears_amount" if "欠费" in match.group(0) else "current_bill_amount"
                )
            else:
                variable_id = "service_cutoff_year" if "在" in match.group(0) else "payment_due_deadline"
            specs.append((variable_id, literal, match.group(0), description))
    output: list[dict[str, Any]] = []
    for variable_id, literal, evidence, description in specs:
        if literal == "{XXX}" and procedure.count(evidence) != 1:
            continue
        if description == "organization_name" and not _SLOT_RE.fullmatch(literal):
            existing_org = next((
                item for item in existing.values()
                if isinstance(item, dict)
                and re.search(r"organization|institution|issuer|brand", str(item.get("id") or ""))
                and literal in str(item.get("source_evidence") or "")
                and not str(item.get("source_marker") or item.get("source_literal") or "")
            ), None)
            if existing_org is not None:
                existing_org["source_literal"] = literal
                existing_org["source_span"] = evidence
                existing_org["source_evidence"] = evidence
                existing_org["binding_hint"] = evidence
                existing_org["required"] = True
                continue
        if variable_id in existing or any(
            item.get("source_literal") == literal
            and not (
                (literal.startswith("{") and literal.endswith("}"))
                or (literal.startswith("【") and literal.endswith("】"))
            )
            for item in output
        ):
            continue
        if any(
            literal in str(item.get("source_span") or item.get("source_evidence") or "")
            and (
                (description == "organization_name" and re.search(
                    r"organization|institution|issuer|brand", str(item.get("id") or "")
                ))
                or (description == "partner_phone" and "联系XXX" in str(item.get("source_span") or item.get("source_evidence") or ""))
                or (description == "customer_service_hotline" and evidence in str(
                    item.get("source_span") or item.get("source_evidence") or ""
                ))
                or (description in {
                    "final_action_deadline", "bill_as_of_date",
                    "offer_retention_deadline", "quota_retention_deadline",
                    "current_plan_name", "recommended_plan_name",
                }
                    and _same_slot_occurrence(literal, evidence, evidence, item, procedure))
                or (description not in {
                    "organization_name", "partner_phone", "customer_service_hotline",
                    "bill_as_of_date", "final_action_deadline",
                    "offer_retention_deadline", "quota_retention_deadline",
                    "current_plan_name", "recommended_plan_name",
                })
            )
            for item in existing.values()
        ):
            continue
        source_node_id = next((
            str(node.get("node_id") or "").strip()
            for node in nodes
            if isinstance(node, Mapping) and evidence in "\n".join(
                str(node.get(key) or "") for key in ("source_body", "node_key_info", "instruction")
            )
        ), "")
        marker = literal if _SLOT_RE.fullmatch(literal) else ""
        output.append({
            "id": variable_id,
            "name": variable_id,
            "title": variable_id,
            "description": f"SOP 显式动态{description}：{literal}",
            "source_evidence": evidence,
            "source_node_id": source_node_id,
            "source_marker": marker,
            "source_span": "电话{XXX}" if variable_id == "family_doctor_phone" else evidence,
            "source_literal": "" if marker else literal,
            "source_script": "",
            "binding_hint": evidence,
            "value_source": "pre_call_input",
            "used_by": ["journey_chat_state"],
            "route_values": [],
            "required": True,
            "scenario": scenario,
            "availability": "pre_dialogue",
            "availability_evidence": "explicit_sop_literal",
        })
    for phrase, variable_id in (
        ("优惠截止时间", "offer_deadline"),
        ("团体折扣", "group_discount_info"),
    ):
        phrase_match = re.search(r"[^。；;\n]{0,50}" + re.escape(phrase), procedure)
        if (
            scenario != "outbound" or not phrase_match
            or not re.search(r"绑定脚本|绑定话术", procedure)
            or any(
                str(item.get("source_span") or "").strip() == phrase
                or str(item.get("binding_hint") or "").strip() == phrase
                or (
                    variable_id == "group_discount_info"
                    and re.search(r"group.*discount|discount.*group", str(item.get("id") or ""))
                )
                or (
                    variable_id == "offer_deadline"
                    and re.search(
                        r"(?:offer|promotion|preferential).*(?:deadline|expiry)|"
                        r"(?:deadline|expiry).*(?:offer|promotion|preferential)",
                        str(item.get("id") or ""),
                    )
                )
                for item in [*existing.values(), *output]
            )
        ):
            continue
        evidence = phrase_match.group(0).strip()
        source_node_id = next((
            str(node.get("node_id") or "").strip()
            for node in nodes if isinstance(node, Mapping)
            and phrase in "\n".join(
                str(node.get(key) or "")
                for key in ("source_body", "node_key_info", "instruction")
            )
        ), "")
        output.append({
            "id": variable_id, "name": variable_id, "title": variable_id,
            "description": f"SOP 预置字段：{phrase}",
            "source_evidence": evidence, "source_node_id": source_node_id,
            "source_marker": "", "source_span": "", "source_literal": "",
            "source_script": "", "binding_hint": phrase,
            "value_source": "pre_call_input", "used_by": ["journey_chat_state"],
            "route_values": [], "required": True, "scenario": scenario,
            "availability": "pre_dialogue",
            "availability_evidence": "outbound_bound_script_fact",
        })
    address_match = re.search(
        r"首次只播报工作地址中去重后的前\s*3\s*个城市", procedure
    )
    if (
        scenario == "outbound" and address_match
        and not any(
            item_id in existing and "工作地址" in str(existing[item_id].get("source_evidence") or "")
            for item_id in ("work_address", "work_addresses", "work_address_list", "work_locations")
        )
    ):
        evidence = address_match.group(0)
        source_node_id = next((
            str(node.get("node_id") or "").strip()
            for node in nodes if isinstance(node, Mapping)
            and evidence in "\n".join(
                str(node.get(key) or "")
                for key in ("source_body", "node_key_info", "instruction")
            )
        ), "")
        output.append({
            "id": "work_address", "name": "work_address", "title": "work_address",
            "description": f"SOP 预置工作地址：{evidence}",
            "source_evidence": evidence, "source_node_id": source_node_id,
            "source_marker": "", "source_span": "", "source_literal": "",
            "source_script": "", "binding_hint": "工作地址",
            "value_source": "pre_call_input", "used_by": ["journey_chat_state"],
            "route_values": [], "required": True, "scenario": scenario,
            "availability": "pre_dialogue",
            "availability_evidence": "outbound_prepared_sop_fact",
        })
    return output


def _same_numeric_literal_field(
    left_span: str, right_span: str, left_evidence: str, right_evidence: str
) -> bool:
    number_re = re.compile(r"\d+(?:\.\d+)?\s*(?:元|%)|\d{4}")
    left_numbers = number_re.findall(left_span)
    right_numbers = number_re.findall(right_span)
    if len(left_numbers) != 1 or left_numbers != right_numbers:
        return False
    return bool(
        left_span in right_span or right_span in left_span
        or left_evidence in right_evidence or right_evidence in left_evidence
    )


def _grounded_candidate_description(
    description: str, evidence: str, span: str, procedure: str
) -> str:
    source_facts = {fact["key"] for fact in extract_literal_facts(procedure)}
    if any(
        fact["key"] not in source_facts
        for fact in extract_literal_facts(description)
    ):
        return f"SOP 预置字段：{span or evidence}"
    return description


def select_confirmed_candidates(
    confirmed: Sequence[Any], blueprint: Sequence[Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Keep the reviewed ID set even when the later blueprint omits an item."""
    by_id = {
        str(item.get("id") or ""): dict(item)
        for item in blueprint
        if isinstance(item, Mapping) and str(item.get("id") or "")
    }
    selected: list[dict[str, Any]] = []
    issues: list[str] = []
    for raw in confirmed:
        if not isinstance(raw, Mapping):
            continue
        item_id = str(raw.get("id") or "")
        if item_id in by_id:
            selected.append(by_id[item_id])
        else:
            selected.append(dict(raw))
            issues.append(f"confirmed_variable_blueprint_missing:{item_id}")
    return selected, issues


def build_scenario_variable_candidates(
    *,
    sop_text: str,
    scenario: str,
    planned_variables: Sequence[Any] = (),
    nodes: Sequence[Any] = (),
    questions: Sequence[Any] = (),
    include_explicit_slots: bool = True,
    confirmed_literals: bool = False,
    strict_node_ids: bool = True,
    pre_dialogue_only: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Accept only candidates whose evidence is present in the Procedure text."""
    if scenario not in {"inbound", "outbound"}:
        return [], []
    procedure = _procedure_text(sop_text)
    compact_procedure = _compact(procedure)
    node_ids = {
        str(item.get("node_id") or "").strip()
        for item in nodes
        if isinstance(item, Mapping) and str(item.get("node_id") or "").strip()
    }
    node_texts = {
        str(item.get("node_id") or "").strip(): "\n".join(
            str(item.get(key) or "") for key in ("source_body", "node_key_info", "instruction")
        )
        for item in nodes if isinstance(item, Mapping) and str(item.get("node_id") or "").strip()
    }
    result: dict[str, dict[str, Any]] = {}
    issues: list[str] = []

    for raw in planned_variables:
        if not isinstance(raw, Mapping):
            continue
        name = str(raw.get("name") or raw.get("id") or "").strip()
        variable_id = normalize_variable_identifier(name)
        evidence = str(raw.get("source_evidence") or "").strip()
        source_node_id = str(raw.get("source_node_id") or "").strip()
        if not variable_id or not evidence or _compact(evidence) not in compact_procedure:
            if variable_id:
                issues.append(f"unverified_sop_evidence:{variable_id}")
            continue
        if source_node_id and node_ids and source_node_id not in node_ids:
            if strict_node_ids:
                issues.append(f"unknown_source_node:{variable_id}:{source_node_id}")
                continue
            source_node_id = ""
        literal = str(raw.get("source_literal") or "").strip()
        if pre_dialogue_only and not literal:
            raw_span = str(raw.get("source_span") or "")
            if "organization" in variable_id:
                quoted = re.search(r"[「『]([^」』]{2,24})[」』]", raw_span or evidence)
                if quoted:
                    literal = quoted.group(1)
            elif re.search(r"(?:work|staff|employee)_id$|^agent_job_number$", variable_id):
                staff_id = re.search(
                    r"工号(?:是|为)?[，,:： ]*([零〇一二三四五六七八九幺]{4,12})",
                    raw_span or evidence,
                )
                if staff_id:
                    literal = staff_id.group(1)
            else:
                numbers = re.findall(r"\d+(?:\.\d+)?\s*(?:元|%)|\d{4}(?:年|前)?", raw_span)
                if len(numbers) == 1 and re.search(r"amount|bill|deadline|date|year|payment", variable_id):
                    literal = re.sub(r"\s+", "", numbers[0])
        if literal and (
            _compact(literal) not in compact_procedure
            or (
                not confirmed_literals
                and not pre_dialogue_only
                and not _confirmed_literal(literal, name, questions)
            )
        ):
            issues.append(f"unconfirmed_dynamic_literal:{variable_id}")
            continue
        source_marker = str(raw.get("source_marker") or "").strip()
        if source_marker:
            marker_match = _SLOT_RE.fullmatch(source_marker)
            marker_label = next(
                (part for part in marker_match.groups() if part is not None), ""
            ) if marker_match else ""
            if not _valid_slot_label(marker_label) and not _GENERIC_SLOT_RE.fullmatch(marker_label):
                issues.append(f"invalid_source_marker:{variable_id}")
                continue
        source_span = str(raw.get("source_span") or "").strip()
        if (
            source_marker and ("/" in marker_label or "／" in marker_label)
            and source_span and source_marker not in source_span
        ):
            # A candidate for only one option cannot replace the complete
            # spoken slot. Let the explicit-slot pass recover it as one value.
            continue
        if pre_dialogue_only and re.search(r"(?:rate|fee_rate)$", variable_id):
            rate_evidence = source_span + " " + evidence
            source_rates = set(re.findall(r"\d+(?:\.\d+)?%", rate_evidence))
            spoken_rates = set(re.findall(r"百分之[零一二三四五六七八九十]+", rate_evidence))
            fixed_rates = set(re.findall(
                r"(?:只设置|统一设置|固定为|设置为)\s*(\d+(?:\.\d+)?%)",
                procedure,
            ))
            fixed_spoken_rates = {
                "百分之" + "零一二三四五六七八九"[int(rate[:-1])]
                for rate in fixed_rates
                if rate[:-1].isdigit() and int(rate[:-1]) < 10
            }
            if (
                len(fixed_rates) == 1
                and (not source_rates or source_rates <= fixed_rates)
                and (not spoken_rates or spoken_rates <= fixed_spoken_rates)
                and re.search(r"promotion|commission|service_fee", variable_id)
                and re.search(
                    r"推广|佣金|服务费|费率",
                    rate_evidence + " " + str(raw.get("description") or ""),
                )
                and re.search(r"推广服务费率|推广.{0,8}佣金", procedure)
            ):
                issues.append(f"static_sop_rate:{variable_id}")
                continue
        if not source_marker and source_span:
            span_markers = [match.group(0) for match in _SLOT_RE.finditer(source_span)]
            if len(span_markers) == 1:
                source_marker = span_markers[0]
        if source_marker and _compact(source_marker) not in compact_procedure:
            issues.append(f"unknown_source_marker:{variable_id}")
            continue
        if pre_dialogue_only and _is_confirmed_during_dialogue(source_marker, procedure, questions):
            issues.append(f"variable_not_pre_dialogue:{variable_id}:confirmed_during_dialogue")
            continue
        if (
            pre_dialogue_only and source_marker
            and _GENERIC_SLOT_RE.fullmatch(source_marker.strip("{}【】 "))
            and not _STRONG_PRE_DIALOGUE_RE.search(evidence)
            and _generic_slot_requested_during_dialogue(evidence, source_marker)
        ):
            issues.append(f"variable_not_pre_dialogue:{variable_id}:customer_response_or_choice")
            continue
        binding_hint = str(raw.get("binding_hint") or "").strip()
        if binding_hint and _compact(binding_hint) not in _compact(evidence):
            issues.append(f"unverified_binding_hint:{variable_id}")
            continue
        source_script = str(raw.get("source_script") or "").strip()
        if source_script and _compact(source_script) not in compact_procedure:
            issues.append(f"unverified_source_script:{variable_id}")
            continue
        if source_span and (
            _compact(source_span) not in compact_procedure
            or _compact(source_span) not in _compact(evidence)
        ):
            issues.append(f"unverified_source_span:{variable_id}")
            continue
        if source_marker and _GENERIC_SLOT_RE.fullmatch(source_marker.strip("{}【】 ")) and (
            not source_span or source_span.count(source_marker) != 1 or (
                compact_procedure.count(_compact(source_span)) != 1
                and _compact(node_texts.get(source_node_id, "")).count(_compact(source_span)) != 1
            )
        ):
            issues.append(f"ambiguous_source_span:{variable_id}")
            continue
        if source_marker and not source_script:
            marker_at = procedure.find(source_marker)
            if marker_at >= 0:
                source_script = _quoted_script_at(
                    procedure, marker_at, marker_at + len(source_marker)
                )
        value_source = str(raw.get("value_source") or "").strip()
        if value_source not in _ALLOWED_SOURCES:
            value_source = "pre_call_input" if scenario == "outbound" else "conversation"
        availability = "unknown"
        availability_evidence = ""
        if pre_dialogue_only:
            marker_label = source_marker.strip("{}【】# ")
            if source_marker and not _STRONG_PRE_DIALOGUE_RE.search(evidence) and _slot_is_dialogue_or_derived(procedure, marker_label):
                issues.append(f"variable_not_pre_dialogue:{variable_id}:dialogue_or_derived_slot")
                continue
            accepted, availability, availability_evidence = _pre_dialogue_decision(
                procedure=procedure, scenario=scenario, evidence=evidence,
                marker=source_marker, literal=literal, value_source=value_source,
                description=str(raw.get("description") or name), questions=questions,
            )
            if not accepted:
                issues.append(f"variable_not_pre_dialogue:{variable_id}:{availability_evidence}")
                continue
            value_source = "pre_call_input"
        used_by = [str(x) for x in (raw.get("used_by") or []) if str(x)]
        if pre_dialogue_only:
            used_by = [
                use for use in used_by
                if use in {"journey_chat_state", "guideline_action", "guideline_condition", "canned_response_template"}
            ]
            if raw.get("used_by") and not used_by:
                issues.append(f"variable_without_allowed_usage:{variable_id}")
                continue
        if (
            value_source == "conversation"
            and not source_marker
            and not literal
            and set(used_by) <= {"state_transition", "guideline_condition"}
        ):
            issues.append(f"route_only_conversation_state:{variable_id}")
            continue
        route_values: list[dict[str, str]] = []
        for route in (() if pre_dialogue_only else raw.get("route_values") or []):
            if not isinstance(route, Mapping):
                continue
            target = str(route.get("target_node_id") or "").strip()
            route_evidence = str(route.get("source_evidence") or "").strip()
            if (
                not source_node_id or not target or (node_ids and target not in node_ids)
                or not route_evidence or _compact(route_evidence) not in compact_procedure
                or "value" not in route
            ):
                issues.append(f"unverified_variable_route:{variable_id}:{target}")
                continue
            route_values.append({
                "target_node_id": target,
                "value": normalized_value(route["value"]),
                "source_evidence": route_evidence,
            })
        if pre_dialogue_only and any(
            variable_id != prior_id
            and (
                (source_marker and _same_slot_occurrence(
                    source_marker, source_span, evidence, prior, procedure
                ))
                or
                (len(binding_hint) >= 4
                 and binding_hint == str(prior.get("binding_hint") or "")
                 and (evidence in str(prior.get("source_evidence") or "")
                      or str(prior.get("source_evidence") or "") in evidence))
                or
                (literal and re.search(r"(?:work|staff|employee)_id$|^agent_job_number$", variable_id)
                 and literal == str(prior.get("source_literal") or "")
                 and re.search(r"(?:work|staff|employee)_id$|^agent_job_number$", prior_id))
                or
                (source_span and source_span == str(prior.get("source_span") or ""))
                or (
                    source_span
                    and prior.get("source_span")
                    and _same_numeric_literal_field(
                        source_span, str(prior["source_span"]),
                        evidence, str(prior.get("source_evidence") or ""),
                    )
                )
                or (
                    "organization" in variable_id
                    and "organization" in prior_id
                    and re.search(r"[「『]([^」』]+)[」』]", evidence)
                    and re.search(r"[「『]([^」』]+)[」』]", evidence).group(1)
                    in str(prior.get("source_evidence") or "")
                )
            )
            for prior_id, prior in result.items()
        ):
            continue
        result[variable_id] = {
            "id": variable_id,
            "name": variable_id,
            "title": variable_id,
            "description": (
                _grounded_candidate_description(
                    str(raw.get("description") or name).strip(),
                    evidence, source_span, procedure,
                ) if pre_dialogue_only else str(raw.get("description") or name).strip()
            ),
            "source_evidence": evidence,
            "source_node_id": source_node_id,
            "source_marker": source_marker,
            "source_span": source_span,
            "source_role_anchor": (
                _generic_slot_role(source_span, source_marker)
                if source_marker and _GENERIC_SLOT_RE.fullmatch(source_marker.strip("{}【】 "))
                else ""
            ),
            "source_literal": literal,
            "source_script": source_script,
            "binding_hint": binding_hint,
            "value_source": value_source,
            "used_by": used_by,
            "route_values": route_values,
            "required": bool(raw.get("required", False)) or (
                not pre_dialogue_only
                and value_source == "system_lookup" and "state_transition" in used_by
            ),
            "scenario": scenario,
            "availability": availability,
            "availability_evidence": availability_evidence,
        }

    if not include_explicit_slots:
        return list(result.values()), list(dict.fromkeys(issues))

    if pre_dialogue_only:
        for candidate in _explicit_sop_literal_candidates(
            procedure, scenario=scenario, nodes=nodes, existing=result
        ):
            result[candidate["id"]] = candidate
        if any(
            item_id in result and "工作地址" in str(result[item_id].get("source_evidence") or "")
            for item_id in (
                "work_address", "work_addresses", "work_address_list",
                "work_locations", "work_location_list",
            )
        ):
            for derived_id in ("work_cities", "work_city_list"):
                derived = result.get(derived_id)
                if derived and "工作地址中去重" in str(derived.get("source_evidence") or ""):
                    result.pop(derived_id)

    slot_matches = [
        (
            match.start(), match.end(), match.group(0),
            next((group for group in match.groups() if group is not None), "").strip(),
        )
        for match in _SLOT_RE.finditer(procedure)
    ]
    slot_matches.extend(
        (match.start("marker"), match.end("marker"), match.group("marker"), match.group("marker"))
        for match in _BARE_GENERIC_SLOT_RE.finditer(procedure)
        if len(set(match.group("marker").lower())) == 1
    )
    for start, end, marker, label in sorted(slot_matches):
        generic_slot = bool(_GENERIC_SLOT_RE.fullmatch(label))
        if not _valid_slot_label(label) and not generic_slot:
            continue
        if marker == "{X月X日}" and any(
            item.get("source_marker") == marker for item in result.values()
        ):
            continue
        source_span = _clause_span(procedure, start, end) if generic_slot else ""
        source_clause = _clause_span(procedure, start, end)
        role_anchor = _generic_slot_role(source_span, marker) if generic_slot else ""
        if (
            generic_slot and marker == "{XXX}" and "resident_name" in result
            and "请问{XXX}在家" in source_span
            and "您知道{XXX}的联系方式" in source_span
        ):
            continue
        if generic_slot and (
            source_span.count(marker) != 1
            or (
                _compact(procedure).count(_compact(source_span)) != 1
                and not role_anchor
            )
        ):
            issues.append(f"ambiguous_generic_slot:{marker}")
            continue
        if (
            generic_slot and not role_anchor and label.isascii()
            and label.isalpha() and label.upper() != "X" * len(label)
        ):
            issues.append(f"unclassified_generic_slot:{marker}")
            continue
        if any(
            _same_slot_occurrence(marker, source_span, source_clause, item, procedure)
            for item in result.values()
        ):
            continue
        if not source_span and _compact(procedure).count(_compact(marker)) > 1:
            continue
        slot_names = (
            (r".*请问您是\{XXX\}本人.*", "resident_name"),
            (r".*尾号.*的账户.*", "account_last_four"),
            (r".*已欠费\{XX\}元.*", "arrears_amount"),
            (r"每月流量.*G", "current_monthly_data_gb"),
            (r"通话.*分钟", "current_voice_minutes"),
            (r"每月增加.*G流量", "additional_monthly_data_gb"),
            (r".*分钟通话", "additional_voice_minutes"),
            (r"月费.*增加.*元", "monthly_fee_increase"),
        )
        inferred_id = next((
            name for pattern, name in slot_names
            if re.fullmatch(pattern, source_span)
            and (name != "resident_name" or marker == "{XXX}")
            and (name != "arrears_amount" or marker == "{XX}")
        ), "") if generic_slot else ""
        if generic_slot and not inferred_id and role_anchor:
            inferred_id = _generic_role_id(role_anchor)
        variable_id = (
            inferred_id or f"sop_slot_{sum(1 for item in result.values() if item.get('review_required')) + 1:03d}"
            if generic_slot else (
                "utility_provider_name" if marker == "{XX燃气/供电局}"
                else "community_health_center_name" if marker == "{XX社区卫生服务中心}"
                else "opening_language" if marker == "{四川话/普通话}"
                else "family_doctor_name" if marker == "{XXX医生}"
                else "call_purpose" if marker == "{缴费提醒/安装预约确认/安全提醒}"
                else "charge_type" if marker == "{燃气费/电费}"
                else "overdue_service_action" if marker == "{停气/停电}"
                else normalize_variable_identifier(label)
            )
        )
        if not variable_id or variable_id in result:
            continue
        if pre_dialogue_only:
            if _is_confirmed_during_dialogue(marker, procedure, questions):
                issues.append(f"variable_not_pre_dialogue:{variable_id}:confirmed_during_dialogue")
                continue
            if (
                generic_slot and not _STRONG_PRE_DIALOGUE_RE.search(source_clause)
                and _generic_slot_requested_during_dialogue(source_clause, marker)
            ):
                issues.append(f"variable_not_pre_dialogue:{variable_id}:customer_response_or_choice")
                continue
            if not _STRONG_PRE_DIALOGUE_RE.search(source_clause) and _slot_is_dialogue_or_derived(procedure, label):
                issues.append(f"variable_not_pre_dialogue:{variable_id}:dialogue_or_derived_slot")
                continue
            accepted, availability, availability_evidence = _pre_dialogue_decision(
                procedure=procedure, scenario=scenario, evidence=source_clause,
                marker=marker, literal="",
                value_source="pre_call_input" if scenario == "outbound" else "conversation",
                description=label, questions=questions,
            )
            if not accepted:
                issues.append(f"variable_not_pre_dialogue:{variable_id}:{availability_evidence}")
                continue
        else:
            availability, availability_evidence = "unknown", ""
        source_node_id = next(
            (
                str(node.get("node_id") or "").strip()
                for node in nodes
                if isinstance(node, Mapping)
                and marker in "\n".join(
                    str(node.get(key) or "")
                    for key in ("source_body", "node_key_info", "instruction")
                )
            ),
            "",
        )
        result[variable_id] = {
            "id": variable_id,
            "name": variable_id,
            "title": variable_id,
            "description": (
                f"SOP 待确认动态字段：{source_span}" if generic_slot
                else f"SOP 动态字段：{label}"
            ),
            "source_evidence": source_span or marker,
            "source_node_id": source_node_id,
            "source_marker": marker,
            "source_span": source_span,
            "source_role_anchor": role_anchor,
            "source_literal": "",
            "source_script": _quoted_script_at(procedure, start, end),
            "binding_hint": "" if generic_slot else label,
            "value_source": "pre_call_input" if scenario == "outbound" else "conversation",
            "used_by": [],
            "route_values": [],
            "required": True,
            "review_required": generic_slot,
            "scenario": scenario,
            "availability": availability,
            "availability_evidence": availability_evidence,
        }
    return list(result.values()), list(dict.fromkeys(issues))
