# 电脑离线手册库

在仓库根目录运行 `python -m v2_pipeline.manual_library desktop`。点「导入」选择一份手册，完成后输入自己的问题。窗口内可以查看引用、所在页或段落，也可以打开入库时保存的那一版原件。PDF 会直接定位到引文所在页，支持放大和前后翻页。Windows 用户也可双击同目录的 `启动手册库.cmd`。

## 可以导入什么

支持带文字层的 PDF、DOCX、UTF-8 TXT 和 Markdown。扫描件请先做 OCR。PDF 定位到实际页及页内行，DOCX 定位到正文段落，文本定位到行。 PDF 入库时会用行坐标识别明显的栏间空白，按栏保存换行和段落，同时保留原页。重新导入可更新索引，已有引用仍指向创建它们时的快照。带文字层的 PDF 若夹有纯矢量图形页，程序会尝试识别其中的文字并保存页码。识别结果可用于定位，依赖它的答复仍须打开原页核对。复杂图表中的图形含义也需要打开原件核实。原件与索引默认存在 `%USERPROFILE%\LocalSearch\manual-library`。

导入只读取用户选择的文件。程序按结构分段，使用原文和章节路径建立全文和语义向量索引。原文件、条节和页码一并保存。相邻条节和原文明示的引用可用于补查。导入接口没有问题或标准答案参数。

提问后，程序先查段落，再回到同一版手册的相关条节核对条件、步骤和例外。默认每题最多调用本机模型两次。答案卡引用已保存的原句，未能核实全部条件时可以保留候选原文供查阅。点击编号可打开对应版本和原页。开发集的引用覆盖情况见文末验证记录。

## 本机环境

本项目 PC 环境使用 Python 3.13、根目录 `requirements.txt` 的依赖、带 Tk 的 Python 和 PyMuPDF。BGE-small-zh-v1.5 的本地目录应有 `onnx/model.onnx` 和 `tokenizer.json`。换电脑时用 `--bge-dir` 或环境变量 `SAG2_BGE_MODEL_DIR` 指定该目录。默认用本机 Ollama 中的 `qwen2.5:7b` 核对答案，也可给 `desktop` 或 `ask` 配置 `--model` 和对应的 `--tokenizer`。程序使用回环地址，只调用已安装的模型。导入、搜索原文和打开原件可以独立于 Ollama 使用。

## 命令行

```powershell
python -m v2_pipeline.manual_library ingest "D:\手册\操作手册.pdf" --doc-key my-manual
python -m v2_pipeline.manual_library list
python -m v2_pipeline.manual_library search "现场想查的事项" --doc-key my-manual
python -m v2_pipeline.manual_library ask --doc-key my-manual
python -m v2_pipeline.manual_library show "从查询结果复制的 article_id" --open
```

用同一个 `--doc-key` 导入修订版，即可切换默认查询的版本。已发表的旧依据编号仍能打开旧版。原件和模型均相同时重复导入会复用快照。只改一部分条文时，会在模型与抽取器相同的条件下复用其余条文的规则和向量。发布前失败时，上一版保持可查。

给 `ingest` 加 `--source-only` 可用原文段落本身建索引。指定 `ingest --model` 可为逐条规则检索构建额外的规则和术语关联。需要使用原有逐条规则检索时，给 `desktop` 或 `ask` 加 `--reader legacy`。

通过 `ingest --context-translation-dir` 或 `desktop --context-translation-dir` 可以给英语为主的原段和章标题增加中文检索文字。目录使用本机解包后的 Argos Translate 英文到简体中文模型，电脑需安装 `ctranslate2` 和 `sentencepiece`。引文文字、页码和原件仍来自导入的文件。查询使用已保存的全文索引和向量。

程序接口可在子命令前加 `--json` 读取结构化结果，或用 `--library 目录` 选用独立资料库。连续提问时每行一个问题。直接搜索可查看相关原文，问答额外要求引用能支撑所问事项。

## 验证记录

[首次对照](verification/2026-12-12-answer-coverage/README.md)和[复合提问与引用覆盖复核](verification/2026-12-12-coverage-review/README.md)记录了答全率、遗漏和反例。这些数据用于开发回归评测，不能据此推断新手册上的准确率。仓库提供验证程序与结果摘要，原始测试文档和本机运行记录未随源码分发。
