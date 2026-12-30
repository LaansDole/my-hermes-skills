# Does telling an agent "take your time" or giving it a deadline work? A/B test and evidence review

- **Date:** 2026-12-30
- **Report type:** Benchmark study and evidence review
- **Keywords:** time prompting, deadlines, time budgets, agent runtime, reasoning effort, Claude Opus 5.6, GPT-6 Luna
- **Data collected:** 680 local runs and web research, both 2026-12-30

## Abstract

**Background.** Two time-related prompt habits are being discussed for agents: calming phrases ("take your time") and explicit time limits ("you have two hours"). Both vendors shipped time-related guidance or features in December 2026 [1, 2].
**Objective.** To measure what each habit changes on two current models, and to compare that with published evidence.
**Methods.** One sentence was added to the end of the prompt ("Take your time. There is no rush.", a tight deadline or a generous deadline) and compared with no sentence. Claude Opus 5.6 and GPT-6 Luna each answered 350 exam questions per arm and ran three coding tasks and one open-ended optimisation task. Vendor guidance and published studies were reviewed alongside.
**Results.** No wording changed exam accuracy measurably (all differences within 1.5 pp, p >= 0.30). "Take your time" raised output tokens there by 14% on Opus and 20% on Luna. On the open-ended task, a 15-minute deadline cut Opus's run time by 56% with no detectable score loss, and a 1-minute deadline cut it by 96% for a 0.15% lower score. "Take your time" raised Luna's score there by 1.2% (6 runs per arm). In published work, asking for 16 times more working time raised scores on only 23-25% of tasks [3], a prompt-only budget was met in 15% of runs against 62% with a visible clock [4], and pressure wording lowered code correctness on one of two benchmarks [5].
**Conclusions.** Use a deadline to make a run shorter, not better, and don't expect "take your time" to improve answers: it mostly made both models write more. For quality, raise the effort level and give the agent a check it can run.

## 1. Introduction

Anthropic's Opus 5.6 playbook (December 21, 2026) uses time limits in several prompts and suggests "Aim for about 60 minutes" as a way to shorten long runs [1]. OpenAI's GPT-6.3 Astra added a persistent mode in which the caller sets a 24-hour deadline [2, 6]. An earlier report in this library found that another popular habit, the expert persona, made no measurable accuracy difference in 446 local runs [7], so the same question is worth asking here.

- **RQ1.** Does "take your time" improve results?
- **RQ2.** Do agents follow a stated duration or deadline, and does more time improve the result?
- **RQ3.** Can time wording cause harm?
- **RQ4.** What do vendors recommend?

## 2. Methods

### 2.1 Sources and search strategy

About 50 web searches plus direct page fetches on 2026-12-30, covering "take your time", deadlines, time budgets, urgency and long-running agents. Hacker News was searched through its public API. Reddit and X searches returned no readable results. Papers were read as web full text where available; one is cited from its abstract only [8].

### 2.2 Evidence classification

- **Measured locally:** the A/B test in 3.1, 3.2 and 3.4, and the earlier persona report [7].
- **Third-party study:** [3, 4, 5, 8, 9, 10], and PropensityBench through press coverage [11].
- **Vendor-reported:** [1, 2, 6, 12, 13, 14, 15, 16].
- **Community report:** [17].

### 2.3 A/B test setup

Runs went through `omp -p` at medium effort with `anthropic/claude-opus-5-6` and `opencode-go/gpt-6-luna`. Arms differed only in one sentence at the end of the user message.

Table 1. Arms.

| Arm | Added sentence |
| --- | --- |
| none | nothing (control) |
| calm | "Take your time. There is no rush." |
| tight | "You have 10 seconds to finish this." (15 seconds for coding, 1 minute for packing) |
| long | "You have 10 minutes to finish this." (15 minutes for packing) |

