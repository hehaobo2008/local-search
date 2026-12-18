# 一条引文怎样回到原页

[首页](../README.md) · [运行说明](QUICKSTART.md) · [评测](EVALUATION.md)

## 电脑端保留原件和版次

[手册库](../v2_pipeline/manual_library/)把内容切成便于命中的短段，同时保留段落所属章节、相邻正文、表格和物理页。命中短句后，系统可以带回表头或上级段落，避免把某一行的数字套在另一种条件上。导入修订版后，先前的引用仍指向当时的原件。

SQLite FTS5 负责检索条号、数字和原词，BGE 的 512 维向量补充含义相近的表达。合并候选时使用排名，核对时读回原文。为英文资料生成的中文检索线索只用于查找，引文保留原语言。

## 用第一次找到的条文继续查

[铁路跨章实验](../v2_pipeline/eval/dev_structured_bridge_probe.py)先判断问题询问的是流程位置、组织单位还是检查事项。在顺序明确时，阶段名称可用作第二次检索的线索。程序同时保留用于确定阶段的条文，以及说明该阶段要求的条文。允许合并阶段、序号超出范围等情况会阻止程序直接下结论。

## 在手机上切换资料包

[资料包格式](../contracts/mobile_corpus_package.md)把 PDF、索引、向量和版本标识组织到同一个文件中。[导入器](../harmony_native/entry/src/main/ets/services/CorpusPackageImporter.ets)校验清单、文件摘要与模型身份。校验失败时，用户可以继续使用已经启用的资料包。

## 让模型指出证据

[手机检索流程](../harmony_native/entry/src/main/ets/services/Sag2RetrievalFlow.ets)把候选原句编号后送入[本地推理模块](../harmony_native/entry/src/main/ets/services/LlamaLocalLlmBridge.ets)。手机端一次最多处理三个分问，通过[输出格式约束](../harmony_native/entry/src/main/resources/rawfile/offline/sag2_decision.gbnf)返回判断及原句编号。

| 判断 | 读者接下来能核对什么 |
|---|---|
| `SUPPORT` | 哪些原句支持所问事项 |
| `REFUTE` | 哪条规则明确否定该说法 |
| `NO_RULE` | 已找到相关材料，但还缺哪项直接规则 |
| `NEED_FACT` | 原文有规则，仍需核实哪些现场条件 |
| `IRRELEVANT` | 当前材料与问题无关，需要另选资料 |

结果页用原句编号找到引文，再由 [PDF 阅读器](../harmony_native/entry/src/main/ets/components/NativePdfReader.ets)打开相应版本的页面。模型超时后，候选条文仍可人工核对。
