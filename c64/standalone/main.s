; c64/standalone/main.s - Minimal ice-bridge PING tester ($0801 PRG)

.import acia_init, acia_dial, frame_init, frame_send, frame_poll
.import tx_chan, tx_cmd, tx_len, rx_len, rx_buf

CHROUT = $FFD2

.segment "LOADADDR"
    .word $0801

.segment "EXEHDR"
    .word @next, 2026
    .byte $9E, "2061", 0
@next:
    .word 0

.segment "CODE"
start:
    jsr acia_init
    jsr frame_init

    ; Dial local host bridge (edit IP in dial_str for LAN tests)
    lda #<dial_str
    sta $FB
    lda #>dial_str
    sta $FC
    jsr acia_dial

    ; Send CMD_PING on channel 0
    lda #$00
    sta tx_chan
    sta tx_cmd
    sta tx_len
    jsr frame_send

    ; Wait for reply frame and print payload
@wait:
    jsr frame_poll
    bcc @wait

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
    .byte "atdt 127.0.0.1:8080", 0  ; -t c64 maps lowercase to ASCII A-Z
