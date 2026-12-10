#!/usr/bin/env python3
"""需求分析 Agent - 负责需求澄清和问题生成"""

import ast
import re
from difflib import SequenceMatcher
from json_repair import repair_json
from typing import Dict, Any, List, Sequence, Tuple
from pathlib import Path
from .base_agent import BaseAgent
from ..utils.language_utils import build_language_instruction, get_primary_language, parse_supported_languages


def _extract_json_array_string_from_llm_response(raw: str) -> str:
    """从 LLM 回复中抽出问题 JSON 数组文本（thinking + ```json 代码块 / 纯围栏）。"""
    s = (raw or "").strip()
    if not s:
        return s
    lower = s.lower()
    if "```json" in lower:
        pos = lower.find("```json")
        chunk = s[pos + len("```json") :]
        end = chunk.find("```")
        if end != -1:
            chunk = chunk[:end]
        return chunk.strip()
    if s.lstrip().startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    # 少数网关把 content 序列化成「Python 列表字面量」字符串
    if s.startswith("[") and isinstance(s, str) and ("'type'" in s or '"type"' in s):
        try:
            arr = ast.literal_eval(s)
            if isinstance(arr, list):
                text_parts = [
                    str(x.get("text", ""))
                    for x in arr
                    if isinstance(x, dict) and str(x.get("type", "")).lower() == "text"
                ]
                inner = "".join(text_parts).strip()
                if inner:
                    return _extract_json_array_string_from_llm_response(inner)
        except (SyntaxError, TypeError, ValueError):
            pass
    return s


def _coerce_parsed_to_question_dicts(parsed: Any) -> List[Dict[str, Any]]:
    """将 repair_json 结果规范为问题对象列表（兼容外层包装或字符串项）。"""
    if isinstance(parsed, dict):
        for key in ("questions", "items", "clarification_questions", "data"):
            bucket = parsed.get(key)
            if isinstance(bucket, list):
                return [x for x in bucket if isinstance(x, dict)]
        if parsed.get("question"):
            return [parsed]
        return []
    if not isinstance(parsed, list):
        return []
    out: List[Dict[str, Any]] = []
    for x in parsed:
        if isinstance(x, dict):
            out.append(x)
        elif isinstance(x, str) and x.strip():
            out.append({"question": x.strip()})
    return out


def _regex_extract_questions_from_raw(raw: str) -> List[Dict[str, str]]:
    """JSON 结构损坏时，从原文中按 id/question 对抽取（应对截断或引号未转义）。"""
    items: List[Dict[str, str]] = []
    pattern = re.compile(
        r'"id"\s*:\s*"(?P<id>[^"]+)"\s*,\s*"question"\s*:\s*"(?P<q>(?:\\.|[^"\\])*)"',
        re.DOTALL,
    )
    for idx, m in enumerate(pattern.finditer(raw or ""), start=1):
        q = m.group("q").replace('\\"', '"').replace("\\n", "\n").strip()
        if not q:
            continue
        items.append(
            {
                "id": (m.group("id") or f"q{idx}").strip(),
                "question": q,
                "category": "unspecified",
                "priority": "medium",
                "rationale": "",
            }
        )
    return items


def _parse_llm_clarification_array(raw_response: str, json_validator: Any = None) -> List[Dict[str, Any]]:
    """多路径解析 LLM 澄清问题 JSON 数组。"""
    text = _extract_json_array_string_from_llm_response(raw_response)
    candidates: List[Any] = []
    if text.strip():
        try:
            candidates.append(repair_json(text.strip(), return_objects=True))
        except Exception:
            pass
        start, end = text.find("["), text.rfind("]")
        if start != -1 and end > start:
            chunk = text[start : end + 1]
            try:
                candidates.append(repair_json(chunk, return_objects=True))
            except Exception:
                pass
            if json_validator:
                ok, data, _msg = json_validator.validate(chunk)
                if ok:
                    candidates.append(data)
    for parsed in candidates:
        items = _coerce_parsed_to_question_dicts(parsed)
        if items:
            return items
    return _regex_extract_questions_from_raw(raw_response)


def _extract_main_sop_nodes(main_sop_markdown: str) -> List[Dict[str, str]]:
    """从 main_sop.md 提取节点（标题、node_name、node_id）。"""
    text = (main_sop_markdown or "").strip()
    if not text:
        return []
    lines = [ln.rstrip() for ln in text.splitlines()]
    nodes: List[Dict[str, str]] = []
    current_title = ""
    current_node_name = ""
    current_node_id = ""
    current_node_key_info = ""
    for line in lines:
        s = line.strip()
        if s.startswith("## "):
            if current_node_id:
                nodes.append(
                    {
                        "title": current_title.strip(),
                        "node_name": current_node_name.strip(),
                        "node_id": current_node_id.strip(),
                        "node_key_info": current_node_key_info.strip(),
                    }
                )
            current_title = s[3:].strip()
            current_node_name = ""
            current_node_id = ""
            current_node_key_info = ""
            continue
        if s.startswith("- node_name:"):
            current_node_name = s.split(":", 1)[1].strip()
            continue
        if s.startswith("- node_id:"):
            raw = s.split(":", 1)[1].strip()
            current_node_id = raw.strip("`").strip()
            continue
        if s.startswith("- node_key_info:"):
            current_node_key_info = s.split(":", 1)[1].strip()
            continue
    if current_node_id:
        nodes.append(
            {
                "title": current_title.strip(),
                "node_name": current_node_name.strip(),
                "node_id": current_node_id.strip(),
                "node_key_info": current_node_key_info.strip(),
            }
        )
    return [n for n in nodes if n.get("node_id")]


# 问句中禁止出现的内部流程/节点指代（node_id、Node 2、第3节点 等）
_INTERNAL_NODE_REF_RE = re.compile(
    r"(?i)\bnode[_\s-]?\d+\b|"
    r"\bNode\s*[#]?\s*\d+\b|"
    r"节点\s*[#]?\s*\d+|"
    r"第\s*[一二三四五六七八九十\d]+\s*(?:个\s*)?节点|"
    r"ノード\s*[#]?\s*\d+|"
    r"스텝\s*[#]?\s*\d+|"
    r"\bstep\s*[#]?\s*\d+\b",
    re.UNICODE,
)

_PLAIN_QUESTION_RULE_ZH = (
    "问句须直白口语（像同事当面追问），一句一问、好答；"
    "禁止 Node 1/2、node_001、第几步/上一节点 等内部指代，改用业务动作描述"
    "（如「开场说明外呼目的时」「回顾现有保单时」）；避免公文腔套话。"
)
_PLAIN_QUESTION_RULE_EN = (
    "Use plain, direct wording as in a quick chat—not policy-doc tone "
    "(avoid stacking 'What specific…' / 'Are there predefined…'). "
    "Never write Node 1/2/3, node_001, step numbers, or 'the previous/next node'; "
    "name the business moment instead (e.g. 'when you verify identity at the start of the call')."
)
_PLAIN_QUESTION_RULE_JA = (
    "日常会話調で端的に。Node 1/2、node_001、第○节点・前段/次段などの内部指称は禁止。"
    "業務の場面で書く（例：「架電冒頭で本人確認するとき」）。"
)
_PLAIN_QUESTION_RULE_KO = (
    "일상 대화체로 직설적으로. Node 1/2, node_001, N번째 노드 등 내부 지칭 금지. "
    "업무 상황으로 쓸 것(예: 「통화 시작 시 본인 확인할 때」)."
)


def _question_has_internal_node_reference(text: str) -> bool:
    return bool(_INTERNAL_NODE_REF_RE.search(text or ""))


def _plainize_clarification_question(text: str, primary_language: str) -> str:
    """拉丁主语言问句：弱化公文腔开头，保持原意。"""
    pl = _normalize_primary_tag(primary_language)
    if pl not in {"en-US", "es-MX"}:
        return (text or "").strip()
    s = (text or "").strip()
    if not s:
        return s
    replacements = (
        (r"(?i)^What specific\b", "What"),
        (r"(?i)^Are there predefined\b", "Do you have"),
        (r"(?i)^During needs diagnosis\b", "When diagnosing customer needs"),
        (r"(?i)^When recommending products\b", "When recommending a product"),
        (r"(?i)^After the call ends\b", "After the call"),
    )
    for pattern, repl in replacements:
        s = re.sub(pattern, repl, s, count=1)
    return s.strip()


