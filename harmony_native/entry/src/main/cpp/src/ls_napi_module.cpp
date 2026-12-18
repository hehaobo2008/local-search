#include "ls_engine.h"

#include "napi/native_api.h"

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <memory>
#include <mutex>
#include <string>
#include <sys/resource.h>
#include <unistd.h>

namespace {

using ls::DecideOptions;
using ls::DecideResult;
using ls::EngineState;
using ls::IEngine;
using ls::LoadOptions;
using ls::StreamOptions;
using ls::StreamResult;

struct Runtime {
  std::mutex state_mutex;
  std::unique_ptr<IEngine> engine;
  std::atomic<bool> busy{false};
  std::atomic<bool> cancel{false};
  EngineState state = EngineState::kUnloaded;
};

Runtime g_rt;

bool get_string(napi_env env, napi_value v, std::string * out) {
  napi_valuetype t;
  if (napi_typeof(env, v, &t) != napi_ok || t != napi_string) return false;
  size_t len = 0;
  if (napi_get_value_string_utf8(env, v, nullptr, 0, &len) != napi_ok) return false;
  out->resize(len + 1);
  size_t copied = 0;
  if (napi_get_value_string_utf8(env, v, &(*out)[0], len + 1, &copied) != napi_ok) return false;
  out->resize(copied);
  return true;
}

bool get_prop_int(napi_env env, napi_value obj, const char * key, int32_t * out) {
  napi_value v;
  napi_valuetype t;
  if (napi_get_named_property(env, obj, key, &v) != napi_ok) return false;
  if (napi_typeof(env, v, &t) != napi_ok || t != napi_number) return false;
  return napi_get_value_int32(env, v, out) == napi_ok;
}

bool get_prop_double(napi_env env, napi_value obj, const char * key, double * out) {
  napi_value v;
  napi_valuetype t;
  if (napi_get_named_property(env, obj, key, &v) != napi_ok) return false;
  if (napi_typeof(env, v, &t) != napi_ok || t != napi_number) return false;
  return napi_get_value_double(env, v, out) == napi_ok;
}

bool get_prop_bool(napi_env env, napi_value obj, const char * key, bool * out) {
  napi_value v;
  napi_valuetype t;
  if (napi_get_named_property(env, obj, key, &v) != napi_ok) return false;
  if (napi_typeof(env, v, &t) != napi_ok || t != napi_boolean) return false;
  return napi_get_value_bool(env, v, out) == napi_ok;
}

bool is_object(napi_env env, napi_value v) {
  napi_valuetype t;
  if (napi_typeof(env, v, &t) != napi_ok) return false;
  return t == napi_object;
}

void parse_load_options(napi_env env, napi_value obj, LoadOptions * o) {
  if (!is_object(env, obj)) return;
  int32_t i = 0;
  if (get_prop_int(env, obj, "n_ctx", &i)) o->n_ctx = i;
  if (get_prop_int(env, obj, "n_threads", &i)) o->n_threads = i;
  if (get_prop_int(env, obj, "n_batch", &i)) o->n_batch = i;
  if (get_prop_int(env, obj, "n_gpu_layers", &i)) o->n_gpu_layers = i;
  if (get_prop_int(env, obj, "seed", &i)) o->seed = i;
  bool b = false;
  if (get_prop_bool(env, obj, "use_mmap", &b)) o->use_mmap = b;
  if (get_prop_bool(env, obj, "use_mlock", &b)) o->use_mlock = b;
  if (get_prop_bool(env, obj, "kv_cache_q8", &b)) o->kv_cache_q8 = b;
  if (get_prop_bool(env, obj, "use_extra_buffers", &b)) o->use_extra_buffers = b;
}

void parse_decide_options(napi_env env, napi_value obj, DecideOptions * o) {
  if (!is_object(env, obj)) return;
  int32_t i = 0;
  if (get_prop_int(env, obj, "max_tokens", &i)) o->max_tokens = i;
  if (get_prop_int(env, obj, "token_budget", &i)) o->token_budget = i;
  double d = 0.0;
  if (get_prop_double(env, obj, "temperature", &d)) o->temperature = static_cast<float>(d);
  bool b = false;
  if (get_prop_bool(env, obj, "enforce_json", &b)) o->enforce_json = b;
}

void parse_stream_options(napi_env env, napi_value obj, StreamOptions * o) {
  if (!is_object(env, obj)) return;
  int32_t i = 0;
  if (get_prop_int(env, obj, "max_tokens", &i)) o->max_tokens = i;
  double d = 0.0;
  if (get_prop_double(env, obj, "temperature", &d)) o->temperature = static_cast<float>(d);
}

napi_value make_string(napi_env env, const std::string & s) {
  napi_value v = nullptr;
  napi_create_string_utf8(env, s.c_str(), s.size(), &v);
  return v;
}

void set_string(napi_env env, napi_value obj, const char * key, const std::string & s) {
  napi_set_named_property(env, obj, key, make_string(env, s));
}

void set_bool(napi_env env, napi_value obj, const char * key, bool b) {
  napi_value v = nullptr;
  napi_get_boolean(env, b, &v);
  napi_set_named_property(env, obj, key, v);
}

void set_int(napi_env env, napi_value obj, const char * key, int32_t i) {
  napi_value v = nullptr;
  napi_create_int32(env, i, &v);
  napi_set_named_property(env, obj, key, v);
}

void set_int64(napi_env env, napi_value obj, const char * key, int64_t i) {
  napi_value v = nullptr;
  napi_create_int64(env, i, &v);
  napi_set_named_property(env, obj, key, v);
}

napi_value make_error(napi_env env, const char * code, const std::string & msg) {
  napi_value c = nullptr;
  napi_value m = nullptr;
  napi_create_string_utf8(env, code, NAPI_AUTO_LENGTH, &c);
  napi_create_string_utf8(env, msg.c_str(), msg.size(), &m);
  napi_value err = nullptr;
  napi_create_error(env, c, m, &err);
  return err;
}

void reject_msg(napi_env env, napi_deferred deferred, const char * code, const std::string & msg) {
  napi_reject_deferred(env, deferred, make_error(env, code, msg));
}

IEngine * acquire_engine_locked(const std::string & backend, std::string * err) {
  if (g_rt.engine && g_rt.engine->loaded()) {
    return g_rt.engine.get();
  }
  g_rt.engine = ls::create_engine(backend);
  if (!g_rt.engine) {
    if (err) *err = "backend_unavailable";
    return nullptr;
  }
  return g_rt.engine.get();
}

struct LoadWork {
  napi_deferred deferred = nullptr;
  napi_async_work work = nullptr;
  std::string path;
  std::string backend;
  LoadOptions opts;
  std::string err;
  bool evict_file_cache = false;
  int32_t cache_advice_result = -1;
  int64_t elapsed_ms = -1;
  bool ok = false;
};

void ExecuteLoad(napi_env, void * data) {
  auto * w = static_cast<LoadWork *>(data);
  std::lock_guard<std::mutex> lock(g_rt.state_mutex);
  g_rt.state = EngineState::kLoading;
  if (g_rt.engine) {
    g_rt.engine->unload();
    g_rt.engine.reset();
  }
  g_rt.engine = ls::create_engine(w->backend);
  if (!g_rt.engine) {
    w->err = "backend_unavailable";
    w->ok = false;
    g_rt.state = EngineState::kFailed;
    return;
  }
  if (w->evict_file_cache) {
    const int fd = open(w->path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
      w->cache_advice_result = errno;
    } else {
      w->cache_advice_result = posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
      close(fd);
    }
  }
  const auto started = std::chrono::steady_clock::now();
  w->ok = g_rt.engine->load(w->path, w->opts, &w->err);
  w->elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now() - started).count();
  g_rt.state = w->ok ? EngineState::kReady : EngineState::kFailed;
}