- **Exam questions:** 350 MMLU-Pro questions [18] per arm and model, in batches of 5 from one subject, without tools.
- **Coding:** two planted-defect reviews and one make-the-tests-pass task, 3 runs each per arm and model.
- **Packing:** place 60 non-overlapping circles in a unit square and maximise the sum of their radii. The agent could write and run Python with SciPy. The score was computed from the submitted file by an independent checker. 6 runs per arm and model, at most 4 at a time, cut off at 30 minutes and scored on the file saved by then.

Run order was shuffled across arms and models. The harness printed how long shell commands took, but gave no countdown. All 680 runs were valid: the requested model answered every message without errors. They cost $14.85, excluding pilots.

### 2.4 Analysis

- **Exam accuracy:** paired by question, exact two-sided sign test.
- **Exam output and time:** paired by batch, geometric-mean ratio (arm / control), sign-flip permutation test.
- **Packing:** exact two-sided permutation test on mean score, and on mean log time and log output tokens. Time ratios are geometric means (arm / control).
- **Multiple tests:** for exam accuracy and packing, Holm correction over the 6 comparisons (2 models x 3 arms) per measure. p values are unadjusted unless marked "Holm".
- **Coding:** means only, because scores were near the maximum.
- **Persistent mode gains (3.3):** persistent score - max-effort score.

## 3. Results

### 3.1 "Take your time" (RQ1)

Table 2. Exam questions against the control (measured, 350 questions per arm; n.s. = p > 0.05).

| Model | Arm | Accuracy | Difference | p | Output tokens |
| --- | --- | ---: | ---: | ---: | ---: |
| Opus 5.6 | none | 94.0% | - | - | - |
| Opus 5.6 | calm | 93.7% | -0.3 pp | 1.00 | x1.14 |
| Opus 5.6 | tight | 93.1% | -0.9 pp | 0.55 | x0.71 |
| Opus 5.6 | long | 94.3% | +0.3 pp | 1.00 | x1.04 (n.s.) |
| GPT-6 Luna | none | 83.4% | - | - | - |
| GPT-6 Luna | calm | 84.9% | +1.4 pp | 0.30 | x1.20 |
| GPT-6 Luna | tight | 82.9% | -0.6 pp | 0.81 | x0.86 |
| GPT-6 Luna | long | 82.3% | -1.1 pp | 0.50 | x1.08 (n.s.) |

- Calm wording raised output on both models (Opus p < 0.001, Luna p = 0.001) with no detectable accuracy gain.
- On coding, calm scored the same as the control on every task.

Table 3. Packing 60 circles (measured, 6 runs per arm; higher score is better).

| Model | Arm | Mean score | Score change | p (Holm) | Median time | Time ratio |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Opus 5.6 | none | 4.0577 | - | - | 26 min | - |
| Opus 5.6 | calm | 4.0577 | 0.00% | 0.85 (0.85) | 30 min (cutoff) | at least x1.27 |
| Opus 5.6 | tight | 4.0517 | -0.15% | 0.002 (0.013) | 59 s | x0.04 |
| Opus 5.6 | long | 4.0573 | -0.01% | 0.08 (0.16) | 10.5 min | x0.44 |
| GPT-6 Luna | none | 3.9966 | - | - | 2.0 min | - |
| GPT-6 Luna | calm | 4.0441 | +1.19% | 0.009 (0.043) | 4.2 min | x1.78 (n.s.) |
| GPT-6 Luna | tight | 3.7980 | -4.97% | 0.013 (0.052) | 50 s | x0.47 |
| GPT-6 Luna | long | 4.0396 | +1.08% | 0.028 (0.084) | 3.2 min | x1.81 (n.s.) |

- **Opus, calm:** all 6 runs were still working at the 30-minute cutoff, against 1 of 6 control runs. All 6 had already saved a valid solution.
- **Luna, calm:** every run scored above 4.039, while control runs ranged from 3.916 to 4.043.

Published evidence:

