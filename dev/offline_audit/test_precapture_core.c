/* Host ASan+UBSan unit and boundary tests for src/precapture/native/pc_core.c. */
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>

#include "pc_core.h"

static void test_time_and_clamping(void) {
    uint32_t ms = 0U;
    assert(pc_time_ms_for_index(0U, NULL) == PC_STATUS_ERR_ARG);
    assert(pc_time_ms_for_index(PC_TIME_TABLE_LEN, &ms) == PC_STATUS_ERR_ARG);
    assert(pc_time_ms_for_index(UINT32_MAX, &ms) == PC_STATUS_ERR_ARG);

    assert(pc_time_ms_for_index(0U, &ms) == PC_STATUS_OK && ms == 5U);
    assert(pc_time_ms_for_index(13U, &ms) == PC_STATUS_OK && ms == 400U);
    /* Index 14 must be real 500ms (restored from upstream 800ms override). */
    assert(pc_time_ms_for_index(14U, &ms) == PC_STATUS_OK && ms == 500U);
    assert(pc_time_ms_for_index(17U, &ms) == PC_STATUS_OK && ms == 800U);
    assert(pc_time_ms_for_index(19U, &ms) == PC_STATUS_OK && ms == 1000U);

    assert(pc_clamp_window_ms(0U) == 0U);
    assert(pc_clamp_window_ms(5U) == 5U);
    assert(pc_clamp_window_ms(500U) == 500U);
    assert(pc_clamp_window_ms(800U) == 800U);
    assert(pc_clamp_window_ms(801U) == 800U);
    assert(pc_clamp_window_ms(1000U) == 800U);
    assert(pc_clamp_window_ms(UINT32_MAX) == 800U);
}

