#include "ls_text_util.h"

#include <cctype>
#include <cmath>
#include <cstdint>
#include <utility>
#include <vector>

namespace ls {
namespace {

struct AnswerValue {
  bool has_label = false;
  std::string label;
  bool has_proof = false;
  bool proof_integer_array = false;
  std::vector<long long> proof;
};

struct Field {
  int type = 0;  // 0=missing 1=string 2=string-array 3=string-map 4=other 5=five-label-answer
  std::string str;
  std::vector<std::string> arr;
  std::vector<std::pair<std::string, std::string>> obj;
  AnswerValue answer;
};

class Parser {
 public:
  explicit Parser(const std::string & s) : s_(s) {}

  void skip_ws() {
    while (i_ < s_.size()) {
      char c = s_[i_];
      if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
        ++i_;
      } else {
        break;
      }
    }
  }

  bool eof() const { return i_ >= s_.size(); }
  char peek() const { return i_ < s_.size() ? s_[i_] : '\0'; }

  bool parse_string(std::string * out) {
    if (peek() != '"') return false;
    ++i_;
    std::string r;
    while (i_ < s_.size()) {
      char c = s_[i_];
      if (c == '"') {
        ++i_;
        *out = std::move(r);
        return true;
      }
      if (c == '\\') {
        ++i_;
        if (i_ >= s_.size()) return false;
        char e = s_[i_++];
        switch (e) {
          case '"': r.push_back('"'); break;
          case '\\': r.push_back('\\'); break;
          case '/': r.push_back('/'); break;
          case 'b': r.push_back('\b'); break;
          case 'f': r.push_back('\f'); break;
          case 'n': r.push_back('\n'); break;
          case 'r': r.push_back('\r'); break;
          case 't': r.push_back('\t'); break;
          case 'u': {
            if (i_ + 4 > s_.size()) return false;
            for (int k = 0; k < 4; ++k) {
              if (!std::isxdigit(static_cast<unsigned char>(s_[i_ + k]))) return false;
            }
            i_ += 4;
            r.push_back('?');
            break;
          }
          default: return false;
        }
        continue;
      }
      if (static_cast<unsigned char>(c) < 0x20) return false;
      r.push_back(c);
      ++i_;
    }
    return false;
  }

  bool skip_value() {
    skip_ws();
    char c = peek();
    if (c == '"') {
      std::string tmp;
      return parse_string(&tmp);
    }
    if (c == '{') {
      ++i_;
      skip_ws();
      if (peek() == '}') { ++i_; return true; }
      while (true) {
        skip_ws();
        std::string k;
        if (!parse_string(&k)) return false;
        skip_ws();
        if (peek() != ':') return false;
        ++i_;
        if (!skip_value()) return false;
        skip_ws();
        char d = peek();
        if (d == ',') { ++i_; continue; }
        if (d == '}') { ++i_; return true; }
        return false;
      }
    }
    if (c == '[') {
      ++i_;
      skip_ws();
      if (peek() == ']') { ++i_; return true; }
      while (true) {
        if (!skip_value()) return false;
        skip_ws();
        char d = peek();
        if (d == ',') { ++i_; continue; }
        if (d == ']') { ++i_; return true; }
        return false;
      }
    }
    if (c == 't') { return literal("true"); }
    if (c == 'f') { return literal("false"); }
    if (c == 'n') { return literal("null"); }
    if (c == '-' || std::isdigit(static_cast<unsigned char>(c))) { return number(); }
    return false;
  }

  bool literal(const char * lit) {
    size_t n = 0;
    while (lit[n] != '\0') ++n;
    if (i_ + n > s_.size()) return false;
    if (s_.compare(i_, n, lit) != 0) return false;
    i_ += n;
    return true;
  }

  bool number() {
    size_t start = i_;
    if (peek() == '-') ++i_;
    if (!std::isdigit(static_cast<unsigned char>(peek()))) return false;
    while (std::isdigit(static_cast<unsigned char>(peek()))) ++i_;
    if (peek() == '.') {
      ++i_;
      if (!std::isdigit(static_cast<unsigned char>(peek()))) return false;
      while (std::isdigit(static_cast<unsigned char>(peek()))) ++i_;
    }
    if (peek() == 'e' || peek() == 'E') {
      ++i_;
      if (peek() == '+' || peek() == '-') ++i_;
      if (!std::isdigit(static_cast<unsigned char>(peek()))) return false;
      while (std::isdigit(static_cast<unsigned char>(peek()))) ++i_;
    }
    return i_ > start;
  }

