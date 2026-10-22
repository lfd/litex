#!/usr/bin/env python3

#
# This file is part of LiteX.
#
# Copyright (c) 2015-2020 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# Copyright (c) 2017 Pierre-Olivier Vauboin <po@lambdaconcept>
# Copyright (c) 2023 Victor Suarez Rovere <suarezvictor@gmail.com>
# Copyright (c) 2026 Aoba Fujino <41146f@gmail.com>
# SPDX-License-Identifier: BSD-2-Clause

import os
import subprocess

from migen import *

from litex.build.generic_platform import *
from litex.build.sim              import SimPlatform
from litex.build.sim.platform     import SimFinish
from litex.build.sim.config       import SimConfig
from litex.build.sim.qemu.cosim   import qemu_add_args, qemu_configure, qemu_add_sim_modules
from litex.build.sim.qemu.cosim   import qemu_add_shared_ram, qemu_command, qemu_spawn_when_bridge_ready

from litex.soc.integration.common   import *
from litex.soc.integration.builder  import *
from litex.soc.integration.soc      import *

from litex.soc.cores.bitbang import *
from litex.soc.cores.gpio    import GPIOTristate
from litex.soc.cores.cpu     import CPUS
from litex.soc.cores.qpx     import QPX, QPX_BASE, QPX_IRQ, add_qpx_sources, load_qpx_config, qpx_ro_in_slots
from litex.soc.cores.video   import VideoGenericPHY

from liteeth.common             import *
from liteeth.phy.gmii           import LiteEthPHYGMII
from liteeth.phy.xgmii          import LiteEthPHYXGMII
from liteeth.phy.model          import LiteEthPHYModel
from liteeth.mac                import LiteEthMAC
from liteeth.core.arp           import LiteEthARP
from liteeth.core.ip            import LiteEthIP
from liteeth.core.udp           import LiteEthUDP
from liteeth.core.icmp          import LiteEthICMP
from liteeth.core               import LiteEthUDPIPCore
from liteeth.frontend.etherbone import LiteEthEtherbone

# IOs ----------------------------------------------------------------------------------------------

def _make_io(qpx_max_units, units):
    # Shared nets, not per-unit: the qpx clock and the hub's T=0 line.
    io = [("qpx_clk", 0, Pins(1)), ("qpx_t0", 0, Pins(1))]
    for i, unit in enumerate(units):
        # The seam is as wide as the board in this slot, which need not be
        # the variant its neighbours are.
        qpx_channels = len(unit["slots"])
        qpx_ro_count = len(qpx_ro_in_slots(unit))
        io += [
            ("sys_clk", i, Pins(1)),
            ("sys_rst", i, Pins(1)),

            # QPX state mirror: this unit's own global segment out, and the
            # committed view of every unit's segment in. The qpx C module
            # exchanges them with the configured D_pub; slices beyond the system
            # read zero.
            ("qpx_link", i,
                Subsignal("seg_out", Pins(32)),
                *[Subsignal(f"shadow_{u}", Pins(32))
                  for u in range(qpx_max_units)],
            ),

            # The per-unit channel seam: what played and what each channel is,
            # outward; the discriminated results, inward. One group, because a
            # capture's arm is the fire reported here. Every field is 32 bits
            # so the C module's pointer type is stable: Verilator picks
            # uint8/16/32 by width, and a narrower pad reads its neighbours.
            ("qpx_chan", i,
                Subsignal("valid", Pins(32)),
                *[Subsignal(f"prof_{c}", Pins(32))
                  for c in range(qpx_channels)],
                *[Subsignal(f"frame_{c}", Pins(32))
                  for c in range(qpx_channels)],
                Subsignal("tick_lo", Pins(32)),
                Subsignal("tick_hi", Pins(32)),
                Subsignal("busy", Pins(32)),
                *[Subsignal(f"ro_result_{k}", Pins(32))
                  for k in range(qpx_ro_count)],
                *[Subsignal(f"ro_valid_{k}", Pins(32))
                  for k in range(qpx_ro_count)],
            ),

            ("serial", i,
                Subsignal("source_valid", Pins(1)),
                Subsignal("source_ready", Pins(1)),
                Subsignal("source_data",  Pins(8)),
                Subsignal("sink_valid",   Pins(1)),
                Subsignal("sink_ready",   Pins(1)),
                Subsignal("sink_data",    Pins(8)),
            ),

            # A second serial line, so the host bridge does not have to take
            # the console's. A board has one wire and must choose; here the
            # pads cost nothing.
            ("uartbone", i,
                Subsignal("source_valid", Pins(1)),
                Subsignal("source_ready", Pins(1)),
                Subsignal("source_data",  Pins(8)),
                Subsignal("sink_valid",   Pins(1)),
                Subsignal("sink_ready",   Pins(1)),
                Subsignal("sink_data",    Pins(8)),
            ),

            # Ethernet (Stream Endpoint).
            ("eth_clocks", i,
                Subsignal("tx", Pins(1)),
                Subsignal("rx", Pins(1)),
            ),
            ("eth", i,
                Subsignal("source_valid", Pins(1)),
                Subsignal("source_ready", Pins(1)),
                Subsignal("source_data",  Pins(8)),
                Subsignal("sink_valid",   Pins(1)),
                Subsignal("sink_ready",   Pins(1)),
                Subsignal("sink_data",    Pins(8)),
            ),

            # Ethernet (XGMII).
            ("xgmii_eth", i,
                Subsignal("rx_data", Pins(64)),
                Subsignal("rx_ctl",  Pins(8)),
                Subsignal("tx_data", Pins(64)),
                Subsignal("tx_ctl",  Pins(8)),
            ),

            # Ethernet (GMII).
            ("gmii_eth", i,
                Subsignal("rx_data", Pins(8)),
                Subsignal("rx_dv",   Pins(1)),
                Subsignal("rx_er",   Pins(1)),
                Subsignal("tx_data", Pins(8)),
                Subsignal("tx_en",   Pins(1)),
                Subsignal("tx_er",   Pins(1)),
            ),

            # I2C.
            ("i2c", i,
                Subsignal("scl",     Pins(1)),
                Subsignal("sda_out", Pins(1)),
                Subsignal("sda_in",  Pins(1)),
            ),

            # SPI-Flash (X1).
            ("spiflash", i,
                Subsignal("cs_n", Pins(1)),
                Subsignal("clk",  Pins(1)),
                Subsignal("mosi", Pins(1)),
                Subsignal("miso", Pins(1)),
                Subsignal("wp",   Pins(1)),
                Subsignal("hold", Pins(1)),
            ),

            # SPI-Flash (X4).
            ("spiflash4x", i,
                Subsignal("cs_n", Pins(1)),
                Subsignal("clk",  Pins(1)),
                Subsignal("dq",   Pins(4)),
            ),

            # Tristate GPIOs (for sim control/status).
            ("gpio", i,
                Subsignal("oe", Pins(32)),
                Subsignal("o",  Pins(32)),
                Subsignal("i",  Pins(32)),
            ),

            # JTAG.
            ("jtag", i,
                Subsignal("tck", Pins(1)),
                Subsignal("tms", Pins(1)),
                Subsignal("tdi", Pins(1)),
                Subsignal("tdo", Pins(1)),
                Subsignal("ntrst", Pins(1)),
            ),

            # SWD (three-wire SWDIO: the sim drives the wires directly, no IOBUF).
            ("swd", i,
                Subsignal("swclk",    Pins(1)),
                Subsignal("swdio_i",  Pins(1)),
                Subsignal("swdio_o",  Pins(1)),
                Subsignal("swdio_oe", Pins(1)),
            ),

            # Video (VGA).
            ("vga", i,
                Subsignal("hsync", Pins(1)),
                Subsignal("vsync", Pins(1)),
                Subsignal("de",    Pins(1)),
                Subsignal("r",     Pins(8)),
                Subsignal("g",     Pins(8)),
                Subsignal("b",     Pins(8)),
            ),
        ]
    return io