void CompleteLoad(napi_env env, napi_status status, void * data) {
  auto * w = static_cast<LoadWork *>(data);
  // An ArkTS await continuation can call the engine as soon as the promise settles.
  g_rt.busy.store(false);
  if (status != napi_ok) {
    reject_msg(env, w->deferred, "async_failed", "load_work_failed");
  } else if (w->ok) {
    napi_value res = nullptr;
    napi_create_object(env, &res);
    set_string(env, res, "backend", g_rt.engine ? g_rt.engine->backend_name() : "unknown");
    set_int64(env, res, "elapsed_ms", w->elapsed_ms);
    set_int(env, res, "cache_advice_result", w->cache_advice_result);
    napi_resolve_deferred(env, w->deferred, res);
  } else {
    reject_msg(env, w->deferred, "load_failed", w->err);
  }
  napi_delete_async_work(env, w->work);
  delete w;
}

napi_value LoadModel(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2] = {nullptr, nullptr};
  napi_get_cb_info(env, info, &argc, args, nullptr, nullptr);
  napi_value promise = nullptr;
  napi_deferred deferred = nullptr;
  napi_create_promise(env, &deferred, &promise);
  auto * w = new LoadWork();
  w->deferred = deferred;
  if (argc < 1 || !get_string(env, args[0], &w->path)) {
    reject_msg(env, deferred, "invalid_argument", "loadModel(path) requires a string path");
    delete w;
    return promise;
  }
  if (argc >= 2 && is_object(env, args[1])) {
    std::string backend;
    napi_value bv = nullptr;
    if (napi_get_named_property(env, args[1], "backend", &bv) == napi_ok && get_string(env, bv, &backend)) {
      w->backend = backend;
    }
    parse_load_options(env, args[1], &w->opts);
    get_prop_bool(env, args[1], "evict_file_cache", &w->evict_file_cache);
  }
  bool expected = false;
  if (!g_rt.busy.compare_exchange_strong(expected, true)) {
    reject_msg(env, deferred, "engine_busy", "another task is running");
    delete w;
    return promise;
  }
  napi_value name = make_string(env, "lsllama.loadModel");
  napi_create_async_work(env, nullptr, name, ExecuteLoad, CompleteLoad, w, &w->work);
  napi_queue_async_work(env, w->work);
  return promise;
}

