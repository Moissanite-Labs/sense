/*
 * Independent C11 certificate reader. One ASCII record per line on stdin.
 * Print one verdict per line and fail the process on any rejection.
 * Requires signed 128-bit integers and checked arithmetic builtins.
 */
#include <setjmp.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef __int128 I;
typedef struct { I n, d; } Q;
typedef struct { const char *input, *output; } Record;

/* An invalid premise, mismatch or range error aborts only the current proof. */
static jmp_buf rejected;

static void check(bool ok) {
    if (!ok)
        longjmp(rejected, 1);
}

static I product(I a, I b) {
    I t;
    check(!__builtin_mul_overflow(a, b, &t));
    return t;
}

static I sum(I a, I b) {
    I t;
    check(!__builtin_add_overflow(a, b, &t));
    return t;
}

static I magnitude(I a) {
    return a < 0 ? product(-1, a) : a;
}

/* Keep the arithmetic kernels out of line to bound code size at -O3. */
static __attribute__((noinline)) I gcd(I a, I b) {
    a = magnitude(a);
    b = magnitude(b);
    while (b) {
        I t = a % b;
        a = b;
        b = t;
    }
    return a;
}

static Q q(int64_t n) {
    return (Q){n, 1};
}

static __attribute__((noinline)) Q frac(I n, I d) {
    check(d != 0);
    I g = gcd(n, d);
    if (d < 0)
        g = -g;
    return (Q){n / g, d / g};
}

static __attribute__((noinline)) Q add(Q a, Q b) {
    I g = gcd(a.d, b.d);
    return frac(sum(product(a.n, b.d / g), product(b.n, a.d / g)),
                product(a.d, b.d / g));
}

static Q sub(Q a, Q b) {
    return add(a, (Q){product(-1, b.n), b.d});
}

static __attribute__((noinline)) Q mul(Q a, Q b) {
    I u = gcd(a.n, b.d), v = gcd(b.n, a.d);
    return frac(product(a.n / u, b.n / v), product(a.d / v, b.d / u));
}

static Q divq(Q a, Q b) {
    return mul(a, frac(b.d, b.n));
}

static __attribute__((noinline)) int cmp(Q a, Q b) {
    I g = gcd(a.d, b.d);
    I left = product(a.n, b.d / g), right = product(b.n, a.d / g);
    return (left > right) - (left < right);
}

/* Canonical base ten. Never consume signs or whitespace implicitly. */
static I digits(const char **p) {
    const char *start = *p;
    I value = 0;
    while (**p >= '0' && **p <= '9') {
        value = sum(product(value, 10), **p - '0');
        ++*p;
    }
    check(*p != start && (*start != '0' || *p == start + 1));
    return value;
}

static __attribute__((noinline)) Q next_q(const char **p) {
    check(**p == ' ');
    ++*p;
    bool negative = **p == '-';
    if (negative)
        ++*p;
    I n = digits(p), d = 1;
    check(!negative || n);
    if (**p == '/') {
        ++*p;
        d = digits(p);
        check(d > 1 && gcd(n, d) == 1);
    }
    return (Q){negative ? -n : n, d};
}

static Q take(Record *r) {
    return next_q(&r->input);
}

static int integer(Record *r, int min, int max) {
    Q x = take(r);
    check(x.d == 1 && x.n >= min && x.n <= max);
    return (int)x.n;
}

static void claim(Record *r, Q value) {
    Q offered = next_q(&r->output);
    check(offered.n == value.n && offered.d == value.d);
}

/* P records. Columns are energy, latency, loss and tail. Temperature
 * contributes a hard constraint but is outside the dominance order. */
typedef struct {
    Q v[4], cost, tail_margin, thermal_margin;
    bool allowed;
} Kernel;

static bool better(const Kernel *a, const Kernel *b, int dimensions) {
    bool strict = false;
    for (int j = 0; j < dimensions; ++j) {
        int order = cmp(a->v[j], b->v[j]);
        if (order > 0)
            return false;
        strict |= order < 0;
    }
    return strict;
}

