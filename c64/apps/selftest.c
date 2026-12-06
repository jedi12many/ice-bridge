/* selftest.c - end-to-end reliability test for the ice library (cc65)
 *
 * Opens a TCP stream to the echo endpoint of tools/testserver.py through the
 * bridge, writes SELFTEST_BYTES of a known pattern while reading the echo
 * back, and checks every returned byte. testserver.py checks the outbound
 * direction independently. The C64's verdict and statistics are then sent as
 * one line to the report endpoint (a second channel), so a harness can read
 * them without looking at the screen.
 *
 * Meant to be run through tools/fake_modem.py --noise/--drop (see
 * tools/e2e.py), but it works over any link.
 */
#include <stdio.h>
#include <string.h>
#include <cbm.h>
#include "ice.h"
#include "ice_config.h"         /* ICE_DIAL, TEST_ECHO, TEST_REPORT (generated) */

#ifndef SELFTEST_BYTES
#define SELFTEST_BYTES 4096u
#endif
#ifndef BLOCK
#define BLOCK 100u
#endif

static unsigned char wbuf[BLOCK];  /* BLOCK <= 255 */
static unsigned char rbuf[128];
static char line[160];
static char target[48];

/* Raw bytes around the first frame that failed its CRC (see ice_crc_hook). */
static unsigned char snap[256];
static unsigned char snap_head, snap_tail, snapped;

static void on_bad_crc(void)
{
    if (!snapped) {
        snap_tail = rx_tail;
        snap_head = rx_head;
        memcpy(snap, rx_ring, 256);
        snapped = 1;
    }
}

/* Send the snapshot, oldest byte first, as hex lines on the report channel.
 * "parsed" is how many of the 256 bytes the frame parser had consumed. */
static void send_snapshot(void)
{
    unsigned char k, j, n;
    n = sprintf(line, "snap parsed=%u", (unsigned char)(snap_tail - snap_head));
    ice_p2a_str(line);
    line[n++] = 0x0A;
    ice_write(2, line, n);
    for (k = 0; k < 8; ++k) {
        n = 0;
        for (j = 0; j < 32; ++j) {
            n += sprintf(line + n, "%02x", snap[(unsigned char)(snap_head + k * 32 + j)]);
        }
        line[n++] = 0x0A;
        line[n] = 0;
        ice_p2a_str(line);
        ice_write(2, line, n);
    }
}

/* Byte i of the stream is lo(i) ^ hi(i) ^ $5A. Callers pass the low byte and
 * a precomputed hi(i) ^ $5A, which stays fixed within a 256-byte page. */
#define PAT(lo, key) ((unsigned char)((lo) ^ (key)))
#define KEY(i) ((unsigned char)(((i) >> 8) ^ 0x5A))

static unsigned char open_ascii(unsigned char chan, const char* petscii_target)
{
    strcpy(target, petscii_target);
    return ice_open(chan, ICE_TCP, ice_p2a_str(target));
}

static void fail(const char* what, unsigned char code)
{
    printf("\nfail: %s (code $%02x) %s\n", what, code, ice_err_detail);
}

int main(void)
{
    unsigned int sent = 0, recvd = 0, i, t0, ticks, bps, mismatch = 0;
    unsigned int bad_at = 0;
    unsigned char r, n, k, lo, key;
    int got;

    cbm_k_bsout(0x0E);                  /* lowercase/uppercase charset */
    printf("%cice-bridge selftest (m3)\ndialing...\n", 0x93);
    ice_crc_hook = on_bad_crc;
    r = ice_connect(ICE_DIAL);
    if (r != ICE_OK) {
        fail("connect", r);
        return 1;
    }
    printf("link up\n");

    r = open_ascii(1, TEST_ECHO);
    if (r != ICE_OK) {
        fail("open echo", r);
        ice_disconnect();
        return 1;
    }
    printf("echo open, %u bytes each way\n", SELFTEST_BYTES);

    t0 = ice_now();
    while (recvd < SELFTEST_BYTES) {
        if (sent < SELFTEST_BYTES) {
            n = (unsigned char)(SELFTEST_BYTES - sent < BLOCK ? SELFTEST_BYTES - sent : BLOCK);
            lo = (unsigned char)sent;
            key = KEY(sent);
            for (k = 0; k < n; ++k, ++lo) {
                if (lo == 0 && k) {
                    key = KEY(sent + k);
                }
                wbuf[k] = PAT(lo, key);
            }
            r = ice_write(1, wbuf, n);
            if (r != ICE_OK) {
                fail("write", r);
                goto out;
            }
            sent += n;
            if ((sent & 1023) < BLOCK) {
                cbm_k_bsout(0x2E);      /* '.' per KB */
            }
        }
        got = ice_read(1, rbuf, sizeof rbuf);
        if (got < 0) {
            fail("stream closed early", ice_status(1));
            goto out;
        }
        lo = (unsigned char)recvd;
        key = KEY(recvd);
        for (k = 0; k < (unsigned char)got; ++k, ++lo) {
            if (lo == 0 && k) {
                key = KEY(recvd + k);
            }
            if (rbuf[k] != PAT(lo, key) && !mismatch++) {
                bad_at = recvd + k;
            }
        }
        recvd += (unsigned char)got;
        r = ice_poll();
        if (r != ICE_OK) {
            fail("link", r);
            goto out;
        }
    }
    ticks = ice_now() - t0;
    bps = (unsigned int)(((unsigned long)SELFTEST_BYTES * 2u * 60u) / (ticks ? ticks : 1));

    printf("\n%s: %u b each way in %u.%02u s (%u b/s)\n",
           mismatch ? "FAIL" : "PASS", recvd, ticks / 60, (ticks % 60) * 100 / 60, bps);
    if (mismatch) {
        printf("%u bad bytes, first at %u\n", mismatch, bad_at);
    }
    printf("retx=%u dup=%u gaps=%u pings=%u\novr=%u hwerr=%u crc=%u peak=%u rts=%u\n",
           ice_stats.retx, ice_stats.dup, ice_stats.gaps, ice_stats.pings,
           rx_overrun, rx_hwerr, rx_crcerr, rx_peak, rts_pauses);
    ice_close(1);

    /* Report the verdict on a second channel (ASCII line for the harness). */
    sprintf(line, "selftest %s bytes=%u jiffies=%u bps=%u bad=%u retx=%u dup=%u gaps=%u pings=%u ovr=%u hwerr=%u crc=%u peak=%u rts=%u",
            mismatch ? "FAIL" : "PASS", recvd, ticks, bps, mismatch,
            ice_stats.retx, ice_stats.dup, ice_stats.gaps, ice_stats.pings,
            rx_overrun, rx_hwerr, rx_crcerr, rx_peak, rts_pauses);
    ice_p2a_str(line);
    i = strlen(line);
    line[i++] = 0x0A;
    if (open_ascii(2, TEST_REPORT) == ICE_OK) {
        ice_write(2, line, i);
        if (snapped) {
            send_snapshot();
        }
        ice_close(2);
    }

out:
    ice_disconnect();
    return mismatch ? 1 : 0;
}
