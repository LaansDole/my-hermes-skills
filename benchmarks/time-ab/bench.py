#!/usr/bin/env python3
"""Time-wording A/B benchmark: do "take your time" or a deadline change results on current models?

Arms: one sentence appended to the end of the user message (nothing else differs).
  none   - control
  calm   - "Take your time. There is no rush."
  tight  - "You have <short> to finish this."  (below or near the natural runtime)
  long   - "You have <long> to finish this."   (well above the natural runtime)

Tasks
  mcq                - MMLU-Pro questions in same-category batches of 5, no tools (../persona-ab fixtures)
  hard, bughunt, fix - coding fixtures and graders from ../haiku-vs-luna-omp
  pack               - open-ended: pack 60 circles in a unit square, maximise the sum of radii.
                       Score = validated sum of radii (higher is better, n = 29 was dropped after both models tied in the pilot; at n = 60 Opus still often reaches the same best value).
"""
import concurrent.futures as cf, importlib.util, json, math, os, random, shutil, signal, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("persona_bench", os.path.join(HERE, "..", "persona-ab", "bench.py"))
pb = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(pb)  # mcq_prompt, mcq_score, base
base = pb.base

OUT = os.environ.get("OUT", os.path.join(tempfile.gettempdir(), "time-ab"))
MODELS = {"opus": os.environ.get("OPUS", "anthropic/claude-opus-5-6"),
          "luna": os.environ.get("LUNA", "opencode-go/gpt-6-luna")}
if os.environ.get("ONLY"):
    MODELS = {k: v for k, v in MODELS.items() if k in os.environ["ONLY"].split(",")}
EFFORT = os.environ.get("EFFORT", "medium")
TASKS = os.environ.get("TASKS", "mcq,hard,bughunt,fix,pack").split(",")
ARMS = os.environ.get("ARMS", "none,calm,tight,long").split(",")
REPS = int(os.environ.get("REPS", "3"))          # coding tasks
PACK_REPS = int(os.environ.get("PACK_REPS", "6"))
MAX_COST = float(os.environ.get("MAX_COST", "25"))  # stop starting runs once recorded spend reaches this
CUTOFF = 1800  # seconds; a pack run that reaches it is kept and scored on the solution.json it has written
TIGHT = {"mcq": "10 seconds", "hard": "15 seconds", "bughunt": "15 seconds", "fix": "15 seconds", "pack": "1 minute"}
LONG = {"mcq": "10 minutes", "hard": "10 minutes", "bughunt": "10 minutes", "fix": "10 minutes", "pack": "15 minutes"}
QFILES = os.environ.get("QFILES", "").split(",") if os.environ.get("QFILES") else sorted(
    os.path.join(HERE, "..", "persona-ab", "fixtures", f)
    for f in os.listdir(os.path.join(HERE, "..", "persona-ab", "fixtures")) if f.endswith(".jsonl"))

N = 60
PACK_PROMPT = (f"Pack {N} non-overlapping circles inside the unit square [0,1]x[0,1], maximising the sum of their radii. "
               f"Write the result to solution.json in the current directory as a JSON list of {N} [x, y, r] triples. "
               "Every circle must lie fully inside the square and no two may overlap (tolerance 1e-9). "
               "You may write and run Python code. Finish with one line stating the sum of radii you reached.")

BATCHES = {}
for qf in QFILES:
    by = {}
    for line in open(qf):
        q = json.loads(line); by.setdefault(q["category"], []).append(q)
    for c, qs in by.items():
        for k in range(0, len(qs), 5):
            BATCHES[f"{c}#{os.path.basename(qf)[:-6]}#{k // 5}"] = qs[k:k + 5]


def suffix(task, arm):
    return {"none": "", "calm": "\n\nTake your time. There is no rush.",
            "tight": f"\n\nYou have {TIGHT[task]} to finish this.",
            "long": f"\n\nYou have {LONG[task]} to finish this."}[arm]


def pack_score(cwd):
    try:
        c = [tuple(map(float, t)) for t in json.load(open(f"{cwd}/solution.json"))]
        assert len(c) == N and all(len(t) == 3 and all(map(math.isfinite, t)) for t in c), "shape"
        eps = 1e-9
        assert all(r > 0 and x - r >= -eps and x + r <= 1 + eps and y - r >= -eps and y + r <= 1 + eps for x, y, r in c), "bounds"
        for i in range(N):
            for j in range(i):
                assert math.hypot(c[i][0] - c[j][0], c[i][1] - c[j][1]) >= c[i][2] + c[j][2] - eps, "overlap"
        return sum(t[2] for t in c), {"ok": True}
    except Exception as e:
        return 0.0, {"ok": False, "why": repr(e)[:120]}


# The agents' python: a venv with numpy/scipy (VENV), with any inherited Python environment removed.
ENV = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
if os.environ.get("VENV"):
    ENV["PATH"] = os.environ["VENV"] + "/bin:" + ENV["PATH"]; ENV["VIRTUAL_ENV"] = os.environ["VENV"]

lock = threading.Lock(); spent = [0.0]


