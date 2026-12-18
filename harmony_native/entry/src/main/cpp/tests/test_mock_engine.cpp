#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "ls_engine.h"
#include "ls_text_util.h"

namespace {

int g_pass = 0;
int g_fail = 0;

void check(bool cond, const std::string & name) {
  if (cond) {
    ++g_pass;
    std::printf("PASS  %s\n", name.c_str());
  } else {
    ++g_fail;
    std::printf("FAIL  %s\n", name.c_str());
  }
}

void set_env(const char * key, const char * value) {
#ifdef _WIN32
  static std::vector<std::string> storage;
  storage.push_back(std::string(key) + "=" + value);
  _putenv(storage.back().c_str());
#else
  setenv(key, value, 1);
#endif
}

void unset_env(const char * key) {
#ifdef _WIN32
  static std::vector<std::string> storage;
  storage.push_back(std::string(key) + "=");
  _putenv(storage.back().c_str());
#else
  unsetenv(key);
#endif
}

const char * kValidDecision =
    "{\"status\":\"COMPLETE\",\"selected_ids\":[\"S1\"],"
    "\"roles\":{\"S1\":\"direct_clause\"},\"bridge_query\":\"\","
    "\"missing_aspect\":\"\"}";

void test_text_util() {
  std::string err;
  check(ls::json_value_complete(kValidDecision, &err), "json_value_complete_accepts_valid");
  check(!ls::json_value_complete("{\"a\":1", &err), "json_value_complete_rejects_truncated");
  check(ls::json_top_level_object(kValidDecision, &err), "json_top_level_object_accepts_object");
  check(!ls::json_top_level_object("[1,2,3]", &err), "json_top_level_object_rejects_array");
  check(ls::validate_decision_json(kValidDecision, &err), "validate_decision_accepts_valid");
  check(!ls::validate_decision_json("{\"status\":\"COMPLETE\"}", &err),
        "validate_decision_rejects_missing_keys");
}

void test_decision_semantics() {
  std::string err;
  const char * need_hop_no_bridge =
      "{\"status\":\"NEED_HOP\",\"selected_ids\":[\"S1\"],"
      "\"roles\":{\"S1\":\"x\"},\"bridge_query\":\"\",\"missing_aspect\":\"\"}";
  check(!ls::validate_decision_json(need_hop_no_bridge, &err),
        "validate_decision_need_hop_requires_bridge");

  const char * partial_no_missing =
      "{\"status\":\"PARTIAL\",\"selected_ids\":[\"S1\"],"
      "\"roles\":{\"S1\":\"x\"},\"bridge_query\":\"\",\"missing_aspect\":\"\"}";
  check(!ls::validate_decision_json(partial_no_missing, &err),
        "validate_decision_partial_requires_missing_aspect");

  const char * dup_ids =
      "{\"status\":\"COMPLETE\",\"selected_ids\":[\"S1\",\"S1\"],"
      "\"roles\":{},\"bridge_query\":\"\",\"missing_aspect\":\"\"}";
  check(!ls::validate_decision_json(dup_ids, &err), "validate_decision_rejects_duplicate_ids");

  const char * role_not_selected =
      "{\"status\":\"COMPLETE\",\"selected_ids\":[\"S1\"],"
      "\"roles\":{\"S2\":\"x\"},\"bridge_query\":\"\",\"missing_aspect\":\"\"}";
  check(!ls::validate_decision_json(role_not_selected, &err),
        "validate_decision_rejects_role_not_in_selected");

  const char * bad_id =
      "{\"status\":\"COMPLETE\",\"selected_ids\":[\"S0\"],"
      "\"roles\":{},\"bridge_query\":\"\",\"missing_aspect\":\"\"}";
  check(!ls::validate_decision_json(bad_id, &err), "validate_decision_rejects_bad_id_range");

  const char * truncated = "{\"status\":\"COMPLETE\",\"selected_ids\":[\"S1\"],\"roles\":{\"S1\":\"x\"}";
  check(!ls::validate_decision_json(truncated, &err), "validate_decision_rejects_truncated_json");
}

void expect_reject(const char * json, const char * name) {
  std::string err;
  const bool ok = ls::validate_decision_json(json, &err);
  check(!ok && !err.empty(), name);
}

void test_five_label_schema() {
  std::string err;
  check(ls::validate_decision_json("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1]}}", &err),
        "five_label_accepts_single_question");
  check(ls::validate_decision_json("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1,2]},"
        "\"Q2\":{\"label\":\"NO_RULE\",\"proof\":[]}}", &err),
        "five_label_accepts_multi_question_with_empty_proof");
  check(ls::validate_decision_json("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1]},"
        "\"Q2\":{\"label\":\"REFUTE\",\"proof\":[2]},"
        "\"Q3\":{\"label\":\"NO_RULE\",\"proof\":[]},"
        "\"Q4\":{\"label\":\"NEED_FACT\",\"proof\":[]},"
        "\"Q5\":{\"label\":\"IRRELEVANT\",\"proof\":[3]}}", &err),
        "five_label_accepts_all_label_enum");
  check(ls::validate_decision_json("{\"Q2\":{\"label\":\"NO_RULE\",\"proof\":[]},"
        "\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[3]}}", &err),
        "five_label_accepts_question_key_order");

  expect_reject("{\"Q1\":{\"label\":\"MAYBE\",\"proof\":[1]}}", "five_label_rejects_unknown_label");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[0]}}", "five_label_rejects_zero_proof");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[-1]}}", "five_label_rejects_negative_proof");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[\"1\"]}}", "five_label_rejects_string_proof");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1,1]}}", "five_label_rejects_duplicate_proof");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1.5]}}",
                "five_label_rejects_fractional_proof");
  expect_reject("{\"X1\":{\"label\":\"SUPPORT\",\"proof\":[1]}}", "five_label_rejects_non_q_key");
  expect_reject("{\"Q0\":{\"label\":\"SUPPORT\",\"proof\":[1]}}", "five_label_rejects_q0_key");
  expect_reject("{\"Q100\":{\"label\":\"SUPPORT\",\"proof\":[1]}}", "five_label_rejects_q100_key");
  expect_reject("{}", "five_label_rejects_empty_object");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1]},"
                "\"Q1\":{\"label\":\"REFUTE\",\"proof\":[2]}}", "five_label_rejects_duplicate_q_key");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1],\"note\":\"x\"}}",
                "five_label_rejects_extra_answer_key");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\"}}", "five_label_rejects_missing_proof");
  expect_reject("{\"Q1\":\"SUPPORT\"}", "five_label_rejects_non_object_value");
  expect_reject("{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1]},"
                "\"Q2\":{\"label\":\"NO_RULE\",\"proof\":[]}} trailing",
                "five_label_rejects_trailing_bytes");
  expect_reject("[{\"Q1\":{\"label\":\"SUPPORT\",\"proof\":[1]}}]",
                "five_label_rejects_top_level_array");

  std::string sixteen = "{";
  for (int i = 1; i <= 16; ++i) {
    if (i > 1) sixteen += ",";
    sixteen += "\"Q" + std::to_string(i) + "\":{\"label\":\"SUPPORT\",\"proof\":[" +
               std::to_string(i) + "]}";
  }
  sixteen += "}";
  check(ls::validate_decision_json(sixteen, &err), "five_label_accepts_sixteen_keys");

  std::string seventeen = sixteen;
  seventeen.insert(seventeen.size() - 1, ",\"Q17\":{\"label\":\"SUPPORT\",\"proof\":[17]}");
  expect_reject(seventeen.c_str(), "five_label_rejects_seventeen_keys");
}

