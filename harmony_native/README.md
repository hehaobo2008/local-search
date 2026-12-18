# Local Search 鸿蒙端

在资料库里选定离线包，输入问题，点结果卡上的引文查看对应版本的原页。没有直接依据时，界面会提示缺证。核对超时仍可阅读检索到的段落。

## 构建

1. 用 DevEco Studio 打开本目录，准备兼容 API 24 的 HarmonyOS SDK。请使用自己的调试签名。
2. 按[检索模型清单](entry/src/main/resources/rawfile/embedding/model-manifest.json)转换并核对 `bge-small-zh.ms`，将其放到清单所在目录。
3. 当前构建启用了 llama.cpp。在仓库根目录执行下列命令准备依赖，然后同步并构建应用。

~~~sh
python harmony_native/entry/src/main/cpp/tools/prepare_llama_source.py
~~~

[原生模块](entry/src/main/cpp/README.md)提供编译参数和主机模拟测试。应用用[模型配置](entry/src/main/ets/services/ModelRuntimeProfile.ets)检查文件长度和 SHA-256。默认模型为专项微调的 Qwen3 1.7B，备用配置为 4B。其他同名模型的文件摘要可能不同。

## 资料与模型

通过资料库导入兼容的 `.lsbundle` 和匹配的 GGUF 模型。切换包后，以界面上选中的文档为准。离线包的条目数量与个人资料库的文件数量分别统计。

[格式说明](../contracts/mobile_corpus_package.md)介绍索引、父块和物理页位置的校验。[导出工具](../v2_pipeline/builder/export_mobile_corpus.py)要求电脑端工作树处于指定提交 `a583e91`。公开主分支不包含那份工作树，已有兼容资料包可以直接导入。

[查看手机实测及超时行为](../docs/EVALUATION.md#鸿蒙端实测)
