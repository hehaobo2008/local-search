# Local Search 鸿蒙端侧原型

用自然语言查找规范性文档里的条款，打开相关原文和出处。此快照保留 ArkUI 搜索、结果卡片和原文页。内置 12 条公开样例，搜索在手机本地执行，不依赖电脑转发或云推理。

技术栈：HarmonyOS、ArkTS、ArkUI、MindSpore Lite（CPU）、BGE-small-zh-v1.5、BM25、RRF。词表、模型来源及许可证在 entry/src/main/resources/rawfile/embedding；样例的来源随条款记录保留。第三方前端依赖的声明与许可随资源保留。手机权重 bge-small-zh.ms 未放入 Git；编译端侧语义检索前需按同目录 model-manifest.json 的版本、转换配置和 SHA-256 准备权重，再放回 embedding 目录。

用 DevEco Studio 打开本目录，准备 API 24 兼容的 HarmonyOS SDK 并同步项目。真机调试用自己的调试签名。未包含本机 SDK 路径、签名、签名包或设备记录。此目录是现有原型源码快照，不等于应用市场当前发布包；完整手机端验收和端到端计时另行进行。

本次未实现讨论中的跨条款答案组、补证实验或 LLM 总结。