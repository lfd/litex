#
# This file is part of LiteX.
#
# Copyright (c) 2015-2026 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2017 Pierre-Olivier Vauboin <po@lambdaconcept>
# SPDX-License-Identifier: BSD-2-Clause

import argparse
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from shutil import which

from migen.fhdl.structure import _Fragment
from litex import get_data_mod
from litex.build import tools
from litex.build.generic_platform import *


sim_directory = os.path.abspath(os.path.dirname(__file__))
core_directory = os.path.join(sim_directory, "core")

_trace_timescale_units = {
    "ps" : 1,
    "ns" : 1_000,
    "us" : 1_000_000,
    "ms" : 1_000_000_000,
    "s"  : 1_000_000_000_000,
}


def _parse_trace_timescale(timescale):
    timescale = timescale.strip().lower()
    match = re.fullmatch(r"(1|10|100)(ps|ns|us|ms|s)", timescale)
    if match is None:
        raise ValueError(
            "Trace timescale must be 1/10/100 followed by ps/ns/us/ms/s "
            "(ex: 1ps, 100ps, 1ns)."
        )
    scale, unit = match.groups()
    return timescale, int(scale) * _trace_timescale_units[unit]


def _trace_timescale_arg(timescale):
    try:
        return _parse_trace_timescale(timescale)[0]
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def _validate_trace_timescale(timescale, timescale_ps, sim_config):
    if sim_config is None:
        return
    timebase_ps = sim_config.get_timebase_ps()
    if timebase_ps % timescale_ps:
        raise ValueError(
            "Trace timescale {} cannot represent simulation timebase {}ps; "
            "use a trace timescale that divides the simulation timebase.".format(
                timescale, timebase_ps)
        )


def _normalize_verilator_extra_sources(verilator_extra_sources):
    if verilator_extra_sources is None:
        return []
    if isinstance(verilator_extra_sources, (str, os.PathLike)):
        verilator_extra_sources = [verilator_extra_sources]
    return [os.path.abspath(os.fspath(filename)) for filename in verilator_extra_sources]


def _generate_sim_h(platform):
    content = """\
#ifndef __SIM_CORE_H_
#define __SIM_CORE_H_
#include "pads.h"

#endif /* __SIM_CORE_H_ */
"""
    tools.write_to_file("sim_header.h", content)


def _generate_sim_cpp_struct(name, index, siglist):
    content = "    {\n"
    content += "        struct pad_s *pads = (struct pad_s *)malloc(sizeof(struct pad_s) * {});\n".format(
        len(siglist) + 1)
    for i, (signame, sigbits, sigfname) in enumerate(siglist):
        content += '        pads[{}].name = (char*)"{}"; pads[{}].len = {}; pads[{}].signal = &sim->{};\n'.format(
            i, signame, i, sigbits, i, sigfname)
    content += "        pads[{}].name = NULL; pads[{}].len = 0; pads[{}].signal = NULL;\n".format(
        len(siglist), len(siglist), len(siglist))
    content += '        litex_sim_register_pads(pads, (char*)"{}", unit);\n'.format(name)
    content += "    }\n\n"

    return content


def _generate_unit_args(unit_args):
    if not unit_args:
        return ""
    code = "    switch (unit) {\n"
    for unit, plusargs in sorted(unit_args.items()):
        code += "    case {}:\n".format(unit)
        for plusarg in plusargs:
            code += '        args.push_back("{}");\n'.format(plusarg)
        code += "        break;\n"
    code += "    default:\n        break;\n    }\n"
    return code


