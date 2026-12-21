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

/* A7_FIXED virtual addresses (must match src/looks/looktool/fixedarena.py). */
#define PC_CODE_BASE_VA         0x02701000U
#define PC_STATE_BASE_VA        0x02880000U
#define PC_STATE_SLOT_BYTES     0x00002000U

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

#define PC_TRIGGER_MIN          1U
#define PC_TRIGGER_HALFPRESS    1U
#define PC_TRIGGER_MAX          3U
#define PC_TRIGGER_DEFAULT_MASK 0x10U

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
    PC_PENDING_DEFERRED = 3U
} pc_pending_t;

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
} pc_arena_state_t;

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
    uint32_t stage;
    uint32_t capture_type;
    uint32_t mode_flag;
    uint32_t field_bb4;
    uint8_t field_9ed;
    uint32_t field_5c10;
    uint32_t field_6078;
    uint32_t field_617c;
} pc_frame_meta_t;

_Static_assert(sizeof(pc_ctx_t) == 64U, "pc_ctx_t must remain 64 bytes");
_Static_assert(offsetof(pc_ctx_t, pending) == 8U, "pending offset");
_Static_assert(offsetof(pc_ctx_t, staged_trigger) == 0x1CU, "staged_trigger offset");
_Static_assert(offsetof(pc_ctx_t, active_enabled) == 0x30U, "active_enabled offset");
_Static_assert(offsetof(pc_ctx_t, active_ms) == 0x38U, "active_ms offset");
_Static_assert(sizeof(pc_token_slot_t) == 8U, "pc_token_slot_t must be 8 bytes");
_Static_assert(sizeof(pc_pair_state_t) == 32U, "pc_pair_state_t must be 32 bytes");
_Static_assert(offsetof(pc_arena_state_t, tokens) == 0x40U, "tokens offset");
_Static_assert(offsetof(pc_arena_state_t, pair) == 0xFE0U, "pair offset");
_Static_assert(sizeof(pc_arena_state_t) == 0x1000U, "pc_arena_state_t must fit 4 KiB");
_Static_assert(sizeof(pc_arena_state_t) <= PC_STATE_SLOT_BYTES, "arena fits state slot");
_Static_assert(sizeof(pc_setting_pkt_t) == 16U, "setting packet wire size");
_Static_assert(sizeof(pc_shooting_pkt_t) == 12U, "shooting packet wire size");
_Static_assert(PC_DEFAULT_WINDOW_MS >= PC_MIN_WINDOW_MS &&
               PC_DEFAULT_WINDOW_MS <= PC_MAX_WINDOW_MS, "default window in bounds");

#endif /* A7C2_PC_TYPES_H */
