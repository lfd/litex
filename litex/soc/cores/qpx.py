#
# This file is part of LiteX.
#
# Copyright (c) 2026 Ralf Ramsauer <ralf.ramsauer@oth-regensburg.de>
# SPDX-License-Identifier: BSD-2-Clause

"""The QPX Execution Engine as a Wishbone peripheral.

The engine is generated outside LiteX (SpinalHDL, one netlist per variant of
unit) and instantiated here as a blackbox: the register window on the SoC's
Wishbone bus, the state mirror, channel and readout seams as plain signals
for the integration to route, and the run-done interrupt line.
"""

import tomllib
from pathlib import Path

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

# Where the register window sits on the SoC bus.
QPX_BASE = 0xf200_0000

# The PLIC input of the run-done line; the DTS fragment's __QPX_IRQ__ is
# filled from the qpx_irq constant.
QPX_IRQ = 16

# The slot types that hold readout results, as qpx_slots.h enumerates them.
# readback names these channels; nothing else about a slot reaches here.
QPX_RO_IN_SLOTS = ("sim_ro_in",)

def qpx_ro_in_slots(unit):
    """The unit's readout captures, in channel order: (channel, tones)."""
    return [(c, s["tones"]) for c, s in enumerate(unit["slots"])
            if s["type"] in QPX_RO_IN_SLOTS]

def load_qpx_config(path):
    """A QPX system config and the board in each of its nodes, in node order
    (the qpx tree's doc/CONFIG.md)."""
    with open(Path(path), "rb") as f:
        system = tomllib.load(f)
    boards = {}
    for variant, board in system["unit"]["variant"].items():
        slots = [board["slots"][str(i)] for i in range(len(board["slots"]))]
        boards[variant] = dict(system["unit"], name=variant, slots=slots)
    # A node holds a unit or a decoder, and which key its stanza carries
    # says which; a segment no stanza claims is the system's headroom. Only
    # the boards are elaborated, and they take nodes 0..n-1.
    taken = sorted(int(k) for k, v in system["nodes"].items() if "unit" in v)
    units = []
    for i in taken:
        variant = system["nodes"][str(i)]["unit"]
        if variant not in boards:
            raise ValueError(f"{path}: unit {i} is a '{variant}', which no "
                             f"[unit.variant] declares")
        units.append(boards[variant])
    return system, units

def add_qpx_sources(platform, directory):
    """One netlist per variant; a system instantiates the ones it holds."""
    for v in sorted(Path(directory).glob("qpx_*.v")):
        platform.add_source(str(v), "verilog")

class QPX(LiteXModule):
    def __init__(self, unit, max_units, qpx_cd="sys"):
        # The readout captures, in channel order: (channel, tones). One result
        # port per entry, so this order is the port order.
        ro  = qpx_ro_in_slots(unit)
        nch = len(unit["slots"])
        # The netlist's ADR counts words inside the window; the SoC decoder
        # selects the slave, so the low word-address bits are the offset.
        aw  = max(1, (unit["mmio_size"] - 1).bit_length()) - 2

        self.bus = wishbone.Interface(data_width=32, addressing="word")

        # The state mirror crosses the blackbox as plain wires in the qpx
        # domain: the own segment out, every unit's committed view in. The
        # link outside owns the exchange and D_pub - in the sim the qpxlink
        # C module, later the real link. Shadow slices left unconnected
        # read zero.
        self.seg_out    = Signal(32)
        self.shadows_in = [Signal(32) for _ in range(max_units)]
        self.t0         = Signal()

        # What each channel played, one port per channel because a gate is a
        # Delta=0 bundle. The tick rides once for the unit.
        self.event_valid = [Signal()   for _ in range(nch)]
        self.event_prof  = [Signal(9)  for _ in range(nch)]
        self.event_frame = [Signal(16) for _ in range(nch)]
        self.event_tick  = Signal(64)

        # Readout: one result/valid pair per capture channel, driven from
        # outside, because nothing in the accelerator discriminates anything.
        # The pads are 32 bits for the C module's sake; the netlist's ports
        # are `tones` wide, so each is sliced to width here.
        self.ro_result = [Signal(32) for _ in ro]
        self.ro_valid  = [Signal(32) for _ in ro]

        # Channel occupation, bit per channel: whoever plays the waveforms
        # drives it.
        self.busy = Signal(32)

        # Run done, level; the integration wires it onto QPX_IRQ.
        self.irq = Signal()

        # No parameters: the address width is baked into the generated netlist,
        # which is why srcs/qpx has to be regenerated when the window resizes.
        self.specials += Instance(f"qpx_{unit['name']}",
            i_sys_clk   = ClockSignal("sys"),
            i_sys_reset = ResetSignal("sys"),
            # Shared by every board; T=0 is the hub's line, not the reset.
            i_qpx_clk   = ClockSignal(qpx_cd),
            i_qpx_reset = ResetSignal(qpx_cd),
            i_qpx_t0    = self.t0,
            # The register window, classic cycles.
            i_wb_CYC      = self.bus.cyc,
            i_wb_STB      = self.bus.stb,
            o_wb_ACK      = self.bus.ack,
            i_wb_WE       = self.bus.we,
            i_wb_ADR      = self.bus.adr[:aw],
            i_wb_DAT_MOSI = self.bus.dat_w,
            o_wb_DAT_MISO = self.bus.dat_r,
            i_wb_SEL      = self.bus.sel,
            o_segOut    = self.seg_out,
            o_eventTick = self.event_tick,
            o_irq       = self.irq,
            **{f"i_shadowsIn_{u}": s for u, s in enumerate(self.shadows_in)},
            **{f"o_event_{c}_valid": s
               for c, s in enumerate(self.event_valid)},
            **{f"o_event_{c}_payload_prof": s
               for c, s in enumerate(self.event_prof)},
            **{f"o_event_{c}_payload_frame": s
               for c, s in enumerate(self.event_frame)},
            **{f"i_roResult_{i}": self.ro_result[i][:tones]
               for i, (_, tones) in enumerate(ro)},
            **{f"i_roValid_{i}": self.ro_valid[i][:tones]
               for i, (_, tones) in enumerate(ro)},
            i_busy = self.busy[:nch],
        )
