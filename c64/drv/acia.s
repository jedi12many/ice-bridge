; c64/drv/acia.s - MOS 6551 SwiftLink driver with 256-byte NMI RX ring buffer (ca65)
; Default base $DE00 (TeensyROM+, VICE, C64U).

.export acia_init, acia_shutdown, acia_putc, acia_getc_nb, acia_puts, acia_dial
.export rx_ring, rx_overrun, rx_hwerr, rx_peak, rts_pauses, rx_head, rx_tail

ACIA_BASE = $DE00
ACIA_DATA = ACIA_BASE + 0   ; R: RX byte, W: TX byte
ACIA_STAT = ACIA_BASE + 1   ; R: Status,  W: Programmed reset
ACIA_CMD  = ACIA_BASE + 2   ; Command register
ACIA_CTRL = ACIA_BASE + 3   ; Control register

STAT_RDRF = $08             ; Receive Data Register Full
STAT_TDRE = $10             ; Transmit Data Register Empty (unused: TX is timed, see acia_putc)
STAT_ERRS = $07             ; Overrun | framing | parity error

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
rx_hwerr:    .res 1         ; bytes the 6551 flagged (overrun/framing/parity)
rts_paused:  .res 1
rx_peak:     .res 1         ; most bytes ever waiting in the ring
rts_pauses:  .res 1         ; times RTS was dropped to pause the modem (clamped)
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
    sta rx_hwerr
    sta rx_peak
    sta rts_pauses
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
    txa
    and #STAT_ERRS          ; byte damaged or one lost before it (NMI too late)
    beq @stat_ok
    inc rx_hwerr
    bne @stat_ok
    dec rx_hwerr            ; Clamp at 255
@stat_ok:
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
    cmp rx_peak
    bcc @no_peak
    sta rx_peak
@no_peak:
    cmp #RTS_HIGH
    bcc @exit_nmi
    lda rts_paused
    bne @exit_nmi
    lda #CMD_PAUSE
    sta ACIA_CMD
    lda #$01
    sta rts_paused
    inc rts_pauses
    bne @exit_nmi
    dec rts_pauses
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
;
; Timed, not status-polled: write the byte, then wait one character time
; (10 bits at 38400 baud = 260 us = 257 PAL / 266 NTSC cycles) so the next
; write cannot overrun the transmitter. Polling ACIA_STAT for TDRE here races
; the RX NMI: reading the status register clears the 6551's interrupt flag, so
; a byte arriving at that instant may never raise its NMI and is overwritten
; by the next one. The C64 Ultimate's 6551 shows exactly that under full-duplex
; traffic (one byte lost, no overrun bit). Only the NMI handler reads status
; now. NMIs during the delay only lengthen it, which is harmless.
; Gap between two writes = this routine after the STA (~35 cycles + 5 per loop)
; + the caller's own loop. The tightest caller is acia_puts (~16 cycles), so
; 45 loops give >= 275 cycles everywhere; frame_send (CRC per byte) ~320.
TX_DELAY = 45
acia_putc:
    sta ACIA_DATA
    pha
    txa
    pha
    ldx #TX_DELAY
@delay:
    dex
    bne @delay
    pla
    tax
    pla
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
