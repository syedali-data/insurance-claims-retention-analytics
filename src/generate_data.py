#!/usr/bin/env python3
"""
Generate synthetic source-system extracts for a FICTIONAL Canadian life & health insurer
("NorthPeak Life & Health"). Every record is fake.

What this produces (data/raw/<source>/*.csv), modelled on a typical insurer's landscape:
    crm/customers.csv               customer master (with duplicate people + messy formats)
    policy_admin/policies.csv       policies (mixed date formats, "$1,234" premiums, dup rows)
    policy_admin/policy_renewals.csv  annual repricing / term-renewal events
    product_catalog/products.csv    product reference data
    distribution/agents.csv         advisors, brokers, bank partners, direct channel
    billing/invoices.csv            premium invoices (a legacy batch uses YYYYMMDD dates)
    payments/payments.csv           payments (late, partial, missed and duplicate charges)
    claims/claims.csv               claims (mixed status codes, bad dates, resent rows)
    contact_centre/interactions.csv calls / emails / chats with CSAT and complaints

The simulation is behavioural, not random noise: premium increases, claim denials, slow claims,
complaints and payment trouble all raise the chance that a customer cancels. That gives the
analysis and the retention model real signal to find.

Usage:
    python src/generate_data.py                # default 12,000 customers, seed 42
    python src/generate_data.py --customers 5000 --seed 7
"""
from __future__ import annotations

import argparse
import unicodedata
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
from faker import Faker

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"

OBS_START = np.datetime64("2023-01-01")
OBS_END = np.datetime64("2025-12-31")
MONTHS = np.arange("2023-01", "2026-01", dtype="datetime64[M]")  # 36 months
N_MONTHS = len(MONTHS)

# --------------------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------------------
PROVINCES = [
    # code, name, weight, FSA letters, region, cities, area codes
    ("ON", "Ontario", 0.39, "KLMNP", "Ontario",
     ["Toronto", "Ottawa", "Mississauga", "Hamilton", "London", "Kitchener", "Windsor", "Oakville", "Barrie"],
     [416, 647, 905, 519, 613, 705, 289]),
    ("QC", "Quebec", 0.21, "GHJ", "Quebec",
     ["Montréal", "Québec", "Laval", "Gatineau", "Sherbrooke", "Longueuil"], [514, 438, 450, 418, 819]),
    ("BC", "British Columbia", 0.14, "V", "West",
     ["Vancouver", "Surrey", "Burnaby", "Victoria", "Kelowna", "Richmond"], [604, 778, 250]),
    ("AB", "Alberta", 0.12, "T", "West", ["Calgary", "Edmonton", "Red Deer", "Lethbridge"], [403, 587, 780]),
    ("MB", "Manitoba", 0.04, "R", "West", ["Winnipeg", "Brandon"], [204]),
    ("SK", "Saskatchewan", 0.03, "S", "West", ["Saskatoon", "Regina"], [306]),
    ("NS", "Nova Scotia", 0.03, "B", "Atlantic", ["Halifax", "Sydney", "Truro"], [902]),
    ("NB", "New Brunswick", 0.02, "E", "Atlantic", ["Moncton", "Saint John", "Fredericton"], [506]),
    ("NL", "Newfoundland and Labrador", 0.01, "A", "Atlantic", ["St. John's", "Corner Brook"], [709]),
    ("PE", "Prince Edward Island", 0.01, "C", "Atlantic", ["Charlottetown", "Summerside"], [902]),
]
PROV_CODES = np.array([p[0] for p in PROVINCES])
PROV_W = np.array([p[2] for p in PROVINCES]) / sum(p[2] for p in PROVINCES)
PROV_REGION = {p[0]: p[4] for p in PROVINCES}
PROV_MESSY = {  # how other systems / people type province names
    "ON": ["Ontario", "on", "Ont."], "QC": ["Quebec", "qc", "Que.", "Québec"],
    "BC": ["British Columbia", "bc", "B.C."], "AB": ["Alberta", "ab", "Alta."],
    "MB": ["Manitoba", "mb", "Man."], "SK": ["Saskatchewan", "sk", "Sask."],
    "NS": ["Nova Scotia", "ns", "N.S."], "NB": ["New Brunswick", "nb", "N.B."],
    "NL": ["Newfoundland and Labrador", "nl", "Nfld."], "PE": ["Prince Edward Island", "pe", "P.E.I."],
}

# code, name, line, base premium, claim rate / policy-month, base monthly cancel hazard,
# term length (0 = permanent), repricing mean, repricing sd, share of annual payers, typical coverage
PRODUCTS = pd.DataFrame(
    [
        ("TERM10", "Term Life 10", "Life", 420.0, 0.00010, 0.0060, 10, 0.000, 0.000, 0.25, 500_000),
        ("TERM20", "Term Life 20", "Life", 610.0, 0.00009, 0.0052, 20, 0.000, 0.000, 0.25, 500_000),
        ("WHOLE", "Whole Life", "Life", 2600.0, 0.00020, 0.0028, 0, 0.000, 0.000, 0.55, 200_000),
        ("UL", "Universal Life", "Life", 1900.0, 0.00017, 0.0040, 0, 0.000, 0.000, 0.45, 250_000),
        ("CI", "Critical Illness", "Living Benefits", 1150.0, 0.0016, 0.0058, 0, 0.045, 0.030, 0.25, 50_000),
        ("DI", "Disability Income", "Living Benefits", 1500.0, 0.0045, 0.0066, 0, 0.040, 0.030, 0.15, 3_000),
        ("HDP", "Health & Dental Plan", "Health", 1750.0, 0.550, 0.0088, 0, 0.065, 0.045, 0.05, 5_000),
    ],
    columns=["code", "name", "line", "base_premium", "claim_rate", "hazard", "term_years",
             "reprice_mu", "reprice_sd", "p_annual", "typical_cov"],
)
PCODE = PRODUCTS.code.to_numpy()

