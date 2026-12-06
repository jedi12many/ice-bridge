; c64/drv/acia.s - MOS 6551 SwiftLink driver with 256-byte NMI RX ring buffer (ca65)
; Default base $DE00 (TeensyROM+, VICE, C64U).

.export acia_init, acia_shutdown, acia_putc, acia_getc_nb, acia_puts, acia_dial
.export rx_overrun, rx_head, rx_tail

ACIA_BASE = $DE00
ACIA_DATA = ACIA_BASE + 0   ; R: RX byte, W: TX byte
ACIA_STAT = ACIA_BASE + 1   ; R: Status,  W: Programmed reset
ACIA_CMD  = ACIA_BASE + 2   ; Command register
ACIA_CTRL = ACIA_BASE + 3   ; Control register

STAT_RDRF = $08             ; Receive Data Register Full
STAT_TDRE = $10             ; Transmit Data Register Empty

CMD_POLL  = $0B             ; DTR on, RX IRQ off, TX IRQ off, RTS on
CMD_NMI   = $09             ; DTR on, RX IRQ on,  TX IRQ off, RTS on
CMD_PAUSE = $01             ; DTR on, RX IRQ on,  TX IRQ off, RTS off (flow pause)

RTS_HIGH  = 192             ; Deassert RTS when buffered bytes >= 192
RTS_LOW   = 64              ; Reassert RTS when buffered bytes < 64

NMI_VEC   = $0318           ; KERNAL NMI vector

.segment "BSS"
rx_ring:     .res 256
rx_head:     .res 1
rx_tail:     .res 1
rx_overrun:  .res 1
rts_paused:  .res 1
old_nmi:     .res 2

.segment "CODE"

; Initialize 6551: 38400 baud (SwiftLink), 8N1, DTR+RTS active, NMI-driven RX ring
acia_init:
    lda #$00
    sta ACIA_STAT           ; Programmed reset
    lda #$1F                ; 1 stop, 8-bit, internal clock, 38.4k
    sta ACIA_CTRL
    lda #CMD_POLL           ; Keep RX NMI disabled while hooking vector
    sta ACIA_CMD

    ; Reset ring buffer state
    lda #$00
    sta rx_head
    sta rx_tail
    sta rx_overrun
    sta rts_paused

    ; Hook $0318/$0319 unless it already points to acia_nmi
    ; (Avoids relying on uninitialized BSS in bare PRGs)
    sei
    lda NMI_VEC
    cmp #<acia_nmi
    bne @hook_nmi
    lda NMI_VEC + 1
    cmp #>acia_nmi
    beq @already_hooked
@hook_nmi:
    lda NMI_VEC
    sta old_nmi
    lda NMI_VEC + 1
    sta old_nmi + 1
    lda #<acia_nmi
    sta NMI_VEC
    lda #>acia_nmi
    sta NMI_VEC + 1
@already_hooked:
    cli

    lda ACIA_STAT           ; Clear any stale status/data
    lda ACIA_DATA
    lda #CMD_NMI            ; Enable RX NMI + RTS/DTR active
    sta ACIA_CMD
    rts

; Disable ACIA NMI and restore original KERNAL NMI vector
acia_shutdown:
    lda #CMD_POLL
    sta ACIA_CMD
    lda ACIA_STAT
    lda ACIA_DATA
    sei
    lda NMI_VEC
    cmp #<acia_nmi
    bne @done
    lda NMI_VEC + 1
    cmp #>acia_nmi
    bne @done
    lda old_nmi
    sta NMI_VEC
    lda old_nmi + 1
    sta NMI_VEC + 1
@done:
    cli
    rts

; NMI handler for 6551 RX (chains to old_nmi if not from ACIA)
acia_nmi:
    pha
    txa
    pha

    lda ACIA_STAT
    tax
    and #STAT_RDRF
    bne @read_byte
    txa
    bmi @exit_nmi           ; ACIA asserted NMI (status change), already cleared

    ; Not our NMI (e.g., RESTORE key or CIA2) -> chain to saved vector
    pla
    tax
    pla
    jmp (old_nmi)

@read_byte:
    ldx rx_head
    txa
    clc
    adc #$01
    cmp rx_tail
    beq @overflow

    lda ACIA_DATA
    sta rx_ring,x
    inc rx_head

    ; Assert RTS flow pause if ring >= RTS_HIGH bytes
    lda rx_head
    sec
    sbc rx_tail
    cmp #RTS_HIGH
    bcc @exit_nmi
    lda rts_paused
    bne @exit_nmi
    lda #CMD_PAUSE
    sta ACIA_CMD
    lda #$01
    sta rts_paused
    jmp @exit_nmi

@overflow:
    lda ACIA_DATA           ; Drain register to clear RDRF
    inc rx_overrun
    bne @exit_nmi
    dec rx_overrun          ; Clamp at 255

@exit_nmi:
    pla
    tax
    pla
    rti

; Blocking send: A = byte to transmit. Preserves X and Y.
acia_putc:
    pha
@wait_tx:
    lda ACIA_STAT
    and #STAT_TDRE
    beq @wait_tx
    pla
    sta ACIA_DATA
    rts

; Non-blocking receive from NMI ring: C=1 & A=byte if ready; C=0 if empty. Preserves Y.
acia_getc_nb:
    ldx rx_tail
    cpx rx_head
    beq @empty
    lda rx_ring,x
    inc rx_tail
    pha

    ; Resume RTS if paused and ring drained below RTS_LOW
    lda rts_paused
    beq @ok
    lda rx_head
    sec
    sbc rx_tail
    cmp #RTS_LOW
    bcs @ok
    lda #CMD_NMI
    sta ACIA_CMD
    lda #$00
    sta rts_paused
@ok:
    pla
    sec
    rts
@empty:
    clc
    rts

; Send null-terminated string pointed to by ($FB/$FC)
acia_puts:
    ldy #$00
@loop:
    lda ($FB),y
    beq @done
    jsr acia_putc
    iny
    bne @loop
@done:
    rts

; Dial host:port (e.g. "atdt 192.168.1.50:8080") pointed to by ($FB/$FC)
acia_dial:
    jsr acia_puts
    lda #$0D                ; CR
    jmp acia_putc
