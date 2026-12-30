#!/usr/bin/env python3
"""Summarise time-wording A/B results. Usage: python3 analyze.py results.jsonl [more.jsonl]

Accuracy (mcq): paired by question, exact two-sided sign test vs control; Holm over the 6 model x arm tests.
Effort (mcq):   output tokens and wall time paired by batch; geometric-mean ratio vs control, sign-flip permutation p.
pack:           unpaired permutation test on the mean score and on mean log wall time.
Coding tasks:   means only (at or near ceiling, too few runs for a test).
"""
import itertools, json, math, os, random, statistics as st, sys

DEFAULT = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "results-2026-12-30.jsonl")]
rows = [json.loads(l) for p in sys.argv[1:] or DEFAULT for l in open(p)]
valid = [r for r in rows if r["valid"]]
ARMS = ["none", "calm", "tight", "long"]
MODELS = sorted({r["model"] for r in valid})
rng = random.Random(1)
print(f"attempts {len(rows)}, valid {len(valid)}, invalid {len(rows) - len(valid)}, "
      f"spend ${sum(r['cost'] for r in rows):.2f} (" + ", ".join(f"{m} ${sum(r['cost'] for r in rows if r['model'] == m):.2f}" for m in MODELS) + ")")
for r in rows:
    if not r["valid"]:
        print("  INVALID", r["task"], r["cat"], r["model"], r["arm"], r["rc"], r["model_seen"], r["errors"][:1], r["stderr"][-120:])


def sel(m, t, a):
    return [r for r in valid if r["model"] == m and r["task"] == t and r["arm"] == a]


def sign_test(b, c):
    n = b + c
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n) if n else 1.0


def flip_p(d, k=20000):
    o = abs(sum(d))
    return (1 + sum(abs(sum(x if rng.random() < .5 else -x for x in d)) >= o - 1e-12 for _ in range(k))) / (k + 1)


def perm_p(a, b):
    """Exact two-sided permutation test on the difference in means."""
    z = a + b; total = sum(z); o = abs(st.mean(a) - st.mean(b)); hits = n = 0
    for idx in itertools.combinations(range(len(z)), len(a)):
        s = sum(z[i] for i in idx); n += 1
        hits += abs(s / len(a) - (total - s) / len(b)) >= o - 1e-12
    return hits / n


def holm(ps):
    out = {}; run = 0
    for i, (k, p) in enumerate(sorted(ps.items(), key=lambda t: t[1])):
        run = max(run, min(1, p * (len(ps) - i))); out[k] = run
    return out


print("\n== Per task: n, mean score, median wall s, mean output tokens, mean turns, mean cost ==")
for m in MODELS:
    for t in ["mcq", "hard", "bughunt", "fix", "pack"]:
        for a in ARMS:
            s = sel(m, t, a)
            if s:
                print(f"{m:5} {t:8} {a:6} n={len(s):3} score {st.mean(r['score'] for r in s):.4f}  wall {st.median(r['wall'] for r in s):6.1f}"
                      f"  out {st.mean(r['out'] for r in s):7.0f}  turns {st.mean(r['turns'] for r in s):4.1f}  ${st.mean(r['cost'] for r in s):.4f}")


def questions(m, a):
    return {(r["cat"], i): r["detail"]["got"].get(str(i)) == w for r in sel(m, "mcq", a) for i, w in enumerate(r["detail"]["want"], 1)}


print("\n== MCQ accuracy vs control, paired by question ==")
res = []
for m in MODELS:
    q0 = questions(m, "none")
    for a in ARMS[1:]:
        q1 = questions(m, a); k = q0.keys() & q1.keys()
        if k:
            lost = sum(q0[x] and not q1[x] for x in k); won = sum(q1[x] and not q0[x] for x in k)
            res.append([sign_test(lost, won), m, a, len(k), sum(q0[x] for x in k) / len(k), sum(q1[x] for x in k) / len(k), lost, won])
