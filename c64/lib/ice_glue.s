; c64/lib/ice_glue.s - cc65 C bindings for the asm ACIA + frame driver (ca65)
;
; cc65 prefixes C symbols with '_' and expects results in A (lo) / X (hi);
; the driver returns status in the carry flag. These wrappers bridge the two.

.import acia_init, acia_shutdown, acia_dial, acia_putc
.import rx_ring, rx_head, rx_tail, rx_overrun, rx_hwerr, rx_peak, rts_pauses
.import frame_init, frame_send, frame_poll
.import tx_chan, tx_cmd, tx_len, tx_buf
.import rx_chan, rx_cmd, rx_len, rx_buf
.import link_lost, rx_crcerr

.export _ice_hw_init, _ice_hw_shutdown, _ice_hw_dial, _ice_hw_putc
.export _ice_hw_send, _ice_hw_next

; Driver buffers and flags, under their C names
.export _tx_chan := tx_chan
.export _tx_cmd := tx_cmd
.export _tx_len := tx_len
.export _tx_buf := tx_buf
.export _rx_chan := rx_chan
.export _rx_cmd := rx_cmd
.export _rx_len := rx_len
.export _rx_buf := rx_buf
.export _rx_overrun := rx_overrun
.export _link_lost := link_lost
.export _rx_hwerr := rx_hwerr
.export _rx_peak := rx_peak
.export _rts_pauses := rts_pauses
.export _rx_crcerr := rx_crcerr
.export _rx_ring := rx_ring
.export _rx_head := rx_head
.export _rx_tail := rx_tail

.segment "CODE"

; void ice_hw_init(void): ACIA (hooks NMI, empties ring) + frame parser reset
_ice_hw_init:
    jsr acia_init
    jmp frame_init

; void ice_hw_shutdown(void): ACIA NMI off, KERNAL NMI vector restored
_ice_hw_shutdown:
    jmp acia_shutdown

; void __fastcall__ ice_hw_dial(const char* s): send s + CR to the modem
_ice_hw_dial:
    sta $FB
    stx $FC
    jmp acia_dial

; void __fastcall__ ice_hw_putc(unsigned char c): raw byte to the ACIA
_ice_hw_putc:
    jmp acia_putc

; void ice_hw_send(void): transmit the frame in tx_*
_ice_hw_send:
    jmp frame_send

; unsigned char ice_hw_next(void): feed buffered RX bytes to the parser until
; a frame completes (returns 1, frame in rx_*) or the ring is empty (returns 0).
_ice_hw_next:
@loop:
    lda rx_head
    cmp rx_tail
    beq @empty
    jsr frame_poll
    bcc @loop
    lda #$01
    ldx #$00
    rts
@empty:
    lda #$00
    tax
    rts
