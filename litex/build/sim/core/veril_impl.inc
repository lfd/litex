/* Copyright (C) 2017 LambdaConcept */

#ifndef VSIM_TYPE
#error "VSIM_TYPE must be #defined before including veril_impl.inc"
#endif
#ifndef VSIM_VARIANT
#error "VSIM_VARIANT must be #defined before including veril_impl.inc"
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "verilated.h"

#if VM_TRACE
#ifdef TRACE_FST
#include "verilated_fst_c.h"
#else
#include "verilated_vcd_c.h"
#endif
#endif

#define LITEX_SIM_CAT_(a, b) a##b
#define LITEX_SIM_CAT(a, b) LITEX_SIM_CAT_(a, b)
#define LITEX_SIM_FN(name) LITEX_SIM_CAT(name##_, VSIM_VARIANT)

extern uint64_t sim_time_ps;
extern uint64_t save_time;
extern uint64_t load_time;
extern bool *litex_sim_finalized;
void litex_sim_call_user_pre_eval(void *vsim, uint64_t time_ps);
void litex_sim_call_user_post_eval(void *vsim, uint64_t time_ps);

#if VM_TRACE
#ifdef TRACE_FST
static VerilatedFstC *tfp;
#else
static VerilatedVcdC *tfp;
#endif
static uint64_t tfp_start;
static uint64_t tfp_end;
static uint64_t tfp_timescale_ps = 1;
static VSIM_TYPE *g_sim = nullptr;

static void litex_sim_tracer_flush(void)
{
  if (tfp != nullptr) {
    tfp->flush();
  }
}

static void litex_sim_tracer_close(void)
{
  if (tfp != nullptr) {
    tfp->flush();
    tfp->close();
    delete tfp;
    tfp = nullptr;
    g_sim = nullptr;
  }
}
#endif

#ifdef SAVABLE
static void litex_sim_save_state(void *vsim, const char *filename)
{
  VSIM_TYPE *sim = (VSIM_TYPE *)vsim;
  VerilatedSave vs;
  vs.open(filename);
  vs << sim_time_ps;
  vs << *sim;
  vs.close();
}

static void litex_sim_restore_state(void *vsim, const char *filename)
{
  VSIM_TYPE *sim = (VSIM_TYPE *)vsim;
  VerilatedRestore vr;
  vr.open(filename);
  vr >> sim_time_ps;
  vr >> *sim;
  vr.close();
}
#endif

extern "C" void LITEX_SIM_FN(litex_sim_eval)(void *vsim, uint64_t time_ps)
{
#ifdef SAVABLE
  if (sim_time_ps == load_time && load_time > 0) {
    printf("MDEBUG: Restoring state at time %ld\n", (long)load_time);
    litex_sim_restore_state(vsim, "sim_default.vlt");
  }
  if (sim_time_ps == save_time) {
    printf("MDEBUG: Saving state at time %ld\n", (long)save_time);
    litex_sim_save_state(vsim, "sim_default.vlt");
  }
#endif
  VSIM_TYPE *sim = (VSIM_TYPE *)vsim;
  Verilated::threadContextp(sim->contextp());
  litex_sim_call_user_pre_eval(sim, time_ps);
  sim->eval();
  litex_sim_call_user_post_eval(sim, time_ps);
}

extern "C" void LITEX_SIM_FN(litex_sim_init_tracer)(void *vsim, long start, long end,
                                      const char *timescale, uint64_t timescale_ps)
{
#if VM_TRACE
  VSIM_TYPE *sim = (VSIM_TYPE *)vsim;
  tfp_start = start;
  tfp_end = end >= 0 ? end : UINT64_MAX;
  tfp_timescale_ps = timescale_ps == 0 ? 1 : timescale_ps;
  sim->contextp()->traceEverOn(true);
#ifdef TRACE_FST
  tfp = new VerilatedFstC;
  sim->trace(tfp, 99);
#else
  tfp = new VerilatedVcdC;
  sim->trace(tfp, 99);
#endif
  tfp->set_time_unit(timescale);
  tfp->set_time_resolution(timescale);
#ifdef TRACE_FST
  tfp->open("sim.fst");
#else
  tfp->open("sim.vcd");
#endif
  g_sim = sim;
#else
  (void)vsim;
  (void)start;
  (void)end;
  (void)timescale;
  (void)timescale_ps;
#endif
}

extern "C" void LITEX_SIM_FN(litex_sim_dump)(int unit)
{
  (void)unit;
#if VM_TRACE
  static int last_enabled = 0;
  bool dump_enabled = true;

  if (g_sim != nullptr) {
    dump_enabled = (g_sim->sim_trace != 0);
    if (last_enabled == 0 && dump_enabled) {
      printf("<DUMP ON>");
      fflush(stdout);
    } else if (last_enabled == 1 && !dump_enabled) {
      printf("<DUMP OFF>");
      fflush(stdout);
    }
    last_enabled = (int) dump_enabled;
  }

  if (dump_enabled && tfp != nullptr && tfp_start <= sim_time_ps && sim_time_ps <= tfp_end) {
    tfp->dump((vluint64_t)(sim_time_ps / tfp_timescale_ps));
  }
#endif
}

extern "C" int LITEX_SIM_FN(litex_sim_got_finish)(void *vsim)
{
  VSIM_TYPE *sim = (VSIM_TYPE *)vsim;
  int finished = sim->contextp()->gotFinish();

#if VM_TRACE
  litex_sim_tracer_flush();
#endif

  return finished;
}

extern "C" void LITEX_SIM_FN(litex_sim_finalize)(int unit, void *vsim)
{
  VSIM_TYPE *sim = (VSIM_TYPE *)vsim;

  if (unit < 0 || litex_sim_finalized[unit])
    return;

  litex_sim_finalized[unit] = true;

  if (sim != nullptr)
    sim->final();

#if VM_TRACE
  litex_sim_tracer_close();
#endif
}
