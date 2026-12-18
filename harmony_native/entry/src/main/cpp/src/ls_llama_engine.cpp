#include "ls_engine.h"
#include "ls_text_util.h"

#include "llama.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <mutex>
#include <string>
#include <vector>

namespace ls {
namespace {

void ensure_backend_once() {
  static std::once_flag once;
  std::call_once(once, []() { llama_backend_init(); });
}

void quiet_log(enum ggml_log_level, const char *, void *) {}

class LlamaEngine : public IEngine {
 public:
  ~LlamaEngine() override { unload(); }

  static bool AbortCallback(void * data) {
    auto * self = static_cast<LlamaEngine *>(data);
    return self->active_cancel_ != nullptr && self->active_cancel_->load();
  }

  bool load(const std::string & model_path, const LoadOptions & opts, std::string * err) override {
    if (loaded_) {
      if (err) *err = "already_loaded";
      return false;
    }
    if (model_path.empty()) {
      if (err) *err = "empty_model_path";
      return false;
    }
    ensure_backend_once();
    static std::once_flag log_once;
    std::call_once(log_once, []() { llama_log_set(&quiet_log, nullptr); });

    llama_model_params mp = llama_model_default_params();
    mp.n_gpu_layers = opts.n_gpu_layers;
    mp.use_extra_bufts = opts.use_extra_buffers;
    if (opts.use_mmap) {
      mp.load_mode = opts.use_mlock ? LLAMA_LOAD_MODE_MMAP_MLOCK : LLAMA_LOAD_MODE_MMAP;
    } else {
      mp.load_mode = opts.use_mlock ? LLAMA_LOAD_MODE_MLOCK : LLAMA_LOAD_MODE_NONE;
    }
    model_ = llama_model_load_from_file(model_path.c_str(), mp);
    if (model_ == nullptr) {
      if (err) *err = "model_load_failed";
      return false;
    }
    vocab_ = llama_model_get_vocab(model_);
    if (vocab_ == nullptr) {
      if (err) *err = "vocab_unavailable";
      llama_model_free(model_);
      model_ = nullptr;
      return false;
    }
    llama_context_params cp = llama_context_default_params();
    cp.n_ctx = static_cast<uint32_t>(opts.n_ctx > 0 ? opts.n_ctx : 4096);
    cp.n_batch = static_cast<uint32_t>(opts.n_batch > 0 ? opts.n_batch : 512);
    cp.n_threads = opts.n_threads > 0 ? opts.n_threads : 4;
    cp.n_threads_batch = cp.n_threads;
    if (opts.kv_cache_q8) {
      cp.type_k = GGML_TYPE_Q8_0;
      cp.type_v = GGML_TYPE_Q8_0;
      cp.flash_attn_type = LLAMA_FLASH_ATTN_TYPE_ENABLED;
    }
    cp.abort_callback = &LlamaEngine::AbortCallback;
    cp.abort_callback_data = this;
    ctx_ = llama_init_from_model(model_, cp);
    if (ctx_ == nullptr) {
      if (err) *err = "context_init_failed";
      llama_model_free(model_);
      model_ = nullptr;
      vocab_ = nullptr;
      return false;
    }
    n_ctx_ = static_cast<int32_t>(llama_n_ctx(ctx_));
    loaded_ = true;
    return true;
  }

