; c64/lib/print.s - small KERNAL screen-output helpers shared by the demo PRGs (ca65)

.export print_str, print_hex, putc_ascii

CHROUT = $FFD2

.segment "CODE"

; Print null-terminated PETSCII string at A (lo) / Y (hi). Uses $FB/$FC.
print_str:
    sta $FB
    sty $FC
    ldy #$00
@loop:
    lda ($FB),y
    beq @done
    jsr CHROUT
    iny
    bne @loop
@done:
    rts

; Print byte in A as 2 lowercase hex digits. Clobbers A, X.
print_hex:
    pha
    lsr a
    lsr a
    lsr a
    lsr a
    tax
    lda hex_tbl,x
    jsr CHROUT
    pla
    and #$0F
    tax
    lda hex_tbl,x
    jmp CHROUT

; Print one ASCII byte in A, translated for the lowercase/uppercase charset
; (switch with CHROUT $0E first). LF -> CR, CR dropped, TAB -> space, other
; control and non-ASCII (>= $7F, e.g. UTF-8) bytes dropped. Preserves X, Y.
putc_ascii:
    cmp #$0A
    beq @newline
    cmp #$09
    beq @space
    cmp #$20
    bcc @skip               ; controls incl. CR
    cmp #$7F
    bcs @skip
    cmp #$61
    bcs @lower              ; $61-$7E
    cmp #$41
    bcc @out                ; $20-$40 identical in PETSCII
    cmp #$5F
    beq @underscore         ; '_' would show as a left arrow
    cmp #$5B
    bcs @out                ; $5B-$60 close enough
    ora #$80                ; 'A'-'Z' -> $C1-$DA (uppercase in lowercase set)
    bne @out
@lower:
    cmp #$7B
    bcs @out                ; {|}~ -> nearest PETSCII glyphs
    and #$DF                ; 'a'-'z' -> $41-$5A (lowercase in lowercase set)
@out:
    jmp CHROUT
@newline:
    lda #$0D
    jmp CHROUT
@space:
    lda #$20
    jmp CHROUT
@underscore:
    lda #$A4                ; lower 1/8 block, reads as an underscore
    jmp CHROUT
@skip:
    rts

.segment "RODATA"
hex_tbl:
    .byte $30,$31,$32,$33,$34,$35,$36,$37,$38,$39,$41,$42,$43,$44,$45,$46
