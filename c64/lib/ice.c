/* ice.c - reliable stream client library for ice-bridge (protocol v2, cc65)
 *
 * See ice.h for the API and docs/protocol.md for the wire protocol. In short:
 *  - host->C64: every DATA/FIN frame carries a sequence number. We deliver in
 *    order into a 256-byte ring per channel, ACK each frame with the next
 *    expected seq and a window sized to the free ring space (and to the shared
 *    NMI ring budget), and drop duplicates/out-of-order frames (GAP flag).
 *  - C64->host: stop-and-wait. ice_write() sends one frame, keeps servicing
 *    the link, and resends from the caller's buffer until it is ACKed.
 *  - supervision: keepalive PING, link-dead timeout, NO CARRIER detection.
 *
 * Note: cc65 translates character literals to PETSCII, so byte values that
 * must be ASCII are written as numbers.
 */
#include <string.h>
#include "ice.h"

#define JIFFY_LO   (*(volatile unsigned char*)0xA2)
#define JIFFY_MID  (*(volatile unsigned char*)0xA1)
#define STOP_KEY   (*(volatile unsigned char*)0x91)   /* $7F while RUN/STOP is down */
#define ACIA_CMD   (*(volatile unsigned char*)0xDE02)

#define T_SEC        60u
#define HELLO_TRIES  20u
#define OPEN_TOTAL   (20u * T_SEC)
#define OPEN_RETRY   (5u * T_SEC)
#define TX_RTO       T_SEC
#define TX_TRIES     8u
#define CLOSE_TRIES  3u
#define KEEPALIVE    (5u * T_SEC)
#define LINK_DEAD    (15u * T_SEC)
#define REACK        (2u * T_SEC)
#define WIRE_BUDGET  210u     /* bytes in flight across all channels (NMI ring) */
#define FRAME_OVH    6u       /* sync, chan, cmd, len, seq, crc */
#define MAX_WIN      16u
#define ACK_GAP      0x01
#define PROTO_VER    2u
#define NO_RESULT    0xFFu

/* asm driver (ice_glue.s) */
extern unsigned char tx_chan, tx_cmd, tx_len, tx_buf[];
extern unsigned char rx_chan, rx_cmd, rx_len, rx_buf[];
extern unsigned char link_lost;
void ice_hw_init(void);
void ice_hw_shutdown(void);
void __fastcall__ ice_hw_dial(const char* s);
void __fastcall__ ice_hw_putc(unsigned char c);
void ice_hw_send(void);
unsigned char ice_hw_next(void);

struct chan {
    unsigned char state;
    unsigned char rx_next;      /* next seq expected from the host */
    unsigned char gap;          /* GAP already reported for this gap */
    unsigned char head, tail;   /* ring indices; used = head - tail */
    unsigned char adv;          /* window last advertised */
    unsigned char tx_seq;       /* seq of our next DATA frame */
    unsigned char tx_acked;     /* host's last ACK `next` */
    unsigned char tx_dead;      /* host says the channel is not open */
    unsigned char open_result;
    unsigned char open_retries;
    unsigned char close_done;
};

static struct chan chans[ICE_MAX_CHAN];
static unsigned char rings[ICE_MAX_CHAN][256];

struct ice_stats ice_stats;
char ice_banner[41];
char ice_err_detail[41];

static unsigned char link_up;
static unsigned char seen_crc;
void (*ice_crc_hook)(void);
static unsigned char hello_ok, hello_err;
static unsigned int last_rx, last_reack, ping_at;

/* ---- helpers -------------------------------------------------------- */

unsigned int ice_now(void)
{
    unsigned char lo, mid;
    do {
        lo = JIFFY_LO;
        mid = JIFFY_MID;
    } while (lo != JIFFY_LO);
    return ((unsigned int)mid << 8) | lo;
}

static struct chan* get(unsigned char chan)
{
    return (chan >= 1 && chan <= ICE_MAX_CHAN) ? &chans[chan - 1] : 0;
}

static unsigned char aborted(void)
{
    return STOP_KEY == 0x7F;
}

static void send0(unsigned char chan, unsigned char cmd)
{
    tx_chan = chan;
    tx_cmd = cmd;
    tx_len = 0;
    ice_hw_send();
}

