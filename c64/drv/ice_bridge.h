#ifndef ICE_BRIDGE_H
#define ICE_BRIDGE_H

#include <stdint.h>

#define ICE_SYNC            0xA5
#define ICE_CMD_PING        0x00
#define ICE_CMD_OPEN        0x01
#define ICE_CMD_DATA        0x02
#define ICE_CMD_CLOSE       0x03
#define ICE_CMD_CRYPTO_HASH 0x10
#define ICE_CMD_CRYPTO_SIGN 0x11
#define ICE_CMD_RNG_BYTES   0x13

extern uint8_t tx_chan, tx_cmd, tx_len, tx_buf[240];
extern uint8_t rx_chan, rx_cmd, rx_len, rx_buf[240];

void __fastcall__ acia_init(void);
void __fastcall__ frame_init(void);
void __fastcall__ frame_send(void);

#endif
