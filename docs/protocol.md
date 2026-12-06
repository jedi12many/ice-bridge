# ice-bridge Binary Frame Protocol ($A5)

Every message between the C64 and the companion bridge uses a fixed 4-byte
header, 0-240 bytes of payload, and a trailing CRC-8 (poly 0x07, init 0x00,
computed over SYNC..last payload byte).

## Frame Layout
    +--------+--------+--------+--------+-------------------+--------+
    |  SYNC  |  CHAN  |  CMD   |  LEN   |   PAYLOAD (0-240) | CRC-8  |
    | ($A5)  | (0..7) | (1 B)  | (1 B)  |    (LEN bytes)    | (1 B)  |
    +--------+--------+--------+--------+-------------------+--------+

Bytes before a SYNC (modem chatter such as the `atdt ...` dial string) are
ignored. A frame with `LEN > 240` or a bad CRC is dropped.

- **Host parser:** on a bad frame it discards only the SYNC byte and rescans,
  so a real frame behind a false sync is still found.
- **C64 parser** (`frame_poll`): returns to WAIT_SYNC on a bad frame and does
  not rescan.

## Channels
- **Channel 0:** control. PING, crypto and test RPCs are answered on the
  channel they arrive on, but by convention they use 0.
- **Channels 1-7:** independent byte streams opened with `CMD_OPEN`.

## Command Table
| CMD   | Name            | Dir   | Payload                                       |
| :---- | :-------------- | :---- | :-------------------------------------------- |
| $00   | CMD_PING        | C->H  | (none)                                        |
|       |                 | H->C  | ASCII `ICE-BRIDGE OK <unix time>`             |
| $01   | CMD_OPEN        | C->H  | `[type][chunk]` + ASCII `host:port`           |
|       |                 | H->C  | `[$00]` = connected                           |
| $02   | CMD_DATA        | both  | 1-240 stream bytes                            |
| $03   | CMD_CLOSE       | C->H  | (none)                                        |
|       |                 | H->C  | `[reason]`                                    |
| $04   | CMD_CREDIT      | C->H  | `[n]`: grants n more host->C64 DATA frames    |
| $10   | CMD_CRYPTO_HASH | both  | data -> 32-byte SHA-256 digest                |
| $11   | CMD_CRYPTO_SIGN | -     | reserved (phone enclave key), not implemented |
| $13   | CMD_RNG_BYTES   | both  | `[n]` -> n CSPRNG bytes (default 16, max 240) |
| $14   | CMD_BURST_TEST  | both  | `[count][len]` -> `count` frames of `len` B   |
| $7F   | CMD_ERROR       | H->C  | `[orig_cmd][code]` + optional ASCII detail    |

`CMD_BURST_TEST` reply frame `n` (`n` = 0..count-1) has payload bytes
`(n + i) & $FF` for `i` in 0..len-1, so byte 0 is the sequence number. It is a
test of the C64 RX path (NMI ring buffer and RTS flow control).

## Streams (channels 1-7)

    C64                                   Host
     |-- OPEN  ch=1 [TLS][64]"host:443" -->|  resolve, policy check, connect
     |<-- OPEN ch=1 [$00] -----------------|  (or ERROR [$01][code] "detail")
     |-- CREDIT ch=1 [3] ----------------->|
     |-- DATA  ch=1 "GET / HTTP/1.0..." -->|  written to the socket
     |<-- DATA ch=1 (<=64 B) --------------|  credit 3 -> 2
     |-- CREDIT ch=1 [1] ----------------->|  after the C64 consumed a frame
     |   ...                               |
     |<-- CLOSE ch=1 [$01] ----------------|  remote EOF; channel is free

- **`type`:** `$00` = plain TCP, `$01` = TLS. For TLS the host verifies the
  certificate against `host` using the system trust store.
- **`chunk`:** the largest DATA payload the host may send on this channel
  (1-240; `0` means 240).
- **Credit flow control:** the host sends a DATA frame only while it holds
  credit for that channel, and each frame uses up one credit. Credit starts at
  0 when a channel opens and is capped at 255.
  - Size the window so that `credit x (chunk + 5)` stays at or below 255 bytes
    (the size of the RX ring). Then the C64 cannot be overrun even if RTS is
    not honoured end to end, for example by modem emulation.
  - Example: chunk 64 and a window of 3 gives 207 bytes on the wire.
- A CREDIT for a channel that is not open is ignored silently: the C64
  legitimately returns credit for frames that were in flight when the host
  sent CLOSE.
- **C64 -> host DATA** is not credit gated. The host buffers it towards the
  socket.
- **Closing:**
  - The C64 sends `CLOSE`; the host tears down the socket and acks with
    `CLOSE [$00]`.
  - When the remote end finishes, the host sends `CLOSE [$01]` (EOF) or
    `CLOSE [$02]` (error), after the last DATA frame.
  - Either way the channel can be reused.
- **Outbound policy:** the daemon listens on the LAN, so by default `OPEN`
  may only reach public (globally routable) addresses on ports 80 and 443.
  Other targets get `ERROR [$01][$05 DENIED]`. Use `--allow-ports`
  (`*` = any) and `--allow-private` to relax this.

### CLOSE reasons (host -> C64)
| Code | Meaning                         |
| :--- | :------------------------------ |
| $00  | Ack of a C64-initiated close    |
| $01  | Remote closed (EOF)             |
| $02  | Remote/socket error             |

### ERROR codes
| Code | Name            | When                                              |
| :--- | :-------------- | :------------------------------------------------ |
| $01  | ERR_CRC         | Bad CRC (one NAK per run of bad frames)           |
| $02  | ERR_UNKNOWN_CMD | Unknown command                                   |
| $03  | ERR_BAD_CHAN    | Channel >= 8, or OPEN on channel 0                |
| $04  | ERR_CHAN_BUSY   | OPEN on a channel that is already open            |
| $05  | ERR_DENIED      | OPEN target blocked by policy                     |
| $06  | ERR_CONNECT     | DNS/TCP connect failure or timeout (10 s)         |
| $07  | ERR_TLS         | TLS handshake / certificate failure               |
| $08  | ERR_BAD_PAYLOAD | Malformed payload                                 |
| $09  | ERR_NOT_OPEN    | DATA/CLOSE on a channel that is not open          |

## Shard ABI (`icebridge.80`, base $8000)
| Offset | Contents                                              |
| :----- | :---------------------------------------------------- |
| +$00   | `jmp shard_init`: ACIA init (hooks NMI) + parser reset |
| +$03   | `jmp acia_dial`: dial the string at (`$FB`/`$FC`)      |
| +$06   | `jmp frame_send`: send the TX block                    |
| +$09   | `jmp frame_poll`: C=1 when the RX block holds a frame  |
| +$0C   | `jmp acia_shutdown`: unhook NMI (call before unload)   |
| +$0F   | `"IB"`, ABI version (1)                               |
| +$12   | `.word` -> TX block `{chan, cmd, len, buf[240]}`      |
| +$14   | `.word` -> RX block `{chan, cmd, len, buf[240]}`      |
| +$16   | `.word` -> `rx_overrun` (bytes dropped, clamps at 255) |