def _generate_sim_cpp(platform, variant, trace=False, trace_start=0, trace_end=-1,
        trace_timescale="1ps", trace_timescale_ps=1, load_start=0, save_start=-1, unit_args=None):
    vsim_type = "Vsim_{}".format(variant)
    content = """\
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <vector>
#include "{vsim_type}.h"
#include <verilated.h>
#include "sim_header.h"
#include "veril.h"

extern int g_sim_argc;
extern char **g_sim_argv;

extern "C" void litex_sim_init_runtime(long load_start, long save_start);
#if defined(__GNUC__) || defined(__clang__)
extern "C" void litex_sim_user_init(void *vsim) __attribute__((weak));
extern "C" void litex_sim_user_init(void *vsim)
{{
    (void)vsim;
}}

static void litex_sim_call_user_init(void *vsim)
{{
    litex_sim_user_init(vsim);
}}
#else
static void litex_sim_call_user_init(void *vsim)
{{
    (void)vsim;
}}
#endif
""".format(vsim_type=vsim_type)
    if trace:
        content += """\
extern "C" void litex_sim_init_tracer_{variant}(void *vsim, long start, long end,
                                      const char *timescale, uint64_t timescale_ps);

""".format(variant=variant)
    content += """\
extern "C" void litex_sim_init_{variant}(int unit, void **out)
{{
    char name[16];
    {vsim_type} *sim;

    VerilatedContext *contextp = new VerilatedContext;
    contextp->threads(1);
    std::vector<const char *> args(g_sim_argv, g_sim_argv + g_sim_argc);
{unit_args}    contextp->commandArgs((int)args.size(), args.data());
    snprintf(name, sizeof(name), "TOP%d", unit);
    sim = new {vsim_type}(contextp, name);

    litex_sim_init_runtime({load_start}, {save_start});
""".format(variant=variant, vsim_type=vsim_type, load_start=load_start, save_start=save_start,
           unit_args=_generate_unit_args(unit_args))
    if trace:
        content += """\
    if (unit == 0)
        litex_sim_init_tracer_{variant}(sim, {trace_start}, {trace_end}, "{trace_timescale}", {trace_timescale_ps});

""".format(variant=variant, trace_start=trace_start, trace_end=trace_end,
           trace_timescale=trace_timescale, trace_timescale_ps=trace_timescale_ps)
    for args in platform.sim_requested:
        content += _generate_sim_cpp_struct(*args)

    content += """\
    litex_sim_call_user_init(sim);

    *out = sim;
}
"""
    tools.write_to_file("sim_init_{}.cpp".format(variant), content)


def _generate_sim_veril_driver(variant):
    content = """\
#define VSIM_TYPE Vsim_{variant}
#define VSIM_VARIANT {variant}
#include "Vsim_{variant}.h"
#include "veril_impl.inc"
""".format(variant=variant)
    tools.write_to_file("sim_veril_{}.cpp".format(variant), content)


def _generate_sim_variants(variants):
    content = '#include "veril.h"\n\nextern "C" {\n'
    for variant in variants:
        content += """\
    void litex_sim_init_{variant}(int unit, void **out);
    void litex_sim_eval_{variant}(void *vsim, uint64_t time_ps);
    void litex_sim_dump_{variant}(int unit);
    int litex_sim_got_finish_{variant}(void *vsim);
    void litex_sim_finalize_{variant}(int unit, void *vsim);
""".format(variant=variant)
    content += "}\n\nstruct litex_sim_variant_s litex_sim_variants[] = {\n"
    for variant in variants:
        content += ('    {{ "{variant}", litex_sim_init_{variant}, litex_sim_eval_{variant}, '
                     'litex_sim_dump_{variant}, litex_sim_got_finish_{variant}, '
                     'litex_sim_finalize_{variant} }},\n').format(variant=variant)
    content += "}};\nint litex_sim_n_variants = {};\n".format(len(variants))
    tools.write_to_file("sim_variants.cpp", content)


def _generate_sim_globals(global_pads):
    decls = "".join('static uint8_t g_{0};\n'.format(name) for name in global_pads)
    body = ""
    for name in global_pads:
        body += """\
    {{
        struct pad_s *pads = (struct pad_s *)malloc(sizeof(struct pad_s) * 2);
        pads[0].name = (char*)"{name}"; pads[0].len = 1; pads[0].signal = &g_{name};
        pads[1].name = NULL; pads[1].len = 0; pads[1].signal = NULL;
        litex_sim_register_pads(pads, (char*)"{name}", -1);
    }}
""".format(name=name)
    content = '#include <cstdlib>\n#include "pads.h"\n#include "veril.h"\n\n'
    content += decls + "\n"
    content += 'extern "C" void litex_sim_init_globals(void)\n{\n'
    content += body
    content += "}\n"
    tools.write_to_file("sim_globals.cpp", content)


