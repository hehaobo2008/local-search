# 运行 Local Search

[首页](../README.md) · [鸿蒙构建](../harmony_native/README.md) · [测试结果](EVALUATION.md)

## 在电脑上查自己的手册

准备带 Tk 的 Python 3.13 和独立虚拟环境。在终端运行以下命令。

~~~sh
git clone https://github.com/hehaobo2008/local-search.git
cd local-search
python -m pip install -r requirements.txt
python -m v2_pipeline.manual_library --help
~~~

准备 [BGE 检索模型](bge-small-zh-v1.5-MODEL_MANIFEST.json)。模型目录包含 `onnx/model.onnx` 和 `tokenizer.json`。下面的例子把模型放在仓库内被 Git 忽略的 `work/models` 下。

~~~sh
python -m v2_pipeline.manual_library --bge-dir work/models/bge-small-zh-v1.5 desktop
~~~

在窗口中选择一份有文字层的 PDF，完成导入后输入问题。点击结果里的引文编号，检查原页上的表头、限定词和上下文。也可以将模型目录设为环境变量 `SAG2_BGE_MODEL_DIR`，再用下列命令操作。

~~~sh
python -m v2_pipeline.manual_library ingest manual.pdf --doc-key handbook
python -m v2_pipeline.manual_library list
python -m v2_pipeline.manual_library search "审核没有通过时由谁修改？" --doc-key handbook
~~~

将 `manual.pdf` 换成本机文件。问答核对默认调用本机 Ollama 的 `qwen2.5:7b`。只检索和阅读原文时无需启动 Ollama。[手册库说明](../v2_pipeline/manual_library/README.md)还介绍了版本管理和双语检索配置。

## 在鸿蒙手机上查资料包

按[鸿蒙说明](../harmony_native/README.md)准备 SDK、模型和调试签名。在资料库选择兼容的 `.lsbundle`，等校验完成后选中它，再输入问题。核对结果卡上的版本和来源，点引文查看对应页面。

## 本地测试

在仓库根目录执行。最后一条需要支持 C++17 的编译器。缺少专用测试语料、模型或实验记录时，依赖这些文件的测试会跳过。

~~~sh
python -m unittest discover -s v2_pipeline/manual_library/tests
python -m unittest discover -s v2_pipeline/five_label/tests
python -m unittest discover -s v2_pipeline/builder/tests
python -m unittest discover -s v2_pipeline/eval/tests
python -m unittest discover -s harmony_native/entry/src/main/ets/services/__tests__
python harmony_native/entry/src/main/cpp/tools/run_host_tests.py
~~~