  bool parse_integer_element(bool * is_integer, long long * value) {
    size_t start = i_;
    bool negative = false;
    if (peek() == '-') { negative = true; ++i_; }
    if (!std::isdigit(static_cast<unsigned char>(peek()))) return false;
    long long v = 0;
    while (std::isdigit(static_cast<unsigned char>(peek()))) {
      int digit = static_cast<int>(peek() - '0');
      if (v < 100000000000LL) v = v * 10 + digit;
      ++i_;
    }
    bool integer = true;
    if (peek() == '.') {
      integer = false;
      ++i_;
      if (!std::isdigit(static_cast<unsigned char>(peek()))) return false;
      while (std::isdigit(static_cast<unsigned char>(peek()))) ++i_;
    }
    if (peek() == 'e' || peek() == 'E') {
      integer = false;
      ++i_;
      if (peek() == '+' || peek() == '-') ++i_;
      if (!std::isdigit(static_cast<unsigned char>(peek()))) return false;
      while (std::isdigit(static_cast<unsigned char>(peek()))) ++i_;
    }
    if (i_ == start) return false;
    *is_integer = integer;
    *value = negative ? -v : v;
    return true;
  }

  bool parse_proof_array(AnswerValue * answer) {
    ++i_;
    skip_ws();
    if (peek() == ']') { ++i_; return true; }
    while (true) {
      skip_ws();
      char c = peek();
      if (c == '-' || std::isdigit(static_cast<unsigned char>(c))) {
        bool integer = false;
        long long value = 0;
        if (!parse_integer_element(&integer, &value)) return false;
        if (integer) {
          answer->proof.push_back(value);
        } else {
          answer->proof_integer_array = false;
        }
      } else {
        answer->proof_integer_array = false;
        if (!skip_value()) return false;
      }
      skip_ws();
      char d = peek();
      if (d == ',') { ++i_; continue; }
      if (d == ']') { ++i_; return true; }
      return false;
    }
  }

  bool parse_field(Field * f) {
    skip_ws();
    char c = peek();
    if (c == '"') {
      f->type = 1;
      return parse_string(&f->str);
    }
    if (c == '[') {
      ++i_;
      skip_ws();
      f->type = 2;
      if (peek() == ']') { ++i_; return true; }
      while (true) {
        skip_ws();
        std::string v;
        if (peek() == '"') {
          if (!parse_string(&v)) return false;
          f->arr.push_back(std::move(v));
        } else {
          f->type = 4;
          if (!skip_value()) return false;
        }
        skip_ws();
        char d = peek();
        if (d == ',') { ++i_; continue; }
        if (d == ']') { ++i_; return true; }
        return false;
      }
    }
    if (c == '{') {
      ++i_;
      skip_ws();
      f->type = 3;
      if (peek() == '}') { ++i_; return true; }
      AnswerValue answer;
      int members = 0;
      bool all_strings = true;
      bool shape_ok = true;
      while (true) {
        skip_ws();
        std::string k;
        if (!parse_string(&k)) return false;
        skip_ws();
        if (peek() != ':') return false;
        ++i_;
        skip_ws();
        ++members;
        char v = peek();
        if (v == '"') {
          std::string value;
          if (!parse_string(&value)) return false;
          f->obj.emplace_back(k, value);
          if (k == "label" && !answer.has_label) {
            answer.has_label = true;
            answer.label = value;
          } else if (k == "proof") {
            shape_ok = false;
          } else if (k != "label") {
            shape_ok = false;
          }
        } else if (v == '[') {
          all_strings = false;
          if (k == "proof" && !answer.has_proof) {
            answer.has_proof = true;
            answer.proof_integer_array = true;
            if (!parse_proof_array(&answer)) return false;
          } else {
            shape_ok = false;
            if (!skip_value()) return false;
          }
        } else {
          all_strings = false;
          shape_ok = false;
          if (!skip_value()) return false;
        }
        skip_ws();
        char d = peek();
        if (d == ',') { ++i_; continue; }
        if (d == '}') { ++i_; break; }
        return false;
      }
      if (all_strings) {
        f->type = 3;
      } else if (shape_ok && members == 2 && answer.has_label && answer.has_proof) {
        f->type = 5;
        f->answer = std::move(answer);
      } else {
        f->type = 4;
      }
      return true;
    }
    f->type = 4;
    return skip_value();
  }

