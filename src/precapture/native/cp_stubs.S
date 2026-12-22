/* Thin ARM Cortex-A9 Thumb-2 ABI adapter stubs for Sony ILCE-7CM2 (fw 2.01).
 *
 * Each stub preserves non-standard firmware hook registers and delegates all
 * validation, state transitions, and SMP atomics to cp_hooks.c / pc_core.c.
 */
.syntax unified
.thumb
.cpu cortex-a9
.text

.macro ADDR reg, value
    movw \reg, #:lower16:\value
    movt \reg, #:upper16:\value
.endm

.macro JUMP_THUMB target
    ADDR r12, \target
    bx r12
.endm

.macro CALL_THUMB target
    ADDR r12, \target
    blx r12
.endm

/* Table entry 0x010FC670 -> cp_setting */
.global cp_setting
.type cp_setting, %function
.thumb_func
cp_setting:
    mov r1, lr
    b pc_cp_setting_entry
.size cp_setting, .-cp_setting

/* Table entry 0x010FC684 -> cp_fastoff (falls back to cp_shooting) */
.global cp_fastoff
.type cp_fastoff, %function
.thumb_func
cp_fastoff:
    mov r1, lr
    b pc_cp_fastoff_entry
.size cp_fastoff, .-cp_fastoff

/* Table entry 0x00E77B5C -> cp_busy_reject */
.global cp_busy_reject
.type cp_busy_reject, %function
.thumb_func
cp_busy_reject:
    push {r0, r1, r4, lr}
    bl pc_cp_busy_reject_impl
    cbnz r0, 1f
    pop {r0, r1, r4, lr}
    JUMP_THUMB 0x004B57B1
1:
    pop {r0, r1, r4, pc}
.size cp_busy_reject, .-cp_busy_reject

/* Hook 0x004B51D0 -> cp_event_entry (r4=event, r5=capcon, sets r6=G on resume) */
.global cp_event_entry
.type cp_event_entry, %function
.thumb_func
cp_event_entry:
    push {r0-r3, r12, lr}
    mov r0, r4
    mov r1, r5
    bl pc_cp_event_entry_impl
    cbnz r0, 1f
    pop {r0-r3, r12, lr}
    ADDR r6, 0x01A533A4
    JUMP_THUMB 0x004B51D9
1:
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x004B54AB
.size cp_event_entry, .-cp_event_entry

/* Hook 0x004B55B4 -> cp_event_done (calls native DONE 0x00B22CFF, r4=event) */
.global cp_event_done
.type cp_event_done, %function
.thumb_func
cp_event_done:
    push {r4-r6, lr}
    CALL_THUMB 0x00B22CFF
    mov r6, r0
    mov r0, r4
    bl pc_cp_event_done_impl
    mov r0, r6
    pop {r4-r6, pc}
.size cp_event_done, .-cp_event_done

/* Hook 0x004B555A -> cp_stop_f1 (r0=G, r6=flag; preserves r1-r3) */
.global cp_stop_f1
.type cp_stop_f1, %function
.thumb_func
cp_stop_f1:
    push {r1-r3, lr}
    mov r1, r6
    bl pc_cp_stop_f1_impl
    pop {r1-r3, pc}
.size cp_stop_f1, .-cp_stop_f1

/* Hook 0x0047A140 -> cp_worker_done (tail-hook around 0x00B11EFD) */
.global cp_worker_done
.type cp_worker_done, %function
.thumb_func
cp_worker_done:
    push {r4-r6, lr}
    mov r4, r0
    CALL_THUMB 0x00B11EFD
    mov r6, r0
    mov r0, r4
    bl pc_cp_worker_post_impl
    mov r0, r6
    pop {r4-r6, pc}
.size cp_worker_done, .-cp_worker_done

/* Hook 0x0047501A -> cp_release_clear (wraps 0x00B11C45, posts CTRL wake) */
.global cp_release_clear
.type cp_release_clear, %function
.thumb_func
cp_release_clear:
    push {r4-r6, lr}
    CALL_THUMB 0x00B11C45
    mov r6, r0
    ADDR r0, 0x01A45C70
    bl pc_cp_worker_post_impl
    mov r0, r6
    pop {r4-r6, pc}
.size cp_release_clear, .-cp_release_clear

