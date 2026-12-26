/*
 * m1max_sense.mm - Reusable unprivileged Apple Silicon (M1 Max / T6000) telemetry implementation
 *
 * Build shared library:
 *   clang++ -std=c++17 -O2 -Wall -Wextra -Werror -fobjc-arc -shared -fPIC \
 *     -framework Foundation -framework IOKit m1max_sense.mm -o libm1max_sense.dylib
 *
 * Build standalone CLI:
 *   clang++ -std=c++17 -O2 -Wall -Wextra -Werror -fobjc-arc -DM1MAX_SENSE_BUILD_CLI \
 *     -framework Foundation -framework IOKit m1max_sense.mm -o m1max_sense_cli
 */

#include "m1max_sense.h"

#import <CoreFoundation/CoreFoundation.h>
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>

#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Private IOHID SPI declarations (strictly internal physical sensor pages 0xff00 / 0xff08 only). */
typedef struct __IOHIDEventSystemClient *IOHIDEventSystemClientRef;
typedef struct __IOHIDServiceClient *IOHIDServiceClientRef;
typedef struct __IOHIDEvent *IOHIDEventRef;

extern "C" {
extern IOHIDEventSystemClientRef IOHIDEventSystemClientCreate(CFAllocatorRef allocator);
extern int IOHIDEventSystemClientSetMatching(IOHIDEventSystemClientRef client, CFDictionaryRef match);
extern CFArrayRef IOHIDEventSystemClientCopyServices(IOHIDEventSystemClientRef client);
extern CFTypeRef IOHIDServiceClientCopyProperty(IOHIDServiceClientRef service, CFStringRef key);
extern IOHIDEventRef IOHIDServiceClientCopyEvent(IOHIDServiceClientRef service, int64_t type, int32_t options, int64_t timeout);
extern double IOHIDEventGetFloatValue(IOHIDEventRef event, int32_t field);
}

/* libIOReport dynamic function pointers */
typedef CFDictionaryRef (*IORCopyGroupFn)(CFStringRef, CFStringRef, uint64_t, uint64_t, uint64_t);
typedef void (*IORMergeFn)(CFMutableDictionaryRef, CFDictionaryRef, CFTypeRef);
typedef void *(*IORCreateSubFn)(void *, CFMutableDictionaryRef, CFMutableDictionaryRef *, uint64_t, CFTypeRef);
typedef CFDictionaryRef (*IORCreateSamplesFn)(void *, CFMutableDictionaryRef, CFTypeRef);
typedef void (*IORIterateFn)(CFDictionaryRef, int (^)(CFDictionaryRef));
typedef CFStringRef (*IORGetStrFn)(CFDictionaryRef);
typedef int32_t (*IORGetFmtFn)(CFDictionaryRef);
typedef int64_t (*IORSimpleValFn)(CFDictionaryRef, int32_t);
typedef int32_t (*IORStateCountFn)(CFDictionaryRef);
typedef CFStringRef (*IORStateNameFn)(CFDictionaryRef, int32_t);
typedef int64_t (*IORStateResFn)(CFDictionaryRef, int32_t);

/* AppleSMC kernel struct (match AppleSMCUserClient selector 2 ABI) */
typedef struct {
    char major, minor, build, reserved;
    uint16_t release;
} SMCKeyData_vers_t;

typedef struct {
    uint16_t version, length;
    uint32_t cpuPLimit, gpuPLimit, memPLimit;
} SMCKeyData_pLimitData_t;

typedef struct {
    uint32_t dataSize, dataType;
    uint8_t dataAttributes;
} SMCKeyData_keyInfo_t;

typedef struct {
    uint32_t key;
    SMCKeyData_vers_t vers;
    SMCKeyData_pLimitData_t pLimitData;
    SMCKeyData_keyInfo_t keyInfo;
    uint8_t result, status, data8;
    uint32_t data32;
    uint8_t bytes[32];
} SMCKeyData_t;

struct m1max_sense_ctx {
    /* IOReport */
    void *ior_dl;
    IORCreateSamplesFn ior_samples;
    IORIterateFn ior_iterate;
    IORGetStrFn ior_group;
    IORGetStrFn ior_subgroup;
    IORGetStrFn ior_name;
    IORGetFmtFn ior_fmt;
    IORSimpleValFn ior_simple;
    IORStateCountFn ior_st_count;
    IORStateNameFn ior_st_name;
    IORStateResFn ior_st_res;
    void *ior_sub;
    CFMutableDictionaryRef ior_subbed;

    /* AppleSMC */
    io_connect_t smc_conn;
    int smc_ok;

    /* IOHID physical sensors */
    IOHIDEventSystemClientRef hid_temp_client;
    IOHIDServiceClientRef hid_tdie0;
    IOHIDEventSystemClientRef hid_pwr_client;
    CFArrayRef hid_pwr_services;
};

/* Verified M1 Max GPU voltage-states9 active frequencies (MHz) for GPUPH P1..P6 */
static const double kM1MaxGpuFreqMhz[M1MAX_GPUPH_MAX_STATES] = {
    0.0,    /* P0 / OFF */
    388.8,  /* P1 */
    486.0,  /* P2 */
    648.0,  /* P3 */
    777.6,  /* P4 */
    972.0,  /* P5 */
    1296.0, /* P6 */
    1296.0, 1296.0, 1296.0, 1296.0, 1296.0, 1296.0, 1296.0, 1296.0, 1296.0
};

