# MiniMax M4 or GLM-5.4 as the omp smol model on OpenCode Go? Benchmarks, pricing, quota and community reports

- **Date:** 2026-12-08
- **Report type:** Evidence review
- **Keywords:** MiniMax M4, GLM-5.4, GLM-5.3, OpenCode Go, oh-my-pi, smol role, model selection, community reports
- **Data collected:** 2026-12-08 (all sources fetched the same day through Camofox; Reddit JSON endpoints were blocked, so thread pages were read as rendered HTML). One resolution probe was run with omp 19.4.8 on 2026-12-08.

## Abstract

**Background.** The omp `smol` role (used by the fast read-only agents such as `scout` and `librarian`) ran `opencode-go/glm-5.3`. OpenCode Go added MiniMax M4 and GLM-5.4 in early December 2026 [1], and the user asked for the better of the two to replace GLM-5.3, judged by community opinion.
**Objective.** To compare MiniMax M4 and GLM-5.4 on third-party benchmarks, price, OpenCode Go allowance, speed and firsthand reports, and to pick one for the smol role.
**Methods.** The OpenCode Go announcement thread [1] and four related Reddit threads [6, 7, 8, 9] were read in full. Benchmarks, prices and speed were cross-checked across OpenRouter [2], OpenCode's model data page [3] and two vendor-docs comparisons [4, 5]. Ratios were computed in Python. The chosen model was resolved and called once through omp.
**Results.** M4 scores higher on the Artificial Analysis Intelligence Index (47 vs 42) and on FrontierCode-AA 2.0 (32.9% vs 28.2%) [2] (third-party benchmark). It is cheaper: 57% of GLM-5.4's vendor input price and 70% of its output price [4, 5] (vendor-reported, derived). OpenCode Go estimates about 790 M4 requests per five hours against 198 for GLM-5.4, a 3.99x difference [5] (vendor-reported, derived). GLM-5.4 is faster on OpenRouter: 136 vs 71 tokens/s and 0.64 s vs 1.81 s median latency [2] (third-party measurement). Community posts lean toward M4 on quality and price [1, 8] and describe GLM-5.4 as GLM-5.3 with a loop transformer that burns quota quickly [1, 6, 7] (community report).
**Conclusions.** MiniMax M4 is the better smol model for this setup: it leads on the available benchmarks, costs less per token and gets about four times the OpenCode Go allowance of GLM-5.4; the trade-off is roughly half the throughput. The role was switched to `opencode-go/minimax-m4`, and a probe confirmed omp resolves and calls it.

## 1. Introduction

omp routes small, frequent subagent work through the `smol` model role, so that role should be cheap per call, light on subscription quota and good enough for read-only exploration. On this machine it pointed at `opencode-go/glm-5.3`. When OpenCode Go added MiniMax M4 and GLM-5.4, the announcement thread on r/opencode immediately asked "which one is better?" [1]. Both are new as of 2026-12-02 (GLM-5.4 API) and 2026-12-03 (M4) [4], so evidence is thin and mostly third-party or community.

- **RQ1.** Which model scores better on published benchmarks?
- **RQ2.** How do the two compare on token price and OpenCode Go allowance?
- **RQ3.** How do they compare on speed?
- **RQ4.** What do firsthand community reports say, especially for OpenCode Go users?

## 2. Methods

### 2.1 Sources and search strategy

The user supplied the r/opencode announcement thread [1]. Camofox web search queries were `GLM-5.4 vs MiniMax M4 coding comparison` and `reddit "MiniMax M4" "GLM 5.4" opencode go experience`, plus a Reddit site search for `minimax m4 glm 5.4`. From the results, the OpenRouter comparison [2], OpenCode's comparison page [3] and two articles built from vendor documentation [4, 5] were read. Four Reddit threads were opened from the search page: the OpenCode Go pricing thread [6], the GLM-5.4 thread [7], a thread asking whether M4 is good for development [8] and an r/DeepSeek thread comparing M4 with DeepSeek Flash [9]. Reddit's JSON API returned "blocked by network security", so threads were read as rendered pages; collapsed replies ("N more replies") were not expanded.

### 2.2 Evidence classification

- **Third-party benchmark:** Artificial Analysis and Vals AI figures as shown on OpenRouter [2].
- **Third-party measurement:** OpenRouter p50 latency and throughput [2]; OpenCode usage counts [3].
- **Vendor-reported:** list prices and OpenCode Go request estimates, as quoted from vendor pages by [4, 5].
- **Community report:** Reddit comments [1, 6, 7, 8, 9], used as leads and opinion, not as findings.
- **Measured:** the omp catalog listing and one resolution probe (Section 2.3).
- **Derived:** ratios in Section 2.4.

### 2.3 Experimental setup

