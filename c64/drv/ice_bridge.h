#ifndef ICE_BRIDGE_H
#define ICE_BRIDGE_H

/* ice-bridge constants and driver symbols. See docs/protocol.md.
 *
 * The driver entry points are assembly routines, not cc65 __fastcall__
 * functions: they take arguments in zero page ($FB/$FC) and return status in
 * the carry flag. Call them from C via small asm wrappers.
 */

#include <stdint.h>

#define ICE_SYNC            0xA5
#define ICE_MAX_PAYLOAD     240
#define ICE_NUM_CHANNELS    8      /* 0 = control, 1..7 = streams */

/* Commands */
#define ICE_CMD_PING        0x00
#define ICE_CMD_OPEN        0x01
#define ICE_CMD_DATA        0x02
#define ICE_CMD_CLOSE       0x03
#define ICE_CMD_CREDIT      0x04
#define ICE_CMD_CRYPTO_HASH 0x10
#define ICE_CMD_CRYPTO_SIGN 0x11
#define ICE_CMD_RNG_BYTES   0x13
#define ICE_CMD_BURST_TEST  0x14
#define ICE_CMD_ERROR       0x7F

/* CMD_OPEN transport types */
#define ICE_OPEN_TCP        0x00
#define ICE_OPEN_TLS        0x01

/* CMD_ERROR codes: payload = [orig_cmd, code, ascii detail...] */
#define ICE_ERR_CRC         0x01
#define ICE_ERR_UNKNOWN_CMD 0x02
#define ICE_ERR_BAD_CHAN    0x03
#define ICE_ERR_CHAN_BUSY   0x04
#define ICE_ERR_DENIED      0x05
#define ICE_ERR_CONNECT     0x06
#define ICE_ERR_TLS         0x07
#define ICE_ERR_BAD_PAYLOAD 0x08
#define ICE_ERR_NOT_OPEN    0x09

/* CMD_CLOSE reasons (host -> C64) */
#define ICE_CLOSE_REQUESTED    0x00
#define ICE_CLOSE_REMOTE_EOF   0x01
#define ICE_CLOSE_REMOTE_ERROR 0x02

/* Frame buffers (frame.s). Each block is contiguous: chan, cmd, len, buf. */
extern uint8_t tx_chan, tx_cmd, tx_len, tx_buf[ICE_MAX_PAYLOAD];
extern uint8_t rx_chan, rx_cmd, rx_len, rx_buf[ICE_MAX_PAYLOAD];
extern uint8_t rx_overrun;   /* acia.s: RX bytes dropped, clamps at 255 */

/* Shard (icebridge.80) ABI, relative to the shard base ($8000) */
#define ICE_SHARD_INIT       0x00
#define ICE_SHARD_DIAL       0x03
#define ICE_SHARD_SEND       0x06
#define ICE_SHARD_POLL       0x09
#define ICE_SHARD_SHUTDOWN   0x0C
#define ICE_SHARD_MAGIC      0x0F   /* "IB" */
#define ICE_SHARD_ABI        0x11   /* ABI version byte (1) */
#define ICE_SHARD_TX_BLOCK   0x12   /* .word -> tx block */
#define ICE_SHARD_RX_BLOCK   0x14   /* .word -> rx block */
#define ICE_SHARD_RX_OVERRUN 0x16   /* .word -> rx_overrun */

#endif