static inline uint32_t str_to_fourcc(const char *s) {
    return ((uint32_t)(uint8_t)s[0] << 24) |
           ((uint32_t)(uint8_t)s[1] << 16) |
           ((uint32_t)(uint8_t)s[2] << 8)  |
           ((uint32_t)(uint8_t)s[3]);
}

extern "C" uint64_t m1max_read_cntvct(void) {
    uint64_t v = 0;
#if defined(__aarch64__)
    __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(v));
#endif
    return v;
}

extern "C" uint64_t m1max_read_cntfrq(void) {
    uint64_t v = 24000000ULL;
#if defined(__aarch64__)
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
#endif
    return v;
}

static int init_ioreport(m1max_sense_ctx_t *ctx) {
    ctx->ior_dl = dlopen("/usr/lib/libIOReport.dylib", RTLD_LAZY);
    if (!ctx->ior_dl) return -1;

    auto copyGroup = reinterpret_cast<IORCopyGroupFn>(dlsym(ctx->ior_dl, "IOReportCopyChannelsInGroup"));
    auto merge = reinterpret_cast<IORMergeFn>(dlsym(ctx->ior_dl, "IOReportMergeChannels"));
    auto createSub = reinterpret_cast<IORCreateSubFn>(dlsym(ctx->ior_dl, "IOReportCreateSubscription"));

    ctx->ior_samples  = reinterpret_cast<IORCreateSamplesFn>(dlsym(ctx->ior_dl, "IOReportCreateSamples"));
    ctx->ior_iterate  = reinterpret_cast<IORIterateFn>(dlsym(ctx->ior_dl, "IOReportIterate"));
    ctx->ior_group    = reinterpret_cast<IORGetStrFn>(dlsym(ctx->ior_dl, "IOReportChannelGetGroup"));
    ctx->ior_subgroup = reinterpret_cast<IORGetStrFn>(dlsym(ctx->ior_dl, "IOReportChannelGetSubGroup"));
    ctx->ior_name     = reinterpret_cast<IORGetStrFn>(dlsym(ctx->ior_dl, "IOReportChannelGetChannelName"));
    ctx->ior_fmt      = reinterpret_cast<IORGetFmtFn>(dlsym(ctx->ior_dl, "IOReportChannelGetFormat"));
    ctx->ior_simple   = reinterpret_cast<IORSimpleValFn>(dlsym(ctx->ior_dl, "IOReportSimpleGetIntegerValue"));
    ctx->ior_st_count = reinterpret_cast<IORStateCountFn>(dlsym(ctx->ior_dl, "IOReportStateGetCount"));
    ctx->ior_st_name  = reinterpret_cast<IORStateNameFn>(dlsym(ctx->ior_dl, "IOReportStateGetNameForIndex"));
    ctx->ior_st_res   = reinterpret_cast<IORStateResFn>(dlsym(ctx->ior_dl, "IOReportStateGetResidency"));

    if (!copyGroup || !merge || !createSub || !ctx->ior_samples || !ctx->ior_iterate ||
        !ctx->ior_group || !ctx->ior_name || !ctx->ior_simple || !ctx->ior_st_count ||
        !ctx->ior_st_name || !ctx->ior_st_res) {
        return -2;
    }

    /* Subscribe ONLY to minimal high-signal groups for >= 1 kHz poll capability */
    CFDictionaryRef g_amc = copyGroup(CFSTR("AMC Stats"), NULL, 0, 0, 0);
    CFDictionaryRef g_gpu = copyGroup(CFSTR("GPU Stats"), CFSTR("GPU Performance States"), 0, 0, 0);
    CFDictionaryRef g_em  = copyGroup(CFSTR("Energy Model"), NULL, 0, 0, 0);
    if (!g_amc) {
        if (g_gpu) CFRelease(g_gpu);
        if (g_em) CFRelease(g_em);
        return -3;
    }

    CFMutableDictionaryRef merged = CFDictionaryCreateMutableCopy(kCFAllocatorDefault, 0, g_amc);
    if (g_gpu) merge(merged, g_gpu, NULL);
    if (g_em) merge(merged, g_em, NULL);
    CFRelease(g_amc);
    if (g_gpu) CFRelease(g_gpu);
    if (g_em) CFRelease(g_em);

    ctx->ior_sub = createSub(NULL, merged, &ctx->ior_subbed, 0, NULL);
    CFRelease(merged);
    if (!ctx->ior_sub || !ctx->ior_subbed) return -4;
    return 0;
}

static void init_smc(m1max_sense_ctx_t *ctx) {
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMC"));
    if (!svc) return;
    io_connect_t conn = 0;
    kern_return_t kr = IOServiceOpen(svc, mach_task_self(), 0, &conn);
    IOObjectRelease(svc);
    if (kr != KERN_SUCCESS) return;

    /* Verify #KEY info read succeeds before marking SMC ready */
    SMCKeyData_t in = {}, out = {};
    size_t osz = sizeof(out);
    in.key = str_to_fourcc("#KEY");
    in.data8 = 9; /* kSMCGetKeyInfo */
    kr = IOConnectCallStructMethod(conn, 2, &in, sizeof(in), &out, &osz);
    if (kr == KERN_SUCCESS && out.result == 0 && out.keyInfo.dataSize > 0) {
        ctx->smc_conn = conn;
        ctx->smc_ok = 1;
    } else {
        IOServiceClose(conn);
    }
}