  bool parse_top_object(std::vector<std::pair<std::string, Field>> * out) {
    skip_ws();
    if (peek() != '{') return false;
    ++i_;
    skip_ws();
    if (peek() == '}') { ++i_; return true; }
    while (true) {
      skip_ws();
      std::string k;
      if (!parse_string(&k)) return false;
      skip_ws();
      if (peek() != ':') return false;
      ++i_;
      Field f;
      if (!parse_field(&f)) return false;
      out->emplace_back(std::move(k), std::move(f));
      skip_ws();
      char d = peek();
      if (d == ',') { ++i_; continue; }
      if (d == '}') { ++i_; return true; }
      return false;
    }
  }

  size_t pos() const { return i_; }

 private:
  const std::string & s_;
  size_t i_ = 0;
};

bool is_source_id(const std::string & v) {
  if (v.size() < 2 || v.size() > 3) return false;
  if (v[0] != 'S') return false;
  if (v[1] < '1' || v[1] > '9') return false;
  if (v.size() == 3 && (v[2] < '0' || v[2] > '9')) return false;
  return true;
}

const Field * find_field(const std::vector<std::pair<std::string, Field>> & fields,
                         const std::string & key) {
  for (const auto & kv : fields) {
    if (kv.first == key) return &kv.second;
  }
  return nullptr;
}

bool is_five_label_key(const std::string & key) {
  if (key.size() < 2 || key.size() > 3) return false;
  if (key[0] != 'Q') return false;
  if (key[1] < '1' || key[1] > '9') return false;
  if (key.size() == 3 && (key[2] < '0' || key[2] > '9')) return false;
  return true;
}

bool is_five_label_label(const std::string & label) {
  return label == "SUPPORT" || label == "REFUTE" || label == "NO_RULE" ||
         label == "NEED_FACT" || label == "IRRELEVANT";
}

bool validate_five_label_json(const std::vector<std::pair<std::string, Field>> & fields,
                              std::string * err) {
  if (fields.empty() || fields.size() > 16) {
    if (err) *err = "five_label_key_count_out_of_range";
    return false;
  }
  for (size_t i = 0; i < fields.size(); ++i) {
    const std::string & key = fields[i].first;
    if (!is_five_label_key(key)) {
      if (err) *err = "five_label_key_not_q_number";
      return false;
    }
    for (size_t j = i + 1; j < fields.size(); ++j) {
      if (fields[j].first == key) {
        if (err) *err = "duplicate_five_label_key";
        return false;
      }
    }
    const Field & value = fields[i].second;
    if (value.type != 5) {
      if (err) *err = "five_label_value_not_answer_object";
      return false;
    }
    if (!is_five_label_label(value.answer.label)) {
      if (err) *err = "five_label_label_not_in_enum";
      return false;
    }
    if (!value.answer.proof_integer_array) {
      if (err) *err = "proof_not_integer_array";
      return false;
    }
    for (size_t a = 0; a < value.answer.proof.size(); ++a) {
      if (value.answer.proof[a] < 1) {
        if (err) *err = "proof_not_positive_integer";
        return false;
      }
      for (size_t b = a + 1; b < value.answer.proof.size(); ++b) {
        if (value.answer.proof[a] == value.answer.proof[b]) {
          if (err) *err = "duplicate_proof_number";
          return false;
        }
      }
    }
  }
  return true;
}

}  // namespace

bool json_value_complete(const std::string & text, std::string * err) {
  Parser p(text);
  p.skip_ws();
  if (p.eof()) {
    if (err) *err = "empty_input";
    return false;
  }
  if (!p.skip_value()) {
    if (err) *err = "invalid_json_value";
    return false;
  }
  p.skip_ws();
  if (!p.eof()) {
    if (err) *err = "trailing_bytes_after_json";
    return false;
  }
  return true;
}