def _generate_sim_variables(include_paths, extra_mods, extra_mods_path, video,
        verilator_extra_sources=None):
    tapcfg_dir = get_data_mod("misc", "tapcfg").data_location
    include = ""
    for path in include_paths:
        include += "-I" + path + " "
    verilator_extra_sources = verilator_extra_sources or []
    user_cpp_inc_dirs = []
    for filename in verilator_extra_sources:
        include_dir = os.path.dirname(filename)
        if include_dir and include_dir not in user_cpp_inc_dirs:
            user_cpp_inc_dirs.append(include_dir)
    content = """\
SRC_DIR = {}
INC_DIR = {}
TAPCFG_DIRECTORY = {}
USER_CPP_SRCS = {}
USER_CPP_INC_DIRS = {}
{}
""".format(
    core_directory,
    include,
    tapcfg_dir,
    " ".join(verilator_extra_sources),
    " ".join("-I" + path for path in user_cpp_inc_dirs),
    "VIDEO = 1" if video else "")

    if extra_mods:
        if not extra_mods_path:
            raise ValueError("extra_mods_path must be set when extra_mods is used.")
        modlist = " ".join(extra_mods)
        content += "EXTRA_MOD_LIST = " + modlist + "\n"
        content += "EXTRA_MOD_BASE_DIR = " + extra_mods_path + "\n"
        tools.write_to_file(os.path.join(extra_mods_path, "variables.mak"), content)

    tools.write_to_file("variables.mak", content)


def _generate_sim_config(config):
    content = config.get_json()
    tools.write_to_file("sim_config.js", content)


