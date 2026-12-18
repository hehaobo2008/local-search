cmake_minimum_required(VERSION 3.5)
project(lsllama LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_C_STANDARD 11)

option(LS_WITH_LLAMA_BACKEND "Build the real llama.cpp backend" OFF)
option(LS_BUILD_TESTS "Build host unit tests" OFF)

set(LS_CORE_SOURCES
  src/ls_text_util.cpp
  src/ls_mock_engine.cpp
  src/ls_engine_factory.cpp
)

if(LS_BUILD_TESTS)
  add_executable(ls_mock_tests
    tests/test_mock_engine.cpp
    ${LS_CORE_SOURCES}
  )
  target_include_directories(ls_mock_tests PRIVATE include src)
  target_compile_definitions(ls_mock_tests PRIVATE LS_WITH_LLAMA_BACKEND=0)
  enable_testing()
  add_test(NAME ls_mock_tests COMMAND ls_mock_tests)
  return()
endif()

add_library(lsllama SHARED
  ${LS_CORE_SOURCES}
  src/ls_napi_module.cpp
)
target_include_directories(lsllama PRIVATE include)

if(LS_WITH_LLAMA_BACKEND)
  set(LLAMA_DIR ${CMAKE_CURRENT_SOURCE_DIR}/third_party/llama.cpp)
  if(NOT EXISTS ${LLAMA_DIR}/CMakeLists.txt)
    message(FATAL_ERROR
      "llama.cpp source not found at ${LLAMA_DIR}. Run tools/prepare_llama_source.py first.")
  endif()
  add_compile_definitions(_GNU_SOURCE)
  set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
  set(CMAKE_POSITION_INDEPENDENT_CODE ON)
  if(DEFINED OHOS_ARCH AND OHOS_ARCH STREQUAL "arm64-v8a")
    set(LS_ARM_ARCH_FLAGS "-march=armv8.2-a+fp16+dotprod")
    set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} ${LS_ARM_ARCH_FLAGS}")
    set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} ${LS_ARM_ARCH_FLAGS}")
  endif()
  set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
  set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
  set(GGML_CPU ON CACHE BOOL "" FORCE)
  set(GGML_VULKAN OFF CACHE BOOL "" FORCE)
  set(GGML_CUDA OFF CACHE BOOL "" FORCE)
  set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
  set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
  set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
  set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
  set(LLAMA_CURL OFF CACHE BOOL "" FORCE)
  add_subdirectory(${LLAMA_DIR} ${CMAKE_BINARY_DIR}/llama.cpp EXCLUDE_FROM_ALL)
  if(TARGET ggml-cpu)
    target_compile_definitions(ggml-cpu PRIVATE __ANDROID__)
  endif()
  target_sources(lsllama PRIVATE src/ls_llama_engine.cpp)
  target_compile_definitions(lsllama PRIVATE LS_WITH_LLAMA_BACKEND=1)
  target_compile_options(lsllama PRIVATE -Wno-deprecated-declarations)
  target_link_libraries(lsllama PRIVATE llama ggml)
else()
  target_compile_definitions(lsllama PRIVATE LS_WITH_LLAMA_BACKEND=0)
endif()

target_link_libraries(lsllama PRIVATE ace_napi.z)