`omp models find` (omp 19.4.8) listed both models under the `opencode-go` provider: `minimax-m4` with 1M context, 262K max output and thinking levels minimal to xhigh; `glm-5.4` with 1M context, 131K max output and thinking levels low, high and max. After the role change, one probe ran `omp --model opencode-go/minimax-m4 -p --mode json "Reply with exactly: OK"` with tools, skills, rules and the advisor disabled. The JSON stream reported provider `opencode-go`, model `minimax-m4`, reply `OK`. No quality or speed benchmark was run.

### 2.4 Analysis

Derived ratios were computed in Python: price ratio = M4 price / GLM-5.4 price x 100; allowance ratio = M4 requests / GLM-5.4 requests; throughput ratio = GLM-5.4 tokens/s / M4 tokens/s; latency ratio = M4 p50 / GLM-5.4 p50.

## 3. Results

### 3.1 Benchmarks (RQ1)

Table 1. Benchmark scores (third-party benchmark, via OpenRouter [2]).

| Metric | MiniMax M4 | GLM-5.4 |
|---|---:|---:|
| Artificial Analysis Intelligence Index (Max variant) | 47.0 | 42.0 |
| FrontierCode-AA 2.0 | 32.9% | 28.2% |
| AA Engineering index | 51.0 | 48.0 |
| Vals AI coding benchmarks (e.g. Terminal-Bench 4.0, SWE-bench Multimodal) | 44.9%, 58.5% | not listed |

Neither vendor publishes scores on a shared benchmark [4]. OpenCode's own comparison page shows placeholder 50/100 coding and reasoning scores for both, citing no comparable data [3].

### 3.2 Price and OpenCode Go allowance (RQ2)

Table 2. Prices per 1M tokens (USD) and OpenCode Go allowance. Ratio column is derived (Section 2.4).

| Item | MiniMax M4 | GLM-5.4 | M4 as % of GLM-5.4 |
|---|---:|---:|---:|
| Vendor input [4, 5] | $0.80 | $1.40 | 57.1% |
| Vendor output [4, 5] | $3.10 | $4.40 | 70.5% |
| Vendor cached input [4, 5] | $0.05 | $0.26 | 19.2% |
| OpenRouter input [2] | $0.80 | $1.20 | 66.7% |
| OpenRouter output [2] | $3.10 | $4.00 | 77.5% |
| OpenCode Go requests per 5 h (estimate) [5] | ~790 | ~198 | 3.99x more |

An illustrative 100K-input / 20K-output task costs $0.142 on M4 and $0.228 on GLM-5.4 at vendor rates [5]. Both models force thinking on and default to the deepest effort tier, and thinking tokens bill as output [4]. GLM-5.4 and GLM-5.3 share the same official list price [4]; the GLM-5.3 allowance on OpenCode Go was larger because of a promotion [6].

### 3.3 Speed (RQ3)

