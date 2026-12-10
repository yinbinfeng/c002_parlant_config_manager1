#!/usr/bin/env python3
"""步骤管理器 - 负责步骤调度与状态管理"""

import asyncio
import re
from pathlib import Path
from typing import Dict, Any, Optional, Callable, Awaitable
from datetime import datetime
import yaml
import traceback

from ..utils.logger import logger
from ..utils.file_utils import write_json, read_json, write_markdown, ensure_dir
from ..utils.performance_tracker import get_performance_tracker
from ..utils.pipeline_steps import (
    is_step_enabled,
    write_step4_skipped_outputs,
    write_step5_skipped_outputs,
    write_step6_skipped_outputs,
)
from ..utils.parlant_element_policy import generate_user_profiles_in_package_enabled
from ..utils.api3_journey_delta import journey_graph_hash
from ..pipeline.rework_planner import (
    build_deterministic_step3_journey_delta,
    build_step3_repair_request,
)


def _claim_rework_budget(
    context: Dict[str, Any],
    *,
    step_num: int,
    max_step_rounds: int,
    defect_fingerprint: tuple[str, ...] = (),
) -> Dict[str, Any]:
    """Reserve one repair attempt only when the blocking set strictly improves."""

    rework_counts = context.setdefault("rework_counts", {})
    key = f"step{step_num}"
    completed_attempts = int(rework_counts.get(key, 0) or 0)
    step_round = completed_attempts + 1

    raw_pipeline_limit = context.get("max_pipeline_rework_rounds")
    pipeline_limit = (
        max(0, int(raw_pipeline_limit))
        if raw_pipeline_limit is not None
        else None
    )
    pipeline_round = int(context.get("pipeline_rework_rounds", 0) or 0)
    accepted = step_round <= max_step_rounds
    exhausted_by = ""
    defect_history = context.setdefault("rework_defect_history", {})
    previous_fingerprint = tuple(defect_history.get(key) or ())
    current_defects = set(defect_fingerprint)
    previous_defects = set(previous_fingerprint)
    # A same-size replacement is not progress: it closes one problem while
    # creating another. Only a strict subset can justify another model repair.
    defect_progress = not previous_defects or current_defects < previous_defects
    if defect_fingerprint and previous_defects and not defect_progress:
        accepted = False
        exhausted_by = "no_progress"
        ineffective = context.setdefault("ineffective_rework_attempts", {})
        ineffective[key] = int(ineffective.get(key, 0) or 0) + 1
    elif not accepted:
        exhausted_by = "step"
    elif pipeline_limit is not None and pipeline_round >= pipeline_limit:
        accepted = False
        exhausted_by = "pipeline"

    # This evaluates the attempt that just finished, independently of whether
    # another attempt can be scheduled under the remaining budget.
    if previous_defects and defect_progress:
        effective = context.setdefault("effective_rework_rounds", {})
        effective[key] = int(effective.get(key, 0) or 0) + 1
        if defect_fingerprint:
            defect_history[key] = list(defect_fingerprint)

    if accepted:
        rework_counts[key] = step_round
        pipeline_round += 1
        context["pipeline_rework_rounds"] = pipeline_round
        if defect_fingerprint and not previous_defects:
            defect_history[key] = list(defect_fingerprint)
    else:
        context["rework_budget_exhausted"] = True
        exhausted_steps = context.setdefault("rework_exhausted_steps", [])
        if key not in exhausted_steps:
            exhausted_steps.append(key)

    return {
        "accepted": accepted,
        "exhausted_by": exhausted_by,
        "step_round": step_round,
        "step_limit": max_step_rounds,
        "pipeline_round": pipeline_round,
        "pipeline_limit": pipeline_limit,
        "defect_progress": defect_progress,
        "repair_attempt_count": int(rework_counts.get(key, 0) or 0),
        "effective_rework_rounds": int(
            (context.get("effective_rework_rounds") or {}).get(key, 0) or 0
        ),
        "ineffective_rework_attempts": int(
            (context.get("ineffective_rework_attempts") or {}).get(key, 0) or 0
        ),
    }


def _finalize_rework_outcome(
    context: Dict[str, Any],
    *,
    step_num: int,
    rework_required: bool,
    defect_fingerprint: tuple[str, ...],
) -> None:
    """Record a pending repair as effective when its blocking set is closed."""

    key = f"step{step_num}"
    history = context.setdefault("rework_defect_history", {})
    if key not in history or rework_required or defect_fingerprint:
        return
    effective = context.setdefault("effective_rework_rounds", {})
    effective[key] = int(effective.get(key, 0) or 0) + 1
    history.pop(key, None)


