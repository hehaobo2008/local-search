# Local Search 端侧推理桥接

此处为 Local Search 的原生推理模块，位于 `harmony_native/entry/src/main/cpp/`。
用 OpenHarmony NDK 交叉编译 arm64-v8a 的 llama.cpp 推理后端，向 ArkTS 暴露
`loadModel / decideJson / streamSummary / unload / cancel / getStatus`，供检索内核
在无真机/无权重时按 Mock 先行开发，并在有设备与权重时切到真实 llama.cpp 后端。

- 推理全程本地离线，不使用云端 API

## 1. 目录结构

```
cpp/
├── CMakeLists.txt              # NAPI 库构建；LS_WITH_LLAMA_BACKEND 开关真实后端
├── include/ls_engine.h         # 引擎抽象接口 + 结果/选项结构
├── src/
│   ├── ls_text_util.h/.cpp     # 严格 JSON 解析 + 冻结决策结构/语义校验
│   ├── ls_mock_engine.cpp      # Mock 后端（确定性，无模型/无 llama.cpp）
│   ├── ls_llama_engine.cpp     # 真实 llama.cpp 后端（b12835 C API）
│   ├── ls_engine_factory.cpp   # 后端选择（mock / llama.cpp）
│   └── ls_napi_module.cpp      # NAPI 绑定：异步 work + 线程隔离 + 流式回调 + 取消/卸载
├── tests/test_mock_engine.cpp  # host 单元测试（引擎契约/JSON/GBNF/取消/生命周期）
├── tools/
│   ├── run_host_tests.py       # host 编译并运行单元测试
│   ├── build_ohos_arm64.py     # OHOS NDK 交叉编译脚本
│   └── prepare_llama_source.py # 拉取并锁定 llama.cpp 源码
├── types/liblsllama/           # ArkTS 类型声明（联调用）
└── LLAMA_SOURCE_LOCK.json      # llm.cpp 版本锁定（repo/tag/commit）
```

`third_party/llama.cpp` 与 `build-*/` 已被 `.gitignore` 忽略，不入库；权重
`*.gguf` 亦不入库。

## 2. NAPI 接口契约

导出符号使用 OHOS 标准 `napi_module_register`，模块名 `lsllama`。

| 函数 | 签名 | 说明 |
|---|---|---|
| `loadModel` | `(path: string, options?: LoadOptions) => Promise<{backend}>` | 加载本地模型；失败 reject |
| `decideJson` | `(prompt: string, gbnf: string, options?: DecideOptions) => Promise<DecideResult>` | 受 GBNF 约束的决策生成 |
| `streamSummary` | `(prompt: string, onToken: (t: string)=>void, options?: StreamOptions) => Promise<StreamResult>` | 流式总结，逐 token 回调 |
| `unload` | `() => Promise<void>` | 取消进行中任务并释放模型/上下文 |
| `cancel` | `() => void` | 请求取消当前推理 |
| `getStatus` | `() => {state, backend, loaded, busy}` | 状态查询 |

返回结构（完整见 `types/liblsllama/index.d.ts`）：

- `DecideResult`：`text, valid_json, truncated, cancelled, prompt_tokens, output_tokens, elapsed_ms, finish_reason, error`
- `StreamResult`：`text, output_tokens, cancelled, elapsed_ms, finish_reason, error`

### 2.1 线程隔离

- 所有推理（load/decide/stream/unload）经 `napi_async_work` 投递到 libuv 线程池执行，
  **不阻塞 JS 主线程**。
- 引擎为进程内单例；`state_mutex` 保证同一时刻只有一个 llama context 在运行，
  一个 context 不被并发 decode。
- `busy` 原子标志：当已有任务运行时，新的 `loadModel/decideJson/streamSummary`
  立即 reject `engine_busy`，避免排队堆积（不无限挂起）。
- `streamSummary` 通过 `napi_threadsafe_function` 把 worker 线程产生的 token 安全
  投递回 JS。

### 2.2 取消

- `cancel()` / `unload()` 将全局 `cancel` 置真。
- `decide/stream` 循环每个 token 检查 `cancel`；同时把 `cancel` 挂到
  `llama_context_params.abort_callback`，长 decode 也可被中止。
- 取消结果：`cancelled=true`、`finish_reason="cancelled"`，已生成文本保留。
- 取消**不是异常**：Promise 正常 resolve 结果对象，符合“部分结果可返回”的语义。

### 2.3 卸载

- `unload()` 先置 `cancel`，再排队等待 `state_mutex`（即等待当前推理结束后），
  释放 `llama_context` 与 `llama_model`，状态置 `unloaded`。
- 可重复调用，幂等安全；卸载后 `decideJson/streamSummary` reject `model_not_loaded`。

### 2.4 错误行为