  DecideResult decide(const std::string & prompt, const std::string & gbnf,
                      const DecideOptions & opts, std::atomic<bool> * cancel) override {
    auto t0 = std::chrono::steady_clock::now();
    DecideResult r;
    if (!loaded_) {
      r.finish_reason = "error";
      r.error = "model_not_loaded";
      return r;
    }
    active_cancel_ = cancel;
    std::vector<llama_token> toks;
    if (!tokenize(prompt, true, &toks)) {
      r.finish_reason = "error";
      r.error = "tokenize_failed";
      return r;
    }
    r.prompt_tokens = static_cast<int32_t>(toks.size());
    const int32_t requested = opts.max_tokens > 0 ? opts.max_tokens : kDecisionHardCapTokens;
    const int32_t budget = requested < kDecisionHardCapTokens ? requested : kDecisionHardCapTokens;
    if (static_cast<int32_t>(toks.size()) >= n_ctx_ - budget) {
      r.finish_reason = "error";
      r.error = "prompt_too_long";
      return r;
    }
    llama_sampler * chain = llama_sampler_chain_init(llama_sampler_chain_default_params());
    if (!gbnf.empty()) {
      llama_sampler * g = llama_sampler_init_grammar(vocab_, gbnf.c_str(), "root");
      if (g == nullptr) {
        llama_sampler_free(chain);
        r.finish_reason = "error";
        r.error = "invalid_gbnf";
        return r;
      }
      llama_sampler_chain_add(chain, g);
    }
    if (opts.temperature > 0.0f) {
      llama_sampler_chain_add(chain, llama_sampler_init_temp(opts.temperature));
      llama_sampler_chain_add(chain, llama_sampler_init_dist(LLAMA_DEFAULT_SEED));
    } else {
      llama_sampler_chain_add(chain, llama_sampler_init_greedy());
    }
    if (!decode_tokens(toks)) {
      llama_sampler_free(chain);
      r.finish_reason = "error";
      r.error = "prompt_decode_failed";
      return r;
    }
    TokenCallback first_token = [&r, t0](const std::string & piece) {
      if (r.first_token_ms < 0 && !piece.empty()) {
        r.first_token_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - t0).count();
      }
    };
    run_generation(chain, budget, true, &first_token, cancel, &r.text, &r.output_tokens,
                   &r.cancelled, &r.finish_reason);
    if (!r.cancelled && r.finish_reason == "length" && r.output_tokens >= budget) {
      r.truncated = true;
    }
    llama_sampler_free(chain);
    std::string why;
    r.valid_json = !r.truncated && !r.cancelled && validate_decision_json(r.text, &why);
    if (!r.valid_json && !why.empty() && !r.cancelled && !r.truncated) r.error = why;
    if (opts.token_budget > 0 && r.output_tokens > opts.token_budget) r.truncated = true;
    active_cancel_ = nullptr;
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
    active_cancel_ = cancel;
    std::vector<llama_token> toks;
    if (!tokenize(prompt, false, &toks)) {
      r.finish_reason = "error";
      r.error = "tokenize_failed";
      return r;
    }
    const int32_t budget = opts.max_tokens > 0 ? opts.max_tokens : 512;
    if (static_cast<int32_t>(toks.size()) >= n_ctx_ - budget) {
      r.finish_reason = "error";
      r.error = "prompt_too_long";
      return r;
    }
    llama_sampler * chain = llama_sampler_chain_init(llama_sampler_chain_default_params());
    if (opts.temperature > 0.0f) {
      llama_sampler_chain_add(chain, llama_sampler_init_temp(opts.temperature));
      llama_sampler_chain_add(chain, llama_sampler_init_dist(LLAMA_DEFAULT_SEED));
    } else {
      llama_sampler_chain_add(chain, llama_sampler_init_greedy());
    }
    if (!decode_tokens(toks)) {
      llama_sampler_free(chain);
      r.finish_reason = "error";
      r.error = "prompt_decode_failed";
      return r;
    }
    run_generation(chain, budget, true, &on_token, cancel, &r.text, &r.output_tokens,
                   &r.cancelled, &r.finish_reason);
    llama_sampler_free(chain);
    if (r.finish_reason.empty()) r.finish_reason = "stop";
    active_cancel_ = nullptr;
    r.elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::steady_clock::now() - t0).count();
    return r;
  }