void test_mock_lifecycle() {
  auto e = ls::create_mock_engine();
  check(e != nullptr, "mock_engine_created");
  check(!e->loaded(), "mock_engine_starts_unloaded");

  std::string err;
  check(!e->load("", ls::LoadOptions{}, &err), "mock_load_rejects_empty_path");
  check(e->load("/tmp/mock.gguf", ls::LoadOptions{}, &err), "mock_load_accepts_path");
  check(e->loaded(), "mock_engine_loaded_after_load");

  std::atomic<bool> cancel{false};
  ls::DecideOptions dopts;
  ls::DecideResult r = e->decide("any prompt", "", dopts, &cancel);
  check(r.finish_reason == "stop", "mock_decide_finish_stop");
  check(r.valid_json, "mock_decide_valid_json");
  check(!r.truncated, "mock_decide_not_truncated_default_budget");
  check(r.output_tokens > 0, "mock_decide_output_tokens_positive");

  e->unload();
  check(!e->loaded(), "mock_unloaded");
  ls::DecideResult r2 = e->decide("p", "", dopts, &cancel);
  check(r2.error == "model_not_loaded", "mock_decide_after_unload_reports_not_loaded");

  e->unload();
  check(!e->loaded(), "mock_double_unload_safe");
}

void test_mock_truncation() {
  auto e = ls::create_mock_engine();
  std::string err;
  e->load("/tmp/mock.gguf", ls::LoadOptions{}, &err);
  std::atomic<bool> cancel{false};
  ls::DecideOptions dopts;
  dopts.max_tokens = 5;
  ls::DecideResult r = e->decide("prompt", "", dopts, &cancel);
  check(r.finish_reason == "length", "mock_truncate_finish_length");
  check(r.truncated, "mock_truncate_flag_set");
  check(!r.valid_json, "mock_truncate_invalid_json");

  dopts = ls::DecideOptions{};
  dopts.token_budget = 5;
  ls::DecideResult r2 = e->decide("prompt", "", dopts, &cancel);
  check(r2.truncated, "mock_over_budget_marks_truncated");
}

