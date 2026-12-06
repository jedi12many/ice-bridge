; c64/shard/shard_entry.s - OS shard jump table + ABI block for icebridge.80
;
; Layout at the shard base ($8000):
;   +$00  jmp shard_init      Init ACIA (hooks NMI) + frame parser
;   +$03  jmp acia_dial       Dial host:port string at ($FB/$FC)
;   +$06  jmp frame_send      Send frame from TX block
;   +$09  jmp frame_poll      Poll RX; C=1 when RX block holds a valid frame
;   +$0C  jmp acia_shutdown   Disable ACIA NMI, restore $0318 (call before unload!)
;   +$0F  .byte "IB", ABI     Magic + ABI version
;   +$12  .word tx_block      -> chan, cmd, len, buf[240]
;   +$14  .word rx_block      -> chan, cmd, len, buf[240]
;   +$16  .word rx_overrun    -> byte: RX bytes dropped (ring full, clamps at 255)

.import acia_init, acia_dial, acia_shutdown, rx_overrun
.import frame_init, frame_send, frame_poll
.import tx_chan, rx_chan

ICE_ABI_VERSION = 1

.segment "JUMPTAB"
    jmp shard_init
    jmp acia_dial
    jmp frame_send
    jmp frame_poll
    jmp acia_shutdown
    .byte $49, $42, ICE_ABI_VERSION     ; ASCII "IB" (explicit: ca65 -t c64 remaps strings)
    .word tx_chan
    .word rx_chan
    .word rx_overrun

.segment "CODE"
shard_init:
    jsr acia_init
    jmp frame_init