def _sanitize_clarification_question_text(question: str) -> str:
    """去掉问句中的 Node N / node_00x 等指代，并收拢多余空白。"""
    s = (question or "").strip()
    if not s:
        return s
    s = re.sub(r"(?i)\s*,?\s*(in|at|during|for)\s+Node\s*[#]?\s*\d+\s*", " ", s)
    s = re.sub(r"(?i)\s+within\s+Node\s*[#]?\s*\d+\s*", " ", s)
    s = _INTERNAL_NODE_REF_RE.sub("", s)
    s = re.sub(r"\s+([?,;])", r"\1", s)
    s = re.sub(r",\s*,", ",", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    s = re.sub(r"\(\s*\)", "", s)
    return s


def _filter_questions_without_node_refs(
    questions: List[Dict[str, str]],
    *,
    primary_language: str = "zh-CN",
    logger: Any = None,
) -> List[Dict[str, str]]:
    kept: List[Dict[str, str]] = []
    dropped = 0
    for item in questions:
        q_raw = str(item.get("question", "")).strip()
        q = _plainize_clarification_question(
            _sanitize_clarification_question_text(q_raw),
            primary_language,
        )
        rat = _plainize_clarification_question(
            _sanitize_clarification_question_text(str(item.get("rationale", "") or "")),
            primary_language,
        )
        if (
            not q
            or len(q) < 12
            or _question_has_internal_node_reference(q)
            or _question_has_internal_node_reference(rat)
        ):
            dropped += 1
            continue
        out = dict(item)
        out["question"] = q
        if rat:
            out["rationale"] = rat
        out["answer"] = _sanitize_clarification_question_text(
            str(item.get("answer", "") or "")
        )
        kept.append(out)
    if dropped and logger is not None:
        logger.warning(
            "Dropped or sanitized {} clarification question(s) containing internal node/step references.",
            dropped,
        )
    return kept


def _select_clarification_questions(
    questions: Sequence[Dict[str, Any]],
    *,
    max_questions: int,
    duplicate_similarity: float = 0.84,
) -> List[Dict[str, Any]]:
    """Select unresolved questions with semantic-lite dedupe and category breadth."""

    priority_rank = {"high": 0, "medium": 1, "low": 2}
    candidates: List[tuple[int, int, Dict[str, Any], str]] = []
    normalized_seen: List[str] = []
    for index, raw in enumerate(questions or []):
        if not isinstance(raw, dict) or str(raw.get("answer") or "").strip():
            continue
        question = str(raw.get("question") or "").strip()
        if not question:
            continue
        normalized = re.sub(r"[^\w\u4e00-\u9fff]+", " ", question.lower()).strip()
        if any(
            SequenceMatcher(None, normalized, previous).ratio() >= duplicate_similarity
            for previous in normalized_seen
        ):
            continue
        normalized_seen.append(normalized)
        candidates.append(
            (
                priority_rank.get(str(raw.get("priority") or "").lower(), 3),
                index,
                dict(raw),
                str(raw.get("category") or "").strip().lower(),
            )
        )

    candidates.sort(key=lambda item: (item[0], item[1]))
    selected: List[Dict[str, Any]] = []
    selected_indexes: set[int] = set()
    categories: set[str] = set()
    for _rank, index, item, category in candidates:
        if category and category not in categories:
            selected.append(item)
            selected_indexes.add(index)
            categories.add(category)
            if len(selected) >= max(0, int(max_questions)):
                return selected
    for _rank, index, item, _category in candidates:
        if index in selected_indexes:
            continue
        selected.append(item)
        if len(selected) >= max(0, int(max_questions)):
            break
    return selected


def _nodes_text_blob(main_sop_nodes: Sequence[Dict[str, str]]) -> str:
    """节点 title/node_name 拼接，供相关性抽取与 prompt 共用。"""
    parts: List[str] = []
    for node in main_sop_nodes or []:
        if not isinstance(node, dict):
            continue
        for key in ("title", "node_name"):
            v = str(node.get(key) or "").strip()
            if v and v not in parts:
                parts.append(v)
    return "\n".join(parts)


def _format_main_sop_nodes_for_prompt(
    main_sop_nodes: Sequence[Dict[str, str]],
    *,
    zh_labels: bool,
) -> str:
    """主流程节点概要（仅步骤语义，不含 node_id）。"""
    lines: List[str] = []
    step = 0
    for node in main_sop_nodes or []:
        if not isinstance(node, dict):
            continue
        title = str(node.get("title") or "").strip()
        name = str(node.get("node_name") or "").strip()
        if re.match(r"^(?:\d+\.\s*)?Node\s+\d+\s*$", title, re.I):
            title = ""
        if re.match(r"^步骤\s*\d+$", title):
            title = ""
        if not name and not title:
            continue
        step += 1
        label = name or title
        details: List[str] = []
        if title and name and name != title:
            details.append(title)
        key_info = str(node.get("node_key_info") or "").strip()
        if key_info and key_info not in details and key_info != label:
            details.append(key_info)
        detail = " | ".join(details)
        if zh_labels:
            if detail:
                lines.append(f"{step}. {label} — {detail}")
            else:
                lines.append(f"{step}. {label}")
        else:
            if detail:
                lines.append(f"{step}. {label} — {detail}")
            else:
                lines.append(f"{step}. {label}")
    return "\n".join(lines)


def _research_results_prompt_blob(research_results: Any, *, max_chars: int = 2400) -> str:
    """渲染行业研究材料：query/excerpt 结构转可读文本，未知结构回退 JSON。"""
    import json as _json

    if not research_results:
        return ""
    blob = ""
    if isinstance(research_results, dict) and research_results:
        lines: List[str] = []
        for key, entry in research_results.items():
            if not isinstance(entry, dict):
                lines.append(f"【检索 {key}】{entry}")
                continue
            query = str(entry.get("query") or "").strip()
            excerpt = str(entry.get("excerpt") or "").strip()
            error = str(entry.get("error") or "").strip()
            if query:
                lines.append(f"【检索 {key}】{query}")
            if excerpt:
                lines.append(f"摘要：{excerpt}")
            if error:
                lines.append(f"（检索失败：{error}）")
        blob = "\n".join(lines).strip()
    if not blob:
        try:
            blob = _json.dumps(research_results, ensure_ascii=False)
        except (TypeError, ValueError):
            blob = str(research_results)
    blob = (blob or "").strip()
    if len(blob) > max_chars:
        return blob[:max_chars] + "…"
    return blob


def _build_clarification_questions_prompt(
    *,
    primary: str,
    supported_list: List[str],
    business_desc: str,
    business_scenario: str,
    main_sop_nodes: Sequence[Dict[str, str]],
    research_results: Any,
    main_sop_markdown: str,
    sop_reference_text: str,
    data_agent_results: Any,
    min_questions: int = 5,
    max_questions: int = 8,
) -> str:
    """组装 Step2 澄清问题生成的完整 prompt（纯函数，便于预览、单测与人工调优）。

    结构：lang_policy → core_intro → 材料块 1–5（+SOP 全文/Data Agent 补充块）→ req_tail。
    """
    import json as _json

    lang_policy = build_language_instruction(primary, supported_list)
    bs = (business_scenario or "").strip()
    sop_reference_blob = ((sop_reference_text or "").strip())[:1500]
    zh_prompt = primary == "zh-CN"
    ja_prompt = primary == "ja-JP"
    ko_prompt = primary == "ko-KR"
    nodes_outline = _format_main_sop_nodes_for_prompt(main_sop_nodes, zh_labels=zh_prompt)
    research_blob = _research_results_prompt_blob(research_results)
    # 问题数量随 SOP 步骤数自适应，并服从调用方配置的上下界。
    node_count = len([n for n in (main_sop_nodes or []) if isinstance(n, dict)])
    lower = max(1, int(min_questions))
    upper = max(lower, int(max_questions))
    target_q_count = min(upper, max(lower, node_count + 2))
    if zh_prompt:
        scenario_heading = "## 2. 业务场景（business_scenario）\n"
        nodes_heading = "## 3. 主流程步骤概要（按顺序，勿在问句里写步骤编号）\n"
        research_heading = "## 4. 行业研究结果（research_results）\n"
        reference_heading = "## 5. SOP 参考资料（Referance file，随 SOP 附加的说明原文）\n"
        business_heading = "## 1. 业务描述（business_desc）\n"
        data_heading = "## 补充参考：Data Agent 分析（如有）\n"
        core_intro = (
            "字段 id、category、priority 用英文；question、rationale 用 zh-CN。\n"
            f"请**优先**依据下列 1–5 块材料生成最多 {target_q_count} 条待澄清问题：业务描述、业务场景、主流程节点、行业研究、SOP 参考资料。\n"
            "目标是为后续自动生成 Agent 技能包补齐缺失信息：**只针对 SOP 原文未说清、而技能包生成又必须明确的点提问**"
            "（如：步骤完成/验收标准、分支与推进条件、异常与失败处理、模糊术语与阈值、合规告知义务、角色与系统/工具边界）；"
            "原文已写明的内容不要重复问。\n"
            "分工说明：question 只指向原文缺口；answer 仅在 Procedure 或 SOP 参考资料存在可直接定位的答案时预填，禁止依据行业研究推断内部政策。\n"
            "问句应覆盖不同业务环节上的真实疑点，避免泛泛的「里程碑/交接」套话。\n\n"
            "优先确认会改变节点执行动作、客户反馈后的分支条件或下一去向的缺口；已有明确话术和跳转时不要重复提问。"
            "SOP 可以是叙述、分号分隔或多级编号，按实际语义判断，不依赖固定格式。"
            "若实际缺口少于目标数量，只返回真实缺口，不凑数。\n\n"
        )
        req_tail = (
            "要求：紧扣 1–5 块中的场景与流程，一句一问。"
            f"{_PLAIN_QUESTION_RULE_ZH}\n"
            "只输出 JSON 数组（以 [ 开头、] 结尾），元素字段：id, question, category, priority, rationale, answer；"
            "priority 取 high/medium/low。\n"
            "answer：仅当 Procedure 或 SOP 参考资料（Referance file）中有可逐字定位的直接答案时预填；"
            "不得依据行业研究、常识或部分线索补全内部规则。没有直接证据必须返回空字符串。\n"
        )
    elif ja_prompt:
        scenario_heading = "## 2. 業務シナリオ（business_scenario）\n"
        nodes_heading = "## 3. メインフロー节点概要（main_sop_nodes、順序どおり）\n"
        research_heading = "## 4. 業界調査（research_results）\n"
        reference_heading = "## 5. SOP 参考資料（Referance file、SOP 添付の説明原文）\n"
        business_heading = "## 1. 業務説明（business_desc）\n"
        data_heading = "## 補足：Data Agent 分析（あれば）\n"
        core_intro = (
            "フィールド id・category・priority は英語；question・rationale は ja-JP のみ。\n"
            f"下記 1〜5 の材料を**最優先**に、最大 {target_q_count} 件の確認質問を作成。\n"
            "目的は Agent スキルパッケージ自動生成の不足情報補完。SOP 原文が明確にしていない点"
            "（完了/検収基準、分岐・遷移条件、例外・失敗時処理、曖昧語・閾値、コンプライアンス告知、人/システム/ツール境界）"
            "のみ質問し、原文に明記済みの内容は聞かない。\n"
            "分担：question は原文の不足点のみ。answer は Procedure または SOP 参考資料に直接特定できる答えがある場合だけ予填し、業界調査から内部規則を推測しない。\n"
            "各ノードの実務上の疑問を分散させ、汎用のマイルストーン／引き継ぎの定型句は避ける。\n\n"
        )
        req_tail = (
            "要件：1〜5 に沿うこと。1 文 1 問。材料にない内容は作らない。"
            f"{_PLAIN_QUESTION_RULE_JA} "
            "材料が中国語でも question・rationale は日本語に言い換え（中国語の長文貼付禁止）。\n"
            "JSON 配列のみ（[ 〜 ]）。各要素: id, question, category, priority, rationale, answer；priority は high/medium/low。\n"
            "answer：Procedure または SOP 参考資料に逐語的に特定できる直接回答がある場合のみ記入。"
            "業界調査・常識・部分的手がかりによる補完は禁止し、直接根拠がなければ空文字列。\n"
        )
    elif ko_prompt:
        scenario_heading = "## 2. 업무 시나리오（business_scenario）\n"
        nodes_heading = "## 3. 메인 플로우 노드 개요（main_sop_nodes, 순서）\n"
        research_heading = "## 4. 업계 조사（research_results）\n"
        reference_heading = "## 5. SOP 참고 자료（Referance file, SOP 첨부 설명 원문）\n"
        business_heading = "## 1. 업무 설명（business_desc）\n"
        data_heading = "## 보충: Data Agent 분석（있을 경우）\n"
        core_intro = (
            "필드 id·category·priority 는 영어；question·rationale 은 ko-KR 만.\n"
            f"아래 1~5 자료를 **우선** 근거로 최대 {target_q_count}개 확인 질문 작성.\n"
            "목표는 Agent 스킬 패키지 자동 생성에 필요한 누락 정보 보완. SOP 원문이 명확히 하지 않은 점"
            "(완료/검수 기준, 분기·전이 조건, 예외·실패 처리, 모호 용어·임계값, 컴플라이언스 고지, 사람/시스템/도구 경계)만 질문하고, "
            "원문에 이미 명시된 내용은 묻지 말 것.\n"
            "역할 분담: question 은 원문 누락점만 묻고, answer 는 Procedure 또는 SOP 참고 자료에서 직접 확인되는 경우에만 미리 기입하며 업계 조사로 내부 정책을 추론하지 않는다.\n"
            "노드별 실무 의문을 나누고 일반적인 마일스톤/인수인계 상투어는 피할 것.\n\n"
        )
        req_tail = (
            "요건: 1~5에 맞출 것. 한 문장 한 질문. "
            f"{_PLAIN_QUESTION_RULE_KO} "
            "중국어 자료라도 question·rationale 은 한국어로 바꿔 쓸 것.\n"
            "JSON 배열만([~]). 항목: id, question, category, priority, rationale, answer；priority 는 high/medium/low.\n"
            "answer：Procedure 또는 SOP 참고 자료에서 문구를 직접 확인할 수 있을 때만 기입. "
            "업계 조사·상식·부분 단서로 보완하지 말고 직접 근거가 없으면 빈 문자열.\n"
        )
    else:
        scenario_heading = "## 2. Business scenario (business_scenario)\n"
        nodes_heading = "## 3. Main flow steps (in order; do not label them Node 1/2/3 in questions)\n"
        research_heading = "## 4. Industry research (research_results)\n"
        reference_heading = "## 5. SOP reference notes (Referance file, attached to the SOP)\n"
        business_heading = "## 1. Business description (business_desc)\n"
        data_heading = "## Supplementary: Data Agent analysis (if any)\n"
        core_intro = (
            f"Write `question` and `rationale` in `{primary}` only; keep `id`, `category`, `priority` in English.\n"
            f"Produce up to {target_q_count} clarification questions grounded **first** in sections 1–5 below "
            "(business_desc, business_scenario, main_sop_nodes, research_results, sop_reference).\n"
            "Goal: close information gaps so a downstream agent skill package can be generated—ask ONLY about points "
            "the SOP leaves unclear but the package needs (completion/acceptance criteria, branching and transition "
            "conditions, failure/exception handling, vague terms and thresholds, compliance disclosures, human/system/tool boundaries); "
            "do not ask what the SOP already states. "
            "Questions target only gaps; pre-fill answer only when Procedure or SOP reference notes contain "
            "a directly locatable answer. Never infer internal policy from industry research. "
            "Spread questions across real workflow steps; avoid generic milestone/handoff boilerplate.\n\n"
            "Prioritize gaps that change a state's action, observable customer-response branch, or next destination. "
            "Do not ask again about scripts or routes already stated. The SOP may be prose, semicolon-delimited, or numbered; "
            "judge its meaning without assuming a fixed format. Return fewer questions when fewer real gaps exist.\n\n"
        )
        req_tail = (
            "Requirements: tie each question to sections 1–5; one short sentence each. "
            f"{_PLAIN_QUESTION_RULE_EN} "
            + (
                f"Paraphrase in {primary} only—do not paste CJK from inputs into question/rationale. "
                if primary in {"en-US", "es-MX"}
                else ""
            )
            + "Output ONLY a JSON array [ ... ]; fields: id, question, category, priority, rationale, answer; "
            "priority is high, medium, or low.\n"
            + (
                f"answer: a pre-filled answer in {primary} only when it is directly locatable in Procedure or "
                "SOP reference notes (Referance file). Do not complete partial clues or use industry knowledge; "
                "return an empty string when direct evidence is absent.\n"
            )
        )

    scenario_block = f"{scenario_heading}{bs}\n\n" if bs else f"{scenario_heading}(未提供)\n\n" if zh_prompt else f"{scenario_heading}(not provided)\n\n"
    nodes_block = (
        f"{nodes_heading}{nodes_outline}\n\n"
        if nodes_outline
        else f"{nodes_heading}(未提供)\n\n" if zh_prompt else f"{nodes_heading}(not provided)\n\n"
    )
    research_block = (
        f"{research_heading}{research_blob}\n\n"
        if research_blob
        else f"{research_heading}(未提供)\n\n" if zh_prompt else f"{research_heading}(not provided)\n\n"
    )
    reference_block = (
        f"{reference_heading}{sop_reference_blob}\n\n"
        if sop_reference_blob
        else f"{reference_heading}(未提供)\n\n" if zh_prompt else f"{reference_heading}(not provided)\n\n"
    )
    data_supp_block = ""
    if data_agent_results:
        data_supp_block = f"{data_heading}{_json.dumps(data_agent_results, ensure_ascii=False)[:2000]}\n\n"

    materials_body = (
        f"{business_heading}{business_desc}\n\n"
        f"{scenario_block}"
        f"{nodes_block}"
        f"{research_block}"
        f"{reference_block}"
        f"{data_supp_block}"
    )

    return f"{lang_policy}\n\n{core_intro}{materials_body}{req_tail}"


def _extract_chinese_terms(text: str) -> List[str]:
    return re.findall(r"[\u4e00-\u9fff]{2,}", text or "")


_SUPPORTED_PRIMARY_TAGS = frozenset({"zh-CN", "en-US", "ja-JP", "ko-KR", "es-MX"})

_DEFAULT_DOMAIN_HINT = {
    "zh-CN": "当前业务场景",
    "en-US": "this business scenario",
    "ja-JP": "本件のテレマーケティング業務",
    "ko-KR": "해당 업무",
    "es-MX": "este escenario de negocio",
}

_QUALITY_LEXICON: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "zh-CN": {
        "forbidden": ("该", "其", "这一步", "上一节点", "下一节点", "node_", "Node ", "节点1", "节点2", "第1节点", "第2节点"),
        "completion": ("完成", "核验", "标准", "记录"),
        "transition": ("流转", "触发", "阻断", "中止"),
        "failure": ("失败", "异常", "未通过", "拒绝"),
    },
    "en-US": {
        "forbidden": (
            "this step",
            "that step",
            "the previous node",
            "the next node",
            "said node",
            "node_",
            "Node 1",
            "Node 2",
            "Node 3",
            "Node 4",
            "in Node",
            "at Node",
        ),
        "completion": ("complete", "verify", "criteria", "evidence", "record"),
        "transition": ("transition", "trigger", "block", "abort", "handoff"),
        "failure": ("fail", "reject", "error", "exception", "denied"),
    },
    "ja-JP": {
        "forbidden": ("このステップ", "そのステップ", "当該手順", "前段", "次段", "node_", "Node ", "ノード1", "ノード2"),
        "completion": ("完了", "検証", "基準", "記録"),
        "transition": ("移行", "遷移", "トリガ", "中止", "分岐"),
        "failure": ("失敗", "拒否", "例外", "未承認"),
    },
    "ko-KR": {
        "forbidden": ("해당 단계", "그 단계", "이전 노드", "다음 노드", "위 단계", "node_", "Node ", "노드 1", "노드 2"),
        "completion": ("완료", "검증", "기준", "증빙", "기록"),
        "transition": ("전환", "분기", "중단", "트리거", "이관"),
        "failure": ("실패", "거부", "예외", "미달"),
    },
    "es-MX": {
        "forbidden": ("este paso", "ese paso", "el nodo anterior", "el nodo siguiente", "dicho nodo", "node_"),
        "completion": ("complet", "verific", "criterio", "evidencia", "registro"),
        "transition": ("transición", "dispara", "bloque", "abort", "paso"),
        "failure": ("fallo", "error", "rechaz", "deneg"),
    },
}


