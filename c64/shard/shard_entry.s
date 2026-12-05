; c64/shard/shard_entry.s - OS shard jump table for icebridge.80

.import acia_init, acia_dial, frame_init, frame_send, frame_poll

.segment "JUMPTAB"
    jmp shard_init      ; +$00: Init ACIA + frame state
    jmp acia_dial       ; +$03: Dial host:port via ($FB/$FC)
    jmp frame_send      ; +$06: Send $A5 frame from tx_*
    jmp frame_poll      ; +$09: Poll RX; C=1 when rx_* ready

.segment "CODE"
shard_init:
    jsr acia_init
    jmp frame_init