COVERAGE_OPTIONS = {
    "TERM10": ([250_000, 500_000, 750_000, 1_000_000], [0.35, 0.40, 0.15, 0.10]),
    "TERM20": ([250_000, 500_000, 750_000, 1_000_000], [0.30, 0.42, 0.17, 0.11]),
    "WHOLE": ([100_000, 200_000, 300_000, 500_000], [0.40, 0.30, 0.20, 0.10]),
    "UL": ([150_000, 250_000, 500_000, 750_000], [0.35, 0.35, 0.20, 0.10]),
    "CI": ([25_000, 50_000, 75_000, 100_000, 150_000], [0.25, 0.35, 0.20, 0.15, 0.05]),
    "DI": ([2_000, 3_000, 4_000, 5_000, 6_000], [0.20, 0.30, 0.25, 0.15, 0.10]),   # monthly benefit
    "HDP": ([2_500, 5_000, 10_000], [0.35, 0.45, 0.20]),                         # annual plan maximum
}
AGE_SLOPE = {"TERM10": 0.075, "TERM20": 0.075, "WHOLE": 0.06, "UL": 0.065, "CI": 0.06, "DI": 0.025, "HDP": 0.012}

# Product mix by age band: TERM10 TERM20 WHOLE UL CI DI HDP
PRODUCT_MIX = {
    "young": [0.15, 0.25, 0.03, 0.05, 0.12, 0.15, 0.25],
    "mid": [0.14, 0.18, 0.08, 0.08, 0.16, 0.14, 0.22],
    "older": [0.12, 0.05, 0.20, 0.15, 0.15, 0.03, 0.30],
}

CLAIM_TYPES = {
    "HDP": (["Dental", "Prescription Drug", "Paramedical", "Vision"], [0.45, 0.30, 0.17, 0.08]),
    "CI": (["Critical Illness"], [1.0]),
    "DI": (["Short-Term Disability", "Long-Term Disability"], [0.62, 0.38]),
    "TERM10": (["Death Benefit"], [1.0]), "TERM20": (["Death Benefit"], [1.0]),
    "WHOLE": (["Death Benefit"], [1.0]), "UL": (["Death Benefit"], [1.0]),
}
# claim type: SLA days, mean turnaround, mean reporting lag, denial prob, adjuster teams
CLAIM_PARAMS = {
    "Dental": (7, 3.5, 6, 0.06, ["Team A", "Team B", "Team C"]),
    "Prescription Drug": (7, 2.0, 3, 0.04, ["Team A", "Team B", "Team C"]),
    "Paramedical": (7, 4.5, 8, 0.10, ["Team A", "Team B", "Team C"]),
    "Vision": (7, 4.0, 10, 0.08, ["Team A", "Team B", "Team C"]),
    "Critical Illness": (30, 24, 35, 0.16, ["Team D"]),
    "Short-Term Disability": (14, 10, 12, 0.18, ["Team D", "Team E"]),
    "Long-Term Disability": (45, 36, 30, 0.24, ["Team E"]),
    "Death Benefit": (30, 22, 20, 0.03, ["Team E"]),
}
HEALTH_AMOUNT = {"Dental": (5.6, 0.7), "Prescription Drug": (4.6, 0.8), "Paramedical": (4.8, 0.4), "Vision": (5.6, 0.4)}
# Team C ran a backlog (staff shortage) for claims reported in this window
BACKLOG_TEAM, BACKLOG_FROM, BACKLOG_TO, BACKLOG_MULT = "Team C", np.datetime64("2024-10-01"), np.datetime64("2025-06-30"), 2.3

CHANNELS = ["Career Advisor", "Broker", "Bank Partner", "Direct"]
CHANNEL_MIX = {"young": [0.30, 0.25, 0.15, 0.30], "mid": [0.37, 0.30, 0.15, 0.18], "older": [0.40, 0.33, 0.17, 0.10]}
CHANNEL_HAZ = {"Career Advisor": 0.85, "Broker": 1.0, "Bank Partner": 1.15, "Direct": 1.5}
PAYMETHOD_HAZ = {"Pre-Authorized Debit": 0.8, "Credit Card": 1.15, "Cheque/EFT": 1.1}

BASELINE_REASONS = (["Policy information", "Address/contact update", "Beneficiary change", "Coverage question", "Document request"],
                    [0.35, 0.20, 0.10, 0.20, 0.15])
INTERACTION_CHANNELS = (["Phone", "Email", "Chat", "Advisor/Branch"], [0.55, 0.20, 0.18, 0.07])


def ascii_fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def d2s(arr) -> np.ndarray:
    """datetime64 array -> ISO strings (NaT -> '')."""
    out = np.datetime_as_string(np.asarray(arr, dtype="datetime64[D]"), unit="D")
    return np.where(out == "NaT", "", out)


def month_idx(d) -> np.ndarray:
    d = np.asarray(d, dtype="datetime64[M]")
    return (d - MONTHS[0]).astype(int)


