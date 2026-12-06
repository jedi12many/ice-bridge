# ice-bridge Binary Frame Protocol ($A5), version 2

Every message between the C64 and the companion bridge uses a fixed 4-byte
header, 0-240 bytes of payload, and a trailing CRC-8 (poly 0x07, init 0x00,
computed over SYNC..last payload byte).

## Frame Layout
    +--------+--------+--------+--------+-------------------+--------+
    |  SYNC  |  CHAN  |  CMD   |  LEN   |   PAYLOAD (0-240) | CRC-8  |
    | ($A5)  | (0..7) | (1 B)  | (1 B)  |    (LEN bytes)    | (1 B)  |
    +--------+--------+--------+--------+-------------------+--------+

Bytes before a SYNC (modem chatter such as the `atdt ...` dial string or
`NO CARRIER`) are ignored. A frame with `LEN > 240` or a bad CRC is dropped
silently; stream channels recover by retransmission (see Reliability).

- **Host parser:** on a bad frame it discards only the SYNC byte and rescans,
  so a real frame behind a false sync is still found.
- **C64 parser** (`frame_poll`): returns to WAIT_SYNC on a bad frame and does
  not rescan. It also watches the skipped bytes for the modem's `NO CARRIER`
  and sets `link_lost`.

## Channels
- **Channel 0:** control. PING, HELLO, crypto and test RPCs are answered on
  the channel they arrive on, but by convention they use 0.
- **Channels 1-7:** independent, reliable byte streams opened with `CMD_OPEN`.

## Command Table
| CMD   | Name            | Dir   | Payload                                          |
| :---- | :-------------- | :---- | :----------------------------------------------- |
| $00   | CMD_PING        | C->H  | (none)                                           |
|       |                 | H->C  | ASCII `ICE-BRIDGE OK <unix time>`                |
| $01   | CMD_OPEN        | C->H  | `[type][chunk]` + ASCII `host:port`              |
|       |                 | H->C  | `[$00]` = connected                              |
| $02   | CMD_DATA        | both  | `[seq]` + 1-239 stream bytes                     |
| $03   | CMD_CLOSE       | C->H  | (none): close request                            |
|       |                 | H->C  | `[$00]`: close acknowledged (1 byte)             |
|       |                 | H->C  | `[reason][seq]`: end of stream (FIN, 2 bytes)    |
| $04   | CMD_ACK         | both  | `[next][window][flags]`                          |
| $05   | CMD_HELLO       | C->H  | `[version]` (2)                                  |
|       |                 | H->C  | `[version][max_payload]` + ASCII banner          |
| $10   | CMD_CRYPTO_HASH | both  | data -> 32-byte SHA-256 digest                   |
| $11   | CMD_CRYPTO_SIGN | -     | reserved (phone enclave key), not implemented    |
| $13   | CMD_RNG_BYTES   | both  | `[n]` -> n CSPRNG bytes (default 16, max 240)    |
| $14   | CMD_BURST_TEST  | both  | `[count][len]` -> `count` frames of `len` B      |
| $7F   | CMD_ERROR       | H->C  | `[orig_cmd][code]` + optional ASCII detail       |

`CMD_BURST_TEST` reply frame `n` (`n` = 0..count-1) has payload bytes
`(n + i) & $FF` for `i` in 0..len-1, so byte 0 is the sequence number. It is a
test of the C64 RX path (NMI ring buffer and RTS flow control). PING,
BURST_TEST, HASH and RNG work without HELLO.

## Session start: HELLO

A C64 program starts every session with `HELLO [2]`, retrying once a second
until it gets a reply.

- **Echo-safe:** a modem that is still dialing echoes the C64's own frames
  back. The C64's HELLO is 1 byte and the bridge's reply is at least 2, so the
  C64 only accepts a HELLO with `LEN >= 2`.
- **Resets the session:** the bridge closes every channel this link had open.
  A C64 program that restarts on a modem connection that is still up (the
  modem stays in data mode) therefore starts clean.
