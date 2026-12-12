# What would make a kernel choice defensible?

Suppose the winning configuration has to explain its choice after a trip. A rate, a rounded score and the last temperature leave three questions open. Did it run the same work? Which alternatives could beat it under the stated constraints? Could it still recover at the next sample? The certificates keep the observations needed to answer each question.

## When does a better score buy worse behavior?

The original `select_winners` takes extrema after rounding the values for display. Two equal-work candidates with EDPs $1+2^{-60}$ and $1$ tie even in binary64. Input order then decides. The exact selector takes the extrema before any presentation step. It also preserves the original normalized composite

$$
J_i = \frac{E_i T_i}{\min_j E_j T_j}
+\frac{3}{20}\left[(|z_3|-2)_+ + (z_7-2)_+\right]+\frac{p_5}{10}.
$$

Here the EDPs are supplied calibration values. The four-cost analysis starts from energy and latency and computes $ET^k$ separately. It treats accuracy loss and p99 as costs, filters on p99 and peak temperature, then finds the nondominated eligible rows. An EDP tie with a strictly worse loss or tail cannot evict its dominator.

**Why can exact arithmetic still pick a misleading winner?** Consider the first paired comparison. Every observation is one unit of work. Within each cell the entries are count, energy and latency.

| Stratum | Baseline | Candidate | Change in rate |
| --- | --- | --- | --- |
| Fast | 1, 10, 1 | 9, 10, 2 | −1/2 |
| Slow | 9, 1, 10 | 1, 1, 20 | −1/20 |

For a total count of $N$, the arithmetic mean of rates is $\frac{1}{N}\sum_i n_i/T_i$. The harmonic mean of EDPs is $N / \sum_i n_i/(E_iT_i)$. The changed stratum mix raises pooled rate from 19/100 to 91/200 while both conditional rates fall. Harmonic EDP goes from 10 to 20. The candidate exceeds the tail cap by 10 and the temperature cap by 5. This is a Simpson reversal. Reweight both arms to the same stratum proportions and the rate advantage vanishes. A mean of rates and total work divided by total elapsed time answer different questions.

The other comparisons isolate the mechanisms. With equal counts and both caps respected, rate improves from 1 to 5/4 and harmonic EDP worsens from 1 to 40/13. A separate candidate halves harmonic EDP yet fails the tail cap. A control doubles rate at unchanged harmonic EDP and passes both caps. No universal failure of scalar optimization follows. The obstruction is loss of information. If two runs with the same proxy differ on feasibility, every rule seeing only that proxy gives the same answer to both. This is why an optimizer can exploit a proxy even when measured perfectly.

## Can retuning the weights recover the entire frontier?

Fix the physical units or divide each axis by a fixed positive reference. For each projected efficient point $i$, normalize nonnegative, nonzero linear weights to $w,1-w$. Optimality requires, for every eligible $j$,

$$
w[(E_i-E_j)-(T_i-T_j)] \le T_j-T_i, \qquad 0\le w\le1.
$$

Intersect the half-lines. Each finite binding endpoint carries the index that forces it. With extremes (1,5) and (5,1), varying only the middle point gives the following results.

| Middle point | Lower weight | Upper weight | Latency above chord | Conclusion |
| --- | --- | --- | --- | --- |
| (2,2) | 1/4 | 3/4 | −2 | Supported on an interval |
| (3,3) | 1/2 | 1/2 | 0 | Supported in a tie |
| (3,4) | 3/5 | 1/3 | 1 | Efficient and unsupported |

For the last row, comparison with the left extreme gives $3w\le1$. The right extreme gives $-5w\le-3$. Multiply by 5 and 3 respectively and add to get $0\le-4$. These positive multipliers form a Farkas infeasibility certificate. Equivalently the half-and-half mixture (3,3) beats (3,4) at the same energy. The mixture is a geometric witness. A scheduler need never be able to execute it.

A linear functional has the same infimum on a finite set and its convex hull. The supporting hyperplane theorem for the convex upper image (the Minkowski sum of the convex hull and the nonnegative orthant) explains exactly which boundary points a weight can expose. A discrete feasible set can leave efficient points above those faces. The table tests the lower convex envelope in two dimensions. A row protected only by better accuracy or p99 may already be dominated in projection. It receives a separate projection mask.

## Why act before either trip?

A thermal capacitance stores energy. A lumped passive node obeys $C\dot{\theta}=P-\theta/R$ for temperature rise $\theta$ above ambient. With positive $R,C$ and zero input, $d(C\theta^2/2)/dt=-\theta^2/R$. Conductance dissipates the stored deviation over time. A power state can keep driving the thermal state after the command drops. The discrete coefficients below are synthetic, normalized rational parameters. Their stability and margins must be checked directly.

