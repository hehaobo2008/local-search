#ifndef LS_ENGINE_H
#define LS_ENGINE_H

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace ls {

enum class EngineState {
  kUnloaded = 0,
  kLoading = 1,
  kReady = 2,
  kBusy = 3,
  kFailed = 4,
};

const char * engine_state_name(EngineState state);

struct LoadOptions {
  int32_t n_ctx = 4096;
  int32_t n_threads = 4;
  int32_t n_batch = 512;
  int32_t n_gpu_layers = 0;
  bool use_mmap = true;
  bool use_mlock = false;
  bool kv_cache_q8 = false;
  bool use_extra_buffers = true;
  int32_t seed = -1;
};

constexpr int32_t kDecisionHardCapTokens = 49;

struct DecideOptions {
  int32_t max_tokens = kDecisionHardCapTokens;
  int32_t token_budget = 50;
  float temperature = 0.0f;
  bool enforce_json = true;
};

struct DecideResult {
  std::string text;
  bool valid_json = false;
  bool truncated = false;
  bool cancelled = false;
  int32_t prompt_tokens = 0;
  int32_t output_tokens = 0;
  int64_t first_token_ms = -1;
  int64_t elapsed_ms = 0;
  std::string finish_reason;
  std::string error;
};

struct StreamOptions {
  int32_t max_tokens = 512;
  float temperature = 0.0f;
};

using TokenCallback = std::function<void(const std::string &)>;

struct StreamResult {
  std::string text;
  int32_t output_tokens = 0;
  bool cancelled = false;
  int64_t elapsed_ms = 0;
  std::string finish_reason;
  std::string error;
};

class IEngine {
 public:
  virtual ~IEngine() = default;
  virtual bool load(const std::string & model_path, const LoadOptions & opts, std::string * err) = 0;
  virtual DecideResult decide(const std::string & prompt, const std::string & gbnf,
                              const DecideOptions & opts, std::atomic<bool> * cancel) = 0;
  virtual StreamResult stream(const std::string & prompt, const StreamOptions & opts,
                              const TokenCallback & on_token, std::atomic<bool> * cancel) = 0;
  virtual void unload() = 0;
  virtual bool loaded() const = 0;
  virtual const char * backend_name() const = 0;
};

std::unique_ptr<IEngine> create_mock_engine();

#if defined(LS_WITH_LLAMA_BACKEND) && LS_WITH_LLAMA_BACKEND
std::unique_ptr<IEngine> create_llama_engine();
#endif

std::unique_ptr<IEngine> create_engine(const std::string & requested_backend);

}  // namespace ls

#endif  // LS_ENGINE_H
