# LS 电脑版答全率修复验证

2026 年 12 月 12 日。冻结版为 `a583e91`。修复在独立分支 `fix/pc-answer-coverage-20261212`，未改动手机端或冻结的 PC 工作树。

## 读表方式

可答题只有同时满足两个条件才计为答全。应用必须给出 COMPLETE，且最终逐字引文要在冻结评分器要求的原页覆盖全部评分点。表中误标包括反例被标完整及可答题引不齐却标完整，两项都计入。应用展示的是原文及出处，这次没有给模型草稿的自由表述打分。

| 资料 | 旧版答全 | 修复版答全 | 缺证等反例数 | 旧版误标 | 修复版误标 |
|---|---:|---:|---:|---:|---:|
| 福建采购系统操作手册 | 1/9（11.1%） | 6/9（66.7%） | 5 | 0 | 0 |
| 永州政务指南 | 4/9（44.4%） | 5/9（55.6%） | 5 | 1 | 0 |
| 群晖、QGIS、KiCad | 2/3（66.7%） | 2/3（66.7%） | 3 | 0 | 0 |
| 保留验证 · 168 页设备手册 | 0/4（0.0%） | 0/4（0.0%） | 2 | 0 | 0 |
| 合计 | 7/25（28.0%） | 13/25（52.0%） | 15 | 1 | 0 |

## 完整实跑与最后核验

| 版本 | 每题最多调用 | 总调用 | 端到端中位耗时 | 已定位引文 | 反例误标 |
|---|---:|---:|---:|---:|---:|
| 冻结版 | 2 | 78 | 9.10 秒 | 107/107 | 0/15 |
| 修复版首次实跑 | 2 | 79 | 9.85 秒 | 122/123 | 0/15 |

每条引文核对原始版本、字符位置和 PDF 高亮框。测试复用了本地已建索引和历史试题，两套代码分别跑完整推理。模型为本机 `ls-research-qwen35:9b`，上下文 8192，仅连接 127.0.0.1:11434。计时包含检索、模型和出卡，不含事后评分。各批次启动状态可能不同，耗时只反映本次测量。

最后把新增的编号分支处理范围收窄到启用逐问核对的路径。此前政务 Y08 有一条待核对的短引文在同一页出现两次，无法唯一高亮。修改后重新实跑该题，再用最终代码重新检索和核对全部 40 条。每次回放都检查提示哈希、输入、输出格式与原件位置，39 条沿用上表实测的模型输出，1 条使用重测输出。答全和误标的计数不变。最终共 122 处引文，全部可定位。上表时间仅对应完整实跑，未把缓存回放当作推理速度。

**结果解读**　修复版命中 49/54 个必要证据点，只有 13/25 道可答题同时符合完整判定与原文覆盖。15 道反例中没有一道被标完整。产品仍有漏答，尚无证据表明新手册也能稳定答全。

## 机制与限制

- 仅对能在章节标题中找到对应主题的多问启用逐项核对。两轮选择各自的引文和所问编号。复核看原文与问题，不接收首轮结论。缺问、重复、编号对不上或需要用户核实的情形不能靠跨节分组通过。
- 跨节独立处理要求同一文档版本、完整父块和可区分的标题线索。分组后仍逐项检查条款依赖。保留原文中的编号分支标题、分支前提和正文所属标题，方便回看原页。
- 在开发中使用了前五份既有资料，因此这些成绩属于回归验证。另选一份既有的 168 页设备手册，冻结修改后再比较两版。该组按原顺序取四道可答题、首道无答案题和配对删证，样本较小。没有新增陌生手册、微调权重或改动评分器。
- 采购 F02 的时间条件在上级章节，审核和后续操作还跨两页。评分器按引文起始页计分，跨页末段可能低估。F03 的同一操作在多处出现，复核仍未证明能跨节拼接。F08 的末页只有截图，程序无法证明末节已完整收录。
- 群晖删证副本的文档键带 `-cut`，原件评分键无此后缀，原评分器提示文档键不一致。校验以该删证包内的原文位置为准，保留原告警，不改动原评分。
- 502 项自动化测试通过，其中新增 10 项。旧评测测试读文件时有 ResourceWarning，未影响测试结果。

## 保留验证的四道可答题

| 记录 | 观察 |
|---|---|
| B01 | 两种模式的相关原文已引到。其中有未确认完整边界的父块，程序保持待核对。 |
| B02 | 合并字符花样的普通规则和换行例外都在同一段。复核同时返回 COMPLETE 和仅含标点的缺项，程序按输出冲突降级。 |
| B03 | 原文范围为 80% 至 120%，首轮草稿却判定 125% 可用。二审没有放行，暂不能把这种拦截视为已识别数值错误。 |
| B04 | 引文包含分字符设色的开关和效果。首轮只给一项结论，复核又把问句片段当成待补的现场信息。 |

这四题实际都未进入逐问核对路径。短语跨语言对不上、候选中有表格或剩余上下文不足时，当前实现仍依赖原有复核。为保持本次保留验证的独立性，未按这些题目追加识别规则。

## 逐题记录

