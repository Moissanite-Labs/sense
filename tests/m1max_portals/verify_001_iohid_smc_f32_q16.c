// Clean-room independent verification of:
// V001: IOHIDEventSystemClient evType=25 (0xff08) raw bits vs AppleSMC 'flt ' keys
// V002: PMU tdie* ADC quantization step size (raw Q16.16 integer vs float)
// Zero shared code with sibling agents. Strictly read-only IOKit/IOHID queries.

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <unistd.h>

// Private IOHIDEventSystemClient declarations (standard macOS IOKit framework symbols)
typedef struct __IOHIDEventSystemClient *IOHIDEventSystemClientRef;
typedef struct __IOHIDServiceClient *IOHIDServiceClientRef;
typedef struct __IOHIDEvent *IOHIDEventRef;

extern IOHIDEventSystemClientRef IOHIDEventSystemClientCreate(CFAllocatorRef allocator);
extern int IOHIDEventSystemClientSetMatching(IOHIDEventSystemClientRef client, CFDictionaryRef match);
extern CFArrayRef IOHIDEventSystemClientCopyServices(IOHIDEventSystemClientRef client);
extern CFTypeRef IOHIDServiceClientCopyProperty(IOHIDServiceClientRef service, CFStringRef key);
extern IOHIDEventRef IOHIDServiceClientCopyEvent(IOHIDServiceClientRef service, int64_t type, int32_t options, int64_t depth);
extern double IOHIDEventGetFloatValue(IOHIDEventRef event, int32_t field);
extern int64_t IOHIDEventGetIntegerValue(IOHIDEventRef event, int32_t field);

// AppleSMC read-only structures (standard 80-byte SMCParamStruct)
typedef struct {
    char major;
    char minor;
    char build;
    char reserved;
    uint16_t release;
} SMCKeyData_vers_t;

typedef struct {
    uint16_t version;
    uint16_t length;
    uint32_t cpuPLimit;
    uint32_t gpuPLimit;
    uint32_t memPLimit;
} SMCKeyData_pLimitData_t;

typedef struct {
    uint32_t dataSize;
    uint32_t dataType;
    uint8_t  dataAttributes;
} SMCKeyData_keyInfo_t;

typedef struct {
    uint32_t key;
    SMCKeyData_vers_t vers;
    SMCKeyData_pLimitData_t pLimitData;
    SMCKeyData_keyInfo_t keyInfo;
    uint8_t result;
    uint8_t status;
    uint8_t data8;
    uint32_t data32;
    uint8_t bytes[32];
} SMCKeyData_t;

static uint32_t fourcc(const char *s) {
    return ((uint32_t)(uint8_t)s[0] << 24) |
           ((uint32_t)(uint8_t)s[1] << 16) |
           ((uint32_t)(uint8_t)s[2] << 8)  |
           ((uint32_t)(uint8_t)s[3]);
}

static void fourcc_str(uint32_t v, char out[5]) {
    out[0] = (char)((v >> 24) & 0xff);
    out[1] = (char)((v >> 16) & 0xff);
    out[2] = (char)((v >> 8)  & 0xff);
    out[3] = (char)(v & 0xff);
    out[4] = '\0';
}

static int smc_read_key(io_connect_t conn, const char *keystr, uint8_t out_bytes[32], uint32_t *out_size, uint32_t *out_type) {
    SMCKeyData_t in = {0}, out = {0};
    size_t out_len = sizeof(out);
    in.key = fourcc(keystr);
    in.data8 = 9; // kSMCGetKeyInfo
    kern_return_t kr = IOConnectCallStructMethod(conn, 2, &in, sizeof(in), &out, &out_len);
    if (kr != KERN_SUCCESS || out.result != 0) return -1;

    uint32_t sz = out.keyInfo.dataSize;
    uint32_t tp = out.keyInfo.dataType;
    memset(&in, 0, sizeof(in));
    memset(&out, 0, sizeof(out));
    in.key = fourcc(keystr);
    in.keyInfo.dataSize = sz;
    in.data8 = 5; // kSMCReadKey
    out_len = sizeof(out);
    kr = IOConnectCallStructMethod(conn, 2, &in, sizeof(in), &out, &out_len);
    if (kr != KERN_SUCCESS || out.result != 0) return -2;

    memcpy(out_bytes, out.bytes, 32);
    *out_size = sz;
    *out_type = tp;
    return 0;
}

