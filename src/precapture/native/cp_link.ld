/* Linker script template for CP precapture payload inside A7_FIXED RX code arena.
 * @PC_CODE_BASE_VA@ is substituted by build_native.py from looktool.fixedarena. */
ENTRY(cp_setting)
EXTERN(cp_setting cp_fastoff cp_busy_reject cp_event_entry cp_event_done
       cp_stop_f1 cp_worker_done cp_release_clear cp_frame_epoch cp_time_config
       cp_prequeue_prepare cp_prequeue_no_alias cp_prequeue_finish
       cp_capture_done_token cp_pool_allocate_clear raw_pressure_owner
       precache_exposure_filter pair_mark pair_stop_bypass pair_stop_normal
       pair_fallback)
SECTIONS {
    . = @PC_CODE_BASE_VA@;
    .text : {
        *(.text*)
        *(.rodata*)
    }
    /DISCARD/ : {
        *(.note*)
        *(.comment)
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.ARM.attributes)
    }
}