# Platform -----------------------------------------------------------------------------------------

class Platform(SimPlatform):
    def __init__(self, qpx_max_units, units):
        SimPlatform.__init__(self, "SIM", _make_io(qpx_max_units, units))

# Simulation SoC -----------------------------------------------------------------------------------

class SimSoC(SoCCore):
    supported_ethernet_phy_models = ["sim", "xgmii", "gmii"]

    def __init__(self,
        platform               = None,
        unit_count             = 1,
        unit_index             = 0,
        with_sdram             = False,
        with_sdram_bist        = False,
        with_ethernet          = False,
        ethernet_phy_model     = "sim",
        ethernet_local_ip      = "192.168.1.50",
        ethernet_remote_ip     = "192.168.1.100",
        with_etherbone         = False,
        with_uartbone          = False,
        with_analyzer          = False,
        sdram_module           = "MT48LC16M16",
        sdram_init             = [],
        sdram_data_width       = 32,
        sdram_spd_data         = None,
        sdram_verbosity        = 0,
        with_i2c               = False,
        with_sdcard            = False,
        sdcard_image           = None,
        with_spi_flash         = False,
        spi_flash_init         = [],
        with_gpio              = False,
        with_video_framebuffer = False,
        with_video_terminal    = False,
        with_video_colorbars   = False,
        with_jtag              = False,
        with_swd               = False,
        min_l2_data_width      = 128,
        l2_bursting            = False,
        l2_refill_bypass       = False,
        qpx_clk                = None,
        qpx_t0                 = None,
        qpx_unit               = None,
        qpx_max_units          = None,
        sys_clk_freq           = None,
        **kwargs):

        if (not isinstance(min_l2_data_width, int) or min_l2_data_width < 32 or
            min_l2_data_width & (min_l2_data_width - 1)):
            raise ValueError("min_l2_data_width must be a power of two of at least 32 bits.")

        # Platform ---------------------------------------------------------------------------------
        if platform is None:
            raise ValueError("SimSoC needs a platform; its pad counts come "
                             "from --qpx-config, never from a default")

        # Parameters -------------------------------------------------------------------------------
        # Derived from the system's tick_hz in main(), never defaulted here: it
        # reaches the DTS as clock-frequency and timebase-frequency, so a
        # guess would put a wrong second into the kernel's hands.
        if sys_clk_freq is None:
            raise ValueError("SimSoC needs sys_clk_freq; it comes from "
                             "--qpx-config and --qpx-clk-ratio")

        # Before SoCCore builds the CPU: add_soc_components() reads this back
        # to know which board of the system it is wiring.
        self.unit_index = unit_index

        # CRG --------------------------------------------------------------------------------------
        self.crg = CRG(platform.request("sys_clk", unit_index))

        # QPX clock domain -------------------------------------------------------------------------
        # The clock is one net shared by every unit. The reset is a local
        # power-on hold (engine init only); the hub's T=0 line is separate
        # (qpx_t0, wired to the cpu after SoCCore).
        if qpx_clk is not None:
            self.clock_domains.cd_qpx     = ClockDomain("qpx")
            self.clock_domains.cd_qpx_por = ClockDomain("qpx_por", reset_less=True)
            por = Signal(reset=1)
            self.sync.qpx_por += por.eq(0)
            self.comb += [
                self.cd_qpx.clk.eq(qpx_clk),
                self.cd_qpx_por.clk.eq(qpx_clk),
                self.cd_qpx.rst.eq(por),
            ]

        # SoCCore ----------------------------------------------------------------------------------
        if kwargs.get("cpu_type") == "qemu":
            kwargs["cpu_variant"] = "{}:{}".format(kwargs.get("cpu_variant", "standard"), unit_index)

        SoCCore.__init__(self, platform, clk_freq=sys_clk_freq,
            ident = "LiteX Simulation",
            uart_pads = platform.request("serial", unit_index),
            **kwargs)

        # UARTBone ---------------------------------------------------------------------------------
        # A host bridge, on its own line so the console keeps hers: reach it
        # with litex_server --uart --uart-port=socket://localhost:<port>.
        if with_uartbone:
            from litex.soc.cores.uart import RS232PHYModel, UARTBone
            self.uartbone_phy = RS232PHYModel(platform.request("uartbone", unit_index))
            self.uartbone     = UARTBone(
                phy           = self.uartbone_phy,
                clk_freq      = sys_clk_freq,
                address_width = self.bus.address_width)
            self.bus.add_master(name="uartbone", master=self.uartbone.wishbone)

        # BIOS Config ------------------------------------------------------------------------------
        # Trimmed for simulation. --sdram-init already sets ROM_BOOT_ADDRESS to
        # the image (grinch) and SDRAM_TEST_DISABLE to skip the memtest, so the
        # remaining boot-time cost is the BIOS's own waits:
        #   NO_DELAYS   - zero the serialboot ACK/CMD timeouts (a quarter-second
        #                 of simulated cycles each) so it falls straight through
        #                 to romboot.
        #   NO_CRC      - skip the BIOS ROM CRC pass.
        #   NO_BUILD_TIME - reproducible BIOS (no timestamp), avoids rebuilds.
        # NO_PROMPT is left off so the BIOS prompt stays available on a boot
        # failure; the success path never reaches it.
        #self.add_config("BIOS_NO_PROMPT")
        self.add_config("BIOS_NO_DELAYS")
        self.add_config("BIOS_NO_BUILD_TIME")
        self.add_config("BIOS_NO_CRC")

        # QPX Execution Engine --------------------------------------------------------------------
        # This unit's engine: the window as a Wishbone slave, run done on the
        # PLIC, and the seams routed to this unit's pads, where the qpx C
        # module exchanges them. The C module owns the delays, so nothing is
        # cross-wired in the gateware top.
        if qpx_unit is not None:
            # Where nothing drives an engine clock of its own, the engine
            # runs in the sys domain: the netlist's crossings then have the
            # same net on both sides, which is sound.
            self.qpx = QPX(qpx_unit, qpx_max_units,
                qpx_cd = "qpx" if qpx_clk is not None else "sys")
            self.bus.add_slave(name="qpx", slave=self.qpx.bus, region=SoCRegion(
                origin = QPX_BASE,
                size   = qpx_unit["mmio_size"],
                cached = False,
            ))
            self.comb += self.cpu.interrupt[QPX_IRQ].eq(self.qpx.irq)
            self.add_constant("qpx_irq", QPX_IRQ)

            link = platform.request("qpx_link", unit_index)
            self.comb += link.seg_out.eq(self.qpx.seg_out)
            for u, shadow in enumerate(self.qpx.shadows_in):
                self.comb += shadow.eq(getattr(link, f"shadow_{u}"))
            if qpx_t0 is not None:
                self.comb += self.qpx.t0.eq(qpx_t0)

            ev = platform.request("qpx_chan", unit_index)
            self.comb += [
                ev.valid[c].eq(v)
                for c, v in enumerate(self.qpx.event_valid)]
            self.comb += [
                getattr(ev, f"prof_{c}").eq(p)
                for c, p in enumerate(self.qpx.event_prof)]
            self.comb += [
                getattr(ev, f"frame_{c}").eq(p)
                for c, p in enumerate(self.qpx.event_frame)]
            self.comb += ev.tick_lo.eq(self.qpx.event_tick[:32])
            self.comb += ev.tick_hi.eq(self.qpx.event_tick[32:])

            # The results and busy lines the qpx module drives back.
            self.comb += [self.qpx.ro_result[k].eq(getattr(ev, f"ro_result_{k}"))
                for k in range(len(self.qpx.ro_result))]
            self.comb += [self.qpx.ro_valid[k].eq(getattr(ev, f"ro_valid_{k}"))
                for k in range(len(self.qpx.ro_valid))]
            self.comb += self.qpx.busy.eq(ev.busy)

        # SDRAM ------------------------------------------------------------------------------------
        if not self.integrated_main_ram_size and with_sdram:
            from litedram           import modules as litedram_modules
            from litedram.phy.model import sdram_module_nphases
            from litedram.phy.model import SDRAMPHYModel

            sdram_clk_freq = int(100e6) # FIXME: use 100MHz timings
            if sdram_spd_data is None:
                sdram_module_cls = getattr(litedram_modules, sdram_module)
                sdram_rate       = "1:{}".format(sdram_module_nphases[sdram_module_cls.memtype])
                sdram_module     = sdram_module_cls(sdram_clk_freq, sdram_rate)
            else:
                sdram_module = litedram_modules.SDRAMModule.from_spd_data(sdram_spd_data, sdram_clk_freq)
            self.sdrphy = SDRAMPHYModel(
                module     = sdram_module,
                data_width = sdram_data_width,
                clk_freq   = sdram_clk_freq,
                verbosity  = sdram_verbosity,
                init       = sdram_init)
            self.add_sdram("sdram",
                phy                     = self.sdrphy,
                module                  = sdram_module,
                l2_cache_size           = kwargs.get("l2_size", 8192),
                l2_cache_min_data_width = min_l2_data_width,
                l2_cache_bursting       = l2_bursting,
                l2_cache_refill_bypass  = l2_refill_bypass,
                l2_cache_reverse        = False,
                with_bist               = with_sdram_bist
            )

        if sdram_init != []:
            # Skip the memtest to avoid corrupting pre-initialized contents.
            self.add_constant("SDRAM_TEST_DISABLE")
        else:
            # Reduce memtest size for simulation speedup
            self.add_constant("MEMTEST_DATA_SIZE", 8*1024)
            self.add_constant("MEMTEST_ADDR_SIZE", 8*1024)

        # Ethernet / Etherbone PHY -----------------------------------------------------------------
        if with_ethernet or with_etherbone:
            if ethernet_phy_model == "sim":
                self.ethphy = LiteEthPHYModel(self.platform.request("eth", unit_index))
                self.add_constant("HW_PREAMBLE_CRC");
            elif ethernet_phy_model == "xgmii":
                self.ethphy = LiteEthPHYXGMII(None, self.platform.request("xgmii_eth", unit_index), model=True)
            elif ethernet_phy_model == "gmii":
                self.ethphy = LiteEthPHYGMII(None, self.platform.request("gmii_eth", unit_index), model=True)
            else:
                raise ValueError("Unknown Ethernet PHY model: {}.".format(ethernet_phy_model))

        # Etherbone with optional Ethernet ---------------------------------------------------------
        if with_etherbone:
            self.add_etherbone(
                phy              = self.ethphy,
                # Etherbone Parameters.
                ip_address       = convert_ip(ethernet_local_ip) + int(with_ethernet), # +1 when both to avoid conflict.
                mac_address      = 0x10e2d5000001,
                data_width       = 8,
                # Ethernet Parameters.
                with_ethmac      = with_ethernet,
                ethmac_address   = 0x10e2d5000000,
                ethmac_local_ip  = ethernet_local_ip,
                ethmac_remote_ip = ethernet_remote_ip,
            )

        # Ethernet only ----------------------------------------------------------------------------
        elif with_ethernet:
            # Ethernet MAC
            self.ethmac = ethmac = LiteEthMAC(
                phy        = self.ethphy,
                dw         = 64 if ethernet_phy_model == "xgmii" else 32,
                interface  = "wishbone",
                endianness = self.cpu.endianness
            )
            ethmac_rx_region_size = ethmac.rx_slots.constant*ethmac.slot_size.constant
            ethmac_tx_region_size = ethmac.tx_slots.constant*ethmac.slot_size.constant
            ethmac_region_size    = ethmac_rx_region_size + ethmac_tx_region_size
            self.bus.add_region("ethmac", SoCRegion(
                origin = self.mem_map.get("ethmac", None),
                size   = ethmac_region_size,
                linker = True,
                cached = False,
            ))
            # Not linker regions: VexiiRiscv only generates PMAs for regions
            # forwarded to it, and linker regions are filtered out. Without a
            # PMA every buffer access raises a store/load access fault.
            ethmac_rx_region = SoCRegion(
                origin = self.bus.regions["ethmac"].origin + 0,
                size   = ethmac_rx_region_size,
                cached = False,
            )
            self.bus.add_slave(name="ethmac_rx", slave=ethmac.bus_rx, region=ethmac_rx_region)
            ethmac_tx_region = SoCRegion(
                origin = self.bus.regions["ethmac"].origin + ethmac_rx_region_size,
                size   = ethmac_tx_region_size,
                cached = False,
            )
            self.bus.add_slave(name="ethmac_tx", slave=ethmac.bus_tx, region=ethmac_tx_region)

            # Add IRQs (if enabled).
            if self.irq.enabled:
                self.irq.add("ethmac", use_loc_if_exists=True)

            # Avoid software reset of the simulated Ethernet PHY.
            self.add_constant("ETH_PHY_NO_RESET")

        # Sim Finish -------------------------------------------------------------------------------
        # Software-triggered $finish; any unit ends the whole simulation.
        self.sim_finish = SimFinish()

        # I2C --------------------------------------------------------------------------------------
        if with_i2c:
            pads = platform.request("i2c", unit_index)
            self.i2c = I2CMasterSim(pads)

        # JTAG -------------------------------------------------------------------------------------
        if with_jtag:
            jtag_pads = platform.request("jtag", unit_index)
            self.cpu.add_jtag(jtag_pads)

        # SWD --------------------------------------------------------------------------------------
        if with_swd:
            swd_pads = platform.request("swd")
            self.cpu.add_swd(swd_pads)

        # SDCard -----------------------------------------------------------------------------------
        if with_sdcard:
            self.add_sdcard("sdcard", use_emulator=True, emulator_image=sdcard_image)

        # SPI Flash --------------------------------------------------------------------------------
        if with_spi_flash:
            from litespi.phy.model import LiteSPIPHYModel
            from litespi.modules import S25FL128L
            from litespi.opcodes import SpiNorFlashOpCodes as Codes
            spiflash_module = S25FL128L(Codes.READ_1_1_4)
            if spi_flash_init is None:
                platform.add_sources(os.path.abspath(os.path.dirname(__file__)), "../build/sim/verilog/iddr_verilog.v")
                platform.add_sources(os.path.abspath(os.path.dirname(__file__)), "../build/sim/verilog/oddr_verilog.v")
            self.spiflash_phy = LiteSPIPHYModel(spiflash_module, init=spi_flash_init)
            self.add_spi_flash(phy=self.spiflash_phy, mode="4x", module=spiflash_module, with_master=True)

        # GPIO --------------------------------------------------------------------------------------
        if with_gpio:
            self.gpio = GPIOTristate(platform.request("gpio", unit_index), with_irq=True)
            self.irq.add("gpio", use_loc_if_exists=True)

        # Video Framebuffer ------------------------------------------------------------------------
        if with_video_framebuffer:
            video_pads = platform.request("vga", unit_index)
            self.submodules.videophy = VideoGenericPHY(video_pads)
            self.add_video_framebuffer(phy=self.videophy, timings="640x480@60Hz", format="rgb888")

        # Video Terminal ---------------------------------------------------------------------------
        if with_video_terminal:
            self.submodules.videophy = VideoGenericPHY(platform.request("vga", unit_index))
            self.add_video_terminal(phy=self.videophy, timings="640x480@60Hz")

        # Video test pattern -----------------------------------------------------------------------
        if with_video_colorbars:
            self.submodules.videophy = VideoGenericPHY(platform.request("vga", unit_index))
            self.add_video_colorbars(phy=self.videophy, timings="640x480@60Hz")

        # Analyzer ---------------------------------------------------------------------------------
        if with_analyzer:
            from litescope import LiteScopeAnalyzer

            analyzer_signals = [
                # IBus (could also just added as self.cpu.ibus)
                self.cpu.ibus.stb,
                self.cpu.ibus.cyc,
                self.cpu.ibus.adr,
                self.cpu.ibus.we,
                self.cpu.ibus.ack,
                self.cpu.ibus.sel,
                self.cpu.ibus.dat_w,
                self.cpu.ibus.dat_r,
                # DBus (could also just added as self.cpu.dbus)
                self.cpu.dbus.stb,
                self.cpu.dbus.cyc,
                self.cpu.dbus.adr,
                self.cpu.dbus.we,
                self.cpu.dbus.ack,
                self.cpu.dbus.sel,
                self.cpu.dbus.dat_w,
                self.cpu.dbus.dat_r,
            ]
            self.analyzer = LiteScopeAnalyzer(analyzer_signals,
                depth        = 512,
                clock_domain = "sys",
                samplerate   = sys_clk_freq,
                csr_csv      = "analyzer.csv")

