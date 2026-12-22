/* Freestanding C11 precapture core logic for Sony ILCE-7CM2 (fw 2.01).
 *
 * Design notes (friendly-c):
 * - Single source of truth for state transitions, bounds, and atomic ordering.
 * - No libc calls, no recursion, no unbounded loops, no magic struct offsets.
 * - Host builds compile with -Wall -Wextra -Werror -Wconversion -Wshadow and
 *   ASan+UBSan; target builds cross-compile via zig cc without version pinning.
 */
#include "pc_core.h"

#ifdef PC_HOST_ASSERT
#include <assert.h>
#define PC_ASSERT(expr) assert(expr)
#else
#define PC_ASSERT(expr) ((void)0)
#endif

/* Native 20-entry menu table (ms). Index 14 is restored to 500ms (was 800ms). */
static const uint32_t PC_TIME_TABLE_MS[PC_TIME_TABLE_LEN] = {
    5U, 10U, 20U, 30U, 40U, 50U, 60U, 70U, 80U, 90U,
    100U, 200U, 300U, 400U, 500U, 600U, 700U, 800U, 900U, 1000U
};

/* Map IPC wire trigger_code (1..3, i.e. AP menu index + 1) to CP hardware G+0xF1 mask. */
static const uint32_t PC_TRIGGER_MASKS[PC_TRIGGER_MAX] = {
    PC_TRIGGER_MASK_BOTH,      /* IPC code 1 (menu index 0: Both Valid) */
    PC_TRIGGER_MASK_HALFPRESS, /* IPC code 2 (menu index 1: Shutter Half Press) */
    PC_TRIGGER_MASK_AFON       /* IPC code 3 (menu index 2: AF-ON) */
};

/* Exact reciprocal of 17 mod 2^32 for division by 68 without __aeabi_uidiv. */
#define PC_INV17_MOD32 0xF0F0F0F1U

/* Maximum CAS retry bound so loops are statically bounded (Power of 10). */
#define PC_ATOMIC_MAX_SPINS 64U

/* Static prototypes. */
static uint64_t pc_pack_u32_pair(uint32_t low, uint32_t high);
static uint32_t pc_owner_valid(uint32_t owner);
static uint32_t pc_packed_is_empty(uint64_t packed);
static uint32_t pc_packed_matches_owner(uint64_t packed, uint32_t owner, uint32_t tag);
static uint32_t pc_raw_weight(uint32_t format_id);
static pc_status_t pc_release_with_reply(pc_ctx_t *ctx, uint32_t expected_pending,
                                         uint16_t status_word, pc_reply_t *out_reply);

/* Public definitions. */

pc_status_t pc_ctx_init(pc_ctx_t *ctx) {
    if (ctx == NULL) {
        return PC_STATUS_ERR_ARG;
    }
    ctx->magic = PC_CTX_MAGIC;
    ctx->ready = 1U;
    ctx->pending = PC_PENDING_IDLE;
    ctx->generation = 0U;
    ctx->seq = 0U;
    ctx->route = 0U;
    ctx->pid = 0U;
    ctx->staged_trigger = PC_TRIGGER_DEFAULT_MASK;
    ctx->staged_ms = PC_DEFAULT_WINDOW_MS;
    ctx->target_enabled = 0U;
    ctx->target_trigger = 0U;
    ctx->target_ms = 0U;
    ctx->active_enabled = 0U;
    ctx->active_trigger = PC_TRIGGER_DEFAULT_MASK;
    ctx->active_ms = PC_DEFAULT_WINDOW_MS;
    ctx->error = PC_ERR_NONE;
    PC_ASSERT(ctx->magic == PC_CTX_MAGIC);
    PC_ASSERT(ctx->active_ms <= PC_MAX_WINDOW_MS);
    return PC_STATUS_OK;
}

pc_status_t pc_time_ms_for_index(uint32_t index, uint32_t *out_ms) {
    if (out_ms == NULL || index >= PC_TIME_TABLE_LEN) {
        return PC_STATUS_ERR_ARG;
    }
    *out_ms = PC_TIME_TABLE_MS[index];
    PC_ASSERT(*out_ms >= PC_MIN_WINDOW_MS && *out_ms <= PC_IPC_MAX_WINDOW_MS);
    return PC_STATUS_OK;
}

uint32_t pc_clamp_window_ms(uint32_t requested_ms) {
    return (requested_ms > PC_MAX_WINDOW_MS) ? PC_MAX_WINDOW_MS : requested_ms;
}

