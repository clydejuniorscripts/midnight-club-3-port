#!/bin/bash
# tools_asm.sh <hexva>...   compact disassembly + callers of the functions containing them
cd ~/mc3-web || exit 1
T=/mnt/c/Games/mc3-web-port/tools_re3.py
for f in "$@"; do echo "===== $f"; python3 $T info $f; python3 $T asm $f 700 | grep -v '^ *;' | cut -c3-13,38-110; done