struct DecideWork {
  napi_deferred deferred = nullptr;
  napi_async_work work = nullptr;
  std::string prompt;
  std::string gbnf;
  DecideOptions opts;
  DecideResult result;
  bool fatal = false;
  std::string fatal_err;
};

void ExecuteDecide(napi_env, void * data) {
  auto * w = static_cast<DecideWork *>(data);
  std::lock_guard<std::mutex> lock(g_rt.state_mutex);
  if (!g_rt.engine || !g_rt.engine->loaded()) {
    w->fatal = true;
    w->fatal_err = "model_not_loaded";
    return;
  }
  w->result = g_rt.engine->decide(w->prompt, w->gbnf, w->opts, &g_rt.cancel);
  if (w->result.finish_reason == "error" && w->result.text.empty() &&
      w->result.error != "invalid_json" && !w->result.valid_json) {
    if (w->result.error == "tokenize_failed" || w->result.error == "prompt_too_long" ||
        w->result.error == "invalid_gbnf" || w->result.error == "prompt_decode_failed") {
      w->fatal = true;
      w->fatal_err = w->result.error;
    }
  }
}

void CompleteDecide(napi_env env, napi_status status, void * data) {
  auto * w = static_cast<DecideWork *>(data);
  g_rt.busy.store(false);
  if (status != napi_ok) {
    reject_msg(env, w->deferred, "async_failed", "decide_work_failed");
  } else if (w->fatal) {
    reject_msg(env, w->deferred, "decide_failed", w->fatal_err);
  } else {
    napi_value res = nullptr;
    napi_create_object(env, &res);
    set_string(env, res, "text", w->result.text);
    set_bool(env, res, "valid_json", w->result.valid_json);
    set_bool(env, res, "truncated", w->result.truncated);
    set_bool(env, res, "cancelled", w->result.cancelled);
    set_int(env, res, "prompt_tokens", w->result.prompt_tokens);
    set_int(env, res, "output_tokens", w->result.output_tokens);
    set_int64(env, res, "first_token_ms", w->result.first_token_ms);
    set_int64(env, res, "elapsed_ms", w->result.elapsed_ms);
    set_string(env, res, "finish_reason", w->result.finish_reason);
    set_string(env, res, "error", w->result.error);
    napi_resolve_deferred(env, w->deferred, res);
  }
  napi_delete_async_work(env, w->work);
  delete w;
}

napi_value DecideJson(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value args[3] = {nullptr, nullptr, nullptr};
  napi_get_cb_info(env, info, &argc, args, nullptr, nullptr);
  napi_value promise = nullptr;
  napi_deferred deferred = nullptr;
  napi_create_promise(env, &deferred, &promise);
  auto * w = new DecideWork();
  w->deferred = deferred;
  if (argc < 1 || !get_string(env, args[0], &w->prompt)) {
    reject_msg(env, deferred, "invalid_argument", "decideJson(prompt, gbnf) requires a string prompt");
    delete w;
    return promise;
  }
  if (argc >= 2) get_string(env, args[1], &w->gbnf);
  if (argc >= 3) parse_decide_options(env, args[2], &w->opts);
  bool expected = false;
  if (!g_rt.busy.compare_exchange_strong(expected, true)) {
    reject_msg(env, deferred, "engine_busy", "another task is running");
    delete w;
    return promise;
  }
  g_rt.cancel.store(false);
  napi_value name = make_string(env, "lsllama.decideJson");
  napi_create_async_work(env, nullptr, name, ExecuteDecide, CompleteDecide, w, &w->work);
  napi_queue_async_work(env, w->work);
  return promise;
}

