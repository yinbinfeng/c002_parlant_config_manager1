#!/usr/bin/env python3
"""Guideline ↔ canned response 按需绑定（4～6 条强关联，不为绑而绑）。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from json_repair import repair_json

from .domain_lexicon import theme_anchors as _theme_anchors_from_lexicon
from .logger import logger
from .text_ngram import containment, text_ngrams

MIN_SELECTIVE_BINDINGS = 4
MAX_SELECTIVE_BINDINGS = 6
MIN_BINDING_STRENGTH = 0.82

# ---- P0：对齐验收阈值 ----
ALIGN_MIN_ANCHOR_HITS = 2          # 主题词命中下限（锚词命中可豁免）
FIXED_SCRIPT_MIN_OVERLAP = 0.35    # 保真对：content 与 quote 的 n-gram 重合下限

# 泛开场锚词（命中这些不代表与具体 guideline 对齐）
_GENERIC_OPENING_ANCHORS = (
    "这里是客服中心",
    "请问您今天主要想咨询哪一项",
    "请问今天主要想咨询哪方面",
    "有什么可以帮您",
    "请问有什么可以帮助您",
)

# 主题锚词：统一由 domain_lexicon 提供（通用层 + 域叠加层）
_THEME_ANCHORS: Tuple[Tuple[str, Tuple[str, ...]], ...] = _theme_anchors_from_lexicon()

_CJK_TOKEN_RE = re.compile(r"[一-鿿]{2,}")
_LATIN_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9]{1,}")

_STOP_TOKENS = frozenset(
    {
        "客户", "用户", "我们", "你们", "客服", "进行", "相关", "当前", "需要",
        "必须", "不得", "可以", "通过", "以及", "或者", "如果", "一个", "本节点",
        "the", "and", "for", "with", "you", "your", "our",
    }
)


def _guideline_theme_tokens(gl: dict) -> List[str]:
    """从 guideline condition/action/description 抽主题词（去停用词）。

    长连续中文串（无标点切段，如「并转接至人工坐席通道」）额外切 2/3-gram，
    避免整串作为 token 导致与话术后缀子串（如「转接」「人工」）永远失配。
    """
    blob = " ".join(
        str((gl or {}).get(k) or "")
        for k in ("condition", "action", "description")
    )
    raw: List[str] = []
    for t in _CJK_TOKEN_RE.findall(blob):
        if len(t) <= 4:
            raw.append(t)
        else:
            raw.extend(t[i : i + 2] for i in range(len(t) - 1))
            raw.extend(t[i : i + 3] for i in range(len(t) - 2))
    raw += _LATIN_TOKEN_RE.findall(blob)
    out: List[str] = []
    for t in raw:
        t = t.strip()
        if not t or t in _STOP_TOKENS or len(t) < 2:
            continue
        if t not in out:
            out.append(t)
    return out


def _guideline_theme_key(gl: dict, canned_response_id: str = "") -> str:
    """粗粒度主题（用于同文冲突判定与 fixed_script 对齐）。

    先以 condition（客户触发面）判定；无命中再回退 action/description 全 blob，
    兼顾精度与覆盖（如 wechat/区县 锚词常在 action 侧）。
    """
    cid = str(canned_response_id or "")
    condition = str((gl or {}).get("condition") or "")
    full_blob = (
        " ".join(str((gl or {}).get(k) or "") for k in ("condition", "action", "description", "guideline_id"))
        + " "
        + cid
    )
    for blob in (condition, full_blob):
        low = blob.lower()
        for key, anchors in _THEME_ANCHORS:
            for a in anchors:
                if a.lower() in low:
                    return key
    return ""


def _looks_like_customer_utterance_echo(content: str, gl: dict) -> bool:
    """content 像『客户自己的话』而非客服话术：命中 condition 引号片段，或第一人称短陈述。"""
    s = str(content or "").strip()
    if not s:
        return False
    cond = str((gl or {}).get("condition") or "")
    for frag in re.findall(r"[‘’'\"「」『』]([^‘’'\"「」『』]{2,30})[‘’'\"「」『』]", cond):
        frag = frag.strip()
        if len(frag) >= 2 and frag in s:
            return True
    if "您" not in s and len(s) <= 30 and re.match(r"^(我|咱|俺|本人)", s):
        return True
    return False


def _canned_anchor_hits(content: str, gl: dict) -> int:
    tokens = _guideline_theme_tokens(gl)
    if not tokens:
        return 0
    c = str(content or "")
    hits = 0
    for t in tokens:
        if len(t) < 2:
            continue
        if t in c:
            hits += 1
    return hits


def _is_generic_opening(content: str) -> bool:
    s = str(content or "")
    return any(a in s for a in _GENERIC_OPENING_ANCHORS)


def _canned_matches_guideline(content: str, gl: dict, canned_response_id: str = "") -> bool:
    """对齐验收：content 须贴合该 guideline 的主题/锚词；仅泛开场不算对齐。"""
    text = str(content or "").strip()
    if not text:
        return False
    # 客户话术回声（如"我预算只有10万"）一律视为不对齐——canned 是客服侧话术
    if _looks_like_customer_utterance_echo(text, gl):
        return False
    theme = _guideline_theme_key(gl, canned_response_id)
    # 强主题锚词命中即对齐（如「企业微信」「您还在吗」「区县」）
    if theme == "greet":
        # 问候类话术用问候标记判定（元词如「开场/外呼」不会出现在话术文本中）
        if any(m in text for m in ("您好", "你好", "感谢接听", "请问", "早上好", "下午好", "晚上好")):
            return True
    if theme:
        low = text.lower()
        for key, anchors in _THEME_ANCHORS:
            if key != theme:
                continue
            if any(a.lower() in low for a in anchors):
                return True
    if _is_generic_opening(text) and theme and theme != "greet":
        return False
    return _canned_anchor_hits(text, gl) >= ALIGN_MIN_ANCHOR_HITS


def _fixed_script_overlap(content: str, quote: str) -> float:
    return containment(text_ngrams(str(quote or "")), text_ngrams(str(content or "")))


def _light_polish_fixed_quote(quote: str) -> str:
    """fixed_script 原文的轻量口播化：去首尾空白、补结尾标点，不改参数/变量。"""
    s = str(quote or "").strip().strip("‘’'\"「」『』 ")
    s = re.sub(r"\s+", " ", s)
    if s and not s.endswith(("？", "?", "。", "！", "!")):
        s += "。"
    return s


_INTERNAL_FIXED_SCRIPT_TAIL_RE = re.compile(
    r"(?:[。！？!?；;]\s*|\s{2,})(?="
    r"(?:坐席|Agent|agent|客服(?:应|需|要)|系统应|引导客户|向客户说明|执行本节点|使用SOP))"
)


def _customer_facing_fixed_quote(value: str) -> str:
    """剔除固定话术后误拼接的坐席动作说明。"""

    text = str(value or "").strip()
    match = _INTERNAL_FIXED_SCRIPT_TAIL_RE.search(text)
    if match:
        text = text[: match.start()]
    return text.strip(" \t，,。；;：:‘’“”'\"「」")


def _node_theme_blob(node: dict) -> str:
    return " ".join(
        str(node.get(k) or "")
        for k in ("node_name", "node_key_info", "instruction")
    )


def _fixed_scripts_index(refined_sop: dict) -> List[dict]:
    """sop_semantic_map.fixed_scripts → [{node_id, quote, theme, node_blob}]

    过滤退化 quote（去占位符/标点后实义字符 <8），防止 "#车型#。" 之类空壳被保真采用。
    """
    nodes = [n for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)]
    out: List[dict] = []
    supported_by_node: Dict[str, Dict[str, dict]] = {}

    def add_supported(node: dict, raw_quote: Any, source_kind: str) -> None:
        node_id = str(node.get("node_id") or node.get("state_id") or "").strip()
        quote = _customer_facing_fixed_quote(str(raw_quote or ""))
        quote_key = _compact_script_key(quote)
        if not node_id or not quote_key:
            return
        meaningful = re.sub(r"#[^#]{1,30}#", "", quote)
        meaningful = re.sub(r"[\s，。！？!?、；;：:…~\-—'\"「」『』（）()【】]", "", meaningful)
        if len(meaningful) < 8:
            return
        supported_by_node.setdefault(node_id, {}).setdefault(
            quote_key,
            {
                "node_id": node_id,
                "node_name": str(node.get("node_name") or node.get("state_name") or "").strip(),
                "quote": quote,
                "blob": f"{_node_theme_blob(node)} {quote}",
                "source_kind": source_kind,
                "clause_role": "customer_utterance",
            },
        )

    # Step3 只消费有源证据的话术。结构化 fixed_scripts 优先；旧版 Markdown
    # 仅通过明确标签或明确的客户传达动作回退，不从普通 node_key_info 片段猜测。
    from .sop_hierarchy_semantics import extract_fixed_scripts

    for node in nodes:
        for raw_quote in _ensure_list(node.get("fixed_scripts")):
            add_supported(node, raw_quote, "structured_fixed_script")
        evidence_fields = [node.get("source_body"), node.get("node_key_info")]
        for evidence in evidence_fields:
            for raw_quote in extract_fixed_scripts(str(evidence or "")):
                add_supported(node, raw_quote, "explicit_script_label")

    sem = (refined_sop or {}).get("sop_semantic_map")
    semantic_items = sem.get("fixed_scripts") if isinstance(sem, dict) else []
    for item in semantic_items or []:
        if not isinstance(item, dict):
            continue
        nid = str(
            item.get("node_id") or item.get("target_node_id") or item.get("node") or item.get("target") or ""
        ).strip()
        quote = _customer_facing_fixed_quote(str(
            item.get("quote") or item.get("content") or item.get("script") or item.get("text") or item.get("value") or ""
        ))
        quote_key = _compact_script_key(quote)
        supported = supported_by_node.get(nid, {}).get(quote_key)
        if not supported:
            continue
        out.append(dict(supported))

    seen_script_keys = {_compact_script_key(str(item.get("quote") or "")) for item in out}
    for supported in supported_by_node.values():
        for quote_key, item in supported.items():
            if quote_key not in seen_script_keys:
                out.append(dict(item))
                seen_script_keys.add(quote_key)
    return out


_TRUSTED_FIXED_SCRIPT_SOURCE_KINDS = frozenset(
    {"structured_fixed_script", "explicit_script_label"}
)


def fixed_script_source_issue(source: Any) -> str:
    """校验固定话术来源契约，不依赖行业、节点编号或业务关键词。"""

    if not isinstance(source, dict):
        return "missing_source"
    if str(source.get("clause_role") or "").strip() != "customer_utterance":
        return "invalid_clause_role"
    if str(source.get("source_kind") or "").strip() not in _TRUSTED_FIXED_SCRIPT_SOURCE_KINDS:
        return "untrusted_source_kind"
    if not str(source.get("node_id") or "").strip():
        return "missing_node_id"
    if not str(source.get("quote") or "").strip():
        return "missing_quote"
    return ""


def guideline_requires_fixed_script_source(guideline: Any) -> bool:
    """固定话术保真 Guideline 必须绑定带可信来源契约的 canned response。"""

    return (
        isinstance(guideline, dict)
        and str(guideline.get("source") or "").strip() == "sop_fixed_script"
    )


def _compact_script_key(text: str) -> str:
    return re.sub(r"[\s，,。；;：:（）()【】\[\]{}<>《》‘’“”'\"#]+", "", str(text or "")).lower()


def _safe_script_slug(value: str, fallback: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    if not slug:
        slug = fallback
    return slug[:48]


def _fixed_script_business_condition(
    refined_sop: dict,
    *,
    node_id: str,
    node_name: str,
) -> str:
    """优先使用真实入边条件，入口节点回退到可观察的入态信号。"""

    nodes = [
        node
        for node in (refined_sop.get("main_sop_nodes") or [])
        if isinstance(node, dict)
    ]
    inbound: List[str] = []
    for source in nodes:
        for transition in source.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            if str(transition.get("target_state_id") or "").strip() != node_id:
                continue
            if str(transition.get("source") or "").strip() == "source_sequence_contract":
                continue
            condition = str(transition.get("condition") or "").strip()
            if condition and condition not in inbound:
                inbound.append(condition)
    if inbound:
        if len(inbound) == 1:
            condition = inbound[0]
            return condition if condition.startswith(("当", "若", "如果")) else f"当{condition}时"
        return "当满足以下任一业务条件时：" + "；".join(inbound[:2])

    node = next(
        (item for item in nodes if str(item.get("node_id") or "").strip() == node_id),
        {},
    )
    entry_signals = (node.get("node_contract") or {}).get("entry_signals")
    for raw in entry_signals if isinstance(entry_signals, list) else []:
        signal = str(raw or "").strip()
        if not signal or "进入当前主流程阶段" in signal or "上一节点" in signal:
            continue
        signal = signal.rstrip("。；; ")
        return signal if signal.startswith(("当", "若", "如果")) else f"当{signal}时"
    label = node_name or node_id or "当前业务"
    return f"当系统进入「{label}」节点且该节点固定话术尚未播报时"


def ensure_fixed_script_canned_pairs(
    guidelines: List[dict],
    canned: List[dict],
    refined_sop: dict,
) -> Tuple[List[dict], List[dict], List[str]]:
    """Keep node-local fixed scripts in chat_state, without duplicate rules.

    Step7 deterministically embeds every source-backed ``fixed_scripts`` item in
    the owning state's chat_state. Creating one global guideline and canned row
    per script duplicates execution and inflates the rule package, so this
    compatibility hook now removes those legacy pairs instead.
    """
    scripts = _fixed_scripts_index(refined_sop or {})
    if not scripts:
        return guidelines, canned, ["fixed_script_pairs_empty"]
    source_keys = {
        (
            str(script.get("node_id") or "").strip(),
            _compact_script_key(str(script.get("quote") or "")),
        )
        for script in scripts
        if str(script.get("node_id") or "").strip()
        and _compact_script_key(str(script.get("quote") or ""))
    }
    removed_gids = {
        str(item.get("guideline_id") or "").strip()
        for item in guidelines or []
        if isinstance(item, dict)
        and (
            str(item.get("source") or "").strip() == "sop_fixed_script"
            or str(item.get("guideline_id") or "").startswith("sop_fixed_script_gl_")
        )
    }
    removed_cids: set[str] = set()
    out_cr: List[dict] = []
    patches: List[str] = []
    for raw in canned or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        cid = str(item.get("canned_response_id") or "").strip()
        source = item.get("fixed_script_source")
        key = (
            str(source.get("node_id") or "").strip(),
            _compact_script_key(str(source.get("quote") or "")),
        ) if isinstance(source, dict) else ("", "")
        if key in source_keys or cid.startswith("sop_fixed_script_cr_"):
            if cid:
                removed_cids.add(cid)
                patches.append(f"fixed_script_embedded_in_chat_state:{cid}")
            continue
        item["bind_guideline_ids"] = [
            str(gid).strip()
            for gid in _ensure_list(item.get("bind_guideline_ids"))
            if str(gid).strip() and str(gid).strip() not in removed_gids
        ]
        out_cr.append(item)

    out_gl: List[dict] = []
    for raw in guidelines or []:
        if not isinstance(raw, dict):
            continue
        gid = str(raw.get("guideline_id") or "").strip()
        if gid in removed_gids:
            patches.append(f"fixed_script_guideline_removed:{gid}")
            continue
        item = dict(raw)
        item["bind_canned_response_ids"] = [
            str(cid).strip()
            for cid in _ensure_list(item.get("bind_canned_response_ids"))
            if str(cid).strip() and str(cid).strip() not in removed_cids
        ]
        out_gl.append(item)
    out_gl, out_cr, sync_patches = sync_canned_guideline_bindings(out_gl, out_cr)
    patches.extend(sync_patches)
    return out_gl, out_cr, patches


def _guideline_matches_fixed_script(gl: dict, fs: dict, *, gl_theme: str) -> bool:
    """绑定 guideline 是否对应该 fixed_script（target_node / 主题锚点 / 主题词重合）。

    主题锚点要求命中 fs 的 quote 原文（而非宽泛 blob），防误配。"""
    target_ids = [str(x).strip() for x in _ensure_list((gl or {}).get("target_node_ids"))]
    if target_ids and str(fs.get("node_id") or "") in target_ids:
        return True
    quote_low = str(fs.get("quote") or "").lower()
    if gl_theme:
        for key, anchors in _THEME_ANCHORS:
            if key != gl_theme:
                continue
            if any(a.lower() in quote_low for a in anchors):
                return True
        return False
    # 无明确主题时，用主题词重合度兜底（对 blob，要求 >=2 个长 token 命中）
    blob = str(fs.get("blob") or "")
    hits = sum(1 for t in _guideline_theme_tokens(gl) if len(t) >= 2 and t in blob)
    return hits >= ALIGN_MIN_ANCHOR_HITS


def align_canned_with_fixed_scripts(
    guidelines: List[dict],
    canned: List[dict],
    refined_sop: dict,
) -> Tuple[List[dict], List[str]]:
    """P0-A：绑定与 fixed_scripts 语义一致时，content 优先采用 SOP 话术原文/微调。

    命中后写入 ``fixed_script_source``，供审计、跳过 LLM 自由重写与重合度校验。
    """
    scripts = _fixed_scripts_index(refined_sop or {})
    if not scripts:
        return canned, ["fixed_scripts_empty"]
    gl_by_id = _guideline_by_id(guidelines)
    cr_by_id = _canned_by_id(canned)
    patches: List[str] = []
    used_quotes: Dict[str, str] = {}  # normalized quote -> theme
    for cid, cr in cr_by_id.items():
        gid = _resolve_bound_guideline_id(gl_by_id, cr)
        if not gid:
            continue
        gl = gl_by_id.get(gid) or {}
        gl_theme = _guideline_theme_key(gl, cid)
        best = None
        best_score = 0.0
        for fs in scripts:
            if not _guideline_matches_fixed_script(gl, fs, gl_theme=gl_theme):
                continue
            # 评分：主题命中优先，再用 quote 与 gl 的重合
            q = str(fs.get("quote") or "")
            score = 1.0 + containment(
                text_ngrams(" ".join(str(gl.get(k) or "") for k in ("condition", "action"))),
                text_ngrams(q + " " + str(fs.get("blob") or "")),
            )
            if score > best_score:
                best, best_score = fs, score
        if not best:
            continue
        quote = str(best.get("quote") or "")
        norm_q = " ".join(quote.split())
        if norm_q in used_quotes and used_quotes[norm_q] != (gl_theme or ""):
            continue
        content = _light_polish_fixed_quote(quote)
        if len(content) > 200:
            content = content[:197].rstrip("，,、；; ") + "…"
        cr["content"] = content
        cr["fixed_script_source"] = {
            "node_id": str(best.get("node_id") or ""),
            "quote": quote,
            "clause_role": str(best.get("clause_role") or "customer_utterance"),
            "source_kind": str(best.get("source_kind") or ""),
        }
        used_quotes[norm_q] = gl_theme or ""
        patches.append(f"fixed_script_adopt:{cid}<-{best.get('node_id')}")
        cr_by_id[cid] = cr
    out = [cr_by_id.get(str(c.get("canned_response_id") or "").strip(), c) for c in canned if isinstance(c, dict)]
    logger.info(
        f"align_canned_with_fixed_scripts: scripts={len(scripts)} "
        f"adopted={sum(1 for p in patches if p.startswith('fixed_script_adopt:'))} patches={patches[:20]}"
    )
    return out, patches


def _load_prompt(name: str) -> str:
    path = Path(__file__).resolve().parents[1] / "prompts" / name
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _ensure_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _extract_json_obj(text: str) -> Dict[str, Any]:
    if not (text or "").strip():
        return {}
    try:
        obj = repair_json(text, return_objects=True)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {}


def count_active_canned_bindings(guidelines: List[dict], canned: List[dict]) -> int:
    cr_ids = {str(c.get("canned_response_id") or "").strip() for c in canned if isinstance(c, dict)}
    return sum(
        1
        for g in guidelines
        if isinstance(g, dict)
        and any(
            str(x).strip() in cr_ids
            for x in _ensure_list(g.get("bind_canned_response_ids"))
            if str(x).strip()
        )
    )


def sync_canned_guideline_bindings(
    guidelines: List[dict],
    canned: List[dict],
) -> Tuple[List[dict], List[dict], List[str]]:
    """双向同步 bind_canned_response_ids / bind_guideline_ids；调用方决定是否裁剪未绑定项。"""
    patches: List[str] = []
    gl_by_id = {
        str(g.get("guideline_id") or "").strip(): dict(g)
        for g in guidelines
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }
    cr_by_id = {
        str(c.get("canned_response_id") or "").strip(): dict(c)
        for c in canned
        if isinstance(c, dict) and str(c.get("canned_response_id") or "").strip()
    }

    cr_to_gl: Dict[str, str] = {}
    for gid, g in gl_by_id.items():
        crs = [
            str(x).strip()
            for x in _ensure_list(g.get("bind_canned_response_ids"))
            if str(x).strip() in cr_by_id
        ]
        if len(crs) > 1:
            crs = crs[:1]
            patches.append(f"trim_gl_multi_canned:{gid}")
        if crs:
            cr_to_gl[crs[0]] = gid

    for cid, c in cr_by_id.items():
        binds = [
            str(x).strip()
            for x in _ensure_list(c.get("bind_guideline_ids"))
            if str(x).strip() in gl_by_id
        ]
        if len(binds) > 1:
            binds = binds[:1]
            patches.append(f"trim_cr_multi_gl:{cid}")
        if binds and cid not in cr_to_gl:
            cr_to_gl[cid] = binds[0]
        elif binds and cr_to_gl.get(cid) and cr_to_gl[cid] != binds[0]:
            patches.append(f"resolve_cr_gl_conflict:{cid}")

    for gid, g in gl_by_id.items():
        matched = [cid for cid, g2 in cr_to_gl.items() if g2 == gid]
        g["bind_canned_response_ids"] = matched[:1]
        gl_by_id[gid] = g

    for cid, c in cr_by_id.items():
        gid = cr_to_gl.get(cid, "")
        c["bind_guideline_ids"] = [gid] if gid else []
        cr_by_id[cid] = c

    out_gl = [gl_by_id.get(str(g.get("guideline_id") or "").strip(), g) for g in guidelines if isinstance(g, dict)]
    out_cr = [cr_by_id.get(str(c.get("canned_response_id") or "").strip(), c) for c in canned if isinstance(c, dict)]
    return out_gl, out_cr, patches


def _apply_binding_rows(
    guidelines: List[dict],
    canned: List[dict],
    rows: List[dict],
    *,
    max_bindings: int = MAX_SELECTIVE_BINDINGS,
    refined_sop: dict | None = None,
) -> Tuple[List[dict], List[dict], List[str]]:
    patches: List[str] = []
    gl_by_id = {str(g.get("guideline_id") or "").strip(): dict(g) for g in guidelines if isinstance(g, dict)}
    cr_by_id = {str(c.get("canned_response_id") or "").strip(): dict(c) for c in canned if isinstance(c, dict)}
    used_gl: set[str] = set()
    used_cr: set[str] = set()
    scripts = _fixed_scripts_index(refined_sop or {}) if isinstance(refined_sop, dict) else []

    scored: List[tuple[float, dict]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        gid = str(row.get("guideline_id") or "").strip()
        cid = str(row.get("canned_response_id") or "").strip()
        if gid not in gl_by_id or cid not in cr_by_id:
            continue
        try:
            strength = float(row.get("strength", 0.0))
        except Exception:
            strength = 0.0
        if strength < MIN_BINDING_STRENGTH:
            continue
        # P1：可保真（能对齐到 SOP fixed_scripts）的绑定优先
        gl = gl_by_id.get(gid) or {}
        if scripts:
            gl_theme = _guideline_theme_key(gl, cid)
            if any(_guideline_matches_fixed_script(gl, fs, gl_theme=gl_theme) for fs in scripts):
                strength += 0.05
        scored.append((strength, row))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("guideline_id") or "")))

    for strength, row in scored:
        if len(used_gl) >= max_bindings:
            break
        gid = str(row.get("guideline_id") or "").strip()
        cid = str(row.get("canned_response_id") or "").strip()
        if gid in used_gl or cid in used_cr:
            continue
        g = gl_by_id[gid]
        existing = [str(x).strip() for x in _ensure_list(g.get("bind_canned_response_ids")) if str(x).strip()]
        if existing and existing[0] == cid:
            used_gl.add(gid)
            used_cr.add(cid)
            continue
        g["bind_canned_response_ids"] = [cid]
        gl_by_id[gid] = g
        used_gl.add(gid)
        used_cr.add(cid)
        patches.append(f"bind:{gid}->{cid}@{strength:.2f}")

    out_gl = [gl_by_id.get(str(g.get("guideline_id") or "").strip(), g) for g in guidelines if isinstance(g, dict)]
    out_cr = [cr_by_id.get(str(c.get("canned_response_id") or "").strip(), c) for c in canned if isinstance(c, dict)]
    out_gl, out_cr, sync_patches = sync_canned_guideline_bindings(out_gl, out_cr)
    patches.extend(sync_patches)
    return out_gl, out_cr, patches


async def infer_selective_canned_bindings_via_llm(
    *,
    llm_agent: Any,
    context: Dict[str, Any],
    guidelines: List[dict],
    canned: List[dict],
    business_desc: str = "",
    business_scenario: str = "",
    refined_sop: dict | None = None,
) -> Tuple[List[dict], List[dict], List[str]]:
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return guidelines, canned, ["canned_binding_llm_skipped"]
    if not guidelines or not canned:
        return guidelines, canned, ["canned_binding_empty_input"]

    system = _load_prompt("canned_guideline_binding_system.txt")
    user_tpl = _load_prompt("canned_guideline_binding_user.txt")
    if not system or not user_tpl:
        return guidelines, canned, ["canned_binding_prompt_missing"]

    from .business_context import scenario_block_markdown

    slim_gl = []
    for g in guidelines:
        if not isinstance(g, dict):
            continue
        slim_gl.append(
            {
                "guideline_id": str(g.get("guideline_id") or "").strip(),
                "condition": str(g.get("condition") or "")[:200],
                "action": str(g.get("action") or "")[:300],
                "tags": _ensure_list(g.get("tags"))[:6],
                "priority": g.get("priority"),
            }
        )
    slim_cr = []
    for c in canned:
        if not isinstance(c, dict):
            continue
        slim_cr.append(
            {
                "canned_response_id": str(c.get("canned_response_id") or "").strip(),
                "content": str(c.get("content") or "")[:400],
                "bind_guideline_ids": _ensure_list(c.get("bind_guideline_ids")),
            }
        )
    user = (
        user_tpl.replace("{business_desc}", str(business_desc or ""))
        .replace("{business_scenario_block}", scenario_block_markdown(business_scenario))
        .replace("{guidelines_json}", json.dumps(slim_gl, ensure_ascii=False, indent=2)[:8000])
        .replace("{canned_json}", json.dumps(slim_cr, ensure_ascii=False, indent=2)[:6000])
    )
    try:
        response = await llm_agent.call_llm(f"{system}\n\n{user}", context)
        obj = _extract_json_obj(str(response or ""))
    except Exception as e:
        logger.warning("canned_guideline_binding LLM failed: %s", e)
        return guidelines, canned, [f"canned_binding_llm_failed:{e}"]

    rows = [x for x in _ensure_list(obj.get("bindings")) if isinstance(x, dict)]
    notes = [str(x) for x in _ensure_list(obj.get("notes")) if str(x).strip()]
    out_gl, out_cr, patches = _apply_binding_rows(guidelines, canned, rows, refined_sop=refined_sop)
    if context.get("call_purpose") == "api3.step3.canned.bind_and_generate":
        gl_by_id = _guideline_by_id(out_gl)
        cr_by_id = _canned_by_id(out_cr)
        for row in rows:
            gid = str(row.get("guideline_id") or "").strip()
            cid = str(row.get("canned_response_id") or "").strip()
            proposed = str(row.get("content") or "").strip()
            canned_item = cr_by_id.get(cid)
            guideline = gl_by_id.get(gid)
            if not canned_item or not guideline or not proposed:
                continue
            if isinstance(canned_item.get("fixed_script_source"), dict):
                patches.append(f"fixed_script_skip_merged_content:{cid}")
                continue
            if _is_acceptable_llm_canned_content(proposed, guideline, cid):
                canned_item["content"] = proposed
                patches.append(f"llm_content:{cid}")
        out_cr = [
            cr_by_id.get(str(item.get("canned_response_id") or "").strip(), item)
            for item in out_cr
        ]
    logger.info(
        "canned_guideline_binding: guidelines=%d canned=%d bindings=%d",
        len(guidelines),
        len(canned),
        len([p for p in patches if p.startswith("bind:")]),
    )
    return out_gl, out_cr, patches + notes


async def apply_selective_canned_bindings(
    *,
    guidelines_payload: Dict[str, Any],
    canned_payload: Dict[str, Any],
    llm_agent: Any = None,
    context: Dict[str, Any] | None = None,
    business_desc: str = "",
    business_scenario: str = "",
    min_target: int = MIN_SELECTIVE_BINDINGS,
    max_target: int = MAX_SELECTIVE_BINDINGS,
    refined_sop: dict | None = None,
    merge_content_generation: bool = False,
    language_instruction: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """若现有绑定不足 min_target，则 LLM 挑选 4～6 条强绑定并双向同步。"""
    gp = dict(guidelines_payload or {})
    cp = dict(canned_payload or {})
    guidelines = [dict(x) for x in _ensure_list(gp.get("agent_guidelines")) if isinstance(x, dict)]
    canned = [dict(x) for x in _ensure_list(cp.get("agent_canned_responses")) if isinstance(x, dict)]
    if not guidelines or not canned:
        return gp, cp, {"skipped": "empty_guidelines_or_canned"}

    guidelines, canned, sync_patches = sync_canned_guideline_bindings(guidelines, canned)
    active = sum(
        1
        for g in guidelines
        if isinstance(g, dict) and _ensure_list(g.get("bind_canned_response_ids"))
    )

    meta: Dict[str, Any] = {
        "bindings_before": active,
        "min_target": min_target,
        "max_target": max_target,
        "sync_patches": sync_patches,
    }

    if active >= min_target:
        meta["mode"] = "existing_sufficient"
        guidelines, canned, prune_notes = prune_off_theme_canned_bindings(guidelines, canned)
        meta["prune_off_theme"] = prune_notes
        gp["agent_guidelines"] = guidelines
        cp["agent_canned_responses"] = canned
        meta["bindings_after"] = sum(
            1
            for g in guidelines
            if isinstance(g, dict) and _ensure_list(g.get("bind_canned_response_ids"))
        )
        return gp, cp, meta

    if llm_agent is None:
        meta["mode"] = "skipped_no_llm"
        guidelines, canned, prune_notes = prune_off_theme_canned_bindings(guidelines, canned)
        meta["prune_off_theme"] = prune_notes
        gp["agent_guidelines"] = guidelines
        cp["agent_canned_responses"] = canned
        meta["bindings_after"] = sum(
            1
            for g in guidelines
            if isinstance(g, dict) and _ensure_list(g.get("bind_canned_response_ids"))
        )
        return gp, cp, meta

    llm_guidelines = guidelines
    llm_canned = canned
    if merge_content_generation:
        llm_guidelines = [
            item for item in guidelines
            if not _ensure_list(item.get("bind_canned_response_ids"))
        ]
        llm_canned = [
            item for item in canned
            if not _ensure_list(item.get("bind_guideline_ids"))
        ]
    call_context = dict(context or {})
    if merge_content_generation:
        call_context["call_purpose"] = "api3.step3.canned.bind_and_generate"
        if language_instruction:
            call_context["language_instruction"] = language_instruction
    bound_gl, bound_cr, llm_patches = await infer_selective_canned_bindings_via_llm(
        llm_agent=llm_agent,
        context=call_context,
        guidelines=llm_guidelines,
        canned=llm_canned,
        business_desc=business_desc,
        business_scenario=business_scenario,
        refined_sop=refined_sop,
    )
    if merge_content_generation:
        # The binding helper returns patches only, so reuse the single response
        # via the bound candidate objects and preserve already-bound items.
        candidate_gl_ids = {str(item.get("guideline_id") or "") for item in llm_guidelines}
        candidate_cr_ids = {str(item.get("canned_response_id") or "") for item in llm_canned}
        guidelines = [
            next((x for x in bound_gl if x.get("guideline_id") == item.get("guideline_id")), item)
            if str(item.get("guideline_id") or "") in candidate_gl_ids else item
            for item in guidelines
        ]
        canned = [
            next((x for x in bound_cr if x.get("canned_response_id") == item.get("canned_response_id")), item)
            if str(item.get("canned_response_id") or "") in candidate_cr_ids else item
            for item in canned
        ]
    else:
        guidelines, canned = bound_gl, bound_cr
    guidelines, canned, prune_notes = prune_off_theme_canned_bindings(guidelines, canned)
    meta["mode"] = "llm_selective_merged" if merge_content_generation else "llm_selective"
    if merge_content_generation:
        meta["content_generation_complete"] = True
    meta["llm_patches"] = llm_patches
    meta["prune_off_theme"] = prune_notes
    meta["bindings_after"] = sum(
        1
        for g in guidelines
        if isinstance(g, dict) and _ensure_list(g.get("bind_canned_response_ids"))
    )
    gp["agent_guidelines"] = guidelines
    cp["agent_canned_responses"] = canned
    return gp, cp, meta


def prune_off_theme_canned_bindings(
    guidelines: List[dict],
    canned: List[dict],
) -> Tuple[List[dict], List[dict], List[str]]:
    """绑定后硬校验：content 与 guideline 主题不对齐则解绑（不凑数保留错绑）。"""
    gl_by_id = _guideline_by_id(guidelines)
    cr_list = [dict(c) for c in canned if isinstance(c, dict)]
    notes: List[str] = []
    for cr in cr_list:
        cid = str(cr.get("canned_response_id") or "").strip()
        if not cid:
            continue
        gid = _resolve_bound_guideline_id(gl_by_id, cr)
        if not gid:
            continue
        gl = gl_by_id.get(gid) or {}
        content = str(cr.get("content") or "").strip()
        if isinstance(cr.get("fixed_script_source"), dict):
            continue
        if content and _canned_matches_guideline(content, gl, cid):
            continue
        # 解绑双向
        binds = [str(x).strip() for x in _ensure_list(cr.get("bind_guideline_ids")) if str(x).strip()]
        cr["bind_guideline_ids"] = [x for x in binds if x != gid]
        g_binds = [str(x).strip() for x in _ensure_list(gl.get("bind_canned_response_ids")) if str(x).strip()]
        gl["bind_canned_response_ids"] = [x for x in g_binds if x != cid]
        gl_by_id[gid] = gl
        theme = _guideline_theme_key(gl, cid)
        notes.append(f"unbind_off_theme:{cid}->{gid}(theme={theme})")
    # 保持原 guidelines 顺序
    ordered_gl: List[dict] = []
    seen: set[str] = set()
    for g in guidelines:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id") or "").strip()
        if gid and gid in gl_by_id and gid not in seen:
            ordered_gl.append(gl_by_id[gid])
            seen.add(gid)
    for gid, g in gl_by_id.items():
        if gid not in seen:
            ordered_gl.append(g)
    return ordered_gl, cr_list, notes


def _guideline_by_id(guidelines: List[dict]) -> Dict[str, dict]:
    return {
        str(g.get("guideline_id") or "").strip(): dict(g)
        for g in guidelines
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }


def _canned_by_id(canned: List[dict]) -> Dict[str, dict]:
    return {
        str(c.get("canned_response_id") or "").strip(): dict(c)
        for c in canned
        if isinstance(c, dict) and str(c.get("canned_response_id") or "").strip()
    }


def _resolve_bound_guideline_id(gl_by_id: Dict[str, dict], canned_item: dict) -> str:
    binds = [
        str(x).strip()
        for x in _ensure_list(canned_item.get("bind_guideline_ids"))
        if str(x).strip() in gl_by_id
    ]
    if binds:
        return binds[0]
    cid = str(canned_item.get("canned_response_id") or "").strip()
    for gid, g in gl_by_id.items():
        if cid in [str(x).strip() for x in _ensure_list(g.get("bind_canned_response_ids"))]:
            return gid
    return ""


def collect_bound_canned_pairs(guidelines: List[dict], canned: List[dict]) -> List[dict]:
    """收集已绑定的 guideline↔canned 对，供 LLM 撰写话术。"""
    gl_by_id = _guideline_by_id(guidelines)
    pairs: List[dict] = []
    for cr in canned or []:
        if not isinstance(cr, dict):
            continue
        cid = str(cr.get("canned_response_id") or "").strip()
        if not cid:
            continue
        gid = _resolve_bound_guideline_id(gl_by_id, cr)
        if not gid:
            continue
        g = gl_by_id[gid]
        pairs.append(
            {
                "canned_response_id": cid,
                "guideline_id": gid,
                "condition": str(g.get("condition") or "")[:240],
                "action": str(g.get("action") or "")[:320],
                "description": str(g.get("description") or "")[:400],
                "current_content": str(cr.get("content") or "")[:200],
            }
        )
    return pairs


def _is_acceptable_llm_canned_content(content: str, guideline: dict, canned_response_id: str = "") -> bool:
    from ..steps.step_extract_canned_obs import (
        _looks_like_action_echo,
        _looks_like_customer_facing_script,
        _looks_like_internal_strategy_text,
    )

    text = str(content or "").strip()
    action = str((guideline or {}).get("action") or "").strip()
    if len(text) < 12 or len(text) > 500:
        return False
    if not _looks_like_customer_facing_script(text):
        return False
    if _looks_like_internal_strategy_text(text):
        return False
    if _looks_like_action_echo(text, action):
        return False
    if text.startswith("当前触发条件："):
        return False
    # P0-B：对齐验收——仅“像话术”不够，必须贴合本 guideline 主题；
    # 泛开场模板不得绑定到非 greet 类 guideline。
    if not _canned_matches_guideline(text, guideline, canned_response_id):
        return False
    return True


def _enforce_unique_content_per_theme(
    guidelines: List[dict],
    canned: List[dict],
) -> Tuple[List[dict], List[str]]:
    """P0-B：同一 content 不得服务不同 guideline（含同为 generic 主题）；冲突者按本 guideline 重写。"""
    from ..steps.step_extract_canned_obs import _normalize_canned_content

    gl_by_id = _guideline_by_id(guidelines)
    cr_by_id = _canned_by_id(canned)
    patches: List[str] = []
    seen: Dict[str, str] = {}  # normalized content -> guideline_id
    dropped: set[str] = set()
    for cid, cr in cr_by_id.items():
        gid = _resolve_bound_guideline_id(gl_by_id, cr)
        if not gid:
            continue
        gl = gl_by_id.get(gid) or {}
        theme = _guideline_theme_key(gl, cid)
        text = " ".join(str(cr.get("content") or "").split()).strip()
        if not text:
            continue
        prev_gid = seen.get(text)
        if prev_gid and prev_gid != gid:
            if isinstance(cr.get("fixed_script_source"), dict):
                continue
            cr["content"] = _normalize_canned_content(gl, "", cid)
            patches.append(
                f"dedupe_cross_guideline_content:{cid}:{prev_gid}->{gid}(theme={theme or 'generic'})"
            )
            cr_by_id[cid] = cr
            # 重写后的文案进入 seen，避免连环撞车
            new_text = " ".join(str(cr.get("content") or "").split()).strip()
            if new_text and new_text in seen and seen[new_text] != gid:
                dropped.add(cid)
                patches.append(f"drop_unresolved_cross_theme_duplicate:{cid}:{prev_gid}->{gid}")
            elif new_text:
                seen[new_text] = gid
        else:
            seen.setdefault(text, gid)
    out = [
        cr_by_id.get(str(c.get("canned_response_id") or "").strip(), c)
        for c in canned if isinstance(c, dict)
        and str(c.get("canned_response_id") or "").strip() not in dropped
    ]
    return out, patches


_CANNED_NUM_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*个?\s*(工作日|分钟|小时|秒|个月|周|天|元|块)")
_CANNED_DATE_RE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?|\d{4}[-/]\d{1,2}[-/]\d{1,2}")


def _content_has_ungrounded_params(content: str, grounded_text: str) -> bool:
    corpus = str(grounded_text or "")
    if not corpus.strip():
        return False
    text = str(content or "")
    corpus_nums = set(_CANNED_NUM_UNIT_RE.findall(corpus))
    if any((n, u) not in corpus_nums for n, u in _CANNED_NUM_UNIT_RE.findall(text)):
        return True
    corpus_dates = {m.group(0) for m in _CANNED_DATE_RE.finditer(corpus)}
    if any(m.group(0) not in corpus_dates for m in _CANNED_DATE_RE.finditer(text)):
        return True
    return False


def _unbind_canned_guideline_pair(
    gl_by_id: Dict[str, dict],
    cr: dict,
    gid: str,
) -> None:
    cid = str(cr.get("canned_response_id") or "").strip()
    binds = [str(x).strip() for x in _ensure_list(cr.get("bind_guideline_ids")) if str(x).strip()]
    cr["bind_guideline_ids"] = [x for x in binds if x != gid]
    gl = gl_by_id.get(gid)
    if isinstance(gl, dict):
        g_binds = [str(x).strip() for x in _ensure_list(gl.get("bind_canned_response_ids")) if str(x).strip()]
        gl["bind_canned_response_ids"] = [x for x in g_binds if x != cid]
        gl_by_id[gid] = gl


def sanitize_bound_canned_alignment(
    guidelines: List[dict],
    canned: List[dict],
    *,
    grounded_text: str = "",
) -> Tuple[List[dict], List[dict], List[str]]:
    """落盘前最终消毒：主题对齐 / 跨 guideline 同文去重 / 参数接地；失败则重写或解绑。

    就地更新 guideline 绑定字段；返回 (guidelines, canned, notes)。
    """
    from ..steps.step_extract_canned_obs import _normalize_canned_content

    # 保持原 dict 引用，解绑才能写回 caller 的 guidelines
    gl_by_id: Dict[str, dict] = {}
    for g in guidelines or []:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id") or "").strip()
        if gid:
            gl_by_id[gid] = g
    cr_list = [c for c in canned if isinstance(c, dict)]
    notes: List[str] = []

    # 1) 同文去重（不同 guideline 不得复用同一句）
    cr_list, dedupe_notes = _enforce_unique_content_per_theme(list(gl_by_id.values()), cr_list)
    notes.extend(dedupe_notes)

    # 2) 主题对齐 + 参数接地
    for cr in cr_list:
        cid = str(cr.get("canned_response_id") or "").strip()
        if not cid:
            continue
        gid = _resolve_bound_guideline_id(gl_by_id, cr)
        if not gid:
            continue
        gl = gl_by_id.get(gid) or {}
        content = str(cr.get("content") or "").strip()
        fixed_src = cr.get("fixed_script_source")
        if guideline_requires_fixed_script_source(gl) and not isinstance(fixed_src, dict):
            source_issue = fixed_script_source_issue(fixed_src)
            _unbind_canned_guideline_pair(gl_by_id, cr, gid)
            notes.append(f"unbind_untrusted_fixed_script:{cid}->{gid}:{source_issue}")
            continue
        if isinstance(fixed_src, dict):
            source_issue = fixed_script_source_issue(fixed_src)
            if source_issue:
                _unbind_canned_guideline_pair(gl_by_id, cr, gid)
                notes.append(f"unbind_untrusted_fixed_script:{cid}->{gid}:{source_issue}")
                continue
            quote = str(fixed_src.get("quote") or "").strip()
            if quote and _fixed_script_overlap(content, quote) < FIXED_SCRIPT_MIN_OVERLAP:
                cr["content"] = _light_polish_fixed_quote(quote)
                notes.append(f"fixed_script_refidelity:{cid}")
                content = str(cr.get("content") or "").strip()
            if content and _content_has_ungrounded_params(content, grounded_text):
                notes.append(f"fixed_script_ungrounded_param_review:{cid}")
            continue
        need_fix = False
        if content and not _canned_matches_guideline(content, gl, cid):
            need_fix = True
            notes.append(f"realign_off_theme:{cid}->{gid}")
        if content and _content_has_ungrounded_params(content, grounded_text):
            need_fix = True
            notes.append(f"realign_ungrounded_param:{cid}")
        if not need_fix:
            continue
        if isinstance(cr.get("fixed_script_source"), dict) and not _canned_matches_guideline(
            content, gl, cid
        ):
            _unbind_canned_guideline_pair(gl_by_id, cr, gid)
            notes.append(f"unbind_fixed_script_off_theme:{cid}->{gid}")
            continue
        rewritten = _normalize_canned_content(gl, "", cid)
        if (
            rewritten
            and _canned_matches_guideline(rewritten, gl, cid)
            and not _content_has_ungrounded_params(rewritten, grounded_text)
        ):
            cr["content"] = rewritten
            cr.pop("fixed_script_source", None)
            notes.append(f"rewrite_aligned:{cid}->{gid}")
            continue
        _unbind_canned_guideline_pair(gl_by_id, cr, gid)
        notes.append(f"unbind_unaligned:{cid}->{gid}")

    # 3) 再次同文去重
    cr_list, dedupe2 = _enforce_unique_content_per_theme(list(gl_by_id.values()), cr_list)
    notes.extend(dedupe2)
    # 4) 丢掉已解绑条目，避免 Step8 仍对孤儿 canned 报 canned-param/align
    from ..steps.step_extract_canned_obs import prune_unbound_canned_responses

    before = len(cr_list)
    cr_list = prune_unbound_canned_responses(list(gl_by_id.values()), cr_list)
    if len(cr_list) < before:
        notes.append(f"prune_unbound:{before - len(cr_list)}")
    return list(guidelines or []), cr_list, notes


def _enforce_fixed_script_fidelity(
    guidelines: List[dict],
    canned: List[dict],
) -> Tuple[List[dict], List[str]]:
    """P0-B：命中 fixed_script 的对，content 与 quote 重合过低则回退为 quote 微调版。"""
    cr_by_id = _canned_by_id(canned)
    patches: List[str] = []
    for cid, cr in cr_by_id.items():
        src = cr.get("fixed_script_source")
        if not isinstance(src, dict):
            continue
        quote = str(src.get("quote") or "").strip()
        if not quote:
            continue
        content = str(cr.get("content") or "").strip()
        if _fixed_script_overlap(content, quote) >= FIXED_SCRIPT_MIN_OVERLAP:
            continue
        cr["content"] = _light_polish_fixed_quote(quote)
        patches.append(f"fixed_script_refidelity:{cid}")
        cr_by_id[cid] = cr
    out = [cr_by_id.get(str(c.get("canned_response_id") or "").strip(), c) for c in canned if isinstance(c, dict)]
    return out, patches



def apply_llm_canned_content_rows(
    guidelines: List[dict],
    canned: List[dict],
    rows: List[dict],
    *,
    use_rule_fallback: bool = True,
) -> Tuple[List[dict], List[str]]:
    """将 LLM 输出的 contents 写入 canned；无效项回退规则改写（仅作兜底）。"""
    from ..steps.step_extract_canned_obs import _normalize_canned_content

    gl_by_id = _guideline_by_id(guidelines)
    cr_by_id = _canned_by_id(canned)
    patches: List[str] = []

    for row in rows or []:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("canned_response_id") or "").strip()
        if not cid or cid not in cr_by_id:
            continue
        gid = _resolve_bound_guideline_id(gl_by_id, cr_by_id[cid])
        gl = gl_by_id.get(gid) or {}
        proposed = str(row.get("content") or "").strip()
        has_fixed_src = isinstance(cr_by_id[cid].get("fixed_script_source"), dict)
        if has_fixed_src:
            # 命中 SOP 固定话术：禁止 LLM 自由改写；仅做重合度校验
            quote = str(cr_by_id[cid]["fixed_script_source"].get("quote") or "")
            if proposed and _fixed_script_overlap(proposed, quote) >= FIXED_SCRIPT_MIN_OVERLAP:
                cr_by_id[cid]["content"] = proposed
                patches.append(f"llm_content_fidel:{cid}")
            else:
                cr_by_id[cid]["content"] = _light_polish_fixed_quote(quote)
                patches.append(f"fixed_script_keep:{cid}")
            continue
        if _is_acceptable_llm_canned_content(proposed, gl, cid):
            cr_by_id[cid]["content"] = proposed
            patches.append(f"llm_content:{cid}")
            continue
        if use_rule_fallback and gl:
            cr_by_id[cid]["content"] = _normalize_canned_content(
                gl,
                str(cr_by_id[cid].get("content") or gl.get("action") or ""),
                cid,
            )
            patches.append(f"fallback_rule:{cid}")

    if use_rule_fallback:
        for cid, cr in cr_by_id.items():
            gid = _resolve_bound_guideline_id(gl_by_id, cr)
            if not gid:
                continue
            if isinstance(cr.get("fixed_script_source"), dict):
                continue
            gl = gl_by_id.get(gid) or {}
            current = str(cr.get("content") or "").strip()
            if _is_acceptable_llm_canned_content(current, gl, cid):
                continue
            cr["content"] = _normalize_canned_content(gl, current or str(gl.get("action") or ""), cid)
            if f"fallback_rule:{cid}" not in patches:
                patches.append(f"fallback_rule:{cid}")

    out_cr = [cr_by_id.get(str(c.get("canned_response_id") or "").strip(), c) for c in canned if isinstance(c, dict)]
    out_cr, fidelity_patches = _enforce_fixed_script_fidelity(guidelines, out_cr)
    patches.extend(fidelity_patches)
    out_cr, dedupe_patches = _enforce_unique_content_per_theme(guidelines, out_cr)
    patches.extend(dedupe_patches)
    return out_cr, patches


def _canned_rows_predominantly_wrong_language(rows: List[dict], primary_language: str) -> bool:
    from .language_utils import items_predominantly_wrong_language

    return items_predominantly_wrong_language(
        rows,
        primary_language,
        field_keys=("content",),
    )


def _pair_has_fixed_script(canned: List[dict], canned_response_id: Any) -> bool:
    cid = str(canned_response_id or "").strip()
    if not cid:
        return False
    for c in canned or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("canned_response_id") or "").strip() == cid:
            return isinstance(c.get("fixed_script_source"), dict)
    return False


async def generate_bound_canned_contents_via_llm(
    *,
    llm_agent: Any,
    context: Dict[str, Any],
    guidelines: List[dict],
    canned: List[dict],
    business_desc: str = "",
    business_scenario: str = "",
    language_instruction: str = "",
    refined_sop: dict | None = None,
) -> Tuple[List[dict], Dict[str, Any]]:
    """绑定后由 LLM 撰写 canned 话术；失败或质量不达标时回退规则改写。"""
    meta: Dict[str, Any] = {"mode": "skipped"}

    # P0-A：绑定与 fixed_scripts 语义一致时，优先采用 SOP 话术原文/微调，
    # 并从 LLM 撰写集合中剔除（禁自由改写）。
    fixed_adopted = 0
    if isinstance(refined_sop, dict):
        canned, adopt_patches = align_canned_with_fixed_scripts(guidelines, canned, refined_sop)
        fixed_adopted = sum(1 for p in adopt_patches if p.startswith("fixed_script_adopt:"))
        if adopt_patches:
            meta["fixed_script_patches"] = adopt_patches
            logger.info("canned fixed_script adoption: %s", adopt_patches[:20])
    meta["fixed_script_adopted"] = fixed_adopted

    def _grounded() -> str:
        return "\n".join(
            [
                str(business_desc or ""),
                str(business_scenario or ""),
                json.dumps(refined_sop or {}, ensure_ascii=False)[:8000],
            ]
        )

    def _finalize(gls: List[dict], crs: List[dict], patches: List[str], mode: str, **extra: Any) -> Tuple[List[dict], Dict[str, Any]]:
        gls2, crs2, sanitize_notes = sanitize_bound_canned_alignment(
            gls, crs, grounded_text=_grounded()
        )
        patches = list(patches or []) + sanitize_notes
        return crs2, {
            **meta,
            "mode": mode,
            "patches": patches,
            "sanitize_notes": sanitize_notes,
            **extra,
        }

    pairs_all = collect_bound_canned_pairs(guidelines, canned)
    pairs = [p for p in pairs_all if not _pair_has_fixed_script(canned, p.get("canned_response_id"))]
    meta["fixed_script_skipped_llm"] = len(pairs_all) - len(pairs)
    if not pairs:
        if pairs_all:
            out, patches = apply_llm_canned_content_rows(guidelines, canned, [], use_rule_fallback=True)
            return _finalize(guidelines, out, patches, "fixed_script_only")
        out, meta2 = _finalize(guidelines, canned, [], "no_bound_pairs")
        return out, {**meta2, "reason": "no_bound_pairs"}

    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        out, patches = apply_llm_canned_content_rows(guidelines, canned, [], use_rule_fallback=True)
        return _finalize(guidelines, out, patches, "rule_fallback_only")

    system = _load_prompt("canned_content_generation_system.txt")
    user_tpl = _load_prompt("canned_content_generation_user.txt")
    if not system or not user_tpl:
        out, patches = apply_llm_canned_content_rows(guidelines, canned, [], use_rule_fallback=True)
        return _finalize(guidelines, out, patches, "rule_fallback_prompt_missing")

    from .business_context import scenario_block_markdown

    primary_language = str((context or {}).get("primary_language") or "zh-CN").strip() or "zh-CN"

    def _build_user(extra_hint: str = "") -> str:
        lang_block = str(language_instruction or primary_language)
        if extra_hint:
            lang_block = f"{lang_block}\n{extra_hint}"
        return (
            user_tpl.replace("{language_instruction}", lang_block)
            .replace("{business_desc}", str(business_desc or ""))
            .replace("{business_scenario_block}", scenario_block_markdown(business_scenario))
            .replace("{bindings_json}", json.dumps(pairs, ensure_ascii=False, indent=2)[:12000])
        )

    async def _call_and_parse(extra_hint: str = "") -> tuple[List[dict], List[str]]:
        response = await llm_agent.call_llm(f"{system}\n\n{_build_user(extra_hint)}", context)
        obj = _extract_json_obj(str(response or ""))
        rows_local = [x for x in _ensure_list(obj.get("contents")) if isinstance(x, dict)]
        notes_local = [str(x) for x in _ensure_list(obj.get("notes")) if str(x).strip()]
        return rows_local, notes_local

    try:
        rows, notes = await _call_and_parse()
        if rows and _canned_rows_predominantly_wrong_language(rows, primary_language):
            logger.warning(
                "canned_content_generation language mismatch (%s), retrying once",
                primary_language,
            )
            retry_rows, retry_notes = await _call_and_parse(
                f"上次话术语言不符合 {primary_language}；请全部改用 {primary_language} 重写，禁止韩语/日语。"
            )
            if retry_rows and not _canned_rows_predominantly_wrong_language(retry_rows, primary_language):
                rows, notes = retry_rows, retry_notes
                meta["language_retry"] = True
    except Exception as e:
        logger.warning("canned_content_generation LLM failed: %s", e)
        out, patches = apply_llm_canned_content_rows(guidelines, canned, [], use_rule_fallback=True)
        out, meta_err = _finalize(guidelines, out, patches, "rule_fallback_llm_error", error=str(e))
        return out, meta_err
    out, patches = apply_llm_canned_content_rows(guidelines, canned, rows, use_rule_fallback=True)
    out, meta_ok = _finalize(
        guidelines,
        out,
        patches,
        "llm_with_rule_fallback",
        bound_pairs=len(pairs),
        llm_written=sum(1 for p in patches if p.startswith("llm_content:")),
        notes=notes,
    )
    logger.info(
        f"canned_content_generation: bound_pairs={len(pairs)} "
        f"llm_written={meta_ok.get('llm_written')} "
        f"sanitize={len(meta_ok.get('sanitize_notes') or [])} "
        f"patches={(meta_ok.get('patches') or [])[:24]}"
    )
    for _c in out:
        if isinstance(_c, dict):
            logger.info(
                f"  canned_out {str(_c.get('canned_response_id') or '')} "
                f"fixed={bool(isinstance(_c.get('fixed_script_source'), dict))} "
                f"content={str(_c.get('content') or '')[:48]}"
            )
    return out, meta_ok
