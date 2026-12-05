; c64/standalone/main.s - Hardware-safe ice-bridge PING + NMI burst stress test ($0801 PRG)

.import acia_init, acia_shutdown, acia_dial
.import rx_overrun
.import frame_init, frame_send, frame_poll
.import tx_chan, tx_cmd, tx_len, tx_buf
.import rx_chan, rx_cmd, rx_len, rx_buf

CHROUT         = $FFD2
JIFFY          = $A2

CMD_PING       = $00
CMD_BURST_TEST = $14

BURST_COUNT    = 24         ; 24 frames x 48B = 1152B payload (1272B on wire)
BURST_LEN      = 48

.segment "LOADADDR"
    .word $0801

.segment "EXEHDR"
    .word @next, 2026
    .byte $9E, "2061", 0
@next:
    .word 0

.segment "BSS"
t_start:    .res 1
burst_seq:  .res 1
burst_sec:  .res 1

.segment "CODE"
start:
    jsr acia_init
    jsr frame_init

    ; Dial host bridge
    lda #<dial_str
    sta $FB
    lda #>dial_str
    sta $FC
    jsr acia_dial

@retry:
    lda #'.'                ; Visual heartbeat per attempt
    jsr CHROUT

    ; Send CMD_PING on channel 0
    lda #$00
    sta tx_chan
    lda #CMD_PING
    sta tx_cmd
    lda #$00
    sta tx_len
    jsr frame_send

    ; Poll for ~1 second (60 jiffies) before retrying
    lda JIFFY
    sta t_start
@wait:
    jsr frame_poll
    bcs @got_reply
    lda JIFFY
    sec
    sbc t_start
    cmp #60
    bcc @wait
    jmp @retry

@got_reply:
    lda #$0D
    jsr CHROUT
    ldx #$00
@print_ping:
    cpx rx_len
    beq @start_burst
    lda rx_buf,x
    jsr CHROUT
    inx
    bne @print_ping

; --- NMI Ring Buffer Stress Test ---
@start_burst:
    lda #$0D
    jsr CHROUT
    lda #$00
    sta burst_seq
    sta burst_sec

    ; Request BURST_COUNT back-to-back frames of BURST_LEN bytes
    lda #$00
    sta tx_chan
    lda #CMD_BURST_TEST
    sta tx_cmd
    lda #$02
    sta tx_len
    lda #BURST_COUNT
    sta tx_buf + 0
    lda #BURST_LEN
    sta tx_buf + 1
    jsr frame_send

    lda JIFFY
    sta t_start

@burst_wait:
    jsr frame_poll
    bcs @got_burst
    lda JIFFY
    sec
    sbc t_start
    cmp #60                 ; 1 second tick
    bcc @burst_wait
    lda JIFFY
    sta t_start
    inc burst_sec
    lda burst_sec
    cmp #$05                ; 5-second timeout without frame
    bcc @burst_wait
    jmp @burst_fail

@got_burst:
    lda rx_cmd
    cmp #CMD_BURST_TEST
    bne @burst_wait
    lda rx_len
    cmp #BURST_LEN
    bne @burst_fail
    lda rx_buf + 0
    cmp burst_seq
    bne @burst_fail

    ; Reset timeout on valid frame
    lda #$00
    sta burst_sec
    lda JIFFY
    sta t_start

    ; Deliberately print a full line per frame to force C64 screen scrolling
    lda #<msg_frame
    ldy #>msg_frame
    jsr print_str
    lda burst_seq
    jsr print_hex
    lda #<msg_ok
    ldy #>msg_ok
    jsr print_str

    inc burst_seq
    lda burst_seq
    cmp #BURST_COUNT
    bcc @burst_wait

    ; All frames received cleanly
    lda #<msg_pass
    ldy #>msg_pass
    jsr print_str
    lda rx_overrun
    jsr print_hex
    lda #$0D
    jsr CHROUT
    jmp @exit

@burst_fail:
    lda #<msg_fail
    ldy #>msg_fail
    jsr print_str
    lda burst_seq
    jsr print_hex
    lda #<msg_ovr
    ldy #>msg_ovr
    jsr print_str
    lda rx_overrun
    jsr print_hex
    lda #$0D
    jsr CHROUT

@exit:
    jsr acia_shutdown
    rts

; Print null-terminated string at A (lo) / Y (hi)
print_str:
    sta $FB
    sty $FC
    ldy #$00
@ps_loop:
    lda ($FB),y
    beq @ps_done
    jsr CHROUT
    iny
    bne @ps_loop
@ps_done:
    rts

; Print byte in A as 2 hex digits
print_hex:
    pha
    lsr a
    lsr a
    lsr a
    lsr a
    tax
    lda hex_tbl,x
    jsr CHROUT
    pla
    and #$0F
    tax
    lda hex_tbl,x
    jmp CHROUT

.segment "RODATA"
dial_str:
    .include "../../build/bridge_host.inc"

hex_tbl:
    .byte "0123456789abcdef"
msg_frame:
    .byte "burst #", 0
msg_ok:
    .byte " ok", $0D, 0
msg_pass:
    .byte "burst pass 24/24 ovr=", 0
msg_fail:
    .byte "burst fail got=", 0
msg_ovr:
    .byte " ovr=", 0
