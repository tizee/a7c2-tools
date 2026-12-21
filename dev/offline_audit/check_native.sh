#!/usr/bin/env bash
# Exercise isolated memory helpers, not the camera workers or prebuilt libraries.
set -euo pipefail
work=$(mktemp -d ./dev/offline_audit/native.XXXXXX)
trap 'rm -rf "$work"' EXIT
uv run --frozen python dev/offline_audit/native_inventory.py "$work"
cat > "$work/compare.c" <<'C'
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned int u32;
typedef unsigned char u8;
#define equal files_equal
#include "sound_files.h"
#undef equal
#define equal probe_equal
#include "sound_probe.h"
#undef equal
#include "aliases.h"
#include "portrait_frames.h"
#include "names.h"

static void check(int (*compare)(const u8 *, const u8 *, u32), u32 size) {
    u8 *left = calloc(size ? size : 1u, 1);
    u8 *right = calloc(size ? size : 1u, 1);
    assert(left && right);
    assert(compare(left, right, size));
    assert(compare(left, left, size));
    if (size) {
        const u32 positions[] = {0, size / 2, size - 1};
        for (size_t i = 0; i < sizeof positions / sizeof positions[0]; ++i) {
            right[positions[i]] = 255;
            assert(!compare(left, right, size));
            right[positions[i]] = 0;
        }
    }
    free(right);
    free(left);
}

static void check_length(u32 size) {
    char *text = malloc((size_t)size + 1);
    assert(text);
    memset(text, 'x', size);
    text[size] = '\0';
    assert(rs_len(text) == size && pf_len(text) == size);
    text[size / 2] = '\0';
    assert(rs_len(text) == size / 2 && pf_len(text) == size / 2);
    free(text);
}

int main(void) {
    const u32 sizes[] = {0, 1, 4095, 4096, 4097, 65535, 65536, 65537};
    for (size_t i = 0; i < sizeof sizes / sizeof sizes[0]; ++i) {
        check(files_equal, sizes[i]);
        check(probe_equal, sizes[i]);
        check(pf_same, sizes[i]);
        check(rs_same, sizes[i]);
        check(same, sizes[i]);
        check_length(sizes[i]);
    }
    puts("PASS: 5 byte comparators and 2 string lengths, 8 sizes each");
}
C
clang -std=c11 -Wall -Wextra -Werror -Wconversion -Wshadow -Wformat=2 -Wstrict-prototypes -O0 -g \
  -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
  -fprofile-instr-generate -fcoverage-mapping "$work/compare.c" -o "$work/compare"
LLVM_PROFILE_FILE="$work/run.profraw" "$work/compare"
llvm-profdata merge -sparse "$work/run.profraw" -o "$work/run.profdata"
llvm-cov report "$work/compare" -instr-profile="$work/run.profdata" "$work"/*.h

cat > "$work/trust.h" <<'H'
#define TRUST_MODE 2
#define TRUST_OFFSET 512UL
#define TRUST_COUNT 512UL
static const unsigned char trust_before[512] = {0};
static const unsigned char trust_after[512] = {0};
H
clang --target=aarch64-linux-gnu -fsyntax-only -std=c11 -Wall -Wextra -Werror \
  -Wconversion -Wshadow -Wstrict-prototypes -DPATCH_MANIFEST=\"trust.h\" -I"$work" \
  src/camera_api/trust_partition.c
puts_ok="PASS: trust_partition.c strict aarch64-linux-gnu syntax and ABI assertions clean"
printf '%s\n' "$puts_ok"

clang -std=c11 -Wall -Wextra -Werror -Wconversion -Wshadow -Wformat=2 -Wstrict-prototypes -O0 -g \
  -DPC_HOST_ASSERT -Isrc/precapture/native \
  -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
  -fprofile-instr-generate -fcoverage-mapping \
  src/precapture/native/pc_core.c dev/offline_audit/test_precapture_core.c -o "$work/test_pc"
LLVM_PROFILE_FILE="$work/pc.profraw" "$work/test_pc"
llvm-profdata merge -sparse "$work/pc.profraw" -o "$work/pc.profdata"
llvm-cov report "$work/test_pc" -instr-profile="$work/pc.profdata" src/precapture/native/pc_core.c
