/* AP-side C11 bridge for Sony ILCE-7CM2 (fw 2.01) precapture.
 *
 * Linked into appFw.so PT_LOAD #0 RX tail (0x051A6D00..0x051A7718).
 * Passes Half-press (1) and AF-ON (2) trigger menu modes untouched, normalizes
 * unverified Both (0 / 0x41) to Half-press (1) until physical verification,
 * restores native 500ms time_table entry, and disables precapture on still exit.
 */
#include "pc_core.h"

#define AP_IPC_TARGET           0x90030001U
#define AP_STILL_MODE_VALUE     2U

/* Native appFw.so functions (bound in ap_link.ld). */
extern void native_ap_send(uint32_t target, const void *req, uint64_t req_len,
                           uint32_t reply_cmd, void *reply_buf, uint64_t reply_len);
extern void native_ap_model_lock(void *guard_buf);
extern void native_ap_model_unlock(void *guard_buf);
extern const uint32_t *native_ap_time_getter(void);
extern const uint32_t *native_ap_trigger_getter(void);
extern void native_ap_trigger_menu_setter(uint32_t unused_r0, uint32_t value);
extern uint32_t native_ap_mode_getter(void);
extern uint32_t native_ap_option_getter(void);

void bridge_setting(const uint32_t *req, uint32_t *out_err) {
    uint32_t time_idx = req[1];
    uint32_t trig_idx = req[2];
    uint32_t window_ms = 0U;
    if (trig_idx >= PC_TRIGGER_MAX ||
        pc_time_ms_for_index(time_idx, &window_ms) != PC_STATUS_OK) {
        *out_err = 1U;
        return;
    }
    /* Normalize unverified menu 0 (0x40) at the single 0x4172 gateway so direct
     * RPC 0x12b menu updates can never leave staged_trigger=0x40 on CP. */
    if (trig_idx == PC_TRIGGER_MENU_BOTH) {
        trig_idx = PC_TRIGGER_MENU_HALFPRESS;
    }
    pc_setting_pkt_t pkt;
    pkt.kind = (uint8_t)PC_IPC_KIND_CMD;
    pkt.pad0 = 0U;
    pkt.cmd = (uint16_t)PC_IPC_CMD_SETTING;
    pkt.seq = req[0];
    pkt.trigger_code = trig_idx + 1U;
    pkt.window_ms = window_ms;
    native_ap_send(AP_IPC_TARGET, &pkt, sizeof pkt, 0U, NULL, 0U);
    *out_err = 0U;
}

void bridge_shooting(const uint32_t *req, uint32_t *out_err) {
    uint32_t flag_a = req[1];
    uint32_t flag_b = req[2];
    if (flag_a >= 2U || flag_b >= 2U) {
        *out_err = 1U;
        return;
    }
    uint32_t want_enabled = ((flag_a | flag_b) == 0U) ? 1U : 0U;

    uint64_t lock_guard[2] = {0U, 0U};
    native_ap_model_lock(lock_guard);
    if (native_ap_mode_getter() != AP_STILL_MODE_VALUE ||
        native_ap_option_getter() != 0U) {
        want_enabled = 0U;
    }
    uint32_t time_idx = *native_ap_time_getter();
    uint32_t snap_trig = *native_ap_trigger_getter();
    native_ap_model_unlock(lock_guard);

    /* Disable / mode-exit path must always succeed (never fail or mutate 0x5CA
     * even if an uninitialized body holds an out-of-range trigger value). */
    if (want_enabled != 0U) {
        if (snap_trig >= PC_TRIGGER_MAX) {
            *out_err = 1U;
            return;
        }
        /* Normalize unverified menu 0 (0x41 multi-key path) to menu 1 (half-press)
         * outside model_lock (native_ap_trigger_menu_setter owns its own lock). */
        if (snap_trig == PC_TRIGGER_MENU_BOTH) {
            native_ap_trigger_menu_setter(snap_trig, PC_TRIGGER_MENU_HALFPRESS);
            native_ap_model_lock(lock_guard);
            time_idx = *native_ap_time_getter();
            snap_trig = *native_ap_trigger_getter();
            native_ap_model_unlock(lock_guard);
        }
        if (snap_trig != PC_TRIGGER_MENU_HALFPRESS && snap_trig != PC_TRIGGER_MENU_AFON) {
            *out_err = 1U;
            return;
        }
        uint32_t setting_req[3] = {req[0], time_idx, snap_trig};
        uint32_t setting_err = 1U;
        bridge_setting(setting_req, &setting_err);
        if (setting_err != 0U) {
            *out_err = 1U;
            return;
        }
    }

    pc_shooting_pkt_t pkt;
    pkt.kind = (uint8_t)PC_IPC_KIND_CMD;
    pkt.pad0 = 0U;
    pkt.cmd = (uint16_t)PC_IPC_CMD_SHOOTING;
    pkt.seq = req[0];
    pkt.enabled = want_enabled;
    uint32_t reply[3] = {0U, 0U, 0U};
    native_ap_send(AP_IPC_TARGET, &pkt, sizeof pkt, PC_IPC_CMD_SHOOTING, reply, sizeof reply);
    *out_err = (reply[2] == PC_IPC_STATUS_OK) ? 0U : 1U;
}