static unsigned char calc_window(struct chan* c)
{
    unsigned char i, n, w, b;
    if (c->state != ICE_ST_OPEN) {
        return 0;
    }
    n = 0;
    for (i = 0; i < ICE_MAX_CHAN; ++i) {
        if (chans[i].state == ICE_ST_OPEN) {
            ++n;
        }
    }
    w = (unsigned char)(255 - (unsigned char)(c->head - c->tail)) / ICE_CHUNK;
    b = (unsigned char)(WIRE_BUDGET / (n * (ICE_CHUNK + FRAME_OVH)));
    if (w > b) w = b;
    if (w > MAX_WIN) w = MAX_WIN;
    return w;
}

static void send_ack(unsigned char chan, struct chan* c, unsigned char flags)
{
    unsigned char w = calc_window(c);
    tx_chan = chan;
    tx_cmd = ICE_CMD_ACK;
    tx_len = 3;
    tx_buf[0] = c->rx_next;
    tx_buf[1] = w;
    tx_buf[2] = flags;
    ice_hw_send();
    c->adv = w;
}

static void link_down(void)
{
    unsigned char i;
    link_up = 0;
    for (i = 0; i < ICE_MAX_CHAN; ++i) {
        if (chans[i].state != ICE_ST_CLOSED) {
            chans[i].state = ICE_ST_EOF;    /* let readers drain, then -1 */
            chans[i].tx_dead = 1;
        }
    }
}

static void copy_text(char* dst, const unsigned char* src, unsigned char n)
{
    if (n > 40) n = 40;
    memcpy(dst, src, n);
    dst[n] = 0;
}

/* ---- incoming frames ------------------------------------------------ */

/* Sequence check shared by DATA and FIN. Returns 1 if `seq` is the next
 * in-order frame (caller delivers it), else ACKs a duplicate / reports a gap. */
static unsigned char in_order(unsigned char chan, struct chan* c, unsigned char seq)
{
    unsigned char d = seq - c->rx_next;
    if (d == 0) {
        return 1;
    }
    if (d >= 128) {
        ++ice_stats.dup;
        send_ack(chan, c, 0);
    } else {
        ++ice_stats.gaps;
        send_ack(chan, c, c->gap ? 0 : ACK_GAP);
        c->gap = 1;
    }
    return 0;
}

static void on_data(unsigned char chan, struct chan* c)
{
    unsigned char len, i, h;
    unsigned char* r;
    if (!c || c->state != ICE_ST_OPEN || rx_len == 0) {
        return;                         /* closed/closing: drop silently */
    }
    if (!in_order(chan, c, rx_buf[0])) {
        return;
    }
    len = rx_len - 1;
    if ((unsigned char)(255 - (unsigned char)(c->head - c->tail)) < len) {
        send_ack(chan, c, 0);           /* no room (host ignored window) */
        return;
    }
    r = rings[chan - 1];
    h = c->head;
    i = (unsigned char)(0 - h);         /* room before the ring wraps (0 = 256) */
    if (i && i < len) {
        memcpy(r + h, rx_buf + 1, i);
        memcpy(r, rx_buf + 1 + i, len - i);
    } else {
        memcpy(r + h, rx_buf + 1, len);
    }
    c->head = h + len;
    ++c->rx_next;
    c->gap = 0;
    send_ack(chan, c, 0);
}

static void on_close(unsigned char chan, struct chan* c)
{
    if (rx_len >= 2) {                  /* FIN [reason][seq] */
        if (c && c->state == ICE_ST_OPEN) {
            if (in_order(chan, c, rx_buf[1])) {
                ++c->rx_next;
                c->gap = 0;
                c->state = ICE_ST_EOF;
                send_ack(chan, c, 0);
            }
        } else if (chan >= 1 && chan < ICE_NUM_CHANNELS) {
            tx_chan = chan;             /* duplicate FIN: re-ACK it */
            tx_cmd = ICE_CMD_ACK;
            tx_len = 3;
            tx_buf[0] = rx_buf[1] + 1;
            tx_buf[1] = 0;
            tx_buf[2] = 0;
            ice_hw_send();
        }
    } else if (c && c->state == ICE_ST_CLOSING) {
        c->close_done = 1;              /* CLOSE [$00]: our close acknowledged */
    }
}

