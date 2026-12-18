# Local Search · LS

用自然语言在手册和规范中查找依据，回到原始页码核对条款、条件和例外。电脑端可以导入自己的资料，鸿蒙端可以在设备上检索。模型、个人资料库和应用签名需在本机准备。

## 从哪里开始

| 用途 | 入口 |
|---|---|
| 在电脑上导入 PDF、DOCX、TXT 或 Markdown，查看引文和页码 | [离线手册库](v2_pipeline/manual_library/README.md) |
| 在鸿蒙手机上查条款、导入离线资料包或使用本机模型 | [鸿蒙应用与构建说明](harmony_native/README.md) |
| 了解如何区分支持、反驳、缺少规则、缺少事实和无关证据 | [五标签判定逻辑](v2_pipeline/five_label/core.py) |
| 查阅复合问题的答全率和误标情况 | [12 月开发回归记录](v2_pipeline/manual_library/verification/2026-12-12-coverage-review/README.md) |
| 查阅早期桌面实现、铁路条款评测与失败样例 | [原型代码](pc_reference/README.md) · [评测记录](docs/EVALUATION.md) |

## 启动电脑端

在仓库根目录打开终端，使用带 Tk 的 Python 3.13 和独立虚拟环境。请按[手册库说明](v2_pipeline/manual_library/README.md)配置 BGE 模型目录。需要模型辅助核对时，再准备本地 Ollama 环境。

~~~sh
python -m pip install -r requirements.txt
python -m v2_pipeline.manual_library desktop
~~~

## 验证源码

~~~sh
python -m unittest discover -s v2_pipeline/manual_library/tests
python -m unittest discover -s v2_pipeline/five_label/tests
python -m unittest discover -s v2_pipeline/builder/tests
python -m unittest discover -s v2_pipeline/eval/tests
python -m unittest discover -s harmony_native/entry/src/main/ets/services/__tests__
python harmony_native/entry/src/main/cpp/tools/run_host_tests.py
~~~

最后一项使用 C++17 编译器测试模拟推理后端。依赖特定模型、历史数据库或实验报告的测试在缺少数据时会跳过。公开仓库保留程序、测试样例和评测摘要，不分发原始资料库或模型权重。

## 早期研究版与 Web 演示

面向规范性文档的本地检索项目。用自然语言描述工作问题，定位相关条款，沿出处回看原文，把分散的依据连起来核查。

[快速开始](docs/QUICKSTART.md) · [技术路线](docs/ARCHITECTURE.md) · [评测记录](docs/EVALUATION.md) · [文档导航](docs/README.md)

## 为现场查依据而设计

一本规范可能很厚，一个问题的依据却常常分散在不同章节。LS 围绕“**问题 → 条款 → 原文 → 核查**”组织检索过程，让读者能看到答案从哪里来，而不是只看到一段总结。

当前样例采用铁路工程与建设工程质量管理文档。项目面向规范性文档，铁路是用于验证工作流的具体场景。

## 功能亮点

- **细到条款的检索**：以条款为证据单元，保留文档、条号、字符位置和内容校验信息。
- **词法与语义结合**：BM25 找术语，中文 BGE 捕捉表达相近的问题，RRF 融合候选。
- **从结果回到原文**：通过本地锚点与适用的 PDF 页定位，核对完整上下文。
- **关联依据有迹可循**：区分显式引用、修改关系和主题相关线索，保留版本解析状态。
- **本地运行，可复查**：资料和模型准备好后在本机检索；代码、配置、评测报告和失败分析共同留存。

## 界面预览

![条款检索结果：原文摘录、条号、版本与原文定位入口](reports/ux_trial_screens/03_task1_results.png)

已有 Web 原型的真实运行截图：从结果卡查看条款与出处，再进入原文定位。截图保留早期 HCS 界面名称。

## 一次查询怎样完成

```text
选择任务、查看问题
        ↓
检索相关条款
        ↓
查看条号、候选原文与出处
        ↓
打开定位页，核对上下文
        ↓
选择已核查的依据，保存本次操作记录
```

仓库提供一个本机 Web 试跑页，内置三个任务，便于走通上述流程。检索算法统一入口为 [TaskBSystem.answer](scripts/task_b_system.py)，适合继续接入自己的界面。

## 启动早期 Web 演示

在克隆后的独立工作副本中，先准备 Python 虚拟环境，再执行：

```bash
python -m pip install -r requirements.txt
python scripts/fetch_sources.py --model
python scripts/check_model.py
python scripts/run_pipeline.py
python scripts/ux_trial_server.py --port 8765
```

启动完成后，按[快速开始](docs/QUICKSTART.md)中的本机访问步骤打开页面。

## 深入了解

| 想了解什么 | 从这里开始 |
|---|---|
| 算法与条款关联如何组织 | [技术路线](docs/ARCHITECTURE.md) |
| 数据与模型从哪里获取 | [来源与哈希](DATA_SOURCES.md) |
| 实验怎样开展，结果怎样读 | [评测与证据](docs/EVALUATION.md) |
| 代码、报告分别放在哪里 | [仓库导航](docs/README.md) |
| 接下来怎么参与 | [贡献约定](CONTRIBUTING.md) |

项目沿用早期 HCS 研究代码与记录，历史文件名保持不变，方便追溯。[研发与发布进度](docs/STATUS.md)