- **Version check:** an unsupported version gets
  `ERROR [$05][$0A ERR_VERSION]`. `OPEN` before `HELLO` gets the same error,
  so a version 1 program fails clearly instead of misreading DATA frames.

## Streams (channels 1-7)

    C64                                        Host
     |-- HELLO [2] ----------------------------->|  reset session
     |<-- HELLO [2][240] "ICE-BRIDGE 2" ---------|
     |-- OPEN  ch=1 [TLS][64] "host:443" ------->|  resolve, policy check, connect
     |<-- OPEN ch=1 [$00] -----------------------|  (or ERROR [$01][code] "detail")
     |-- ACK   ch=1 [0][3][0] ------------------>|  next=0, window=3 frames
     |-- DATA  ch=1 [0] "GET / HTTP/1.0..." ---->|  written to the socket
     |<-- ACK  ch=1 [1][4][0] -------------------|  C64's seq 0 received
     |<-- DATA ch=1 [0] (<=64 B) ----------------|
     |<-- DATA ch=1 [1] (<=64 B) ----------------|
     |-- ACK   ch=1 [2][3][0] ------------------>|  both received, window 3
     |   ...                                     |
     |<-- CLOSE ch=1 [$01][7] -------------------|  FIN: remote EOF, seq 7
     |-- ACK   ch=1 [8][0][0] ------------------>|  FIN received; channel free

- **`type`:** `$00` = plain TCP, `$01` = TLS. For TLS the host verifies the
  certificate against `host` (system store plus the `certifi` bundle).
- **`chunk`:** the largest number of stream bytes the host may put in one DATA
  frame on this channel (1-239; `0` means 239).
- **Outbound policy:** the daemon listens on the LAN, so by default `OPEN`
  may only reach public (globally routable) addresses on ports 80 and 443.
  Other targets get `ERROR [$01][$05 DENIED]`. Use `--allow-ports`
  (`*` = any) and `--allow-private` to relax this.

## Reliability

Each direction of each stream channel is an independent sliding window with
8-bit sequence numbers. Sequence numbers start at 0 when the channel opens and
wrap at 256; windows never exceed 16 frames, so wrap-around is unambiguous.

**`DATA [seq] data...`**: one frame of stream bytes. **`CLOSE [reason][seq]`**
from the host (FIN) takes the next sequence number too, so end-of-stream is
delivered in order after the last byte, and is retransmitted like DATA.

**`ACK [next][window][flags]`**, sent by the receiving side:
- **`next`:** every frame with a sequence number before `next` has arrived.
- **`window`:** the sender may have frames up to `next + window - 1`
  outstanding (sent but not yet acknowledged). `0` pauses the sender.
- **`flags` bit 0, GAP:** a frame arrived ahead of `next`, so at least one was
  lost: resend from `next` now instead of waiting for the timeout.

**Receiver rules (both sides)**
- In-order frame (`seq == next`): deliver it, advance `next`, send ACK.
- Duplicate (`seq` before `next`): drop it, send ACK (the earlier ACK was
  probably lost).
- Ahead (`seq` after `next`): drop it, send ACK. Set GAP on the first such
  frame after the last in-order one, not on every one.
- Also send an ACK whenever the window opens (the C64 frees buffer space), and
  the C64 repeats its ACKs for open channels when nothing has arrived for 2 s.
  That covers a lost window update.

