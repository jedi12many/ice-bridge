; c64/drv/frame.s - $A5 binary frame TX/RX + CRC-8 (ca65)

.import acia_putc, acia_getc_nb
.export frame_init, frame_send, frame_poll
.export tx_chan, tx_cmd, tx_len, tx_buf
.export rx_chan, rx_cmd, rx_len, rx_buf

FRAME_SYNC    = $A5
MAX_PAYLOAD   = 240

.segment "BSS"
; NOTE: tx_* and rx_* must stay contiguous and in this order: the shard ABI
; exports tx_chan / rx_chan as base pointers to {chan, cmd, len, buf[240]}.
tx_chan:  .res 1
tx_cmd:   .res 1
tx_len:   .res 1
tx_buf:   .res MAX_PAYLOAD

rx_chan:  .res 1
rx_cmd:   .res 1
rx_len:   .res 1
rx_buf:   .res MAX_PAYLOAD

rx_state: .res 1
rx_idx:   .res 1
rx_crc:   .res 1
crc_val:  .res 1

.segment "CODE"

frame_init:
    lda #$00
    sta rx_state
    sta rx_idx
    rts

; Update crc_val with byte in A (poly 0x07). Preserves Y.
crc8_update:
    eor crc_val
    ldx #$08
@bit:
    asl a
    bcc @no_xor
    eor #$07
@no_xor:
    dex
    bne @bit
    sta crc_val
    rts

; Transmit byte in A and fold into crc_val. Preserves Y.
tx_byte_crc:
    pha
    jsr crc8_update
    pla
    jmp acia_putc

; Send frame from tx_chan, tx_cmd, tx_len, tx_buf
frame_send:
    lda #$00
    sta crc_val
    lda #FRAME_SYNC
    jsr tx_byte_crc
    lda tx_chan
    jsr tx_byte_crc
    lda tx_cmd
    jsr tx_byte_crc
    lda tx_len
    jsr tx_byte_crc
    ldy #$00
@loop:
    cpy tx_len
    beq @send_crc
    lda tx_buf,y
    jsr tx_byte_crc
    iny
    bne @loop
@send_crc:
    lda crc_val
    jmp acia_putc

; Poll ACIA for next RX byte. Returns C=1 when a valid frame is ready.
frame_poll:
    jsr acia_getc_nb
    bcs @got_byte
    rts
@got_byte:
    tay                     ; Save received byte in Y
    lda rx_state
    bne @st1
    ; State 0: WAIT_SYNC
    cpy #FRAME_SYNC
    beq @sync_ok
    clc
    rts
@sync_ok:
    lda #$00
    sta crc_val
    tya
    jsr crc8_update
    lda crc_val
    sta rx_crc
    lda #$01
    sta rx_state
    clc
    rts
@st1:
    cmp #$01
    bne @st2
    sty rx_chan
    jsr @rx_crc_step
    lda #$02
    sta rx_state
    clc
    rts
@st2:
    cmp #$02
    bne @st3
    sty rx_cmd
    jsr @rx_crc_step
    lda #$03
    sta rx_state
    clc
    rts
@st3:
    cmp #$03
    bne @st4
    cpy #(MAX_PAYLOAD + 1)  ; Guard rx_buf against corrupt lengths
    bcs @reset_rx
    sty rx_len
    jsr @rx_crc_step
    lda #$00
    sta rx_idx
    lda rx_len
    beq @to_crc
    lda #$04
    sta rx_state
    clc
    rts
@to_crc:
    lda #$05
    sta rx_state
    clc
    rts
@st4:
    cmp #$04
    bne @st5
    ldx rx_idx
    tya
    sta rx_buf,x
    jsr @rx_crc_step
    inc rx_idx
    lda rx_idx
    cmp rx_len
    beq @to_crc
    clc
    rts
@st5:
    lda #$00
    sta rx_state
    cpy rx_crc
    bne @not_done
    sec
    rts
@reset_rx:
    lda #$00
    sta rx_state
@not_done:
    clc
    rts

@rx_crc_step:
    lda rx_crc
    sta crc_val
    tya
    jsr crc8_update
    lda crc_val
    sta rx_crc
    rts