  void unload() override {
    if (ctx_ != nullptr) {
      llama_free(ctx_);
      ctx_ = nullptr;
    }
    if (model_ != nullptr) {
      llama_model_free(model_);
      model_ = nullptr;
    }
    vocab_ = nullptr;
    loaded_ = false;
    n_ctx_ = 0;
  }

  bool loaded() const override { return loaded_; }
  const char * backend_name() const override { return "llama.cpp"; }

 private:
  bool tokenize(const std::string & text, bool parse_special, std::vector<llama_token> * out) {
    int32_t need = llama_tokenize(vocab_, text.c_str(), static_cast<int32_t>(text.size()),
                                  nullptr, 0, false, parse_special);
    if (need == 0) {
      out->clear();
      return true;
    }
    int32_t cap = need < 0 ? -need : need;
    out->resize(static_cast<size_t>(cap));
    int32_t n = llama_tokenize(vocab_, text.c_str(), static_cast<int32_t>(text.size()),
                               out->data(), cap, false, parse_special);
    if (n < 0) return false;
    out->resize(static_cast<size_t>(n));
    return true;
  }

  bool decode_tokens(const std::vector<llama_token> & toks) {
    llama_memory_clear(llama_get_memory(ctx_), false);
    const size_t batch_size = llama_n_batch(ctx_);
    for (size_t offset = 0; offset < toks.size(); offset += batch_size) {
      const size_t size = std::min(batch_size, toks.size() - offset);
      llama_batch batch = llama_batch_get_one(const_cast<llama_token *>(toks.data() + offset),
                                              static_cast<int32_t>(size));
      if (llama_decode(ctx_, batch) != 0) return false;
    }
    return true;
  }

  bool token_piece(llama_token id, std::string * out) {
    char buf[256];
    int32_t n = llama_token_to_piece(vocab_, id, buf, static_cast<int32_t>(sizeof(buf)), 0, false);
    if (n >= 0) {
      out->assign(buf, static_cast<size_t>(n));
      return true;
    }
    std::vector<char> big(static_cast<size_t>(-n));
    n = llama_token_to_piece(vocab_, id, big.data(), static_cast<int32_t>(big.size()), 0, false);
    if (n < 0) return false;
    out->assign(big.data(), static_cast<size_t>(n));
    return true;
  }

  void run_generation(llama_sampler * chain, int32_t budget, bool streaming,
                      const TokenCallback * on_token, std::atomic<bool> * cancel,
                      std::string * text, int32_t * out_tokens, bool * cancelled,
                      std::string * finish_reason) {
    *out_tokens = 0;
    *cancelled = false;
    finish_reason->clear();
    for (int32_t i = 0; i < budget; ++i) {
      if (cancel != nullptr && cancel->load()) {
        *cancelled = true;
        *finish_reason = "cancelled";
        return;
      }
      llama_token id = llama_sampler_sample(chain, ctx_, -1);
      if (llama_vocab_is_eog(vocab_, id)) {
        *finish_reason = "stop";
        return;
      }
      std::string piece;
      if (!token_piece(id, &piece)) {
        *finish_reason = "error";
        return;
      }
      text->append(piece);
      if (streaming && on_token != nullptr && *on_token) {
        (*on_token)(piece);
      }
      ++(*out_tokens);
      llama_batch next = llama_batch_get_one(&id, 1);
      if (llama_decode(ctx_, next) != 0) {
        *finish_reason = "error";
        return;
      }
      if (cancel != nullptr && cancel->load()) {
        *cancelled = true;
        *finish_reason = "cancelled";
        return;
      }
    }
    *finish_reason = "length";
  }

  llama_model * model_ = nullptr;
  llama_context * ctx_ = nullptr;
  const llama_vocab * vocab_ = nullptr;
  int32_t n_ctx_ = 0;
  bool loaded_ = false;
  std::atomic<bool> * active_cancel_ = nullptr;
};

}  // namespace

std::unique_ptr<IEngine> create_llama_engine() { return std::make_unique<LlamaEngine>(); }

}  // namespace ls