static void on_error(struct chan* c)
{
    unsigned char orig = rx_buf[0], code = rx_buf[1];
    if (rx_len < 2) {
        return;
    }
    copy_text(ice_err_detail, rx_buf + 2, rx_len - 2);
    if (orig == ICE_CMD_HELLO) {
        hello_err = code;
        return;
    }
    if (!c) {
        return;
    }
    if (orig == ICE_CMD_OPEN && c->state == ICE_ST_OPENING) {
        /* After a retry, BUSY means our first OPEN got through: keep waiting. */
        if (!(code == ICE_ERR_CHAN_BUSY && c->open_retries)) {
            c->open_result = code;
        }
    } else if (orig == ICE_CMD_CLOSE && c->state == ICE_ST_CLOSING) {
        c->close_done = 1;              /* NOT_OPEN: already closed */
    } else if (orig == ICE_CMD_DATA && code == ICE_ERR_NOT_OPEN) {
        c->tx_dead = 1;
        if (c->state == ICE_ST_OPEN) {
            c->state = ICE_ST_EOF;
        }
    }
}

static void dispatch(void)
{
    unsigned char chan = rx_chan;
    struct chan* c = get(chan);
    switch (rx_cmd) {
    case ICE_CMD_DATA:
        on_data(chan, c);
        break;
    case ICE_CMD_ACK:
        if (c && rx_len >= 1) {
            c->tx_acked = rx_buf[0];
        }
        break;
    case ICE_CMD_CLOSE:
        on_close(chan, c);
        break;
    case ICE_CMD_OPEN:                  /* reply is exactly [$00]; ours is longer */
        if (c && c->state == ICE_ST_OPENING && rx_len == 1 && rx_buf[0] == 0) {
            c->open_result = ICE_OK;
        }
        break;
    case ICE_CMD_HELLO:                 /* reply is >= 2 bytes; our echo is 1 */
        if (rx_len >= 2 && !hello_ok) {
            hello_ok = 1;
            copy_text(ice_banner, rx_buf + 2, rx_len - 2);
        }
        break;
    case ICE_CMD_ERROR:
        on_error(c);
        break;
    }
}

/* Process every complete frame waiting in the NMI ring. */
static void service(void)
{
    unsigned char got;
    do {
        got = ice_hw_next();
        if (rx_crcerr != seen_crc) {
            seen_crc = rx_crcerr;
            if (ice_crc_hook) {
                ice_crc_hook();
            }
        }
        if (got) {
            last_rx = ice_now();
            dispatch();
        }
    } while (got);
}

/* service() plus link supervision. */
static unsigned char pump(void)
{
    unsigned int t;
    unsigned char i;
    service();
    if (!link_up) {
        return ICE_ERR_LINK;
    }
    if (link_lost) {
        link_down();
        return ICE_ERR_LINK;
    }
    t = ice_now();
    if (t - last_rx >= LINK_DEAD) {
        link_down();
        return ICE_ERR_LINK;
    }
    if (t - last_rx >= KEEPALIVE && t - ping_at >= KEEPALIVE) {
        ping_at = t;
        ++ice_stats.pings;
        send0(0, ICE_CMD_PING);
    }
    if (t - last_rx >= REACK && t - last_reack >= REACK) {
        last_reack = t;                 /* repeat ACKs: covers a lost window update */
        for (i = 0; i < ICE_MAX_CHAN; ++i) {
            if (chans[i].state == ICE_ST_OPEN) {
                send_ack(i + 1, &chans[i], 0);
            }
        }
    }
    return ICE_OK;
}

/* ---- link ------------------------------------------------------------ */

unsigned char __fastcall__ ice_connect(const char* dial)
{
    unsigned char tries;
    unsigned int t0;

    memset(chans, 0, sizeof chans);
    memset(&ice_stats, 0, sizeof ice_stats);
    link_up = hello_ok = hello_err = 0;
    ice_banner[0] = ice_err_detail[0] = 0;

    ice_hw_init();
    seen_crc = 0;
    ice_hw_dial(dial);

    for (tries = 0; tries < HELLO_TRIES; ++tries) {
        tx_chan = 0;
        tx_cmd = ICE_CMD_HELLO;
        tx_len = 1;
        tx_buf[0] = PROTO_VER;
        ice_hw_send();
        t0 = ice_now();
        while (ice_now() - t0 < T_SEC) {
            service();
            if (hello_ok) {
                link_up = 1;
                link_lost = 0;          /* ignore chatter from before the link */
                last_rx = last_reack = ping_at = ice_now();
                return ICE_OK;
            }
            if (hello_err) {
                return hello_err;
            }
            if (aborted()) {
                return ICE_ERR_ABORT;
            }
        }
    }
    return ICE_ERR_TIMEOUT;
}

static void delay(unsigned int ticks)
{
    unsigned int t0 = ice_now();
    while (ice_now() - t0 < ticks)
        ;
}

