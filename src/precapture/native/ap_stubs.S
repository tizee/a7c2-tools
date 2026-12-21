/* Thin AArch64 trampoline for exiting still mode (replaces sub sp,sp,#0x850 at 0x338DB78). */
.text
.balign 4
.global bridge_exit_still
.type bridge_exit_still, %function
bridge_exit_still:
    stp x29, x30, [sp, #-64]!
    mov x29, sp
    str x19, [sp, #16]
    mov x19, x0
    ldr w2, [x0, #0x14]
    str w2, [sp, #32]
    mov w2, #1
    str w2, [sp, #36]
    str wzr, [sp, #40]
    add x0, sp, #32
    add x1, sp, #44
    bl bridge_shooting
    ldr w0, [sp, #44]
    cbnz w0, 1f
    mov x0, x19
    ldr x19, [sp, #16]
    ldp x29, x30, [sp], #64
    sub sp, sp, #0x850
    b native_ap_exit_resume
1:
    bl native_ap_system_error
    bl native_ap_abort
    brk #0
.size bridge_exit_still, .-bridge_exit_still
.section .note.GNU-stack,"",%progbits
