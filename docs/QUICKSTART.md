# 快速开始

[返回首页](../README.md)

本指南对应仓库中的双文档 Python 检索与本机试跑页面。以下命令已根据当前源码核对；本次文档整理未重新执行全新环境安装。

## 1. 准备环境

仓库依赖文件记录的测试版本为 **Python 3.13.2**，另需 Git、网络下载条件和本机浏览器。

```bash
git clone https://github.com/hehaobo2008/search_project.git
cd search_project
python -m venv .venv
```

激活环境，按你的终端选择一条：

| 终端 | 命令 |
|---|---|
| Windows PowerShell | `.\.venv\Scripts\Activate.ps1` |
| Windows cmd | `.venv\Scripts\activate.bat` |
| Linux / macOS | `source .venv/bin/activate` |

如果 PowerShell 的现有执行策略不允许激活，不必修改系统策略，使用虚拟环境 Python 的完整路径执行后续命令即可，例如 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。

```bash
python -m pip install -r requirements.txt
```

## 2. 获取锁定资料和模型

```bash
python scripts/fetch_sources.py --model
python scripts/check_model.py
```

资料下载到 `work/raw/`，模型下载到 `work/models/bge-small-zh-v1.5/`。程序按来源清单逐文件核对 SHA-256，模型权重约 95 MB。来源地址及许可见 [DATA_SOURCES.md](../DATA_SOURCES.md)。

每一步成功后再继续。网络不可达或 hash 不一致时先排查来源，不要改清单绕过校验。模型与原始资料不是 Git 克隆自带的文件。

## 3. 生成语料与原文定位

```bash
python scripts/run_pipeline.py
```

流水线构建条款、定位页、关联与报告，并执行验证和测试。它也包含任务 B 的模型测试，因此前一步需要下载模型。运行会写入或更新本地语料、关系、报告和日志，请使用独立工作副本，不覆盖需要保留的实验。

## 4. 打开本机试跑页

```bash
python scripts/ux_trial_server.py --port 8765
```

**只有在你自己的电脑成功启动上述服务后**，才在同一台电脑的浏览器输入 `http://127.0.0.1:8765/`。这是本机地址，不是在线演示链接；尚未启动服务时无法访问。

页面操作：

1. 选择内置任务，阅读题面。
2. 开始任务，按该题面搜索。
3. 查看返回条款，打开原文定位，核查上下文。
4. 选择已核查的依据，记录完成情况。

当前页面是**固定任务的流程试跑**：默认三个任务，搜索问题须与选定题面一致。它采用 `hybrid_top5` 并关闭自动补证；自由问题的程序入口见 [task_b_system.py](../scripts/task_b_system.py)。

服务只监听本机 `127.0.0.1`。结束后在启动终端按 **Ctrl+C**。不要为了局域网访问直接开放这个研究服务。

## 5. 开发与回归检查

完成资料准备后，可另行执行：

```bash
python scripts/task_b_pipeline.py
python -m unittest discover -s tests -v
```

任务 B 流水线执行模型检查、开发集评测、相关测试与改写候选检查，不等于 Eval30 重测。全量 unittest 包含模型推理和流水线测试，不是轻量静态检查。

可选的会话/竞态检查：

```bash
python scripts/ux_trial_session_check.py
python scripts/ux_trial_race_check.py
```

这些脚本会启动本地服务、使用模型并写日志；接口检查不代替浏览器视觉验收。竞态检查使用 8767 端口。

## 常见问题

- **缺少语料或定位页**：确认下载成功后已完成 `run_pipeline.py`，检查对应步骤日志。
- **模型检查失败**：核对模型清单和完整文件，不用未完成下载替换正式权重。
- **想仅跑 BM25 节省模型准备**：当前检索器仍会初始化 BGE 并计算语义路，不能把 BM25 选项当作无模型降级模式。
- **已有结果需要保留**：先保留工作副本及输出，再执行会重建报告的脚本。
- **想评估检索效果**：先读[评测说明](EVALUATION.md)，分清开发集、展示预算与答案隔离。

[返回文档导航](README.md)