static void init_hid(m1max_sense_ctx_t *ctx) {
    @autoreleasepool {
        /* 1. Temperature sensor page 0xff00 / usage 5 -> cache PMU tdie0 */
        ctx->hid_temp_client = IOHIDEventSystemClientCreate(kCFAllocatorDefault);
        if (ctx->hid_temp_client) {
            NSDictionary *m = @{@"PrimaryUsagePage": @(0xff00), @"PrimaryUsage": @(5)};
            IOHIDEventSystemClientSetMatching(ctx->hid_temp_client, (__bridge CFDictionaryRef)m);
            CFArrayRef svcs = IOHIDEventSystemClientCopyServices(ctx->hid_temp_client);
            for (CFIndex i = 0; svcs && i < CFArrayGetCount(svcs); i++) {
                IOHIDServiceClientRef s = (IOHIDServiceClientRef)CFArrayGetValueAtIndex(svcs, i);
                CFTypeRef pr = IOHIDServiceClientCopyProperty(s, CFSTR("Product"));
                if (pr && CFGetTypeID(pr) == CFStringGetTypeID()) {
                    NSString *name = (__bridge NSString *)pr;
                    if ([name isEqualToString:@"PMU tdie0"]) {
                        ctx->hid_tdie0 = s;
                        CFRetain(ctx->hid_tdie0);
                        CFRelease(pr);
                        break;
                    }
                }
                if (pr) CFRelease(pr);
            }
            if (svcs) CFRelease(svcs);
        }

        /* 2. Power/Voltage/Current sensor page 0xff08 -> cache service array */
        ctx->hid_pwr_client = IOHIDEventSystemClientCreate(kCFAllocatorDefault);
        if (ctx->hid_pwr_client) {
            NSDictionary *m = @{@"PrimaryUsagePage": @(0xff08)};
            IOHIDEventSystemClientSetMatching(ctx->hid_pwr_client, (__bridge CFDictionaryRef)m);
            ctx->hid_pwr_services = IOHIDEventSystemClientCopyServices(ctx->hid_pwr_client);
        }
    }
}

extern "C" m1max_sense_ctx_t *m1max_sense_create(void) {
    m1max_sense_ctx_t *ctx = (m1max_sense_ctx_t *)calloc(1, sizeof(m1max_sense_ctx_t));
    if (!ctx) return NULL;
    (void)init_ioreport(ctx);
    init_smc(ctx);
    init_hid(ctx);
    return ctx;
}

extern "C" void m1max_sense_destroy(m1max_sense_ctx_t *ctx) {
    if (!ctx) return;
    if (ctx->hid_tdie0) CFRelease(ctx->hid_tdie0);
    if (ctx->hid_temp_client) CFRelease(ctx->hid_temp_client);
    if (ctx->hid_pwr_services) CFRelease(ctx->hid_pwr_services);
    if (ctx->hid_pwr_client) CFRelease(ctx->hid_pwr_client);
    if (ctx->smc_ok && ctx->smc_conn) IOServiceClose(ctx->smc_conn);
    if (ctx->ior_subbed) CFRelease(ctx->ior_subbed);
    if (ctx->ior_sub) CFRelease((CFTypeRef)ctx->ior_sub);
    if (ctx->ior_dl) dlclose(ctx->ior_dl);
    free(ctx);
}