def _build_sim(build_name, variants, variant_cc_srcs, inc_dir_flags, jobs, coverage,
        opt_level="O3", trace=False, trace_fst=False, video=False, savable=False):
    makefile = os.path.join(core_directory, "Makefile")

    make_args = [
        "JOBS={}".format(jobs) if jobs else "",
        "COVERAGE=1" if coverage else "",
        "OPT_LEVEL={}".format(opt_level),
        "TRACE_FST=1" if trace_fst else "",
        "SAVABLE=1" if savable else "",
    ]
    make_args_str = " ".join(arg for arg in make_args if arg)
    vm_trace_define = "-DVM_TRACE={}".format(1 if trace or trace_fst else 0)

    script = []
    script.append("set -e")
    script.append("rm -rf obj_dir/")
    script.append("mkdir -p obj_dir")
    script.append('CFLAGS="$(make --no-print-directory -C . -f {} {} print-cflags)"'.format(
        makefile, make_args_str))
    script.append('LDFLAGS="$(make --no-print-directory -C . -f {} {} print-ldflags)"'.format(
        makefile, make_args_str))
    script.append('VERILATOR_INC="$(verilator --getenv VERILATOR_ROOT)/include"')
    script.append("make -C . -f {} {} modules".format(makefile, make_args_str))

    for variant in variants:
        script.append('mkdir -p "obj_dir/{}"'.format(variant))
        script.append("""\
verilator -Wno-fatal -{opt_level} {cc_srcs} --top-module {build_name}_{variant} \\
    --prefix Vsim_{variant} -Mdir obj_dir/{variant} \\
    -DPRINTF_COND=0 \\
    -CFLAGS "$CFLAGS" \\
    {trace_flag} {trace_fst_flag} {trace_structs_flag} {coverage_flag} \\
    --unroll-count 256 \\
    --output-split 5000 \\
    --output-split-cfuncs 500 \\
    --output-split-ctrace 500 \\
    {inc_dir_flags} \\
    -Wno-BLKANDNBLK \\
    -Wno-WIDTH \\
    -Wno-COMBDLY \\
    -Wno-CASEINCOMPLETE \\
    -Wno-TIMESCALEMOD \\
    {savable_flag} \\
    --relative-includes""".format(
            opt_level        = opt_level,
            cc_srcs          = variant_cc_srcs[variant],
            build_name       = build_name,
            variant          = variant,
            trace_flag       = "--trace" if trace else "",
            trace_fst_flag   = "--trace-fst" if trace_fst else "",
            trace_structs_flag = "--trace-structs" if trace_fst else "",
            coverage_flag    = "--coverage" if coverage else "",
            inc_dir_flags    = inc_dir_flags,
            savable_flag     = "--savable" if savable else "",
        ))
        script.append('make -j{} -C "obj_dir/{}" -f Vsim_{}.mk'.format(
            jobs if jobs else 1, variant, variant))

    for src in ["libdylib", "modules", "pads", "parse", "sim"]:
        script.append('gcc -c $CFLAGS -o "obj_dir/{src}.o" "{core_dir}/{src}.c"'.format(
            src=src, core_dir=core_directory))

    script.append(
        'g++ -std=c++17 $CFLAGS -c -o "obj_dir/veril_shared.o" "{}/veril_shared.cpp"'.format(
            core_directory))
    script.append(
        'g++ -std=c++17 $CFLAGS -c -o "obj_dir/sim_variants.o" "sim_variants.cpp"')
    script.append(
        'g++ -std=c++17 $CFLAGS -c -o "obj_dir/sim_globals.o" "sim_globals.cpp"')

    link_objs = []
    for variant in variants:
        script.append(
            'g++ -std=c++17 $CFLAGS -I"obj_dir/{variant}" -I"$VERILATOR_INC" '
            '-I"$VERILATOR_INC/vltstd" -c -o "obj_dir/sim_init_{variant}.o" '
            '"sim_init_{variant}.cpp"'.format(variant=variant))
        script.append(
            'g++ -std=c++17 {vm_trace} $CFLAGS -I"obj_dir/{variant}" -I"$VERILATOR_INC" '
            '-I"$VERILATOR_INC/vltstd" -c '
            '-o "obj_dir/sim_veril_{variant}.o" "sim_veril_{variant}.cpp"'.format(
                variant=variant, vm_trace=vm_trace_define))
        link_objs.append('"obj_dir/sim_init_{0}.o" "obj_dir/sim_veril_{0}.o"'.format(variant))

    variant_libs = " ".join('"obj_dir/{0}/libVsim_{0}.a"'.format(variant) for variant in variants)
    script.append('g++ -rdynamic -o "obj_dir/Vsim" '
                   '"obj_dir/libdylib.o" "obj_dir/modules.o" "obj_dir/pads.o" '
                   '"obj_dir/parse.o" "obj_dir/sim.o" '
                   '"obj_dir/veril_shared.o" "obj_dir/sim_variants.o" "obj_dir/sim_globals.o" ' +
                   " ".join(link_objs) + " " + variant_libs +
                   ' "obj_dir/{}/libverilated.a" $LDFLAGS'.format(variants[0]))

    build_script_contents = "\n".join(script) + "\n"
    build_script_file = "build_" + build_name + ".sh"
    tools.write_to_file(build_script_file, build_script_contents, force_unix=True)


def _compile_sim(build_name, verbose):
    build_script_file = "build_" + build_name + ".sh"
    p = subprocess.Popen(["bash", build_script_file], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output, _ = p.communicate()
    output = output.decode('utf-8')
    if p.returncode != 0:
        error_messages = []
        for l in output.splitlines():
            if verbose or "error" in l.lower():
                error_messages.append(l)
        raise OSError("Subprocess failed with {}\n{}".format(p.returncode, "\n".join(error_messages)))
    if verbose:
        print(output)


def _run_sim(build_name, as_root=False, interactive=True):
    run_script_contents = "sudo " if as_root else ""
    run_script_contents += "obj_dir/Vsim"
    run_script_file = "run_" + build_name + ".sh"
    tools.write_to_file(run_script_file, run_script_contents, force_unix=True)
    termios_settings = None
    if sys.platform != "win32" and interactive and sys.stdin.isatty():
        import termios
        termios_settings = termios.tcgetattr(sys.stdin.fileno())
    try:
        p = subprocess.Popen(["bash", run_script_file])
        try:
            r = p.wait()
        except KeyboardInterrupt:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            print()
            raise SystemExit(130)
        if r == -signal.SIGINT:
            print()
            raise SystemExit(130)
        if r != 0:
            raise OSError("Subprocess failed")
    finally:
        if termios_settings is not None:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSAFLUSH, termios_settings)