/* Only opposing tradeoffs can bound a projected efficient point.
 * Interpolate the line joining the two binding competitors when both exist. */
static void support_bounds(Record *r, const Kernel *table, int n, int i) {
    Q lo = q(0), hi = q(1), gap = q(0);
    int right = -1, left = -1;
    Q e = table[i].v[0], t = table[i].v[1];
    for (int j = 0; j < n; ++j) {
        if (!table[j].allowed)
            continue;
        Q de = sub(table[j].v[0], e), dt = sub(t, table[j].v[1]);
        if (de.n > 0 && dt.n > 0) {
            Q bound = divq(dt, add(dt, de));
            if (cmp(bound, lo) > 0) {
                lo = bound;
                right = j;
            }
        } else if (de.n < 0 && dt.n < 0) {
            Q bound = divq(dt, add(dt, de));
            if (cmp(bound, hi) < 0) {
                hi = bound;
                left = j;
            }
        }
    }
    if (left >= 0 && right >= 0) {
        Q el = table[left].v[0], er = table[right].v[0];
        Q numerator = add(mul(sub(er, e), table[left].v[1]),
                          mul(sub(e, el), table[right].v[1]));
        gap = sub(t, divq(numerator, sub(er, el)));
        check(cmp(lo, hi) == cmp(gap, q(0)));
    }
    claim(r, lo);
    claim(r, hi);
    claim(r, q(right));
    claim(r, q(left));
    claim(r, gap);
}

static void pareto(Record *r) {
    int n = integer(r, 1, 32), k = integer(r, 1, 8);
    Q tail_cap = take(r), thermal_cap = take(r);
    check(tail_cap.n > 0);
    Kernel table[32];
    for (int i = 0; i < n; ++i) {
        Kernel *a = &table[i];
        for (int j = 0; j < 4; ++j)
            a->v[j] = take(r);
        check(a->v[0].n > 0 && a->v[1].n > 0 && a->v[2].n >= 0 && a->v[3].n > 0);
        a->tail_margin = sub(tail_cap, a->v[3]);
        a->thermal_margin = sub(thermal_cap, take(r));
        a->allowed = a->tail_margin.n >= 0 && a->thermal_margin.n >= 0;
        a->cost = a->v[0];
        for (int step = 0; step < k; ++step)
            a->cost = mul(a->cost, a->v[1]);
    }
    for (int i = 0; i < n; ++i) {
        Kernel *a = &table[i];
        uint64_t mask = 0, projected = 0;
        bool front = a->allowed, least = true;
        for (int j = 0; j < n; ++j) {
            Kernel *b = &table[j];
            if (better(b, a, 4)) {
                mask |= UINT64_C(1) << j;
                if (b->allowed)
                    front = false;
            }
            if (b->allowed && better(b, a, 2))
                projected |= UINT64_C(1) << j;
            if (b->allowed && cmp(b->cost, a->cost) < 0)
                least = false;
        }
        claim(r, a->cost);
        claim(r, a->tail_margin);
        claim(r, a->thermal_margin);
        claim(r, q(mask));
        claim(r, q(projected));
        claim(r, q(front));
        claim(r, q(front && least));
        if (front && !projected)
            support_bounds(r, table, n, i);
        else {
            for (int field = 0; field < 4; ++field)
                claim(r, q(-1));
            claim(r, q(0));
        }
    }
}

