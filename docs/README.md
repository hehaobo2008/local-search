# 文档与仓库导航

[返回首页](../README.md)

## 阅读路线

1. [快速开始](QUICKSTART.md)：环境、下载、构建、试用与测试。
2. [技术路线](ARCHITECTURE.md)：条款、来源、检索和关联的边界。
3. [评测说明](EVALUATION.md)：历史实验的证据与不能得出的结论。
4. [发布状态](STATUS.md)：公开代码与后续本机工作的区别。

## 目录职责

| 目录/文件 | 用途 |
|---|---|
| [scripts/](../scripts/) | 语料构建、检索、流水线及早期 Web 原型 |
| [tests/](../tests/) | 条款完整性、定位、关系、退出码和检索回归测试 |
| [config/](../config/) | 版本锁定及任务 B 检索/展示配置 |
| [corpus/](../corpus/) | 来源清单、关系与诊断；条款全文由本地流水线生成 |
| [data/](../data/) | 历史开发/评测数据，不能再视作隐藏答案 |
| [reports/](../reports/) | 阶段报告、标注审核、失败分析及历史截图 |
| [logs/public/](../logs/public/) | 已发布的历史运行记录，不等于最新代码持续集成 |
| [DATA_SOURCES.md](../DATA_SOURCES.md) | 原始资料与模型来源及校验说明 |
| [requirements.txt](../requirements.txt) | 当前 Python 依赖版本 |

运行时生成的 `work/`、`locators/`、`dist/` 与非公开日志保留在本地，不为整理目录而移动既有代码或重写历史。

## 按任务找入口

- 资料获取：[fetch_sources.py](../scripts/fetch_sources.py)
- 条款与出处构建：[build_corpus.py](../scripts/build_corpus.py)、[build_locators.py](../scripts/build_locators.py)
- 关系与版本：[build_relations.py](../scripts/build_relations.py)、[version_pins.json](../config/version_pins.json)
- 检索统一入口：[task_b_system.py](../scripts/task_b_system.py)
- 排序与展示：[task_b_retriever.py](../scripts/task_b_retriever.py)、[task_b_config.json](../config/task_b_config.json)
- 中文编码：[bge_embedder.py](../scripts/bge_embedder.py)
- 本机页面：[ux_trial_server.py](../scripts/ux_trial_server.py)、[ux_trial_page.html](../scripts/ux_trial_page.html)

历史文件中的 HCS、Task A、Task B 是阶段名称，保留原名以维护链接和实验可追溯性。
