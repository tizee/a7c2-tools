/* Shared ABI types, named constants, and compile-time layout assertions for
 * Sony ILCE-7CM2 (fw 2.01) precapture support inside the A7_FIXED CP arena.
 *
 * Original ILCE-7CM2 native precapture reverse-engineering and lifecycle fixes
 * are credited to cjryrx (https://github.com/cjryrx/a7c2-precapture, non-commercial
 * research). This implementation relocates code/state into A7_FIXED, replaces
 * duplicated hand-coded offsets with checked C11 structures, restores native
 * 500ms table mapping, and hardens SMP memory ordering.
 */
#ifndef A7C2_PC_TYPES_H
#define A7C2_PC_TYPES_H

#include <stddef.h>
#include <stdint.h>

/* A7_FIXED virtual addresses (injected from src/looks/looktool/fixedarena.py
 * at target compile time; defaults kept in sync for host C unit tests). */
#ifndef PC_CODE_BASE_VA
#define PC_CODE_BASE_VA         0x02701000U
#endif
#ifndef PC_STATE_BASE_VA
#define PC_STATE_BASE_VA        0x02880000U
#endif
#ifndef PC_STATE_SLOT_BYTES
#define PC_STATE_SLOT_BYTES     0x00002000U
#endif

/* Protocol constants and time limits (milliseconds). */
#define PC_CTX_MAGIC            0x43504231U /* 'CPB1' */
#define PC_EVENT_TAG            0x50434252U /* 'PCBR' */
#define PC_WAKE_MAGIC           0x57414B45U /* 'WAKE' */

#define PC_IPC_KIND_CMD         5U
#define PC_IPC_CMD_SETTING      0x4172U
#define PC_IPC_CMD_SHOOTING     0x4173U
#define PC_IPC_STATUS_OK        0xF000U
#define PC_IPC_STATUS_ERR       0xF001U

#define PC_MIN_WINDOW_MS        5U
#define PC_DEFAULT_WINDOW_MS    500U
#define PC_MAX_WINDOW_MS        800U
#define PC_IPC_MAX_WINDOW_MS    1000U
#define PC_TIME_TABLE_LEN       20U

/* Trigger domains (CP 0x004B51D0..0x004B5340 verified to dispatch 0x40, 0x10, 0x20;
 * menu index semantic labels inferred from upstream v0.2.0/v0.3.0 & Sony menu order):
 * - AP menu index (0..2): 0 = Both Valid (inferred, gated to 1 until 0x41 physical test),
 *                         1 = Shutter Half Press, 2 = AF-ON.
 * - IPC wire trigger_code (1..3): menu_index + 1.
 * - CP hardware mask (G+0xF1 bits 4..6) OR enabled bit (0x01):
 *     menu 0 -> IPC code 1 -> mask 0x40 -> active G+0xF1 = 0x41
 *     menu 1 -> IPC code 2 -> mask 0x10 -> active G+0xF1 = 0x11
 *     menu 2 -> IPC code 3 -> mask 0x20 -> active G+0xF1 = 0x21
 */
#define PC_TRIGGER_MIN              1U
#define PC_TRIGGER_MAX              3U
#define PC_TRIGGER_MENU_BOTH        0U
#define PC_TRIGGER_MENU_HALFPRESS   1U
#define PC_TRIGGER_MENU_AFON        2U
#define PC_TRIGGER_MASK_BOTH        0x40U
#define PC_TRIGGER_MASK_HALFPRESS   0x10U
#define PC_TRIGGER_MASK_AFON        0x20U
#define PC_TRIGGER_DEFAULT_MASK     PC_TRIGGER_MASK_HALFPRESS

/* Frame pointer alignment and epoch-tagged 5-state encoding in 64-bit pc_token_slot_t.
 * Valid CP frame pointers are non-zero and 4-byte aligned (bits [1:0] == 0):
 *   low32 == 0U, high32 == alloc_epoch         -> EMPTY@epoch (ABA-safe across realloc)
 *   (owner | PC_TOKEN_STATE_READY, tag)        -> READY (VDF done, awaiting stage 6)
 *   (owner | PC_TOKEN_STATE_RESERVED, tag)     -> RESERVED (stage 4 running VDF finish)
 *   (owner | PC_TOKEN_STATE_HANDOFF, tag)      -> HANDOFF (stage 6 delegated job to stage 4)
 *   (owner | PC_TOKEN_STATE_CONSUMED, tag)     -> CONSUMED (VDF done and job handed off)
 */