On OpenRouter, GLM-5.4 runs at a median 136 tokens/s against 71 for M4 (1.92x), with p50 latency 0.64 s against 1.81 s (2.83x) [2] (third-party measurement; the same page's performance panel shows 135/70 tokens/s and 0.65/1.85 s). GLM-5.4 has nine providers on OpenRouter; M4 has one [2].

### 3.4 Community reports (RQ4)

- The announcement thread's poster: "On the trust-me-bro benchmarks it seems like M4. The price is also lower across the board." [1]
- A ranking in r/opencode: "qwen 4 = minimax m4 > hy 4 = glm 5.4 > longcat" [8].
- GLM-5.4 is described as "basically the same model [as 5.3] with a loop transformer", to be used in the same niche at low or medium reasoning [1, 7]. One GLM subscriber says 5.4 on low is "same/better than 5.3" [7].
- Quota burn: one user spent 20 USD of usage credit on GLM-5.4 and exhausted the 5-hour window [1]; another says M4 "maxes out its max plan quota in like 15 minutes" [8]. Users recommend running M4 at high instead of the default max, and note OpenCode accepts `opencode-go/minimax-m4#high` for subagents [1, 6].
- Mixed views on M4 for coding: one commenter would not use it for regular coding and sees its strength in visual and UI work [8]; another recommends it as an orchestrator rather than a grunt worker [8]; one OpenCode Go user found both new models "much much better than glm-5.3" on their own benchmark task [6].
- Speed complaint: one user reports M4 taking 13+ minutes on work DeepSeek finishes in 2 [9].
- Trust: commenters raise past data-handling incidents for both vendors (MiniMax logging on OpenRouter; GLM's Zcode harness uploading files) [1].

## 4. Discussion

### 4.1 Principal findings

MiniMax M4 is the stronger and cheaper of the two on every quantitative axis except speed. RQ1: it leads on the only shared third-party index [2], although the gap is modest and no vendor-published head-to-head exists [4]. RQ2: it costs 57-78% of GLM-5.4 per token depending on route [2, 4, 5], and OpenCode Go's own estimates give it about four times as many requests per window [5]. That allowance figure matters most for a smol role, which fires many small subagent calls. RQ3: GLM-5.4 roughly doubles M4's throughput and answers sooner [2], which is the one real argument for it. RQ4: community opinion, while thin and anecdotal, leans the same way as the numbers and treats GLM-5.4 as an incremental, quota-hungry update to GLM-5.3 [1, 6, 7, 8].

### 4.2 Comparison with prior work

An earlier report in this library (2026-09-26, GPT-6 Luna vs GLM-5.3-Flash) also found GLM's speed advantage hard to establish and recommended measuring on the actual route. Here the speed gap is measured by OpenRouter and does favour GLM, but the allowance gap on OpenCode Go is larger than the speed gap.

### 4.3 Practical implications

- `modelRoles.smol` was changed from `opencode-go/glm-5.3` to `opencode-go/minimax-m4` (config backed up first; all other roles unchanged).
- Expect slower scout and librarian runs, and watch OpenCode Go usage over the first few days.
- If quota drains quickly, pin a lower effort (`opencode-go/minimax-m4:high`), as community users suggest [1, 6]. It was not set here because omp's request effort for an unsuffixed role was not checked.
- `retry.fallbackChains.default` was also moved from `opencode-go/glm-5.3` to `opencode-go/minimax-m4`, so failed turns fall back to the smol model. A probe with the Anthropic provider disabled confirmed the run landed on `opencode-go/minimax-m4`.

## 5. Limitations

- **No local benchmark.** Quality and speed come from third parties [2]; the omp probe only shows the model resolves and answers. A same-task comparison on this user's repos was not run.
- **Benchmark coverage.** Artificial Analysis is the only index with scores for both models; Vals AI lists only M4 [2]. Vendors publish no shared benchmark [4].
- **Early community evidence.** The models were about a week old; Reddit comments are few, anecdotal and partly contradictory [1, 6, 7, 8, 9]. Collapsed replies were not read.
- **Allowance figures are estimates.** OpenCode Go's request counts are workload-dependent vendor estimates quoted by a secondary source [5], not a guaranteed quota.
- **Route differences.** OpenRouter speed reflects its providers, not OpenCode Go's serving path; GLM-5.4 on OpenCode Go is reportedly passed through Z.ai's API [8].

## 6. Conclusion

MiniMax M4 replaced GLM-5.3 as the omp smol model. It beats GLM-5.4 on the available benchmarks, price and OpenCode Go allowance, and the community leans the same way. GLM-5.4's advantage is speed, about twice the throughput, which does not outweigh a four-times-smaller allowance for a high-frequency role. Revisit if quota drains at the default effort or if OpenCode Go reprices GLM-5.4 once its weights are released.

## References

[1] Reddit r/opencode, Minimax M4 and GLM 5.4 now available in OpenCode Go: <https://www.reddit.com/r/opencode/comments/1yc250r/minimax_m4_and_glm_54_now_available_in_opencode_go/>
[2] OpenRouter, MiniMax M4 vs GLM 5.4 comparison (benchmark data updated 2026-12-08): <https://openrouter.ai/compare/minimax/minimax-m4/z-ai/glm-5.4>
[3] OpenCode, GLM-5.4 vs MiniMax-M4 model comparison: <https://opencode.ai/data/compare/glm/minimax>
[4] SU8 Codes, MiniMax M4 vs GLM-5.4: Coding Model Comparison (vendor docs as of 2026-12-05): <https://www.su8.codes/blog/minimax-m4-vs-glm-5-4>
[5] BetterToken, MiniMax M4 vs GLM-5.4: Coding Costs and Claude Code Setup (checked 2026-12-05): <https://bettertoken.ai/en/blog/minimax-m4-vs-glm-5-4-coding/>
[6] Reddit r/opencode, Minimax M4 and GLM 5.4 on OpenCode Go. Abit pricey though: <https://www.reddit.com/r/opencode/comments/1ycz8ds/minimax_m4_and_glm_54_on_opencode_go_abit_pricey/>
[7] Reddit r/opencode, GLM-5.4: <https://www.reddit.com/r/opencode/comments/1ybdthh/glm54/>
[8] Reddit r/opencode, Minimax M4 any good for software development or generalist?: <https://www.reddit.com/r/opencode/comments/1ycjmik/minimax_m4_any_good_for_software_development_or/>
[9] Reddit r/DeepSeek, MiniMax 4 has surpassed DS Flash 4.1 by miles: <https://www.reddit.com/r/DeepSeek/comments/1ydy3v1/minimax_4_has_surpassed_ds_flash_41_by_miles/>
