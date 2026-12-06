/* ice.h - reliable stream client library for ice-bridge (protocol v2, cc65)
 *
 * Link the program with c64/lib/ice.c, c64/lib/ice_glue.s, c64/drv/acia.s and
 * c64/drv/frame.s. Typical use:
 *
 *     if (ice_connect("atdt 10.0.0.5:8080") != ICE_OK) ...
 *     if (ice_open(1, ICE_TLS, "example.com:443") != ICE_OK) ...   (ASCII!)
 *     ice_write(1, req, len);
 *     while ((n = ice_read(1, buf, sizeof buf)) >= 0) { ...; ice_poll(); }
 *     ice_disconnect();
 *
 * Strings that go over the network (host:port, request text) must be ASCII.
 * cc65 compiles C string literals to PETSCII, so convert them first with
 * ice_p2a_str(). Data read from a stream is ASCII (or whatever the remote
 * sends); use ice_a2p() before printing it.
 *
 * Every blocking call keeps the link serviced (incoming frames, ACKs,
 * keepalives) while it waits, and gives up with ICE_ERR_ABORT if RUN/STOP is
 * pressed. Between calls, call ice_poll() often: at least every ~50 ms while
 * data is arriving.
 */
#ifndef ICE_H
#define ICE_H

#include "../drv/ice_bridge.h"

#define ICE_MAX_CHAN   3       /* stream channels 1..ICE_MAX_CHAN */
#define ICE_CHUNK      64      /* bytes per host->C64 DATA frame */
#define ICE_TX_MAX     239     /* bytes per C64->host DATA frame */

#define ICE_TCP        ICE_OPEN_TCP
#define ICE_TLS        ICE_OPEN_TLS

/* Results. 0x02..0x0A are bridge ICE_ERR_* codes passed through from
 * CMD_ERROR (e.g. ICE_ERR_DENIED, ICE_ERR_TLS); ice_err_detail holds the
 * bridge's message. */
#define ICE_OK          0x00
#define ICE_ERR_TIMEOUT 0xF0   /* no reply in time */
#define ICE_ERR_LINK    0xF1   /* link down: call ice_connect() to redial */
#define ICE_ERR_STATE   0xF2   /* bad channel, or channel in the wrong state */
#define ICE_ERR_CLOSED  0xF3   /* stream already closed by the remote end */
#define ICE_ERR_ABORT   0xF4   /* RUN/STOP pressed */

/* ice_status() */
#define ICE_ST_CLOSED   0
#define ICE_ST_OPENING  1
#define ICE_ST_OPEN     2
#define ICE_ST_EOF      3      /* remote closed; buffered data may remain */
#define ICE_ST_CLOSING  4

struct ice_stats {
    unsigned int retx;         /* C64->host frames resent */
    unsigned int dup;          /* duplicate host frames dropped */
    unsigned int gaps;         /* out-of-order host frames dropped */
    unsigned int pings;        /* keepalive PINGs sent */
};

extern struct ice_stats ice_stats;
extern char ice_banner[41];      /* bridge banner from HELLO (ASCII) */
extern char ice_err_detail[41];  /* detail text of the last bridge ERROR (ASCII) */
extern unsigned char rx_overrun; /* NMI ring bytes dropped (should stay 0) */
extern unsigned char rx_hwerr;   /* bytes the 6551 flagged: overrun, framing, parity */
extern unsigned char rx_crcerr;  /* received frames dropped for a bad CRC */
extern unsigned char rx_peak;    /* most bytes ever waiting in the NMI ring */
extern unsigned char rts_pauses; /* times RTS was dropped to pause the modem */

/* Raw receive ring, for diagnostics: the bytes before rx_tail are the most
 * recently parsed ones (until the NMI overwrites them). */
extern unsigned char rx_ring[256];
extern volatile unsigned char rx_head, rx_tail;

/* Called from the library's receive loop right after a frame fails its CRC,
 * while its raw bytes are still in rx_ring. NULL (the default) = off. */
extern void (*ice_crc_hook)(void);

/* Link */
unsigned char __fastcall__ ice_connect(const char* dial);
void ice_disconnect(void);
unsigned char ice_poll(void);    /* ICE_OK, or ICE_ERR_LINK once the link is down */

/* Streams */
unsigned char __fastcall__ ice_open(unsigned char chan, unsigned char type,
                                    const char* hostport_ascii);
int __fastcall__ ice_read(unsigned char chan, void* buf, unsigned char max);
                                 /* bytes read (0 = none yet), or -1: stream over */
unsigned char __fastcall__ ice_write(unsigned char chan, const void* buf,
                                     unsigned int len);
unsigned char __fastcall__ ice_close(unsigned char chan);
unsigned char __fastcall__ ice_avail(unsigned char chan);
unsigned char __fastcall__ ice_status(unsigned char chan);

/* Character sets */
unsigned char __fastcall__ ice_a2p(unsigned char c);  /* ASCII->PETSCII, 0 = skip */
unsigned char __fastcall__ ice_p2a(unsigned char c);  /* PETSCII->ASCII */
char* __fastcall__ ice_p2a_str(char* s);              /* in place; returns s */

/* Jiffy clock (1/60 s), 16 bits */
unsigned int ice_now(void);

#endif
