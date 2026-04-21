# Guideline 模糊 Condition 治理方案（生成链路）

## 背景
- 现有生成结果中，部分 guideline 的 `condition` 存在“模糊、不可判定、不可执行”问题（如“必要时”“视情况”等）。
- 这类规则会导致执行歧义，并在多代理拼装后放大一致性风险。

## 目标
- 在生成链路中系统性去除模糊 condition，确保最终保留的 guideline 都可判定、可执行、可复现。
- 目标覆盖全局规则（Step3）与分支规则（Step5），并在最终校验（Step9）做硬门禁。

## 设计原则
1. **统一判定标准**：同一套模糊条件识别逻辑在多个步骤复用，避免口径漂移。
2. **生成后即过滤**：在 Step3/Step5 落盘前过滤，减少脏数据向下游传播。
3. **最终硬校验兜底**：Step9 发现模糊 condition 即计入冲突问题并触发 `passed=false`。
4. **可观测性**：输出移除数量统计，便于回归评估和持续优化。

## 实施范围
- `src/mining_agents/utils/guideline_quality.py`
  - 新增统一质量工具：
    - `normalize_text`
    - `is_vague_condition`
    - `filter_vague_guidelines`
- `src/mining_agents/steps/step3_global_guidelines.py`
  - 对 `agent_guidelines` 在落盘前做模糊 condition 过滤。
  - 在 metadata 写入 `removed_vague_guidelines_count`。
- `src/mining_agents/steps/step5_branch_sop_parallel.py`
  - 对 `sop_scoped_guidelines` 在去重后继续做模糊 condition 过滤。
  - 在节点日志中输出过滤数量；在 Step5 metadata 聚合统计。
- `src/mining_agents/steps/step8_validation.py`
  - 新增 `_detect_vague_guideline_conditions`。
  - 对全局与分支 guideline 执行模糊 condition 扫描，问题进入 `conflict_issues`。

## 验收标准
1. Step3/Step5 输出中的 guideline condition 不再出现显著模糊触发词（必要时/视情况/if needed 等）。
2. Step9 报告可显式暴露模糊 condition 问题（若存在）。
3. 全链路运行通过时，`step8_validation/result.json` 保持 `passed=true`（在输入质量达标时）。

## 执行步骤
1. 落地统一质量工具模块。
2. 接入 Step3 过滤与统计。
3. 接入 Step5 过滤与统计。
4. 接入 Step9 校验门禁。
5. 运行静态检查与一次端到端回归，确认无语法和结构回归。

## 风险与缓解
- 风险：过滤过严导致 guideline 数量不足。
  - 缓解：当前规则先采用“明显模糊模式 + 缺少触发语义”双条件，后续按真实样本迭代。
- 风险：中英混合文本误判。
  - 缓解：模式表同时覆盖中文与英文高频模糊触发词，并保留最小长度+触发关键词检查。

## 回滚方案
- 若出现误杀，可临时仅保留 Step9 检测告警，关闭 Step3/Step5 过滤调用（代码级开关回退）。
- 或在 `guideline_quality.py` 收窄 pattern 集合后重新回归。