static CFDictionaryRef make_match(int page, int usage) {
    CFStringRef keys[2] = { CFSTR("PrimaryUsagePage"), CFSTR("PrimaryUsage") };
    CFNumberRef vals[2];
    vals[0] = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &page);
    vals[1] = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &usage);
    CFDictionaryRef d = CFDictionaryCreate(kCFAllocatorDefault, (const void**)keys, (const void**)vals,
                                           usage >= 0 ? 2 : 1,
                                           &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(vals[0]);
    CFRelease(vals[1]);
    return d;
}

static void get_cfstr(IOHIDServiceClientRef svc, CFStringRef prop, char *buf, size_t n) {
    buf[0] = '\0';
    CFTypeRef v = IOHIDServiceClientCopyProperty(svc, prop);
    if (v) {
        if (CFGetTypeID(v) == CFStringGetTypeID()) {
            CFStringGetCString((CFStringRef)v, buf, (CFIndex)n, kCFStringEncodingUTF8);
        } else if (CFGetTypeID(v) == CFNumberGetTypeID()) {
            long long num = 0;
            CFNumberGetValue((CFNumberRef)v, kCFNumberLongLongType, &num);
            snprintf(buf, n, "%lld", num);
        }
        CFRelease(v);
    }
}

static int64_t get_cfint(IOHIDServiceClientRef svc, CFStringRef prop) {
    int64_t num = -1;
    CFTypeRef v = IOHIDServiceClientCopyProperty(svc, prop);
    if (v) {
        if (CFGetTypeID(v) == CFNumberGetTypeID()) {
            CFNumberGetValue((CFNumberRef)v, kCFNumberSInt64Type, &num);
        }
        CFRelease(v);
    }
    return num;
}