void ice_disconnect(void)
{
    unsigned char i;
    if (link_up) {
        for (i = 0; i < ICE_MAX_CHAN; ++i) {
            if (chans[i].state != ICE_ST_CLOSED && !chans[i].tx_dead) {
                send0(i + 1, ICE_CMD_CLOSE);
            }
        }
    }
    link_up = 0;
    memset(chans, 0, sizeof chans);

    /* Hayes escape + hang-up: silence, "+++", silence, "ATH" (ASCII). */
    delay(70);
    ice_hw_putc(0x2B);
    ice_hw_putc(0x2B);
    ice_hw_putc(0x2B);
    delay(70);
    ice_hw_putc(0x41);
    ice_hw_putc(0x54);
    ice_hw_putc(0x48);
    ice_hw_putc(0x0D);
    delay(20);
    ACIA_CMD = 0x0A;                    /* DTR off as well (RX IRQ off) */
    delay(30);
    ice_hw_shutdown();
}

unsigned char ice_poll(void)
{
    return pump();
}

/* ---- streams --------------------------------------------------------- */

static void send_open(unsigned char chan, unsigned char type,
                      const char* hp, unsigned char n)
{
    tx_chan = chan;
    tx_cmd = ICE_CMD_OPEN;
    tx_buf[0] = type;
    tx_buf[1] = ICE_CHUNK;
    memcpy(tx_buf + 2, hp, n);
    tx_len = n + 2;
    ice_hw_send();
}

unsigned char __fastcall__ ice_open(unsigned char chan, unsigned char type,
                                    const char* hostport_ascii)
{
    struct chan* c = get(chan);
    unsigned int t0, tlast, t;
    unsigned char n, r;

    if (!c || c->state != ICE_ST_CLOSED) {
        return ICE_ERR_STATE;
    }
    if (!link_up) {
        return ICE_ERR_LINK;
    }
    n = (unsigned char)strlen(hostport_ascii);
    if (n < 3 || n > 236) {
        return ICE_ERR_STATE;
    }
    memset(c, 0, sizeof *c);
    c->state = ICE_ST_OPENING;
    c->open_result = NO_RESULT;
    ice_err_detail[0] = 0;

    send_open(chan, type, hostport_ascii, n);
    t0 = tlast = ice_now();
    for (;;) {
        if (pump() != ICE_OK) {
            c->state = ICE_ST_CLOSED;
            return ICE_ERR_LINK;
        }
        if (c->open_result != NO_RESULT) {
            break;
        }
        if (aborted()) {
            r = ICE_ERR_ABORT;
            goto fail;
        }
        t = ice_now();
        if (t - t0 >= OPEN_TOTAL) {
            r = ICE_ERR_TIMEOUT;
            goto fail;
        }
        if (t - tlast >= OPEN_RETRY) {   /* request or reply may have been lost */
            tlast = t;
            ++c->open_retries;
            send_open(chan, type, hostport_ascii, n);
        }
    }
    if (c->open_result != ICE_OK) {
        c->state = ICE_ST_CLOSED;
        return c->open_result;
    }
    c->state = ICE_ST_OPEN;
    send_ack(chan, c, 0);               /* opens the host->C64 window */
    return ICE_OK;

fail:
    send0(chan, ICE_CMD_CLOSE);         /* in case the host did open it */
    c->state = ICE_ST_CLOSED;
    return r;
}

unsigned char __fastcall__ ice_write(unsigned char chan, const void* buf, unsigned int len)
{
    struct chan* c = get(chan);
    const unsigned char* p = (const unsigned char*)buf;
    unsigned char n, seq, tries;
    unsigned int t0;

    if (!c || c->state == ICE_ST_CLOSED || c->state == ICE_ST_OPENING) {
        return ICE_ERR_STATE;
    }
    while (len) {
        if (!link_up) {
            return ICE_ERR_LINK;
        }
        if (c->tx_dead) {
            return ICE_ERR_CLOSED;
        }
        n = len > ICE_TX_MAX ? ICE_TX_MAX : (unsigned char)len;
        seq = c->tx_seq;
        for (tries = 0;; ++tries) {
            if (tries >= TX_TRIES) {
                link_down();
                return ICE_ERR_LINK;
            }
            if (tries) {
                ++ice_stats.retx;
            }
            tx_chan = chan;
            tx_cmd = ICE_CMD_DATA;
            tx_len = n + 1;
            tx_buf[0] = seq;
            memcpy(tx_buf + 1, p, n);
            ice_hw_send();
            t0 = ice_now();
            while (ice_now() - t0 < TX_RTO) {
                if (pump() != ICE_OK) {
                    return ICE_ERR_LINK;
                }
                if (c->tx_acked == (unsigned char)(seq + 1)) {
                    goto acked;
                }
                if (c->tx_dead) {
                    return ICE_ERR_CLOSED;
                }
                if (aborted()) {
                    return ICE_ERR_ABORT;
                }
            }
        }
acked:
        c->tx_seq = seq + 1;
        p += n;
        len -= n;
    }
    return ICE_OK;
}

