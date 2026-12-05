CA65   ?= ca65
LD65   ?= ld65
PYTHON ?= python3
BUILD  := build

DRV_OBJS := $(BUILD)/acia.o $(BUILD)/frame.o

.PHONY: all prg shard test bridge clean

all: prg shard

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/acia.o: c64/drv/acia.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/frame.o: c64/drv/frame.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/main.o: c64/standalone/main.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

$(BUILD)/shard_entry.o: c64/shard/shard_entry.s | $(BUILD)
	$(CA65) -t c64 -o $@ $<

prg: $(BUILD)/icebridge.prg
$(BUILD)/icebridge.prg: $(DRV_OBJS) $(BUILD)/main.o c64/standalone/standalone.cfg
	$(LD65) -C c64/standalone/standalone.cfg -o $@ $(DRV_OBJS) $(BUILD)/main.o

shard: $(BUILD)/icebridge.80
$(BUILD)/icebridge.80: $(DRV_OBJS) $(BUILD)/shard_entry.o c64/shard/shard.cfg
	$(LD65) -C c64/shard/shard.cfg -o $@ $(BUILD)/shard_entry.o $(DRV_OBJS)

test:
	$(PYTHON) -m unittest discover -s tests -v

bridge:
	$(PYTHON) bridge/ice_bridge.py

clean:
	rm -rf $(BUILD)