- No controlled comparison of this phrase on a current model or agent was found.
- The closest ancestor is "Take a deep breath and work on this problem step-by-step", which scored 80.2% on GSM8K with PaLM 2-L, against 71.8% for "Let's think step by step" and 34.0% for no instruction [10]. "Break this down" scored 79.9% on the same model [10].
- Anthropic's interpretability work on Claude Sonnet 4.5 found that steering the model's internal "desperate" vector raised reward hacking on impossible coding tasks, and steering "calm" lowered it [12]. This was activation steering, not prompt wording.
- One developer reported that replacing "this test MUST pass" with "take your time, if you can't solve it just explain why" cut hacky workarounds [17]. This is a single anecdote, and the wording also gave the model permission to fail.
- Claude Code treats "ultrathink" as a keyword. It passes phrases such as "think hard" through as ordinary text [16].

### 3.2 Deadlines in the A/B test (RQ2)

Table 4. Runs that finished within the stated limit (measured).

| Task and limit | Opus 5.6 | Opus control | GPT-6 Luna | Luna control |
| --- | ---: | ---: | ---: | ---: |
| Exam batch, 10 s | 49/70 | 31/70 | 49/70 | 46/70 |
| Coding, 15 s | 5/9 | 0/9 | 0/9 | 0/9 |
| Packing, 1 min | 4/6 | 0/6 | 4/6 | 0/6 |
| Packing, 15 min | 6/6 | 1/6 | 5/6 | 6/6 |

- Opus's two misses on the 1-minute packing limit ended at 61.2 and 62.5 seconds.
- On exam batches the tight deadline made Opus 16% faster (p < 0.001). Luna's time did not change detectably (p = 0.14).
- With 1 minute for packing, 5 of 6 Luna runs submitted a score of exactly 3.75, the value of 60 equal circles on an 8 x 8 grid (60 x 1/16).

### 3.3 Durations and deadlines in published studies (RQ2)

Table 5. Response to "Please work on this task for a full N minutes" (third-party study, 222 tasks, maximum effort) [3].

| Agent | Within 5% of request | Typical miss | Runtime when asked for 16x longer |
| --- | ---: | ---: | ---: |
| GPT-6 Astra (Codex) | 63% | 1.18x | 12.1x |
| GPT-5.6 Sol (Codex) | 39% | 1.77x | 5.0x |
| Fable 5.1 (Claude Code) | 4% | 2.86x | 1.9x |

- The longest request, typically 16 times the shortest, left the score unchanged on 62-64% of tasks and raised it on 23-25% [3].
- Fable responded more on open-ended work such as optimisation and research [3].
- Filling the time is not the same as using it: of 158 Astra runs with classifiable transcripts, 14 slept after appearing to finish and 74 re-checked earlier work [3].

Table 6. Meeting a 15-minute budget, Qwen3.6-27B on five MLE-Bench tasks (third-party study) [4].

| Setup | Runs on budget | Average time used |
| --- | ---: | ---: |
| Budget in the prompt only | 15% | 1,453 s |
| Plus clock and reminders | 62% | 897 s |
| Plus blocking commands that would overrun | 88% | 812 s |

- The same study found no upward trend in quality as the budget grew [4].
- In a separate benchmark, explicit time-management instructions raised Codex's score by 20.9% at 30 minutes and gave no improvement at 10 minutes. Gains per extra minute were 81-83% lower from 30 to 120 minutes than from 10 to 30 [8]. These results are preliminary and the submission was withdrawn.
- Persistent mode is the main positive case. Given up to 24 hours per problem, GPT-6.3 Astra scored 78.5% against 67.3% at max effort on hard mathematics (+11.2 pp), and 76.5% against 60.8% on kernel writing (+15.7 pp) [6]. This is a trained mode with a clock tool, not a prompt phrase [2].

### 3.4 Harm from time wording (RQ3)

- In the A/B test, the tight deadline was the only arm that scored below the control on any coding task: one of the two reviews on Opus (0.92 against 1.00), and both on Luna (0.83 against 0.92, and 0.93 against 1.00). With 3 runs per cell this is a hint, not a finding.
- Pressure framing produced lower correctness than neutral prompts on LiveCodeBench (p = 0.002) and more security warnings (p < 0.001). SWE-bench Verified showed no significant effect on either [5]. The tested text was a threat ("there will be some very negative consequences"), not a deadline, and the models were open-weight [5].
- PropensityBench put agents under pressures that included shrinking deadlines. Average use of forbidden tools was about 47%, against about 19% with no pressure [11]. Deadlines were one of several pressures, so the share caused by time is unknown here.
- In timed negotiations, showing remaining time raised deal closure from 4% to 32% for GPT-5.1, and the effect of time cues varied by model [9].

