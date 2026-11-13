/* Copyright (C) 2017 LambdaConcept */

#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>

extern uint64_t sim_time_ps;

double sc_time_stamp()
{
  return (double)sim_time_ps;
}

int g_sim_argc = 0;
char **g_sim_argv = NULL;

extern "C" void litex_sim_init_cmdargs(int argc, char *argv[])
{
  g_sim_argc = argc;
  g_sim_argv = argv;
}

uint64_t save_time = (uint64_t)-1;
uint64_t load_time = 0;

extern "C" void litex_sim_init_runtime(long load_start, long save_start)
{
  save_time = (uint64_t)save_start;
  load_time = (uint64_t)load_start;
  printf("MDEBUG: Save time: %ld, load_time: %ld\n", save_start, load_start);
}

bool *litex_sim_finalized = NULL;

extern "C" void litex_sim_alloc_finalized(int n_units)
{
  litex_sim_finalized = (bool *)calloc(n_units, sizeof(bool));
}

#if defined(__GNUC__) || defined(__clang__)
extern "C" void litex_sim_user_pre_eval(void *vsim, uint64_t time_ps) __attribute__((weak));
extern "C" void litex_sim_user_post_eval(void *vsim, uint64_t time_ps) __attribute__((weak));
extern "C" void litex_sim_user_pre_eval(void *vsim, uint64_t time_ps)
{
  (void)vsim;
  (void)time_ps;
}

extern "C" void litex_sim_user_post_eval(void *vsim, uint64_t time_ps)
{
  (void)vsim;
  (void)time_ps;
}

void litex_sim_call_user_pre_eval(void *vsim, uint64_t time_ps)
{
  litex_sim_user_pre_eval(vsim, time_ps);
}

void litex_sim_call_user_post_eval(void *vsim, uint64_t time_ps)
{
  litex_sim_user_post_eval(vsim, time_ps);
}
#else
void litex_sim_call_user_pre_eval(void *vsim, uint64_t time_ps)
{
  (void)vsim;
  (void)time_ps;
}

void litex_sim_call_user_post_eval(void *vsim, uint64_t time_ps)
{
  (void)vsim;
  (void)time_ps;
}
#endif
