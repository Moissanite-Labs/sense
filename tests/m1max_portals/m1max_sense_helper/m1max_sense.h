/*
 * m1max_sense.h - Reusable unprivileged Apple Silicon (M1 Max / T6000) telemetry library
 *
 * Implements verified unprivileged hardware telemetry portals:
 *   - V020: IOReport AMC Stats (GFX/ANE0/CPU fabric & DCS DRAM bytes, DSID Group 0/11/13/16),
 *           GPU Energy (nJ -> mJ/decode & tok/J), GPUPH P-state residency (P6 1296 MHz lock),
 *           and IOHID direct PMU tdie0 (~33 Hz) + 0xff08 float32-in-Q16.16 power rail decoding.
 *   - V011b: Atomic seqlock AppleSMC temperature pair bracketing (A -> B -> A retry on 1 Hz tear).
 *   - V018: Exact Group 13 64 B GPU beat SLC hit-rate correction: 1 - 2 * M_13 / (H_13 + M_13).
 *   - V001: IEEE-754 float32-in-Q16.16 HID event bit-reinterpretation decoder.
 *
 * Strictly internal hardware telemetry only; no microphone, camera, screen, or user input capture.
 */

#ifndef M1MAX_SENSE_H
#define M1MAX_SENSE_H

#include <math.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define M1MAX_GPUPH_MAX_STATES 16
#define M1MAX_SMC_DEFAULT_RETRIES 8

/* Opaque handle owning cached IOReport subscription, AppleSMC connection, and IOHID services. */
typedef struct m1max_sense_ctx m1max_sense_ctx_t;

/* Point-in-time snapshot from IOReport (AMC Stats, Energy Model GPU Energy, GPU Stats GPUPH). */
typedef struct {
    uint64_t cntvct_ticks;       /* ARM CNTVCT_EL0 at snapshot start (24 MHz nominal) */
    uint64_t cntfrq_hz;          /* ARM CNTFRQ_EL0 (24000000 Hz on M1 Max) */
    uint64_t poll_ticks;         /* CNTVCT duration of the IOReportCreateSamples call */

    /* AMC Stats / Perf Counters (cumulative bytes) */
    int64_t gfx_rd_bytes;        /* GFX RD */
    int64_t gfx1_rd_bytes;       /* GFX1 RD */
    int64_t gfx_wr_bytes;        /* GFX WR */
    int64_t gfx1_wr_bytes;       /* GFX1 WR */
    int64_t gfx_dcs_rd_bytes;    /* GFX DCS RD (combined GFX+GFX1 physical DRAM reads) */
    int64_t gfx_dcs_wr_bytes;    /* GFX DCS WR (combined GFX+GFX1 physical DRAM writes) */

    int64_t ane0_rd_bytes;       /* ANE0 RD */
    int64_t ane0_wr_bytes;       /* ANE0 WR */
    int64_t ane0_dcs_rd_bytes;   /* ANE0 DCS RD */
    int64_t ane0_dcs_wr_bytes;   /* ANE0 DCS WR */

    int64_t pcpu0_rd_bytes;      /* PCPU0 RD */
    int64_t pcpu0_wr_bytes;      /* PCPU0 WR */
    int64_t pcpu0_dcs_rd_bytes;  /* PCPU0 DCS RD */
    int64_t pcpu0_dcs_wr_bytes;  /* PCPU0 DCS WR */

    int64_t pcpu1_rd_bytes;      /* PCPU1 RD */
    int64_t pcpu1_wr_bytes;      /* PCPU1 WR */
    int64_t pcpu1_dcs_rd_bytes;  /* PCPU1 DCS RD */
    int64_t pcpu1_dcs_wr_bytes;  /* PCPU1 DCS WR */

    int64_t ecpu_rd_bytes;       /* ECPU RD */
    int64_t ecpu_wr_bytes;       /* ECPU WR */
    int64_t ecpu_dcs_rd_bytes;   /* ECPU DCS RD */
    int64_t ecpu_dcs_wr_bytes;   /* ECPU DCS WR */

    int64_t total_dcs_rd_bytes;  /* DCS RD (all engines combined) */
    int64_t total_dcs_wr_bytes;  /* DCS WR (all engines combined) */

    /* AMC Stats / DSID Group Stats (cumulative event counts) */
    int64_t group0_hits;         /* CPU (PCPU0 + PCPU1 + ECPU) */
    int64_t group0_misses;
    int64_t group11_hits;        /* ANE0 (128 B/count) */
    int64_t group11_misses;
    int64_t group13_hits;        /* AGX GPU (64 B read beats into 128 B SLC lines!) */
    int64_t group13_misses;
    int64_t group16_hits;        /* DISP0 (100% SLC bypass -> always 0) */
    int64_t group16_misses;

    /* Energy Model / GPU Energy (cumulative nanojoules, ~120 Hz / 8 ms hardware cadence) */
    int64_t gpu_energy_nj;

    /* GPU Stats / GPU Performance States / GPUPH (24 MHz residency ticks) */
    int64_t gpuph_off_ticks;     /* OFF / DOWN state ticks */
    int64_t gpuph_p_ticks[M1MAX_GPUPH_MAX_STATES]; /* Index 1..15 = P1..P15; index 0 = OFF */
    int32_t gpuph_state_count;
    int32_t _pad0;
} m1max_ior_snapshot_t;