pc_status_t pc_trigger_mask_from_code(uint32_t trigger_code, uint32_t *out_mask) {
    if (out_mask == NULL || trigger_code < PC_TRIGGER_MIN || trigger_code > PC_TRIGGER_MAX) {
        return PC_STATUS_ERR_ARG;
    }
    *out_mask = PC_TRIGGER_MASKS[trigger_code - 1U];
    PC_ASSERT(*out_mask != 0U);
    return PC_STATUS_OK;
}

pc_status_t pc_apply_setting(pc_ctx_t *ctx, const pc_setting_pkt_t *pkt) {
    uint32_t mask = 0U;
    if (ctx == NULL || pkt == NULL) {
        return PC_STATUS_ERR_ARG;
    }
    uint32_t expected = PC_PENDING_IDLE;
    if (!__atomic_compare_exchange_n(&ctx->pending, &expected, PC_PENDING_CLAIMING, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return PC_STATUS_ERR_BUSY;
    }
    if (pkt->kind != PC_IPC_KIND_CMD || pkt->cmd != PC_IPC_CMD_SETTING ||
        pkt->window_ms < PC_MIN_WINDOW_MS || pkt->window_ms > PC_IPC_MAX_WINDOW_MS ||
        pc_trigger_mask_from_code(pkt->trigger_code, &mask) != PC_STATUS_OK) {
        ctx->error = PC_ERR_BAD_SETTING;
        __atomic_store_n(&ctx->pending, PC_PENDING_IDLE, __ATOMIC_RELEASE);
        return PC_STATUS_ERR_ARG;
    }
    ctx->staged_trigger = mask;
    ctx->staged_ms = pkt->window_ms;
    ctx->error = PC_ERR_NONE;
    PC_ASSERT(ctx->staged_ms >= PC_MIN_WINDOW_MS && ctx->staged_ms <= PC_IPC_MAX_WINDOW_MS);
    __atomic_store_n(&ctx->pending, PC_PENDING_IDLE, __ATOMIC_RELEASE);
    return PC_STATUS_OK;
}

pc_status_t pc_begin_shooting(pc_ctx_t *ctx, const pc_shooting_pkt_t *pkt,
                              uint32_t route, uint32_t *out_generation) {
    if (ctx == NULL || pkt == NULL || out_generation == NULL) {
        return PC_STATUS_ERR_ARG;
    }
    if (pkt->kind != PC_IPC_KIND_CMD || pkt->cmd != PC_IPC_CMD_SHOOTING || pkt->enabled > 1U) {
        return PC_STATUS_ERR_ARG;
    }
    if (ctx->magic != PC_CTX_MAGIC || __atomic_load_n(&ctx->ready, __ATOMIC_ACQUIRE) != 1U) {
        return PC_STATUS_ERR_STATE;
    }
    uint32_t expected = PC_PENDING_IDLE;
    if (!__atomic_compare_exchange_n(&ctx->pending, &expected, PC_PENDING_CLAIMING, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return PC_STATUS_ERR_BUSY;
    }
    ctx->route = route;
    ctx->seq = pkt->seq;
    ctx->pid = pkt->cmd;
    ctx->target_enabled = pkt->enabled;
    ctx->target_trigger = ctx->staged_trigger;
    ctx->target_ms = ctx->staged_ms;
    uint32_t next_gen = ctx->generation + 1U;
    if (next_gen == 0U) {
        next_gen = 1U;
    }
    ctx->generation = next_gen;
    __atomic_store_n(&ctx->pending, PC_PENDING_QUEUED, __ATOMIC_RELEASE);
    *out_generation = next_gen;
    PC_ASSERT(next_gen != 0U);
    return PC_STATUS_OK;
}

pc_status_t pc_abort_queued(pc_ctx_t *ctx, uint32_t generation, pc_reply_t *out_reply) {
    if (ctx == NULL || out_reply == NULL) {
        return PC_STATUS_ERR_ARG;
    }
    if (__atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE) != PC_PENDING_QUEUED ||
        ctx->generation != generation) {
        return PC_STATUS_ERR_STATE;
    }
    return pc_release_with_reply(ctx, PC_PENDING_QUEUED, (uint16_t)PC_IPC_STATUS_ERR, out_reply);
}

uint32_t pc_event_matches(const pc_ctx_t *ctx, uint32_t ev_seq,
                          uint32_t ev_tag, uint32_t ev_gen) {
    if (ctx == NULL || ev_tag != PC_EVENT_TAG) {
        return 0U;
    }
    (void)__atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE);
    return (ev_seq == ctx->seq && ev_gen == ctx->generation) ? 1U : 0U;
}