/* G records. One paired baseline and candidate row per stratum. */
static void goodhart(Record *r) {
    int n = integer(r, 2, 32);
    Q tail_cap = take(r), thermal_cap = take(r);
    Q rate[2] = {q(0), q(0)}, inverse[2] = {q(0), q(0)}, changes[32];
    Q tail_margin = q(0), thermal_margin = q(0);
    int total[2] = {0, 0}; /* At most 32 million per arm. */
    bool slower = true;
    for (int i = 0; i < n; ++i) {
        Q speeds[2];
        for (int j = 0; j < 2; ++j) {
            int count = integer(r, 1, 1000000);
            Q e = take(r), t = take(r), tail = take(r), temp = take(r);
            check(e.n > 0 && t.n > 0 && tail.n > 0);
            total[j] += count;
            speeds[j] = divq(q(1), t);
            Q weighted = mul(q(count), speeds[j]);
            rate[j] = add(rate[j], weighted);
            inverse[j] = add(inverse[j], divq(weighted, e));
            Q dt = sub(tail_cap, tail), dh = sub(thermal_cap, temp);
            if (!j) {
                check(dt.n >= 0 && dh.n >= 0);
            } else {
                if (!i || cmp(dt, tail_margin) < 0)
                    tail_margin = dt;
                if (!i || cmp(dh, thermal_margin) < 0)
                    thermal_margin = dh;
            }
        }
        changes[i] = sub(speeds[1], speeds[0]);
        slower &= changes[i].n < 0;
    }
    check(total[0] == total[1]);
    Q count = q(total[0]);
    bool faster = cmp(rate[1], rate[0]) > 0;
    bool worse = cmp(inverse[1], inverse[0]) < 0;
    claim(r, divq(rate[0], count));
    claim(r, divq(rate[1], count));
    claim(r, divq(count, inverse[0]));
    claim(r, divq(count, inverse[1]));
    claim(r, tail_margin);
    claim(r, thermal_margin);
    claim(r, q(faster && slower));
    claim(r, q(faster && (worse || tail_margin.n < 0 || thermal_margin.n < 0)));
    for (int i = 0; i < n; ++i)
        claim(r, changes[i]);
}

/* Three locked objectives. Strict updates preserve the first exact tie. */
static void tuner(Record *r) {
    int n = integer(r, 2, 32), tokens = 0;
    Q speed[32], energy_delay[32], extras[32], scores[32];
    int fastest = 0, best = 0, composite = 0;
    for (int i = 0; i < n; ++i) {
        int work = integer(r, 1, INT32_MAX);
        if (!i)
            tokens = work;
        check(work == tokens);
        speed[i] = take(r);
        energy_delay[i] = take(r);
        Q z3 = take(r), z7 = take(r), prec = take(r);
        check(speed[i].n > 0 && energy_delay[i].n > 0);
        check(prec.n >= 0 && cmp(prec, q(1)) <= 0);
        Q hinge = q(0);
        z3.n = magnitude(z3.n);
        if (cmp(z3, q(2)) > 0)
            hinge = sub(z3, q(2));
        if (cmp(z7, q(2)) > 0)
            hinge = add(hinge, sub(z7, q(2)));
        extras[i] = add(mul(hinge, frac(3, 20)), divq(prec, q(10)));
        if (cmp(speed[i], speed[fastest]) > 0)
            fastest = i;
        if (cmp(energy_delay[i], energy_delay[best]) < 0)
            best = i;
    }
    claim(r, q(fastest));
    claim(r, q(best));
    for (int i = 0; i < n; ++i) {
        scores[i] = add(divq(energy_delay[i], energy_delay[best]), extras[i]);
        if (cmp(scores[i], scores[composite]) < 0)
            composite = i;
    }
    claim(r, q(composite));
    for (int i = 0; i < n; ++i)
        claim(r, scores[i]);
}

/* Compare every pair directly in both charts, including incomparable pairs. */
static void dominance(Record *r) {
    int n = integer(r, 1, 32);
    Q data[2][32][4];
    for (int chart = 0; chart < 2; ++chart)
        for (int i = 0; i < n; ++i)
            for (int j = 0; j < 4; ++j)
                data[chart][i][j] = take(r);
    for (int i = 0; i < n; ++i) {
        uint32_t mask = 0;
        for (int j = 0; j < n; ++j) {
            bool worse = false, better = false;
            for (int k = 0; k < 4; ++k) {
                int sign = cmp(data[0][j][k], data[0][i][k]);
                check(sign == cmp(data[1][j][k], data[1][i][k]));
                worse |= sign > 0;
                better |= sign < 0;
            }
            if (better && !worse)
                mask |= UINT32_C(1) << j;
        }
        claim(r, q(mask));
    }
}

