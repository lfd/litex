include variables.mak
UNAME_S := $(shell uname -s)
UNAME_M := $(shell uname -m)

ifeq ($(UNAME_S),Darwin)
	ifeq ($(UNAME_M),x86_64)
		HOMEBREW_PREFIX ?= /usr/local
	else
		HOMEBREW_PREFIX ?= /opt/homebrew
	endif
	HOMEBREW_ZLIB_LIB := $(HOMEBREW_PREFIX)/opt/zlib/lib
	CFLAGS += -I$(HOMEBREW_PREFIX)/include
	LDFLAGS += -L$(HOMEBREW_PREFIX)/lib -Wl,-rpath,$(HOMEBREW_PREFIX)/lib
	ifneq ($(wildcard $(HOMEBREW_ZLIB_LIB)/libz.*),)
		LDFLAGS += -L$(HOMEBREW_ZLIB_LIB) -Wl,-rpath,$(HOMEBREW_ZLIB_LIB)
	endif
	LDFLAGS += -lpthread -ljson-c -lz -lm -lstdc++ -ldl -levent $(if $(VIDEO), -lSDL2)
else
	CC ?= gcc
	CFLAGS += -ggdb
	LDFLAGS += -lpthread -Wl,--no-as-needed -ljson-c -lz -lm -lstdc++ -Wl,--no-as-needed -ldl -levent $(if $(VIDEO), -lSDL2)
endif

CFLAGS += -Wall -$(OPT_LEVEL) $(if $(COVERAGE), -DVM_COVERAGE) $(if $(TRACE_FST), -DTRACE_FST) $(if $(SAVABLE), -DSAVABLE)

USER_CPP_SRCS ?=
USER_CPP_INC_DIRS ?=

SRC_DIR ?= .
INC_DIR ?= .
MOD_DIR = $(SRC_DIR)/modules
export OBJ_DIR = $(abspath obj_dir)

all: modules

.PHONY: modules
modules:
	mkdir -p modules
	$(MAKE) -C modules -f $(MOD_DIR)/Makefile

.PHONY: print-cflags print-ldflags
print-cflags:
	@echo "$(CFLAGS) -I$(SRC_DIR) $(USER_CPP_INC_DIRS)"
print-ldflags:
	@echo "$(LDFLAGS)"

.PHONY: clean
clean:
	rm -rf $(OBJ_DIR)
