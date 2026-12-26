// Clean-room independent verification of V005:
// 1. Read DCZID_EL0 directly in inline asm
// 2. Test CTR_EL0 trap (SIGILL) cleanly via sigsetjmp/siglongjmp
// 3. Empirically execute `dc zva` on a 256-byte 0xFF-filled buffer to prove
//    exact zeroed block size (64B vs 128B hw.cachelinesize)
// 4. Verify host_basic_info.memory_size vs hw.memsize_usable 32-bit truncation

#include <mach/mach.h>
#include <sys/sysctl.h>
#include <signal.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static sigjmp_buf g_jmp;
static volatile sig_atomic_t g_got_sigill = 0;

static void sigill_handler(int sig) {
    (void)sig;
    g_got_sigill = 1;
    siglongjmp(g_jmp, 1);
}

__attribute__((noinline))
static void exec_dc_zva(void *ptr) {
    asm volatile("dc zva, %0" :: "r"(ptr) : "memory");
}

int main(void) {
    // 1. DCZID_EL0
    uint64_t dczid = 0;
    asm volatile("mrs %0, dczid_el0" : "=r"(dczid));
    uint64_t bs = dczid & 0xFULL;
    uint64_t dzp = (dczid >> 4) & 1ULL;
    size_t zva_bytes = 4ULL << bs;
    printf("DCZID_EL0 = 0x%llx (BS=%llu => %zu bytes, DZP=%llu)\n", dczid, bs, zva_bytes, dzp);

    // 2. Empirically test dc zva on 256-byte 0xFF buffer aligned to 256 bytes
    uint8_t *buf = NULL;
    if (posix_memalign((void **)&buf, 256, 256) != 0) abort();
    memset(buf, 0xFF, 256);

    // Execute dc zva at offset +64 (inside second 64B chunk of first 128B cache line!)
    exec_dc_zva(buf + 64);

    int first_zero = -1, last_zero = -1, zero_count = 0;
    for (int i = 0; i < 256; i++) {
        if (buf[i] == 0x00) {
            if (first_zero < 0) first_zero = i;
            last_zero = i;
            zero_count++;
        } else if (buf[i] != 0xFF) {
            printf("UNEXPECTED byte at %d: 0x%02x\n", i, buf[i]);
        }
    }
    printf("Empirical dc zva(buf+64): zeroed_count=%d, range=[%d..%d]\n", zero_count, first_zero, last_zero);

    // Also test at offset +73 (unaligned within [64..127]) to verify 64B alignment masking!
    memset(buf, 0xAA, 256);
    exec_dc_zva(buf + 73);
    first_zero = -1; last_zero = -1; zero_count = 0;
    for (int i = 0; i < 256; i++) {
        if (buf[i] == 0x00) {
            if (first_zero < 0) first_zero = i;
            last_zero = i;
            zero_count++;
        }
    }
    printf("Empirical dc zva(buf+73): zeroed_count=%d, range=[%d..%d]\n", zero_count, first_zero, last_zero);
    free(buf);

    // 3. Test CTR_EL0 trap
    struct sigaction sa = {0}, oldsa = {0};
    sa.sa_handler = sigill_handler;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGILL, &sa, &oldsa);
    uint64_t ctr = 0;
    if (sigsetjmp(g_jmp, 1) == 0) {
        asm volatile("mrs %0, ctr_el0" : "=r"(ctr));
        printf("CTR_EL0 readable: 0x%llx\n", ctr);
    } else {
        printf("CTR_EL0 trapped with SIGILL (got_sigill=%d)\n", (int)g_got_sigill);
    }
    sigaction(SIGILL, &oldsa, NULL);

    // 4. CNTFRQ_EL0 and CNTVCT_EL0
    uint64_t cntfrq = 0, cntvct = 0;
    asm volatile("mrs %0, cntfrq_el0" : "=r"(cntfrq));
    asm volatile("mrs %0, cntvct_el0" : "=r"(cntvct));
    printf("CNTFRQ_EL0 = %llu Hz, CNTVCT_EL0 = %llu\n", cntfrq, cntvct);

    // 5. host_basic_info.memory_size vs hw.memsize_usable vs hw.cachesize[0]
    host_basic_info_data_t hbi = {0};
    mach_msg_type_number_t count = HOST_BASIC_INFO_COUNT;
    kern_return_t kr = host_info(mach_host_self(), HOST_BASIC_INFO, (host_info_t)&hbi, &count);
    uint64_t memsize = 0, memsize_usable = 0, cachesize[10] = {0};
    size_t sz = sizeof(memsize);
    if (sysctlbyname("hw.memsize", &memsize, &sz, NULL, 0) != 0) { perror("hw.memsize"); return 1; }
    sz = sizeof(memsize_usable);
    if (sysctlbyname("hw.memsize_usable", &memsize_usable, &sz, NULL, 0) != 0) { perror("hw.memsize_usable"); return 1; }
    sz = sizeof(cachesize);
    if (sysctlbyname("hw.cachesize", cachesize, &sz, NULL, 0) != 0) { perror("hw.cachesize"); return 1; }
    if (kr != KERN_SUCCESS) { fprintf(stderr, "host_info failed: %d\n", kr); return 1; }
    printf("host_basic_info (kr=%d): memory_size (u32)=%u (0x%08x), max_mem (u64)=%llu (0x%llx)\n",
           kr, hbi.memory_size, hbi.memory_size, (unsigned long long)hbi.max_mem, (unsigned long long)hbi.max_mem);
    printf("sysctl hw.memsize        = %llu (0x%llx)\n", memsize, memsize);
    printf("sysctl hw.memsize_usable = %llu (0x%llx), low32 = %u (0x%08x)\n",
           memsize_usable, memsize_usable, (uint32_t)memsize_usable, (uint32_t)memsize_usable);
    printf("sysctl hw.cachesize[0..3]= %llu, %llu, %llu, %llu\n",
           cachesize[0], cachesize[1], cachesize[2], cachesize[3]);
    return 0;
}