extern "C" int m1max_ior_snapshot(m1max_sense_ctx_t *ctx, m1max_ior_snapshot_t *out) {
    if (!ctx || !out || !ctx->ior_sub || !ctx->ior_subbed || !ctx->ior_samples) return -1;
    memset(out, 0, sizeof(*out));

    uint64_t t0 = m1max_read_cntvct();
    CFDictionaryRef samp = ctx->ior_samples(ctx->ior_sub, ctx->ior_subbed, NULL);
    uint64_t t1 = m1max_read_cntvct();
    if (!samp) return -2;

    out->cntvct_ticks = t0;
    out->cntfrq_hz = m1max_read_cntfrq();
    out->poll_ticks = t1 - t0;

    m1max_ior_snapshot_t *dst = out;
    m1max_sense_ctx_t *c = ctx;

    ctx->ior_iterate(samp, ^int(CFDictionaryRef ch) {
        CFStringRef g_cf = c->ior_group(ch);
        CFStringRef n_cf = c->ior_name(ch);
        if (!g_cf || !n_cf) return 0;

        char gbuf[48] = {0};
        char nbuf[64] = {0};
        if (!CFStringGetCString(g_cf, gbuf, sizeof(gbuf), kCFStringEncodingUTF8)) return 0;
        if (!CFStringGetCString(n_cf, nbuf, sizeof(nbuf), kCFStringEncodingUTF8)) return 0;

        if (strcmp(gbuf, "AMC Stats") == 0) {
            int64_t v = c->ior_simple(ch, 0);
            if (strcmp(nbuf, "GFX RD") == 0) dst->gfx_rd_bytes = v;
            else if (strcmp(nbuf, "GFX1 RD") == 0) dst->gfx1_rd_bytes = v;
            else if (strcmp(nbuf, "GFX WR") == 0) dst->gfx_wr_bytes = v;
            else if (strcmp(nbuf, "GFX1 WR") == 0) dst->gfx1_wr_bytes = v;
            else if (strcmp(nbuf, "GFX DCS RD") == 0) dst->gfx_dcs_rd_bytes = v;
            else if (strcmp(nbuf, "GFX DCS WR") == 0) dst->gfx_dcs_wr_bytes = v;
            else if (strcmp(nbuf, "ANE0 RD") == 0) dst->ane0_rd_bytes = v;
            else if (strcmp(nbuf, "ANE0 WR") == 0) dst->ane0_wr_bytes = v;
            else if (strcmp(nbuf, "ANE0 DCS RD") == 0) dst->ane0_dcs_rd_bytes = v;
            else if (strcmp(nbuf, "ANE0 DCS WR") == 0) dst->ane0_dcs_wr_bytes = v;
            else if (strcmp(nbuf, "PCPU0 RD") == 0) dst->pcpu0_rd_bytes = v;
            else if (strcmp(nbuf, "PCPU0 WR") == 0) dst->pcpu0_wr_bytes = v;
            else if (strcmp(nbuf, "PCPU0 DCS RD") == 0) dst->pcpu0_dcs_rd_bytes = v;
            else if (strcmp(nbuf, "PCPU0 DCS WR") == 0) dst->pcpu0_dcs_wr_bytes = v;
            else if (strcmp(nbuf, "PCPU1 RD") == 0) dst->pcpu1_rd_bytes = v;
            else if (strcmp(nbuf, "PCPU1 WR") == 0) dst->pcpu1_wr_bytes = v;
            else if (strcmp(nbuf, "PCPU1 DCS RD") == 0) dst->pcpu1_dcs_rd_bytes = v;
            else if (strcmp(nbuf, "PCPU1 DCS WR") == 0) dst->pcpu1_dcs_wr_bytes = v;
            else if (strcmp(nbuf, "ECPU RD") == 0) dst->ecpu_rd_bytes = v;
            else if (strcmp(nbuf, "ECPU WR") == 0) dst->ecpu_wr_bytes = v;
            else if (strcmp(nbuf, "ECPU DCS RD") == 0) dst->ecpu_dcs_rd_bytes = v;
            else if (strcmp(nbuf, "ECPU DCS WR") == 0) dst->ecpu_dcs_wr_bytes = v;
            else if (strcmp(nbuf, "DCS RD") == 0) dst->total_dcs_rd_bytes = v;
            else if (strcmp(nbuf, "DCS WR") == 0) dst->total_dcs_wr_bytes = v;
            else if (strcmp(nbuf, "Group 0 Hits") == 0) dst->group0_hits = v;
            else if (strcmp(nbuf, "Group 0 Misses") == 0) dst->group0_misses = v;
            else if (strcmp(nbuf, "Group 11 Hits") == 0) dst->group11_hits = v;
            else if (strcmp(nbuf, "Group 11 Misses") == 0) dst->group11_misses = v;
            else if (strcmp(nbuf, "Group 13 Hits") == 0) dst->group13_hits = v;
            else if (strcmp(nbuf, "Group 13 Misses") == 0) dst->group13_misses = v;
            else if (strcmp(nbuf, "Group 16 Hits") == 0) dst->group16_hits = v;
            else if (strcmp(nbuf, "Group 16 Misses") == 0) dst->group16_misses = v;
        } else if (strcmp(gbuf, "Energy Model") == 0) {
            if (strcmp(nbuf, "GPU Energy") == 0) {
                dst->gpu_energy_nj = c->ior_simple(ch, 0);
            }
        } else if (strcmp(gbuf, "GPU Stats") == 0 && strcmp(nbuf, "GPUPH") == 0) {
            int32_t cnt = c->ior_st_count(ch);
            dst->gpuph_state_count = cnt;
            for (int32_t i = 0; i < cnt; i++) {
                int64_t r = c->ior_st_res(ch, i);
                CFStringRef sn = c->ior_st_name(ch, i);
                char sbuf[32] = {0};
                if (sn) CFStringGetCString(sn, sbuf, sizeof(sbuf), kCFStringEncodingUTF8);
                if (strcmp(sbuf, "OFF") == 0 || strcmp(sbuf, "IDLE") == 0 || strcmp(sbuf, "DOWN") == 0) {
                    dst->gpuph_off_ticks += r;
                    dst->gpuph_p_ticks[0] += r;
                } else if (sbuf[0] == 'P' && sbuf[1] >= '1' && sbuf[1] <= '9') {
                    long pnum = strtol(sbuf + 1, NULL, 10);
                    if (pnum >= 1 && pnum < M1MAX_GPUPH_MAX_STATES) {
                        dst->gpuph_p_ticks[pnum] += r;
                    }
                } else if (i > 0 && i < M1MAX_GPUPH_MAX_STATES) {
                    dst->gpuph_p_ticks[i] += r;
                }
            }
        }
        return 0;
    });

    CFRelease(samp);
    return 0;
}

