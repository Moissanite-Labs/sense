CXX := clang++
OUT_DIR ?= ../bin
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror -fobjc-arc
FRAMEWORKS := -framework Foundation -framework IOKit

.PHONY: all lib cli test test-offline clean

all: lib cli

lib: $(OUT_DIR)/libm1max_sense.dylib

cli: $(OUT_DIR)/m1max_sense_cli

$(OUT_DIR)/libm1max_sense.dylib: m1max_sense.mm m1max_sense.h
	@mkdir -p $(OUT_DIR)
	$(CXX) $(CXXFLAGS) -shared -fPIC $(FRAMEWORKS) m1max_sense.mm -o $@

$(OUT_DIR)/m1max_sense_cli: m1max_sense.mm m1max_sense.h
	@mkdir -p $(OUT_DIR)
	$(CXX) $(CXXFLAGS) -DM1MAX_SENSE_BUILD_CLI $(FRAMEWORKS) m1max_sense.mm -o $@

test-offline:
	python3 -I -B test_m1max_sense.py -v
	python3 -I -O -B test_m1max_sense.py -v
	python3 -I -B -W error test_m1max_sense.py -v

test: all test-offline
	$(OUT_DIR)/m1max_sense_cli delta --duration-ms 150 --tokens 8
	$(OUT_DIR)/m1max_sense_cli seqlock --key-a Tp00 --key-b Tp01 --samples 10
	$(OUT_DIR)/m1max_sense_cli hid VP0b

clean:
	rm -f $(OUT_DIR)/libm1max_sense.dylib $(OUT_DIR)/m1max_sense_cli
