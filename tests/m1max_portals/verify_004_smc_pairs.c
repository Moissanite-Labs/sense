// Clean-room independent check of AppleSMC anomalies claimed in #11:
// 1. GPU thermal sensor pairs Tg04/05..Tg0S/0T exact +9.200 C offset?
// 2. ANE thermal sensors Ta05/06/0D/0E stuck ~8.4/10.8 C while ANE gated?
// 3. Asymmetric fan max RPM: F0Mx=5348 vs F1Mx=5776?
// Strictly read-only AppleSMC queries.

#include <IOKit/IOKitLib.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <unistd.h>

typedef struct { char major, minor, build, reserved; uint16_t release; } SMCKeyData_vers_t;
typedef struct { uint16_t version, length; uint32_t cpuPLimit, gpuPLimit, memPLimit; } SMCKeyData_pLimitData_t;
typedef struct { uint32_t dataSize, dataType; uint8_t dataAttributes; } SMCKeyData_keyInfo_t;
typedef struct {
    uint32_t key;
    SMCKeyData_vers_t vers;
    SMCKeyData_pLimitData_t pLimitData;
    SMCKeyData_keyInfo_t keyInfo;
    uint8_t result, status, data8;
    uint32_t data32;
    uint8_t bytes[32];
} SMCKeyData_t;

static uint32_t fourcc(const char *s) {
    return ((uint32_t)(uint8_t)s[0] << 24) | ((uint32_t)(uint8_t)s[1] << 16) |
           ((uint32_t)(uint8_t)s[2] << 8)  | ((uint32_t)(uint8_t)s[3]);
}
static void fourcc_str(uint32_t v, char o[5]) {
    o[0]=(v>>24)&0xff; o[1]=(v>>16)&0xff; o[2]=(v>>8)&0xff; o[3]=v&0xff; o[4]=0;
}

static int smc_read_idx(io_connect_t conn, uint32_t idx, char out_key[5]) {
    SMCKeyData_t in = {0}, out = {0};
    size_t olen = sizeof(out);
    in.data8 = 8; // kSMCGetKeyFromIndex
    in.data32 = idx;
    if (IOConnectCallStructMethod(conn, 2, &in, sizeof(in), &out, &olen) != KERN_SUCCESS || out.result != 0)
        return -1;
    fourcc_str(out.key, out_key);
    return 0;
}

static int smc_read(io_connect_t conn, const char *k, float *fval, char type_out[5], uint32_t *sz_out, uint8_t raw[32]) {
    SMCKeyData_t in = {0}, out = {0};
    size_t olen = sizeof(out);
    in.key = fourcc(k);
    in.data8 = 9;
    if (IOConnectCallStructMethod(conn, 2, &in, sizeof(in), &out, &olen) != KERN_SUCCESS || out.result != 0) return -1;
    uint32_t sz = out.keyInfo.dataSize, tp = out.keyInfo.dataType;
    fourcc_str(tp, type_out);
    *sz_out = sz;
    memset(&in, 0, sizeof(in)); memset(&out, 0, sizeof(out));
    in.key = fourcc(k);
    in.keyInfo.dataSize = sz;
    in.data8 = 5;
    olen = sizeof(out);
    if (IOConnectCallStructMethod(conn, 2, &in, sizeof(in), &out, &olen) != KERN_SUCCESS || out.result != 0) return -2;
    memcpy(raw, out.bytes, 32);
    if (strcmp(type_out, "flt ") == 0 && sz == 4) {
        uint32_t u = (uint32_t)raw[0] | ((uint32_t)raw[1] << 8) |
                     ((uint32_t)raw[2] << 16) | ((uint32_t)raw[3] << 24);
        memcpy(fval, &u, 4);
        return 0;
    }
    return 1;
}

int main(void) {
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMC"));
    io_connect_t conn = 0;
    if (!svc || IOServiceOpen(svc, mach_task_self(), 0, &conn) != KERN_SUCCESS) {
        printf("Failed to open AppleSMC\n"); return 1;
    }
    IOObjectRelease(svc);

    // Get #KEY count
    float dummy = 0; char tp[5] = {0}; uint32_t sz = 0; uint8_t raw[32] = {0};
    if (smc_read(conn, "#KEY", &dummy, tp, &sz, raw) < 0 || sz < 4) {
        fprintf(stderr, "Failed to read #KEY\n"); IOServiceClose(conn); return 1;
    }
    uint32_t nkeys = ((uint32_t)raw[0]<<24) | ((uint32_t)raw[1]<<16) | ((uint32_t)raw[2]<<8) | (uint32_t)raw[3];
    printf("Total SMC keys (#KEY): %u (type=%s sz=%u)\n", nkeys, tp, sz);

    printf("\n--- All Tg* (GPU thermal) keys (2 samples, 200ms apart) ---\n");
    char tg_keys[64][5];
    int ntg = 0;
    char ta_keys[64][5];
    int nta = 0;
    for (uint32_t i = 0; i < nkeys; i++) {
        char k[5];
        if (smc_read_idx(conn, i, k) == 0) {
            if (k[0]=='T' && k[1]=='g' && ntg < 64) strcpy(tg_keys[ntg++], k);
            if (k[0]=='T' && k[1]=='a' && nta < 64) strcpy(ta_keys[nta++], k);
        }
    }
    float tg1[64], tg2[64];
    for (int i = 0; i < ntg; i++) {
        if (smc_read(conn, tg_keys[i], &tg1[i], tp, &sz, raw) != 0) tg1[i] = NAN;
    }
    usleep(200000);
    // Name-based pairing for known GPU sensor pairs (Tg04/05, Tg0C/0D, Tg0K/0L, Tg0S/0T)
    for (int i = 0; i < ntg; i++) {
        if (smc_read(conn, tg_keys[i], &tg2[i], tp, &sz, raw) != 0) tg2[i] = NAN;
        printf("  %s: t0=%9.4f C | t1=%9.4f C", tg_keys[i], tg1[i], tg2[i]);
        char prev_name[5] = { tg_keys[i][0], tg_keys[i][1], tg_keys[i][2], (char)(tg_keys[i][3] - 1), 0 };
        for (int j = 0; j < ntg; j++) {
            if (strcmp(tg_keys[j], prev_name) == 0 && (tg_keys[i][3] == '5' || tg_keys[i][3] == 'D' || tg_keys[i][3] == 'L' || tg_keys[i][3] == 'T')) {
                printf(" | pair(%s-%s): d0=%+9.5f C, d1=%+9.5f C",
                       tg_keys[i], tg_keys[j], tg1[i]-tg1[j], tg2[i]-tg2[j]);
                break;
            }
        }
        printf("\n");
    }

    printf("\n--- All Ta* (ANE thermal) keys ---\n");
    for (int i = 0; i < nta; i++) {
        float v = NAN;
        int rc = smc_read(conn, ta_keys[i], &v, tp, &sz, raw);
        printf("  %s: rc=%d type=%s val=%.5f C\n", ta_keys[i], rc, tp, v);
    }

    printf("\n--- Fan keys (F0Mx, F1Mx, F0Mn, F1Mn, F0Ac, F1Ac) ---\n");
    const char *fkeys[] = {"F0Mx", "F1Mx", "F0Mn", "F1Mn", "F0Ac", "F1Ac"};
    for (int i = 0; i < 6; i++) {
        float v = NAN;
        int rc = smc_read(conn, fkeys[i], &v, tp, &sz, raw);
        printf("  %s: rc=%d type=%s val=%.2f\n", fkeys[i], rc, tp, v);
    }

    IOServiceClose(conn);
    return 0;
}