| 场景 | 表现 |
|---|---|
| 未加载模型即推理 | reject `model_not_loaded` |
| 模型路径为空 / 加载失败 | `loadModel` reject `load_failed` |
| GBNF 语法非法（llama 后端） | `decideJson` reject `decide_failed: invalid_gbnf` |
| Prompt 超过上下文预算 | reject `decide_failed: prompt_too_long` |
| 输出被生成预算截断 | **resolve**，`truncated=true, valid_json=false, finish_reason="length"` |
| 输出结构不合 GBNF/语义 | **resolve**，`valid_json=false, error=<原因>` |
| 并发调用 | reject `engine_busy` |

原则：**基础设施错误走 reject；业务性结果（截断/非法 JSON/取消）走 resolve**，
由上层依据 `valid_json/truncated/cancelled` 决策。

## 3. 冻结契约对齐

`src/ls_text_util.cpp` 实现严格 JSON 解析与决策运行时校验，对齐
`contracts/sag2_decision.gbnf` 注释中 “Runtime MUST additionally enforce” 各条：

- 顶层键齐全：`status / selected_ids / roles / bridge_query / missing_aspect`
- `status ∈ {COMPLETE, NEED_HOP, PARTIAL, NO_SUPPORT}`
- `selected_ids` 元素匹配 `^S[1-9][0-9]?$`，无重复
- `roles` 键匹配 source-id 且 ∈ `selected_ids`
- `NEED_HOP` 必须非空 `bridge_query`；`PARTIAL` 必须非空 `missing_aspect`
- **截断输出必被拒绝**：`truncated=true` 时 `valid_json` 恒为 false

`decideJson` 的生成预算**硬上限为 49 token**（`kDecisionHardCapTokens`，严格 < 50）：
默认即 49；上层可传更小的 `max_tokens` 下调，但超过 49 一律被 clamp 到 49，从生成源头
保证决策输出 < 50 token。`token_budget`（默认 50）作为验收双保险，输出超过其值时仍标记
`truncated`。`streamSummary` 不受此上限影响。真实 token 计数由 llama.cpp 实际 Qwen 分词给出
（`prompt_tokens/output_tokens`）。

## 4. 后端选择

`create_engine(backend)`：

- `"mock"`：确定性 Mock，无需模型/llama.cpp，供检索内核先行联调。
- `"llama"`：真实 llama.cpp 后端；未开启 `LS_WITH_LLAMA_BACKEND` 时返回不可用。
- 空：优先环境变量 `LS_ENGINE_BACKEND`，否则若编译了 llama 后端则用 llama，否则 mock。

Mock 额外环境变量（仅测试用）：`LS_MOCK_TOKEN_DELAY_MS`、`LS_MOCK_BYTES_PER_TOKEN`、
`LS_MOCK_FORCE_TRUNCATE`、`LS_MOCK_FAIL_LOAD`。

## 5. 构建与测试

### 5.1 host 单元测试（无需设备/模型）

```bash
python tools/run_host_tests.py
```

### 5.2 OHOS 交叉编译（mock 后端，最简可链接产物）

```bash
python tools/build_ohos_arm64.py            # 产出 build-ohos-arm64/liblsllama.so
```

### 5.3 OHOS 交叉编译（含真实 llama.cpp，静态链接）

```bash
python tools/prepare_llama_source.py        # 拉取并锁定 llama.cpp（默认 b12835）
python tools/build_ohos_arm64.py --with_llama --build_dir build-ohos-arm64-llama
```

编译前配置环境变量 OHOS_SDK_ROOT，或通过 --sdk_root 指定 SDK 目录。

- OpenHarmony SDK：`OHOS_SDK_ROOT`
- clang：`native/llvm/bin/clang++.exe`，Clang 15.0.4（OHOS）
- CMake 3.28.2 / Ninja：`native/build-tools/cmake/bin/`
- toolchain：`native/build/cmake/ohos.toolchain.cmake`，`OHOS_ARCH=arm64-v8a`，`OHOS_STL=c++_shared`
- 目标 CPU 特性：`-march=armv8.2-a+fp16+dotprod`（NEON + fp16 + dotprod）
- 平台适配：`_GNU_SOURCE`；`ggml-cpu` 定义 `__ANDROID__` 以在 OHOS musl 下走
  `sched_setaffinity`（sysroot 有声明，无 `pthread_setaffinity_np`）

llama.cpp 版本见 `LLAMA_SOURCE_LOCK.json`。


## 6. 验证

主机模拟测试覆盖模型生命周期、输出格式和取消操作。它不加载真机权重。手机端用到的模型配置见[模型规格](../ets/services/ModelRuntimeProfile.ets)，实际判定格式见[输出约束](../resources/rawfile/offline/sag2_decision.gbnf)。

[返回鸿蒙端构建说明](../../../../README.md)
