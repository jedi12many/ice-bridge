/* fetch.c - fetch a URL over an ice-bridge stream and print it (cc65)
 *
 * The m2 version of this demo (c64/demo/fetch.s) was ~400 lines of assembly
 * that managed frames, credits and timeouts by hand. On the m3 library it is
 * this file. Target: FETCH_HOST / FETCH_PORT / FETCH_PATH / FETCH_TLS (make).
 */
#include <stdio.h>
#include <string.h>
#include <cbm.h>
#include "ice.h"
#include "ice_config.h"

#define STOP_KEY (*(volatile unsigned char*)0x91)

static char req[200];
static unsigned char buf[64];

/* Append a PETSCII literal to req as ASCII, optionally followed by CR LF. */
static void add(const char* s, unsigned char crlf)
{
    unsigned char n = strlen(req);
    strcpy(req + n, s);
    ice_p2a_str(req + n);
    if (crlf) {
        n = strlen(req);
        req[n] = 0x0D;
        req[n + 1] = 0x0A;
        req[n + 2] = 0;
    }
}

static void show_ascii(const char* s)
{
    unsigned char c;
    while (*s) {
        c = ice_a2p((unsigned char)*s++);
        if (c) cbm_k_bsout(c);
    }
}

int main(void)
{
    unsigned char r, i;
    unsigned int total = 0;
    int n;

    cbm_k_bsout(0x0E);
    printf("%cice-bridge fetch (m3)\ndialing...\n", 0x93);
    r = ice_connect(ICE_DIAL);
    if (r != ICE_OK) {
        printf("no bridge (code $%02x)\n", r);
        return 1;
    }

    req[0] = 0;
    add(FETCH_HOST ":" FETCH_PORT, 0);
    printf("open %s:%s\n", FETCH_HOST, FETCH_PORT);
    r = ice_open(1, FETCH_TLS ? ICE_TLS : ICE_TCP, req);
    if (r != ICE_OK) {
        printf("bridge error $%02x ", r);
        show_ascii(ice_err_detail);
        cbm_k_bsout(0x0D);
        ice_disconnect();
        return 1;
    }

    req[0] = 0;
    add("GET " FETCH_PATH " HTTP/1.0", 1);
    add("Host: " FETCH_HOST, 1);
    add("User-Agent: ice-bridge-c64/0.3", 1);
    add("Connection: close", 1);
    add("", 1);
    printf("connected, sending GET\n\n");
    r = ice_write(1, req, strlen(req));

    while (r == ICE_OK) {
        n = ice_read(1, buf, sizeof buf);
        if (n < 0) {
            break;                      /* remote closed and everything read */
        }
        for (i = 0; i < (unsigned char)n; ++i) {
            r = ice_a2p(buf[i]);
            if (r) cbm_k_bsout(r);
        }
        total += n;
        r = ice_poll();
        if (STOP_KEY == 0x7F) {
            printf("\n[stop]");
            break;
        }
    }
    printf("\n-- closed. bytes=%u retx=%u dup=%u gaps=%u ovr=%u\n",
           total, ice_stats.retx, ice_stats.dup, ice_stats.gaps, rx_overrun);
    ice_close(1);
    ice_disconnect();
    return 0;
}
