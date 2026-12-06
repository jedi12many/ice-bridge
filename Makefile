-include .env

CA65        ?= ca65
LD65        ?= ld65
CL65        ?= cl65
X64SC       ?= x64sc
BRIDGE_PORT ?= 8080
BRIDGE_ARGS ?=
BRIDGE_HOST ?= 127.0.0.1:$(BRIDGE_PORT)

# Fetch demo target (baked into icefetch.prg). In Git Bash, write FETCH_PATH
# without its leading '/' on the command line: MSYS rewrites "/x" into a
# Windows path before make sees it.
FETCH_HOST  ?= example.com
FETCH_PORT  ?= 443
FETCH_PATH  ?= /
FETCH_TLS   ?= 1

# Selftest / terminal endpoints, as seen from the bridge's machine
# (tools/testserver.py; bridge needs --allow-private --allow-ports '*').
TEST_ECHO   ?= 127.0.0.1:7777
TEST_REPORT ?= 127.0.0.1:7778
TERM_TARGET ?= 127.0.0.1:2323

ifneq ($(wildcard .venv/bin/python),)
    PYTHON := .venv/bin/python
else ifneq ($(wildcard .venv/Scripts/python.exe),)
    PYTHON := .venv/Scripts/python.exe
else
    PYTHON ?= python3
endif

BUILD    := build
OBJ      := $(BUILD)/obj
DRV_OBJS := $(BUILD)/acia.o $(BUILD)/frame.o
LIB_OBJS := $(BUILD)/print.o
ICE_OBJS := $(OBJ)/ice.o $(OBJ)/ice_glue.o $(OBJ)/acia.o $(OBJ)/frame.o
CFLAGS   := -t c64 -O -I c64/lib -I $(BUILD)

# Program picked by `make c64u` / `make vice`
DEPLOY             ?= prg
DEPLOY_PRG_prg      := $(BUILD)/icebridge.prg
DEPLOY_PRG_fetch    := $(BUILD)/icefetch.prg
DEPLOY_PRG_selftest := $(BUILD)/selftest.prg
DEPLOY_PRG_iceterm  := $(BUILD)/iceterm.prg

.PHONY: all prg shard fetch selftest iceterm test e2e bridge testserver \
        vice vice-fetch vice-selftest vice-iceterm \
        c64u c64u-fetch c64u-selftest c64u-iceterm clean FORCE

all: prg shard fetch selftest iceterm

$(BUILD) $(OBJ):
	mkdir -p $@

# Generated config: rewritten only when the content changes, so changing
# BRIDGE_HOST or a target rebuilds exactly what depends on it.
$(BUILD)/bridge_host.inc: FORCE | $(BUILD)
	@$(PYTHON) tools/genconfig.py dial $@ "atdt $(BRIDGE_HOST)"

$(BUILD)/ice_config.h: FORCE | $(BUILD)
	@$(PYTHON) tools/genconfig.py header $@ 		"ICE_DIAL=atdt $(BRIDGE_HOST)" 		"FETCH_HOST=$(FETCH_HOST)" "FETCH_PORT=$(FETCH_PORT)" 		"FETCH_PATH/=$(patsubst /%,%,$(FETCH_PATH))" "FETCH_TLS:=$(FETCH_TLS)" 		"TEST_ECHO=$(TEST_ECHO)" "TEST_REPORT=$(TEST_REPORT)" 		"TERM_TARGET=$(TERM_TARGET)"

# ---- asm programs (burst test, shard) ----------------------------------
$(BUILD)/%.o: c64/drv/%.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/print.o: c64/lib/print.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/main.o: c64/standalone/main.s $(BUILD)/bridge_host.inc | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/shard_entry.o: c64/shard/shard_entry.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

prg: $(BUILD)/icebridge.prg
$(BUILD)/icebridge.prg: $(BUILD)/main.o $(DRV_OBJS) $(LIB_OBJS) c64/standalone/standalone.cfg
	$(LD65) -C c64/standalone/standalone.cfg -o $@ $(BUILD)/main.o $(DRV_OBJS) $(LIB_OBJS)

