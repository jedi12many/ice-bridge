; c64/demo/fetch.s - m2 demo: fetch a URL over a bridge TLS stream channel ($0801 PRG)
;
; PING the bridge, OPEN channel 1 as TLS to FETCH_HOST:FETCH_PORT, send an
; HTTP/1.0 GET, and stream the response to the screen. Host->C64 DATA is
; credit gated: WINDOW frames of CHUNK bytes may be in flight, and one credit is
; returned per frame printed, so the 256-byte NMI RX ring can never overflow.
; RUN/STOP sends CLOSE. Target strings come from build/fetch_target.inc.

.import acia_init, acia_shutdown, acia_dial, rx_overrun
.import frame_init, frame_send, frame_poll
.import tx_chan, tx_cmd, tx_len, tx_buf
.import rx_chan, rx_cmd, rx_len, rx_buf
.import print_str, print_hex, putc_ascii

CHROUT      = $FFD2
STOP        = $FFE1         ; Z=1 if RUN/STOP pressed
JIFFY       = $A2

CMD_PING    = $00
CMD_OPEN    = $01
CMD_DATA    = $02
CMD_CLOSE   = $03
CMD_CREDIT  = $04
CMD_ERROR   = $7F

CHAN        = 1
CHUNK       = 64
WINDOW      = 3             ; 3 x (64 + 5) = 207 B on the wire <= 255 B ring
PING_TRIES  = 10
OPEN_SECS   = 15
RX_SECS     = 20

.macro PRINT addr
    lda #<addr
    ldy #>addr
    jsr print_str
.endmacro

.segment "LOADADDR"
    .word $0801

.segment "EXEHDR"
    .word @next, 2026
    .byte $9E, "2061", 0
@next:
    .word 0

.segment "BSS"
t_start:    .res 1
secs:       .res 1
tries:      .res 1
bytes_lo:   .res 1
bytes_hi:   .res 1
closing:    .res 1

.segment "CODE"
start:
    lda #$0E                ; lowercase/uppercase charset
    jsr CHROUT
    PRINT msg_banner

    jsr acia_init
    jsr frame_init
    lda #<dial_str
    sta $FB
    lda #>dial_str
    sta $FC
    jsr acia_dial

; --- PING until the bridge answers --------------------------------------
    lda #PING_TRIES
    sta tries
@ping:
    lda #'.'
    jsr CHROUT
    lda #$00
    sta tx_chan
    sta tx_len
    lda #CMD_PING
    sta tx_cmd
    jsr frame_send
@ping_wait:
    lda #1
    jsr wait_frame
    bcc @ping_retry
    lda rx_cmd
    cmp #CMD_PING
    bne @ping_wait          ; ignore stray frames
    lda rx_len              ; our PING is empty, so an empty PING is the
    beq @ping_wait          ; modem echoing it back while it dials
    jmp linked
@ping_retry:
    cmp #1
    beq @ping_quit          ; RUN/STOP
    dec tries
    bne @ping
    PRINT msg_nolink
@ping_quit:
    jmp done

linked:
    PRINT msg_linked
    ldx #$00
@pr:
    cpx rx_len
    beq @pr_done
    lda rx_buf,x
    jsr putc_ascii
    inx
    bne @pr
@pr_done:
    lda #$0D
    jsr CHROUT

; --- OPEN channel ------------------------------------------------------
    PRINT msg_open
    ldx #$00
@pt:
    lda fetch_target,x
    jsr putc_ascii
    inx
    cpx #fetch_target_len
    bne @pt
    lda #$0D
    jsr CHROUT

    lda #CHAN
    sta tx_chan
    lda #CMD_OPEN
    sta tx_cmd
    lda #FETCH_TYPE
    sta tx_buf
    lda #CHUNK
    sta tx_buf + 1
    ldx #$00
@ct:
    lda fetch_target,x
    sta tx_buf + 2,x
    inx
    cpx #fetch_target_len
    bne @ct
    txa
    clc
    adc #2
    sta tx_len
    jsr frame_send

@open_wait:
    lda #OPEN_SECS
    jsr wait_frame
    bcs @open_frame
    jmp no_frame
@open_frame:
    lda rx_chan
    cmp #CHAN
    bne @open_wait
    lda rx_cmd
    cmp #CMD_ERROR
    bne @not_err
    jmp show_error
