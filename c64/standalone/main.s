; c64/standalone/main.s - Hardware-safe ice-bridge PING tester ($0801 PRG)

.import acia_init, acia_dial, frame_init, frame_send, frame_poll
.import tx_chan, tx_cmd, tx_len, rx_len, rx_buf

CHROUT = $FFD2
JIFFY  = $A2

.segment "LOADADDR"
    .word $0801

.segment "EXEHDR"
    .word @next, 2026
    .byte $9E, "2061", 0
@next:
    .word 0

.segment "BSS"
t_start: .res 1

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
    sta tx_cmd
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
@print:
    cpx rx_len
    beq @done
    lda rx_buf,x
    jsr CHROUT
    inx
    bne @print
@done:
    lda #$0D
    jsr CHROUT
    rts

.segment "RODATA"
dial_str:
    .include "../../build/bridge_host.inc"
