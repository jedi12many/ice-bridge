; c64/drv/acia.s - Minimal MOS 6551 SwiftLink driver (ca65)
; Default base $DE00 (TeensyROM+, VICE, C64U).

.export acia_init, acia_putc, acia_getc_nb, acia_puts, acia_dial

ACIA_BASE = $DE00
ACIA_DATA = ACIA_BASE + 0   ; R: RX byte, W: TX byte
ACIA_STAT = ACIA_BASE + 1   ; R: Status,  W: Programmed reset
ACIA_CMD  = ACIA_BASE + 2   ; Command register
ACIA_CTRL = ACIA_BASE + 3   ; Control register

STAT_RDRF = $08             ; Receive Data Register Full
STAT_TDRE = $10             ; Transmit Data Register Empty

.segment "CODE"

; Initialize 6551: 38400 baud (SwiftLink), 8N1, DTR+RTS active, polled
acia_init:
    lda #$00
    sta ACIA_STAT           ; Programmed reset
    lda #$1F                ; 1 stop, 8-bit, internal clock, 38.4k
    sta ACIA_CTRL
    lda #$0B                ; No parity, no echo, RTS on, RX IRQ off, DTR on
    sta ACIA_CMD
    rts

; Blocking send: A = byte to transmit
acia_putc:
    pha
@wait_tx:
    lda ACIA_STAT
    and #STAT_TDRE
    beq @wait_tx
    pla
    sta ACIA_DATA
    rts

; Non-blocking receive: C=1 & A=byte if ready; C=0 if empty
acia_getc_nb:
    lda ACIA_STAT
    and #STAT_RDRF
    beq @empty
    lda ACIA_DATA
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