static void test_power_rails(io_connect_t smc) {
    printf("=== V001: IOHID 0xff08 (evType=25) vs AppleSMC Direct Read ===\n");
    IOHIDEventSystemClientRef client = IOHIDEventSystemClientCreate(kCFAllocatorDefault);
    CFDictionaryRef match = make_match(0xff08, -1); // all usages under page 0xff08
    IOHIDEventSystemClientSetMatching(client, match);
    CFRelease(match);

    CFArrayRef svcs = IOHIDEventSystemClientCopyServices(client);
    if (!svcs) {
        printf("No 0xff08 services found\n");
        CFRelease(client);
        return;
    }

    CFIndex cnt = CFArrayGetCount(svcs);
    printf("Found %ld services on page 0xff08\n", (long)cnt);
    printf("%-24s | %-6s | %-8s | %-12s | %-12s | %-10s | %-11s | %-10s | %-10s\n",
           "Product", "Usage", "SMCKey", "HID_Float", "HID_IntRaw", "AsF32_LE", "SMC_Hex", "SMC_F32", "BitMatch");
    printf("----------------------------------------------------------------------------------------------------------------------------\n");

    int smc_matched_exact = 0, smc_compared = 0, q16_non_smc = 0, f32_smc_count = 0;

    for (CFIndex i = 0; i < cnt; i++) {
        IOHIDServiceClientRef svc = (IOHIDServiceClientRef)CFArrayGetValueAtIndex(svcs, i);
        char prod[64];
        get_cfstr(svc, CFSTR("Product"), prod, sizeof(prod));
        int64_t usage = get_cfint(svc, CFSTR("PrimaryUsage"));
        int64_t locid = get_cfint(svc, CFSTR("LocationID"));

        // Try reading SMC key from LocationID if 4 ASCII chars (or search)
        char smckey[5] = {0};
        if (locid > 0 && locid <= 0xFFFFFFFFLL) {
            fourcc_str((uint32_t)locid, smckey);
        }
        int smckey_printable = 1;
        for (int k = 0; k < 4; k++) {
            if (smckey[k] < 0x20 || smckey[k] > 0x7e) smckey_printable = 0;
        }
        if (!smckey_printable) strcpy(smckey, "----");

        // Try evType=25, field = (25 << 16) | 0
        int32_t field25 = (25 << 16) | 0;
        IOHIDEventRef ev = IOHIDServiceClientCopyEvent(svc, 25, 0, 0);
        if (!ev) {
            printf("%-24s | 0x%04llx | %-8s | (no evType=25)\n", prod, usage, smckey);
            continue;
        }

        double fval = IOHIDEventGetFloatValue(ev, field25);
        int64_t ival = IOHIDEventGetIntegerValue(ev, field25);
        CFRelease(ev);

        // Also test round(fval * 65536.0) as uint32 -> float32
        double q16_scaled = fval * 65536.0;
        if (!isfinite(q16_scaled) || q16_scaled < -2147483648.0 || q16_scaled > 2147483647.0) {
            printf("%-24s | 0x%04llx | %-8s | (fval out of int32 range: %f)\n", prod, usage, smckey, fval);
            continue;
        }
        int64_t q16_reconstructed = llround(q16_scaled);
        uint32_t u32_from_fval = (uint32_t)(int32_t)q16_reconstructed;
        float f32_from_fval = 0.0f;
        memcpy(&f32_from_fval, &u32_from_fval, 4);

        // Immediately read SMC key if printable and smc connected
        char smc_hex[16] = "N/A";
        char smc_val_s[16] = "N/A";
        char match_s[16] = "-";

        if (smc && smckey_printable) {
            uint8_t sbytes[32] = {0};
            uint32_t ssz = 0, stp = 0;
            if (smc_read_key(smc, smckey, sbytes, &ssz, &stp) == 0 && ssz == 4) {
                char tpstr[5];
                fourcc_str(stp, tpstr);
                uint32_t smc_u32_le = ((uint32_t)sbytes[0]) | ((uint32_t)sbytes[1] << 8) |
                                      ((uint32_t)sbytes[2] << 16) | ((uint32_t)sbytes[3] << 24);
                float smc_f32 = 0.0f;
                memcpy(&smc_f32, &smc_u32_le, 4);
                snprintf(smc_hex, sizeof(smc_hex), "0x%08x", smc_u32_le);
                snprintf(smc_val_s, sizeof(smc_val_s), "%.6f", smc_f32);
                smc_compared++;

                // Compare exact uint32 or close float (since live sensor may tick by 1 LSB between calls)
                if (u32_from_fval == smc_u32_le) {
                    strcpy(match_s, "EXACT_BITS");
                    smc_matched_exact++;
                    f32_smc_count++;
                } else if (fabsf(f32_from_fval - smc_f32) < 0.05f && fabs(fval) > 100.0) {
                    strcpy(match_s, "LIVE_F32");
                    f32_smc_count++;
                } else if (fabs(fval - (double)smc_f32) < 0.05) {
                    strcpy(match_s, "TRUE_Q16");
                    q16_non_smc++;
                } else {
                    snprintf(match_s, sizeof(match_s), "DIFF(%s)", tpstr);
                }
            }
        } else {
            if (fabs(fval) < 100.0) {
                strcpy(match_s, "Q16_NOSMC");
                q16_non_smc++;
            } else {
                strcpy(match_s, "BIG_NOSMC");
            }
        }

        // Check whether IOHIDEventGetIntegerValue differs from q16_reconstructed
        printf("%-24s | 0x%04llx | %-8s | %12.4f | %12lld | %10.6f | %-11s | %-10s | %-10s (u32=0x%08x)\n",
               prod, usage, smckey, fval, ival, f32_from_fval, smc_hex, smc_val_s, match_s, u32_from_fval);
    }

    printf("\nSummary V001: compared=%d, exact_bit_match=%d, f32_in_q16_slot=%d, true_q16=%d\n",
           smc_compared, smc_matched_exact, f32_smc_count, q16_non_smc);

    // Extra adversarial check: read back-to-back in tight loop on a stable key (e.g. VP5b, VP0b, vldo4)
    // to check if HID_Float*65536 matches SMC key bit-for-bit AND check IOHIDEventGetIntegerValue behavior!
    CFRelease(svcs);
    CFRelease(client);
}

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da < db) ? -1 : (da > db) ? 1 : 0;
}

