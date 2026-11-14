/* Copyright (C) 2017 LambdaConcept */

#ifndef __VERIL_H_
#define __VERIL_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void litex_sim_init_cmdargs(int argc, char *argv[]);
void litex_sim_init_runtime(long load_start, long save_start);
void litex_sim_alloc_finalized(int n_units);
void litex_sim_init_globals(void);
#if VM_COVERAGE
void litex_sim_coverage_dump(void);
#endif

#ifdef __cplusplus
}
#endif

struct litex_sim_variant_s {
  const char *name;
  void (*init)(int unit, void **out);
  void (*eval)(void *vsim, uint64_t time_ps);
  void (*dump)(int unit);
  int  (*got_finish)(void *vsim);
  void (*finalize)(int unit, void *vsim);
};

extern struct litex_sim_variant_s litex_sim_variants[];
extern int litex_sim_n_variants;

#endif