bool json_top_level_object(const std::string & text, std::string * err) {
  Parser p(text);
  p.skip_ws();
  if (p.peek() != '{') {
    if (err) *err = "top_level_not_object";
    return false;
  }
  if (!p.skip_value()) {
    if (err) *err = "invalid_json_object";
    return false;
  }
  p.skip_ws();
  if (!p.eof()) {
    if (err) *err = "trailing_bytes_after_json";
    return false;
  }
  return true;
}

bool validate_decision_json(const std::string & text, std::string * err) {
  Parser p(text);
  std::vector<std::pair<std::string, Field>> fields;
  if (!p.parse_top_object(&fields)) {
    if (err) *err = "invalid_json_object_or_truncated";
    return false;
  }
  p.skip_ws();
  if (!p.eof()) {
    if (err) *err = "trailing_bytes_after_json";
    return false;
  }

  const Field * status = find_field(fields, "status");
  if (status == nullptr && !fields.empty() && is_five_label_key(fields[0].first)) {
    return validate_five_label_json(fields, err);
  }
  const Field * selected = find_field(fields, "selected_ids");
  const Field * roles = find_field(fields, "roles");
  const Field * bridge = find_field(fields, "bridge_query");
  const Field * missing = find_field(fields, "missing_aspect");
  if (!status || !selected || !roles || !bridge || !missing) {
    if (err) *err = "missing_required_key";
    return false;
  }
  if (status->type != 1) {
    if (err) *err = "status_not_string";
    return false;
  }
  const std::string & st = status->str;
  if (st != "COMPLETE" && st != "NEED_HOP" && st != "PARTIAL" && st != "NO_SUPPORT") {
    if (err) *err = "status_not_in_enum";
    return false;
  }
  if (selected->type != 2) {
    if (err) *err = "selected_ids_not_string_array";
    return false;
  }
  for (size_t i = 0; i < selected->arr.size(); ++i) {
    if (!is_source_id(selected->arr[i])) {
      if (err) *err = "selected_id_out_of_range";
      return false;
    }
    for (size_t j = i + 1; j < selected->arr.size(); ++j) {
      if (selected->arr[i] == selected->arr[j]) {
        if (err) *err = "duplicate_selected_id";
        return false;
      }
    }
  }
  if (roles->type != 3) {
    if (err) *err = "roles_not_string_map";
    return false;
  }
  for (const auto & kv : roles->obj) {
    if (!is_source_id(kv.first)) {
      if (err) *err = "role_key_not_source_id";
      return false;
    }
    bool found = false;
    for (const auto & id : selected->arr) {
      if (id == kv.first) { found = true; break; }
    }
    if (!found) {
      if (err) *err = "role_key_not_in_selected_ids";
      return false;
    }
  }
  if (bridge->type != 1 || missing->type != 1) {
    if (err) *err = "bridge_or_missing_not_string";
    return false;
  }
  if (st == "NEED_HOP" && bridge->str.empty()) {
    if (err) *err = "need_hop_requires_bridge_query";
    return false;
  }
  if (st == "PARTIAL" && missing->str.empty()) {
    if (err) *err = "partial_requires_missing_aspect";
    return false;
  }
  return true;
}

int32_t approx_utf8_token_count(const std::string & text, int32_t bytes_per_token) {
  if (bytes_per_token <= 0) bytes_per_token = 3;
  int32_t codepoints = 0;
  for (size_t i = 0; i < text.size();) {
    unsigned char c = static_cast<unsigned char>(text[i]);
    size_t adv = 1;
    if ((c & 0x80) == 0x00) adv = 1;
    else if ((c & 0xE0) == 0xC0) adv = 2;
    else if ((c & 0xF0) == 0xE0) adv = 3;
    else if ((c & 0xF8) == 0xF0) adv = 4;
    if (i + adv > text.size()) adv = 1;
    i += adv;
    ++codepoints;
  }
  int32_t approx = static_cast<int32_t>(std::ceil(static_cast<double>(text.size()) / bytes_per_token));
  return approx > 0 ? approx : (codepoints > 0 ? 1 : 0);
}

}  // namespace ls