pc_event_action_t pc_event_step(pc_ctx_t *ctx, uint32_t is_busy, uint32_t ev_wake) {
    if (ctx == NULL) {
        return PC_EV_ACTION_DROP;
    }
    uint32_t pend = __atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE);
    if (pend != PC_PENDING_QUEUED && pend != PC_PENDING_DEFERRED) {
        return PC_EV_ACTION_DROP;
    }
    if (is_busy == 0U) {
        ctx->active_enabled = ctx->target_enabled;
        ctx->active_trigger = ctx->target_trigger;
        ctx->active_ms = ctx->target_ms;
        __atomic_store_n(&ctx->pending, PC_PENDING_APPLIED, __ATOMIC_RELEASE);
        PC_ASSERT(ctx->active_enabled <= 1U);
        return PC_EV_ACTION_APPLY;
    }
    if (pend == PC_PENDING_DEFERRED && ev_wake == PC_WAKE_MAGIC) {
        return PC_EV_ACTION_DROP;
    }
    return PC_EV_ACTION_RESERVE;
}

uint32_t pc_mark_deferred(pc_ctx_t *ctx) {
    if (ctx == NULL) {
        return 0U;
    }
    if (__atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE) != PC_PENDING_QUEUED) {
        return 0U;
    }
    __atomic_store_n(&ctx->pending, PC_PENDING_DEFERRED, __ATOMIC_RELEASE);
    return 1U;
}

pc_status_t pc_fail_reserve(pc_ctx_t *ctx, uint32_t ev_seq,
                            uint32_t ev_tag, uint32_t ev_gen,
                            pc_reply_t *out_reply) {
    if (ctx == NULL || out_reply == NULL) {
        return PC_STATUS_ERR_ARG;
    }
    uint32_t pend = __atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE);
    if ((pend != PC_PENDING_QUEUED && pend != PC_PENDING_DEFERRED) ||
        pc_event_matches(ctx, ev_seq, ev_tag, ev_gen) == 0U) {
        return PC_STATUS_ERR_STATE;
    }
    if (pend == PC_PENDING_DEFERRED) {
        ctx->error = PC_ERR_DEFER_RING_FAIL;
        ctx->active_enabled = 0U;
    } else {
        ctx->error = PC_ERR_RING_BUSY;
    }
    return pc_release_with_reply(ctx, pend, (uint16_t)PC_IPC_STATUS_ERR, out_reply);
}

pc_status_t pc_complete_applied(pc_ctx_t *ctx, uint32_t ev_seq,
                                uint32_t ev_tag, uint32_t ev_gen,
                                pc_reply_t *out_reply) {
    if (ctx == NULL || out_reply == NULL) {
        return PC_STATUS_ERR_ARG;
    }
    if (__atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE) != PC_PENDING_APPLIED) {
        return PC_STATUS_ERR_STATE;
    }
    if (pc_event_matches(ctx, ev_seq, ev_tag, ev_gen) == 0U) {
        return PC_STATUS_ERR_STATE;
    }
    return pc_release_with_reply(ctx, PC_PENDING_APPLIED, (uint16_t)PC_IPC_STATUS_OK, out_reply);
}

uint32_t pc_effective_window_ms(const pc_ctx_t *ctx) {
    if (ctx == NULL || ctx->magic != PC_CTX_MAGIC ||
        __atomic_load_n(&ctx->ready, __ATOMIC_ACQUIRE) != 1U) {
        return 0U;
    }
    return pc_clamp_window_ms(__atomic_load_n(&ctx->active_ms, __ATOMIC_ACQUIRE));
}

uint32_t pc_should_discard_raw(uint32_t queue_count, uint32_t format_id,
                               uint32_t pool_alloc, uint32_t pool_free,
                               uint32_t pool_limit) {
    if (queue_count < 2U || pool_limit == 0U) {
        return 0U;
    }
    uint32_t weight = pc_raw_weight(format_id);
    if (weight == 0U) {
        return 0U;
    }
    uint32_t threshold = weight * 2U;
    uint32_t used = (pool_alloc >= pool_free) ? (pool_alloc - pool_free) : 0U;
    if (used > pool_limit) {
        return 1U;
    }
    return ((pool_limit - used) < threshold) ? 1U : 0U;
}

