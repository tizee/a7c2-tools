/* CP-side C11 hook implementations bridging thin ARM Thumb-2 stubs to pc_core.
 *
 * Linked into A7_FIXED RX code arena (0x02701000); accesses runtime state in
 * A7_FIXED RW/XN state arena (0x02880000).
 */
#include "pc_core.h"

/* Native ILCE-7CM2 2.01 CP hardware/RTOS global addresses. */
#define CP_G_VA             0x01A533A4U
#define CP_CTRL_VA          0x01A45C70U
#define CP_CAPCON_ROOT_VA   0x01A52C40U
#define CP_RAW_POOL_VA      0x01A3F380U
#define CP_VDF_GATE_VA      0x01A53417U
#define CP_VDF_STATE_VA     0x01A3AB08U
#define CP_HANDLE_POOL_VA   0x01A31F40U

#define CP_ENQUEUE_TARGET   0x900302D9U
#define CP_EVENT_CODE_8206  0x00008206U
#define CP_PID4063_SET_LR   0x008DA94BU
#define CP_PID4063_SHT_LR   0x008DA957U
#define CP_FASTOFF_LR       0x0035D07DU

/* Native CP firmware Thumb entry points (bit 0 = 1 for Thumb interworking).
 * Invoked via typed function pointers so Thumb-2 emits movw/movt + blx without
 * relying on linker range-extension thunks across the >16 MiB A7_FIXED gap.
 */
#define CP_FN_ROUTE_VA              0x00BEC02BU
#define CP_FN_SEND_VA               0x008DAA15U
#define CP_FN_ENQUEUE_VA            0x004B5FE5U
#define CP_FN_IDLE_VA               0x00B22031U
#define CP_FN_RESERVE_RING_VA       0x00B1FEAFU
#define CP_FN_CAPCON_DISPATCH_VA    0x004B4CF1U
#define CP_FN_PRUNE_VA              0x0047A2FDU
#define CP_FN_DISCARD_VA            0x0047A419U
#define CP_FN_DEV_STATE_GETTER_VA   0x006E4FFBU

static uint32_t native_cp_route(const void *req) {
    typedef uint32_t (*fn_t)(const void *);
    return ((fn_t)(uintptr_t)CP_FN_ROUTE_VA)(req);
}

static void native_cp_send(const void *pkt, uint32_t len, uint32_t route) {
    typedef void (*fn_t)(const void *, uint32_t, uint32_t);
    ((fn_t)(uintptr_t)CP_FN_SEND_VA)(pkt, len, route);
}

static uint32_t native_cp_enqueue(void *ctx, uint32_t target, const void *ev, uint32_t len) {
    typedef uint32_t (*fn_t)(void *, uint32_t, const void *, uint32_t);
    return ((fn_t)(uintptr_t)CP_FN_ENQUEUE_VA)(ctx, target, ev, len);
}

static uint32_t native_cp_idle(void *obj) {
    typedef uint32_t (*fn_t)(void *);
    return ((fn_t)(uintptr_t)CP_FN_IDLE_VA)(obj);
}

static uint32_t native_cp_reserve_ring(void *ring, const void *ev) {
    typedef uint32_t (*fn_t)(void *, const void *);
    return ((fn_t)(uintptr_t)CP_FN_RESERVE_RING_VA)(ring, ev);
}

static void native_cp_capcon_dispatch(void *obj, const void *ev) {
    typedef void (*fn_t)(void *, const void *);
    ((fn_t)(uintptr_t)CP_FN_CAPCON_DISPATCH_VA)(obj, ev);
}

static void native_cp_prune(void *owner) {
    typedef void (*fn_t)(void *);
    ((fn_t)(uintptr_t)CP_FN_PRUNE_VA)(owner);
}

static void native_cp_discard(void *owner, uint32_t count) {
    typedef void (*fn_t)(void *, uint32_t);
    ((fn_t)(uintptr_t)CP_FN_DISCARD_VA)(owner, count);
}

static uint32_t native_cp_device_state_getter(void) {
    typedef uint32_t (*fn_t)(void);
    return ((fn_t)(uintptr_t)CP_FN_DEV_STATE_GETTER_VA)();
}

static pc_arena_state_t *pc_arena(void) {
    return (pc_arena_state_t *)(uintptr_t)PC_STATE_BASE_VA;
}

static uint32_t rd_u32(uintptr_t addr) {
    return *(const volatile uint32_t *)addr;
}

static uint8_t rd_u8(uintptr_t addr) {
    return *(const volatile uint8_t *)addr;
}