def _normalize_primary_tag(primary: str) -> str:
    p = (primary or "zh-CN").strip()
    return p if p in _SUPPORTED_PRIMARY_TAGS else "en-US"


def _resolve_primary_and_supported(context: Dict) -> Tuple[str, List[str]]:
    sup = context.get("supported_languages")
    raw = context.get("context_supported_languages")
    raw_str = raw.strip() if isinstance(raw, str) else ""
    if isinstance(sup, list) and sup:
        supported = list(sup)
    else:
        supported = parse_supported_languages(raw_str or "zh-CN")
    primary = context.get("primary_language") or get_primary_language(supported)
    primary = _normalize_primary_tag(primary)
    return primary, supported


def _join_domain_terms(terms: Sequence[str], primary_language: str) -> str:
    sep = ", " if primary_language in {"en-US", "ko-KR", "es-MX"} else "、"
    return sep.join(terms)


def _text_has_cjk(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", s or ""))


def _text_has_japanese_kana(s: str) -> bool:
    return bool(re.search(r"[\u3040-\u309f\u30a0-\u30ff]", s or ""))


def _source_copy_is_chinese_not_japanese(*texts: str) -> bool:
    """材料主要为中文文案（无假名），但主语言可能配置为 ja-JP。"""
    merged = " ".join(str(t).strip() for t in texts if t and str(t).strip())
    if not _text_has_cjk(merged):
        return False
    return not _text_has_japanese_kana(merged)


def _question_contains_verbatim_cjk_from_sources(
    q: str,
    *,
    business_desc: str,
    business_scenario: str,
    main_sop_markdown: str,
    main_sop_nodes: List[Dict[str, str]],
    min_len: int = 6,
) -> bool:
    """问句是否整段粘贴了中文材料/节点名（造成 ja/ko 与 zh 混排）。"""
    fragments: List[str] = []
    for t in _extract_relevance_terms_i18n(
        "zh-CN", business_desc, business_scenario, main_sop_markdown, limit=24
    ):
        if len(t) >= min_len:
            fragments.append(t)
    for node in main_sop_nodes or []:
        if not isinstance(node, dict):
            continue
        nm = str(node.get("node_name") or node.get("title") or "").strip()
        if len(nm) >= min_len:
            fragments.append(nm)
    qq = q or ""
    return any(frag in qq for frag in fragments)


def _extract_relevance_terms(*texts: str, limit: int = 12) -> List[str]:
    return _extract_relevance_terms_i18n("zh-CN", *texts, limit=limit)


def _extract_relevance_terms_i18n(
    primary_language: str,
    *texts: str,
    limit: int = 12,
) -> List[str]:
    pl = _normalize_primary_tag(primary_language)
    if pl == "zh-CN":
        terms_cn: List[str] = []
        for t in texts:
            for m in _extract_chinese_terms(str(t)):
                if m not in terms_cn and len(m) >= 2:
                    terms_cn.append(m)
                if len(terms_cn) >= limit:
                    return terms_cn
        return terms_cn

    merged_parts: List[str] = []
    for t in texts:
        if t is not None and str(t).strip():
            merged_parts.append(str(t))
    merged = " ".join(merged_parts)

    if pl in {"en-US", "es-MX"}:
        out: List[str] = []
        for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]{3,}", merged):
            if w.lower() not in [x.lower() for x in out]:
                out.append(w)
            if len(out) >= limit:
                return out
        return out

    if pl == "ko-KR":
        out_ko: List[str] = []
        for m in re.findall(r"[\uac00-\ud7af]{2,}", merged):
            if m not in out_ko:
                out_ko.append(m)
            if len(out_ko) >= limit:
                return out_ko
        for w in re.findall(r"[A-Za-z]{3,}", merged):
            if w.lower() not in [x.lower() for x in out_ko]:
                out_ko.append(w)
            if len(out_ko) >= limit:
                return out_ko
        return out_ko

    if pl == "ja-JP":
        out_ja: List[str] = []
        for m in re.findall(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]{2,}", merged):
            if m not in out_ja:
                out_ja.append(m)
            if len(out_ja) >= limit:
                return out_ja
        return out_ja

    return _extract_relevance_terms_i18n("zh-CN", *texts, limit=limit)