/* Stage-4 type-2 frame whose kept copy develops at stage 6.
 *
 * Only then is "finish VDF at stage 4, run the job at stage 6" valid: at dequeue
 * (0x0047A5C6) the classifier 0x00485F00 routes a kept CapMode-1 type-2 frame to
 * descriptor kind 4/6, and the stage-6 selector 0x00B13A75 picks a table that calls
 * VDF 0x00B15EA0; a deleted frame gets a cleanup table. Every other CapMode (Lo =
 * 0x1A) and classifier route 7 ((+0x617C & 7) != 0) never call VDF at stage 6, so
 * they keep the native stage-4 finish + job. Timeshift frames have +0x5C10 == 0
 * (SelectSequence_Timeshift 0x0048335C). The commit state (+0x66EC) does not
 * matter: committed frames take the same route. */
uint32_t pc_is_precache_frame(const pc_frame_meta_t *meta) {
    if (meta == NULL || meta->stage != 4U || meta->capture_type != 2U) {
        return 0U;
    }
    return ((meta->cap_mode == PC_CAP_MODE_CONT || meta->cap_mode == PC_CAP_MODE_CONT_21) &&
            meta->field_5c10 == 0U &&
            (meta->field_617c & PC_FRAME_617C_ROUTE7_MASK) == 0U) ? 1U : 0U;
}

/* Sony folds CapModes per capture at capture start (0x004750E8: 0x21 -> 1,
 * 2 -> 0x17) and only in the request copy. Lo's 0x1A is a CapMode-1 variant whose
 * stage-6 route never calls VDF, so a precapture request (the same ctx+0xD8F flag
 * that makes frame setup 0x004758AE mark frames type 2) is folded to 1. CapMode 1
 * has no Lo row in its interval switch, so the folded Lo first ran at the Hi+ pace
 * (EXIF 108 ms at 1/30 s); pc_lo_interval_ms() fills that row. */
uint32_t pc_request_cap_mode(uint32_t cap_mode, uint32_t precapture_request) {
    return (cap_mode == PC_CAP_MODE_CONT_LO && precapture_request != 0U) ? PC_CAP_MODE_CONT : cap_mode;
}

/* The CapMode-1 interval switch in 0x004A0264 (CaptureUtilityCommon.cpp) has rows for
 * speed codes 0/1/3 (Hi/Mid/Hi+) but logs FATAL and returns 0 (free-running) for 2 (Lo),
 * so a folded Lo request ran at the Hi+ pace. Only folded Lo precapture requests reach
 * that row; stock Lo uses CapMode 0x1A. */
uint32_t pc_lo_interval_ms(uint32_t native_ms) {
    return (native_ms != 0U) ? native_ms : PC_LO_CONT_INTERVAL_MS;
}

/* Hi/Mid black out during continuous shooting; Hi+ and the folded Lo (CapMode 1,
 * speed code 2) do not, whatever the interval (3.16: Lo 333 ms smooth). Precapture
 * Hi/Mid requests therefore take speed code 2 in the request copy; CAM+0x128 keeps the
 * user's speed, and the speed-2 interval branches send Hi/Mid back to Sony's own
 * Hi/Mid interval code (pc_interval_row). */
uint32_t pc_request_speed_code(uint32_t cap_mode, uint32_t speed, uint32_t precapture_request) {
    return (precapture_request != 0U && cap_mode == PC_CAP_MODE_CONT &&
            (speed == PC_SPEED_HI || speed == PC_SPEED_MID)) ? PC_SPEED_LO : speed;
}

pc_interval_row_t pc_interval_row(uint32_t user_speed) {
    if (user_speed == PC_SPEED_HI) {
        return PC_INTERVAL_ROW_HI;
    }
    return (user_speed == PC_SPEED_MID) ? PC_INTERVAL_ROW_MID : PC_INTERVAL_ROW_LO;
}

