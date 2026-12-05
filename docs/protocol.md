# ice-bridge Binary Frame Protocol ($A5)

Every message between the C64 and the companion bridge uses a fixed 4-byte
header, 0-240 bytes of payload, and a trailing CRC-8 (poly 0x07, init 0x00).

## Frame Layout
    +--------+--------+--------+--------+-------------------+--------+
    |  SYNC  |  CHAN  |  CMD   |  LEN   |   PAYLOAD (0-240) | CRC-8  |
    | ($A5)  | (0..7) | (1 B)  | (1 B)  |    (LEN bytes)    | (1 B)  |
    +--------+--------+--------+--------+-------------------+--------+

## Command Table
| CMD   | Name            | Description                                |
| :---- | :-------------- | :----------------------------------------- |
| $00   | CMD_PING        | Echo / liveness check with host timestamp  |
| $01   | CMD_OPEN        | Open TLS/HTTPS/WSS/SSH channel on phone    |
| $02   | CMD_DATA        | Stream payload on channel                  |
| $03   | CMD_CLOSE       | Close channel                              |
| $10   | CMD_CRYPTO_HASH | Compute SHA-256 over payload (32B reply)   |
| $11   | CMD_CRYPTO_SIGN | Sign payload with phone enclave key        |
| $13   | CMD_RNG_BYTES   | Return N CSPRNG bytes (max 240)            |