void test_decision_hard_cap() {
  auto e = ls::create_mock_engine();
  std::string err;
  e->load("/tmp/mock.gguf", ls::LoadOptions{}, &err);
  std::atomic<bool> cancel{false};

  check(ls::kDecisionHardCapTokens == 49, "hardcap_constant_is_49");

  ls::DecideOptions o50;
  o50.max_tokens = 50;
  ls::DecideResult r50 = e->decide("prompt", "", o50, &cancel);
  check(r50.output_tokens > 0 && r50.output_tokens <= 49, "decide_request_50_capped_to_49");

  ls::DecideOptions o49;
  o49.max_tokens = 49;
  ls::DecideResult r49 = e->decide("prompt", "", o49, &cancel);
  check(r49.output_tokens > 0 && r49.output_tokens <= 49, "decide_request_49_within_cap");

  set_env("LS_MOCK_BYTES_PER_TOKEN", "1");
  ls::DecideOptions o100;
  o100.max_tokens = 100;
  ls::DecideResult rbig = e->decide("prompt", "", o100, &cancel);
  ls::DecideOptions o48;
  o48.max_tokens = 48;
  ls::DecideResult r48 = e->decide("prompt", "", o48, &cancel);
  ls::DecideOptions o10;
  o10.max_tokens = 10;
  ls::DecideResult r10 = e->decide("prompt", "", o10, &cancel);
  unset_env("LS_MOCK_BYTES_PER_TOKEN");

  check(rbig.output_tokens == 49, "decide_request_100_hardcapped_exactly_49");
  check(rbig.truncated, "decide_hardcap_truncated_when_needs_more");
  check(!rbig.valid_json, "decide_hardcap_rejects_truncated_json");
  check(r48.output_tokens == 48, "decide_lower_budget_48_respected");
  check(r48.truncated, "decide_48_truncated_when_needs_more");
  check(r10.output_tokens == 10, "decide_lower_budget_10_respected");
  check(r10.truncated, "decide_10_truncated");

  ls::DecideOptions dflt;
  ls::DecideResult rd = e->decide("prompt", "", dflt, &cancel);
  check(rd.output_tokens <= 49, "decide_default_within_49");
  check(rd.valid_json && !rd.truncated, "decide_default_valid_and_complete");

  std::atomic<bool> cancel2{true};
  ls::DecideResult rc = e->decide("prompt", "", dflt, &cancel2);
  check(rc.cancelled && rc.finish_reason == "cancelled", "decide_cancel_still_works_at_cap_tier");
}

void test_mock_cancel() {
  auto e = ls::create_mock_engine();
  std::string err;
  e->load("/tmp/mock.gguf", ls::LoadOptions{}, &err);
  std::atomic<bool> cancel{true};
  ls::DecideOptions dopts;
  ls::DecideResult r = e->decide("prompt", "", dopts, &cancel);
  check(r.cancelled, "mock_decide_cancelled_flag");
  check(r.finish_reason == "cancelled", "mock_decide_cancelled_finish");

  std::atomic<bool> cancel2{true};
  std::string joined;
  ls::StreamResult sr = e->stream("prompt", ls::StreamOptions{},
                                  [&](const std::string & t) { joined += t; }, &cancel2);
  check(sr.cancelled, "mock_stream_cancelled_flag");
}

void test_mock_stream() {
  auto e = ls::create_mock_engine();
  std::string err;
  e->load("/tmp/mock.gguf", ls::LoadOptions{}, &err);
  std::atomic<bool> cancel{false};
  std::string joined;
  int token_calls = 0;
  ls::StreamResult sr = e->stream(
      "prompt", ls::StreamOptions{},
      [&](const std::string & t) {
        joined += t;
        ++token_calls;
      },
      &cancel);
  check(sr.finish_reason == "stop", "mock_stream_finish_stop");
  check(token_calls > 0, "mock_stream_emits_tokens");
  check(joined == sr.text, "mock_stream_join_equals_text");
  check(!sr.cancelled, "mock_stream_not_cancelled");
}

void test_factory() {
  auto mock = ls::create_engine("mock");
  check(mock != nullptr && std::string(mock->backend_name()) == "mock", "factory_returns_mock");
  auto llama = ls::create_engine("llama");
  check(llama == nullptr, "factory_llama_unavailable_when_not_compiled");
  auto dflt = ls::create_engine("");
  check(dflt != nullptr, "factory_default_returns_engine");
}

}  // namespace

int main() {
  test_text_util();
  test_decision_semantics();
  test_five_label_schema();
  test_mock_lifecycle();
  test_mock_truncation();
  test_decision_hard_cap();
  test_mock_cancel();
  test_mock_stream();
  test_factory();
  std::printf("\nSUMMARY pass=%d fail=%d\n", g_pass, g_fail);
  return g_fail == 0 ? 0 : 1;
}