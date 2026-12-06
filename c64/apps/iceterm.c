/* iceterm.c - terminal over an ice-bridge stream (TCP or TLS), cc65
 *
 *   F1  toggle ASCII / PETSCII mode   (ASCII: translate both ways, RETURN = CR LF;
 *                                      PETSCII: raw bytes, for C64 BBSes)
 *   F7  hang up and quit
 *
 * Telnet option negotiation is handled (ECHO and SUPPRESS-GO-AHEAD accepted,
 * everything else refused). Local echo is on until the server offers to echo.
 */
#include <stdio.h>
#include <string.h>
#include <cbm.h>
#include "ice.h"
#include "ice_config.h"

#define KEY_F1    0x85
#define KEY_F7    0x88
#define KEY_RET   0x0D
#define KEY_DEL   0x14

#define IAC       255
#define DONT      254
#define DO        253
#define WONT      252
#define WILL      251
#define SB        250
#define SE        240
#define OPT_ECHO  1
#define OPT_SGA   3

static unsigned char ascii_mode = 1;
static unsigned char local_echo = 1;
static unsigned char tn_state, tn_verb;
static unsigned char rbuf[64];
static char input[48];

/* Read a line from the keyboard (PETSCII, echoed). */
static void read_line(char* buf, unsigned char max)
{
    unsigned char n = 0, k;
    for (;;) {
        k = cbm_k_getin();
        if (k == KEY_RET) {
            break;
        }
        if (k == KEY_DEL && n) {
            --n;
            cbm_k_bsout(k);
        } else if (k >= 0x20 && k < 0x80 && n < max - 1) {
            buf[n++] = k;
            cbm_k_bsout(k);
        } else if (k >= 0xC1 && k <= 0xDA && n < max - 1) {
            buf[n++] = k;
            cbm_k_bsout(k);
        }
    }
    buf[n] = 0;
    cbm_k_bsout(KEY_RET);
}

static void send_bytes(const unsigned char* p, unsigned char n)
{
    ice_write(1, p, n);
}

static void telnet_reply(unsigned char verb, unsigned char opt)
{
    unsigned char r[3];
    r[0] = IAC;
    r[1] = verb;
    r[2] = opt;
    send_bytes(r, 3);
}

/* Telnet filter: returns 1 if b is data to display. */
static unsigned char telnet(unsigned char b)
{
    switch (tn_state) {
    case 0:
        if (b == IAC) {
            tn_state = 1;
            return 0;
        }
        return 1;
    case 1:                             /* after IAC */
        if (b == IAC) {
            tn_state = 0;
            return 1;                   /* escaped 255 */
        }
        if (b >= WILL && b <= DONT) {
            tn_verb = b;
            tn_state = 2;
        } else if (b == SB) {
            tn_state = 3;
        } else {
            tn_state = 0;               /* GA, NOP, ... */
        }
        return 0;
    case 2:                             /* IAC verb opt */
        tn_state = 0;
        if (tn_verb == WILL) {
            if (b == OPT_ECHO || b == OPT_SGA) {
                if (b == OPT_ECHO) {
                    local_echo = 0;
                }
                telnet_reply(DO, b);
            } else {
                telnet_reply(DONT, b);
            }
        } else if (tn_verb == WONT) {
            if (b == OPT_ECHO) {
                local_echo = 1;
            }
        } else if (tn_verb == DO) {
            telnet_reply(WONT, b);
        }
        return 0;
    case 3:                             /* subnegotiation: skip to IAC SE */
        if (b == IAC) {
            tn_state = 4;
        }
        return 0;
    default:                            /* 4: IAC inside SB */
        tn_state = (b == SE) ? 0 : 3;
        return 0;
    }
}

static void show(unsigned char b)
{
    if (ascii_mode) {
        b = ice_a2p(b);
        if (!b) {
            return;
        }
    }
    cbm_k_bsout(b);
}

static void key_out(unsigned char k)
{
    unsigned char out[2];
    if (ascii_mode) {
        if (k == KEY_RET) {
            out[0] = 0x0D;
            out[1] = 0x0A;
            send_bytes(out, 2);
        } else {
            out[0] = ice_p2a(k);
            send_bytes(out, 1);
        }
    } else {
        send_bytes(&k, 1);
    }
    if (local_echo) {
        cbm_k_bsout(k);
    }
}

int main(void)
{
    unsigned char r, k, i, tls;
    int n;

    cbm_k_bsout(0x0E);
    printf("%ciceterm (ice-bridge m3)\n\n", 0x93);
    printf("host:port [%s]\n? ", TERM_TARGET);
    read_line(input, sizeof input);
    if (!input[0]) {
        strcpy(input, TERM_TARGET);
    }
    printf("tls (y/n) [n]? ");
    read_line((char*)rbuf, 4);
    tls = (rbuf[0] == 'y');             /* PETSCII 'y' from the keyboard */

    printf("dialing bridge...\n");
    r = ice_connect(ICE_DIAL);
    if (r != ICE_OK) {
        printf("no bridge (code $%02x)\n", r);
        return 1;
    }
    printf("bridge: ");
    for (i = 0; ice_banner[i]; ++i) {
        show(ice_banner[i]);
    }
    printf("\nopening %s...\n", input);
    r = ice_open(1, tls ? ICE_TLS : ICE_TCP, ice_p2a_str(input));
    if (r != ICE_OK) {
        printf("open failed (code $%02x) ", r);
        for (i = 0; ice_err_detail[i]; ++i) {
            show(ice_err_detail[i]);
        }
        cbm_k_bsout(KEY_RET);
        ice_disconnect();
        return 1;
    }
    printf("connected. f1 ascii/petscii, f7 hang up\n\n");

    for (;;) {
        k = cbm_k_getin();
        if (k == KEY_F7) {
            printf("\n[hanging up]\n");
            break;
        }
        if (k == KEY_F1) {
            ascii_mode ^= 1;
            printf("\n[%s mode]\n", ascii_mode ? "ascii" : "petscii");
        } else if (k) {
            key_out(k);
        }
        n = ice_read(1, rbuf, sizeof rbuf);
        if (n < 0) {
            printf("\n[connection closed]\n");
            break;
        }
        for (i = 0; i < (unsigned char)n; ++i) {
            if (telnet(rbuf[i])) {
                show(rbuf[i]);
            }
        }
        if (ice_poll() != ICE_OK) {
            printf("\n[link lost]\n");
            break;
        }
    }
    ice_close(1);
    ice_disconnect();
    printf("retx=%u dup=%u gaps=%u ovr=%u\n",
           ice_stats.retx, ice_stats.dup, ice_stats.gaps, rx_overrun);
    return 0;
}