/* Hook 0x00B11B78 -> cp_frame_epoch (refreshes active time on state0 epoch) */
.global cp_frame_epoch
.type cp_frame_epoch, %function
.thumb_func
cp_frame_epoch:
    push {r0-r3, r12, lr}
    ldr r2, [r0, #28]
    cbnz r2, 1f
    CALL_THUMB 0x00B11D33
1:
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00479FC9
.size cp_frame_epoch, .-cp_frame_epoch

/* Hook 0x00B11D32 -> cp_time_config (r0=ctrl) */
.global cp_time_config
.type cp_time_config, %function
.thumb_func
cp_time_config:
    ldr r1, [r0, #28]
    cbnz r1, 2f
    push {r0-r3, r12, lr}
    bl pc_cp_time_config_impl
    cbz r0, 1f
    pop {r0-r3, r12, pc}
1:
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00B11D4D
2:
    JUMP_THUMB 0x00B11D37
.size cp_time_config, .-cp_time_config

/* Hooks 0x00481B52 / 0x00481B66 / 0x00481B76 -> type-2 prequeue routing */
.macro CHECK_TYPE2 normal_va
    ldr r1, [r0]
    movw r2, #0x66E8
    ldr r1, [r1, r2]
    cmp r1, #2
    beq 9f
    JUMP_THUMB \normal_va
9:
.endm

.global cp_prequeue_prepare
.type cp_prequeue_prepare, %function
.thumb_func
cp_prequeue_prepare:
    CHECK_TYPE2 0x00497491
    push {r7, lr}
    ldr r0, [r0]
    CALL_THUMB 0x00B1AEA7
    cmp r0, #1
    ite eq
    moveq r0, #0
    movne r0, #2
    pop {r7, pc}
.size cp_prequeue_prepare, .-cp_prequeue_prepare

.global cp_prequeue_no_alias
.type cp_prequeue_no_alias, %function
.thumb_func
cp_prequeue_no_alias:
    CHECK_TYPE2 0x00B177CB
    movs r0, #0
    bx lr
.size cp_prequeue_no_alias, .-cp_prequeue_no_alias

.global cp_prequeue_finish
.type cp_prequeue_finish, %function
.thumb_func
cp_prequeue_finish:
    CHECK_TYPE2 0x00B15EFD
    JUMP_THUMB 0x00B15D99
.size cp_prequeue_finish, .-cp_prequeue_finish

/* Hook 0x00B15EA0 -> cp_capture_done_token */
.global cp_capture_done_token
.type cp_capture_done_token, %function
.thumb_func
cp_capture_done_token:
    push {r0-r3, r12, lr}
    bl pc_cp_capture_done_impl
    cmp r0, #1
    beq 1f
    cmp r0, #2
    beq 2f
    pop {r0-r3, r12, lr}
    push {r4, r6, r7, lr}
    add r7, sp, #8
    JUMP_THUMB 0x00B15EA5
1:
    pop {r0-r3, r12, lr}
    movs r0, #0
    bx lr
2:
    pop {r0-r3, r12, lr}
    push {r4, r6, r7, lr}
    add r7, sp, #8
    sub sp, #0x18
    mov r4, r0
    JUMP_THUMB 0x00B15EB3
.size cp_capture_done_token, .-cp_capture_done_token

/* Hook 0x00B0989C -> cp_pool_allocate_clear (r6=pool, r5=handle) */
.global cp_pool_allocate_clear
.type cp_pool_allocate_clear, %function
.thumb_func
cp_pool_allocate_clear:
    push {r0-r3, r12, lr}
    mov r0, r6
    mov r1, r5
    bl pc_cp_pool_alloc_clear_impl
    pop {r0-r3, r12, lr}
    ADDR r12, 0x005F267C
    blx r12
    JUMP_THUMB 0x00B098A1
.size cp_pool_allocate_clear, .-cp_pool_allocate_clear

/* Hook 0x00B11F46 -> raw_pressure_owner */
.global raw_pressure_owner
.type raw_pressure_owner, %function
.thumb_func
raw_pressure_owner:
    b pc_cp_raw_pressure_impl
.size raw_pressure_owner, .-raw_pressure_owner

/* Hook 0x00B17422 -> precache_exposure_filter */
.global precache_exposure_filter
.type precache_exposure_filter, %function
.thumb_func
precache_exposure_filter:
    push {r0-r3, r12, lr}
    bl pc_cp_lamp_suppress_impl
    cbnz r0, 1f
    pop {r0-r3, r12, lr}
    push {r4, r5, r6, r7, lr}
    add r7, sp, #0xC
    JUMP_THUMB 0x00B17427
1:
    pop {r0-r3, r12, lr}
    movs r0, #0
    bx lr
.size precache_exposure_filter, .-precache_exposure_filter

/* Hook 0x0047511C -> cp_capmode_fold (replaces `ldr.w r0, [r6, #0x158]`, r6 = capture ctx) */
.global cp_capmode_fold
.type cp_capmode_fold, %function
.thumb_func
cp_capmode_fold:
    push {r0-r3, r12, lr}
    mov r0, r6
    bl pc_cp_capmode_fold_impl
    str r0, [sp]
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00475121
.size cp_capmode_fold, .-cp_capmode_fold

/* Hook 0x004A03E4 -> cp_lo_interval (speed-2 branch of the first CapMode-1 interval
 * switch; r6 = row, r5 = column). By the user's speed: Hi/Mid jump to Sony's case 0/1
 * code; Lo resumes at 0x004A0306 with r0 = Lo row interval (ms). */
.global cp_lo_interval
.type cp_lo_interval, %function
.thumb_func
cp_lo_interval:
    push {r1-r3, lr}
    bl pc_cp_interval_row_impl
    cmp r0, #1
    beq 1f
    cmp r0, #2
    beq 2f
    mov r0, r6
    mov r1, r5
    bl pc_cp_lo_interval_impl
    pop {r1-r3, lr}
    JUMP_THUMB 0x004A0307
1:
    pop {r1-r3, lr}
    JUMP_THUMB 0x004A0383
2:
    pop {r1-r3, lr}
    JUMP_THUMB 0x004A03CD
.size cp_lo_interval, .-cp_lo_interval

/* Hook 0x004A0436 -> cp_lo_interval_alt (speed-2 case of the second interval switch,
 * replaces `movw r0, #0xf5e8`). Hi/Mid jump to Sony's case 0/1; Lo keeps native case 2. */
.global cp_lo_interval_alt
.type cp_lo_interval_alt, %function
.thumb_func
cp_lo_interval_alt:
    push {r1-r3, lr}
    bl pc_cp_interval_row_impl
    pop {r1-r3, lr}
    cmp r0, #1
    beq 1f
    cmp r0, #2
    beq 2f
    movw r0, #0xF5E8
    JUMP_THUMB 0x004A043B
1:
    JUMP_THUMB 0x004A039B
2:
    JUMP_THUMB 0x004A0421
.size cp_lo_interval_alt, .-cp_lo_interval_alt

/* Hook 0x00458AC4 -> pair_mark (r4=owner, r1=slot; tail-calls native_emit) */
.global pair_mark
.type pair_mark, %function
.thumb_func
pair_mark:
    push {r0-r3, r12, lr}
    mov r0, r4
    bl pc_cp_pair_mark_impl
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00AE3CCB
.size pair_mark, .-pair_mark

/* Hook 0x00458EE2 -> pair_stop_bypass (r10=owner, r1=slot) */
.global pair_stop_bypass
.type pair_stop_bypass, %function
.thumb_func
pair_stop_bypass:
    push {r0-r3, r12, lr}
    mov r0, r10
    bl pc_cp_pair_consume_impl
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00AE3CCB
.size pair_stop_bypass, .-pair_stop_bypass

/* Hook 0x00AE23DA -> pair_stop_normal (r5-0x278=owner, r1=slot) */
.global pair_stop_normal
.type pair_stop_normal, %function
.thumb_func
pair_stop_normal:
    push {r0-r3, r12, lr}
    sub.w r0, r5, #0x278
    bl pc_cp_pair_consume_impl
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00AE3CCB
.size pair_stop_normal, .-pair_stop_normal

/* Hook 0x00458E7C -> pair_fallback (r6=suppressed, r10=owner, r5=slot, r4=table) */
.global pair_fallback
.type pair_fallback, %function
.thumb_func
pair_fallback:
    cbnz r6, 2f
    push {r0-r3, r12, lr}
    mov r0, r10
    mov r1, r5
    mov r2, r4
    bl pc_cp_pair_fallback_impl
    cbnz r0, 1f
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00458E85
1:
    pop {r0-r3, r12, lr}
    JUMP_THUMB 0x00458ED7
2:
    mov.w r8, #0
    JUMP_THUMB 0x00458EE7
.size pair_fallback, .-pair_fallback