static uint16_t rd_u16(uintptr_t addr) {
    return *(const volatile uint16_t *)addr;
}

static void wr_u8(uintptr_t addr, uint8_t val) {
    *(volatile uint8_t *)addr = val;
}

static void wr_u32(uintptr_t addr, uint32_t val) {
    *(volatile uint32_t *)addr = val;
}

static void send_reply_words(uint16_t cmd, uint32_t seq, uint32_t status, uint32_t route) {
    uint32_t pkt[3];
    pkt[0] = 1U | ((uint32_t)cmd << 16U);
    pkt[1] = seq;
    pkt[2] = status;
    native_cp_send(pkt, 12U, route);
}

static void send_reply(const pc_reply_t *reply) {
    send_reply_words(reply->cmd, reply->seq, reply->status, reply->route);
}

static uintptr_t load_valid_frame(uintptr_t handle) {
    uintptr_t frame = (uintptr_t)rd_u32(handle);
    if (frame == 0U || (frame & PC_FRAME_ALIGN_MASK) != 0U) {
        return 0U;
    }
    return frame;
}

static void read_frame_meta(uint32_t stage, uintptr_t frame, pc_frame_meta_t *out) {
    out->stage = stage;
    out->capture_type = rd_u32(frame + 0x66E8U);
    out->cap_mode = rd_u32(frame + 0x210U);
    out->field_5c10 = rd_u32(frame + 0x5C10U);
    out->field_617c = rd_u32(frame + 0x617CU);
}

/* Public C hook entry points invoked by thin cp_stubs.S adapters. */

uint32_t pc_cp_setting_entry(const pc_setting_pkt_t *pkt, uint32_t caller_lr) {
    if (caller_lr == CP_PID4063_SET_LR) {
        return 1U;
    }
    (void)pc_apply_setting(&pc_arena()->ctx, pkt);
    return 1U;
}

uint32_t pc_cp_shooting_entry(const pc_shooting_pkt_t *pkt, uint32_t caller_lr) {
    if (caller_lr == CP_PID4063_SHT_LR) {
        return 1U;
    }
    pc_ctx_t *ctx = &pc_arena()->ctx;
    uint32_t route = native_cp_route(pkt);
    uint32_t gen = 0U;
    if (pc_begin_shooting(ctx, pkt, route, &gen) != PC_STATUS_OK) {
        send_reply_words(pkt->cmd, pkt->seq, PC_IPC_STATUS_ERR, route);
        return 1U;
    }
    uint32_t ev[8] = {0U, CP_EVENT_CODE_8206, pkt->seq, PC_EVENT_TAG, gen, 0U, 0U, 0U};
    if (native_cp_enqueue(ctx, CP_ENQUEUE_TARGET, ev, 32U) != 0U) {
        pc_reply_t reply = {0};
        if (pc_abort_queued(ctx, gen, &reply) == PC_STATUS_OK) {
            send_reply(&reply);
        }
    }
    return 1U;
}

uint32_t pc_cp_fastoff_entry(const pc_shooting_pkt_t *pkt, uint32_t caller_lr) {
    if (caller_lr == CP_FASTOFF_LR) {
        pc_arena_state_t *arena = pc_arena();
        uint8_t g_f0 = rd_u8(CP_G_VA + 0xF0U);
        uint8_t g_f1 = rd_u8(CP_G_VA + 0xF1U);
        uint32_t ctrl_1c = rd_u32(CP_CTRL_VA + 0x1CU);
        uint32_t ctrl_0c = rd_u32(CP_CTRL_VA + 0x0CU);
        uint32_t ctrl_3c = rd_u8(CP_CTRL_VA + 0x3CU);
        uint8_t capcon_2d = rd_u8(CP_CAPCON_ROOT_VA + 0x2DU);
        if (pc_fastoff_eligible(&arena->ctx, &arena->pair, pkt,
                                g_f0, g_f1, ctrl_1c, ctrl_0c, ctrl_3c, capcon_2d) != 0U) {
            uint32_t route = native_cp_route(pkt);
            send_reply_words(pkt->cmd, pkt->seq, PC_IPC_STATUS_OK, route);
            return 1U;
        }
    }
    return pc_cp_shooting_entry(pkt, caller_lr);
}