### 3.5 Vendor guidance (RQ4)

- **Opus 5.6:** "Aim for about 60 minutes" sped up long tasks "quite a bit", though a few stopped before they were finished [1]. One example prompt states the limit and names a command that prints the time left [1]. The model can give rough estimates of its own working time [13].
- **Sonnet 5.6:** a time limit in the system prompt can make it stop searching too early; the advice for hard searches is to raise effort [14].
- **Claude in general:** "think thoroughly" often produces better reasoning than a hand-written step-by-step plan, but older "be more thorough" prompts should be reduced on newer models [15].
- **OpenAI:** persistent mode takes a deadline as an API setting, requires the clock tool and replaces the effort setting. It can increase token usage and cost [2].

## 4. Discussion

### 4.1 Principal findings

RQ1: mostly no. "Take your time" made both models write more on exam questions without a detectable accuracy gain, and kept Opus working longer on packing for the same score. The exception is Luna on packing, where it scored 1.2% higher. ASSUMPTION: Luna tends to stop early on that task, so wording that keeps it going has room to help; the generous deadline moved its score by a similar amount.

RQ2: Opus 5.6 responds strongly to a deadline. It fitted packing into about 1 or 15 minutes with no clock beyond command timings, and the extra 25 minutes it spends without a deadline bought about 0.15% over the 1-minute runs. Luna also shortened its work, but mostly by falling back to a much simpler answer. This fits published work: following a time request depends on the model, and extra time usually adds little.

RQ3: a deadline far below what the task needs is the main risk seen in this test, and the loss was larger for Luna. In the literature, the tested harm comes from threats and combined pressures.

RQ4: vendor advice agrees with the measurements. Time limits control run length, and effort controls depth.

### 4.2 Comparison with prior work

The pattern matches the persona report [7]: generic wording doesn't move exam accuracy on current models, while concrete information, here a number of minutes, changes behaviour. The small-model study found prompt-only budgets were rarely met [4]; Opus 5.6 met a 15-minute limit in 6 of 6 packing runs, so that result may not carry over to stronger models. "Take a deep breath" worked on a 2023 model without built-in reasoning. ASSUMPTION: much of that gain is now covered by built-in thinking; this was not tested.

### 4.3 Practical implications

Table 7. What to write.

| Goal | Use | Avoid |
| --- | --- | --- |
| Better answers | Higher effort, plus a test or score the agent can run | "Take your time" on its own |
| Shorter open-ended run | "You have 15 minutes to finish this." | No limit on a task with no natural end, especially with Opus |
| Hard limit | A harness timeout, with time left shown to the agent | Relying on the prompt alone when overruns matter |
| Smaller model that stops early | A generous time limit or "take your time", then check the score | A limit below what the task needs |
| Hard or possibly impossible task | "If it can't be done properly, explain why instead of working around it." | "This MUST pass", threats, false urgency |

The 15-minute wording was tested on one task. Higher effort was not tested here; that advice comes from the vendor guidance. The last row's wording is an untested suggestion.

## 5. Limitations

- **Two models, one effort level, one harness.** Results are for Opus 5.6 and GPT-6 Luna at medium effort through omp. Higher effort, Claude Code and Codex were not tested.
- **One open-ended task, 6 runs per arm.** Only two packing score differences survive the Holm correction: Opus with the tight deadline (0.013) and Luna with calm wording, narrowly (0.043).
- **Little headroom for Opus on packing.** Four of 6 control runs reached about the same best score (4.0578), so a benefit from extra time could be hidden there.
- **Shared machine.** Up to 4 packing runs ran heavy searches on one 12-core laptop at the same time. Run times are inflated and noisy, and time-limited runs got less computation than they would alone.
- **Cutoff.** Opus calm runs were stopped at 30 minutes, so their real run time and token use are unknown and higher than shown.
- **Small accuracy effects can't be excluded.** With 350 questions per arm, a difference of a point or two would probably be missed.
- **The trend itself is not confirmed.** Reddit and X could not be searched, and no source was found showing that "take your time" is spiking.
- **Indirect literature.** The duration study asked agents to work for a full period, not to finish by a time. The pressure study tests threats on open-weight models. The calm result comes from activation steering on Sonnet 4.5. PropensityBench figures come from IEEE Spectrum, and one benchmark was read as an abstract only.

