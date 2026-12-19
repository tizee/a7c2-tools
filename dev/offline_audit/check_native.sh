#!/usr/bin/env bash
# Run only the original byte comparators, never the device workers.
set -euo pipefail
work=$(mktemp -d ./dev/offline_audit/native.XXXXXX)
trap 'rm -rf "$work"' EXIT
{
  sed -n '/^typedef unsigned int u32;/p; /^typedef unsigned char u8;/p' src/fl23/native/probe.c
  sed -n '/^static int equal(/,/^}/p' src/shutter_sound/native/sound_files.c
  sed -n '/^static int pf_same(/p' src/vertical/native/portrait_frames.c
  cat <<'C'
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
static void check(int (*same)(const u8 *, const u8 *, u32), u32 size) {
    u8 *left = calloc(size ? size : 1u, 1);
    u8 *right = calloc(size ? size : 1u, 1);
    assert(left && right);
    assert(same(left, right, size));
    if (size) {
        right[size - 1] = 1;
        assert(!same(left, right, size));
    }
    free(right);
    free(left);
}
int main(void) {
    const u32 sizes[] = {0, 1, 4095, 4096, 4097, 65535, 65536, 65537};
    for (size_t i = 0; i < sizeof sizes / sizeof sizes[0]; ++i) {
        check(equal, sizes[i]);
        check(pf_same, sizes[i]);
    }
    puts("PASS: equal and pf_same, 8 valid allocation sizes each");
}
C
} > "$work/compare.c"
clang -std=c11 -Wall -Wextra -Werror -Wconversion -Wshadow -O1 -g \
  -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
  "$work/compare.c" -o "$work/compare"
"$work/compare"