class SimVerilatorToolchain:
    support_mixed_language = False

    def build(self, platform, fragment,
            build_dir        = "build",
            build_name       = "sim",
            variant          = None,
            extra_variants   = None,
            unit_designs     = None,
            global_pads      = None,
            serial           = "console",
            build            = True,
            run              = True,
            build_backend    = None,
            jobs             = None,
            verbose          = True,
            sim_config       = None,
            coverage         = False,
            opt_level        = "O0",
            video            = False,
            trace            = False,
            trace_fst        = False,
            trace_start      = 0,
            trace_end        = -1,
            trace_timescale  = "1ps",
            hierarchical     = False,
            interactive      = True,
            pre_run_callback = None,
            extra_mods       = None,
            extra_mods_path  = "",
            load_start       = 0,
            save_start       = -1,
            verilator_extra_sources = None,
            **kwargs):

        verilator_extra_sources = _normalize_verilator_extra_sources(verilator_extra_sources)

        variants = [(variant or build_name, platform, fragment)]
        variants += list(extra_variants or [])

        # Create build directory
        os.makedirs(build_dir, exist_ok=True)
        cwd = os.getcwd()
        os.chdir(build_dir)
        try:
            if build:
                trace_enabled = trace or trace_fst
                trace_timescale, trace_timescale_ps = _parse_trace_timescale(trace_timescale)
                if trace_enabled:
                    _validate_trace_timescale(trace_timescale, trace_timescale_ps, sim_config)
                savable = (load_start != 0 or save_start != -1)

                v_output = None
                variant_cc_srcs = {}
                variant_outputs = {}
                variant_modules = {}
                for variant_name, variant_platform, variant_fragment in variants:
                    variant_modules[variant_name] = variant_fragment
                    # Finalize design
                    if not isinstance(variant_fragment, _Fragment):
                        variant_fragment = variant_fragment.get_fragment()
                    variant_platform.finalize(variant_fragment)

                    this_output = variant_platform.get_verilog(variant_fragment,
                        name         = "{}_{}".format(build_name, variant_name),
                        hierarchical = hierarchical,
                    )
                    variant_platform.resolve_signals(this_output.ns)
                    v_file = "{}_{}.v".format(build_name, variant_name)
                    variant_outputs[variant_name] = this_output
                    tools.write_to_file(v_file, this_output.main_source)
                    variant_platform.add_source(v_file)

                    if variant_platform is platform:
                        v_output = this_output

                unit_args = {name: {} for name, _, _ in variants}
                for unit, variant_name, unit_platform, unit_module in (unit_designs or [(0, variants[0][0], platform, fragment)]):
                    if unit_module is variant_modules[variant_name]:
                        unit_output = variant_outputs[variant_name]
                    else:
                        unit_fragment = unit_module
                        if not isinstance(unit_fragment, _Fragment):
                            unit_fragment = unit_fragment.get_fragment()
                        unit_platform.finalize(unit_fragment)
                        unit_output = unit_platform.get_verilog(unit_fragment,
                            name         = "{}_{}".format(build_name, variant_name),
                            hierarchical = hierarchical,
                        )
                    os.makedirs("unit_{}".format(unit), exist_ok=True)
                    for filename, content in unit_output.data_files.items():
                        tools.write_to_file("unit_{}/{}".format(unit, filename), content)
                        unit_args[variant_name].setdefault(unit, []).append(
                            "+init_{}=unit_{}/{}".format(Path(filename).stem, unit, filename))

                for variant_name, variant_platform, _ in variants:
                    _generate_sim_cpp(
                        variant_platform,
                        variant_name,
                        unit_args         = unit_args[variant_name],
                        trace             = trace_enabled,
                        trace_start       = trace_start,
                        trace_end         = trace_end,
                        trace_timescale   = trace_timescale,
                        trace_timescale_ps = trace_timescale_ps,
                        load_start        = load_start,
                        save_start        = save_start,
                    )
                    _generate_sim_veril_driver(variant_name)

                    variant_cc_srcs[variant_name] = " ".join(
                        "--cc " + filename for filename, language, library, *copy
                        in variant_platform.sources
                        if Path(filename).suffix not in [".hex", ".init"])

                _generate_sim_h(platform)
                _generate_sim_variants([name for name, _, _ in variants])
                _generate_sim_globals(global_pads or [])

                _generate_sim_variables(platform.verilog_include_paths,
                                        extra_mods,
                                        extra_mods_path,
                                        video,
                                        verilator_extra_sources)

                # Generate sim config
                if sim_config:
                    _generate_sim_config(sim_config)

                # Build
                inc_dir_flags = " ".join(
                    "-I" + path for path in platform.verilog_include_paths)
                _build_sim(
                    build_name      = build_name,
                    variants        = [name for name, _, _ in variants],
                    variant_cc_srcs = variant_cc_srcs,
                    inc_dir_flags   = inc_dir_flags,
                    jobs       = jobs,
                    coverage   = coverage,
                    opt_level  = opt_level,
                    trace      = trace_enabled,
                    trace_fst  = trace_fst,
                    video      = video,
                    savable    = savable,
                )

            # Run
            if run:
                if pre_run_callback is not None:
                    if not build:
                        raise ValueError("pre_run_callback requires build=True (signal namespace is only available after build).")
                    pre_run_callback(v_output.ns)
                if which("verilator") is None:
                    msg = "Unable to find Verilator toolchain, please either:\n"
                    msg += "- Install Verilator.\n"
                    msg += "- Add Verilator toolchain to your $PATH."
                    raise OSError(msg)
                _compile_sim(build_name, verbose)
                run_as_root = False
                if sim_config is not None and (sim_config.has_module("ethernet")
                   or sim_config.has_module("xgmii_ethernet")
                   or sim_config.has_module("gmii_ethernet")):
                    run_as_root = True
                _run_sim(build_name, as_root=run_as_root, interactive=interactive)
        finally:
            os.chdir(cwd)

        if build:
            return v_output.ns

    def add_period_constraint(self, platform, clk, period, keep=True, name=None):
        pass

    def add_false_path_constraint(self, platform, from_, to):
        pass


