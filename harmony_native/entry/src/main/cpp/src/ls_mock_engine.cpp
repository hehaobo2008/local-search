#include "ls_engine.h"
#include "ls_text_util.h"

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <string>
#include <thread>

namespace ls {
namespace {

const char * kMockDecisionJson =
    "{\"status\":\"COMPLETE\",\"selected_ids\":[\"S1\"],"
    "\"roles\":{\"S1\":\"direct_clause\"},\"bridge_query\":\"\","
    "\"missing_aspect\":\"\"}";

const char * kMockSummary =
    "\u6839\u636e [S1] \u4ee5\u53ca\u76f8\u5173\u6761\u6b3e\uff0c"
    "\u8be5\u60c5\u5f62\u5e94\u4f9d\u636e\u89c4\u5b9a\u5904\u7406\u3002";

int env_int(const char * name, int fallback) {
  const char * v = std::getenv(name);
  if (!v || !*v) return fallback;
  return std::atoi(v);
}

bool env_flag(const char * name) {
  const char * v = std::getenv(name);
  return v && *v && std::string(v) != "0";
}

size_t utf8_chunk_end(const std::string & s, size_t start, size_t max_bytes) {
  size_t end = start;
  while (end < s.size() && (end - start) < max_bytes) {
    unsigned char c = static_cast<unsigned char>(s[end]);
    size_t adv = 1;
    if ((c & 0x80) == 0x00) adv = 1;
    else if ((c & 0xE0) == 0xC0) adv = 2;
    else if ((c & 0xF0) == 0xE0) adv = 3;
    else if ((c & 0xF8) == 0xF0) adv = 4;
    if (end + adv > s.size()) adv = 1;
    end += adv;
  }
  return end;
}

class MockEngine : public IEngine {
 public:
  bool load(const std::string & model_path, const LoadOptions &, std::string * err) override {
    if (model_path.empty()) {
      if (err) *err = "empty_model_path";
      return false;
    }
    if (env_flag("LS_MOCK_FAIL_LOAD")) {
      if (err) *err = "mock_forced_load_failure";
      return false;
    }
    loaded_ = true;
    return true;
  }

  DecideResult decide(const std::string & prompt, const std::string &, const DecideOptions & opts,
                      std::atomic<bool> * cancel) override {
    auto t0 = std::chrono::steady_clock::now();
    DecideResult r;
    if (!loaded_) {
      r.finish_reason = "error";
      r.error = "model_not_loaded";
      return r;
    }
    const std::string full = kMockDecisionJson;
    const bool force_truncate = env_flag("LS_MOCK_FORCE_TRUNCATE");
    const int delay = env_int("LS_MOCK_TOKEN_DELAY_MS", 0);
    const size_t chunk = static_cast<size_t>(env_int("LS_MOCK_BYTES_PER_TOKEN", 3));
    int32_t requested = opts.max_tokens > 0 ? opts.max_tokens : kDecisionHardCapTokens;
    if (requested > kDecisionHardCapTokens) requested = kDecisionHardCapTokens;
    const int32_t effective_max = requested;

    size_t i = 0;
    int32_t produced = 0;
    bool budget_hit = false;
    while (i < full.size()) {
      if (cancel && cancel->load()) {
        r.cancelled = true;
        r.finish_reason = "cancelled";
        break;
      }
      if (produced >= effective_max) {
        budget_hit = true;
        break;
      }
      if (force_truncate && produced >= (effective_max / 2 > 0 ? effective_max / 2 : 1)) {
        budget_hit = true;
        break;
      }
      size_t end = utf8_chunk_end(full, i, chunk);
      r.text.append(full, i, end - i);
      i = end;
      ++produced;
      if (delay > 0) std::this_thread::sleep_for(std::chrono::milliseconds(delay));
    }
    r.output_tokens = produced;
    r.prompt_tokens = approx_utf8_token_count(prompt, 3);
    if (!r.cancelled) {
      if (budget_hit && i < full.size()) {
        r.truncated = true;
        r.finish_reason = "length";
      } else {
        r.finish_reason = "stop";
      }
    }
    std::string why;
    r.valid_json = !r.truncated && !r.cancelled && validate_decision_json(r.text, &why);
    if (!r.valid_json && !why.empty() && !r.cancelled && !r.truncated) r.error = why;
    if (r.output_tokens > opts.token_budget && opts.token_budget > 0) {
      r.truncated = true;
    }
    r.elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::steady_clock::now() - t0).count();
    return r;
  }

  StreamResult stream(const std::string & prompt, const StreamOptions & opts,
                      const TokenCallback & on_token, std::atomic<bool> * cancel) override {
    auto t0 = std::chrono::steady_clock::now();
    StreamResult r;
    if (!loaded_) {
      r.finish_reason = "error";
      r.error = "model_not_loaded";
      return r;
    }
    const std::string full = kMockSummary;
    const int delay = env_int("LS_MOCK_TOKEN_DELAY_MS", 0);
    const size_t chunk = static_cast<size_t>(env_int("LS_MOCK_BYTES_PER_TOKEN", 3));
    const int32_t effective_max = opts.max_tokens > 0 ? opts.max_tokens : 1 << 20;

    size_t i = 0;
    int32_t produced = 0;
    while (i < full.size()) {
      if (cancel && cancel->load()) {
        r.cancelled = true;
        r.finish_reason = "cancelled";
        break;
      }
      if (produced >= effective_max) {
        r.finish_reason = "length";
        break;
      }
      size_t end = utf8_chunk_end(full, i, chunk);
      std::string piece = full.substr(i, end - i);
      r.text += piece;
      if (on_token) on_token(piece);
      i = end;
      ++produced;
      if (delay > 0) std::this_thread::sleep_for(std::chrono::milliseconds(delay));
    }
    if (r.finish_reason.empty()) r.finish_reason = "stop";
    r.output_tokens = produced;
    r.elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::steady_clock::now() - t0).count();
    (void)prompt;
    return r;
  }

  void unload() override { loaded_ = false; }
  bool loaded() const override { return loaded_; }
  const char * backend_name() const override { return "mock"; }

 private:
  bool loaded_ = false;
};

}  // namespace

std::unique_ptr<IEngine> create_mock_engine() { return std::make_unique<MockEngine>(); }

}  // namespace ls