static void test_tdie_quantization(void) {
    printf("\n=== V002: PMU tdie* ADC Step Quantization Check ===\n");
    IOHIDEventSystemClientRef client = IOHIDEventSystemClientCreate(kCFAllocatorDefault);
    CFDictionaryRef match = make_match(0xff00, 5); // Apple vendor temperature sensors
    IOHIDEventSystemClientSetMatching(client, match);
    CFRelease(match);

    CFArrayRef svcs = IOHIDEventSystemClientCopyServices(client);
    if (!svcs) {
        printf("No 0xff00/5 temp services\n");
        CFRelease(client);
        return;
    }

    CFIndex cnt = CFArrayGetCount(svcs);
    int32_t field15 = (15 << 16) | 0; // kIOHIDEventFieldTemperatureLevel

    // Collect tdie services
    IOHIDServiceClientRef tdies[64];
    char names[64][64];
    int ntdie = 0;
    for (CFIndex i = 0; i < cnt && ntdie < 64; i++) {
        IOHIDServiceClientRef svc = (IOHIDServiceClientRef)CFArrayGetValueAtIndex(svcs, i);
        char prod[64];
        get_cfstr(svc, CFSTR("Product"), prod, sizeof(prod));
        if (strstr(prod, "tdie") != NULL) {
            tdies[ntdie] = svc;
            strncpy(names[ntdie], prod, 63);
            names[ntdie][63] = '\0';
            ntdie++;
        }
    }
    printf("Found %d tdie sensors (out of %ld total temp sensors)\n", ntdie, (long)cnt);

    // Sample all tdie sensors 400 times at 10ms intervals (~4 seconds, zero CPU load)
    const int NSAMP = 400;
    double *all_vals = calloc((size_t)ntdie * NSAMP, sizeof(double));
    int64_t *all_q16 = calloc((size_t)ntdie * NSAMP, sizeof(int64_t));

    int *valid_cnt = calloc((size_t)ntdie, sizeof(int));

    for (int s = 0; s < NSAMP; s++) {
        for (int i = 0; i < ntdie; i++) {
            IOHIDEventRef ev = IOHIDServiceClientCopyEvent(tdies[i], 15, 0, 0);
            if (ev) {
                double v = IOHIDEventGetFloatValue(ev, field15);
                int idx = valid_cnt[i]++;
                all_vals[i * NSAMP + idx] = v;
                all_q16[i * NSAMP + idx] = llround(v * 65536.0);
                CFRelease(ev);
            }
        }
        usleep(10000); // 10ms
    }

    // For each sensor, find unique values and consecutive unique diffs
    for (int i = 0; i < ntdie; i++) {
        int nvalid = valid_cnt[i];
        if (nvalid == 0) {
            printf("%-20s | uniq=  0 | (all events NULL)\n", names[i]);
            continue;
        }
        double tmp[400];
        memcpy(tmp, &all_vals[i * NSAMP], (size_t)nvalid * sizeof(double));
        qsort(tmp, (size_t)nvalid, sizeof(double), cmp_double);

        double uniq[400];
        int nu = 0;
        for (int s = 0; s < nvalid; s++) {
            if (nu == 0 || fabs(tmp[s] - uniq[nu - 1]) > 1e-9) {
                uniq[nu++] = tmp[s];
            }
        }
        double min_step = 1e9, max_step = 0;
        int64_t min_q16_step = 1LL << 60;
        double steps[400];
        int nst = 0;
        for (int u = 1; u < nu; u++) {
            double d = uniq[u] - uniq[u - 1];
            int64_t dq = llround(uniq[u] * 65536.0) - llround(uniq[u - 1] * 65536.0);
            steps[nst++] = d;
            if (d < min_step) min_step = d;
            if (d > max_step) max_step = d;
            if (dq < min_q16_step) min_q16_step = dq;
        }
        if (nu > 1) {
            printf("%-20s | uniq=%3d | range=[%.6f, %.6f] | min_step=%.8f C (q16_step=%lld/65536) | first 5 steps:",
                   names[i], nu, uniq[0], uniq[nu - 1], min_step, min_q16_step);
            for (int k = 0; k < nst && k < 5; k++) printf(" %.6f", steps[k]);
            printf("\n");
        } else {
            printf("%-20s | uniq=  1 | val=%.6f (q16=%lld)\n", names[i], uniq[0], llround(uniq[0] * 65536.0));
        }
    }

    free(valid_cnt);
    free(all_vals);
    free(all_q16);
    CFRelease(svcs);
    CFRelease(client);
}

int main(void) {
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMC"));
    io_connect_t smc = 0;
    if (svc) {
        kern_return_t kr = IOServiceOpen(svc, mach_task_self(), 0, &smc);
        IOObjectRelease(svc);
        if (kr != KERN_SUCCESS) {
            printf("Warning: AppleSMC IOServiceOpen failed (0x%x)\n", kr);
            smc = 0;
        }
    }
    test_power_rails(smc);
    test_tdie_quantization();
    if (smc) IOServiceClose(smc);
    return 0;
}