#define PC_FRAME_ALIGN_MASK         3U
#define PC_TOKEN_STATE_MASK         3U
#define PC_TOKEN_STATE_READY        0U
#define PC_TOKEN_STATE_RESERVED     1U
#define PC_TOKEN_STATE_HANDOFF      2U
#define PC_TOKEN_STATE_CONSUMED     3U

/* Native CP frame handle pool (500 handles of 68 bytes starting at 0x01A31F4C). */
#define PC_HANDLE_BASE_VA       0x01A31F4CU
#define PC_HANDLE_STRIDE_BYTES  68U
#define PC_HANDLE_POOL_COUNT    500U
#define PC_HANDLE_MAX_SPAN      ((PC_HANDLE_POOL_COUNT - 1U) * PC_HANDLE_STRIDE_BYTES)

/* Native receiver slot limit (slots 0..12). */
#define PC_PAIR_SLOT_COUNT      13U

/* Native RAW format IDs observed in cp_raw_pressure. */
#define PC_RAW_FMT_COMP         0x00050504U /* weight 1 */
#define PC_RAW_FMT_LOSSLESS     0x00050505U /* weight 2 */
#define PC_RAW_FMT_UNCOMP       0x0005056EU /* weight 4 */

typedef enum {
    PC_STATUS_OK = 0,
    PC_STATUS_ERR_ARG = 1,
    PC_STATUS_ERR_STATE = 2,
    PC_STATUS_ERR_BUSY = 3
} pc_status_t;

typedef enum {
    PC_PENDING_IDLE = 0U,
    PC_PENDING_QUEUED = 1U,
    PC_PENDING_APPLIED = 2U,
    PC_PENDING_DEFERRED = 3U,
    PC_PENDING_CLAIMING = 4U
} pc_pending_t;

typedef enum {
    PC_VDF_ACT_NATIVE = 0U,
    PC_VDF_ACT_SKIP = 1U,
    PC_VDF_ACT_EARLY_FINISH = 2U,
    PC_VDF_ACT_RUN_JOB = 3U
} pc_vdf_action_t;

typedef enum {
    PC_COMMIT_READY = 0,
    PC_COMMIT_RUN_JOB = 1,
    PC_COMMIT_INVALIDATED = 2,
    PC_COMMIT_ERR_ARG = 3
} pc_token_commit_t;

typedef enum {
    PC_ERR_NONE = 0U,
    PC_ERR_BAD_SETTING = 1U,
    PC_ERR_RING_BUSY = 2U,
    PC_ERR_DEFER_RING_FAIL = 3U,
    PC_ERR_WAKE_ENQUEUE_FAIL = 4U
} pc_error_t;

typedef enum {
    PC_EV_ACTION_APPLY = 0U,
    PC_EV_ACTION_RESERVE = 1U,
    PC_EV_ACTION_DROP = 2U
} pc_event_action_t;

typedef struct {
    uint32_t magic;
    uint32_t ready;
    uint32_t pending;
    uint32_t generation;
    uint32_t seq;
    uint32_t route;
    uint32_t pid;
    uint32_t staged_trigger;
    uint32_t staged_ms;
    uint32_t target_enabled;
    uint32_t target_trigger;
    uint32_t target_ms;
    uint32_t active_enabled;
    uint32_t active_trigger;
    uint32_t active_ms;
    uint32_t error;
} pc_ctx_t;

/* Packed 64-bit atomic cell: low32 = owner, high32 = frame_tag. */
typedef struct {
    uint64_t packed;
} pc_token_slot_t;

/* Packed 64-bit atomic cell: low32 = owner, high32 = slot_bitmap (bits 0..12). */
typedef struct {
    uint64_t packed;
    uint32_t reserved[6];
} pc_pair_state_t;

typedef struct {
    pc_ctx_t ctx;
    pc_token_slot_t tokens[PC_HANDLE_POOL_COUNT];
    pc_pair_state_t pair;
    uint32_t token_alloc_seq;
    uint32_t token_alloc_pad;
} pc_arena_state_t;

typedef struct {
    uint64_t snap_packed;
    uint32_t owner;
    uint32_t tag;
    uint32_t is_type2;
    uint32_t early_ok;
} pc_vdf_input_t;

typedef struct {
    uint8_t kind;
    uint8_t pad0;
    uint16_t cmd;
    uint32_t seq;
    uint32_t trigger_code;
    uint32_t window_ms;
} pc_setting_pkt_t;