extern "C" int m1max_ior_compute_delta(const m1max_ior_snapshot_t *before,
                                       const m1max_ior_snapshot_t *after,
                                       int64_t tokens,
                                       m1max_ior_delta_t *out) {
    if (!before || !after || !out) return -1;
    memset(out, 0, sizeof(*out));

    double freq = (after->cntfrq_hz > 0) ? (double)after->cntfrq_hz : 24000000.0;
    out->duration_s = (after->cntvct_ticks >= before->cntvct_ticks)
                          ? (double)(after->cntvct_ticks - before->cntvct_ticks) / freq
                          : 0.0;

    out->gfx_fabric_rd_bytes = (after->gfx_rd_bytes - before->gfx_rd_bytes) +
                               (after->gfx1_rd_bytes - before->gfx1_rd_bytes);
    out->gfx_fabric_wr_bytes = (after->gfx_wr_bytes - before->gfx_wr_bytes) +
                               (after->gfx1_wr_bytes - before->gfx1_wr_bytes);
    out->gfx_dcs_rd_bytes = after->gfx_dcs_rd_bytes - before->gfx_dcs_rd_bytes;
    out->gfx_dcs_wr_bytes = after->gfx_dcs_wr_bytes - before->gfx_dcs_wr_bytes;

    out->ane0_fabric_rd_bytes = after->ane0_rd_bytes - before->ane0_rd_bytes;
    out->ane0_fabric_wr_bytes = after->ane0_wr_bytes - before->ane0_wr_bytes;
    out->ane0_dcs_rd_bytes = after->ane0_dcs_rd_bytes - before->ane0_dcs_rd_bytes;
    out->ane0_dcs_wr_bytes = after->ane0_dcs_wr_bytes - before->ane0_dcs_wr_bytes;

    out->cpu_fabric_rd_bytes = (after->pcpu0_rd_bytes - before->pcpu0_rd_bytes) +
                               (after->pcpu1_rd_bytes - before->pcpu1_rd_bytes) +
                               (after->ecpu_rd_bytes - before->ecpu_rd_bytes);
    out->cpu_fabric_wr_bytes = (after->pcpu0_wr_bytes - before->pcpu0_wr_bytes) +
                               (after->pcpu1_wr_bytes - before->pcpu1_wr_bytes) +
                               (after->ecpu_wr_bytes - before->ecpu_wr_bytes);
    out->cpu_dcs_rd_bytes = (after->pcpu0_dcs_rd_bytes - before->pcpu0_dcs_rd_bytes) +
                            (after->pcpu1_dcs_rd_bytes - before->pcpu1_dcs_rd_bytes) +
                            (after->ecpu_dcs_rd_bytes - before->ecpu_dcs_rd_bytes);
    out->cpu_dcs_wr_bytes = (after->pcpu0_dcs_wr_bytes - before->pcpu0_dcs_wr_bytes) +
                            (after->pcpu1_dcs_wr_bytes - before->pcpu1_dcs_wr_bytes) +
                            (after->ecpu_dcs_wr_bytes - before->ecpu_dcs_wr_bytes);

    out->total_dcs_rd_bytes = after->total_dcs_rd_bytes - before->total_dcs_rd_bytes;
    out->total_dcs_wr_bytes = after->total_dcs_wr_bytes - before->total_dcs_wr_bytes;

    out->group11_hits = after->group11_hits - before->group11_hits;
    out->group11_misses = after->group11_misses - before->group11_misses;
    out->group13_hits = after->group13_hits - before->group13_hits;
    out->group13_misses = after->group13_misses - before->group13_misses;

    out->group13_slc_hit_rate = m1max_group13_slc_hit_rate(out->group13_hits, out->group13_misses);
    out->gfx_dcs_slc_hit_rate = (out->gfx_fabric_rd_bytes > 0)
                                    ? (1.0 - (double)out->gfx_dcs_rd_bytes / (double)out->gfx_fabric_rd_bytes)
                                    : NAN;
    out->ane0_dcs_slc_hit_rate = (out->ane0_fabric_rd_bytes > 0)
                                     ? (1.0 - (double)out->ane0_dcs_rd_bytes / (double)out->ane0_fabric_rd_bytes)
                                     : NAN;

    out->gpu_energy_nj = after->gpu_energy_nj - before->gpu_energy_nj;
    out->gpu_avg_watts = (out->duration_s > 0.0) ? ((double)out->gpu_energy_nj / 1e9) / out->duration_s : NAN;
    out->gpu_mj_per_decode = m1max_gpu_mj_per_decode(out->gpu_energy_nj, tokens);
    out->gpu_tok_per_joule = m1max_gpu_tok_per_joule(out->gpu_energy_nj, tokens);

    int64_t off_dt = after->gpuph_off_ticks - before->gpuph_off_ticks;
    int64_t act_dt = 0;
    double wfreq = 0.0;
    for (int i = 1; i < M1MAX_GPUPH_MAX_STATES; i++) {
        int64_t d = after->gpuph_p_ticks[i] - before->gpuph_p_ticks[i];
        if (d > 0) {
            act_dt += d;
            wfreq += (double)d * kM1MaxGpuFreqMhz[i];
        }
    }
    int64_t p6_dt = after->gpuph_p_ticks[6] - before->gpuph_p_ticks[6];
    int64_t tot_dt = ((off_dt > 0) ? off_dt : 0) + act_dt;

    out->gpuph_total_ticks = tot_dt;
    out->gpuph_active_ticks = act_dt;
    out->gpuph_p6_ticks = (p6_dt > 0) ? p6_dt : 0;
    out->gpuph_active_duty = (tot_dt > 0) ? ((double)act_dt / (double)tot_dt) : NAN;
    out->gpuph_p6_active_fraction = (act_dt > 0) ? ((double)out->gpuph_p6_ticks / (double)act_dt) : NAN;
    out->gpuph_weighted_mhz = (act_dt > 0) ? (wfreq / (double)act_dt) : 0.0;
    out->gpuph_p6_locked = (isfinite(out->gpuph_active_duty) &&
                            isfinite(out->gpuph_p6_active_fraction) &&
                            out->gpuph_active_duty >= 0.85 &&
                            out->gpuph_p6_active_fraction >= 0.90) ? 1 : 0;
    return 0;
}