# --------------------------------------------------------------------------------------
def generate(n_customers: int = 12_000, seed: int = 42) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    Faker.seed(seed)
    fk_en, fk_fr = Faker("en_CA"), Faker("fr_CA")
    N = n_customers

    # ---------------- customers (true people) ----------------
    pidx = rng.choice(len(PROVINCES), size=N, p=PROV_W)
    prov = PROV_CODES[pidx]
    age = np.clip(rng.normal(45, 13, N), 22, 79).round().astype(int)          # age at OBS_END
    dob = OBS_END - (age * 365.25 + rng.uniform(1, 364, N)).astype(int).astype("timedelta64[D]")
    gender = rng.choice(["F", "M", "X"], size=N, p=[0.50, 0.48, 0.02])
    band = np.where(age < 35, "young", np.where(age < 55, "mid", "older"))

    first, last, city, postal, email, phone, lang = [], [], [], [], [], [], []
    for i in range(N):
        p = PROVINCES[pidx[i]]
        fk = fk_fr if (prov[i] == "QC" and rng.random() < 0.8) else fk_en
        fn = fk.first_name_female() if gender[i] == "F" else fk.first_name_male() if gender[i] == "M" else fk.first_name()
        ln = fk.last_name()
        first.append(fn)
        last.append(ln)
        city.append(p[5][rng.integers(len(p[5]))])
        L = "ABCEGHJKLMNPRSTVWXYZ"
        postal.append(f"{p[3][rng.integers(len(p[3]))]}{rng.integers(10)}{L[rng.integers(20)]} "
                      f"{rng.integers(10)}{L[rng.integers(20)]}{rng.integers(10)}")
        dom = rng.choice(["gmail.com", "outlook.com", "yahoo.ca", "hotmail.com", "icloud.com", "videotron.ca", "rogers.com"])
        email.append(f"{ascii_fold(fn).lower()}.{ascii_fold(ln).lower().replace(' ', '')}{rng.integers(1, 999)}@{dom}")
        # 555-01xx numbers are reserved as fictional in North America
        phone.append(f"{p[6][rng.integers(len(p[6]))]}5550{rng.integers(100, 200)}")
        lang.append("FR" if (prov[i] == "QC" and rng.random() < 0.8) or rng.random() < 0.03 else "EN")

    reliability = rng.beta(7, 1.4, N)        # latent: how reliably this person pays
    price_sens = rng.uniform(0.5, 1.5, N)    # latent: how strongly price increases push them away

    # ---------------- policies ----------------
    n_pol = rng.choice([1, 2, 3], size=N, p=[0.70, 0.22, 0.08])
    cust = np.repeat(np.arange(N), n_pol)
    prod_idx = np.empty(len(cust), dtype=int)
    pos = 0
    for i in range(N):
        k = n_pol[i]
        prod_idx[pos:pos + k] = rng.choice(len(PRODUCTS), size=k, replace=False, p=PRODUCT_MIX[band[i]])
        pos += k
    P = len(cust)
    prod = PCODE[prod_idx]

    # issue dates: 72% pre-window in-force book (2008-2022, recent-weighted), 28% new business in-window
    years = np.arange(2008, 2023)
    yw = 1.13 ** (years - 2008)
    yw /= yw.sum()
    new_biz = rng.random(P) < 0.28
    iss_year = rng.choice(years, size=P, p=yw)
    iss_doy = rng.integers(0, 365, P)
    issue = (iss_year - 1970).astype("datetime64[Y]").astype("datetime64[D]") + iss_doy.astype("timedelta64[D]")
    # new business grows ~1%/month through the window
    mw = 1.01 ** np.arange(N_MONTHS)
    mw /= mw.sum()
    nb_m = rng.choice(N_MONTHS, size=new_biz.sum(), p=mw)
    issue[new_biz] = MONTHS[nb_m].astype("datetime64[D]") + rng.integers(0, 28, new_biz.sum()).astype("timedelta64[D]")
    # must be at least 18 at issue
    adult = dob[cust] + np.timedelta64(int(18 * 365.25) + 1, "D")
    too_young = issue < adult
    issue[too_young] = adult[too_young] + rng.integers(0, 365, too_young.sum()).astype("timedelta64[D]")
    issue = np.minimum(issue, OBS_END - np.timedelta64(5, "D"))
    issue_age = ((issue - dob[cust]).astype(int) / 365.25).astype(int)
    iss_y = issue.astype("datetime64[Y]").astype(int) + 1970
    iss_m = issue.astype("datetime64[M]").astype(int) % 12 + 1
    iss_d = (issue - issue.astype("datetime64[M]").astype("datetime64[D]")).astype(int) + 1
    due_day = np.minimum(iss_d, 28)

    # channel (Direct grows for new business) and agent
    ch = np.empty(P, dtype=object)
    for b in ("young", "mid", "older"):
        for nb in (False, True):
            m = (band[cust] == b) & (new_biz == nb)
            w = np.array(CHANNEL_MIX[b])
            if nb:
                w = w * np.array([0.85, 0.9, 1.0, 1.6])
            ch[m] = rng.choice(CHANNELS, size=m.sum(), p=w / w.sum())

    # agents
    agents = []
    aid = 1
    for chan, n in (("Career Advisor", 64), ("Broker", 52), ("Bank Partner", 30)):
        for _ in range(n):
            pv = PROV_CODES[rng.choice(len(PROVINCES), p=PROV_W)]
            fk = fk_fr if pv == "QC" else fk_en
            hire = np.datetime64("2004-01-01") + np.timedelta64(int(rng.integers(0, 6900)), "D")
            agents.append((f"AG{aid:04d}", fk.name(), chan, pv, PROV_REGION[pv], hire))
            aid += 1
    for k, reg in enumerate(["Ontario", "Quebec", "West", "Atlantic"]):
        pv = {"Ontario": "ON", "Quebec": "QC", "West": "AB", "Atlantic": "NS"}[reg]
        agents.append((f"AG90{k + 1:02d}", f"Direct Sales - {reg}", "Direct", pv, reg, np.datetime64("2012-01-01")))
    ag = pd.DataFrame(agents, columns=["agent_id", "agent_name", "channel", "province", "region", "hire_date"])
    ag["status"] = np.where(rng.random(len(ag)) < 0.1, "Terminated", "Active")
    ag.loc[ag.channel == "Direct", "status"] = "Active"

    pol_region = np.array([PROV_REGION[p] for p in prov[cust]])
    agent_of = np.empty(P, dtype=object)
    for chan in CHANNELS:
        for reg in ("Ontario", "Quebec", "West", "Atlantic"):
            m = (ch == chan) & (pol_region == reg)
            pool = ag.agent_id[(ag.channel == chan) & (ag.region == reg)].to_numpy()
            if len(pool) == 0:
                pool = ag.agent_id[ag.channel == chan].to_numpy()
            # agents are not equally productive
            w = rng.pareto(2.5, len(pool)) + 0.3
            agent_of[m] = rng.choice(pool, size=m.sum(), p=w / w.sum())

    p_annual = PRODUCTS.p_annual.to_numpy()[prod_idx]
    freq = np.where(rng.random(P) < p_annual, "Annual", "Monthly")
    paym = np.where(
        ch == "Direct",
        rng.choice(list(PAYMETHOD_HAZ), size=P, p=[0.40, 0.52, 0.08]),
        rng.choice(list(PAYMETHOD_HAZ), size=P, p=[0.62, 0.28, 0.10]),
    )

    cov = np.zeros(P)
    for code, (opts, w) in COVERAGE_OPTIONS.items():
        m = prod == code
        cov[m] = rng.choice(opts, size=m.sum(), p=w)
    typ = PRODUCTS.typical_cov.to_numpy()[prod_idx]
    cov_f = np.where(prod == "HDP", (cov / typ) ** 0.5, (cov / typ) ** 0.85)
    age_f = np.exp(np.array([AGE_SLOPE[c] for c in prod]) * (issue_age - 40))
    premium = PRODUCTS.base_premium.to_numpy()[prod_idx] * cov_f * age_f * rng.lognormal(0, 0.12, P)
    # repricing products have drifted up since issue for pre-window policies
    rp = PRODUCTS.reprice_mu.to_numpy()[prod_idx]
    yrs_before = np.clip(2023 - iss_y, 0, None)
    premium = np.round(premium * (1 + rp) ** yrs_before, 2)

    # payment reliability is better on automatic debit
    r_eff = reliability[cust]
    r_eff = np.where(paym == "Pre-Authorized Debit", r_eff + (1 - r_eff) * 0.5, r_eff)

    multi = n_pol[cust] > 1
    base_h = PRODUCTS.hazard.to_numpy()[prod_idx]
    term_years = PRODUCTS.term_years.to_numpy()[prod_idx]
    reprice_sd = PRODUCTS.reprice_sd.to_numpy()[prod_idx]
    claim_rate = PRODUCTS.claim_rate.to_numpy()[prod_idx]
    start_m = np.maximum(month_idx(issue), 0)
    is_life = np.isin(prod, ["TERM10", "TERM20", "WHOLE", "UL"])
    age_now0 = age[cust]  # approximate attained age (good enough for hazards)

    # policy ids & recorded customer ids (duplicates get reassigned later)
    pol_ids = np.array([f"P{1000001 + i}" for i in rng.permutation(P)])
    cust_ids = np.array([f"C{100001 + i}" for i in range(N)])
    rec_cust = cust_ids[cust].astype(object)

    # duplicate CRM records: 3% of people re-keyed at a branch / by a broker
    dup_people = rng.choice(N, size=int(N * 0.03), replace=False)
    dup_ids = {}
    for j, i in enumerate(dup_people):
        dup_ids[i] = f"C{100001 + N + j}"
    for p_i in np.where(np.isin(cust, dup_people))[0]:
        if rng.random() < 0.5:
            rec_cust[p_i] = dup_ids[cust[p_i]]

    # ---------------- monthly simulation ----------------
    terminated = np.zeros(P, bool)
    term_date = np.full(P, np.datetime64("NaT", "D"), dtype="datetime64[D]")
    term_status = np.full(P, "", dtype=object)
    term_reason = np.full(P, "", dtype=object)
    late_score = np.zeros(P)
    missed_consec = np.zeros(P, int)
    denied_left = np.zeros(P, int)
    complaint_left = np.zeros(P, int)
    slow_left = np.zeros(P, int)
    shock_left = np.zeros(P, int)
    shock_size = np.zeros(P)
    distress_left = np.zeros(N, int)
    deceased = np.zeros(N, bool)
    sched: dict[int, list] = defaultdict(list)

    ren_rows, inv_rows, pay_rows, clm_rows, int_rows = [], [], [], [], []
    inv_seq, pay_seq, clm_seq = [0], [0], [0]

    def add_interaction(p_i, date, reason, complaint, policy_level=True):
        if date > OBS_END or date < OBS_START:
            return
        int_rows.append((rec_cust[p_i], pol_ids[p_i] if policy_level else "", date, reason, complaint))
        if complaint:
            sched[int(month_idx(date))].append(("complaint", p_i))

    for m in range(N_MONTHS):
        ms = MONTHS[m].astype("datetime64[D]")
        me = (MONTHS[m] + np.timedelta64(1, "M")).astype("datetime64[D]") - np.timedelta64(1, "D")
        ndays = int((me - ms).astype(int)) + 1
        y, mo = 2023 + m // 12, m % 12 + 1

        for kind, p_i in sched.pop(m, []):
            if kind == "denied":
                denied_left[p_i] = 6
            elif kind == "complaint":
                complaint_left[p_i] = 3
            elif kind == "slow":
                slow_left[p_i] = 3

        act = (start_m <= m) & ~terminated
        nd = (distress_left == 0) & (rng.random(N) < 0.0045)
        distress_left[nd] = rng.integers(2, 6, nd.sum())
        distress = distress_left[cust] > 0

        # ---- renewals / repricing on the policy anniversary ----
        anniv = act & (iss_m == mo) & (iss_y < y)
        chg = np.zeros(P)
        rep = anniv & (reprice_sd > 0)
        chg[rep] = np.clip(rng.normal(rp[rep], reprice_sd[rep]), -0.05, 0.25)
        term_ren = anniv & (term_years > 0) & ((y - iss_y) % np.maximum(term_years, 1) == 0)
        chg[term_ren] = rng.uniform(0.9, 1.7, term_ren.sum())
        ren_idx = np.where(rep | term_ren)[0]
        for p_i in ren_idx:
            rdate = ms + np.timedelta64(int(due_day[p_i]) - 1, "D")
            new_p = round(premium[p_i] * (1 + chg[p_i]), 2)
            ren_rows.append((pol_ids[p_i], rdate, premium[p_i], new_p,
                             "Term renewal" if term_ren[p_i] else "Annual repricing"))
            if chg[p_i] > 0.05 and rng.random() < min(0.6, chg[p_i] * 3):
                add_interaction(p_i, rdate - np.timedelta64(int(rng.integers(0, 25)), "D"),
                                "Premium increase inquiry", bool(chg[p_i] > 0.12 and rng.random() < 0.4))
        premium[ren_idx] = np.round(premium[ren_idx] * (1 + chg[ren_idx]), 2)
        big = (rep | term_ren) & (chg > 0.08)
        shock_left[big] = 3
        shock_size[big] = chg[big]

        # ---- billing & payments ----
        bill = act & ((freq == "Monthly") | (iss_m == mo))
        b_idx = np.where(bill)[0]
        due = ms + (due_day[b_idx] - 1).astype("timedelta64[D]")
        amt = np.where(freq[b_idx] == "Monthly", np.round(premium[b_idx] / 12, 2), premium[b_idx])
        p_miss = 0.003 + (1 - r_eff[b_idx]) * 0.05
        p_late = 0.02 + (1 - r_eff[b_idx]) * 0.35 + 0.05 * (shock_left[b_idx] > 0)
        dist_b = distress[b_idx]
        p_miss = np.where(dist_b, 0.45, p_miss)
        p_late = np.where(dist_b, 0.35, p_late)
        u = rng.random(len(b_idx))
        missed = u < p_miss
        late = (~missed) & (u < p_miss + p_late)
        on_time = ~missed & ~late
        offset = np.where(late, rng.integers(6, 47, len(b_idx)),
                          np.where(paym[b_idx] == "Pre-Authorized Debit", 0, rng.integers(-5, 4, len(b_idx))))
        pdate = due + offset.astype("timedelta64[D]")
        partial = (~missed) & (rng.random(len(b_idx)) < 0.008)
        paid_amt = np.where(partial, np.round(amt * rng.uniform(0.5, 0.95, len(b_idx)), 2), amt)
        dup = (~missed) & (rng.random(len(b_idx)) < 0.0025)
        for k, p_i in enumerate(b_idx):
            inv_seq[0] += 1
            inv_id = f"INV{inv_seq[0]:08d}"
            inv_rows.append((inv_id, pol_ids[p_i], due[k] - np.timedelta64(15, "D"), due[k], amt[k]))
            if not missed[k] and pdate[k] <= OBS_END:
                pay_seq[0] += 1
                pay_rows.append((f"PAY{pay_seq[0]:08d}", inv_id, pol_ids[p_i], pdate[k], paid_amt[k], paym[p_i]))
                if dup[k]:
                    pay_seq[0] += 1
                    pay_rows.append((f"PAY{pay_seq[0]:08d}", inv_id, pol_ids[p_i],
                                     pdate[k] + np.timedelta64(int(rng.integers(0, 2)), "D"), paid_amt[k], paym[p_i]))
            if late[k] and rng.random() < 0.12:
                add_interaction(p_i, pdate[k] - np.timedelta64(int(rng.integers(0, 5)), "D"), "Billing inquiry", False)
            if missed[k] and rng.random() < 0.30:
                add_interaction(p_i, due[k] + np.timedelta64(int(rng.integers(3, 20)), "D"), "Missed payment / NSF", False)
        is_annual_b = freq[b_idx] == "Annual"
        missed_consec[b_idx[missed]] += np.where(is_annual_b[missed], 2, 1)
        missed_consec[b_idx[~missed]] = 0
        late_score *= 0.75
        late_score[b_idx] += late

        # ---- claims ----
        a_idx = np.where(act)[0]
        lam = claim_rate[a_idx] * np.where(prod[a_idx] == "HDP", 1.0, np.exp(0.06 * (age_now0[a_idx] - 45)))
        n_claims = rng.poisson(lam)
        for p_i in np.repeat(a_idx, n_claims):
            c = cust[p_i]
            if deceased[c]:
                continue
            types, w = CLAIM_TYPES[prod[p_i]]
            ctype = types[rng.choice(len(types), p=w)]
            sla, tat_mu, lag_mu, deny_p, teams = CLAIM_PARAMS[ctype]
            incident = ms + np.timedelta64(int(rng.integers(0, ndays)), "D")
            reported = incident + np.timedelta64(int(rng.exponential(lag_mu)), "D")
            team = teams[rng.integers(len(teams))]
            tat = rng.gamma(2.0, tat_mu / 2.0)
            if rng.random() < 0.10:
                tat *= 2.5   # complex file
            if team == BACKLOG_TEAM and BACKLOG_FROM <= reported <= BACKLOG_TO:
                tat *= BACKLOG_MULT
            tat = max(0, int(round(tat)))
            decision = reported + np.timedelta64(tat, "D")
            tenure_m = int((incident - issue[p_i]).astype(int) / 30.4)
            if ctype in ("Critical Illness", "Short-Term Disability", "Long-Term Disability") and tenure_m < 24:
                deny_p *= 1.6
            denied = rng.random() < deny_p
            if ctype in HEALTH_AMOUNT:
                mu, sd = HEALTH_AMOUNT[ctype]
                claimed = round(float(rng.lognormal(mu, sd)), 2)
                approved = round(claimed * float(np.clip(rng.normal(0.8, 0.08), 0.5, 1.0)), 2)
            elif ctype == "Short-Term Disability":
                claimed = round(cov[p_i] * float(rng.uniform(1.5, 4)), 2)
                approved = claimed
            elif ctype == "Long-Term Disability":
                claimed = round(cov[p_i] * float(rng.uniform(6, 12)), 2)
                approved = claimed if rng.random() > 0.1 else round(claimed * 0.75, 2)
            else:
                claimed = float(cov[p_i])
                approved = claimed
            if decision > OBS_END or reported > OBS_END:
                status = "Under Review" if reported <= OBS_END and rng.random() < 0.6 else "Pending"
                dec_d, paid_d, appr, paid = np.datetime64("NaT", "D"), np.datetime64("NaT", "D"), np.nan, np.nan
            elif denied:
                status, dec_d, paid_d, appr, paid = "Denied", decision, np.datetime64("NaT", "D"), 0.0, 0.0
            else:
                status, dec_d = "Approved", decision
                paid_d = decision + np.timedelta64(int(rng.integers(1, 8)), "D")
                appr, paid = approved, approved
                if paid_d > OBS_END:
                    paid_d, paid = np.datetime64("NaT", "D"), np.nan
            if reported > OBS_END:
                continue  # not yet reported at extract time
            clm_seq[0] += 1
            clm_rows.append((f"CLM{clm_seq[0]:07d}", pol_ids[p_i], ctype, team, incident, reported, dec_d, paid_d,
                             status, claimed, appr, paid))
            if ctype == "Death Benefit":
                deceased[c] = True
                same = np.where((cust == c) & ~terminated)[0]
                terminated[same] = True
                term_date[same] = incident
                term_status[same] = "Terminated"
                term_reason[same] = "Death claim"
                continue
            if status == "Denied":
                sched[int(month_idx(decision))].append(("denied", p_i))
                if rng.random() < 0.5:
                    add_interaction(p_i, decision + np.timedelta64(int(rng.integers(1, 15)), "D"), "Claim dispute", True)
            if tat > sla:
                chase = reported + np.timedelta64(sla + int(rng.integers(0, 6)), "D")
                if chase <= OBS_END:
                    sched[int(month_idx(chase))].append(("slow", p_i))
                if rng.random() < 0.45:
                    add_interaction(p_i, chase, "Claim status inquiry", bool(rng.random() < 0.2))

        # ---- baseline service contacts ----
        act_c = np.unique(cust[act & ~terminated])
        touch = act_c[rng.random(len(act_c)) < 0.035]
        first_pol = {}
        for p_i in np.where(act & ~terminated)[0]:
            first_pol.setdefault(cust[p_i], p_i)
        for c in touch:
            reason = rng.choice(BASELINE_REASONS[0], p=BASELINE_REASONS[1])
            add_interaction(first_pol[c], ms + np.timedelta64(int(rng.integers(0, ndays)), "D"), str(reason),
                            bool(rng.random() < 0.03), policy_level=False)

        # ---- voluntary cancellation & lapse ----
        live = act & ~terminated
        tenure = (m - month_idx(issue))
        h = base_h.copy()
        h *= np.where(freq == "Monthly", 1.45, 1.0)
        h *= np.vectorize(CHANNEL_HAZ.get)(ch)
        h *= np.vectorize(PAYMETHOD_HAZ.get)(paym)
        h *= np.select([age_now0 < 30, age_now0 < 45, age_now0 < 60], [1.35, 1.1, 0.9], 0.8)
        h *= np.select([tenure < 12, tenure < 36, tenure > 120], [1.6, 1.2, 0.75], 1.0)
        h *= 1 + 0.6 * late_score
        h *= np.where(denied_left > 0, 2.2, 1.0)
        h *= np.where(complaint_left > 0, 1.8, 1.0)
        h *= np.where(slow_left > 0, 1.3, 1.0)
        h *= np.where(shock_left > 0, 1 + price_sens[cust] * np.minimum(shock_size * 12, 15), 1.0)
        h *= np.where(distress, 1.5, 1.0)
        h *= np.where(multi, 0.75, 1.0)
        h = np.minimum(h, 0.35)
        cancel = live & (rng.random(P) < h)
        lapse = live & ~cancel & (missed_consec >= 2)
        for p_i in np.where(cancel)[0]:
            terminated[p_i] = True
            term_date[p_i] = ms + np.timedelta64(int(rng.integers(0, ndays)), "D")
            term_status[p_i] = "Cancelled"
            if shock_left[p_i] > 0:
                r = "Premium increase"
            elif denied_left[p_i] > 0:
                r = "Claim experience"
            elif complaint_left[p_i] > 0 or slow_left[p_i] > 0:
                r = "Service dissatisfaction"
            elif distress[p_i]:
                r = "Affordability"
            else:
                r = rng.choice(["Switched provider", "No longer needed", "Affordability", "Other"], p=[0.35, 0.30, 0.15, 0.20])
            term_reason[p_i] = str(r)
        terminated[lapse] = True
        term_date[lapse] = me
        term_status[lapse] = "Lapsed"
        term_reason[lapse] = "Non-payment"

        for arr in (denied_left, complaint_left, slow_left, shock_left):
            np.subtract(arr, 1, out=arr, where=arr > 0)
        np.subtract(distress_left, 1, out=distress_left, where=distress_left > 0)

    status = np.where(terminated, term_status, "Active")

    # ======================================================================================
    # Build raw extracts and inject the data-quality problems each source system really has
    # ======================================================================================
    out = {}

    # ---- products ----
    out["product_catalog/products.csv"] = pd.DataFrame({
        "product_code": PRODUCTS.code, "product_name": PRODUCTS.name + np.where(PRODUCTS.code == "UL", "  ", ""),
        "product_line": PRODUCTS.line, "term_years": PRODUCTS.term_years,
        "reprices_annually": np.where(PRODUCTS.reprice_mu > 0, "Y", "N"), "active_for_sale": "Y",
    })

    # ---- agents ----
    agx = ag.copy()
    m = rng.random(len(agx)) < 0.12
    agx.loc[m, "channel"] = agx.loc[m, "channel"].str.upper()
    agx["hire_date"] = d2s(agx.hire_date.to_numpy())
    agx = pd.concat([agx, agx.sample(2, random_state=seed)], ignore_index=True)  # two double-loaded rows
    out["distribution/agents.csv"] = agx.drop(columns=["region"])

    # ---- customers (CRM) ----
    def fmt_phone(p, style):
        a, b, c = p[:3], p[3:6], p[6:]
        return [f"+1{a}{b}{c}", f"({a}) {b}-{c}", f"{a}-{b}-{c}", f"{a}{b}{c}", f"+1 {a} {b} {c}", f"{a}.{b}.{c}"][style]

    def fmt_dob(d, style):
        ts = pd.Timestamp(d)
        return [ts.strftime("%Y-%m-%d"), ts.strftime("%Y/%m/%d"), ts.strftime("%b %d, %Y")][style]

    cust_since = np.full(N, OBS_END, dtype="datetime64[D]")
    np.minimum.at(cust_since, cust, issue)
    cust_since = cust_since - rng.integers(0, 30, N).astype("timedelta64[D]")

    rows = []
    for i in range(N):
        rows.append([cust_ids[i], first[i], last[i], fmt_dob(dob[i], rng.choice(3, p=[0.90, 0.06, 0.04])),
                     gender[i], prov[i], city[i], postal[i], email[i], phone[i], lang[i], cust_since[i]])
    for i, did in dup_ids.items():
        fn, ln, em = first[i], last[i], email[i]
        v = rng.random()
        if v < 0.3:
            fn = fn.upper()
        elif v < 0.5:
            fn = f" {fn} "
        elif v < 0.6:
            ln = ln.lower()
        em = "" if rng.random() < 0.3 else (em.upper() if rng.random() < 0.4 else em)
        rows.append([did, fn, ln, fmt_dob(dob[i], rng.choice(3, p=[0.6, 0.25, 0.15])), gender[i],
                     PROV_MESSY[prov[i]][rng.integers(3)], city[i], postal[i], em, phone[i], lang[i],
                     cust_since[i] + np.timedelta64(int(rng.integers(30, 900)), "D")])
    cdf = pd.DataFrame(rows, columns=["customer_id", "first_name", "last_name", "date_of_birth", "gender", "province",
                                      "city", "postal_code", "email", "phone", "preferred_language", "customer_since"])
    n = len(cdf)
    # formatting mess that accumulates over years of manual entry
    sel = rng.random(n) < 0.05
    cdf.loc[sel, "last_name"] = cdf.loc[sel, "last_name"].str.upper()
    sel = rng.random(n) < 0.03
    cdf.loc[sel, "first_name"] = cdf.loc[sel, "first_name"] + " "
    sel = rng.random(n) < 0.18
    cdf.loc[sel, "province"] = [PROV_MESSY[p][rng.integers(3)] if p in PROV_MESSY else p for p in cdf.loc[sel, "province"]]
    cdf["phone"] = [fmt_phone(p, rng.choice(6, p=[0.40, 0.18, 0.15, 0.08, 0.07, 0.12])) for p in cdf.phone]
    sel = rng.random(n) < 0.02
    cdf.loc[sel, "phone"] = ""
    sel = rng.random(n) < 0.04
    cdf.loc[sel, "email"] = ""
    sel = rng.random(n) < 0.05
    cdf.loc[sel, "email"] = cdf.loc[sel, "email"].str.upper()
    sel = rng.random(n) < 0.04
    cdf.loc[sel, "gender"] = cdf.loc[sel, "gender"].map({"F": "Female", "M": "Male", "X": "x"})
    cdf["customer_since"] = d2s(cdf.customer_since.to_numpy())
    out["crm/customers.csv"] = cdf.sample(frac=1, random_state=seed).reset_index(drop=True)

    # ---- policies ----
    def fmt_money(x):
        return f"${x:,.2f}"

    pdf = pd.DataFrame({
        "policy_id": pol_ids, "customer_id": rec_cust, "product_code": prod, "agent_id": agent_of,
        "issue_date": d2s(issue), "payment_frequency": freq, "payment_method": paym,
        "coverage_amount": cov.astype(int), "annual_premium": premium.astype(object),
        "policy_status": status, "status_date": d2s(term_date), "termination_reason": term_reason,
    })
    n = len(pdf)
    sel = rng.random(n) < 0.06
    pdf.loc[sel, "issue_date"] = pd.to_datetime(pdf.loc[sel, "issue_date"]).dt.strftime("%m/%d/%Y")
    sel = rng.random(n) < 0.08
    pdf.loc[sel, "annual_premium"] = [fmt_money(x) for x in pdf.loc[sel, "annual_premium"]]
    sel = rng.random(n) < 0.10
    pdf.loc[sel, "policy_status"] = [s.upper() if rng.random() < 0.5 else s.lower() for s in pdf.loc[sel, "policy_status"]]
    sel = rng.random(n) < 0.12
    pdf.loc[sel, "payment_frequency"] = pdf.loc[sel, "payment_frequency"].map(
        {"Monthly": rng.choice(["M", "MONTHLY", "monthly"]), "Annual": rng.choice(["A", "Annually", "ANNUAL"])})
    sel = rng.random(n) < 0.004
    pdf.loc[sel, "agent_id"] = [f"AG{rng.integers(7000, 7999)}" for _ in range(sel.sum())]  # agent not in master
    pdf = pd.concat([pdf, pdf.sample(frac=0.004, random_state=seed)], ignore_index=True)  # double-loaded rows
    out["policy_admin/policies.csv"] = pdf.sample(frac=1, random_state=seed + 1).reset_index(drop=True)

    rdf = pd.DataFrame(ren_rows, columns=["policy_id", "renewal_date", "previous_annual_premium",
                                          "new_annual_premium", "renewal_type"])
    rdf.insert(0, "renewal_id", [f"REN{i + 1:07d}" for i in range(len(rdf))])
    rdf["renewal_date"] = d2s(rdf.renewal_date.to_numpy())
    out["policy_admin/policy_renewals.csv"] = rdf

    # ---- billing ----
    idf = pd.DataFrame(inv_rows, columns=["invoice_id", "policy_id", "invoice_date", "due_date", "amount_due"])
    idf["invoice_date"] = d2s(idf.invoice_date.to_numpy())
    idf["due_date"] = d2s(idf.due_date.to_numpy())
    legacy = idf.due_date < "2023-04-01"   # Q1-2023 batch came from the old billing platform
    idf.loc[legacy, "due_date"] = idf.loc[legacy, "due_date"].str.replace("-", "", regex=False)
    idf.loc[legacy, "invoice_date"] = idf.loc[legacy, "invoice_date"].str.replace("-", "", regex=False)
    idf["currency"] = "CAD"
    out["billing/invoices.csv"] = idf

    # ---- payments ----
    pydf = pd.DataFrame(pay_rows, columns=["payment_id", "invoice_id", "policy_id", "payment_date", "amount_paid", "payment_method"])
    pydf["payment_date"] = d2s(pydf.payment_date.to_numpy())
    sel = rng.random(len(pydf)) < 0.001  # keying errors: invoice reference that does not exist
    pydf.loc[sel, "invoice_id"] = [f"INV{rng.integers(90_000_000, 99_999_999)}" for _ in range(sel.sum())]
    pydf["processor_ref"] = [f"TX{rng.integers(10**9, 10**10)}" for _ in range(len(pydf))]
    out["payments/payments.csv"] = pydf

    # ---- claims ----
    cl = pd.DataFrame(clm_rows, columns=["claim_id", "policy_id", "claim_type", "adjuster_team", "incident_date",
                                         "reported_date", "decision_date", "paid_date", "claim_status",
                                         "claimed_amount", "approved_amount", "paid_amount"])
    for c in ("incident_date", "reported_date", "decision_date", "paid_date"):
        cl[c] = d2s(cl[c].to_numpy())
    n = len(cl)
    code_map = {"Approved": ["APPROVED", "APPR", "approved"], "Denied": ["DENIED", "DEN", "Declined"],
                "Pending": ["PEND", "PENDING", "pending"], "Under Review": ["IN REVIEW", "UNDER_REVIEW", "In Review"]}
    sel = rng.random(n) < 0.15
    cl.loc[sel, "claim_status"] = [code_map[s][rng.integers(3)] for s in cl.loc[sel, "claim_status"]]
    sel = rng.random(n) < 0.06
    cl.loc[sel, "adjuster_team"] = cl.loc[sel, "adjuster_team"].str.upper().str.replace(" ", "-", regex=False)
    bad = (rng.random(n) < 0.004) & (cl.decision_date != "")
    cl.loc[bad, "decision_date"] = [d2s(np.array([np.datetime64(r) - np.timedelta64(int(rng.integers(1, 30)), "D")]))[0]
                                    for r in cl.loc[bad, "reported_date"]]
    cl["claimed_amount"] = cl.claimed_amount.astype(object)
    sel = rng.random(n) < 0.003
    cl.loc[sel, "claimed_amount"] = ""
    cl = pd.concat([cl, cl.sample(frac=0.005, random_state=seed)], ignore_index=True)  # interface re-sends
    out["claims/claims.csv"] = cl.sample(frac=1, random_state=seed + 2).reset_index(drop=True)

    # ---- contact centre ----
    it = pd.DataFrame(int_rows, columns=["customer_id", "policy_id", "interaction_date", "reason", "is_complaint"])
    it = it.sort_values("interaction_date", kind="stable").reset_index(drop=True)
    n = len(it)
    it.insert(0, "interaction_id", [f"INT{i + 1:07d}" for i in range(n)])
    it["channel"] = rng.choice(INTERACTION_CHANNELS[0], size=n, p=INTERACTION_CHANNELS[1])
    secs = rng.integers(8 * 3600, 20 * 3600, n).astype("timedelta64[s]")
    it["interaction_ts"] = np.datetime_as_string(it.interaction_date.to_numpy().astype("datetime64[s]") + secs, unit="s")
    it["handle_time_min"] = np.round(np.where(it.is_complaint, rng.gamma(4, 6, n), rng.gamma(3, 3.2, n)), 1)
    cs_bad = rng.choice([1, 2, 3], size=n, p=[0.45, 0.40, 0.15])
    cs_ok = rng.choice([2, 3, 4, 5], size=n, p=[0.05, 0.17, 0.43, 0.35])
    csat = np.where(it.is_complaint, cs_bad, cs_ok).astype(object)
    csat[rng.random(n) < 0.35] = ""            # no survey response
    csat[rng.random(n) < 0.004] = rng.choice([0, 6, 9])  # out-of-range values from a survey-tool bug
    it["csat_score"] = csat
    it["complaint_flag"] = np.where(it.is_complaint, "Y", "N")
    it["resolved_first_contact"] = np.where(rng.random(n) < np.where(it.is_complaint, 0.45, 0.82), "Y", "N")
    sel = rng.random(n) < 0.10
    it.loc[sel, "channel"] = [{"Phone": rng.choice(["PHONE", "phone", "Phone Call"]), "Email": "E-mail",
                               "Chat": "Live Chat", "Advisor/Branch": "Branch"}[c] for c in it.loc[sel, "channel"]]
    it = it.drop(columns=["interaction_date", "is_complaint"])
    it = it[["interaction_id", "customer_id", "policy_id", "interaction_ts", "channel", "reason",
             "handle_time_min", "csat_score", "complaint_flag", "resolved_first_contact"]]
    it = pd.concat([it, it.sample(frac=0.003, random_state=seed)], ignore_index=True)
    out["contact_centre/interactions.csv"] = it

    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--customers", type=int, default=12_000)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    tables = generate(args.customers, args.seed)
    total = 0
    for rel, df in tables.items():
        path = RAW / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(path, index=False)
        total += len(df)
        print(f"  {rel:<38} {len(df):>9,} rows")
    print(f"  {'TOTAL':<38} {total:>9,} rows across {len({r.split('/')[0] for r in tables})} source systems")


if __name__ == "__main__":
    main()