struct StreamWork {
  napi_deferred deferred = nullptr;
  napi_async_work work = nullptr;
  napi_threadsafe_function tsfn = nullptr;
  std::string prompt;
  StreamOptions opts;
  StreamResult result;
  bool fatal = false;
  std::string fatal_err;
};

void CallJsToken(napi_env env, napi_value js_cb, void *, void * data) {
  std::unique_ptr<std::string> token(static_cast<std::string *>(data));
  if (env == nullptr || js_cb == nullptr) return;
  napi_value str = make_string(env, *token);
  napi_value undefined = nullptr;
  napi_get_undefined(env, &undefined);
  napi_call_function(env, undefined, js_cb, 1, &str, nullptr);
}

void ExecuteStream(napi_env, void * data) {
  auto * w = static_cast<StreamWork *>(data);
  std::lock_guard<std::mutex> lock(g_rt.state_mutex);
  if (!g_rt.engine || !g_rt.engine->loaded()) {
    w->fatal = true;
    w->fatal_err = "model_not_loaded";
    napi_release_threadsafe_function(w->tsfn, napi_tsfn_release);
    return;
  }
  auto emit = [w](const std::string & token) {
    auto * copy = new std::string(token);
    napi_status st = napi_call_threadsafe_function(w->tsfn, copy, napi_tsfn_blocking);
    if (st != napi_ok) delete copy;
  };
  w->result = g_rt.engine->stream(w->prompt, w->opts, emit, &g_rt.cancel);
  if (!w->result.error.empty() &&
      (w->result.error == "tokenize_failed" || w->result.error == "prompt_too_long" ||
       w->result.error == "prompt_decode_failed")) {
    w->fatal = true;
    w->fatal_err = w->result.error;
  }
  napi_release_threadsafe_function(w->tsfn, napi_tsfn_release);
}

void CompleteStream(napi_env env, napi_status status, void * data) {
  auto * w = static_cast<StreamWork *>(data);
  g_rt.busy.store(false);
  if (status != napi_ok) {
    reject_msg(env, w->deferred, "async_failed", "stream_work_failed");
  } else if (w->fatal) {
    reject_msg(env, w->deferred, "stream_failed", w->fatal_err);
  } else {
    napi_value res = nullptr;
    napi_create_object(env, &res);
    set_string(env, res, "text", w->result.text);
    set_int(env, res, "output_tokens", w->result.output_tokens);
    set_bool(env, res, "cancelled", w->result.cancelled);
    set_int64(env, res, "elapsed_ms", w->result.elapsed_ms);
    set_string(env, res, "finish_reason", w->result.finish_reason);
    set_string(env, res, "error", w->result.error);
    napi_resolve_deferred(env, w->deferred, res);
  }
  napi_delete_async_work(env, w->work);
  delete w;
}

napi_value StreamSummary(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value args[3] = {nullptr, nullptr, nullptr};
  napi_get_cb_info(env, info, &argc, args, nullptr, nullptr);
  napi_value promise = nullptr;
  napi_deferred deferred = nullptr;
  napi_create_promise(env, &deferred, &promise);
  auto * w = new StreamWork();
  w->deferred = deferred;
  napi_valuetype cb_type = napi_undefined;
  if (argc < 2 || !get_string(env, args[0], &w->prompt) ||
      napi_typeof(env, args[1], &cb_type) != napi_ok || cb_type != napi_function) {
    reject_msg(env, deferred, "invalid_argument",
               "streamSummary(prompt, onToken) requires a string and a function");
    delete w;
    return promise;
  }
  if (argc >= 3) parse_stream_options(env, args[2], &w->opts);
  bool expected = false;
  if (!g_rt.busy.compare_exchange_strong(expected, true)) {
    reject_msg(env, deferred, "engine_busy", "another task is running");
    delete w;
    return promise;
  }
  g_rt.cancel.store(false);
  napi_value resource_name = make_string(env, "lsllama.streamSummary");
  napi_status st = napi_create_threadsafe_function(env, args[1], nullptr, resource_name, 0, 1,
                                                   w, nullptr, nullptr, CallJsToken, &w->tsfn);
  if (st != napi_ok || w->tsfn == nullptr) {
    g_rt.busy.store(false);
    reject_msg(env, deferred, "threadsafe_function_failed", "cannot create threadsafe function");
    delete w;
    return promise;
  }
  napi_create_async_work(env, nullptr, resource_name, ExecuteStream, CompleteStream, w, &w->work);
  napi_queue_async_work(env, w->work);
  return promise;
}