extern "C" int m1max_smc_read_f32(m1max_sense_ctx_t *ctx, const char key4[5], float *val_out, uint32_t *raw_bits_out) {
    if (!ctx || !ctx->smc_ok || !key4 || strlen(key4) != 4 || !val_out) return -1;
    SMCKeyData_t in = {}, out = {};
    size_t osz = sizeof(out);
    in.key = str_to_fourcc(key4);
    in.keyInfo.dataSize = 4;
    in.data8 = 5; /* kSMCReadKey */
    kern_return_t kr = IOConnectCallStructMethod(ctx->smc_conn, 2, &in, sizeof(in), &out, &osz);
    if (kr != KERN_SUCCESS || out.result != 0) return -2;

    uint32_t bits = (uint32_t)out.bytes[0] |
                    ((uint32_t)out.bytes[1] << 8) |
                    ((uint32_t)out.bytes[2] << 16) |
                    ((uint32_t)out.bytes[3] << 24);
    float fv = 0.0f;
    memcpy(&fv, &bits, sizeof(fv));
    *val_out = fv;
    if (raw_bits_out) *raw_bits_out = bits;
    return 0;
}

extern "C" int m1max_smc_read_pair_seqlock(m1max_sense_ctx_t *ctx,
                                           const char key_a[5],
                                           const char key_b[5],
                                           int32_t max_retries,
                                           m1max_smc_pair_t *out) {
    if (!ctx || !ctx->smc_ok || !key_a || !key_b || !out) return -1;
    memset(out, 0, sizeof(*out));
    if (max_retries <= 0) max_retries = M1MAX_SMC_DEFAULT_RETRIES;

    for (int32_t attempt = 1; attempt <= max_retries; attempt++) {
        float a1 = 0.0f, b = 0.0f, a2 = 0.0f;
        uint32_t ua1 = 0, ub = 0, ua2 = 0;
        if (m1max_smc_read_f32(ctx, key_a, &a1, &ua1) != 0) return -1;
        if (m1max_smc_read_f32(ctx, key_b, &b, &ub) != 0) return -1;
        if (m1max_smc_read_f32(ctx, key_a, &a2, &ua2) != 0) return -1;

        out->retries = attempt;
        if (ua1 == ua2) {
            out->val_a = a1;
            out->val_b = b;
            out->diff_b_minus_a = (double)b - (double)a1;
            out->raw_a_bits = ua1;
            out->raw_b_bits = ub;
            out->ok = 1;
            return 0;
        }
        out->torn_reads++;
    }
    return -2;
}

extern "C" int m1max_hid_read_tdie0(m1max_sense_ctx_t *ctx, m1max_hid_sample_t *out) {
    if (!ctx || !out) return -1;
    memset(out, 0, sizeof(*out));
    out->raw_event_val = NAN;
    out->decoded_val = NAN;
    if (!ctx->hid_tdie0) return -2;

    IOHIDEventRef ev = IOHIDServiceClientCopyEvent(ctx->hid_tdie0, 15, 0, 0);
    if (!ev) return -3;
    double v = IOHIDEventGetFloatValue(ev, (15 << 16));
    CFRelease(ev);

    out->raw_event_val = v;
    out->decoded_val = v;
    out->ok = isfinite(v) ? 1 : 0;
    return out->ok ? 0 : -4;
}