static void test_setting_and_shooting_state_machine(void) {
    pc_ctx_t ctx;
    memset(&ctx, 0, sizeof ctx);
    assert(pc_ctx_init(NULL) == PC_STATUS_ERR_ARG);
    assert(pc_ctx_init(&ctx) == PC_STATUS_OK);
    assert(ctx.magic == PC_CTX_MAGIC && ctx.ready == 1U);
    assert(ctx.staged_ms == PC_DEFAULT_WINDOW_MS);
    assert(ctx.active_ms == PC_DEFAULT_WINDOW_MS);
    assert(pc_effective_window_ms(&ctx) == PC_DEFAULT_WINDOW_MS);

    /* Setting validation boundaries. */
    uint32_t mask = 0U;
    assert(pc_trigger_mask_from_code(0U, &mask) == PC_STATUS_ERR_ARG);
    assert(pc_trigger_mask_from_code(4U, &mask) == PC_STATUS_ERR_ARG);
    assert(pc_trigger_mask_from_code(1U, NULL) == PC_STATUS_ERR_ARG);
    assert(pc_trigger_mask_from_code(1U, &mask) == PC_STATUS_OK && mask == 0x40U);
    assert(pc_trigger_mask_from_code(2U, &mask) == PC_STATUS_OK && mask == 0x10U);
    assert(pc_trigger_mask_from_code(3U, &mask) == PC_STATUS_OK && mask == 0x20U);

    pc_setting_pkt_t set_pkt = {PC_IPC_KIND_CMD, 0U, PC_IPC_CMD_SETTING, 10U, 1U, 300U};
    assert(pc_apply_setting(NULL, &set_pkt) == PC_STATUS_ERR_ARG);
    assert(pc_apply_setting(&ctx, NULL) == PC_STATUS_ERR_ARG);
    assert(pc_apply_setting(&ctx, &set_pkt) == PC_STATUS_OK);
    assert(ctx.staged_trigger == 0x40U && ctx.staged_ms == 300U && ctx.error == PC_ERR_NONE);

    pc_setting_pkt_t bad_set = set_pkt;
    bad_set.window_ms = 4U;
    assert(pc_apply_setting(&ctx, &bad_set) == PC_STATUS_ERR_ARG && ctx.error == PC_ERR_BAD_SETTING);
    bad_set.window_ms = 1001U;
    assert(pc_apply_setting(&ctx, &bad_set) == PC_STATUS_ERR_ARG);
    bad_set.window_ms = 500U;
    bad_set.trigger_code = 0U;
    assert(pc_apply_setting(&ctx, &bad_set) == PC_STATUS_ERR_ARG);

    /* Shooting IDLE -> QUEUED -> APPLIED -> IDLE with immutable reply snapshot. */
    pc_shooting_pkt_t sht_pkt = {PC_IPC_KIND_CMD, 0U, PC_IPC_CMD_SHOOTING, 42U, 1U};
    uint32_t gen = 0U;
    pc_reply_t reply = {0U, 0U, 0U, 0U};
    assert(pc_begin_shooting(NULL, &sht_pkt, 7U, &gen) == PC_STATUS_ERR_ARG);
    assert(pc_begin_shooting(&ctx, &sht_pkt, 7U, &gen) == PC_STATUS_OK && gen == 1U);
    assert(ctx.pending == PC_PENDING_QUEUED);
    /* Busy while queued (both apply_setting and begin_shooting). */
    assert(pc_apply_setting(&ctx, &set_pkt) == PC_STATUS_ERR_BUSY);
    assert(pc_begin_shooting(&ctx, &sht_pkt, 7U, &gen) == PC_STATUS_ERR_BUSY);
    assert(pc_event_matches(&ctx, 42U, PC_EVENT_TAG, 1U) == 1U);
    assert(pc_event_matches(&ctx, 41U, PC_EVENT_TAG, 1U) == 0U);
    assert(pc_event_matches(&ctx, 42U, 0U, 1U) == 0U);
    assert(pc_event_matches(NULL, 42U, PC_EVENT_TAG, 1U) == 0U);

    assert(pc_event_step(&ctx, 0U, 0U) == PC_EV_ACTION_APPLY);
    assert(ctx.pending == PC_PENDING_APPLIED && ctx.active_enabled == 1U && ctx.active_ms == 300U);
    assert(pc_complete_applied(&ctx, 99U, PC_EVENT_TAG, 1U, &reply) == PC_STATUS_ERR_STATE);
    assert(pc_complete_applied(&ctx, 42U, PC_EVENT_TAG, 1U, NULL) == PC_STATUS_ERR_ARG);
    assert(pc_complete_applied(&ctx, 42U, PC_EVENT_TAG, 1U, &reply) == PC_STATUS_OK);
    assert(ctx.pending == PC_PENDING_IDLE);
    assert(reply.seq == 42U && reply.route == 7U &&
           reply.cmd == PC_IPC_CMD_SHOOTING && reply.status == PC_IPC_STATUS_OK);

    /* CLAIMING state rejects concurrent producers and CAPCON events. */
    ctx.pending = PC_PENDING_CLAIMING;
    assert(pc_begin_shooting(&ctx, &sht_pkt, 7U, &gen) == PC_STATUS_ERR_BUSY);
    assert(pc_apply_setting(&ctx, &set_pkt) == PC_STATUS_ERR_BUSY);
    assert(pc_event_step(&ctx, 0U, 0U) == PC_EV_ACTION_DROP);
    ctx.pending = PC_PENDING_IDLE;

    /* Generation wrap UINT32_MAX -> 1, plus abort path with reply snapshot. */
    ctx.generation = UINT32_MAX;
    assert(pc_begin_shooting(&ctx, &sht_pkt, 7U, &gen) == PC_STATUS_OK && gen == 1U);
    assert(pc_abort_queued(NULL, 1U, &reply) == PC_STATUS_ERR_ARG);
    assert(pc_abort_queued(&ctx, 1U, NULL) == PC_STATUS_ERR_ARG);
    assert(pc_abort_queued(&ctx, 999U, &reply) == PC_STATUS_ERR_STATE);
    assert(pc_abort_queued(&ctx, 1U, &reply) == PC_STATUS_OK);
    assert(ctx.pending == PC_PENDING_IDLE);
    assert(reply.seq == 42U && reply.route == 7U && reply.status == PC_IPC_STATUS_ERR);
    assert(pc_abort_queued(&ctx, 1U, &reply) == PC_STATUS_ERR_STATE);

    /* Deferred busy path + duplicate WAKE drop + ring failure cleanup. */
    assert(pc_begin_shooting(&ctx, &sht_pkt, 7U, &gen) == PC_STATUS_OK && gen == 2U);
    assert(pc_event_step(&ctx, 1U, 0U) == PC_EV_ACTION_RESERVE);
    assert(pc_mark_deferred(&ctx) == 1U && ctx.pending == PC_PENDING_DEFERRED);
    assert(pc_mark_deferred(&ctx) == 0U);
    assert(pc_event_step(&ctx, 1U, PC_WAKE_MAGIC) == PC_EV_ACTION_DROP);
    assert(pc_event_step(&ctx, 1U, 0U) == PC_EV_ACTION_RESERVE);
    assert(pc_fail_reserve(&ctx, 99U, PC_EVENT_TAG, 2U, &reply) == PC_STATUS_ERR_STATE);
    assert(pc_fail_reserve(&ctx, 42U, PC_EVENT_TAG, 2U, &reply) == PC_STATUS_OK);
    assert(ctx.pending == PC_PENDING_IDLE && ctx.active_enabled == 0U &&
           ctx.error == PC_ERR_DEFER_RING_FAIL);
    assert(reply.seq == 42U && reply.route == 7U && reply.status == PC_IPC_STATUS_ERR);

    /* Ring fail directly from QUEUED. */
    assert(pc_begin_shooting(&ctx, &sht_pkt, 9U, &gen) == PC_STATUS_OK && gen == 3U);
    assert(pc_fail_reserve(&ctx, 42U, PC_EVENT_TAG, 3U, &reply) == PC_STATUS_OK);
    assert(ctx.pending == PC_PENDING_IDLE && ctx.error == PC_ERR_RING_BUSY);
    assert(reply.seq == 42U && reply.route == 9U && reply.status == PC_IPC_STATUS_ERR);

    /* Unready / bad magic guards. */
    ctx.ready = 0U;
    assert(pc_begin_shooting(&ctx, &sht_pkt, 7U, &gen) == PC_STATUS_ERR_STATE);
    assert(pc_effective_window_ms(&ctx) == 0U);
    assert(pc_effective_window_ms(NULL) == 0U);
    assert(pc_event_step(NULL, 0U, 0U) == PC_EV_ACTION_DROP);
    assert(pc_mark_deferred(NULL) == 0U);
    assert(pc_fail_reserve(NULL, 0U, 0U, 0U, &reply) == PC_STATUS_ERR_ARG);
    assert(pc_fail_reserve(&ctx, 0U, 0U, 0U, NULL) == PC_STATUS_ERR_ARG);
    assert(pc_fail_reserve(&ctx, 42U, PC_EVENT_TAG, 3U, &reply) == PC_STATUS_ERR_STATE);
    assert(pc_complete_applied(NULL, 0U, 0U, 0U, &reply) == PC_STATUS_ERR_ARG);
    assert(pc_complete_applied(&ctx, 0U, 0U, 0U, &reply) == PC_STATUS_ERR_STATE);
}