/* Robust two-coordinate barrier proof. */
typedef struct {
    Q a[2][2], b[2], lo[2], hi[2], cap[2], trip[2], p[2], x[2];
    Q alpha, backup, request;
} Rail;

static void rail_read_pair(Record *r, Q v[2]) {
    v[0] = take(r);
    v[1] = take(r);
}

static void rail_claim_pair(Record *r, const Q v[2]) {
    claim(r, v[0]);
    claim(r, v[1]);
}

static Q rail_dot(const Q row[2], const Q x[2]) {
    return add(mul(row[0], x[0]), mul(row[1], x[1]));
}

static void rail_worst(const Rail *m, const Q x[2], Q u, Q y[2]) {
    for (int i = 0; i < 2; ++i)
        y[i] = add(rail_dot(m->a[i], x), add(mul(m->b[i], u), m->hi[i]));
}

static void rails(Record *r) {
    Rail m;
    rail_read_pair(r, m.a[0]);
    rail_read_pair(r, m.a[1]);
    rail_read_pair(r, m.b);
    rail_read_pair(r, m.lo);
    rail_read_pair(r, m.hi);
    rail_read_pair(r, m.cap);
    rail_read_pair(r, m.trip);
    rail_read_pair(r, m.p);
    m.alpha = take(r);
    m.backup = take(r);
    rail_read_pair(r, m.x);
    m.request = take(r);
    Q zero = q(0), one = q(1);
    check(cmp(m.alpha, zero) > 0 && cmp(m.alpha, one) <= 0);
    check(cmp(m.backup, zero) >= 0 && cmp(m.request, m.backup) >= 0);
    check(cmp(m.a[0][1], zero) > 0);
    check(cmp(m.b[0], zero) > 0 || cmp(m.b[1], zero) > 0);
    for (int i = 0; i < 2; ++i) {
        check(cmp(m.a[i][0], zero) >= 0 && cmp(m.a[i][1], zero) >= 0);
        check(cmp(m.b[i], zero) >= 0 && cmp(m.p[i], zero) > 0);
        check(cmp(m.lo[i], m.hi[i]) <= 0 && cmp(m.cap[i], zero) > 0);
        check(cmp(m.x[i], zero) >= 0 && cmp(m.x[i], m.cap[i]) <= 0);
        check(cmp(m.cap[i], m.trip[i]) <= 0);
    }

    /* Sylvester criterion applied to P minus the weighted column Gram. */
    Q a = m.a[0][0], b = m.a[0][1], c = m.a[1][0], d = m.a[1][1];
    Q pa = mul(m.p[0], a), pb = mul(m.p[0], b);
    Q pc = mul(m.p[1], c), pd = mul(m.p[1], d);
    Q xx = sub(m.p[0], add(mul(pa, a), mul(pc, c)));
    Q xy = sub(zero, add(mul(pa, b), mul(pc, d)));
    Q yy = sub(m.p[1], add(mul(pb, b), mul(pd, d)));
    Q det = sub(mul(xx, yy), mul(xy, xy));
    check(cmp(xx, zero) > 0 && cmp(det, zero) > 0);
    claim(r, xx);
    claim(r, xy);
    claim(r, yy);
    claim(r, det);

    /* Exact box support functions for A - (1-alpha)I. Only the
       diagonal coefficient can be negative. */
    Q keep = sub(one, m.alpha), u = m.request;
    Q low[2], high[2], floor_slack[2], ceiling_slack[2], requested[2];
    for (int i = 0; i < 2; ++i) {
        int j = 1 - i;
        Q diag = mul(sub(m.a[i][i], keep), m.cap[i]);
        Q cross = mul(m.a[i][j], m.cap[j]);
        Q base = mul(m.b[i], m.backup);
        Q allowance = sub(mul(m.alpha, m.cap[i]), m.hi[i]);
        low[i] = add(add(base, m.lo[i]), cmp(diag, zero) < 0 ? diag : zero);
        high[i] = sub(sub(allowance, base),
                      add(cross, cmp(diag, zero) > 0 ? diag : zero));
        check(cmp(low[i], zero) >= 0 && cmp(high[i], zero) >= 0);
        Q drift = sub(rail_dot(m.a[i], m.x), mul(keep, m.x[i]));
        floor_slack[i] = add(drift, m.lo[i]);
        ceiling_slack[i] = sub(allowance, drift);
        requested[i] = sub(ceiling_slack[i], mul(m.b[i], m.request));
        if (cmp(m.b[i], zero) > 0) {
            Q bound = divq(ceiling_slack[i], m.b[i]);
            if (cmp(bound, u) < 0) u = bound;
        }
    }
    rail_claim_pair(r, low);
    rail_claim_pair(r, high);
    rail_claim_pair(r, requested);
    check(cmp(u, m.backup) >= 0);
    claim(r, u);
    for (int i = 0; i < 2; ++i) {
        low[i] = add(floor_slack[i], mul(m.b[i], u));
        high[i] = sub(ceiling_slack[i], mul(m.b[i], u));
        check(cmp(low[i], zero) >= 0 && cmp(high[i], zero) >= 0);
    }
    rail_claim_pair(r, low);
    rail_claim_pair(r, high);

    Q first[2], second[2], safe[2], next[2];
    rail_worst(&m, m.x, m.request, first);
    rail_worst(&m, first, m.backup, second);
    rail_worst(&m, m.x, u, safe);
    rail_worst(&m, safe, m.backup, next);
    rail_claim_pair(r, first);
    rail_claim_pair(r, second);
    rail_claim_pair(r, safe);
    rail_claim_pair(r, next);

    bool initial_ok = true, later_trip = false, rounds_down = true;
    Q midpoint = add(one, frac(1, INT64_C(1) << 53));
    for (int i = 0; i < 2; ++i) {
        check(cmp(safe[i], m.cap[i]) <= 0 && cmp(next[i], m.cap[i]) <= 0);
        claim(r, sub(m.trip[i], first[i]));
        if (cmp(first[i], m.trip[i]) > 0) initial_ok = false;
        if (cmp(second[i], m.trip[i]) > 0) later_trip = true;
        if (cmp(second[i], mul(m.trip[i], midpoint)) > 0) rounds_down = false;
    }
    for (int i = 0; i < 2; ++i) claim(r, sub(m.trip[i], second[i]));
    claim(r, q(initial_ok && later_trip));
    claim(r, q(initial_ok && later_trip && rounds_down));
}
/* The sign sum at each sample is exactly twice its centered midrank.
 * At n <= 64 every rank is in [-63,63], the squared norm <= 254016,
 * and each unordered transition count <= 61. */