# Build --------------------------------------------------------------------------------------------

def generate_gtkw_savefile(builder, vns, trace_fst):
    from litex.build.sim import gtkwave as gtkw
    dumpfile = os.path.join(builder.gateware_dir, "sim.{}".format("fst" if trace_fst else "vcd"))
    savefile = os.path.join(builder.gateware_dir, "sim.gtkw")
    soc = builder.soc

    with gtkw.GTKWSave(vns, savefile=savefile, dumpfile=dumpfile) as save:
        save.clocks()
        save.fsm_states(soc)
        if "main_ram" in soc.bus.slaves.keys():
            save.add(soc.bus.slaves["main_ram"], mappers=[gtkw.wishbone_sorter(), gtkw.wishbone_colorer()])

        if hasattr(soc, "sdrphy"):
            # all dfi signals
            save.add(soc.sdrphy.dfi, mappers=[gtkw.dfi_sorter(), gtkw.dfi_in_phase_colorer()])

            # each phase in separate group
            with save.gtkw.group("dfi phaseX", closed=True):
                for i, phase in enumerate(soc.sdrphy.dfi.phases):
                    save.add(phase, group_name="dfi p{}".format(i), mappers=[
                        gtkw.dfi_sorter(phases=False),
                        gtkw.dfi_in_phase_colorer(),
                    ])

            # only dfi command/data signals
            def dfi_group(name, suffixes):
                save.add(soc.sdrphy.dfi, group_name=name, mappers=[
                    gtkw.regex_filter(gtkw.suffixes2re(suffixes)),
                    gtkw.dfi_sorter(),
                    gtkw.dfi_per_phase_colorer(),
                ])

            dfi_group("dfi commands", ["cas_n", "ras_n", "we_n"])
            dfi_group("dfi commands", ["wrdata"])
            dfi_group("dfi commands", ["wrdata_mask"])
            dfi_group("dfi commands", ["rddata"])

