#!/usr/bin/env python3
"""有格式层级确定性构图 + 连通性校验（不调 LLM / 不调服务）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.utils.business_text_utils import materialize_transitions_from_branch_conditions
from mining_agents.utils.main_sop_hierarchy_graph import (
    is_hierarchical_main_sop,
    lock_hierarchy_transitions_onto_states,
    validate_main_journey_connectivity,
)
from mining_agents.utils.main_sop_reachability_repair import repair_unreachable_states
from mining_agents.utils.parlant_resume_seed import build_main_sop_backbone_from_markdown


def main() -> None:
    car = ROOT / "output/binfeng/car_api3_v30b.json"
    flat = ROOT / "output/binfeng/car_api3_v30.json"
    obj = json.loads(car.read_text(encoding="utf-8"))
    md = obj.get("sopMarkdown") or ""
    bb = build_main_sop_backbone_from_markdown(md)
    nodes = bb.get("main_sop_nodes") or []
    assert is_hierarchical_main_sop(nodes), "car v30b should be hierarchical"
    refined = materialize_transitions_from_branch_conditions(
        {"main_sop_nodes": nodes, "sop_semantic_map": {}}
    )
    nodes2 = refined.get("main_sop_nodes") or []
    assert "hierarchy_deterministic_graph:applied" in (refined.get("assembly_notes") or [])

    # simulate sop_states
    states = []
    for n in nodes2:
        states.append(
            {
                "state_id": n.get("node_id"),
                "state_name": n.get("node_name"),
                "instruction": n.get("instruction") or n.get("node_key_info"),
                "transitions": n.get("transitions") or [],
            }
        )
    conn = validate_main_journey_connectivity(states)
    print("car hierarchical connectivity", conn)
    assert conn["reachable_ratio"] >= 0.99, conn
    assert conn["passed"], conn

    # facts preserved
    blob = json.dumps(states, ensure_ascii=False)
    for tok in ("2000", "5000", "3.6", "全新知音", "商务车", "#车型#"):
        assert tok in blob, tok

    # no universal sink to 未完成地址
    from collections import Counter

    indeg = Counter()
    for s in states:
        for t in s.get("transitions") or []:
            indeg[str(t.get("target_state_id") or "")] += 1
    sink_024 = indeg.get("node_024", 0)
    assert sink_024 < 8, f"node_024 still universal sink indeg={sink_024}"

    # reachability repair uses target_state_id
    broken = json.loads(json.dumps(states, ensure_ascii=False))
    # detach node_018 artificially
    for s in broken:
        s["transitions"] = [
            t
            for t in (s.get("transitions") or [])
            if str(t.get("target_state_id") or "") != "node_018"
        ]
    repaired, notes = repair_unreachable_states(broken)
    repair_edges = [
        t
        for st in repaired
        for t in (st.get("transitions") or [])
        if isinstance(t, dict) and t.get("source") == "reachability_repair"
    ]
    if notes:
        assert repair_edges, notes
        assert all(t.get("target_state_id") for t in repair_edges)

    # flat LLM skeleton should NOT be hierarchical
    flat_obj = json.loads(flat.read_text(encoding="utf-8"))
    flat_bb = build_main_sop_backbone_from_markdown(flat_obj.get("sopMarkdown") or "")
    flat_nodes = flat_bb.get("main_sop_nodes") or []
    assert not is_hierarchical_main_sop(flat_nodes), "flat llm skeleton must not use hierarchy graph"

    # lock: 模拟 rewriter 把中间态挂到 node_024，加锁后应恢复
    broken_path = ROOT / "output/binfeng/car_api3_v31_hier_journey_only.json"
    if broken_path.is_file():
        broken_obj = json.loads(broken_path.read_text(encoding="utf-8"))
        broken_states = (broken_obj.get("journeys") or {}).get("sop_states") or []
        locked_states, meta = lock_hierarchy_transitions_onto_states(
            json.loads(json.dumps(broken_states, ensure_ascii=False)),
            backbone_nodes=nodes2,
        )
        assert meta.get("applied"), meta
        assert meta.get("changed", 0) >= 5, meta
        conn2 = validate_main_journey_connectivity(locked_states)
        assert conn2["reachable_ratio"] >= 0.99, conn2
        by = {s["state_id"]: s for s in locked_states}
        t10 = {t.get("target_state_id") for t in (by["node_010"].get("transitions") or [])}
        assert "node_018" in t10 and "node_024" not in t10, t10
        t14 = {t.get("target_state_id") for t in (by["node_014"].get("transitions") or [])}
        assert "node_018" in t14, t14
        t23 = by["node_023"].get("transitions") or []
        assert not t23, t23
        print("hierarchy_lock repaired v31_hier sinks: OK", meta)

    _verify_hierarchy_semantics_enrich(refined, md)
    print("verify_hierarchy_journey_graph: OK")


def _edge_pairs(nodes: list) -> set:
    pairs = set()
    for n in nodes:
        sid = str(n.get("node_id") or "")
        for t in n.get("transitions") or []:
            if isinstance(t, dict):
                tgt = str(t.get("target_state_id") or "")
                if sid and tgt:
                    pairs.add((sid, tgt))
    return pairs


def _verify_hierarchy_semantics_enrich(refined: dict, sop_md: str) -> None:
    """mock LLM JSON → 写回不改 target；非法 target 被拒绝。"""
    from mining_agents.utils.hierarchy_semantics_enrich import (
        apply_hierarchy_enrichment,
        validate_enrich_payload,
    )
    from mining_agents.utils.main_sop_hierarchy_graph import (
        apply_deterministic_hierarchy_transitions,
    )

    nodes = [n for n in (refined.get("main_sop_nodes") or []) if isinstance(n, dict)]
    before_pairs = _edge_pairs(nodes)
    assert before_pairs, "expected hierarchy edges"

    # pick a real edge for condition enrich
    sample_sid, sample_tgt = next(iter(sorted(before_pairs)))
    # prefer node_010→node_018 if present (岚图关键边)
    if ("node_010", "node_018") in before_pairs:
        sample_sid, sample_tgt = "node_010", "node_018"

    good_payload = {
        "journey_triggers": [
            {
                "content": "客户咨询购车或预约试驾时触发主流程",
                "evidence": "SOP开场",
            }
        ],
        "nodes": [
            {
                "node_id": sample_sid,
                "instruction": "询问客户当前是否方便沟通购车意向",
                "speak_scripts": [
                    "您好，请问您方便了解一下岚图全新知音吗？",
                    "现在购车最高可享2000元优惠",
                ],
                "node_key_info": "保留：全新知音、2000、#车型#",
                "edge_conditions": [
                    {
                        "target_state_id": sample_tgt,
                        "condition": "客户表示没时间或不方便继续沟通",
                        "human_examples": ["我现在没空", "改天再说"],
                    }
                ],
            }
        ],
    }
    # attach fact tokens so fact_coverage soft check is happy
    for tok in ("2000", "5000", "3.6", "#车型#"):
        if tok in sop_md and tok not in json.dumps(good_payload, ensure_ascii=False):
            good_payload["nodes"][0]["node_key_info"] += f"；{tok}"

    ok, issues = validate_enrich_payload(good_payload, nodes=nodes, sop_text=sop_md)
    assert ok, issues

    enriched = apply_hierarchy_enrichment(dict(refined), good_payload)
    after_pairs = _edge_pairs(enriched.get("main_sop_nodes") or [])
    assert after_pairs == before_pairs, (before_pairs - after_pairs, after_pairs - before_pairs)

    by = {n["node_id"]: n for n in enriched["main_sop_nodes"]}
    conds = {
        str(t.get("target_state_id")): str(t.get("condition") or "")
        for t in (by[sample_sid].get("transitions") or [])
        if isinstance(t, dict)
    }
    assert "没时间" in conds.get(sample_tgt, "") or "不方便" in conds.get(sample_tgt, ""), conds
    assert "询问" in str(by[sample_sid].get("instruction") or "")
    assert "全新知音" in str(by[sample_sid].get("node_key_info") or "") or "2000" in str(
        by[sample_sid].get("node_key_info") or ""
    )
    triggers = (enriched.get("semantic_routing_map") or {}).get("journey_triggers") or []
    assert triggers, "journey_triggers should be written"

    # 再锁拓扑：condition 应保留，target 不变
    relocked = apply_deterministic_hierarchy_transitions(enriched)
    assert _edge_pairs(relocked.get("main_sop_nodes") or []) == before_pairs
    by2 = {n["node_id"]: n for n in relocked["main_sop_nodes"]}
    conds2 = {
        str(t.get("target_state_id")): str(t.get("condition") or "")
        for t in (by2[sample_sid].get("transitions") or [])
        if isinstance(t, dict)
    }
    assert conds2.get(sample_tgt) == conds.get(sample_tgt), (conds.get(sample_tgt), conds2.get(sample_tgt))

    # 非法 target → 硬失败，不写回
    bad = json.loads(json.dumps(good_payload, ensure_ascii=False))
    bad["nodes"][0]["edge_conditions"] = [
        {"target_state_id": "node_999", "condition": "客户说没时间"}
    ]
    ok_bad, issues_bad = validate_enrich_payload(bad, nodes=nodes, sop_text=sop_md)
    assert not ok_bad
    assert any(x.startswith("illegal_target") for x in issues_bad), issues_bad

    # 事实保真：LLM 省略数字/产品名时不得覆盖原文 node_key_info
    fact_node = next(
        (n for n in nodes if "2000" in str(n.get("node_key_info") or "") or "全新知音" in str(n.get("node_key_info") or "")),
        None,
    )
    if fact_node:
        fid = str(fact_node["node_id"])
        base = dict(refined)
        base_nodes = [dict(n) for n in nodes]
        for n in base_nodes:
            if n.get("node_id") == fid:
                n["node_key_info"] = str(fact_node.get("node_key_info") or "")
        base["main_sop_nodes"] = base_nodes
        thin = {
            "journey_triggers": good_payload["journey_triggers"],
            "nodes": [
                {
                    "node_id": fid,
                    "instruction": "向客户介绍当前活动",
                    "speak_scripts": ["您好，方便了解一下吗？"],
                    "node_key_info": "活动要点",  # 故意省略事实
                    "edge_conditions": [],
                }
            ],
        }
        preserved = apply_hierarchy_enrichment(base, thin)
        pblob = str(
            next(n for n in preserved["main_sop_nodes"] if n.get("node_id") == fid).get("node_key_info") or ""
        )
        assert "2000" in pblob or "全新知音" in pblob or "#车型#" in pblob, pblob
        print("hierarchy_semantics_enrich fact-preserve OK:", fid)

    print(
        "hierarchy_semantics_enrich mock OK:",
        f"{sample_sid}->{sample_tgt}",
        f"triggers={len(triggers)}",
    )


if __name__ == "__main__":
    main()
