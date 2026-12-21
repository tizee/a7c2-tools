/* Linker script for AP precapture bridge inside appFw.so PT_LOAD #0 RX tail. */
native_ap_send                = 0x035358B8;
native_ap_model_lock          = 0x02E06CC0;
native_ap_model_unlock        = 0x02E068CC;
native_ap_time_getter         = 0x02867CFC;
native_ap_trigger_getter      = 0x02867D24;
native_ap_trigger_menu_setter = 0x02566EB8;
native_ap_mode_getter         = 0x027677BC;
native_ap_option_getter       = 0x02767864;
native_ap_exit_resume         = 0x0338DB7C;
native_ap_system_error        = 0x035AA4B4;
native_ap_abort               = 0x0165FF50;

ENTRY(bridge_setting)
EXTERN(bridge_setting bridge_shooting bridge_exit_still)
SECTIONS {
    . = 0x051A6D00;
    .text : {
        *(.text*)
        *(.rodata*)
    }
    /DISCARD/ : {
        *(.note*)
        *(.comment)
        *(.eh_frame*)
    }
}
