# Local Search 鸿蒙端

手机端用 ArkUI 展示结果卡、条款和原文页。可以使用随仓库提供的 12 条公开样例，也可以导入兼容的 .lsbundle 离线资料包。端侧检索结合 BM25 和 BGE，模型推理使用本地资源。

## 构建准备

1. 用 DevEco Studio 打开本目录，安装兼容 API 24 的 HarmonyOS SDK。项目未配置个人签名，真机调试时请使用自己的签名。
2. 按[模型清单](entry/src/main/resources/rawfile/embedding/model-manifest.json)准备 bge-small-zh.ms，核对 SHA-256 后放入清单所在的 embedding 目录。
3. 当前原生构建开启了 llama.cpp 后端。从仓库根目录运行下面的准备脚本，按[原生模块说明](entry/src/main/cpp/README.md)核对版本，再同步并构建工程。

~~~sh
python harmony_native/entry/src/main/cpp/tools/prepare_llama_source.py
~~~

可导入的 GGUF 模型规格见[运行配置](entry/src/main/ets/services/ModelRuntimeProfile.ets)。权重、签名文件、设备调试记录和本机 SDK 路径未提交。主机模拟测试不能替代真机验证。

## 离线资料包

[格式说明](../contracts/mobile_corpus_package.md)记录了索引、父块、物理页位置与向量的校验条件。仓库保留了[旧版导出器](../v2_pipeline/builder/export_mobile_corpus.py)供核对格式。它会验证原始电脑端工作树的提交 a583e91，当前公开主分支不包含那份工作树。使用已有的兼容资料包无需运行导出器。