**Host as sender** (go-back-N)
- Sends while `outstanding < window` (the C64's last advertised window).
- Keeps every unacknowledged frame. On an ACK, discards frames before `next`.
- Resends everything from `next` when an ACK has GAP set (at most once per
  RTO), or when nothing has been acknowledged for one RTO.
  - RTO starts at 1.5 s and doubles per timeout up to 6 s.
  - After 8 timeouts in a row the bridge gives up on the channel.
- The C64 sizes its windows so that the frames all its channels may have in
  flight fit in the 256-byte NMI ring:
  `sum over channels of window x (chunk + 6) <= 210` bytes on the wire. So
  even if RTS is ignored end to end, the ring cannot overflow while the
  program is polling.

**C64 as sender** (stop-and-wait)
- One DATA frame outstanding per channel. `ice_write` blocks until it is
  acknowledged, so it can resend straight from the caller's buffer and needs
  no extra memory.
- Resends after 1 s without an ACK. After 8 tries the link is considered down.
- The host advertises a window of 4, so a smarter C64 sender may pipeline.

**Closing**
- **C64-initiated:** `CLOSE` (no payload). The bridge tears down the socket
  and replies `CLOSE [$00]`. If that reply is lost the C64 resends `CLOSE`.
  The bridge then answers `ERROR [$03][$09 NOT_OPEN]`, which the C64 also
  treats as closed.
- **Remote-initiated:** FIN `CLOSE [reason][seq]`, in sequence after the last
  DATA. The C64 marks the channel at end of stream once it has buffered
  everything before the FIN, and ACKs it. The bridge frees the channel when the
  FIN is acknowledged. A duplicate FIN for a channel the C64 already freed is
  answered with `ACK [seq+1][0][0]`.
- An `ACK` for a channel that is not open is ignored silently.

## Link supervision (C64 library)
- **Keepalive:** a PING when no frame has arrived for 5 s while any channel is
  open.
- **Link down:** any of these: nothing received for 15 s, `NO CARRIER` seen
  between frames, or a DATA or CLOSE request unacknowledged after 8 tries.
  The library reports `ICE_ERR_LINK`, and the program can call `ice_connect`
  again to redial.
- **Hang-up** (`ice_disconnect`): drop DTR, then the Hayes escape (1 s of
  silence, `+++`, 1 s, `ATH`). This works for modems that ignore DTR.

### CLOSE reasons (host -> C64)
| Code | Meaning                         |
| :--- | :------------------------------ |
| $00  | Ack of a C64-initiated close    |
| $01  | Remote closed (EOF)             |
| $02  | Remote/socket error             |

### ERROR codes
| Code | Name            | When                                              |
| :--- | :-------------- | :------------------------------------------------ |
| $02  | ERR_UNKNOWN_CMD | Unknown command                                   |
| $03  | ERR_BAD_CHAN    | Channel >= 8, or OPEN on channel 0                |
| $04  | ERR_CHAN_BUSY   | OPEN on a channel that is already open            |
| $05  | ERR_DENIED      | OPEN target blocked by policy                     |
| $06  | ERR_CONNECT     | DNS/TCP connect failure or timeout (10 s)         |
| $07  | ERR_TLS         | TLS handshake / certificate failure               |
| $08  | ERR_BAD_PAYLOAD | Malformed payload                                 |
| $09  | ERR_NOT_OPEN    | DATA/CLOSE on a channel that is not open          |
| $0A  | ERR_VERSION     | Unsupported HELLO version, or OPEN before HELLO   |

Code `$01` (ERR_CRC) was version 1 only. In version 2 the bridge counts bad
frames in its log and relies on retransmission instead.

## Shard ABI (`icebridge.80`, base $8000)
The shard exposes the frame layer only. The reliable stream library
(`c64/lib/ice.c`) is linked into C programs statically.

| Offset | Contents                                               |
| :----- | :----------------------------------------------------- |
| +$00   | `jmp shard_init`: ACIA init (hooks NMI) + parser reset |
| +$03   | `jmp acia_dial`: dial the string at (`$FB`/`$FC`)      |
| +$06   | `jmp frame_send`: send the TX block                    |
| +$09   | `jmp frame_poll`: C=1 when the RX block holds a frame  |
| +$0C   | `jmp acia_shutdown`: unhook NMI (call before unload)   |
| +$0F   | `"IB"`, ABI version (1)                                |
| +$12   | `.word` -> TX block `{chan, cmd, len, buf[240]}`       |
| +$14   | `.word` -> RX block `{chan, cmd, len, buf[240]}`       |
| +$16   | `.word` -> `rx_overrun` (bytes dropped, clamps at 255) |
