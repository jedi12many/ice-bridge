; c64/drv/frame.s - $A5 binary frame TX/RX + CRC-8 (ca65)

.import acia_putc, acia_getc_nb
.export frame_init, frame_send, frame_poll
.export tx_chan, tx_cmd, tx_len, tx_buf
.export rx_chan, rx_cmd, rx_len, rx_buf
.export link_lost, rx_crcerr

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

link_lost: .res 1           ; set to 1 when the modem prints NO CARRIER
nc_idx:   .res 1            ; NO CARRIER matcher position
rx_crcerr: .res 1           ; received frames dropped for a bad CRC (clamped at 255)

rx_state: .res 1
rx_idx:   .res 1
rx_crc:   .res 1
crc_val:  .res 1

.segment "CODE"

frame_init:
    lda #$00
    sta rx_state
    sta rx_idx
    sta link_lost
    sta nc_idx
    sta rx_crcerr
    rts

; Match non-frame bytes (Y) against "NO CARRIER", case-insensitively.
; Sets link_lost=1 on a full match. Clobbers A, X.
nc_match:
    tya
    ora #$20                ; fold ASCII case ($20 space is unchanged)
    ldx nc_idx
    cmp nc_str,x
    beq @advance
    ldx #$00
    cmp nc_str
    bne @store
    inx                     ; mismatch, but it may start a new match
    bne @store
@advance:
    inx
    cpx #NC_LEN
    bne @store
    lda #$01
    sta link_lost
    ldx #$00
@store:
    stx nc_idx
    rts

; Update crc_val with byte in A (poly 0x07). Preserves Y.
crc8_update:                ; table-driven: ~14 cycles instead of ~75
    eor crc_val
    tax
    lda crc8_table,x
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
    jsr nc_match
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
    bne @bad_crc
    sec
    rts
@bad_crc:
    inc rx_crcerr
    bne @not_done
    dec rx_crcerr
    clc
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

.segment "RODATA"
nc_str:                     ; "no carrier" in ASCII (explicit: ca65 -t c64 remaps strings)
    .byte $6E,$6F,$20,$63,$61,$72,$72,$69,$65,$72
NC_LEN = * - nc_str

; CRC-8 (poly $07) of a single byte: crc' = crc8_table[crc ^ byte]
crc8_table:
    .byte $00,$07,$0E,$09,$1C,$1B,$12,$15,$38,$3F,$36,$31,$24,$23,$2A,$2D
    .byte $70,$77,$7E,$79,$6C,$6B,$62,$65,$48,$4F,$46,$41,$54,$53,$5A,$5D
    .byte $E0,$E7,$EE,$E9,$FC,$FB,$F2,$F5,$D8,$DF,$D6,$D1,$C4,$C3,$CA,$CD
    .byte $90,$97,$9E,$99,$8C,$8B,$82,$85,$A8,$AF,$A6,$A1,$B4,$B3,$BA,$BD
    .byte $C7,$C0,$C9,$CE,$DB,$DC,$D5,$D2,$FF,$F8,$F1,$F6,$E3,$E4,$ED,$EA
    .byte $B7,$B0,$B9,$BE,$AB,$AC,$A5,$A2,$8F,$88,$81,$86,$93,$94,$9D,$9A
    .byte $27,$20,$29,$2E,$3B,$3C,$35,$32,$1F,$18,$11,$16,$03,$04,$0D,$0A
    .byte $57,$50,$59,$5E,$4B,$4C,$45,$42,$6F,$68,$61,$66,$73,$74,$7D,$7A
    .byte $89,$8E,$87,$80,$95,$92,$9B,$9C,$B1,$B6,$BF,$B8,$AD,$AA,$A3,$A4
    .byte $F9,$FE,$F7,$F0,$E5,$E2,$EB,$EC,$C1,$C6,$CF,$C8,$DD,$DA,$D3,$D4
    .byte $69,$6E,$67,$60,$75,$72,$7B,$7C,$51,$56,$5F,$58,$4D,$4A,$43,$44
    .byte $19,$1E,$17,$10,$05,$02,$0B,$0C,$21,$26,$2F,$28,$3D,$3A,$33,$34
    .byte $4E,$49,$40,$47,$52,$55,$5C,$5B,$76,$71,$78,$7F,$6A,$6D,$64,$63
    .byte $3E,$39,$30,$37,$22,$25,$2C,$2B,$06,$01,$08,$0F,$1A,$1D,$14,$13
    .byte $AE,$A9,$A0,$A7,$B2,$B5,$BC,$BB,$96,$91,$98,$9F,$8A,$8D,$84,$83
    .byte $DE,$D9,$D0,$D7,$C2,$C5,$CC,$CB,$E6,$E1,$E8,$EF,$FA,$FD,$F4,$F3