def sim_args(parser):
    # ROM / RAM.
    parser.add_argument("--rom-init",             default=None,            help="ROM init file (.bin or .json).")
    parser.add_argument("--ram-init",             default=None,            help="RAM init file (.bin or .json).")

    # Unit count, d_pub, the hub port and the QPX clock come from
    # --qpx-config, not from here. Registered here, not on a CPU's own arg
    # group, since --cpu-type qemu needs these too.
    parser.add_argument("--qpx-verilog", default="build/qpx/verilog", help="Directory of the generated QPX accelerator Verilog, one file per variant of unit.")
    parser.add_argument("--qpx-config",  required=True, help="QPX machine config (TOML, see the qpx tree's doc/CONFIG.md).")
    parser.add_argument("--qpx-clk-ratio", type=int, default=4, help="QPX clock as a multiple of the sys clock. The QPX clock is the system's tick_hz, so this is what the sys clock is divided down from it; it also sets the simulation timebase, so every step costs proportionally (default: 4).")
    parser.add_argument("--qpx-vsim", default=None, help="Directory holding the qpx sim module (see the qpx tree's srcs/qpx-vsim); it is built from there rather than from LiteX.")

    # UART.
    parser.add_argument("--uart-tcp",      action="store_true",            help="Use serial2tcp external module for UART.")
    parser.add_argument("--uart-tcp-port", type=int, default=2000,         help="TCP base port for the consoles; unit i listens on base+i (default: 2000).")
    parser.add_argument("--uartbone-tcp-port", type=int, default=3000,     help="TCP base port for the host bridges; unit i listens on base+i (default: 3000).")
    parser.add_argument("--uart-pty",      action="store_true",            help="Create a PTY bridged to the UART TCP port (requires socat); with --uart-name=crossover+uartbone, litex_server --uart on this PTY is a host bridge.")
    parser.add_argument("--uart-pty-path", default="/tmp/litex_pty0",      help="Path for UART PTY (default: /tmp/litex_pty0).")

    # DRAM.
    parser.add_argument("--with-sdram",           action="store_true",     help="Enable SDRAM support.")
    parser.add_argument("--with-sdram-bist",      action="store_true",     help="Enable SDRAM BIST Generator/Checker modules.")
    parser.add_argument("--sdram-module",         default="MT48LC16M16",   help="Select SDRAM chip.")
    parser.add_argument("--sdram-data-width",     default=32,              help="Set SDRAM chip data width.")
    parser.add_argument("--sdram-init",           default=None,            help="SDRAM init file (.bin or .json).")
    parser.add_argument("--sdram-from-spd-dump",  default=None,            help="Generate SDRAM module based on data from SPD EEPROM dump.")
    parser.add_argument("--rom-boot-dtb",         default=None,            help="Device tree address romboot hands the image in a1/r2.")
    parser.add_argument("--sdram-verbosity",      default=0,               help="Set SDRAM checker verbosity.")
    parser.add_argument("--min-l2-data-width",    default=128, type=int,   help="Minimum SDRAM L2 refill width in bits (power of two, at least 32).")
    parser.add_argument("--l2-bursting",          action="store_true",     help="Enable the same-line SDRAM L2 read-burst fast path.")
    parser.add_argument("--l2-refill-bypass",     action="store_true",     help="Acknowledge SDRAM L2 read misses directly from refill data.")

    # Ethernet /Etherbone.
    parser.add_argument("--with-ethernet",      action="store_true",                                         help="Enable Ethernet support.")
    parser.add_argument("--ethernet-phy-model", default="sim", choices=SimSoC.supported_ethernet_phy_models, help="Ethernet PHY to simulate.")
    parser.add_argument("--with-etherbone",     action="store_true",                                         help="Enable Etherbone support.")
    parser.add_argument("--local-ip",           default="192.168.1.50",                                      help="Local IP address of SoC.")
    parser.add_argument("--remote-ip",          default="192.168.1.100",                                     help="Remote IP address of TFTP server.")

    # SDCard.
    parser.add_argument("--with-sdcard",          action="store_true",     help="Enable SDCard support.")
    parser.add_argument("--sdcard-image",         default=None,            help="SDCard (emulator) raw disk image file (block-addressed store, e.g. a FAT image for sdcardboot).")

    # SPIFlash.
    parser.add_argument("--with-spi-flash",       action="store_true",     help="Enable SPI Flash (MMAPed).")
    parser.add_argument("--spi_flash-init",       default=None,            help="SPI Flash init file.")

    # I2C.
    parser.add_argument("--with-i2c",             action="store_true",     help="Enable I2C support.")

    # JTAG
    parser.add_argument("--with-jtagremote",      action="store_true", help="Enable jtagremote support")

    # SWD
    parser.add_argument("--with-swdremote",       action="store_true", help="Enable swdremote support (SWD over remote_bitbang)")

    # QEMU co-simulation.
    qemu_add_args(parser)

    # GPIO.
    parser.add_argument("--with-gpio",            action="store_true",     help="Enable Tristate GPIO (32 pins).")

    # Analyzer.
    parser.add_argument("--with-analyzer",        action="store_true",     help="Enable Analyzer support.")

    # Video.
    parser.add_argument("--with-video-framebuffer", action="store_true",   help="Enable Video Framebuffer.")
    parser.add_argument("--with-video-terminal",    action="store_true",   help="Enable Video Terminal.")
    parser.add_argument("--with-video-colorbars",   action="store_true",   help="Enable Video test pattern.")
    parser.add_argument("--video-vsync",            action="store_true",   help="Only render on frame vsync.")

    # Debug/Waveform.
    parser.add_argument("--sim-debug",            action="store_true",     help="Add simulation debugging modules.")
    parser.add_argument("--sim-speed",            action="store_true",     help="Report effective simulated sys_clk speed.")
    parser.add_argument("--sim-speed-interval",   default=5.0, type=float, help="Set simulation speed report interval in seconds.")
    parser.add_argument("--gtkwave-savefile",     action="store_true",     help="Generate GTKWave savefile.")
    parser.add_argument("--non-interactive",      action="store_true",     help="Run simulation without user input.")