pc_status_t pc_token_slot_index(uint32_t handle_va, uint32_t *out_index) {
    if (out_index == NULL || handle_va < PC_HANDLE_BASE_VA) {
        return PC_STATUS_ERR_ARG;
    }
    uint32_t delta = handle_va - PC_HANDLE_BASE_VA;
    if (delta > PC_HANDLE_MAX_SPAN || (delta & 3U) != 0U) {
        return PC_STATUS_ERR_ARG;
    }
    uint32_t idx = (delta >> 2U) * PC_INV17_MOD32;
    if (idx >= PC_HANDLE_POOL_COUNT || idx * PC_HANDLE_STRIDE_BYTES != delta) {
        return PC_STATUS_ERR_ARG;
    }
    *out_index = idx;
    PC_ASSERT(*out_index < PC_HANDLE_POOL_COUNT);
    return PC_STATUS_OK;
}

uint64_t pc_token_load(const pc_token_slot_t *slot) {
    if (slot == NULL) {
        return 0U;
    }
    return __atomic_load_n(&slot->packed, __ATOMIC_ACQUIRE);
}

pc_vdf_action_t pc_vdf_step_stage4(pc_token_slot_t *slot, const pc_vdf_input_t *in) {
    if (slot == NULL || in == NULL || pc_owner_valid(in->owner) == 0U) {
        return PC_VDF_ACT_NATIVE;
    }
    if (in->is_type2 == 0U) {
        return PC_VDF_ACT_NATIVE;
    }
    uint64_t desired = pc_pack_u32_pair(in->owner | PC_TOKEN_STATE_RESERVED, in->tag);
    for (uint32_t spin = 0U; spin < PC_ATOMIC_MAX_SPINS; ++spin) {
        uint64_t current = __atomic_load_n(&slot->packed, __ATOMIC_ACQUIRE);
        if (pc_packed_matches_owner(current, in->owner, in->tag) != 0U) {
            return PC_VDF_ACT_SKIP;
        }
        if (pc_packed_is_empty(current) == 0U) {
            return (pc_packed_is_empty(in->snap_packed) != 0U) ? PC_VDF_ACT_SKIP : PC_VDF_ACT_NATIVE;
        }
        if (pc_packed_is_empty(in->snap_packed) == 0U || current != in->snap_packed) {
            return PC_VDF_ACT_SKIP;
        }
        if (in->early_ok == 0U) {
            /* Fallback path (e.g. VDF gate closed): preserve upstream Stage 4 + Stage 6
             * native semantics by leaving EMPTY@epoch untouched so Stage 6 still runs. */
            return PC_VDF_ACT_NATIVE;
        }
        if (__atomic_compare_exchange_n(&slot->packed, &current, desired, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return PC_VDF_ACT_EARLY_FINISH;
        }
    }
    return PC_VDF_ACT_SKIP;
}

pc_vdf_action_t pc_vdf_step_stage6(pc_token_slot_t *slot, const pc_vdf_input_t *in) {
    if (slot == NULL || in == NULL || pc_owner_valid(in->owner) == 0U) {
        return PC_VDF_ACT_NATIVE;
    }
    uint64_t handoff = pc_pack_u32_pair(in->owner | PC_TOKEN_STATE_HANDOFF, in->tag);
    uint64_t consumed = pc_pack_u32_pair(in->owner | PC_TOKEN_STATE_CONSUMED, in->tag);
    for (uint32_t spin = 0U; spin < PC_ATOMIC_MAX_SPINS; ++spin) {
        uint64_t current = __atomic_load_n(&slot->packed, __ATOMIC_ACQUIRE);
        if (pc_packed_is_empty(current) != 0U) {
            if (in->is_type2 == 0U) {
                return PC_VDF_ACT_NATIVE;
            }
            if (pc_packed_is_empty(in->snap_packed) == 0U || current != in->snap_packed) {
                return PC_VDF_ACT_SKIP;
            }
            if (__atomic_compare_exchange_n(&slot->packed, &current, consumed, 0,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                return PC_VDF_ACT_NATIVE;
            }
            continue;
        }
        if (pc_packed_matches_owner(current, in->owner, in->tag) == 0U) {
            return (pc_packed_is_empty(in->snap_packed) != 0U) ? PC_VDF_ACT_SKIP : PC_VDF_ACT_NATIVE;
        }
        uint32_t state = (uint32_t)(current & PC_TOKEN_STATE_MASK);
        if (state == PC_TOKEN_STATE_READY) {
            if (__atomic_compare_exchange_n(&slot->packed, &current, consumed, 0,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                return PC_VDF_ACT_RUN_JOB;
            }
            continue;
        }
        if (state == PC_TOKEN_STATE_RESERVED) {
            if (__atomic_compare_exchange_n(&slot->packed, &current, handoff, 0,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                return PC_VDF_ACT_SKIP;
            }
            continue;
        }
        return PC_VDF_ACT_SKIP;
    }
    return PC_VDF_ACT_SKIP;
}

pc_token_commit_t pc_token_commit(pc_token_slot_t *slot, uint32_t owner, uint32_t tag) {
    if (slot == NULL || pc_owner_valid(owner) == 0U) {
        return PC_COMMIT_ERR_ARG;
    }
    uint64_t exp_reserved = pc_pack_u32_pair(owner | PC_TOKEN_STATE_RESERVED, tag);
    uint64_t exp_handoff = pc_pack_u32_pair(owner | PC_TOKEN_STATE_HANDOFF, tag);
    uint64_t ready = pc_pack_u32_pair(owner | PC_TOKEN_STATE_READY, tag);
    uint64_t consumed = pc_pack_u32_pair(owner | PC_TOKEN_STATE_CONSUMED, tag);
    for (uint32_t spin = 0U; spin < PC_ATOMIC_MAX_SPINS; ++spin) {
        uint64_t current = __atomic_load_n(&slot->packed, __ATOMIC_ACQUIRE);
        if (current == exp_reserved) {
            if (__atomic_compare_exchange_n(&slot->packed, &current, ready, 0,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                return PC_COMMIT_READY;
            }
            continue;
        }
        if (current == exp_handoff) {
            if (__atomic_compare_exchange_n(&slot->packed, &current, consumed, 0,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                return PC_COMMIT_RUN_JOB;
            }
            continue;
        }
        return PC_COMMIT_INVALIDATED;
    }
    return PC_COMMIT_INVALIDATED;
}

void pc_token_clear(pc_token_slot_t *slot, uint32_t *alloc_seq) {
    if (slot == NULL || alloc_seq == NULL) {
        return;
    }
    uint32_t epoch = __atomic_add_fetch(alloc_seq, 1U, __ATOMIC_ACQ_REL);
    if (epoch == 0U) {
        epoch = __atomic_add_fetch(alloc_seq, 1U, __ATOMIC_ACQ_REL);
    }
    __atomic_store_n(&slot->packed, pc_pack_u32_pair(0U, epoch), __ATOMIC_RELEASE);
}

void pc_pair_mark(pc_pair_state_t *pair, uint32_t owner, uint32_t slot, uint8_t g_f1) {
    uint8_t mode = (uint8_t)(g_f1 & 0x71U);
    uint32_t valid_mode = (mode == (PC_TRIGGER_MASK_HALFPRESS | 1U) ||
                           mode == (PC_TRIGGER_MASK_AFON | 1U) ||
                           mode == (PC_TRIGGER_MASK_BOTH | 1U)) ? 1U : 0U;
    if (pair == NULL || slot >= PC_PAIR_SLOT_COUNT || valid_mode == 0U) {
        return;
    }
    uint32_t bit = 1U << slot;
    for (uint32_t spin = 0U; spin < PC_ATOMIC_MAX_SPINS; ++spin) {
        uint64_t current = __atomic_load_n(&pair->packed, __ATOMIC_ACQUIRE);
        uint32_t cur_owner = (uint32_t)(current & 0xFFFFFFFFU);
        uint32_t cur_mask = (uint32_t)(current >> 32U);
        if (cur_owner != owner && cur_mask != 0U) {
            return;
        }
        uint64_t next = pc_pack_u32_pair(owner, cur_mask | bit);
        if (__atomic_compare_exchange_n(&pair->packed, &current, next, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return;
        }
    }
}

void pc_pair_consume(pc_pair_state_t *pair, uint32_t owner, uint32_t slot) {
    if (pair == NULL || slot >= PC_PAIR_SLOT_COUNT) {
        return;
    }
    uint32_t bit = 1U << slot;
    for (uint32_t spin = 0U; spin < PC_ATOMIC_MAX_SPINS; ++spin) {
        uint64_t current = __atomic_load_n(&pair->packed, __ATOMIC_ACQUIRE);
        uint32_t cur_owner = (uint32_t)(current & 0xFFFFFFFFU);
        uint32_t cur_mask = (uint32_t)(current >> 32U);
        if (cur_owner != owner) {
            return;
        }
        uint64_t next = pc_pack_u32_pair(cur_owner, cur_mask & ~bit);
        if (__atomic_compare_exchange_n(&pair->packed, &current, next, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return;
        }
    }
}

uint32_t pc_pair_should_bypass(const pc_pair_state_t *pair, uint32_t owner,
                               uint32_t slot, uint32_t active_flag,
                               uint8_t entry_flag) {
    if (pair == NULL || slot >= PC_PAIR_SLOT_COUNT ||
        active_flag != 0U || entry_flag != 0U) {
        return 0U;
    }
    uint64_t current = __atomic_load_n(&pair->packed, __ATOMIC_ACQUIRE);
    uint32_t cur_owner = (uint32_t)(current & 0xFFFFFFFFU);
    uint32_t cur_mask = (uint32_t)(current >> 32U);
    return (cur_owner == owner && ((cur_mask & (1U << slot)) != 0U)) ? 1U : 0U;
}

uint32_t pc_fastoff_eligible(const pc_ctx_t *ctx, const pc_pair_state_t *pair,
                             const pc_shooting_pkt_t *pkt, uint8_t g_f0,
                             uint8_t g_f1, uint32_t ctrl_1c, uint32_t ctrl_0c,
                             uint32_t ctrl_3c, uint8_t capcon_2d) {
    if (ctx == NULL || pair == NULL || pkt == NULL) {
        return 0U;
    }
    if (pkt->kind != PC_IPC_KIND_CMD || pkt->cmd != PC_IPC_CMD_SHOOTING || pkt->enabled != 0U) {
        return 0U;
    }
    if (ctx->magic != PC_CTX_MAGIC ||
        __atomic_load_n(&ctx->ready, __ATOMIC_ACQUIRE) != 1U ||
        __atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE) != PC_PENDING_IDLE ||
        __atomic_load_n(&ctx->active_enabled, __ATOMIC_ACQUIRE) != 0U) {
        return 0U;
    }
    uint32_t pair_mask = (uint32_t)(__atomic_load_n(&pair->packed, __ATOMIC_ACQUIRE) >> 32U);
    return ((g_f0 & 0x10U) == 0U &&
            (g_f1 & 0x01U) == 0U &&
            ctrl_1c == 0U &&
            ctrl_0c == 0U &&
            ctrl_3c == 0U &&
            pair_mask == 0U &&
            capcon_2d == 0U) ? 1U : 0U;
}

/* Static definitions. */

static uint64_t pc_pack_u32_pair(uint32_t low, uint32_t high) {
    return ((uint64_t)high << 32U) | (uint64_t)low;
}

static uint32_t pc_owner_valid(uint32_t owner) {
    return (owner != 0U && (owner & PC_FRAME_ALIGN_MASK) == 0U) ? 1U : 0U;
}

static uint32_t pc_packed_is_empty(uint64_t packed) {
    return ((uint32_t)(packed & 0xFFFFFFFFU) == 0U) ? 1U : 0U;
}

static uint32_t pc_packed_matches_owner(uint64_t packed, uint32_t owner, uint32_t tag) {
    if (pc_packed_is_empty(packed) != 0U) {
        return 0U;
    }
    uint32_t cur_owner = (uint32_t)(packed & 0xFFFFFFFFU) & ~PC_TOKEN_STATE_MASK;
    uint32_t cur_tag = (uint32_t)(packed >> 32U);
    return (cur_owner == owner && cur_tag == tag) ? 1U : 0U;
}

static uint32_t pc_raw_weight(uint32_t format_id) {
    switch (format_id) {
    case PC_RAW_FMT_COMP:
        return 1U;
    case PC_RAW_FMT_LOSSLESS:
        return 2U;
    case PC_RAW_FMT_UNCOMP:
        return 4U;
    default:
        return 0U;
    }
}

/* Snapshot immutable reply fields while still owning expected_pending, then
 * release pending -> IDLE in a single ACQ_REL CAS commit point. */
static pc_status_t pc_release_with_reply(pc_ctx_t *ctx, uint32_t expected_pending,
                                         uint16_t status_word, pc_reply_t *out_reply) {
    PC_ASSERT(ctx != NULL && out_reply != NULL);
    pc_reply_t snap = {
        .seq = ctx->seq,
        .route = ctx->route,
        .cmd = (uint16_t)ctx->pid,
        .status = status_word
    };
    uint32_t expected = expected_pending;
    if (!__atomic_compare_exchange_n(&ctx->pending, &expected, PC_PENDING_IDLE, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return PC_STATUS_ERR_STATE;
    }
    *out_reply = snap;
    return PC_STATUS_OK;
}
