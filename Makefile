-include .env

CA65        ?= ca65
LD65        ?= ld65
X64SC       ?= x64sc
BRIDGE_PORT ?= 8080
BRIDGE_HOST ?= 127.0.0.1:$(BRIDGE_PORT)

ifneq ($(wildcard .venv/bin/python),)
    PYTHON := .venv/bin/python
else ifneq ($(wildcard .venv/Scripts/python.exe),)
    PYTHON := .venv/Scripts/python.exe
else
    PYTHON ?= python3
endif

BUILD    := build
DRV_OBJS := $(BUILD)/acia.o $(BUILD)/frame.o

.PHONY: all prg shard test bridge vice c64u clean

all: prg shard

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/bridge_host.inc: | $(BUILD)
	@printf '.byte "atdt %s", 0\n' "$(BRIDGE_HOST)" > $@

$(BUILD)/acia.o: c64/drv/acia.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/frame.o: c64/drv/frame.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/main.o: c64/standalone/main.s $(BUILD)/bridge_host.inc | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/shard_entry.o: c64/shard/shard_entry.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

prg: $(BUILD)/icebridge.prg
$(BUILD)/icebridge.prg: $(BUILD)/main.o $(DRV_OBJS) c64/standalone/standalone.cfg
	$(LD65) -C c64/standalone/standalone.cfg -o $@ $(BUILD)/main.o $(DRV_OBJS)

shard: $(BUILD)/icebridge.80
$(BUILD)/icebridge.80: $(BUILD)/shard_entry.o $(DRV_OBJS) c64/shard/shard.cfg
	$(LD65) -C c64/shard/shard.cfg -o $@ $(BUILD)/shard_entry.o $(DRV_OBJS)

test:
	$(PYTHON) -m unittest discover -s tests -v

bridge:
	$(PYTHON) bridge/ice_bridge.py

vice:
	@rm -f $(BUILD)/bridge_host.inc
	@$(MAKE) prg BRIDGE_HOST="127.0.0.1:$(BRIDGE_PORT)"
	$(X64SC) -acia1 -acia1base 56832 -acia1mode 1 -myaciadev 0 -rsdev1 127.0.0.1:$(BRIDGE_PORT) +rsdev1ip232 -autostart $(BUILD)/icebridge.prg

c64u:
	@set -e; \
	if [ -z "$(C64U_IP)" ]; then \
		echo "Error: C64U_IP is not set. Add C64U_IP=<ip> to .env or run: make c64u C64U_IP=<ip>" >&2; \
		exit 1; \
	fi; \
	LAN_IP=$$($(PYTHON) tools/c64u_deploy.py --c64u $(C64U_IP) --print-lan-ip); \
	echo "[ICE-BRIDGE] Building PRG for host $$LAN_IP:$(BRIDGE_PORT)"; \
	rm -f $(BUILD)/bridge_host.inc; \
	$(MAKE) prg BRIDGE_HOST="$$LAN_IP:$(BRIDGE_PORT)"; \
	$(PYTHON) tools/c64u_deploy.py --c64u $(C64U_IP) --configure-modem

clean:
	rm -rf $(BUILD)