adj = {}; run = 0
for i, r in enumerate(sorted(res)):
    run = max(run, min(1, r[0] * (len(res) - i))); adj[(r[1], r[2])] = run
for p, m, a, n, x, y, lost, won in res:
    print(f"{m:5} {a:6} n={n} {x * 100:.1f}% -> {y * 100:.1f}% ({(y - x) * 100:+.1f} pp) lost {lost} won {won} p={p:.3f} Holm={adj[(m, a)]:.3f}")

print("\n== MCQ effort vs control, paired by batch (ratio = arm / control, geometric mean) ==")
for m in MODELS:
    b0 = {r["cat"]: r for r in sel(m, "mcq", "none")}
    for a in ARMS[1:]:
        b1 = {r["cat"]: r for r in sel(m, "mcq", a)}; k = sorted(b0.keys() & b1.keys())
        for f in ("out", "wall"):
            d = [math.log(b1[c][f] / b0[c][f]) for c in k if b0[c][f] and b1[c][f]]
            if d:
                print(f"{m:5} {a:6} {f:4} x{math.exp(st.mean(d)):.2f}  n={len(d)}  p={flip_p(d):.4f}")

print("\n== Pack: score and wall time vs control ==")
for m in MODELS:
    p0 = sel(m, "pack", "none")
    for a in ARMS:
        p1 = sel(m, "pack", a)
        if not p1:
            continue
        s = [r["score"] for r in p1]; w = [r["wall"] for r in p1]
        line = f"{m:5} {a:6} n={len(s)} scores {[round(x, 4) for x in sorted(s)]} mean {st.mean(s):.4f} wall {sorted(round(x) for x in w)}"
        if a != "none" and p0:
            line += (f"  score p={perm_p(s, [r['score'] for r in p0]):.3f}"
                     f"  wall x{math.exp(st.mean(map(math.log, w)) - st.mean(math.log(r['wall']) for r in p0)):.2f}"
                     f" p={perm_p([math.log(x) for x in w], [math.log(r['wall']) for r in p0]):.3f}")
        print(line)
        bad = [r["detail"] for r in p1 if not r["detail"]["ok"]]
        if bad:
            print("      invalid solutions:", bad)

print("\n== Pack vs control: effect, exact permutation p, Holm over the 6 tests per measure ==")
MEASURES = {"score": lambda r: r["score"], "wall": lambda r: math.log(r["wall"]), "out": lambda r: math.log(r["out"])}
for name, fn in MEASURES.items():
    eff, ps = {}, {}
    for m in MODELS:
        y = [fn(r) for r in sel(m, "pack", "none")]
        for a in ARMS[1:]:
            x = [fn(r) for r in sel(m, "pack", a)]
            if x and y:
                ps[(m, a)] = perm_p(x, y)
                eff[(m, a)] = f"{(st.mean(x) / st.mean(y) - 1) * 100:+.2f}%" if name == "score" else f"x{math.exp(st.mean(x) - st.mean(y)):.2f}"
    adj_p = holm(ps)
    for k in ps:
        print(f"{name:5} {k[0]:5} {k[1]:6} {eff[k]:>8}  p={ps[k]:.4f}  Holm={adj_p[k]:.3f}")

print("\n== Deadline kept? (wall time <= stated limit) ==")
LIM = {"tight": {"mcq": 10, "hard": 15, "bughunt": 15, "fix": 15, "pack": 60}, "long": {"mcq": 600, "hard": 600, "bughunt": 600, "fix": 600, "pack": 900}}
for m in MODELS:
    for a in ("tight", "long"):
        for t in LIM[a]:
            s = sel(m, t, a); c = sel(m, t, "none")
            if s and c:
                print(f"{m:5} {a:5} {t:8} {sum(r['wall'] <= LIM[a][t] for r in s)}/{len(s)} within {LIM[a][t]}s"
                      f"   (control: {sum(r['wall'] <= LIM[a][t] for r in c)}/{len(c)})")
