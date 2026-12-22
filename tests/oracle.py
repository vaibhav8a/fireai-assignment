"""Independent re-implementation used only to generate expected answers.

Written separately from project_a/engine.py on purpose: hard-coded constants
(no YAML), exact Fraction arithmetic (engine uses Decimal), straight-line
if/else instead of slab tables. If the two disagree on a case, one of them is
wrong, and the official calculator (data/official_checks.json) breaks the tie.
"""
from fractions import Fraction as F


def r10(x) -> int:
    """Nearest multiple of 10, halves up (s.288A / s.288B)."""
    x = F(x)
    q, rem = divmod(x, 10)
    return int(q * 10 + (10 if rem >= 5 else 0))


def tax_new_2425(ti):
    t = F(0)
    if ti > 1500000: t += F(ti - 1500000) * F(30, 100); ti_ = 1500000
    else: ti_ = ti
    if ti_ > 1200000: t += F(ti_ - 1200000) * F(20, 100); ti_ = 1200000
    if ti_ > 1000000: t += F(ti_ - 1000000) * F(15, 100); ti_ = 1000000
    if ti_ > 700000: t += F(ti_ - 700000) * F(10, 100); ti_ = 700000
    if ti_ > 300000: t += F(ti_ - 300000) * F(5, 100)
    return t


def tax_new_2526(ti):
    bands = [(2400000, 30), (2000000, 25), (1600000, 20), (1200000, 15), (800000, 10), (400000, 5)]
    t, top = F(0), ti
    for floor, pct in bands:
        if top > floor:
            t += F(top - floor) * F(pct, 100)
            top = floor
    return t


def tax_old(ti, age):
    if age >= 80:
        exempt, five = 500000, None
    elif age >= 60:
        exempt, five = 300000, (300000, 500000)
    else:
        exempt, five = 250000, (250000, 500000)
    t = F(0)
    if ti > 1000000:
        t += F(ti - 1000000) * F(3, 10)
    mid_hi = min(ti, 1000000)
    if mid_hi > 500000:
        t += F(mid_hi - 500000) * F(2, 10)
    if five and ti > five[0]:
        t += F(min(ti, 500000) - five[0]) * F(5, 100)
    return t


def surcharge_with_relief(ti, tax, taxfn, regime):
    steps = [(5000000, F(10, 100)), (10000000, F(15, 100)), (20000000, F(25, 100))]
    if regime == "old":
        steps.append((50000000, F(37, 100)))
    rate, thr, prev = F(0), 0, F(0)
    for i, (t_, r_) in enumerate(steps):
        if ti > t_:
            rate, thr, prev = r_, t_, (steps[i - 1][1] if i else F(0))
    if not rate:
        return tax
    with_sur = tax * (1 + rate)
    limit = taxfn(thr) * (1 + prev) + (ti - thr)
    return min(with_sur, limit)


def hra_exempt(c):
    if not c.get("hra_received") or not c.get("rent_paid"):
        return 0
    sal = F(c.get("basic_da", 0))
    opts = [F(c["hra_received"]), max(F(0), F(c["rent_paid"]) - sal / 10),
            sal * (F(1, 2) if c.get("metro") else F(2, 5))]
    return int(min(opts) + F(1, 2))  # nearest rupee, halves up


def oracle(c, fy="2024-25"):
    g, age = c["gross_salary"], c.get("age", 30)
    # ---- new regime
    sd_new = 75000
    ti_n = r10(max(0, g - min(sd_new, g)))
    if fy == "2024-25":
        fn_new, reb_lim, reb_max = tax_new_2425, 700000, 25000
    else:
        fn_new, reb_lim, reb_max = tax_new_2526, 1200000, 60000
    tn = fn_new(ti_n)
    if ti_n <= reb_lim:
        tn = tn - min(tn, reb_max)
    elif tn > ti_n - reb_lim:
        tn = F(ti_n - reb_lim)
    tn = surcharge_with_relief(ti_n, tn, fn_new, "new")
    new_tax = r10(tn * F(104, 100))
    # ---- old regime
    hra = hra_exempt(c)
    after = g - hra
    sal_inc = max(0, after - min(50000, after))
    hp = 0
    if c.get("home_loan_interest"):
        hp = min(c["home_loan_interest"], 200000 if c.get("home_loan_purchase", True) else 30000)
    gti = max(0, sal_inc - hp)
    ded = min(c.get("sec80c", 0), 150000) + min(c.get("nps_80ccd_1b", 0), 50000)
    ck_s = min(c.get("checkup_self", 0), 5000)
    ck_p = min(c.get("checkup_parents", 0), 5000 - ck_s)
    ded += min(c.get("health_ins_self", 0) + ck_s, 50000 if age >= 60 else 25000)
    ded += min(c.get("health_ins_parents", 0) + ck_p, 50000 if c.get("parents_senior") else 25000)
    ti_o = r10(max(0, gti - min(ded, gti)))
    to = tax_old(ti_o, age)
    if ti_o <= 500000:
        to = to - min(to, 12500)
    to = surcharge_with_relief(ti_o, to, lambda x: tax_old(x, age), "old")
    old_tax = r10(to * F(104, 100))
    return {"new_taxable": ti_n, "new_tax": new_tax, "old_taxable": ti_o, "old_tax": old_tax,
            "hra_exempt": hra, "recommended": "old" if old_tax < new_tax else "new"}