@not_err:
    cmp #CMD_OPEN
    bne @open_wait
    lda rx_len              ; the reply is exactly [status]; anything longer
    cmp #1                  ; is our own OPEN echoed back
    bne @open_wait
    lda rx_buf
    bne @open_wait          ; status != 0: not a success reply

    PRINT msg_connected

    ; Grant the initial credit window, then send the request
    lda #CMD_CREDIT
    sta tx_cmd
    lda #1
    sta tx_len
    lda #WINDOW
    sta tx_buf
    jsr frame_send

    lda #CMD_DATA
    sta tx_cmd
    ldx #$00
@cr:
    lda fetch_request,x
    sta tx_buf,x
    inx
    cpx #fetch_request_len
    bne @cr
    stx tx_len
    jsr frame_send

    lda #$00
    sta bytes_lo
    sta bytes_hi
    sta closing

; --- Stream the response -----------------------------------------------
rx_loop:
    lda #RX_SECS
    jsr wait_frame
    bcs @frame
    cmp #1
    beq @stop
    jmp no_frame
@stop:
    lda closing
    bne rx_loop
    inc closing
    PRINT msg_abort
    lda #CHAN
    sta tx_chan
    lda #CMD_CLOSE
    sta tx_cmd
    lda #$00
    sta tx_len
    jsr frame_send
    jmp rx_loop

@frame:
    lda rx_chan
    cmp #CHAN
    bne rx_loop
    lda rx_cmd
    cmp #CMD_DATA
    beq @data
    cmp #CMD_CLOSE
    beq @closed
    cmp #CMD_ERROR
    bne rx_loop
    jmp show_error

@data:
    lda rx_len
    clc
    adc bytes_lo
    sta bytes_lo
    bcc @counted
    inc bytes_hi
@counted:
    ldx #$00
@pd:
    cpx rx_len
    beq @pd_done
    lda rx_buf,x
    jsr putc_ascii
    inx
    bne @pd
@pd_done:
    lda closing
    bne rx_loop             ; no new credit while closing
    lda #CHAN               ; frame consumed: return one credit
    sta tx_chan
    lda #CMD_CREDIT
    sta tx_cmd
    lda #1
    sta tx_len
    sta tx_buf
    jsr frame_send
    jmp rx_loop

@closed:
    PRINT msg_closed
    lda bytes_hi
    jsr print_hex
    lda bytes_lo
    jsr print_hex
    PRINT msg_ovr
    lda rx_overrun
    jsr print_hex
    lda #$0D
    jsr CHROUT
    jmp done

; A=0 timeout, A=1 RUN/STOP
no_frame:
    cmp #1
    beq done
    PRINT msg_timeout
    jmp done

show_error:
    PRINT msg_error
    lda rx_buf + 1
    jsr print_hex
    lda #' '
    jsr CHROUT
    ldx #2
@e:
    cpx rx_len
    bcs @e_done
    lda rx_buf,x
    jsr putc_ascii
    inx
    bne @e
@e_done:
    lda #$0D
    jsr CHROUT

done:
    jsr acia_shutdown
    rts

; Wait up to A seconds for a frame.
; C=1: frame in rx_*.  C=0: A=0 timeout, A=1 RUN/STOP pressed.
wait_frame:
    sta secs
    lda JIFFY
    sta t_start
@poll:
    jsr frame_poll
    bcs @got
    jsr STOP
    beq @stop
    lda JIFFY
    sec
    sbc t_start
    cmp #60
    bcc @poll
    lda t_start
    clc
    adc #60
    sta t_start
    dec secs
    bne @poll
    lda #$00
    clc
    rts
@stop:
    lda #$01
    clc
@got:
    rts

.segment "RODATA"
dial_str:
    .include "../../build/bridge_host.inc"

    .include "../../build/fetch_target.inc"

msg_banner:
    .byte $93, "ice-bridge fetch (m2)", $0D, "dialing", 0
msg_nolink:
    .byte $0D, "no reply from bridge", $0D, 0
msg_linked:
    .byte $0D, "link: ", 0
msg_open:
    .byte "open ", 0
msg_connected:
    .byte "connected, sending GET", $0D, $0D, 0
msg_abort:
    .byte $0D, "[stop] closing...", $0D, 0
msg_closed:
    .byte $0D, "-- closed. bytes=$", 0
msg_ovr:
    .byte " ovr=$", 0
msg_timeout:
    .byte $0D, "timeout waiting for bridge", $0D, 0
msg_error:
    .byte $0D, "bridge error $", 0