shard: $(BUILD)/icebridge.80
$(BUILD)/icebridge.80: $(BUILD)/shard_entry.o $(DRV_OBJS) c64/shard/shard.cfg
	$(LD65) -C c64/shard/shard.cfg -o $@ $(BUILD)/shard_entry.o $(DRV_OBJS)

# ---- C programs on the ice library (cc65) --------------------------------
$(OBJ)/%.o: c64/lib/%.c c64/lib/ice.h c64/drv/ice_bridge.h | $(OBJ)
	$(CL65) $(CFLAGS) -c -o $@ $<

$(OBJ)/%.o: c64/lib/%.s | $(OBJ)
	$(CL65) -t c64 -c -o $@ $<

$(OBJ)/%.o: c64/drv/%.s | $(OBJ)
	$(CL65) -t c64 -c -o $@ $<

$(OBJ)/%.o: c64/apps/%.c c64/lib/ice.h c64/drv/ice_bridge.h $(BUILD)/ice_config.h | $(OBJ)
	$(CL65) $(CFLAGS) -c -o $@ $<

fetch: $(BUILD)/icefetch.prg
$(BUILD)/icefetch.prg: $(OBJ)/fetch.o $(ICE_OBJS)
	$(CL65) -t c64 -o $@ $^

selftest: $(BUILD)/selftest.prg
$(BUILD)/selftest.prg: $(OBJ)/selftest.o $(ICE_OBJS)
	$(CL65) -t c64 -o $@ $^

iceterm: $(BUILD)/iceterm.prg
$(BUILD)/iceterm.prg: $(OBJ)/iceterm.o $(ICE_OBJS)
	$(CL65) -t c64 -o $@ $^

# ---- host side ---------------------------------------------------------
test:
	$(PYTHON) -m unittest discover -s tests -v

# VICE end-to-end: bridge + test server + noisy modem + selftest PRG
e2e: FORCE
	$(PYTHON) tools/e2e.py $(E2E_ARGS)

bridge:
	$(PYTHON) bridge/ice_bridge.py --port $(BRIDGE_PORT) $(BRIDGE_ARGS)

testserver:
	$(PYTHON) tools/testserver.py

# ---- run ---------------------------------------------------------------
vice:
	@$(MAKE) $(DEPLOY) BRIDGE_HOST="127.0.0.1:$(BRIDGE_PORT)"
	$(X64SC) -acia1 -acia1base 56832 -acia1mode 1 -myaciadev 0 -rsdev1 127.0.0.1:$(BRIDGE_PORT) +rsdev1ip232 -autostart $(DEPLOY_PRG_$(DEPLOY))

vice-fetch vice-selftest vice-iceterm:
	@$(MAKE) vice DEPLOY=$(patsubst vice-%,%,$@)

c64u:
	@set -e; \
	if [ -z "$(C64U_IP)" ]; then \
		echo "Error: C64U_IP is not set. Add C64U_IP=<ip> to .env or run: make c64u C64U_IP=<ip>" >&2; \
		exit 1; \
	fi; \
	LAN_IP=$$($(PYTHON) tools/c64u_deploy.py --c64u $(C64U_IP) --print-lan-ip); \
	echo "[ICE-BRIDGE] Building $(DEPLOY) for host $$LAN_IP:$(BRIDGE_PORT)"; \
	$(MAKE) $(DEPLOY) BRIDGE_HOST="$$LAN_IP:$(BRIDGE_PORT)"; \
	$(PYTHON) tools/c64u_deploy.py --c64u $(C64U_IP) --configure-modem --prg $(DEPLOY_PRG_$(DEPLOY))

c64u-fetch c64u-selftest c64u-iceterm:
	@$(MAKE) c64u DEPLOY=$(patsubst c64u-%,%,$@)

clean:
	rm -rf $(BUILD)

FORCE:
