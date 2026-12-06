-include .env

CA65        ?= ca65
LD65        ?= ld65
X64SC       ?= x64sc
BRIDGE_PORT ?= 8080
BRIDGE_ARGS ?=
BRIDGE_HOST ?= 127.0.0.1:$(BRIDGE_PORT)

# m2 fetch demo target (baked into icefetch.prg)
FETCH_HOST  ?= example.com
FETCH_PORT  ?= 443
FETCH_PATH  ?= /
FETCH_TLS   ?= 1

ifneq ($(wildcard .venv/bin/python),)
    PYTHON := .venv/bin/python
else ifneq ($(wildcard .venv/Scripts/python.exe),)
    PYTHON := .venv/Scripts/python.exe
else
    PYTHON ?= python3
endif

BUILD    := build
DRV_OBJS := $(BUILD)/acia.o $(BUILD)/frame.o
LIB_OBJS := $(BUILD)/print.o

# Target picked by `make c64u` / `make vice` (prg = burst test, fetch = m2 demo)
DEPLOY        ?= prg
DEPLOY_PRG_prg   := $(BUILD)/icebridge.prg
DEPLOY_PRG_fetch := $(BUILD)/icefetch.prg

.PHONY: all prg shard fetch test bridge vice vice-fetch c64u c64u-fetch clean FORCE

all: prg shard fetch

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/bridge_host.inc: | $(BUILD)
	@printf '.byte "atdt %s", 0\n' "$(BRIDGE_HOST)" > $@

# Regenerated every run but only rewritten when FETCH_* change.
# The leading '/' is stripped (mkinc re-adds it): Git Bash/MSYS would otherwise
# rewrite "/..." into a Windows path like "C:/Program Files/Git/".
$(BUILD)/fetch_target.inc: FORCE | $(BUILD)
	@$(PYTHON) tools/mkinc.py --host "$(FETCH_HOST)" --port $(FETCH_PORT) \
		--path "$(patsubst /%,%,$(FETCH_PATH))" --tls $(FETCH_TLS) -o $@

$(BUILD)/acia.o: c64/drv/acia.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/frame.o: c64/drv/frame.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/print.o: c64/lib/print.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/main.o: c64/standalone/main.s $(BUILD)/bridge_host.inc | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/fetch.o: c64/demo/fetch.s $(BUILD)/bridge_host.inc $(BUILD)/fetch_target.inc | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/shard_entry.o: c64/shard/shard_entry.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

prg: $(BUILD)/icebridge.prg
$(BUILD)/icebridge.prg: $(BUILD)/main.o $(DRV_OBJS) $(LIB_OBJS) c64/standalone/standalone.cfg
	$(LD65) -C c64/standalone/standalone.cfg -o $@ $(BUILD)/main.o $(DRV_OBJS) $(LIB_OBJS)

fetch: $(BUILD)/icefetch.prg
$(BUILD)/icefetch.prg: $(BUILD)/fetch.o $(DRV_OBJS) $(LIB_OBJS) c64/standalone/standalone.cfg
	$(LD65) -C c64/standalone/standalone.cfg -o $@ $(BUILD)/fetch.o $(DRV_OBJS) $(LIB_OBJS)

shard: $(BUILD)/icebridge.80
$(BUILD)/icebridge.80: $(BUILD)/shard_entry.o $(DRV_OBJS) c64/shard/shard.cfg
	$(LD65) -C c64/shard/shard.cfg -o $@ $(BUILD)/shard_entry.o $(DRV_OBJS)

test:
	$(PYTHON) -m unittest discover -s tests -v

bridge:
	$(PYTHON) bridge/ice_bridge.py --port $(BRIDGE_PORT) $(BRIDGE_ARGS)

vice:
	@rm -f $(BUILD)/bridge_host.inc
	@$(MAKE) $(DEPLOY) BRIDGE_HOST="127.0.0.1:$(BRIDGE_PORT)"
	$(X64SC) -acia1 -acia1base 56832 -acia1mode 1 -myaciadev 0 -rsdev1 127.0.0.1:$(BRIDGE_PORT) +rsdev1ip232 -autostart $(DEPLOY_PRG_$(DEPLOY))

vice-fetch:
	@$(MAKE) vice DEPLOY=fetch

c64u:
	@set -e; \
	if [ -z "$(C64U_IP)" ]; then \
		echo "Error: C64U_IP is not set. Add C64U_IP=<ip> to .env or run: make c64u C64U_IP=<ip>" >&2; \
		exit 1; \
	fi; \
	LAN_IP=$$($(PYTHON) tools/c64u_deploy.py --c64u $(C64U_IP) --print-lan-ip); \
	echo "[ICE-BRIDGE] Building $(DEPLOY) for host $$LAN_IP:$(BRIDGE_PORT)"; \
	rm -f $(BUILD)/bridge_host.inc; \
	$(MAKE) $(DEPLOY) BRIDGE_HOST="$$LAN_IP:$(BRIDGE_PORT)"; \
	$(PYTHON) tools/c64u_deploy.py --c64u $(C64U_IP) --configure-modem --prg $(DEPLOY_PRG_$(DEPLOY))

c64u-fetch:
	@$(MAKE) c64u DEPLOY=fetch

clean:
	rm -rf $(BUILD)

FORCE:
