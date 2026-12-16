#!/bin/zsh
# Builds and runs the host-side firmware tests. Usage: ./run.sh [path/to/sketch.ino]
set -eu
here="${0:A:h}"
sketch="${1:-$here/../../IncubatorMultiProbe/IncubatorMultiProbe.ino}"
out="$(mktemp -d)/test_incubator"
c++ -std=c++17 -Wall -Wno-unused-function -Wno-sign-compare -I"$here/mocks" \
  -DSKETCH_PATH="\"${sketch:A}\"" -include Arduino.h -x c++ "$here/test_incubator.cpp" -o "$out"
"$out"