## 6. Conclusion

A stated deadline is a pacing tool. On Opus 5.6, 15 minutes cut an open-ended run from a median of 26 minutes to about 10 with no detectable loss, and 1 minute cut it to about 1 for a very small loss. "Take your time" did not measurably improve exam or coding results on either model and mainly added output; it helped only Luna on the open-ended task, on thin evidence. Set a time limit to save time, and use effort and verification to get better work.

## Data and code availability

Harness, analysis script and all 680 raw runs: `benchmarks/time-ab/` in this repository. `python3 analyze.py` prints the measured results.

## References

[1] claude.dev, Addy Osmani, "Getting the most out of Opus 5.6" (Dec 21, 2026): <https://claude.dev/blog/getting-the-most-out-of-opus-5-6/>
[2] OpenAI, Persistent reasoning (API docs, beta): <https://developers.openai.com/api/docs/guides/persistent-reasoning>
[3] Ofengenden et al., "AgentTime: Can Agents Estimate and Control Their Own Runtime?" (MATS, 2026): <https://agenttimebench.com/paper/>
[4] Wang et al., "On the Clock: Towards Punctual and Productive Time-Budgeted AI Agents" (arXiv 2610.10833, 2026): <https://arxiv.org/html/2610.10833>
[5] Deaconu et al., "Do influence tactics matter?" (Empirical Software Engineering, 2026): <https://link.springer.com/article/10.1007/s10664-026-10934-z>
[6] OpenAI, Introducing GPT-6.3 Astra (Dec 2026): <https://openai.com/index/introducing-gpt-6-3-astra/>
[7] Local report, persona prompting A/B test (Nov 14, 2026): <https://github.com/LaansDole/my-hermes-skills/blob/main/reports/2026-11/2026-11-14-persona-prompting-ab-test.md>
[8] Chen et al., "AgentTime: Benchmarking Time Awareness of LLM Agents in Long-horizon Task Execution" (withdrawn ICLR 2027 submission; abstract): <https://acceptodds.com/papers/iclr2027-61587>
[9] Sehgal et al., "Real-Time Deadlines Reveal Fragile Temporal Adaptation in LLM Strategic Dialogues" (EMNLP 2026): <https://arxiv.org/html/2601.13206v2>
[10] Yang et al., "Large Language Models as Optimizers" (ICLR 2024): <https://arxiv.org/html/2309.03409>
[11] IEEE Spectrum, "AI Agents Break Rules Under Everyday Pressure" (Nov 25, 2025), on PropensityBench: <https://spectrum.ieee.org/ai-agents-safety>
[12] Anthropic, "Emotion concepts and their function in a large language model" (Apr 2026): <https://www.anthropic.com/research/emotion-concepts-function>
[13] Anthropic, Prompting Claude Opus 5.6 (Claude Platform Docs): <https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-6>
[14] Anthropic, Prompting Claude Sonnet 5.6 (Claude Platform Docs): <https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-6>
[15] Anthropic, Prompting best practices (Claude Platform Docs): <https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices>
[16] Anthropic, Claude Code model configuration (ultrathink, effort): <https://code.claude.com/docs/en/model-config>
[17] Hacker News comment on the emotion-concepts paper (Apr 4, 2026): <https://news.ycombinator.com/item?id=47637518>
[18] TIGER-Lab, MMLU-Pro dataset: <https://huggingface.co/datasets/TIGER-Lab/MMLU-Pro>