def _rework_defect_fingerprint(metadata: Dict[str, Any]) -> tuple[str, ...]:
    """为返工缺陷生成与展示文本无关的稳定指纹。"""

    raw = (
        metadata.get("journey_rework_defect_records")
        or metadata.get("journey_rework_defects")
        or []
    )
    if isinstance(raw, str):
        raw = [raw]
    keys = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            code = str(item.get("code") or item.get("category") or "").strip().upper()
            source_id = str(
                item.get("source_node_id")
                or item.get("node_id")
                or item.get("state_id")
                or ""
            ).strip()
            target_id = str(
                item.get("expected_target_id")
                or item.get("target_node_id")
                or item.get("to_state_id")
                or ""
            ).strip()
            key = "|".join(
                value for value in (code, source_id, target_id) if value
            )
            if not key:
                key = str(
                    item.get("issue_id") or item.get("message") or item
                ).strip()
        else:
            text = str(item or "").strip()
            codes = re.findall(r"\[([A-Z][A-Z0-9_]+)\]", text)
            node_ids = re.findall(r"\bnode(?:_source_completion)?_\d+\b", text)
            key = "|".join([*codes[:1], *sorted(set(node_ids))])
            if not key:
                key = re.sub(r"^[A-Za-z]:\\.*?\.(?:json|md):\s*", "", text)
                key = re.sub(r"\s+", " ", key).strip()[:240]
        if key:
            keys.append(key)
    return tuple(sorted(set(keys)))


def _default_system_config() -> Dict[str, Any]:
    return {
        "max_parallel_agents": 4,
        "start_step": 1,
        "end_step": 9,
        "force_rerun": False,
        "continue_on_error": False,
        "openai": {
            "request_timeout_sec": 300,
            "connection_retry_count": 4,
            "connection_retry_delay_sec": 2.0,
        },
        "context_element_blueprint": {
            "enabled": True,
            "llm_enabled": False,
            "llm_timeout_sec": 300,
            "llm_attempts": 3,
            "llm_retry_delay_sec": 2,
            "guardrail_mode": "off",
        },
        "step8_assembly_gate": {
            "enabled": True,
            "rework_on_main_integration_only": True,
            "max_integration_issues": 0,
            "rework_restart_step": 5,
            "max_rework_rounds": 1,
        },
        "step8_validation_gate": {
            "enabled": True,
            "rework_on_main_pipeline_only": True,
            "rework_on_failed": True,
            "rework_on_low_score": False,
            "rework_trigger_categories": ["json_parse_errors", "missing_paths", "journey_schema_errors"],
            "rework_restart_step": 3,
            "max_rework_rounds": 1,
        },
    }


