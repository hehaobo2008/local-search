#include "ls_engine.h"

#include <cstdlib>
#include <string>

namespace ls {

const char * engine_state_name(EngineState state) {
  switch (state) {
    case EngineState::kUnloaded: return "unloaded";
    case EngineState::kLoading: return "loading";
    case EngineState::kReady: return "ready";
    case EngineState::kBusy: return "busy";
    case EngineState::kFailed: return "failed";
  }
  return "unknown";
}

std::unique_ptr<IEngine> create_engine(const std::string & requested_backend) {
  std::string backend = requested_backend;
  if (backend.empty()) {
    const char * env = std::getenv("LS_ENGINE_BACKEND");
    if (env && *env) backend = env;
  }
  if (backend == "mock") {
    return create_mock_engine();
  }
#if defined(LS_WITH_LLAMA_BACKEND) && LS_WITH_LLAMA_BACKEND
  if (backend.empty() || backend == "llama") {
    return create_llama_engine();
  }
#else
  if (backend == "llama") {
    return nullptr;
  }
#endif
  return create_mock_engine();
}

}  // namespace ls