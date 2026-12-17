#!/bin/bash
# Build oneshot.img (only needed after changing main/oneshot.c). Needs ESP-IDF 5 with its export.sh already sourced.
set -e
cd "$(dirname "$0")"
idf.py -B build set-target esp32c3
idf.py -B build build
cp build/oneshot.bin oneshot.img
