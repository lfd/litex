#
# This file is part of LiteX.
#
# Copyright (c) 2026 Ralf Ramsauer <ralf.ramsauer@oth-regensburg.de>
# SPDX-License-Identifier: BSD-2-Clause

"""The QPX Execution Engine as a Wishbone peripheral.

The engine is generated outside LiteX and instantiated here as a blackbox:
the register window on the SoC's Wishbone bus.
"""

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

# Where the register window sits on the SoC bus.
QPX_BASE = 0xf200_0000

class QPX(LiteXModule):
    def __init__(self, mmio_size):
        # The engine's ADR counts words inside the window; the SoC decoder
        # selects the slave, so the low word-address bits are the offset.
        aw = max(1, (mmio_size - 1).bit_length()) - 2

        self.bus = wishbone.Interface(data_width=32, addressing="word")

        self.specials += Instance("qpx",
            p_AW  = aw,
            i_clk = ClockSignal("sys"),
            i_rst = ResetSignal("sys"),
            # The register window, classic cycles.
            i_wb_CYC      = self.bus.cyc,
            i_wb_STB      = self.bus.stb,
            o_wb_ACK      = self.bus.ack,
            i_wb_WE       = self.bus.we,
            i_wb_ADR      = self.bus.adr[:aw],
            i_wb_DAT_MOSI = self.bus.dat_w,
            o_wb_DAT_MISO = self.bus.dat_r,
            i_wb_SEL      = self.bus.sel,
        )