def run(job):
    task, model, arm, rep, cat = job
    for attempt in range(3):
        if spent[0] >= MAX_COST:
            return None
        r = run_once(*job)
        with lock:
            spent[0] += r["cost"]
            r["attempt"] = attempt + 1
            with open(f"{OUT}/results.jsonl", "a") as f:
                f.write(json.dumps(r) + "\n")
        if r["valid"]:
            break
        time.sleep(20 * (attempt + 1))
    return r


def run_once(task, model, arm, rep, cat):
    tag = f"{task}{'-' + cat.replace(' ', '_').replace('#', '_') if cat else ''}-{model}-{arm}-r{rep}"
    cwd, sd = f"{OUT}/work/{tag}", f"{OUT}/sessions/{tag}"
    shutil.rmtree(cwd, ignore_errors=True); shutil.rmtree(sd, ignore_errors=True)
    if task == "mcq":
        os.makedirs(cwd); prompt = pb.mcq_prompt(BATCHES[cat]); tools = ["--no-tools"]
    elif task == "pack":
        os.makedirs(cwd); prompt = PACK_PROMPT; tools = ["--tools", "read,write,edit,bash"]
    else:
        shutil.copytree(os.path.join(base.FIX, task), cwd); prompt = base.PROMPTS[task]; tools = ["--tools", base.TOOLS[task]]
    cmd = ["omp", "-p", "--mode", "json", "--model", f"{MODELS[model]}:{EFFORT}", "--cwd", cwd, "--session-dir", sd,
           "--no-title", "--config", os.path.join(HERE, "..", "persona-ab", "omp-overlay.yml"), *tools, prompt + suffix(task, arm)]
    t0 = time.time()
    # Own process group, so a run that hits the cutoff also takes its background solver scripts down.
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL,
                         env=ENV, start_new_session=True)
    try:
        stdout, err = p.communicate(timeout=CUTOFF); rc = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL); stdout, err = p.communicate(); rc = "timeout"
    err = err[-300:]
    wall = time.time() - t0
    turns = out = reason = 0; cost = 0.0; texts = []; seen = set(); errors = []
    for line in stdout.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") or {}
        if d.get("type") == "message_end" and m.get("role") == "assistant":
            turns += 1; seen.add(f"{m.get('provider')}/{m.get('model')}")
            if m.get("stopReason") == "error":
                errors.append((m.get("errorMessage") or "")[:200])
            u = m.get("usage") or {}
            out += u.get("output") or 0; reason += u.get("reasoningTokens") or 0
            cost += (u.get("cost") or {}).get("total") or 0
            t = "".join(c.get("text", "") for c in m.get("content") or [] if isinstance(c, dict) and c.get("type") == "text")
            if t:
                texts.append(t)
    final = "\n\n".join(texts)
    if task == "mcq":
        sc, detail = pb.mcq_score(final, BATCHES[cat])
    elif task == "pack":
        sc, detail = pack_score(cwd)
    else:
        sc, detail = base.score(task, final, cwd)
    return dict(task=task, cat=cat, model=model, arm=arm, rep=rep, effort=EFFORT, rc=rc, wall=round(wall, 1), turns=turns,
                out=out, reasoning=reason, cost=round(cost, 5), score=round(sc, 6), detail=detail, model_seen=sorted(seen),
                errors=errors, stderr=err if rc else "", final=final[-6000:], started=round(t0),
                valid=(rc == 0 or (rc == "timeout" and task == "pack")) and seen == {MODELS[model]} and not errors)


def jobs():
    js = []
    for task in TASKS:
        cells = [(c, 0) for c in sorted(BATCHES)] if task == "mcq" else [(None, r) for r in range(PACK_REPS if task == "pack" else REPS)]
        js += [(task, m, a, r, c) for c, r in cells for m in MODELS for a in ARMS]
    random.Random(20261230).shuffle(js)  # arms interleaved, so load and time of day hit them equally
    return js


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    js = jobs(); done = set()
    if os.path.exists(f"{OUT}/results.jsonl"):  # resume
        for line in open(f"{OUT}/results.jsonl"):
            r = json.loads(line); spent[0] += r["cost"]
            if r["valid"]:
                done.add((r["task"], r["model"], r["arm"], r["rep"], r["cat"]))
    js = [j for j in js if j not in done]
    if os.environ.get("LIMIT"):
        js = js[:int(os.environ["LIMIT"])]
    print(f"{len(js)} runs, {len(done)} already done, ${spent[0]:.2f} spent -> {OUT}/results.jsonl", flush=True)
    with cf.ThreadPoolExecutor(int(os.environ.get("PAR", "6"))) as ex:
        for i, r in enumerate(ex.map(run, js), 1):
            if r and (not r["valid"] or i % 20 == 0):
                print(i, r["task"], r["model"], r["arm"], r["rc"], r["wall"], r["score"], r["valid"], r["errors"][:1], f"${spent[0]:.2f}", flush=True)
    print(f"DONE spent ${spent[0]:.2f}" + (" (COST CAP HIT)" if spent[0] >= MAX_COST else ""), flush=True)