struct UnloadWork {
  napi_deferred deferred = nullptr;
  napi_async_work work = nullptr;
};

void ExecuteUnload(napi_env, void * data) {
  auto * w = static_cast<UnloadWork *>(data);
  std::lock_guard<std::mutex> lock(g_rt.state_mutex);
  if (g_rt.engine) {
    g_rt.engine->unload();
  }
  g_rt.state = EngineState::kUnloaded;
  (void)w;
}

void CompleteUnload(napi_env env, napi_status status, void * data) {
  auto * w = static_cast<UnloadWork *>(data);
  if (status == napi_ok) {
    napi_value undefined = nullptr;
    napi_get_undefined(env, &undefined);
    napi_resolve_deferred(env, w->deferred, undefined);
  } else {
    reject_msg(env, w->deferred, "async_failed", "unload_work_failed");
  }
  napi_delete_async_work(env, w->work);
  delete w;
}

napi_value Unload(napi_env env, napi_callback_info) {
  napi_value promise = nullptr;
  napi_deferred deferred = nullptr;
  napi_create_promise(env, &deferred, &promise);
  auto * w = new UnloadWork();
  w->deferred = deferred;
  g_rt.cancel.store(true);
  napi_value name = make_string(env, "lsllama.unload");
  napi_create_async_work(env, nullptr, name, ExecuteUnload, CompleteUnload, w, &w->work);
  napi_queue_async_work(env, w->work);
  return promise;
}

napi_value Cancel(napi_env env, napi_callback_info) {
  g_rt.cancel.store(true);
  napi_value undefined = nullptr;
  napi_get_undefined(env, &undefined);
  return undefined;
}

napi_value GetStatus(napi_env env, napi_callback_info) {
  napi_value res = nullptr;
  napi_create_object(env, &res);
  EngineState st = g_rt.state;
  if (g_rt.busy.load()) {
    st = EngineState::kBusy;
  } else if (g_rt.engine && g_rt.engine->loaded()) {
    st = EngineState::kReady;
  }
  set_string(env, res, "state", ls::engine_state_name(st));
  set_string(env, res, "backend", g_rt.engine ? g_rt.engine->backend_name() : "none");
  set_bool(env, res, "loaded", g_rt.engine && g_rt.engine->loaded());
  set_bool(env, res, "busy", g_rt.busy.load());
  return res;
}

napi_value GetProcessMemory(napi_env env, napi_callback_info) {
  napi_value res = nullptr;
  napi_create_object(env, &res);
  std::ifstream status("/proc/self/status");
  std::string line;
  long long rss = -1, peak = -1;
  while (std::getline(status, line)) {
    if (std::sscanf(line.c_str(), "VmRSS: %lld kB", &rss) == 1) continue;
    if (std::sscanf(line.c_str(), "VmHWM: %lld kB", &peak) == 1) continue;
  }
  if (peak < 0) {
    struct rusage usage {};
    if (getrusage(RUSAGE_SELF, &usage) == 0) peak = usage.ru_maxrss;
  }
  set_int64(env, res, "rss_kib", rss);
  set_int64(env, res, "peak_rss_kib", peak);
  return res;
}

napi_value Init(napi_env env, napi_value exports) {
  napi_property_descriptor desc[] = {
      {"loadModel", nullptr, LoadModel, nullptr, nullptr, nullptr, napi_default, nullptr},
      {"decideJson", nullptr, DecideJson, nullptr, nullptr, nullptr, napi_default, nullptr},
      {"streamSummary", nullptr, StreamSummary, nullptr, nullptr, nullptr, napi_default, nullptr},
      {"unload", nullptr, Unload, nullptr, nullptr, nullptr, napi_default, nullptr},
      {"cancel", nullptr, Cancel, nullptr, nullptr, nullptr, napi_default, nullptr},
      {"getStatus", nullptr, GetStatus, nullptr, nullptr, nullptr, napi_default, nullptr},
      {"getProcessMemory", nullptr, GetProcessMemory, nullptr, nullptr, nullptr, napi_default, nullptr},
  };
  napi_define_properties(env, exports, sizeof(desc) / sizeof(desc[0]), desc);
  return exports;
}

napi_module g_module = {
    1,
    0,
    nullptr,
    Init,
    "lsllama",
    nullptr,
    {0},
};

}  // namespace

extern "C" __attribute__((constructor)) void RegisterLsLlamaModule(void) {
  napi_module_register(&g_module);
}