static int triple_state(int a, int b, int c) {
    if (a == b || a == c || b == c)
        return 6;
    return 2 * ((a > b) + (a > c)) + (b > c);
}

static void monotone(Record *r) {
    int n = integer(r, 16, 64);
    Q x[64], y[64];
    int rank[64] = {0}, mapped[64] = {0}, concordant = 0, tied = 0;
    for (int i = 0; i < n; ++i)
        x[i] = take(r);
    for (int i = 0; i < n; ++i) {
        y[i] = take(r);
        for (int j = 0; j < i; ++j) {
            int sign = cmp(x[i], x[j]);
            int other = cmp(y[i], y[j]);
            check(sign == other);
            mapped[i] += other;
            mapped[j] -= other;
            rank[i] += sign;
            rank[j] -= sign;
            concordant += sign != 0;
            tied += sign == 0;
        }
    }
    check(concordant > 0);
    int norm = 0, dot = 0, edges = 0;
    for (int i = 0; i < n; ++i) {
        norm += rank[i] * rank[i];
        dot += rank[i] * mapped[i];
        /* Direct visibility definition. The first blocker is visible. */
        int high = -64;
        for (int j = i + 1; j < n; ++j) {
            if (rank[j] > high) {
                ++edges;
                high = rank[j];
            }
            if (rank[j] >= rank[i])
                break;
        }
    }
    int counts[7][7] = {{0}};
    int state = triple_state(rank[0], rank[1], rank[2]);
    for (int i = 3; i < n; ++i) {
        int next = triple_state(rank[i-2], rank[i-1], rank[i]);
        counts[state][next]++;
        state = next;
    }
    int skew = 0, total = 0;
    for (int i = 0; i < 7; ++i) {
        for (int j = 0; j < i; ++j) {
            int a = counts[i][j], b = counts[j][i];
            skew += (a - b) * (a - b);
            total += (a + b) * (a + b);
        }
    }
    /* Pairwise sign equality proves identical tie classes and midranks. */
    claim(r, q(concordant));
    claim(r, q(tied));
    claim(r, q(dot));
    claim(r, frac(concordant, n * (n - 1) / 2 - tied));
    claim(r, frac(dot, norm));
    claim(r, total ? frac(skew, total) : q(0));
    claim(r, q(edges));
    claim(r, q(edges - n + 1));
    claim(r, frac(edges - n + 1, n));
}