static void test_raw_pressure_and_frame_meta(void) {
    /* Underflow guard: pool_alloc < pool_free must not wrap to UINT32_MAX. */
    assert(pc_should_discard_raw(3U, PC_RAW_FMT_UNCOMP, 5U, 10U, 20U) == 0U);
    assert(pc_should_discard_raw(1U, PC_RAW_FMT_UNCOMP, 19U, 0U, 20U) == 0U);
    assert(pc_should_discard_raw(3U, PC_RAW_FMT_UNCOMP, 19U, 0U, 0U) == 0U);
    assert(pc_should_discard_raw(3U, 0x123456U, 19U, 0U, 20U) == 0U);
    /* Compressed RAW: weight 1 -> threshold 2. */
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_COMP, 18U, 0U, 20U) == 0U);
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_COMP, 19U, 0U, 20U) == 1U);
    /* Lossless RAW: weight 2 -> threshold 4. */
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_LOSSLESS, 16U, 0U, 20U) == 0U);
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_LOSSLESS, 17U, 0U, 20U) == 1U);
    /* Uncompressed RAW: weight 4 -> threshold 8, plus used > limit. */
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_UNCOMP, 12U, 0U, 20U) == 0U);
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_UNCOMP, 13U, 0U, 20U) == 1U);
    assert(pc_should_discard_raw(2U, PC_RAW_FMT_UNCOMP, 25U, 0U, 20U) == 1U);

    /* Fields upstream recorded at Hi+ must keep matching. */
    pc_frame_meta_t m = {
        .stage = 4U, .capture_type = 2U, .cap_mode = 1U, .field_5c10 = 0U, .field_617c = 0x40U
    };
    assert(pc_is_precache_frame(&m) == 1U);
    assert(pc_is_precache_frame(NULL) == 0U);

    /* Native route condition (classifier 0x00485F90/0x00486046, stage-6 selector
     * 0x00B13A75): CapMode 1/0x21 type-2 frames develop at stage 6 when kept.
     * Hi/Mid frames differ from the Hi+ fields but share the route, whether or not
     * they are committed. */
    pc_frame_meta_t r = {
        .stage = 4U, .capture_type = 2U, .cap_mode = 1U, .field_5c10 = 0U, .field_617c = 0x08U
    };
    assert(pc_is_precache_frame(&r) == 1U);
    r.cap_mode = 0x21U;
    assert(pc_is_precache_frame(&r) == 1U);
    r.cap_mode = 0x1AU;                /* Lo CapMode: stage 6 never calls VDF */
    assert(pc_is_precache_frame(&r) == 0U);
    r.cap_mode = 1U;
    r.field_617c = 0x04U;              /* 0x00B19B90 == 1: classifier route 7, no stage-6 VDF */
    assert(pc_is_precache_frame(&r) == 0U);
    r.field_617c = 0x08U;
    r.field_5c10 = 8U;
    assert(pc_is_precache_frame(&r) == 0U);
    r.field_5c10 = 0U;
    r.stage = 6U;
    assert(pc_is_precache_frame(&r) == 0U);
    r.stage = 4U;
    r.capture_type = 1U;
    assert(pc_is_precache_frame(&r) == 0U);

    /* Lo fold: request CapMode 0x1A becomes 1 only for a precapture request
     * (ctx+0xD8F != 0, the flag 0x004758AE uses to mark type-2 frames). */
    assert(pc_request_cap_mode(PC_CAP_MODE_CONT_LO, 1U) == PC_CAP_MODE_CONT);
    assert(pc_request_cap_mode(PC_CAP_MODE_CONT_LO, 0U) == PC_CAP_MODE_CONT_LO);
    assert(pc_request_cap_mode(PC_CAP_MODE_CONT, 1U) == PC_CAP_MODE_CONT);
    assert(pc_request_cap_mode(0x17U, 1U) == 0x17U);
    assert(pc_request_cap_mode(PC_CAP_MODE_CONT_21, 1U) == PC_CAP_MODE_CONT_21);
    assert(pc_request_cap_mode(PC_CAP_MODE_CONT_21, 0U) == PC_CAP_MODE_CONT_21);

    /* CapMode-1 Lo row: Sony's own interval when present, else the 333 ms spec value. */
    assert(pc_lo_interval_ms(0U) == PC_LO_CONT_INTERVAL_MS);
    assert(pc_lo_interval_ms(320U) == 320U);
    assert(PC_LO_CONT_INTERVAL_MS == 333U);

    /* Hi/Mid precapture requests in CapMode 1 use speed code 2 (Lo's smooth path). */
    assert(pc_request_speed_code(PC_CAP_MODE_CONT, PC_SPEED_HI, 1U) == PC_SPEED_LO);
    assert(pc_request_speed_code(PC_CAP_MODE_CONT, PC_SPEED_MID, 1U) == PC_SPEED_LO);
    assert(pc_request_speed_code(PC_CAP_MODE_CONT, PC_SPEED_HI_PLUS, 1U) == PC_SPEED_HI_PLUS);
    assert(pc_request_speed_code(PC_CAP_MODE_CONT, PC_SPEED_HI, 0U) == PC_SPEED_HI);
    assert(pc_request_speed_code(PC_CAP_MODE_CONT_21, PC_SPEED_HI, 1U) == PC_SPEED_HI);
    assert(pc_request_speed_code(PC_CAP_MODE_CONT, PC_SPEED_LO, 1U) == PC_SPEED_LO);
    /* Speed-2 interval branches pick the row by the user's speed (CAM+0x128). */
    assert(pc_interval_row(PC_SPEED_HI) == PC_INTERVAL_ROW_HI);
    assert(pc_interval_row(PC_SPEED_MID) == PC_INTERVAL_ROW_MID);
    assert(pc_interval_row(PC_SPEED_LO) == PC_INTERVAL_ROW_LO);
    assert(pc_interval_row(PC_SPEED_HI_PLUS) == PC_INTERVAL_ROW_LO);
}