def _terminology_contains_non_scripts_for_latin(question: str) -> bool:
    for ch in question or "":
        if "\u4e00" <= ch <= "\u9fff":
            return True
        if "\u3040" <= ch <= "\u30ff":
            return True
        if "\uac00" <= ch <= "\ud7af":
            return True
        if "\u1100" <= ch <= "\u11ff":
            return True
    return False


def _question_text_language_compliant(
    text: str,
    primary: str,
    *,
    lang_check_context: Dict[str, Any] | None = None,
) -> bool:
    q = text or ""
    pl = _normalize_primary_tag(primary)
    ctx = lang_check_context or {}
    biz = str(ctx.get("business_desc") or "")
    scen = str(ctx.get("business_scenario") or "")
    sop_md = str(ctx.get("main_sop_markdown") or "")
    nodes = ctx.get("main_sop_nodes") or []

    if pl == "zh-CN":
        return bool(re.search(r"[\u4e00-\u9fff]", q))

    if pl in {"en-US", "es-MX"}:
        if _terminology_contains_non_scripts_for_latin(q):
            return False
        return bool(re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", q))

    if pl == "ja-JP":
        if not _text_has_japanese_kana(q):
            return False
        if _source_copy_is_chinese_not_japanese(biz, scen, sop_md) and _question_contains_verbatim_cjk_from_sources(
            q,
            business_desc=biz,
            business_scenario=scen,
            main_sop_markdown=sop_md,
            main_sop_nodes=nodes,
        ):
            return False
        return True

    if pl == "ko-KR":
        if not re.search(r"[\uac00-\ud7af]", q):
            return False
        if _source_copy_is_chinese_not_japanese(biz, scen, sop_md) and _question_contains_verbatim_cjk_from_sources(
            q,
            business_desc=biz,
            business_scenario=scen,
            main_sop_markdown=sop_md,
            main_sop_nodes=nodes,
        ):
            return False
        return True

    return True


def _max_question_chars_for_quality(primary: str) -> int:
    return 140 if _normalize_primary_tag(primary) == "zh-CN" else 200


def _build_business_context_label(
    business_desc: str,
    business_scenario: str,
    *,
    primary_language: str = "zh-CN",
) -> str:
    pl = _normalize_primary_tag(primary_language)
    terms = _extract_relevance_terms_i18n(pl, business_desc, business_scenario, limit=4)
    if terms and not (pl in {"ja-JP", "ko-KR"} and _source_copy_is_chinese_not_japanese(business_desc, business_scenario)):
        return _join_domain_terms(terms, pl)
    compact = " ".join([x.strip() for x in [business_desc, business_scenario] if x and x.strip()])
    if compact.strip():
        if pl in {"en-US", "es-MX", "ja-JP", "ko-KR"} and _text_has_cjk(compact):
            if pl in {"ja-JP", "ko-KR"} and _source_copy_is_chinese_not_japanese(business_desc, business_scenario):
                return _DEFAULT_DOMAIN_HINT.get(pl, _DEFAULT_DOMAIN_HINT["en-US"])
            if pl in {"en-US", "es-MX"}:
                return _DEFAULT_DOMAIN_HINT.get(pl, _DEFAULT_DOMAIN_HINT["en-US"])
        return compact[:48] if len(compact) > 48 else compact.strip()
    return _DEFAULT_DOMAIN_HINT.get(pl, _DEFAULT_DOMAIN_HINT["en-US"])


# 当节点展示名与主语言脚本不兼容（如 en-US 下中文 node_name）时，用业务化短语代替技术节点代号。
_STEP_FOCUS_FALLBACK: Dict[str, Tuple[str, ...]] = {
    "en-US": (
        "the first critical milestone in the journey you described",
        "the next core stage after initial handling",
        "the main handoff between adjacent workflow stages",
    ),
    "es-MX": (
        "el primer hito crítico del recorrido descrito",
        "la siguiente etapa central tras el manejo inicial",
        "el principal punto de traspaso entre etapas consecutivas del flujo",
    ),
    "zh-CN": ("上述主流程中的关键环节", "相邻业务阶段衔接处", "客户动线中的核心步骤"),
    "ja-JP": ("記載の主フロー上の重要段階", "隣接する業務段階の接続点", "顧客動線上の中核ステップ"),
    "ko-KR": ("기술된 주요 흐름의 핵심 단계", "인접 업무 단계의 연결 지점", "고객 동선의 핵심 단계"),
}


def _step_label_for_fallback(node: Dict[str, str], primary_language: str, node_index_zero_based: int) -> str:
    pl = _normalize_primary_tag(primary_language)
    nm = str(node.get("node_name", "") or node.get("title", "") or "").strip()
    bucket = _STEP_FOCUS_FALLBACK.get(pl, _STEP_FOCUS_FALLBACK["en-US"])
    generic = bucket[node_index_zero_based % len(bucket)]
    if pl == "zh-CN" and nm:
        return nm if len(nm) <= 40 else nm[:40] + "…"
    if pl == "ja-JP":
        if nm and _text_has_japanese_kana(nm):
            return nm if len(nm) <= 40 else nm[:40] + "…"
        return generic
    if pl == "ko-KR":
        if nm and re.search(r"[\uac00-\ud7af]", nm):
            return nm if len(nm) <= 40 else nm[:40] + "…"
        return generic
    if pl in {"en-US", "es-MX"}:
        if nm and not _text_has_cjk(nm):
            return nm if len(nm) <= 72 else nm[:72] + "…"
        return generic
    if nm:
        return nm if len(nm) <= 40 else nm[:40] + "…"
    return generic


def _sop_fallback_language_pack(primary_language: str):
    """返回 completion / transition 问句模板与 rationale 模板（按轮换索引使用）。"""
    pl = _normalize_primary_tag(primary_language)

    zh_completion = (
        "在{domain}场景中，关于「{step_label}」这一业务环节，完成前必须满足哪些可核验条件？",
        "围绕{domain}场景，「{step_label}」的完成标准如何定义，并如何现场核验？",
        "针对{domain}场景，「{step_label}」需要记录哪些结果才算业务上完成？",
    )
    zh_transition = (
        "在{domain}场景中，从「{step_label}」推进到「{next_label}」时，触发条件与阻断条件分别是什么？",
        "围绕{domain}场景，进入「{next_label}」前，在「{step_label}」阶段必须满足哪些通过条件，哪些情况必须中止？",
        "针对{domain}场景，「{step_label}」到「{next_label}」的推进依据是什么，失败时如何处理？",
    )
    en_completion = (
        'For {domain}, what verifiable prerequisites must hold before "{step_label}" may be marked complete?',
        'For {domain}, how is completion of "{step_label}" defined on-site, and how do you verify it?',
        'For {domain}, which outcomes must be recorded to consider "{step_label}" successfully finished?',
    )
    en_transition = (
        'For {domain}, what triggers and blocking conditions apply when moving from "{step_label}" to "{next_label}"?',
        'For {domain}, what gates are required before advancing from "{step_label}" to "{next_label}", and when must staff stop?',
        'For {domain}, what determines the move from "{step_label}" to "{next_label}", and how are failures handled?',
    )
    ja_completion = (
        "{domain}において、「{step_label}」を完了とみなす前に検証すべき前提条件は何ですか？",
        "{domain}において、「{step_label}」の完了定義と現場検証の方法は何ですか？",
        "{domain}において、「{step_label}」完了のために必須の記録は何ですか？",
    )
    ja_transition = (
        "{domain}において、「{step_label}」から「{next_label}」への遷移条件と阻止条件は何ですか？",
        "{domain}において、「{next_label}」に進む前の「{step_label}」段階のゲートおよび中止要件は何ですか？",
        "{domain}において、「{step_label}」から「{next_label}」への判定基準と失敗時の扱いは何ですか？",
    )
    ko_completion = (
        '{domain}에서 "{step_label}"를 완료로 보려면 어떤 검증 가능한 선행 조건이 필요합니까?',
        '{domain}에서 "{step_label}"의 완료 기준과 현장 검증 방법은 무엇입니까?',
        '{domain}에서 "{step_label}" 완료에 필요한 결과 기록 항목은 무엇입니까?',
    )
    ko_transition = (
        '{domain}에서 "{step_label}"에서 "{next_label}"로 전환될 트리거 및 차단 조건은 무엇입니까?',
        '{domain}에서 "{next_label}"로 진행되기 전 "{step_label}" 단계의 게이트와 중단 사례는 무엇입니까?',
        '{domain}에서 "{step_label}"에서 "{next_label}"로 넘어갈 근거와 실패 처리는 무엇입니까?',
    )
    es_completion = (
        'Para {domain}, ¿qué prerrequisitos verificables deben cumplirse antes de considerar completado «{step_label}»?',
        'Para {domain}, ¿cómo se define y verifica en sitio la finalización de «{step_label}»?',
        'Para {domain}, ¿qué resultados deben registrarse para dar por finalizado correctamente «{step_label}»?',
    )
    es_transition = (
        'Para {domain}, ¿cuáles son las condiciones de activación y bloqueo al pasar de «{step_label}» a «{next_label}»?',
        'Para {domain}, ¿qué requisitos exige «{step_label}» antes de avanzar a «{next_label}» y cuándo se debe detener?',
        'Para {domain}, ¿cuál es el criterio de transición entre «{step_label}» y «{next_label}», y cómo se gestionan los fallos?',
    )

    packs = {
        "zh-CN": {
            "completion": zh_completion,
            "transition": zh_transition,
            "completion_rationale_tpl": "该问题用于明确「{step_label}」的完成判定，使主流程可执行、可验收。",
            "transition_rationale_tpl": "用于消除「{step_label}」与「{next_label}」之间的边界歧义，避免流程跳转冲突。",
            "fallback_lang_note": "",
        },
        "en-US": {
            "completion": en_completion,
            "transition": en_transition,
            "completion_rationale_tpl": 'Clarifies verifiable completion criteria for "{step_label}".',
            "transition_rationale_tpl": 'Reduces ambiguity when handing off from "{step_label}" to "{next_label}".',
            "fallback_lang_note": "",
        },
        "ja-JP": {
            "completion": ja_completion,
            "transition": ja_transition,
            "completion_rationale_tpl": "「{step_label}」の完了判定と運用妥当性を明確にするため。",
            "transition_rationale_tpl": "「{step_label}」と「{next_label}」の境界あいまいさによる遷移衝突を防ぐため。",
            "fallback_lang_note": "",
        },
        "ko-KR": {
            "completion": ko_completion,
            "transition": ko_transition,
            "completion_rationale_tpl": "「{step_label}」 완료 기준과 실행 가능성을 명확히 하기 위함입니다.",
            "transition_rationale_tpl": "「{step_label}」과「{next_label}」 사이 전환의 모호성을 줄이기 위함입니다.",
            "fallback_lang_note": "",
        },
        "es-MX": {
            "completion": es_completion,
            "transition": es_transition,
            "completion_rationale_tpl": "Define criterios de finalización verificables para «{step_label}».",
            "transition_rationale_tpl": "Reduce ambigüedad al pasar de «{step_label}» a «{next_label}».",
            "fallback_lang_note": "",
        },
    }
    return packs.get(pl, packs["zh-CN"])


class RequirementAnalystAgent(BaseAgent):
    """需求分析 Agent - 负责需求澄清和问题生成
    
    主要职责：
    - 分析用户业务描述，识别模糊点和缺失信息
    - 使用 Deep Research 搜索行业最佳实践
    - 生成待澄清问题清单
    - 支持人工确认环节（Human-in-the-Loop）
    
    工作流程：
    1. 接收用户业务描述
    2. 头脑风暴分析模糊点
    3. Deep Research 搜索行业需求
    4. 生成 3-5 个待澄清问题
    5. 输出问题清单并等待用户确认
    """
    
    def __init__(self, name: str, orchestrator, **kwargs):
        """初始化 Agent
        
        Args:
            name: Agent 名称
            orchestrator: Agent 编排器
            **kwargs: 其他参数
        """
        super().__init__(name, orchestrator, **kwargs)
        use_react = bool((self.model_config or {}).get("use_react", False))
        if use_react:
            # 按配置启用 ReAct（默认关闭，Step1 走 JSON-only LLM 路径）。
            self._init_react_agent()
        else:
            self.logger.info("RequirementAnalyst ReAct disabled by config (use_react=false)")
        
        # 从工具字典中获取工具
        self.deep_research_tool = self.tools.get('deep_research')
        self.json_validator = self.tools.get('json_validator')
        
        # 初始化状态标志
        self.agent_initialization_attempted = True
    
    async def execute(self, task: str, context: dict) -> dict:
        """执行任务
        
        Args:
            task: 任务描述
            context: 上下文信息，包含：
                - business_desc: 业务描述
                - mock_mode: 是否使用 Mock 模式（默认 True）
                - output_dir: 输出目录
                
        Returns:
            执行结果，包含：
                - questions: 待澄清问题列表
                - output_files: 输出文件列表
                - metadata: 元数据
        """
        self.logger.info(f"Starting requirement analysis for task: {task[:50]}...")
        
        # 提取上下文信息
        business_desc = context.get("business_desc", "")
        business_scenario = context.get("business_scenario", "")
        mock_mode = context.get("mock_mode", True)
        output_dir = Path(context.get("output_dir", "./output/step1"))
        
        # 确保输出目录存在
        output_dir.mkdir(parents=True, exist_ok=True)
        
        self.logger.info(f"Business description: {business_desc[:50]}...")
        self.logger.info(f"Mock mode: {mock_mode}")
        
        # 生成问题
        if mock_mode:
            self.logger.info("Generating MOCK questions...")
            questions = self._generate_mock_questions(business_desc)
        else:
            # 真实模式优先走稳定的 ChatModel 调用（严格要求输出 JSON，避免 ReAct 混入思考文本导致解析失败）
            try:
                self.logger.info("Generating questions with LLM (JSON-only)...")
                questions = await self._generate_questions_with_llm(business_desc, context)
            except Exception as e:
                error_msg = f"LLM question generation failed in REAL mode: {e}"
                self.logger.error(error_msg)
                raise RuntimeError(error_msg) from e
        
        # 格式化为 Markdown
        markdown_content = self._format_questions_to_markdown(questions)
        
        # 写入文件
        output_file = output_dir / "step2_clarification_questions.md"
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(markdown_content)
        
        self.logger.info(f"Questions written to {output_file}")
        
        # 同时保存为 JSON 格式（便于后续处理）
        json_file = output_dir / "step2_questions.json"
        if self.json_validator:
            self.json_validator.save_json(
                {
                    "questions": questions,
                    "business_desc": business_desc,
                    "business_scenario": business_scenario,
                    "step1_main_sop_file": context.get("step1_main_sop_file", ""),
                },
                str(json_file)
            )
            self.logger.info(f"Questions saved to {json_file}")
        
        return {
            "questions": questions,
            "output_files": [str(output_file), str(json_file)],
            "metadata": {
                "question_count": len(questions),
                "mock_mode": mock_mode,
                "business_desc_length": len(business_desc),
                "business_scenario_length": len(business_scenario or ""),
            }
        }

    def _is_question_set_high_quality(
        self,
        questions: List[Dict[str, str]],
        *,
        relevance_terms: List[str],
        min_required: int,
        primary_language: str = "zh-CN",
        chinese_source_materials: bool = False,
    ) -> bool:
        """检查问题集是否满足可读性与业务贴合度门禁。"""
        if not questions:
            return False
        pl = _normalize_primary_tag(primary_language)
        lex = _QUALITY_LEXICON.get(pl, _QUALITY_LEXICON["en-US"])
        forbidden_refs = lex["forbidden"]
        max_len = _max_question_chars_for_quality(pl)
        business_hits = 0
        intent_kinds = set()
        starts = set()
        rel_slice = [t for t in (relevance_terms or [])[:8] if t]
        has_rel = bool(rel_slice)
        latin_primary = pl in {"en-US", "es-MX"}

        def _mentions_business(term: str, qq: str) -> bool:
            if not term:
                return False
            if latin_primary:
                return term.lower() in qq.lower()
            return term in qq

        for item in questions:
            q = str(item.get("question", "")).strip()
            if not q:
                return False
            if len(q) > max_len:
                return False
            if _question_has_internal_node_reference(q):
                return False
            if latin_primary:
                q_low = q.lower()
                if any(ref.lower() in q_low for ref in forbidden_refs if ref):
                    return False
            else:
                if any(ref in q for ref in forbidden_refs if ref):
                    return False

            hit = False
            if has_rel:
                if chinese_source_materials and pl == "ja-JP":
                    hit = _text_has_japanese_kana(q)
                elif chinese_source_materials and pl == "ko-KR":
                    hit = bool(re.search(r"[\uac00-\ud7af]", q))
                else:
                    hit = any(_mentions_business(t, q) for t in rel_slice)
            else:
                # 无可抽取业务词时，不再用 node_id 作为弱代理（问句不出现内部节点代号）
                hit = len(q.strip()) >= 12
            if hit:
                business_hits += 1

            starts.add(q[:10])
            completion_kw = lex["completion"]
            transition_kw = lex["transition"]
            failure_kw = lex["failure"]
            if latin_primary:
                qx = q.lower()
                if any(k.lower() in qx for k in completion_kw):
                    intent_kinds.add("completion")
                if any(k.lower() in qx for k in transition_kw):
                    intent_kinds.add("transition")
                if any(k.lower() in qx for k in failure_kw):
                    intent_kinds.add("failure")
            else:
                if any(k in q for k in completion_kw):
                    intent_kinds.add("completion")
                if any(k in q for k in transition_kw):
                    intent_kinds.add("transition")
                if any(k in q for k in failure_kw):
                    intent_kinds.add("failure")

        if business_hits < min(2, min_required):
            return False
        min_intents = 0 if pl in {"zh-CN", "ja-JP", "ko-KR"} else 2
        if chinese_source_materials and pl in {"en-US", "es-MX"}:
            min_intents = 0
        if len(intent_kinds) < min_intents:
            return False
        if len(questions) >= 6 and len(starts) < 3:
            return False
        return True

    async def _generate_questions_with_llm(self, business_desc: str, context: Dict) -> List[Dict[str, str]]:
        """使用基础 ChatModel 生成问题（强制 JSON-only 输出）。"""
        data_agent_results = context.get("data_agent_results", {}) or {}
        research_results = context.get("research_results", {}) or {}
        main_sop_markdown = (context.get("main_sop_markdown") or "").strip()
        explicit_sop_param = (context.get("step1_main_sop_file") or "").strip()
        seed_nodes = context.get("main_sop_nodes_seed") or []
        main_sop_nodes = [n for n in seed_nodes if isinstance(n, dict) and n.get("node_id")] or _extract_main_sop_nodes(main_sop_markdown)

        primary, supported_list = _resolve_primary_and_supported(context)
        bs = (context.get("business_scenario") or "").strip()
        sop_reference_blob = ((context.get("sop_reference_text") or "").strip())[:1500]
        lang_check_context = {
            "business_desc": business_desc,
            "business_scenario": bs,
            "main_sop_markdown": main_sop_markdown,
            "main_sop_nodes": main_sop_nodes,
        }
        prompt = _build_clarification_questions_prompt(
            primary=primary,
            supported_list=supported_list,
            business_desc=business_desc,
            business_scenario=bs,
            main_sop_nodes=main_sop_nodes,
            research_results=research_results,
            main_sop_markdown=main_sop_markdown,
            sop_reference_text=(context.get("sop_reference_text") or ""),
            data_agent_results=data_agent_results,
        )

        raw_llm_response = await self.call_llm(prompt, context)
        parsed_items = _parse_llm_clarification_array(raw_llm_response, self.json_validator)

        # 兼容：部分网关/模型会把“内容块列表”序列化为 JSON，例如：
        # [{"type":"thinking","thinking":"..."}, {"type":"text","text":"[...]"}]
        if (
            parsed_items
            and isinstance(parsed_items[0], dict)
            and "type" in parsed_items[0]
            and ("text" in parsed_items[0] or "thinking" in parsed_items[0])
        ):
            text_payload = "".join(
                str(it.get("text", ""))
                for it in parsed_items
                if isinstance(it, dict) and it.get("type") == "text"
            ).strip()
            if text_payload:
                parsed_items = _parse_llm_clarification_array(text_payload, self.json_validator)

        # 轻量校验：确保每项都有 id/question
        cleaned: List[Dict[str, str]] = []
        for idx, item in enumerate(parsed_items):
            if not isinstance(item, dict):
                continue
            # 兼容中英字段名（部分模型可能输出中文 key）
            qid = str(
                item.get("id")
                or item.get("ID")
                or item.get("编号")
                or item.get("问题ID")
                or f"Q{idx+1}"
            )
            qq = str(item.get("question") or item.get("问题") or item.get("question_text") or "").strip()
            if not qq:
                continue
            cleaned.append(
                {
                    "id": qid,
                    "question": qq,
                    "category": str(item.get("category") or item.get("类别") or "unspecified"),
                    "priority": str(item.get("priority") or item.get("优先级") or "medium"),
                    "rationale": str(item.get("rationale") or item.get("理由") or item.get("原因") or ""),
                    "answer": str(
                        item.get("answer")
                        or item.get("suggested_answer")
                        or item.get("suggestedAnswer")
                        or item.get("建议答案")
                        or item.get("建议回答")
                        or item.get("回答")
                        or item.get("答案")
                        or ""
                    ).strip(),
                }
            )

        if not cleaned:
            try:
                if parsed_items and isinstance(parsed_items[0], dict):
                    self.logger.warning(
                        "LLM output parsed but invalid question items; first_item_keys={}",
                        list(parsed_items[0].keys()),
                    )
            except Exception:
                pass
            raise ValueError("LLM output parsed but contains no valid questions")

        cleaned = _filter_questions_without_node_refs(
            cleaned,
            primary_language=primary,
            logger=self.logger,
        )
        if not cleaned:
            if main_sop_nodes:
                # 不再硬失败：LLM 大量违规引用内部节点时，降级为确定性模板问题
                self.logger.warning(
                    "Only {} question(s) remain after removing internal node/step references; "
                    "fallback to SOP-aligned template questions.",
                    len(cleaned),
                )
                cleaned = self._build_sop_aligned_questions(
                    main_sop_nodes,
                    business_desc=business_desc,
                    business_scenario=bs,
                    primary_language=primary,
                )
            else:
                raise ValueError(
                    "LLM output parsed but too few questions remain after removing internal node/step references"
                )

        llm_cleaned = list(cleaned)

        # 非中文主语言：脚本级门禁，避免整批混入与 primary 不符的书写体系
        if primary != "zh-CN" and cleaned:

            def _nl_fields_ok(item: Dict[str, str]) -> bool:
                if not _question_text_language_compliant(
                    str(item.get("question", "")), primary, lang_check_context=lang_check_context
                ):
                    return False
                rationale = str(item.get("rationale", "") or "").strip()
                if rationale and not _question_text_language_compliant(
                    rationale, primary, lang_check_context=lang_check_context
                ):
                    return False
                answer = str(item.get("answer", "") or "").strip()
                if answer and not _question_text_language_compliant(
                    answer, primary, lang_check_context=lang_check_context
                ):
                    return False
                return True

            n_lang_ok = sum(1 for q in cleaned if _nl_fields_ok(q))
            if n_lang_ok < len(cleaned):
                kept = [q for q in cleaned if _nl_fields_ok(q)]
                self.logger.warning(
                    "Question language/script mismatch for primary_language={} (ok={}/{}); kept={}.",
                    primary,
                    n_lang_ok,
                    len(cleaned),
                    len(kept),
                )
                if kept:
                    cleaned = kept
                elif main_sop_nodes:
                    cleaned = self._build_sop_aligned_questions(
                        main_sop_nodes,
                        business_desc=business_desc,
                        business_scenario=bs,
                        primary_language=primary,
                    )

        # 兜底：若问题与业务上下文弱相关或质量门禁未通过，则改用确定性模板问题（不出现 node_id 等技术代号）
        if main_sop_nodes:
            relevance_terms = _extract_relevance_terms_i18n(
                primary,
                business_desc,
                bs,
                _nodes_text_blob(main_sop_nodes),
                _research_results_prompt_blob(research_results, max_chars=4000),
                explicit_sop_param,
                main_sop_markdown,
                sop_reference_blob,
                limit=12,
            )
            rel_slice = [t for t in relevance_terms[:8] if t]

            business_term_hits = 0
            chinese_materials = _source_copy_is_chinese_not_japanese(
                business_desc, bs, explicit_sop_param, main_sop_markdown
            )
            for q in cleaned:
                qq = str(q.get("question", ""))
                if primary in {"ja-JP", "ko-KR"} and chinese_materials:
                    if _question_text_language_compliant(
                        qq, primary, lang_check_context=lang_check_context
                    ):
                        business_term_hits += 1
                elif rel_slice:
                    if primary in {"en-US", "es-MX"}:
                        ql = qq.lower()
                        if any(t.lower() in ql for t in rel_slice):
                            business_term_hits += 1
                    else:
                        if any(t in qq for t in rel_slice):
                            business_term_hits += 1
                elif len(qq.strip()) >= 12:
                    business_term_hits += 1

            min_required = min(len(cleaned), max(2, min(3, len(main_sop_nodes))))
            quality_ok = self._is_question_set_high_quality(
                cleaned,
                relevance_terms=relevance_terms,
                min_required=min_required,
                primary_language=primary,
                chinese_source_materials=chinese_materials,
            )
            term_min = 1 if primary in {"ja-JP", "ko-KR", "zh-CN", "en-US", "es-MX"} else 2

            def _lang_compliant_llm_batch(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
                out: List[Dict[str, str]] = []
                for q in items:
                    if _question_text_language_compliant(
                        str(q.get("question", "")),
                        primary,
                        lang_check_context=lang_check_context,
                    ):
                        out.append(q)
                return out

            if business_term_hits < min(term_min, len(cleaned)) or not quality_ok:
                llm_compliant = _lang_compliant_llm_batch(llm_cleaned)
                if llm_compliant:
                    self.logger.warning(
                        "Quality gate failed (business_term_hits={}, min_required={}, quality_ok={}); "
                        "keeping {} LLM question(s) grounded in business materials.",
                        business_term_hits,
                        min_required,
                        quality_ok,
                        len(llm_compliant),
                    )
                    cleaned = llm_compliant[:8]
                else:
                    self.logger.warning(
                        "Generated questions are weak/low-quality (business_term_hits={}, min_required={}, quality_ok={}); "
                        "fallback to SOP-aligned template questions.",
                        business_term_hits,
                        min_required,
                        quality_ok,
                    )
                    templated = self._build_sop_aligned_questions(
                        main_sop_nodes,
                        business_desc=business_desc,
                        business_scenario=bs,
                        primary_language=primary,
                    )
                    templated_ok = _lang_compliant_llm_batch(templated)
                    if templated_ok:
                        cleaned = templated_ok
                    elif len(llm_compliant) >= 1:
                        cleaned = llm_compliant
                    else:
                        cleaned = templated_ok or templated
        return cleaned

    def _build_sop_aligned_questions(
        self,
        main_sop_nodes: List[Dict[str, str]],
        *,
        business_desc: str = "",
        business_scenario: str = "",
        primary_language: str = "zh-CN",
    ) -> List[Dict[str, str]]:
        """基于 Step1 main_sop 节点生成强绑定澄清问题（确定性兜底）。"""
        pl = _normalize_primary_tag(primary_language)
        pack = _sop_fallback_language_pack(pl)
        completion_templates = pack["completion"]
        transition_templates = pack["transition"]
        rc_tpl = pack["completion_rationale_tpl"]
        rt_tpl = pack["transition_rationale_tpl"]
        questions: List[Dict[str, str]] = []
        domain_hint = _build_business_context_label(
            business_desc,
            business_scenario,
            primary_language=pl,
        )
        for idx, node in enumerate(main_sop_nodes, start=1):
            node_id = str(node.get("node_id", "")).strip()
            if not node_id:
                continue
            step_label = _step_label_for_fallback(node, pl, idx - 1)
            completion_tpl = completion_templates[(idx - 1) % len(completion_templates)]
            qtext = completion_tpl.format(domain=domain_hint, step_label=step_label)
            questions.append(
                {
                    "id": f"q{len(questions) + 1}",
                    "question": qtext,
                    "category": "Journey",
                    "priority": "high",
                    "rationale": rc_tpl.format(step_label=step_label),
                    "answer": "",
                }
            )
            if idx < len(main_sop_nodes):
                next_node = main_sop_nodes[idx]
                next_id = str(next_node.get("node_id", "")).strip()
                if not next_id:
                    continue
                next_label = _step_label_for_fallback(next_node, pl, idx)
                transition_tpl = transition_templates[(idx - 1) % len(transition_templates)]
                qtext_t = transition_tpl.format(
                    domain=domain_hint,
                    step_label=step_label,
                    next_label=next_label,
                )
                questions.append(
                    {
                        "id": f"q{len(questions) + 1}",
                        "question": qtext_t,
                        "category": "Journey",
                        "priority": "high",
                        "rationale": rt_tpl.format(step_label=step_label, next_label=next_label),
                        "answer": "",
                    }
                )
            if len(questions) >= 8:
                break
        return questions[:8]
    
    def _generate_mock_questions(self, business_desc: str) -> List[Dict[str, str]]:
        """生成 Mock 问题（用于测试）
        
        Args:
            business_desc: 业务描述
            
        Returns:
            问题列表
        """
        self.logger.info("Generating mock questions based on business description")
        return self._generate_mock_questions_default(business_desc)
    
    def _generate_mock_questions_default(self, business_desc: str) -> List[Dict[str, str]]:
        """生成 Mock 问题（硬编码逻辑，用于降级）
        
        Args:
            business_desc: 业务描述
            
        Returns:
            问题列表
        """
        self.logger.info("Generating default mock questions")
        
        # 从配置中读取 Mock 问题模板
        agent_config = self.config or {}
        mock_questions_config = agent_config.get('mock_questions', {})
        self._debug_log(
            run_id="post-fix",
            hypothesis_id="H3",
            location="requirement_analyst_agent.py:149",
            message="Reading requirement_analyst config from orchestrator",
            data={
                "orchestrator_config_keys": list((self.orchestrator.config or {}).keys()),
                "has_agent_configs": "agent_configs" in (self.orchestrator.config or {}),
                "agent_configs_keys": list((self.orchestrator.config.get("agent_configs", {}) or {}).keys()),
                "requirement_analyst_found": bool(self.config),
                "mock_questions_keys": list((mock_questions_config or {}).keys()),
            },
        )
        
        # 获取基础问题列表
        base_questions = mock_questions_config.get('base_questions', [])
        
        # 如果配置中没有，使用默认值
        if not base_questions:
            base_questions = self._get_default_base_questions()
        
        # 根据业务描述长度决定是否添加附加问题
        threshold = mock_questions_config.get('detailed_desc_threshold', 200)
        if len(business_desc) > threshold:
            additional_questions = mock_questions_config.get('additional_questions_for_detailed_desc', [])
            if not additional_questions:
                additional_questions = self._get_default_additional_questions()
            base_questions.extend(additional_questions)
        
        self.logger.info(f"Generated {len(base_questions)} mock questions")
        return base_questions
    
    def _get_default_base_questions(self) -> List[Dict[str, str]]:
        """获取默认的基础问题列表（从配置文件读取）
        
        Returns:
            基础问题列表
        """
        # 从配置中读取基础问题模板
        agent_config = self.config or {}
        mock_questions_config = agent_config.get('mock_questions', {})
        base_questions = mock_questions_config.get('base_questions')
        
        # 如果配置中没有，从 fallback 读取
        if not base_questions:
            fallback_templates = agent_config.get('fallback_templates', {})
            base_questions = fallback_templates.get('default_base_questions')
        
        # 如果仍然没有，使用空列表作为最后的降级保护
        if not base_questions:
            self.logger.warning("No base questions found in config")
            base_questions = []
        
        return base_questions
    
    def _get_default_additional_questions(self) -> List[Dict[str, str]]:
        """获取默认的附加问题列表（从配置文件读取）
        
        Returns:
            附加问题列表
        """
        # 从配置中读取附加问题模板
        agent_config = self.config or {}
        mock_questions_config = agent_config.get('mock_questions', {})
        additional_questions = mock_questions_config.get('additional_questions_for_detailed_desc')
        
        # 如果配置中没有，从 fallback 读取
        if not additional_questions:
            fallback_templates = agent_config.get('fallback_templates', {})
            additional_questions = fallback_templates.get('default_additional_questions')
        
        # 如果仍然没有，使用空列表作为最后的降级保护
        if not additional_questions:
            self.logger.warning("No additional questions found in config")
            additional_questions = []
        
        return additional_questions
    
    async def _generate_questions_with_react(self, business_desc: str, context: Dict) -> List[Dict[str, str]]:
        """使用 ReAct 模式生成问题（自主推理 + 工具调用）
        
        Args:
            business_desc: 业务描述
            context: 上下文信息，包含 data_agent_results 等
            
        Returns:
            问题列表
        """
        # 从配置中加载 ReAct prompt 模板
        agent_config = self.config or {}
        task_prompts = agent_config.get('task_prompts', {})
        react_prompt_template = task_prompts.get(
            'react_questions_with_deep_research',
            self._get_default_react_prompt_template()
        )
        
        # 格式化 prompt
        react_prompt = react_prompt_template.format(
            business_desc=business_desc,
            data_agent_results=context.get("data_agent_results", {})
        )
        primary_rc, supported_rc = _resolve_primary_and_supported(context)
        react_prompt += "\n\n" + build_language_instruction(primary_rc, supported_rc)

        # 使用 ReActAgent 调用（会自动进行多轮推理和工具调用）
        response = await self.call_react_agent(react_prompt, context)

        def _extract_json_array(text: str):
            if not isinstance(text, str):
                return None
            cleaned = text.strip()
            # 去掉常见 code fence
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned)

            # 直接尝试整段解析
            try:
                obj = repair_json(cleaned, return_objects=True)
                return obj
            except Exception:
                pass

            # 尝试截取第一个 JSON 数组
            start = cleaned.find("[")
            end = cleaned.rfind("]")
            if start != -1 and end != -1 and end > start:
                candidate = cleaned[start : end + 1]
                try:
                    return repair_json(candidate, return_objects=True)
                except Exception:
                    return None
            return None

        parsed = _extract_json_array(response)
        if isinstance(parsed, list):
            self.logger.info(f"Successfully generated {len(parsed)} questions with ReAct")
            return parsed

        error_msg = "Failed to parse ReAct response as JSON array in REAL mode"
        self.logger.error(error_msg)
        raise RuntimeError(error_msg)
    
    def _get_default_react_prompt_template(self) -> str:
        """获取默认的 ReAct prompt 模板（配置降级保护）
        
        注意：提示词应从配置文件加载，此方法仅在配置缺失时作为降级保护
        
        Returns:
            ReAct prompt 模板字符串
        """
        # 从配置中读取 ReAct prompt 模板
        react_prompt_template = self.task_prompts.get('react_questions_with_deep_research', '')
        
        # 如果配置中没有，使用最小化降级保护
        if not react_prompt_template:
            self.logger.warning("ReAct prompt template not found in config, using minimal fallback")
            react_prompt_template = "请分析业务描述，识别模糊点和缺失信息，生成待澄清问题清单（包含id, question, category, priority, rationale）。"
        
        return react_prompt_template
    
    def _get_default_markdown_template(self) -> str:
        """获取默认的 Markdown 输出模板（配置降级保护）
        
        注意：模板应从配置文件加载，此方法仅在配置缺失时作为降级保护
        
        Returns:
            Markdown 模板字符串
        """
        # 从配置中读取 Markdown 模板
        output_formatting = self.config.get('output_formatting', {})
        markdown_template = output_formatting.get('markdown_template', '')
        
        # 如果配置中没有，使用最小化降级保护
        if not markdown_template:
            self.logger.warning("Markdown template not found in config, using minimal fallback")
            markdown_template = "# Step 1: 需求澄清问题清单\n\n{questions_content}"
        
        return markdown_template
    
    def _format_questions_to_markdown(self, questions: List[Dict[str, str]]) -> str:
        """将问题列表格式化为 Markdown
        
        Args:
            questions: 问题列表
            
        Returns:
            Markdown 格式的问题清单
        """
        # 从配置中加载 Markdown 模板
        agent_config = self.config or {}
        output_formatting = agent_config.get('output_formatting', {})
        markdown_template = output_formatting.get('markdown_template')
        
        # 如果配置中没有，使用默认模板
        if not markdown_template:
            markdown_template = self._get_default_markdown_template()
        
        # 获取优先级图标映射
        priority_icons = self._get_default_priority_icons()
        
        # 格式化每个问题
        questions_content = ""
        for question in questions:
            priority = question.get('priority', 'medium')
            icon = priority_icons.get(priority, '🟡')
            questions_content += self._format_single_question(question, icon) + "\n"
        
        # 填充到模板
        markdown_content = markdown_template.format(questions_content=questions_content)
        
        return markdown_content
    
    def _format_single_question(self, question: Dict[str, str], priority_icon: str) -> str:
        """格式化单个问题为 Markdown（默认实现）
        
        Args:
            question: 问题字典
            priority_icon: 优先级图标
            
        Returns:
            Markdown 格式的单个问题
        """
        lines = [
            f"### {priority_icon} {question['id']}: {question['question']}",
            "",
            f"**类别**: `{question['category']}`",
            "",
        ]
        
        if "rationale" in question:
            lines.extend([
                f"**为什么问这个问题**: {question['rationale']}",
                "",
            ])

        prefilled_answer = str(question.get("answer", "") or "").strip()
        if prefilled_answer:
            lines.extend([
                f"**预填答案（请确认或修改）**: {prefilled_answer}",
                "",
            ])

        lines.extend([
            "**您的回答**:",
            "",
            "```",
            "（请填写您的回答）",
            "```",
            "",
            "---",
            "",
        ])
        
        return "\n".join(lines)
    
    def _get_default_priority_icons(self) -> Dict[str, str]:
        """获取默认的优先级图标映射（配置降级保护）
        
        注意：图标映射应从配置文件加载，此方法仅在配置缺失时作为降级保护
        
        Returns:
            优先级图标字典
        """
        # 从配置中读取优先级图标映射
        output_formatting = self.config.get('output_formatting', {})
        priority_icons = output_formatting.get('priority_icons')
        
        # 如果配置中没有，使用默认图标作为降级保护
        if not priority_icons:
            self.logger.warning("Priority icons not found in config, using default fallback")
            priority_icons = {
                'high': '🔴',
                'medium': '🟡',
                'low': '⚪'
            }
        
        return priority_icons
    
    async def close(self):
        """关闭资源"""
        self.logger.info("RequirementAnalystAgent closing")