def main():
    from litex.build.parser import LiteXArgumentParser
    parser = LiteXArgumentParser(description="LiteX SoC Simulation utility")
    parser.set_platform(SimPlatform)
    sim_args(parser)
    args = parser.parse_args()

    args.output_dir = os.path.abspath(args.output_dir or os.path.join("build", "sim"))

    if args.with_sdram and args.integrated_main_ram_size is None and args.ram_init is not None:
        parser.error("--ram-init cannot be used with --with-sdram; use --sdram-init.")
    if args.sim_speed_interval <= 0:
        parser.error("--sim-speed-interval must be greater than 0.")

    soc_kwargs = soc_core_argdict(args)
    qemu_enabled = qemu_configure(args, parser, soc_kwargs)

    sim_config           = SimConfig()
    sim_speed_interfaces = []
    sim_speed_console    = False
    uart_pty_cmd         = None

    # Configuration --------------------------------------------------------------------------------

    # UART.
    uart_name     = soc_kwargs["uart_name"]
    with_uartbone = soc_kwargs.pop("with_uartbone", False) or uart_name in ["uartbone", "crossover+uartbone"]
    # The bridge has a line of its own here, so the console is never the one
    # that has to move: upstream's crossover is for a board with one wire.
    if uart_name in ["uartbone", "crossover+uartbone"]:
        soc_kwargs["uart_name"] = "sim"
    elif uart_name == "serial":
        soc_kwargs["uart_name"] = "sim"
    # The serial modules are bound per unit, in the unit loop below.


    system, units_cfg = load_qpx_config(args.qpx_config)
    sim_cfg = system.get("sim", {})
    unit_count = len(units_cfg)
    # The mirror is as wide as the highest node, which bakes the port widths.
    max_units = max(int(k) for k in system["nodes"]) + 1

    # The system states the QPX clock (tick_hz), and the ratio says how the
    # sys clock sits under it. Only the ratio costs simulation time, so it
    # stays a knob; what the two of them pin is what the CPU is then told it
    # is, all the way into the DTS. An inexact division would be a sys clock
    # the system does not describe.
    tick_hz = system["tick_hz"]
    if tick_hz % args.qpx_clk_ratio:
        parser.error(f"tick_hz {tick_hz} is not a multiple of "
                     f"--qpx-clk-ratio {args.qpx_clk_ratio}")
    sys_clk_freq = tick_hz // args.qpx_clk_ratio
    soc_kwargs["sys_clk_freq"] = sys_clk_freq

    def make_platform():
        return Platform(max_units, units_cfg)

    # A resource can only be requested once, so this throwaway gets its own.
    conf_soc = SimSoC(platform=make_platform(), **soc_kwargs)

    # ROM.
    if args.rom_init:
        soc_kwargs["integrated_rom_init"] = get_mem_data(args.rom_init,
            data_width = conf_soc.bus.data_width,
            endianness = conf_soc.cpu.endianness
        )

    # RAM / SDRAM.
    ram_boot_address = None
    main_ram_init = []

    def read_sdram_init(path):
        return get_mem_data(path,
            data_width = conf_soc.bus.data_width,
            endianness = conf_soc.cpu.endianness,
            offset     = conf_soc.mem_map["main_ram"]
        )
    shared_sdram_init = None
    if args.sdram_init is not None and "{unit}" not in args.sdram_init:
        shared_sdram_init = read_sdram_init(args.sdram_init)
        ram_boot_address = get_boot_address(args.sdram_init)
    elif args.sdram_init is not None:
        ram_boot_address = get_boot_address(args.sdram_init.format(unit=0))

    if args.integrated_main_ram_size:
        if args.ram_init is not None:
            main_ram_init = get_mem_data(args.ram_init,
                data_width = conf_soc.bus.data_width,
                endianness = conf_soc.cpu.endianness,
                offset     = conf_soc.mem_map["main_ram"]
            )
            if not args.qemu_shared_ram_enabled:
                soc_kwargs["integrated_main_ram_init"] = main_ram_init
            ram_boot_address = get_boot_address(args.ram_init)
    elif args.with_sdram:
        from litedram.modules   import parse_spd_hexdump

        soc_kwargs["sdram_module"]     = args.sdram_module
        soc_kwargs["sdram_data_width"] = int(args.sdram_data_width)
        soc_kwargs["sdram_verbosity"]  = int(args.sdram_verbosity)
        soc_kwargs["min_l2_data_width"] = args.min_l2_data_width
        soc_kwargs["l2_bursting"] = args.l2_bursting
        soc_kwargs["l2_refill_bypass"] = args.l2_refill_bypass
        if args.sdram_from_spd_dump:
            soc_kwargs["sdram_spd_data"] = parse_spd_hexdump(args.sdram_from_spd_dump)

    # Simulation speed reporting.
    if args.sim_speed:
        sim_config.add_module("sim_perf", sim_speed_interfaces, clocks="sys_clk", args={
            "freq_hz"    : sys_clk_freq,
            "interval_s" : args.sim_speed_interval,
            "console"    : sim_speed_console,
        })

    # Units -----------------------------------------------------------------------------------------
    # One port per unit, base plus unit id, so nothing has to be looked up:
    # by default the console of unit i is 2000+i and its host bridge 3000+i.
    JTAG_BASE_PORT             = 44853
    # 100 above JTAG's: with one port per unit, 44854 (upstream's single-unit
    # SWD port) is unit 1's JTAG port.
    SWD_BASE_PORT              = 44953

    units = []
    platform = make_platform()

    # One netlist per variant of unit; every unit of that variant shares it.
    add_qpx_sources(platform, args.qpx_verilog)

    # One clock for every QPX engine, requested once and handed to each unit:
    # the resource can only be requested a single time. What this costs is
    # set by the ratio alone; the value is the system's so the engine runs at
    # the rate its programs are written for.
    qpx_clk = platform.request("qpx_clk", 0)
    sim_config.add_clocker(("qpx_clk", 0), freq_hz=tick_hz)

    # The hub's T=0 line, driven by the one qpx module below; requested here
    # so the net exists before the per-unit loop builds the rest.
    qpx_t0 = platform.request("qpx_t0", 0)

    for i in range(unit_count):
        # QEMU co-simulation bridge.
        if qemu_enabled:
            qemu_add_sim_modules(sim_config, args, parser, i)
        if args.sdram_init is not None and "{unit}" in args.sdram_init:
            unit_sdram_init = read_sdram_init(args.sdram_init.format(unit=i))
        elif shared_sdram_init is not None:
            unit_sdram_init = shared_sdram_init
        else:
            unit_sdram_init = []
        unit = SimSoC(
            platform               = platform,
            unit_index             = i,
            qpx_clk                = qpx_clk,
            qpx_t0                 = qpx_t0,
            qpx_unit               = units_cfg[i],
            qpx_max_units          = max_units,
            sdram_init             = unit_sdram_init,
            with_sdram             = args.with_sdram,
            with_sdram_bist        = args.with_sdram_bist,
            with_ethernet          = args.with_ethernet,
            ethernet_phy_model     = args.ethernet_phy_model,
            ethernet_local_ip      = args.local_ip,
            ethernet_remote_ip     = args.remote_ip,
            with_etherbone         = args.with_etherbone,
            with_uartbone          = with_uartbone,
            with_analyzer          = args.with_analyzer,
            with_i2c               = args.with_i2c,
            with_jtag              = args.with_jtagremote,
            with_swd               = args.with_swdremote,
            with_sdcard            = args.with_sdcard or (args.sdcard_image is not None),
            sdcard_image           = args.sdcard_image,
            with_spi_flash         = args.with_spi_flash,
            with_gpio              = args.with_gpio,
            with_video_framebuffer = args.with_video_framebuffer,
            with_video_terminal    = args.with_video_terminal,
            with_video_colorbars   = args.with_video_colorbars,
            spi_flash_init         = None if args.spi_flash_init is None else get_mem_data(args.spi_flash_init, endianness="big"),
            **soc_kwargs,
        )
        if args.qemu_shared_ram_enabled:
            qemu_add_shared_ram(
                soc        = unit,
                args       = args,
                init_data  = unit_sdram_init,
                data_width = conf_soc.bus.data_width,
                idx        = i,
            )
        sim_config.add_clocker(("sys_clk", i), freq_hz=sys_clk_freq)

        if i == 0 and not (args.uart_tcp or args.uart_pty):
            sim_config.add_module("serial2console", ("serial", i))
            sim_speed_interfaces.append(("serial", i))
            sim_speed_console = True
        else:
            port = args.uart_tcp_port + i
            sim_config.add_module("serial2tcp", ("serial", i), clocks=("sys_clk", i), args={"port": port})
            # PTY (socat started when the simulation runs, stopped on exit).
            if i == 0 and args.uart_pty:
                pty_path = args.uart_pty_path
                uart_pty_cmd = ["socat", f"pty,link={pty_path},raw,echo=0", f"tcp:127.0.0.1:{port},forever,interval=0.1"]

        if with_uartbone:
            sim_config.add_module("serial2tcp", ("uartbone", i), clocks=("sys_clk", i),
                args={"port": args.uartbone_tcp_port + i})

        if args.with_i2c:
            sim_config.add_module("spdeeprom", ("i2c", i), clocks=("sys_clk", i))
        if args.with_jtagremote:
            sim_config.add_module("jtagremote", ("jtag", i), clocks=("sys_clk", i),
                args={"port": JTAG_BASE_PORT + i})
        if args.with_swdremote:
            sim_config.add_module("swdremote", ("swd", i), clocks=("sys_clk", i),
                args={"port": SWD_BASE_PORT + i})

        if args.with_ethernet or args.with_etherbone:
            tap = sim_cfg["units"][str(i)]["tap"]
            # No address: the taps are bridged and the bridge carries it.
            if args.ethernet_phy_model == "sim":
                sim_config.add_module("ethernet", ("eth", i), clocks=("sys_clk", i),
                    args={"interface": tap})
            elif args.ethernet_phy_model == "xgmii":
                sim_config.add_module("xgmii_ethernet", ("xgmii_eth", i), clocks=("sys_clk", i),
                    args={"interface": tap, "ip": args.remote_ip})
            elif args.ethernet_phy_model == "gmii":
                sim_config.add_module("gmii_ethernet", ("gmii_eth", i), clocks=("sys_clk", i),
                    args={"interface": tap, "ip": args.remote_ip})
            else:
                raise ValueError("Unknown Ethernet PHY model: " + args.ethernet_phy_model)

        if args.with_video_framebuffer or args.with_video_terminal or args.with_video_colorbars:
            sim_config.add_module("video", ("vga", i), clocks=("sys_clk", i),
                args={"render_on_vsync": args.video_vsync})

        units.append(unit)

    # One qpx module for the whole system: the T=0 line, every unit's link
    # seam (the state mirror, D_pub commit latency) and every unit's channel
    # seam (the played pulses leave Verilator through a single reader, so
    # the stream is ordered across units; readouts answer D_ro after their
    # arm). tickfirst, so T=0 is coherent before eval at the edge. One
    # control channel routes to the parts inside (doc/QCP.md).
    if hasattr(units[0], "qpx"):
        # The C module reads the system itself; the rest is what was built.
        qpx_args = {"config":   os.path.abspath(args.qpx_config),
                    "segments": max_units,
                    "tick_hz":  tick_hz}
        sim_config.add_module("qpx",
            [("qpx_t0", 0)] +
            [("qpx_link", i) for i in range(unit_count)] +
            [("qpx_chan", i) for i in range(unit_count)],
            clocks=("qpx_clk", 0), tickfirst=True,
            args=qpx_args)

    soc          = units[0]
    extra_units = units[1:]

    if args.qemu_shared_ram_enabled and args.ram_init is not None:
        qemu_add_shared_ram(
            soc        = soc,
            args       = args,
            init_data  = main_ram_init,
            data_width = conf_soc.bus.data_width,
        )
    if ram_boot_address is not None:
        if ram_boot_address == 0:
            ram_boot_address = conf_soc.mem_map["main_ram"]
        soc.add_constant("ROM_BOOT_ADDRESS", ram_boot_address)
        soc.add_constant("ROM_BOOT_DTB_ADDRESS",
            0 if args.rom_boot_dtb is None else int(args.rom_boot_dtb, 0))
    # Build/Run ------------------------------------------------------------------------------------
    qemu_proc = None
    socat_proc = None

    def pre_run_callback(vns):
        nonlocal qemu_proc, socat_proc
        if args.trace:
            generate_gtkw_savefile(builder, vns, args.trace_fst)
        if uart_pty_cmd is not None:
            try:
                socat_proc = subprocess.Popen(uart_pty_cmd)
                print(f"[litex_sim] UART PTY created at: {args.uart_pty_path}")
            except FileNotFoundError:
                print("[litex_sim] ERROR: 'socat' not found. Install socat or disable --uart-pty.")
            except Exception as e:
                print(f"[litex_sim] ERROR: Failed to start socat for UART PTY: {e}")
        if qemu_enabled and not args.qemu_no_run:
            for i in range(unit_count):
                qemu_cmd = qemu_command(builder, units[i], args, i)
                print("[litex_sim] QEMU command: {}".format(" ".join(qemu_cmd)))
                qemu_proc = qemu_spawn_when_bridge_ready(
                    cmd     = qemu_cmd,
                    host    = args.qemu_bind,
                    port    = args.qemu_port + i,
                    timeout = args.qemu_wait_timeout,
                )

    builder = Builder(soc, **parser.builder_argdict)
    try:
        builder.build(build=False, run=False)

        top = Module()
        top.submodules.unit_0 = soc
        for i, unit in enumerate(extra_units, start=1):
            unit.rom.mem.init = soc.rom.mem.init
            unit.finalize()
            setattr(top.submodules, f"unit_{i}", unit)

        if args.sim_debug:
            trace_reset_on = int(float(args.trace_start)) > 0 or int(float(args.trace_end)) > 0
            platform.add_debug(top, reset=1 if trace_reset_on else 0)
        else:
            top.comb += platform.trace.eq(1)

        from litex.gen import LiteXContext
        LiteXContext.top = top

        vsim = os.path.abspath(args.qpx_vsim) if args.qpx_vsim else None

        soc.platform.build(top,
            build_dir        = builder.gateware_dir,
            build_name       = "sim",
            sim_config       = sim_config,
            extra_mods       = [os.path.basename(vsim)] if vsim else None,
            extra_mods_path  = os.path.dirname(vsim) if vsim else "",
            interactive      = not args.non_interactive,
            video            = args.with_video_framebuffer or args.with_video_terminal or args.with_video_colorbars,
            pre_run_callback = pre_run_callback,
            run              = not args.no_compile,
            hierarchical     = args.hierarchical_verilog,
            **parser.toolchain_argdict,
        )
    finally:
        for proc in [qemu_proc, socat_proc]:
            if proc is not None and proc.poll() is None:
                proc.terminate()

if __name__ == "__main__":
    main()
