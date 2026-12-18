#ifndef LS_TEXT_UTIL_H
#define LS_TEXT_UTIL_H

#include <cstdint>
#include <string>

namespace ls {

bool json_value_complete(const std::string & text, std::string * err);
bool json_top_level_object(const std::string & text, std::string * err);
bool validate_decision_json(const std::string & text, std::string * err);
int32_t approx_utf8_token_count(const std::string & text, int32_t bytes_per_token);

}  // namespace ls

#endif  // LS_TEXT_UTIL_H