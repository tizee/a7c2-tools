/* Public C11 API for Sony ILCE-7CM2 precapture state, policies, and guards.
 *
 * All functions are freestanding (no libc), bounded, non-recursive, and safe
 * for both Cortex-A9 Thumb-2 / AArch64 targets and host ASan+UBSan testing.
 */
#ifndef A7C2_PC_CORE_H
#define A7C2_PC_CORE_H

#include "pc_types.h"

/* Initialize ctx to ready/disabled with high-efficiency default window (500ms). */
pc_status_t pc_ctx_init(pc_ctx_t *ctx);

/* Map native 20-entry menu index (0..19) to milliseconds (index 14 = 500ms). */
pc_status_t pc_time_ms_for_index(uint32_t index, uint32_t *out_ms);

/* Clamp requested precapture window to PC_MAX_WINDOW_MS (800ms). */
uint32_t pc_clamp_window_ms(uint32_t requested_ms);

/* Map IPC trigger code (1..3) to CP hardware bitmask. */
pc_status_t pc_trigger_mask_from_code(uint32_t trigger_code, uint32_t *out_mask);

/* Validate and stage an IPC 0x4172 setting packet into ctx. */
pc_status_t pc_apply_setting(pc_ctx_t *ctx, const pc_setting_pkt_t *pkt);

/* Validate an IPC 0x4173 shooting request and transition IDLE -> QUEUED. */
pc_status_t pc_begin_shooting(pc_ctx_t *ctx, const pc_shooting_pkt_t *pkt,
                              uint32_t route, uint32_t *out_generation);

/* Roll back QUEUED -> IDLE when native event enqueue fails and snapshot reply. */
pc_status_t pc_abort_queued(pc_ctx_t *ctx, uint32_t generation, pc_reply_t *out_reply);

/* Check whether an incoming CAPCON event matches the current transaction. */
uint32_t pc_event_matches(const pc_ctx_t *ctx, uint32_t ev_seq,
                          uint32_t ev_tag, uint32_t ev_gen);

/* Decide action for a matched CAPCON event (APPLY, RESERVE, or DROP). */
pc_event_action_t pc_event_step(pc_ctx_t *ctx, uint32_t is_busy, uint32_t ev_wake);

/* Record QUEUED -> DEFERRED after native retry ring reservation succeeds.
 * Returns 1 if caller should clear G+0xf1 bit0 (first defer), else 0. */
uint32_t pc_mark_deferred(pc_ctx_t *ctx);

/* Record ring reservation failure, snapshot ERR reply, and release pending -> IDLE once. */
pc_status_t pc_fail_reserve(pc_ctx_t *ctx, uint32_t ev_seq,
                            uint32_t ev_tag, uint32_t ev_gen,
                            pc_reply_t *out_reply);

/* Complete APPLIED transaction: snapshot OK reply while owning ctx, then release -> IDLE once. */
pc_status_t pc_complete_applied(pc_ctx_t *ctx, uint32_t ev_seq,
                                uint32_t ev_tag, uint32_t ev_gen,
                                pc_reply_t *out_reply);

/* Read effective window in ms for cp_time_config (returns 0 if not ready). */
uint32_t pc_effective_window_ms(const pc_ctx_t *ctx);

/* Determine whether RAW buffer pool pressure requires discarding an old frame. */
uint32_t pc_should_discard_raw(uint32_t queue_count, uint32_t format_id,
                               uint32_t pool_alloc, uint32_t pool_free,
                               uint32_t pool_limit);

/* Shared predicate for type-2 stage-4 precache frames (VDF token & lamp filter). */
uint32_t pc_is_precache_frame(const pc_frame_meta_t *meta);

/* Capture-start CapMode for the request copy: Lo (0x1A) precapture requests use
 * the CapMode-1 pipeline; every other request keeps its CapMode. */
uint32_t pc_request_cap_mode(uint32_t cap_mode, uint32_t precapture_request);

/* Lo interval in ms for the CapMode-1 interval switch: Sony's value when present. */
uint32_t pc_lo_interval_ms(uint32_t native_ms);

/* Capture-start speed code for the request copy: in CapMode 1, Hi/Mid precapture
 * requests use speed code 2; every other request keeps its code. */
uint32_t pc_request_speed_code(uint32_t cap_mode, uint32_t speed, uint32_t precapture_request);

/* Interval row for the speed-2 branches, by the user's speed (CAM+0x128). */
pc_interval_row_t pc_interval_row(uint32_t user_speed);

/* Convert native CP handle VA to 0..499 pool index without libcalls. */
pc_status_t pc_token_slot_index(uint32_t handle_va, uint32_t *out_index);

/* Unified epoch-tagged 5-state VDF lifecycle API for the 500-slot token table.
 * All type-2 precache paths (early finish, fallback native finish, stage 6)
 * acquire completion ownership through pc_vdf_step_stage4 / pc_vdf_step_stage6
 * fenced by the snapshot taken via pc_token_load() before reading handle->frame. */
uint64_t pc_token_load(const pc_token_slot_t *slot);
pc_vdf_action_t pc_vdf_step_stage4(pc_token_slot_t *slot, const pc_vdf_input_t *in);
pc_vdf_action_t pc_vdf_step_stage6(pc_token_slot_t *slot, const pc_vdf_input_t *in);
pc_token_commit_t pc_token_commit(pc_token_slot_t *slot, uint32_t owner, uint32_t tag);
void pc_token_clear(pc_token_slot_t *slot, uint32_t *alloc_seq);

/* SMP-safe atomic receiver-pair bitmap tracking (slots 0..12). */
void pc_pair_mark(pc_pair_state_t *pair, uint32_t owner, uint32_t slot, uint8_t g_f1);
void pc_pair_consume(pc_pair_state_t *pair, uint32_t owner, uint32_t slot);
uint32_t pc_pair_should_bypass(const pc_pair_state_t *pair, uint32_t owner,
                               uint32_t slot, uint32_t active_flag,
                               uint8_t entry_flag);

/* Check whether an incoming disable IPC qualifies for fastoff acknowledgement. */
uint32_t pc_fastoff_eligible(const pc_ctx_t *ctx, const pc_pair_state_t *pair,
                             const pc_shooting_pkt_t *pkt, uint8_t g_f0,
                             uint8_t g_f1, uint32_t ctrl_1c, uint32_t ctrl_0c,
                             uint32_t ctrl_3c, uint8_t capcon_2d);

#endif /* A7C2_PC_CORE_H */