def verilator_build_args(parser):
    toolchain_group = parser.add_argument_group(title="Verilator toolchain options")
    toolchain_group.add_argument("--jobs",         default=None,        help="Limit the number of compiler jobs.")
    toolchain_group.add_argument("--trace",        action="store_true", help="Enable Tracing.")
    toolchain_group.add_argument("--trace-fst",    action="store_true", help="Enable FST tracing.")
    toolchain_group.add_argument("--trace-start",  default="0",         help="Time to start tracing (ps).")
    toolchain_group.add_argument("--trace-end",    default="-1",        help="Time to end tracing (ps).")
    toolchain_group.add_argument("--trace-timescale", default="1ps", type=_trace_timescale_arg,
                                 help="VCD/FST trace timescale (default: 1ps).")
    toolchain_group.add_argument("--opt-level",    default="O3",        help="Compilation optimization level.")
    toolchain_group.add_argument("--load-start",   default="0",         help="Time to restore simulation state (ps).")
    toolchain_group.add_argument("--save-start",   default="-1",        help="Time to save simulation state (ps).")
    toolchain_group.add_argument("--verilator-extra-source", action="append", default=[],
                                 dest="verilator_extra_sources",
                                 help="Add user C++ source to the Verilator simulation executable.")


def verilator_build_argdict(args):
    return {
        "jobs"        : args.jobs,
        "trace"       : args.trace,
        "trace_fst"   : args.trace_fst,
        "trace_start" : int(float(args.trace_start)),
        "trace_end"   : int(float(args.trace_end)),
        "trace_timescale" : args.trace_timescale,
        "opt_level"   : args.opt_level,
        "load_start"  : int(float(args.load_start)),
        "save_start"  : int(float(args.save_start)),
        "verilator_extra_sources" : args.verilator_extra_sources,
    }