/* Derived interval metrics between two IOReport snapshots. */
typedef struct {
    double duration_s;
    int64_t gfx_fabric_rd_bytes;
    int64_t gfx_fabric_wr_bytes;
    int64_t gfx_dcs_rd_bytes;
    int64_t gfx_dcs_wr_bytes;
    int64_t ane0_fabric_rd_bytes;
    int64_t ane0_fabric_wr_bytes;
    int64_t ane0_dcs_rd_bytes;
    int64_t ane0_dcs_wr_bytes;
    int64_t cpu_fabric_rd_bytes;
    int64_t cpu_fabric_wr_bytes;
    int64_t cpu_dcs_rd_bytes;
    int64_t cpu_dcs_wr_bytes;
    int64_t total_dcs_rd_bytes;
    int64_t total_dcs_wr_bytes;

    int64_t group11_hits;
    int64_t group11_misses;
    int64_t group13_hits;
    int64_t group13_misses;
    double group13_slc_hit_rate;      /* V018 corrected: 1 - 2*M/(H+M), NAN if H+M==0 */
    double gfx_dcs_slc_hit_rate;      /* Direct bytes cross-check: 1 - DCS_RD/FAB_RD */
    double ane0_dcs_slc_hit_rate;     /* 1 - ANE0_DCS_RD/ANE0_RD */

    int64_t gpu_energy_nj;
    double gpu_avg_watts;
    double gpu_mj_per_decode;
    double gpu_tok_per_joule;

    int64_t gpuph_total_ticks;
    int64_t gpuph_active_ticks;
    int64_t gpuph_p6_ticks;
    double gpuph_active_duty;         /* active / total */
    double gpuph_p6_active_fraction;  /* P6 / active */
    double gpuph_weighted_mhz;        /* Active-weighted frequency from voltage-states9 */
    int32_t gpuph_p6_locked;          /* 1 if active_duty >= 0.85 and p6_active_fraction >= 0.90 */
    int32_t _pad0;
} m1max_ior_delta_t;

/* V011b atomic seqlock SMC pair reading result (A1 -> B -> A2 retry until raw A1 == A2). */
typedef struct {
    float val_a;
    float val_b;
    double diff_b_minus_a;
    uint32_t raw_a_bits;
    uint32_t raw_b_bits;
    int32_t retries;          /* Total attempts taken (1 = clean on first try) */
    int32_t torn_reads;       /* Number of 1 Hz latch tears rejected */
    int32_t ok;               /* 1 on clean seqlock convergence, 0 on error/exhausted */
    int32_t _pad0;
} m1max_smc_pair_t;

/* V020/V001 direct IOHID sensor reading (bypasses SMC 1 Hz cache; decodes float32-in-Q16.16). */
typedef struct {
    double raw_event_val;     /* Raw double from IOHIDEventGetFloatValue */
    double decoded_val;       /* Decoded physical unit (degC, V, or A) */
    uint32_t raw_f32_bits;    /* Reinterpreted IEEE-754 bits if f32-in-Q16.16 applied */
    int32_t was_f32_in_q16;   /* 1 if V001 float32-in-Q16.16 decode was applied */
    int32_t ok;               /* 1 on success, 0 if service unavailable or NULL event */
    int32_t _pad0;
} m1max_hid_sample_t;

/* ---------- Pure-Math Inline Helpers (Portable, Zero Hardware Dependency) ---------- */

/* V018: Exact Group 13 64 B GPU beat SLC hit rate correction: 1 - 2 * M_13 / (H_13 + M_13).
 * Returns NAN when H + M <= 0. */
static inline double m1max_group13_slc_hit_rate(int64_t hits, int64_t misses) {
    if (hits < 0 || misses < 0) return NAN;
    int64_t total = hits + misses;
    if (total <= 0) return NAN;
    return 1.0 - (2.0 * (double)misses) / (double)total;
}

/* V001: Decode macOS 27.2.1 IOHID 0xff08 evType=25 float32-in-Q16.16 value.
 * SMC-backed rails stuff raw IEEE-754 float32 bits into the Q16.16 slot, returning ~14880..16467.
 * Values with |val| <= 1000.0 (non-SMC rails) are already true Q16.16 Volts/Amps. */