class StepManager:
    """步骤管理器 - 负责步骤调度与状态管理
    
    主要职责：
    - 步骤调度：按顺序或并行执行各个步骤
    - 状态持久化：每步的执行状态落盘存储
    - 断点续跑：支持从特定步骤恢复执行
    - 结果加载：加载已完成的步骤结果
    """
    
    def __init__(self, config_path: str, output_base_dir: str):
        """初始化步骤管理器
        
        Args:
            config_path: 配置文件路径
            output_base_dir: 输出基础目录
        """
        self.config_path = Path(config_path)
        self.logger = logger
        self.performance_tracker = get_performance_tracker()
        
        # 输出目录优先级：
        # 1) 运行时参数 output_base_dir（如 CLI --output-dir）
        # 2) 配置文件 output_base_dir
        # 说明：这样可避免调试/实验时被配置文件目录覆盖。
        config = self._load_config()
        runtime_output_dir = str(output_base_dir or "").strip()
        runtime_output_supplied = bool(runtime_output_dir)
        config_output_dir = runtime_output_dir or str(config.get("output_base_dir", "")).strip()
        if not config_output_dir:
            config_output_dir = "./output"
        
        # 处理相对路径
        if not Path(config_output_dir).is_absolute():
            if runtime_output_supplied:
                # CLI 传入相对路径时，以当前工作目录为基准
                config_output_dir = Path.cwd() / config_output_dir
            else:
                # 配置文件中的相对路径，仍相对于配置文件目录解析
                config_output_dir = self.config_path.parent.parent / config_output_dir
        
        self.output_base_dir = Path(config_output_dir).resolve()
        
        # 确保输出目录存在
        ensure_dir(str(self.output_base_dir))
        
        # 保存配置
        self.config = config
        
        # 步骤状态存储
        self.step_status: Dict[int, str] = {}  # step_num -> status
        
        # 步骤处理器注册表
        self.step_handlers: Dict[int, Callable] = {}
    
    def _load_config(self) -> dict:
        """加载配置文件"""
        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                config = yaml.safe_load(f)
            self.logger.info(f"Config loaded from {self.config_path}")
            return config
        except Exception as e:
            self.logger.error(f"Failed to load config: {e}")
            self.logger.warning("Using built-in fallback system config; deployment should include system_config.yaml")
            return _default_system_config()

    
    def get_step_output_dir(self, step_num: int) -> Path:
        """获取步骤输出目录"""
        # v2（9 步法）步骤目录名称映射（用于落盘与断点续跑）
        # 新语义：
        # - Step1: 主SOP生成与冻结
        # - Step2: 澄清问题生成与人工确认
        step_dir_map = {
            1: "step1_objective_alignment_main_sop",
            2: "step2_requirement_clarification",
            3: "step3_global_rules_and_glossary",
            4: "step4_user_profile",
            5: "step5_branch_sop_parallel",
            6: "step6_edge_cases",
            7: "step_extract_canned_obs",
            8: "step7_config_assembly",
            9: "step9_translation",
        }
        
        # 获取目录名称，如果不存在则使用默认格式
        dir_name = step_dir_map.get(step_num, f"step{step_num}")
        return ensure_dir(self.output_base_dir / dir_name)
    
    def is_step_completed(self, step_num: int, context: dict = None) -> bool:
        """检查步骤是否已完成
        
        Args:
            step_num: 步骤编号
            context: 上下文信息，包含 force_rerun 等参数
            
        Returns:
            是否已完成
        """
        # 如果强制重跑，直接返回 False
        force_rerun = context.get("force_rerun", False) if context else False
        if not force_rerun:
            force_rerun = self.config.get("force_rerun", False)
        if force_rerun:
            return False
        
        # 检查是否存在该步骤的输出文件
        step_dir = self.get_step_output_dir(step_num)
        status_file = step_dir / "status.json"
        
        if not status_file.exists():
            return False
        
        status_data = read_json(str(status_file))
        return status_data.get("status") == "completed"
    
    def mark_step_started(self, step_num: int):
        """标记步骤已开始"""
        step_dir = self.get_step_output_dir(step_num)
        status_file = step_dir / "status.json"
        
        status_data = {
            "step_num": step_num,
            "status": "running",
            "started_at": datetime.now().isoformat(),
        }
        write_json(status_data, str(status_file))
        self.step_status[step_num] = "running"
        self.logger.info(f"Step {step_num} started")
    
    def mark_step_completed(self, step_num: int, output_files: list = None, metadata: dict = None):
        """标记步骤已完成
        
        Args:
            step_num: 步骤编号
            output_files: 输出文件列表
            metadata: 额外元数据
        """
        step_dir = self.get_step_output_dir(step_num)
        status_file = step_dir / "status.json"
        
        # 读取开始时间
        started_at = None
        if status_file.exists():
            started_at = read_json(str(status_file)).get("started_at")
        
        status_data = {
            "step_num": step_num,
            "status": "completed",
            "started_at": started_at,
            "completed_at": datetime.now().isoformat(),
            "output_files": output_files or [],
            "metadata": metadata or {},
        }
        write_json(status_data, str(status_file))
        self.step_status[step_num] = "completed"
        self.logger.info(f"Step {step_num} completed with {len(output_files or [])} output files")
    
    def mark_step_failed(self, step_num: int, error_message: str, tb: str = ""):
        """标记步骤失败（落盘错误与 traceback）"""
        step_dir = self.get_step_output_dir(step_num)
        status_file = step_dir / "status.json"
        error_file = step_dir / "error.log"
        step_error_file = step_dir / f"step{step_num}_error.log"
        
        # 写入错误日志
        error_text = (
            f"Error at {datetime.now().isoformat()}\n"
            f"{error_message}\n\n"
            "Traceback:\n"
            f"{tb or '(no traceback captured)'}\n"
        )
        with open(error_file, 'w', encoding='utf-8') as f:
            f.write(error_text)
        with open(step_error_file, 'w', encoding='utf-8') as f:
            f.write(error_text)
        
        # 更新状态
        started_at = None
        if status_file.exists():
            started_at = read_json(str(status_file)).get("started_at")
        
        status_data = {
            "step_num": step_num,
            "status": "failed",
            "started_at": started_at,
            "failed_at": datetime.now().isoformat(),
            "error_message": error_message,
        }
        write_json(status_data, str(status_file))
        self.step_status[step_num] = "failed"
        self.logger.error(f"Step {step_num} failed: {error_message}")
    
    def register_step_handler(self, step_num: int, handler: Callable):
        """注册步骤处理器
        
        Args:
            step_num: 步骤编号
            handler: 处理函数（异步）
        """
        self.step_handlers[step_num] = handler
        self.logger.info(f"Step {step_num} handler registered")

    async def run_step(self, step_num: int, context: dict = None) -> Optional[dict]:
        """运行步骤
        
        Args:
            step_num: 步骤编号
            context: 上下文信息
            
        Returns:
            步骤执行结果
        """
        if step_num not in self.step_handlers:
            self.logger.warning(f"No handler registered for step {step_num}, skipping")
            return None
        
        if self.is_step_completed(step_num, context):
            self.logger.info(f"Step {step_num} already completed, skipping")
            self.step_status[step_num] = "completed"
            return self._load_step_result(step_num)
        
        self.performance_tracker.start_step(step_num)
        self.mark_step_started(step_num)
        
        try:
            # 获取处理器
            handler = self.step_handlers[step_num]
            
            # 准备上下文
            if context is None:
                context = {}
            context["step_num"] = step_num
            step_output_dir = self.get_step_output_dir(step_num)
            context["output_dir"] = str(step_output_dir)
            context["output_base_dir"] = str(self.output_base_dir)
            # v2 过程可追溯目录（先创建目录契约，具体写入由各 step/agent 逐步接入）
            context["step_log_dir"] = str(ensure_dir(self.output_base_dir / "logs" / f"step{step_num}"))
            context["step_message_archive_dir"] = str(
                ensure_dir(self.output_base_dir / "message_archive" / f"step{step_num}")
            )
            context["config"] = self.config

            if not is_step_enabled(self.config, step_num):
                self.logger.info(
                    "Step %s disabled by pipeline_steps config; writing stub outputs",
                    step_num,
                )
                if step_num == 4:
                    if generate_user_profiles_in_package_enabled(self.config):
                        result = write_step4_skipped_outputs(
                            output_dir=step_output_dir,
                            business_desc=str(context.get("business_desc") or ""),
                        )
                    else:
                        result = {
                            "skipped": True,
                            "skip_reason": "pipeline_step_disabled",
                            "output_files": [],
                            "metadata": {
                                "pipeline_step_disabled": True,
                                "user_profiles_package_disabled": True,
                            },
                        }
                elif step_num == 5:
                    result = write_step5_skipped_outputs(output_dir=step_output_dir)
                elif step_num == 6:
                    result = write_step6_skipped_outputs(output_dir=step_output_dir)
                else:
                    result = {
                        "skipped": True,
                        "skip_reason": "pipeline_step_disabled",
                        "output_files": [],
                        "metadata": {"pipeline_step_disabled": True},
                    }
            else:
                # 执行步骤
                self.logger.info(f"Executing step {step_num}...")
                result = await handler(context)
            
            # 保存步骤执行结果
            if result and isinstance(result, dict):
                step_dir = self.get_step_output_dir(step_num)
                result_file = step_dir / "result.json"
                write_json(result, str(result_file))
                self.logger.info(f"Step {step_num} result saved to {result_file}")
            
            output_files = result.get("output_files", []) if result else []
            metadata = result.get("metadata", {}) if result else {}
            self.mark_step_completed(step_num, output_files, metadata)
            self.performance_tracker.end_step(step_num, status="completed")
            try:
                self.performance_tracker.save_step_performance_snapshot(
                    step_num,
                    str(self.get_step_output_dir(step_num)),
                )
            except Exception as snap_err:
                self.logger.warning(f"save_step_performance_snapshot failed: {snap_err}")
            
            return result
        
        except Exception as e:
            error_message = f"{type(e).__name__}: {str(e)}"
            self.mark_step_failed(step_num, error_message, tb=traceback.format_exc())
            self.performance_tracker.end_step(step_num, status="failed")
            try:
                self.performance_tracker.save_step_performance_snapshot(
                    step_num,
                    str(self.get_step_output_dir(step_num)),
                )
            except Exception as snap_err:
                self.logger.warning(f"save_step_performance_snapshot (failed step) error: {snap_err}")
            
            # 根据配置决定是否继续
            if self.config.get("continue_on_error", False):
                self.logger.warning(f"Step {step_num} failed, but continue_on_error is enabled")
                return None
            else:
                raise
    
    def _load_step_result(self, step_num: int) -> dict:
        """加载已完成的步骤结果"""
        step_dir = self.get_step_output_dir(step_num)
        
        # 首先尝试加载步骤的执行结果文件
        result_file = step_dir / "result.json"
        if result_file.exists():
            return read_json(str(result_file))
        
        # 如果没有执行结果文件，再加载状态文件
        status_file = step_dir / "status.json"
        if status_file.exists():
            return read_json(str(status_file))
        
        # 如果都没有，返回空字典
        return {}
    
    async def run_steps(self, start_step: int = None, end_step: int = None, context: dict = None):
        """运行多个步骤
        
        Args:
            start_step: 起始步骤（默认从配置读取）
            end_step: 结束步骤（默认从配置读取）
            context: 上下文信息
        """
        # 从配置读取范围
        if start_step is None:
            start_step = self.config.get("start_step", 1)
        if end_step is None:
            end_step = self.config.get("end_step", 9)
        
        self.logger.info(f"Running steps {start_step} to {end_step}")
        
        # 确保上下文存在
        if context is None:
            context = {}
        # 记录本次管道的入口步骤（例如 API question-confirm 从 3 起跑），供返工回跳时钳制，
        # 避免 metadata 要求回到 Step1 时再次执行 Step1/2（交互/无 stdin 场景会挂死或极慢）。
        context["_pipeline_entry_step"] = int(start_step or 1)
        
        # 依次执行每个步骤（迁移期：仅在明确需要并发的步骤才并发）
        step_num = start_step
        while step_num <= end_step:
            self.logger.info(f"Processing step {step_num}...")

            # Step3‖Step4 并行（v2 设计）：仅在两步都在执行区间内且显式开启时触发
            concurrency_cfg = (self.config.get("concurrency", {}) or {})
            enable_step3_step4_parallel = bool(concurrency_cfg.get("enable_step3_step4_parallel", False))
            if enable_step3_step4_parallel and step_num == 3 and step_num + 1 <= end_step:
                self.logger.info("Running Step 3 and Step 4 in parallel (config enabled)")
                ctx3 = dict(context)
                ctx4 = dict(context)
                res3, res4 = await asyncio.gather(
                    self.run_step(3, ctx3),
                    self.run_step(4, ctx4),
                )
                result = {"step3": res3, "step4": res4, "metadata": {"parallel": True}}

                # 合并两个结果到共享上下文（约定：Step3 结果优先写入；Step4 若同 key 冲突则保留 Step3）
                for r in (res3, res4):
                    if r and isinstance(r, dict):
                        for k, v in r.items():
                            if k not in context:
                                context[k] = v

                step_num += 2
                continue
            else:
                result = await self.run_step(step_num, context)
            
            # 更新上下文，将步骤结果传递给下一个步骤
            if result and isinstance(result, dict):
                # 直接更新上下文，将步骤结果的所有键值对添加到上下文中
                context.update(result)

                # 质量门控返工（可选）：支持任意步骤通过 metadata 触发回跳返工
                metadata = result.get("metadata", {}) or {}
                defect_fingerprint = _rework_defect_fingerprint(metadata)
                _finalize_rework_outcome(
                    context,
                    step_num=step_num,
                    rework_required=bool(metadata.get("rework_required")),
                    defect_fingerprint=defect_fingerprint,
                )
                if metadata.get("rework_required") and not metadata.get(
                    "rework_executable", True
                ):
                    self.logger.warning(
                        f"Step{step_num} rework not started because no defect has "
                        "a complete executable repair contract; production gate remains blocked."
                    )
                elif metadata.get("rework_required"):
                    # 默认回跳策略：
                    # - Step5: 回到 Step3
                    # - Step8: 回到 Step5
                    # Step9 is translation-only and never requests rework.
                    default_restart_map = {5: 3, 8: 5}
                    restart_step = int(metadata.get("rework_restart_step", default_restart_map.get(step_num, 1)))
                    pipeline_entry = int(context.get("_pipeline_entry_step") or 1)
                    if restart_step < pipeline_entry:
                        self.logger.warning(
                            f"Rework restart step {restart_step} is before pipeline entry {pipeline_entry}; "
                            f"clamping to {pipeline_entry} to avoid re-running earlier pipeline stages."
                        )
                        restart_step = pipeline_entry
                    max_rounds = int(metadata.get("max_rework_rounds", 2))
                    budget = _claim_rework_budget(
                        context,
                        step_num=step_num,
                        max_step_rounds=max_rounds,
                        defect_fingerprint=defect_fingerprint,
                    )
                    if budget["accepted"]:
                        self.logger.warning(
                            f"Step{step_num} requested rework "
                            f"(step round {budget['step_round']}/{max_rounds}, "
                            f"pipeline round {budget['pipeline_round']}/{budget['pipeline_limit'] or 'unlimited'}), "
                            f"restarting from step {restart_step}. "
                            f"reason={metadata.get('rework_reason', '')}"
                        )
                        # Step3 receives an explicit repair contract. The legacy
                        # force_rerun flag remains only as the execution adapter.
                        if restart_step == 3:
                            shadow = context.get("main_journey_shadow") or {}
                            baseline = (
                                shadow.get("main_journey_draft")
                                if isinstance(shadow, dict)
                                else {}
                            ) or {}
                            states = (
                                baseline.get("sop_states")
                                or baseline.get("states")
                                or []
                            )
                            state_ids = [
                                str(
                                    state.get("state_id")
                                    or state.get("node_id")
                                    or state.get("id")
                                    or ""
                                )
                                for state in states
                                if isinstance(state, dict)
                            ]
                            state_adjacency = {
                                str(
                                    state.get("state_id")
                                    or state.get("node_id")
                                    or state.get("id")
                                    or ""
                                ): [
                                    str(edge.get("target_state_id") or "")
                                    for edge in (state.get("transitions") or [])
                                    if isinstance(edge, dict)
                                    and str(edge.get("target_state_id") or "")
                                ]
                                for state in states
                                if isinstance(state, dict)
                                and str(
                                    state.get("state_id")
                                    or state.get("node_id")
                                    or state.get("id")
                                    or ""
                                )
                            }
                            repair_request = build_step3_repair_request(
                                metadata,
                                base_graph_hash=(
                                    str(shadow.get("journey_graph_hash") or "")
                                    if isinstance(shadow, dict)
                                    else ""
                                )
                                or journey_graph_hash(baseline),
                                repair_round=int(budget["pipeline_round"]),
                                all_state_ids=state_ids,
                                state_adjacency=state_adjacency,
                            )
                            context["step3_repair_request"] = repair_request
                            deterministic_delta = build_deterministic_step3_journey_delta(
                                repair_request,
                                baseline,
                            )
                            if deterministic_delta is not None:
                                context["step3_journey_delta"] = deterministic_delta
                            else:
                                context.pop("step3_journey_delta", None)
                            context["repair_mode"] = True
                            context["repair_invalidate_downstream"] = list(
                                repair_request.get("invalidate_downstream") or []
                            )
                        context["force_rerun"] = True
                        step_num = restart_step
                        continue
                    else:
                        if budget["exhausted_by"] == "no_progress":
                            self.logger.warning(
                                f"Step{step_num} rework stopped because the defect set did not change; "
                                "continue with production gate blocked."
                            )
                        elif budget["exhausted_by"] == "pipeline":
                            self.logger.warning(
                                f"Step{step_num} rework suppressed: pipeline rework budget exhausted "
                                f"({budget['pipeline_round']}>={budget['pipeline_limit']}); "
                                "continue with production gate blocked."
                            )
                        else:
                            self.logger.warning(
                                f"Step{step_num} rework rounds exceeded "
                                f"({budget['step_round']}>{max_rounds}), "
                                "continue with production gate blocked."
                            )
            
            if result is None and not self.config.get("continue_on_error", False):
                self.logger.error(f"Step {step_num} failed, stopping execution")
                break
            step_num += 1
        
        self.logger.info("All steps completed")
    
    def get_execution_summary(self) -> dict:
        """获取执行摘要
        
        Returns:
            执行摘要信息
        """
        summary = {
            "total_steps": len(self.step_status),
            "completed": sum(1 for s in self.step_status.values() if s == "completed"),
            "failed": sum(1 for s in self.step_status.values() if s == "failed"),
            "running": sum(1 for s in self.step_status.values() if s == "running"),
            "details": self.step_status,
        }
        return summary