extern "C" int m1max_hid_read_power_rail(m1max_sense_ctx_t *ctx, const char *key_or_product, m1max_hid_sample_t *out) {
    if (!ctx || !key_or_product || !out) return -1;
    memset(out, 0, sizeof(*out));
    out->raw_event_val = NAN;
    out->decoded_val = NAN;
    if (!ctx->hid_pwr_services) return -2;

    int match_loc = (strlen(key_or_product) == 4) ? 1 : 0;
    uint32_t want_loc = match_loc ? str_to_fourcc(key_or_product) : 0;
    IOHIDServiceClientRef target = NULL;

    @autoreleasepool {
        CFIndex n = CFArrayGetCount(ctx->hid_pwr_services);
        for (CFIndex i = 0; i < n; i++) {
            IOHIDServiceClientRef s = (IOHIDServiceClientRef)CFArrayGetValueAtIndex(ctx->hid_pwr_services, i);
            if (match_loc) {
                CFTypeRef lp = IOHIDServiceClientCopyProperty(s, CFSTR("LocationID"));
                uint32_t loc = 0;
                if (lp && CFGetTypeID(lp) == CFNumberGetTypeID()) {
                    NSNumber *num = (__bridge NSNumber *)lp;
                    loc = [num unsignedIntValue];
                }
                if (lp) CFRelease(lp);
                if (loc == want_loc) {
                    target = s;
                    break;
                }
            }
            CFTypeRef pr = IOHIDServiceClientCopyProperty(s, CFSTR("Product"));
            if (pr && CFGetTypeID(pr) == CFStringGetTypeID()) {
                NSString *name = (__bridge NSString *)pr;
                if ([name isEqualToString:[NSString stringWithUTF8String:key_or_product]]) {
                    target = s;
                    CFRelease(pr);
                    break;
                }
            }
            if (pr) CFRelease(pr);
        }
    }

    if (!target) return -3;
    IOHIDEventRef ev = IOHIDServiceClientCopyEvent(target, 25, 0, 0);
    if (!ev) return -4;
    double raw = IOHIDEventGetFloatValue(ev, (25 << 16));
    CFRelease(ev);

    out->raw_event_val = raw;
    out->decoded_val = m1max_decode_hid_f32_in_q16(raw, &out->was_f32_in_q16, &out->raw_f32_bits);
    out->ok = isfinite(out->decoded_val) ? 1 : 0;
    return out->ok ? 0 : -5;
}

#ifdef M1MAX_SENSE_BUILD_CLI

static void print_json_double(double v) {
    if (isfinite(v)) printf("%.9g", v);
    else printf("null");
}

static void print_delta_json(const m1max_ior_delta_t *d, int64_t tokens) {
    printf("{\n");
    printf("  \"duration_s\": %.6f,\n", d->duration_s);
    printf("  \"tokens\": %lld,\n", (long long)tokens);
    printf("  \"gfx_fabric_rd_bytes\": %lld,\n", (long long)d->gfx_fabric_rd_bytes);
    printf("  \"gfx_fabric_wr_bytes\": %lld,\n", (long long)d->gfx_fabric_wr_bytes);
    printf("  \"gfx_dcs_rd_bytes\": %lld,\n", (long long)d->gfx_dcs_rd_bytes);
    printf("  \"gfx_dcs_wr_bytes\": %lld,\n", (long long)d->gfx_dcs_wr_bytes);
    printf("  \"ane0_fabric_rd_bytes\": %lld,\n", (long long)d->ane0_fabric_rd_bytes);
    printf("  \"ane0_fabric_wr_bytes\": %lld,\n", (long long)d->ane0_fabric_wr_bytes);
    printf("  \"ane0_dcs_rd_bytes\": %lld,\n", (long long)d->ane0_dcs_rd_bytes);
    printf("  \"ane0_dcs_wr_bytes\": %lld,\n", (long long)d->ane0_dcs_wr_bytes);
    printf("  \"cpu_fabric_rd_bytes\": %lld,\n", (long long)d->cpu_fabric_rd_bytes);
    printf("  \"cpu_fabric_wr_bytes\": %lld,\n", (long long)d->cpu_fabric_wr_bytes);
    printf("  \"cpu_dcs_rd_bytes\": %lld,\n", (long long)d->cpu_dcs_rd_bytes);
    printf("  \"cpu_dcs_wr_bytes\": %lld,\n", (long long)d->cpu_dcs_wr_bytes);
    printf("  \"total_dcs_rd_bytes\": %lld,\n", (long long)d->total_dcs_rd_bytes);
    printf("  \"total_dcs_wr_bytes\": %lld,\n", (long long)d->total_dcs_wr_bytes);
    printf("  \"group11_hits\": %lld,\n", (long long)d->group11_hits);
    printf("  \"group11_misses\": %lld,\n", (long long)d->group11_misses);
    printf("  \"group13_hits\": %lld,\n", (long long)d->group13_hits);
    printf("  \"group13_misses\": %lld,\n", (long long)d->group13_misses);
    printf("  \"group13_slc_hit_rate\": "); print_json_double(d->group13_slc_hit_rate); printf(",\n");
    printf("  \"gfx_dcs_slc_hit_rate\": "); print_json_double(d->gfx_dcs_slc_hit_rate); printf(",\n");
    printf("  \"ane0_dcs_slc_hit_rate\": "); print_json_double(d->ane0_dcs_slc_hit_rate); printf(",\n");
    printf("  \"gpu_energy_nj\": %lld,\n", (long long)d->gpu_energy_nj);
    printf("  \"gpu_avg_watts\": "); print_json_double(d->gpu_avg_watts); printf(",\n");
    printf("  \"gpu_mj_per_decode\": "); print_json_double(d->gpu_mj_per_decode); printf(",\n");
    printf("  \"gpu_tok_per_joule\": "); print_json_double(d->gpu_tok_per_joule); printf(",\n");
    printf("  \"gpuph_total_ticks\": %lld,\n", (long long)d->gpuph_total_ticks);
    printf("  \"gpuph_active_ticks\": %lld,\n", (long long)d->gpuph_active_ticks);
    printf("  \"gpuph_p6_ticks\": %lld,\n", (long long)d->gpuph_p6_ticks);
    printf("  \"gpuph_active_duty\": "); print_json_double(d->gpuph_active_duty); printf(",\n");
    printf("  \"gpuph_p6_active_fraction\": "); print_json_double(d->gpuph_p6_active_fraction); printf(",\n");
    printf("  \"gpuph_weighted_mhz\": "); print_json_double(d->gpuph_weighted_mhz); printf(",\n");
    printf("  \"gpuph_p6_locked\": %s\n", d->gpuph_p6_locked ? "true" : "false");
    printf("}\n");
}