static void test_tokens_pairs_and_fastoff(void) {
    uint32_t idx = 999U;
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA - 68U, &idx) == PC_STATUS_ERR_ARG);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA + 1U, &idx) == PC_STATUS_ERR_ARG);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA + 4U, &idx) == PC_STATUS_ERR_ARG);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA, &idx) == PC_STATUS_OK && idx == 0U);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA + 68U, &idx) == PC_STATUS_OK && idx == 1U);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA + 499U * 68U, &idx) == PC_STATUS_OK && idx == 499U);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA + 500U * 68U, &idx) == PC_STATUS_ERR_ARG);
    assert(pc_token_slot_index(PC_HANDLE_BASE_VA, NULL) == PC_STATUS_ERR_ARG);

    pc_token_slot_t tok = {0U};
    uint32_t alloc_seq = 0U;
    assert(pc_token_load(NULL) == 0U);
    assert(pc_token_load(&tok) == 0U);

    /* Arg validation: NULL slot/in, zero owner, non-4-byte-aligned owner (1, 2, 3). */
    pc_vdf_input_t bad_in = {0U, 0x1000U, 0x55U, 1U, 1U};
    assert(pc_vdf_step_stage4(NULL, &bad_in) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage4(&tok, NULL) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage6(NULL, &bad_in) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage6(&tok, NULL) == PC_VDF_ACT_NATIVE);
    bad_in.owner = 0U;
    assert(pc_vdf_step_stage4(&tok, &bad_in) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage6(&tok, &bad_in) == PC_VDF_ACT_NATIVE);
    bad_in.owner = 0x1002U;
    assert(pc_vdf_step_stage4(&tok, &bad_in) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage6(&tok, &bad_in) == PC_VDF_ACT_NATIVE);
    assert(pc_token_commit(NULL, 0x1000U, 0x55U) == PC_COMMIT_ERR_ARG);
    assert(pc_token_commit(&tok, 0U, 0x55U) == PC_COMMIT_ERR_ARG);
    assert(pc_token_commit(&tok, 0x1002U, 0x55U) == PC_COMMIT_ERR_ARG);

    /* Ordinary non-precache frame (is_type2=0) leaves EMPTY@epoch untouched. */
    uint64_t ep0 = pc_token_load(&tok);
    pc_vdf_input_t ord = {ep0, 0x1000U, 0x55U, 0U, 0U};
    assert(pc_vdf_step_stage4(&tok, &ord) == PC_VDF_ACT_NATIVE && tok.packed == ep0);
    assert(pc_vdf_step_stage6(&tok, &ord) == PC_VDF_ACT_NATIVE && tok.packed == ep0);

    /* Stage 6 claims EMPTY@ep0 -> CONSUMED for type-2 precache frame, blocking late Stage 4. */
    pc_vdf_input_t s6_a = {ep0, 0x1000U, 0x55U, 1U, 0U};
    pc_vdf_input_t s4_a = {ep0, 0x1000U, 0x55U, 1U, 1U};
    pc_vdf_input_t s4_a_fb = {ep0, 0x1000U, 0x55U, 1U, 0U};
    assert(pc_vdf_step_stage6(&tok, &s6_a) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage4(&tok, &s4_a) == PC_VDF_ACT_SKIP);
    assert(pc_vdf_step_stage4(&tok, &s4_a_fb) == PC_VDF_ACT_SKIP);
    assert(pc_vdf_step_stage6(&tok, &s6_a) == PC_VDF_ACT_SKIP);

    /* Epoch-tagged clear prevents ABA: stale snapshot ep0 cannot reserve EMPTY@ep1. */
    pc_token_clear(&tok, &alloc_seq);
    uint64_t ep1 = pc_token_load(&tok);
    assert(ep1 != ep0 && (uint32_t)(ep1 & 0xFFFFFFFFU) == 0U && alloc_seq == 1U);
    assert(pc_vdf_step_stage4(&tok, &s4_a) == PC_VDF_ACT_SKIP);
    assert(pc_vdf_step_stage6(&tok, &s6_a) == PC_VDF_ACT_SKIP);
    assert(pc_token_load(&tok) == ep1);

    /* Normal 5-state lifecycle at ep1: EMPTY@ep1 -> RESERVED -> READY -> CONSUMED -> clear. */
    pc_vdf_input_t s4_ok = {ep1, 0x1000U, 0x55U, 1U, 1U};
    assert(pc_vdf_step_stage4(&tok, &s4_ok) == PC_VDF_ACT_EARLY_FINISH);
    /* Duplicate Stage 4 while RESERVED skips. */
    assert(pc_vdf_step_stage4(&tok, &s4_ok) == PC_VDF_ACT_SKIP);
    /* Different owner sees existing active token (snap=active -> NATIVE, snap=empty -> SKIP). */
    pc_vdf_input_t other_active = {pc_token_load(&tok), 0x2000U, 0x66U, 1U, 1U};
    pc_vdf_input_t other_stale = {ep1, 0x2000U, 0x66U, 1U, 1U};
    assert(pc_vdf_step_stage4(&tok, &other_active) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage4(&tok, &other_stale) == PC_VDF_ACT_SKIP);
    assert(pc_token_commit(&tok, 0x2000U, 0x66U) == PC_COMMIT_INVALIDATED);
    /* Owner commits RESERVED -> READY after VDF finish. */
    assert(pc_token_commit(&tok, 0x1000U, 0x55U) == PC_COMMIT_READY);
    assert(pc_vdf_step_stage4(&tok, &s4_ok) == PC_VDF_ACT_SKIP);
    /* Stage 6 claims READY -> CONSUMED -> RUN_JOB; duplicate Stage 6 skips. */
    pc_vdf_input_t s6_ok = {pc_token_load(&tok), 0x1000U, 0x55U, 1U, 0U};
    assert(pc_vdf_step_stage6(&tok, &s6_ok) == PC_VDF_ACT_RUN_JOB);
    assert(pc_vdf_step_stage6(&tok, &s6_ok) == PC_VDF_ACT_SKIP);
    /* Different owner at Stage 6 on CONSUMED slot does not mis-claim. */
    pc_vdf_input_t s6_other = {pc_token_load(&tok), 0x2000U, 0x66U, 1U, 0U};
    assert(pc_vdf_step_stage6(&tok, &s6_other) == PC_VDF_ACT_NATIVE);

    /* Stage 4 fallback (early_ok=0) on fresh EMPTY@ep2 leaves EMPTY@ep2 untouched
     * so Stage 6 preserves upstream native completion, while stale epochs still SKIP. */
    pc_token_clear(&tok, &alloc_seq);
    uint64_t ep2 = pc_token_load(&tok);
    pc_vdf_input_t s4_fb = {ep2, 0x1000U, 0x55U, 1U, 0U};
    pc_vdf_input_t s6_fb = {ep2, 0x1000U, 0x55U, 1U, 0U};
    assert(pc_vdf_step_stage4(&tok, &s4_fb) == PC_VDF_ACT_NATIVE);
    assert(pc_token_load(&tok) == ep2);
    assert(pc_vdf_step_stage6(&tok, &s6_fb) == PC_VDF_ACT_NATIVE);
    assert(pc_vdf_step_stage6(&tok, &s6_fb) == PC_VDF_ACT_SKIP);

    /* Concurrent Stage 6 during RESERVED: RESERVED -> HANDOFF -> commit returns RUN_JOB. */
    pc_token_clear(&tok, &alloc_seq);
    uint64_t ep3 = pc_token_load(&tok);
    pc_vdf_input_t s4_h = {ep3, 0x4000U, 0x88U, 1U, 1U};
    pc_vdf_input_t s6_h = {ep3, 0x4000U, 0x88U, 1U, 0U};
    assert(pc_vdf_step_stage4(&tok, &s4_h) == PC_VDF_ACT_EARLY_FINISH);
    assert(pc_vdf_step_stage6(&tok, &s6_h) == PC_VDF_ACT_SKIP);
    assert(pc_vdf_step_stage6(&tok, &s6_h) == PC_VDF_ACT_SKIP);
    assert(pc_token_commit(&tok, 0x4000U, 0x88U) == PC_COMMIT_RUN_JOB);
    assert(pc_vdf_step_stage6(&tok, &s6_h) == PC_VDF_ACT_SKIP);

    /* Clear during RESERVED prevents stale commit resurrection (PC_COMMIT_INVALIDATED) & wrap. */
    alloc_seq = UINT32_MAX;
    pc_token_clear(&tok, &alloc_seq);
    assert(alloc_seq == 1U); /* wrapped past 0 -> 1 */
    uint64_t ep4 = pc_token_load(&tok);
    pc_vdf_input_t s4_c = {ep4, 0x3000U, 0x77U, 1U, 1U};
    assert(pc_vdf_step_stage4(&tok, &s4_c) == PC_VDF_ACT_EARLY_FINISH);
    pc_token_clear(&tok, &alloc_seq);
    pc_token_clear(NULL, &alloc_seq);
    pc_token_clear(&tok, NULL);
    assert(pc_token_commit(&tok, 0x3000U, 0x77U) == PC_COMMIT_INVALIDATED);

    pc_pair_state_t pair;
    memset(&pair, 0, sizeof pair);
    pc_pair_mark(NULL, 0xAAA0U, 0U, 0x11U);
    pc_pair_mark(&pair, 0xAAA0U, 13U, 0x11U); /* out of bounds */
    /* Invalid/disabled G+0xF1 states must be ignored. */
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x00U);
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x01U);  /* enabled without trigger bit */
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x10U);  /* disabled half-press */
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x20U);  /* disabled AF-ON */
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x40U);  /* disabled Both */
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x31U);  /* invalid multi-bit trigger */
    pc_pair_mark(&pair, 0xAAA0U, 2U, 0x71U);  /* invalid multi-bit trigger */
    assert(pair.packed == 0U);
    /* All 3 valid active trigger modes (0x11 half-press, 0x21 AF-ON, 0x41 Both) work. */
    const uint8_t valid_modes[3] = {0x11U, 0x21U, 0x41U};
    for (size_t i = 0U; i < 3U; ++i) {
        pc_pair_mark(&pair, 0xAAA0U, 2U, valid_modes[i]);
        pc_pair_mark(&pair, 0xBBB0U, 3U, valid_modes[i]); /* different owner ignored while active */
        assert(pc_pair_should_bypass(&pair, 0xAAA0U, 2U, 0U, 0U) == 1U);
        assert(pc_pair_should_bypass(&pair, 0xAAA0U, 2U, 1U, 0U) == 0U);
        assert(pc_pair_should_bypass(&pair, 0xAAA0U, 2U, 0U, 1U) == 0U);
        assert(pc_pair_should_bypass(&pair, 0xBBB0U, 3U, 0U, 0U) == 0U);
        pc_pair_consume(&pair, 0xBBB0U, 2U); /* wrong owner no-op */
        assert(pc_pair_should_bypass(&pair, 0xAAA0U, 2U, 0U, 0U) == 1U);
        pc_pair_consume(&pair, 0xAAA0U, 2U);
        assert(pc_pair_should_bypass(&pair, 0xAAA0U, 2U, 0U, 0U) == 0U);
    }
    pc_pair_consume(NULL, 0xAAA0U, 2U);
    assert(pc_pair_should_bypass(NULL, 0U, 0U, 0U, 0U) == 0U);

    pc_ctx_t ctx;
    assert(pc_ctx_init(&ctx) == PC_STATUS_OK);
    pc_shooting_pkt_t off_pkt = {PC_IPC_KIND_CMD, 0U, PC_IPC_CMD_SHOOTING, 1U, 0U};
    assert(pc_fastoff_eligible(&ctx, &pair, &off_pkt, 0U, 0U, 0U, 0U, 0U, 0U) == 1U);
    assert(pc_fastoff_eligible(NULL, &pair, &off_pkt, 0U, 0U, 0U, 0U, 0U, 0U) == 0U);
    assert(pc_fastoff_eligible(&ctx, &pair, &off_pkt, 0x10U, 0U, 0U, 0U, 0U, 0U) == 0U);
    assert(pc_fastoff_eligible(&ctx, &pair, &off_pkt, 0U, 0x01U, 0U, 0U, 0U, 0U) == 0U);
    assert(pc_fastoff_eligible(&ctx, &pair, &off_pkt, 0U, 0U, 1U, 0U, 0U, 0U) == 0U);
    pc_pair_mark(&pair, 0xAAA0U, 0U, 0x11U);
    assert(pc_fastoff_eligible(&ctx, &pair, &off_pkt, 0U, 0U, 0U, 0U, 0U, 0U) == 0U);
    pc_pair_consume(&pair, 0xAAA0U, 0U);
    off_pkt.enabled = 1U;
    assert(pc_fastoff_eligible(&ctx, &pair, &off_pkt, 0U, 0U, 0U, 0U, 0U, 0U) == 0U);
}

int main(void) {
    test_time_and_clamping();
    test_setting_and_shooting_state_machine();
    test_raw_pressure_and_frame_meta();
    test_tokens_pairs_and_fastoff();
    puts("PASS: precapture pc_core.c unit, boundary, and atomic state tests");
    return 0;
}