/* Symbolic policy. The validity predicate is public, the credential never
 * enters the verifier. Compare elapsed time with the lease duration. */
static void airlock(Record *r) {
    int count = integer(r, 1, 64);
    Q last = q(0), start = q(0), window = q(0);
    bool active = false;
    for (int i = 0; i < count; ++i) {
        Q at = take(r);
        int op = integer(r, 0, 7);
        Q duration = take(r);
        int enabled = integer(r, 0, 1);
        int valid = integer(r, 0, 1);
        check(cmp(at, q(0)) >= 0);
        check(op == 6 || (!duration.n && !enabled && !valid));
        bool allowed = false;
        if (cmp(at, last) < 0) {
            active = false;
        } else {
            last = at;
            if (active && cmp(sub(at, start), window) > 0)
                active = false;
            switch (op) {
            case 0: allowed = true; break;   /* telemetry */
            case 1: allowed = active; break; /* summary */
            case 6:
                start = at;
                window = duration;
                active = enabled && valid && cmp(duration, q(0)) > 0 &&
                         cmp(duration, q(300)) <= 0;
                allowed = active;
                break;
            case 7: active = false; allowed = true; break;
            default: break; /* camera, infrared, raw, unknown */
            }
        }
        claim(r, q(active));
        claim(r, q(allowed));
    }
}

static bool verify(char *line) {
    if (setjmp(rejected))
        return false;
    char *divider = strstr(line, " | ");
    check(divider != NULL && divider > line);
    *divider = '\0';
    Record r = {line + 1, divider + 2};
    switch (*line) {
    case 'P': pareto(&r); break;
    case 'G': goodhart(&r); break;
    case 'T': tuner(&r); break;
    case 'D': dominance(&r); break;
    case 'R': rails(&r); break;
    case 'M': monotone(&r); break;
    case 'A': airlock(&r); break;
    default: return false;
    }
    return !*r.input && !*r.output;
}

int main(void) {
    char line[65536];
    bool seen = false, failed = false;
    for (;;) {
        size_t len = 0;
        int ch;
        bool clean = true;
        while ((ch = getchar()) != EOF && ch != '\n') {
            if (len >= sizeof(line) - 1 || ch < ' ' || ch > '~')
                clean = false;
            else
                line[len++] = (char)ch;
        }
        if (ch == EOF && !len && clean)
            break;
        line[len] = '\0';
        bool accepted = ch == '\n' && clean && verify(line);
        if (puts(accepted ? "OK" : "REJECT") == EOF)
            return 2;
        failed |= !accepted;
        seen = true;
    }
    if (ferror(stdin) || fflush(stdout) == EOF)
        return 2;
    return !seen || failed;
}