int __fastcall__ ice_read(unsigned char chan, void* buf, unsigned char max)
{
    struct chan* c = get(chan);
    unsigned char avail, n, i, t;
    unsigned char* d = (unsigned char*)buf;
    unsigned char* r;

    if (!c) {
        return -1;
    }
    avail = c->head - c->tail;
    if (avail == 0) {
        if (c->state == ICE_ST_EOF) {
            c->state = ICE_ST_CLOSED;   /* drained: the stream is finished */
        }
        return (c->state == ICE_ST_OPEN || c->state == ICE_ST_OPENING) ? 0 : -1;
    }
    n = avail < max ? avail : max;
    r = rings[chan - 1];
    t = c->tail;
    i = (unsigned char)(0 - t);         /* bytes before the ring wraps (0 = 256) */
    if (i && i < n) {
        memcpy(d, r + t, i);
        memcpy(d + i, r, n - i);
    } else {
        memcpy(d, r + t, n);
    }
    c->tail = t + n;
    if (c->state == ICE_ST_OPEN && calc_window(c) > c->adv) {
        send_ack(chan, c, 0);           /* window grew: tell the host */
    }
    return n;
}

unsigned char __fastcall__ ice_close(unsigned char chan)
{
    struct chan* c = get(chan);
    unsigned char tries;
    unsigned int t0;

    if (!c) {
        return ICE_ERR_STATE;
    }
    if (c->state == ICE_ST_CLOSED) {
        return ICE_OK;
    }
    if (link_up && !c->tx_dead && c->state != ICE_ST_EOF) {
        c->state = ICE_ST_CLOSING;
        c->close_done = 0;
        for (tries = 0; tries < CLOSE_TRIES && !c->close_done; ++tries) {
            send0(chan, ICE_CMD_CLOSE);
            t0 = ice_now();
            while (ice_now() - t0 < T_SEC && !c->close_done) {
                if (pump() != ICE_OK) {
                    break;
                }
            }
        }
    }
    memset(c, 0, sizeof *c);            /* ICE_ST_CLOSED */
    return ICE_OK;
}

unsigned char __fastcall__ ice_avail(unsigned char chan)
{
    struct chan* c = get(chan);
    return c ? (unsigned char)(c->head - c->tail) : 0;
}

unsigned char __fastcall__ ice_status(unsigned char chan)
{
    struct chan* c = get(chan);
    return c ? c->state : ICE_ST_CLOSED;
}

/* ---- character sets ------------------------------------------------- */

unsigned char __fastcall__ ice_a2p(unsigned char c)
{
    if (c == 0x0A) return 0x0D;         /* LF -> RETURN */
    if (c == 0x09) return 0x20;         /* TAB -> space */
    if (c < 0x20 || c >= 0x7F) return 0;
    if (c >= 0x61 && c <= 0x7A) return c - 0x20;    /* a-z */
    if (c >= 0x41 && c <= 0x5A) return c + 0x80;    /* A-Z */
    if (c == 0x5F) return 0xA4;         /* _ -> underscore-like block */
    return c;
}

unsigned char __fastcall__ ice_p2a(unsigned char c)
{
    if (c >= 0x41 && c <= 0x5A) return c + 0x20;    /* unshifted -> a-z */
    if (c >= 0xC1 && c <= 0xDA) return c - 0x80;    /* shifted -> A-Z */
    if (c >= 0x61 && c <= 0x7A) return c - 0x20;
    if (c == 0xA4) return 0x5F;
    if (c == 0x14) return 0x08;         /* DEL -> backspace */
    return c;
}

char* __fastcall__ ice_p2a_str(char* s)
{
    unsigned char* p = (unsigned char*)s;
    while (*p) {
        *p = ice_p2a(*p);
        ++p;
    }
    return s;
}