static inline double m1max_decode_hid_f32_in_q16(double q16_val, int32_t *was_f32_out, uint32_t *bits_out) {
    if (!isfinite(q16_val)) {
        if (was_f32_out) *was_f32_out = 0;
        if (bits_out) *bits_out = 0;
        return NAN;
    }
    if (fabs(q16_val) > 1000.0) {
        double scaled = q16_val * 65536.0;
        if (scaled >= -2147483648.0 && scaled <= 2147483647.0) {
            int32_t s32 = (int32_t)llround(scaled);
            uint32_t u32 = (uint32_t)s32;
            float f = 0.0f;
            memcpy(&f, &u32, sizeof(f));
            if (was_f32_out) *was_f32_out = 1;
            if (bits_out) *bits_out = u32;
            return (double)f;
        }
    }
    if (was_f32_out) *was_f32_out = 0;
    if (bits_out) *bits_out = 0;
    return q16_val;
}

/* V011: Exact 12-bit SAR ADC Q16 quantization step: floor(code * full_scale / 4095 * 65536) / 65536. */
static inline double m1max_decode_sar12_q16(uint32_t code, double full_scale) {
    if (code > 4095u) return NAN;
    return floor(((double)code * full_scale / 4095.0) * 65536.0) / 65536.0;
}

/* V020: Convert GPU Energy nanojoules to mJ/decode and tok/J. */
static inline double m1max_gpu_mj_per_decode(int64_t delta_nj, int64_t tokens) {
    if (delta_nj < 0 || tokens <= 0) return NAN;
    return ((double)delta_nj / 1e6) / (double)tokens;
}

static inline double m1max_gpu_tok_per_joule(int64_t delta_nj, int64_t tokens) {
    if (delta_nj <= 0 || tokens <= 0) return NAN;
    return (double)tokens / ((double)delta_nj / 1e9);
}

/* ---------- Live Hardware API (Apple Silicon macOS) ---------- */

/* Create and initialize reusable telemetry context (caches IOReport sub, SMC conn, IOHID handles).
 * Returns NULL only on allocation failure; partial subsystems remain safely queryable. */
m1max_sense_ctx_t *m1max_sense_create(void);
void m1max_sense_destroy(m1max_sense_ctx_t *ctx);

/* Read ARM CNTVCT_EL0 / CNTFRQ_EL0 directly. */
uint64_t m1max_read_cntvct(void);
uint64_t m1max_read_cntfrq(void);

/* V020: Capture IOReport AMC Stats + GPU Energy (nJ) + GPUPH residency snapshot (~0.8-2.0 ms).
 * Returns 0 on success, negative error code on failure. */
int m1max_ior_snapshot(m1max_sense_ctx_t *ctx, m1max_ior_snapshot_t *out);

/* Compute interval metrics from two snapshots (tokens >= 1 for mJ/decode & tok/J). */
int m1max_ior_compute_delta(const m1max_ior_snapshot_t *before,
                            const m1max_ior_snapshot_t *after,
                            int64_t tokens,
                            m1max_ior_delta_t *out);

/* V011b: Single AppleSMC float32 key read (returns 0 on success). */
int m1max_smc_read_f32(m1max_sense_ctx_t *ctx, const char key4[5], float *val_out, uint32_t *raw_bits_out);

/* V011b: Atomic seqlock AppleSMC pair read (A1 -> B -> A2; retries on 1 Hz latch tear).
 * Returns 0 on clean seqlock convergence, -1 on SMC read failure, -2 if max_retries exhausted. */
int m1max_smc_read_pair_seqlock(m1max_sense_ctx_t *ctx,
                                const char key_a[5],
                                const char key_b[5],
                                int32_t max_retries,
                                m1max_smc_pair_t *out);

/* V020: Read direct IOHID PMU tdie0 temperature (~33 Hz live ADC, bypasses SMC 1 Hz cache).
 * Returns 0 on success. */
int m1max_hid_read_tdie0(m1max_sense_ctx_t *ctx, m1max_hid_sample_t *out);

/* V001: Read an IOHID 0xff08 evType=25 power rail by 4-char SMC location key (e.g. "VP0b", "VP4l")
 * or Product substring (e.g. "PMU vbuck0", "PMU vldo4"), automatically applying V001 decoding.
 * Returns 0 on success. */
int m1max_hid_read_power_rail(m1max_sense_ctx_t *ctx, const char *key_or_product, m1max_hid_sample_t *out);

#ifdef __cplusplus
}
#endif

#endif /* M1MAX_SENSE_H */