typedef struct {
    uint8_t kind;
    uint8_t pad0;
    uint16_t cmd;
    uint32_t seq;
    uint32_t enabled;
} pc_shooting_pkt_t;

typedef struct {
    uint32_t seq;
    uint32_t route;
    uint16_t cmd;
    uint16_t status;
} pc_reply_t;

typedef struct {
    uint32_t stage;
    uint32_t capture_type;
    uint32_t cap_mode;        /* frame+0x210 = request CapMode (CP 0x0047589A <- 0x01A3AB38) */
    uint32_t field_5c10;
    uint32_t field_617c;
} pc_frame_meta_t;

/* CapModes whose kept type-2 frames route to stage-6 tables that call VDF again
 * (classifier 0x00485F90). AP set_cap_mode 0x035463D8 sends 1 for continuous
 * Hi+/Hi/Mid and 0x1A for Lo; CP 0x00475138 folds 0x21 into 1. */
#define PC_CAP_MODE_CONT    1U
#define PC_CAP_MODE_CONT_21 0x21U
#define PC_CAP_MODE_CONT_LO 0x1AU
/* Lo continuous interval (A7C II spec ~3 fps; stock Lo measured 333 ms). Used only when
 * Sony's Lo interval table 0x0110F5E8 has no entry for the CapMode-1 row. */
#define PC_LO_CONT_INTERVAL_MS 333U

/* Request speed codes (AP speed map 0x03519048; CAM+0x128 / request ctx+0x148). */
#define PC_SPEED_HI      0U
#define PC_SPEED_MID     1U
#define PC_SPEED_LO      2U
#define PC_SPEED_HI_PLUS 3U

/* Row the speed-2 interval branches use, chosen by the user's speed. The values are
 * the return codes cp_stubs.S dispatches on (0 = Lo row, 1 = Sony Hi, 2 = Sony Mid). */
typedef enum {
    PC_INTERVAL_ROW_LO = 0,
    PC_INTERVAL_ROW_HI = 1,
    PC_INTERVAL_ROW_MID = 2
} pc_interval_row_t;

_Static_assert(PC_INTERVAL_ROW_LO == 0 && PC_INTERVAL_ROW_HI == 1 && PC_INTERVAL_ROW_MID == 2,
               "cp_lo_interval / cp_lo_interval_alt dispatch on these literals");
/* 0x00B19B90 returns 1 when (frame+0x617C & 7) != 0: classifier route 7, no stage-6 VDF. */
#define PC_FRAME_617C_ROUTE7_MASK 7U

_Static_assert(sizeof(pc_ctx_t) == 64U, "pc_ctx_t must remain 64 bytes");
_Static_assert(offsetof(pc_ctx_t, pending) == 8U, "pending offset");
_Static_assert(offsetof(pc_ctx_t, staged_trigger) == 0x1CU, "staged_trigger offset");
_Static_assert(offsetof(pc_ctx_t, active_enabled) == 0x30U, "active_enabled offset");
_Static_assert(offsetof(pc_ctx_t, active_ms) == 0x38U, "active_ms offset");
_Static_assert(sizeof(pc_token_slot_t) == 8U, "pc_token_slot_t must be 8 bytes");
_Static_assert(sizeof(pc_pair_state_t) == 32U, "pc_pair_state_t must be 32 bytes");
_Static_assert(offsetof(pc_arena_state_t, tokens) == 0x40U, "tokens offset");
_Static_assert(offsetof(pc_arena_state_t, pair) == 0xFE0U, "pair offset");
_Static_assert(offsetof(pc_arena_state_t, token_alloc_seq) == 0x1000U, "token_alloc_seq offset");
_Static_assert(sizeof(pc_arena_state_t) == 0x1008U, "pc_arena_state_t layout size");
_Static_assert(sizeof(pc_arena_state_t) <= PC_STATE_SLOT_BYTES, "arena fits state slot");
_Static_assert(sizeof(pc_setting_pkt_t) == 16U, "setting packet wire size");
_Static_assert(sizeof(pc_shooting_pkt_t) == 12U, "shooting packet wire size");
_Static_assert(sizeof(pc_reply_t) == 12U, "pc_reply_t snapshot size");
_Static_assert(PC_DEFAULT_WINDOW_MS >= PC_MIN_WINDOW_MS &&
               PC_DEFAULT_WINDOW_MS <= PC_MAX_WINDOW_MS, "default window in bounds");

#endif /* A7C2_PC_TYPES_H */