/* Returns 0 to resume original CAPCON path (loading r6=G), 1 to jump to exit. */
uint32_t pc_cp_event_entry_impl(const uint32_t *ev, const uint32_t *capcon) {
    if (ev[2] != PC_EVENT_TAG) {
        return 0U;
    }
    pc_ctx_t *ctx = &pc_arena()->ctx;
    uint32_t pend = __atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE);
    if ((pend != PC_PENDING_QUEUED && pend != PC_PENDING_DEFERRED) ||
        pc_event_matches(ctx, ev[1], ev[2], ev[3]) == 0U) {
        return 1U;
    }
    uint32_t busy = (native_cp_idle((void *)(uintptr_t)capcon[3]) != 0U ||
                     rd_u32(CP_CTRL_VA + 28U) != 0U ||
                     rd_u32(CP_CTRL_VA + 12U) != 0U ||
                     rd_u8(CP_CTRL_VA + 60U) != 0U) ? 1U : 0U;
    pc_event_action_t act = pc_event_step(ctx, busy, ev[4]);
    if (act == PC_EV_ACTION_APPLY) {
        uint8_t f1_val = (uint8_t)(ctx->active_trigger | ctx->active_enabled);
        uint8_t f0_val = (uint8_t)((rd_u8(CP_G_VA + 0xF0U) & ~0x10U) |
                                   (ctx->active_enabled << 4U));
        wr_u8(CP_G_VA + 0xF1U, f1_val);
        wr_u8(CP_G_VA + 0xF0U, f0_val);
        return 0U;
    }
    if (act == PC_EV_ACTION_DROP) {
        return 1U;
    }
    if (native_cp_reserve_ring((void *)(uintptr_t)capcon[1], ev) != 0U) {
        pc_reply_t reply = {0};
        if (pc_fail_reserve(ctx, ev[1], ev[2], ev[3], &reply) == PC_STATUS_OK) {
            send_reply(&reply);
        }
        return 1U;
    }
    if (pc_mark_deferred(ctx) != 0U) {
        wr_u8(CP_G_VA + 0xF1U, (uint8_t)(rd_u8(CP_G_VA + 0xF1U) & ~1U));
        return 0U;
    }
    return 1U;
}

void pc_cp_event_done_impl(const uint32_t *ev) {
    pc_reply_t reply = {0};
    if (pc_complete_applied(&pc_arena()->ctx, ev[1], ev[2], ev[3], &reply) == PC_STATUS_OK) {
        send_reply(&reply);
    }
}

uint32_t pc_cp_time_config_impl(uintptr_t ctrl) {
    uint32_t ms = pc_effective_window_ms(&pc_arena()->ctx);
    if (ms == 0U) {
        return 0U;
    }
    wr_u32(ctrl + 20U, 0U);
    wr_u32(ctrl + 24U, ms);
    return 1U;
}

/* Returns 1 if handled (do not call original_busy_reject), 0 to fall through. */
uint32_t pc_cp_busy_reject_impl(void *obj, const uint32_t *ev) {
    if (ev[0] != CP_EVENT_CODE_8206 || ev[2] != PC_EVENT_TAG) {
        return 0U;
    }
    pc_ctx_t *ctx = &pc_arena()->ctx;
    uint32_t pend = __atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE);
    if ((pend == PC_PENDING_QUEUED || pend == PC_PENDING_DEFERRED) &&
        pc_event_matches(ctx, ev[1], ev[2], ev[3]) != 0U) {
        native_cp_capcon_dispatch(obj, ev);
    }
    return 1U;
}

void pc_cp_worker_post_impl(uintptr_t ctrl) {
    pc_ctx_t *ctx = &pc_arena()->ctx;
    if (__atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE) != PC_PENDING_DEFERRED) {
        return;
    }
    if (rd_u32(ctrl + 28U) != 0U || rd_u32(ctrl + 12U) != 0U || rd_u8(CP_CTRL_VA + 60U) != 0U) {
        return;
    }
    uint32_t seq = ctx->seq;
    uint32_t gen = ctx->generation;
    if (__atomic_load_n(&ctx->pending, __ATOMIC_ACQUIRE) != PC_PENDING_DEFERRED ||
        ctx->generation != gen || ctx->seq != seq) {
        return;
    }
    uint32_t ev[8] = {0U, CP_EVENT_CODE_8206, seq, PC_EVENT_TAG, gen, PC_WAKE_MAGIC, 0U, 0U};
    if (native_cp_enqueue((void *)ctrl, CP_ENQUEUE_TARGET, ev, 32U) != 0U) {
        __atomic_store_n(&ctx->error, PC_ERR_WAKE_ENQUEUE_FAIL, __ATOMIC_RELEASE);
    }
}