int main(int argc, char **argv) {
    @autoreleasepool {
        const char *cmd = (argc >= 2) ? argv[1] : "delta";
        m1max_sense_ctx_t *ctx = m1max_sense_create();
        if (!ctx) {
            fprintf(stderr, "m1max_sense_cli: failed to initialize context\n");
            return 1;
        }

        int rc = 0;
        if (strcmp(cmd, "delta") == 0) {
            int duration_ms = 250;
            int64_t tokens = 1;
            for (int i = 2; i < argc; i++) {
                if (strcmp(argv[i], "--duration-ms") == 0 && i + 1 < argc) duration_ms = atoi(argv[++i]);
                else if (strcmp(argv[i], "--tokens") == 0 && i + 1 < argc) tokens = strtoll(argv[++i], NULL, 10);
            }
            if (duration_ms < 1) duration_ms = 1;
            if (tokens < 1) tokens = 1;
            m1max_ior_snapshot_t s0 = {}, s1 = {};
            m1max_ior_delta_t d = {};
            if (m1max_ior_snapshot(ctx, &s0) != 0) { rc = 2; }
            else {
                usleep((useconds_t)duration_ms * 1000u);
                if (m1max_ior_snapshot(ctx, &s1) != 0) { rc = 3; }
                else {
                    m1max_ior_compute_delta(&s0, &s1, tokens, &d);
                    print_delta_json(&d, tokens);
                }
            }
        } else if (strcmp(cmd, "seqlock") == 0) {
            const char *ka = "Tp00", *kb = "Tp01";
            int samples = 20;
            for (int i = 2; i < argc; i++) {
                if (strcmp(argv[i], "--key-a") == 0 && i + 1 < argc) ka = argv[++i];
                else if (strcmp(argv[i], "--key-b") == 0 && i + 1 < argc) kb = argv[++i];
                else if (strcmp(argv[i], "--samples") == 0 && i + 1 < argc) samples = atoi(argv[++i]);
            }
            if (samples < 1) samples = 1;
            double dmin = 1e9, dmax = -1e9;
            int clean = 0, torn = 0;
            m1max_smc_pair_t last = {};
            for (int i = 0; i < samples; i++) {
                m1max_smc_pair_t p = {};
                if (m1max_smc_read_pair_seqlock(ctx, ka, kb, M1MAX_SMC_DEFAULT_RETRIES, &p) == 0 && p.ok) {
                    clean++;
                    torn += p.torn_reads;
                    if (p.diff_b_minus_a < dmin) dmin = p.diff_b_minus_a;
                    if (p.diff_b_minus_a > dmax) dmax = p.diff_b_minus_a;
                    last = p;
                }
                if (i + 1 < samples) usleep(5000);
            }
            printf("{\"key_a\":\"%s\",\"key_b\":\"%s\",\"samples\":%d,\"clean\":%d,\"torn_rejected\":%d,"
                   "\"last_a\":%.6f,\"last_b\":%.6f,\"diff_min\":%.6f,\"diff_max\":%.6f,\"spread\":%.6f}\n",
                   ka, kb, samples, clean, torn, last.val_a, last.val_b,
                   clean ? dmin : 0.0, clean ? dmax : 0.0, clean ? (dmax - dmin) : 0.0);
            if (clean == 0) rc = 4;
        } else if (strcmp(cmd, "hid") == 0) {
            const char *rail = (argc >= 3) ? argv[2] : "VP0b";
            m1max_hid_sample_t td = {}, pr = {};
            (void)m1max_hid_read_tdie0(ctx, &td);
            (void)m1max_hid_read_power_rail(ctx, rail, &pr);
            float smc_rail = NAN;
            int smc_rc = (strlen(rail) == 4) ? m1max_smc_read_f32(ctx, rail, &smc_rail, NULL) : -1;
            printf("{\"tdie0_ok\":%s,\"tdie0_c\":", td.ok ? "true" : "false");
            print_json_double(td.decoded_val);
            printf(",\"rail\":\"%s\",\"rail_ok\":%s,\"rail_raw_q16\":", rail, pr.ok ? "true" : "false");
            print_json_double(pr.raw_event_val);
            printf(",\"rail_decoded\":"); print_json_double(pr.decoded_val);
            printf(",\"rail_was_f32_in_q16\":%s,\"rail_f32_hex\":\"0x%08x\",\"smc_match\":",
                   pr.was_f32_in_q16 ? "true" : "false", pr.raw_f32_bits);
            print_json_double(smc_rc == 0 ? (double)smc_rail : NAN);
            printf("}\n");
        } else {
            fprintf(stderr, "Usage: %s <delta [--duration-ms MS] [--tokens N] | seqlock [--key-a K1 --key-b K2 --samples N] | hid [RAIL]>\n", argv[0]);
            rc = 1;
        }

        m1max_sense_destroy(ctx);
        return rc;
    }
}
#endif
