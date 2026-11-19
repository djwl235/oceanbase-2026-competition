cmake_minimum_required(VERSION 3.16)
project(minivectordb CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
set(CMAKE_CXX_FLAGS_RELEASE "-O3")

add_executable(minivectordb
  src/main.cpp
  src/common.cpp
  src/sql.cpp
  src/storage.cpp
  src/db.cpp
)
# -ffp-contract=off: no fused multiply-add, so distances are bit-identical
# across compilers and instruction sets.
target_compile_options(minivectordb PRIVATE -Wall -Wextra -ffp-contract=off)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  target_link_options(minivectordb PRIVATE -static-libstdc++ -static-libgcc)
endif()

option(MVDB_TESTS "Build unit tests" OFF)
if(MVDB_TESTS)
  add_executable(mvdb_unit_tests tests/unit_tests.cpp src/common.cpp src/sql.cpp src/storage.cpp src/db.cpp)
  target_compile_options(mvdb_unit_tests PRIVATE -Wall -Wextra -ffp-contract=off)
endif()