uint32_t pc_cp_stop_f1_impl(uintptr_t g_ptr, uint32_t flag_r6) {
    uint32_t val = rd_u8(g_ptr + 0xF1U);
    if (flag_r6 == 0U &&
        __atomic_load_n(&pc_arena()->ctx.pending, __ATOMIC_ACQUIRE) == PC_PENDING_DEFERRED) {
        val |= 1U;
    }
    return val;
}

void pc_cp_raw_pressure_impl(uintptr_t owner) {
    native_cp_prune((void *)owner);
    uint32_t qcount = rd_u32(owner + 0x0CU);
    if (qcount < 2U) {
        return;
    }
    uintptr_t node = (uintptr_t)rd_u32(owner + 0x08U);
    uintptr_t item = (uintptr_t)rd_u32(node + 0x08U);
    if (item == 0U) {
        return;
    }
    uintptr_t frame = (uintptr_t)rd_u32(item);
    uint32_t fmt = rd_u32(frame + 0x5EC4U);
    uint32_t alloc = rd_u32(CP_RAW_POOL_VA + 0x1CU);
    uint32_t freed = rd_u32(CP_RAW_POOL_VA + 0x20U);
    uint32_t limit = rd_u32(CP_RAW_POOL_VA + 0x24U);
    if (pc_should_discard_raw(qcount, fmt, alloc, freed, limit) != 0U) {
        native_cp_discard((void *)owner, 1U);
    }
}

static uint32_t cp_dispatch_vdf_action(pc_vdf_action_t act) {
    switch (act) {
    case PC_VDF_ACT_RUN_JOB:
        return 2U;
    case PC_VDF_ACT_SKIP:
        return 1U;
    case PC_VDF_ACT_NATIVE:
    case PC_VDF_ACT_EARLY_FINISH:
    default:
        return 0U;
    }
}

static uint32_t cp_handle_stage4(pc_token_slot_t *slot, uint64_t snap_packed,
                                 uintptr_t frame, uint32_t tag, uint32_t stage) {
    pc_frame_meta_t meta = {0};
    read_frame_meta(stage, frame, &meta);
    uint32_t is_type2 = (meta.capture_type == 2U) ? 1U : 0U;
    uintptr_t dev = 0U;
    uintptr_t finish_va = 0U;
    if (is_type2 != 0U && pc_is_precache_frame(&meta) != 0U &&
        (rd_u8(CP_VDF_GATE_VA) & 1U) == 0U) {
        uint32_t vdf_st = rd_u32(CP_VDF_STATE_VA);
        if (vdf_st >= 3U && vdf_st <= 4U) {
            dev = (uintptr_t)native_cp_device_state_getter();
            uintptr_t vtbl = (dev != 0U) ? (uintptr_t)rd_u32(dev) : 0U;
            finish_va = (vtbl != 0U) ? (uintptr_t)rd_u32(vtbl + 0x1CU) : 0U;
        }
    }
    pc_vdf_input_t in = {
        .snap_packed = snap_packed,
        .owner = (uint32_t)frame,
        .tag = tag,
        .is_type2 = is_type2,
        .early_ok = (finish_va != 0U) ? 1U : 0U
    };
    pc_vdf_action_t act = pc_vdf_step_stage4(slot, &in);
    if (act != PC_VDF_ACT_EARLY_FINISH) {
        return cp_dispatch_vdf_action(act);
    }
    typedef void (*vdf_finish_fn)(void *self);
    ((vdf_finish_fn)finish_va)((void *)dev);
    return (pc_token_commit(slot, (uint32_t)frame, tag) == PC_COMMIT_RUN_JOB) ? 2U : 1U;
}

/* Returns 0=original (0x00B15EA5), 1=early skip (return 0), 2=skip VDF and run job. */
uint32_t pc_cp_capture_done_impl(uintptr_t handle) {
    uint32_t idx = 0U;
    if (pc_token_slot_index((uint32_t)handle, &idx) != PC_STATUS_OK) {
        return 0U;
    }
    pc_token_slot_t *slot = &pc_arena()->tokens[idx];
    /* Snapshot epoch-tagged slot BEFORE reading handle->stage/frame so any concurrent
     * cp_pool_allocate_clear() advances epoch and fences our CAS atomically. */
    uint64_t snap_packed = pc_token_load(slot);
    uint32_t stage = rd_u32(handle + 0x20U);
    if (stage != 4U && stage != 6U) {
        return 0U;
    }
    uintptr_t frame = load_valid_frame(handle);
    if (frame == 0U) {
        return 0U;
    }
    uint32_t tag = rd_u32(frame + 0x208U);
    if (stage == 6U) {
        pc_vdf_input_t in = {
            .snap_packed = snap_packed,
            .owner = (uint32_t)frame,
            .tag = tag,
            .is_type2 = (rd_u32(frame + 0x66E8U) == 2U) ? 1U : 0U,
            .early_ok = 0U
        };
        return cp_dispatch_vdf_action(pc_vdf_step_stage6(slot, &in));
    }
    return cp_handle_stage4(slot, snap_packed, frame, tag, stage);
}