Write $x=(\theta,p)$, $y=Ax+Bu+d$. For a positive diagonal metric $P$, the quadratic energy of the unforced dynamics drops by $x^\top(P-A^\top PA)x$. Positive leading minors of this symmetric difference prove strict decay away from zero. For the first case they are 47/64 and 1577/4096. Persistent input or noise can sustain a nonzero state. Decay alone gives no trip bound.

**Which commands preserve a way out?** Use a box $K=[0,c]$ inside the physical trips and four barriers $h_i=x_i$ and $h_i=c_i-x_i$. Require $h_i(y)\ge(1-\alpha)h_i(x)$ for all disturbances from the independent box $[d^-,d^+]$, with $0<\alpha\le1$. Let $F=A-(1-\alpha)I$. Worst lower and upper slacks at command $u$ are

$$
Fx+Bu+d^-, \qquad \alpha c-Fx-Bu-d^+.
$$

The Python proof minimizes each affine slack over all vertices at the minimum command. The C proof selects extrema by coefficient sign. If any minimum is negative, certification fails even if the current state looks safe. Otherwise the minimum command works throughout $K$. Since $B\ge0$, larger commands improve lower slack. The largest safe command is the lesser of the request and every upper bound $(\alpha c-Fx-d^+)_i/B_i$ with $B_i>0$. Zero-gain faces still have to pass.

By induction the selected action keeps every successor inside $K$, where a backup exists again. In viability terms $K\subseteq\mathrm{Pre}(K)$, where the predecessor requires some admissible action that works for **every** disturbance. This proves an inner approximation to the robust viability kernel. Maximality applies to the command under these barriers. A larger invariant set might exist.

**Where does one-step reasoning fail?** Put $\delta=2^{-60}$ and take the first rail record

$$
A=\begin{pmatrix}1/2&3/8\\1/8&1/2\end{pmatrix},\quad B=(0,1)^\top,
\quad d\in[0,1/8]^2,\quad x=(1-\delta,1-\delta).
$$

The box caps are (1,1), trips (1,5/4), backup 0 and $\alpha=1/2$. Under the request $1/4+3\delta$, the largest first successor is $(1-7\delta/8,1+19\delta/8)$, still below both trips. At the next step even backup reaches $1+29\delta/64$ thermally under the all-high disturbance. Positivity makes this an attainable worst case. The first power barrier already had slack $-23\delta/8$. Reducing the first command to $1/4+\delta/8$ gives second-step temperature $1-5\delta/8$ under the same disturbance and backup. Both the missed barrier and the overshoot disappear under binary64 rounding. Two more probes hit and then exceed the nearest-even midpoint $1+2^{-53}$ for normalized peak over trip.

## What survives a change of scale or credential?

Strictly increasing coordinate maps preserve every comparison including ties. Therefore each four-cost dominance mask is invariant. Caps must move with their coordinates to preserve eligibility. EDP magnitude and the supporting weights can change. For a nonconstant trace the doubled centered midranks agree exactly under any such map on its observed support. With $C$ concordant pairs and $L$ common ties, Kendall's $\tau_b=C/(\binom n2-L)=1$. The dot product of the two rank vectors equals their common squared norm, giving Spearman's $\rho=1$. A constant trace has undefined correlations and is refused.

The ordinal triples and every horizontal visibility comparison depend only on that order. Python checks the exact fields from the existing OP2 lens on both series. C reconstructs the transition counts and visibility edges independently. Relabeling the six strict states merely permutes rows and columns of the transition matrix. No claim of arbitrary monotone invariance extends to the regularized leverage or matrix commutator operators.

The airlock receives trusted endpoint **classes**. Telemetry is normally allowed and summary access requires a live grant. Cameras, infrared, raw persistence and unknown classes always fail. The window includes its deadline. A failed grant, revocation, expiry or backward clock step clears authority. Any rollback is stricter than the original clock tolerance. Only the last time and optional deadline persist. For equal public events and equal token-validity predicates, induction on transitions gives identical states and decision bits regardless of token content. This is noninterference for that symbolic interface. It assumes correct classification and excludes filesystem resolution, authentication strength and timing channels.

## Scope and novelty

- **N0** covers the mathematics, prior operators, policy rules and numerical phenomena.
- **N1 candidate within this checkout** covers the combination of explicit rational witnesses, reusable proof records and independent executable checks. No external priority claim is made. All evidence is synthetic and offline. Neither hardware parameters nor live safety have been validated.

The analysis stops at separation for linear scores, the robust predecessor condition for control, and dissipative storage for the physical mechanism. Further physical conclusions would require measured dynamics, sampling delay, actuation limits and defensible disturbance bounds.