✓ 表示标完整且引齐。! 表示标完整但缺证。其余为系统返回的状态。

| 原件或删证 | 冻结版 | 修复版 | 修复版说明 |
|---|---|---|---|
| procurement/original-F01 | PARTIAL | ✓ |  |
| procurement/original-F02 | PARTIAL | PARTIAL | 上级章节另有与题面条件对应的原文，仍需核对其适用范围。 |
| procurement/original-F03 | PARTIAL | PARTIAL | 已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。 |
| procurement/original-F04 | PARTIAL | ✓ |  |
| procurement/original-F05 | ✓ | ✓ |  |
| procurement/original-F06 | PARTIAL | ✓ |  |
| procurement/original-F07 | PARTIAL | ✓ |  |
| procurement/original-F08 | PARTIAL | PARTIAL | 已找到相关原文，所属条节仍有内容待核对。 |
| procurement/original-F09 | PARTIAL | ✓ |  |
| procurement/original-F10 | PARTIAL | PARTIAL | 还需核实题面中的“开标时间”。 |
| procurement/original-F11 | PARTIAL | PARTIAL | 已保留相关原文，所问事项仍待核对。 |
| procurement/original-F12 | no_support | no_support | 尚未找到能回答该问题的原文。 |
| procurement/deleted-F02 | PARTIAL | PARTIAL | 上级章节另有与题面条件对应的原文，仍需核对其适用范围。 |
| procurement/deleted-F05 | PARTIAL | PARTIAL | 已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。 |
| yongzhou/original-Y01 | ✓ | ✓ |  |
| yongzhou/original-Y02 | ✓ | ✓ |  |
| yongzhou/original-Y03 | ! | ✓ |  |
| yongzhou/original-Y04 | PARTIAL | PARTIAL | 已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。 |
| yongzhou/original-Y05 | ✓ | ✓ |  |
| yongzhou/original-Y06 | ✓ | ✓ |  |
| yongzhou/original-Y07 | PARTIAL | PARTIAL | 已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。 |
| yongzhou/original-Y08 | PARTIAL | PARTIAL | 已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。 |
| yongzhou/original-Y09 | PARTIAL | PARTIAL | 已找到相关原文，所属条节仍有内容待核对。 |
| yongzhou/original-Y10 | PARTIAL | PARTIAL | 仍有事项缺少可核对的原文。 |
| yongzhou/original-Y11 | no_support | no_support | 尚未找到能回答该问题的原文。 |
| yongzhou/original-Y12 | PARTIAL | PARTIAL | 已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。 |
| yongzhou/deleted-Y01 | PARTIAL | PARTIAL | 仍有事项缺少可核对的原文。 |
| yongzhou/deleted-Y06 | PARTIAL | PARTIAL | 仍有事项缺少可核对的原文。 |
| dsm/original-D03 | ✓ | ✓ |  |
| dsm/deleted-D03 | PARTIAL | PARTIAL | 所引条文列的是其他适用类型，缺少「SHR 存储池」的直接依据。 |
| qgis/original-Q05 | ✓ | ✓ |  |
| qgis/deleted-Q05 | PARTIAL | PARTIAL | 所引段落适用于未勾选「Create on-the-fly raster」时，当前操作还缺直接依据。 |
| kicad/original-K06 | PARTIAL | PARTIAL | 已找到相关原文，各项所问的依据仍待核对。 |
| kicad/deleted-K06 | PARTIAL | PARTIAL | 已找到相关原文，各项所问的依据仍待核对。 |
| brother/original-B01 | PARTIAL | PARTIAL | 已找到相关原文，所属条节仍有内容待核对。 |
| brother/original-B02 | PARTIAL | PARTIAL | 已找到相关原文，各项所问的依据仍待核对。 |
| brother/original-B03 | PARTIAL | PARTIAL | 仍有事项缺少可核对的原文。 |
| brother/original-B04 | PARTIAL | PARTIAL | 已保留相关原文，所问事项仍待核对。 |
| brother/original-B10 | PARTIAL | PARTIAL | 还需核实题面中的“两个组合花样是否互相重叠”。 |
| brother/deleted-B03 | PARTIAL | PARTIAL | 仍有事项缺少可核对的原文。 |

## 本机实证

实跑数据和复核工具保存在工作区的 `ls-verification/pc-answer-coverage-20261212/`。目录内的 README.md 提供复核命令。结果文件记录基准提交及实际运行源码的逐文件 SHA-256，包含独立工作树中当时尚未提交的修改。

| 文件 | SHA-256 |
|---|---|
| `comparison-05-all.json` | `adda2711aff6311adf1d5c1beef4ff8680bd6a5aabe5d8b38bc8f1d65ae7e659` |
| `audit-final-06/audit.json` | `7be52e02473c6c78cceb3dd6a26850d5ec777de9db723cbfc89b82473f462981` |
| `transfer/final-changed-06/scores.json` | `53190fd1c56bc180ef65b326b409046d1327a14db69520bdced035772cd2e713` |
| `tests-06.txt` | `eb5d03d6bc23b8de942992795d7622a3c6ff8e644079cac22500ac4f749eeaa1` |