void pc_cp_pool_alloc_clear_impl(uint32_t pool_va, uint32_t handle_va) {
    uint32_t idx = 0U;
    if (pool_va == CP_HANDLE_POOL_VA && pc_token_slot_index(handle_va, &idx) == PC_STATUS_OK) {
        pc_arena_state_t *arena = pc_arena();
        pc_token_clear(&arena->tokens[idx], &arena->token_alloc_seq);
    }
}

/* Patch-level boundary guard: avoids dereferencing an invalid frame inside our
 * hook; returning 0U hands off to stock 0x00B17427 (whose caller contract assumes
 * a valid frame pointer). */
uint32_t pc_cp_lamp_suppress_impl(uintptr_t handle) {
    uintptr_t frame = load_valid_frame(handle);
    if (frame == 0U) {
        return 0U;
    }
    pc_frame_meta_t meta = {0};
    read_frame_meta(rd_u32(handle + 0x20U), frame, &meta);
    return pc_is_precache_frame(&meta);
}

/* Capture start 0x0047511C, r0 = capture context (CP 0x00B0E1A4). Returns the
 * request CapMode the stock code was about to load from ctx+0x158. */
uint32_t pc_cp_capmode_fold_impl(uintptr_t ctx) {
    uint32_t precapture = rd_u8(ctx + 0xD8FU);
    uint32_t cap_mode = pc_request_cap_mode(rd_u32(ctx + 0x158U), precapture);
    wr_u32(ctx + 0x158U, cap_mode);
    wr_u32(ctx + 0x148U, pc_request_speed_code(cap_mode, rd_u32(ctx + 0x148U), precapture));
    return cap_mode;
}

#define CP_LO_INTERVAL_TABLE_VA 0x0110F5E8U   /* Sony's Lo row: u16 ms pointers [row][col] */
#define CP_LO_INTERVAL_ROWS     4U
#define CP_LO_INTERVAL_COLS     2U

/* Speed-2 branch of the CapMode-1 interval switch (0x004A03E4); r6 = row, r5 = column,
 * the same indices the Hi/Mid/Hi+ rows use. Returns the interval in ms. */
uint32_t pc_cp_lo_interval_impl(uint32_t row, uint32_t col) {
    uint32_t native_ms = 0U;
    if (row < CP_LO_INTERVAL_ROWS && col < CP_LO_INTERVAL_COLS) {
        uintptr_t entry = rd_u32(CP_LO_INTERVAL_TABLE_VA + (row * CP_LO_INTERVAL_COLS + col) * 4U);
        if (entry != 0U) {
            native_ms = rd_u16(entry);
        }
    }
    return pc_lo_interval_ms(native_ms);
}

#define CP_CAM_VA 0x0165A720U   /* camera settings; +0x128 = user's speed code */

/* Speed-2 interval branches (0x004A03E4, 0x004A0436): returns pc_interval_row_t. */
uint32_t pc_cp_interval_row_impl(void) {
    return (uint32_t)pc_interval_row(rd_u32(CP_CAM_VA + 0x128U));
}

void pc_cp_pair_mark_impl(uint32_t owner, uint32_t slot) {
    pc_pair_mark(&pc_arena()->pair, owner, slot, rd_u8(CP_G_VA + 0xF1U));
}

void pc_cp_pair_consume_impl(uint32_t owner, uint32_t slot) {
    pc_pair_consume(&pc_arena()->pair, owner, slot);
}

uint32_t pc_cp_pair_fallback_impl(uintptr_t owner, uint32_t slot, uintptr_t table_r4) {
    uint32_t active_flag = rd_u32(owner + 0x288U);
    uint8_t entry_flag = rd_u8(table_r4 + ((uintptr_t)slot << 4U) + 0x14U);
    return pc_pair_should_bypass(&pc_arena()->pair, (uint32_t)owner, slot, active_flag, entry_flag);
}
