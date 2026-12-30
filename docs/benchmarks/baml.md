# BAML on one workflow: answering form questions (2026-12-30, decision 088)

**Verdict: on by default for form questions (owner's decision, 2026-12-30), and not expanded yet.** Most of the gain
came from fixing how our own Anthropic adapter handled unreadable answers. BAML adds a small saving on top, and only
if models often return malformed answers, which nobody has measured. `llm.baml: off` turns it off.

Scope: `QuestionResolver.reason`, the model step for form questions the rules can't settle. With `llm.baml: repair`,
an answer that finished but that Pydantic can't parse is read by BAML before a dearer model is paid. The router,
budgets, cache, Pydantic model and evidence checks are unchanged and still run on the repaired answer. BAML never
sends a request. Reproduce with `python scripts/benchmark_baml.py --seeds 5` (offline; raw results in `baml.json`).

## Reading damaged answers (80 synthetic answers, 18 variants)
| Reader | Readable answers read correctly (928) | Read wrongly | Unreadable answers accepted (480) |
|---|---|---|---|
| Pydantic (today) | 240 | 0 | 0 |
| BAML alone | 848 | 80 | 320 |
| Pydantic, then guarded BAML (`repair`) | 848 | 0 | 0 |

BAML alone is unsafe: it completes sentences that were cut off, picks one of two answers and joins list items. The
guard in `internpilot/inference/baml_contracts.py` accepts a reading only if every word of the answer is accounted
for. Under 120,000 random edits (117,695 of them unreadable by Pydantic) BAML alone was wrong 60,321 times; `repair`
was right 13,639 times, wrong once and refused the rest. In that one case both quotes between two options were gone
(`'MATLAB, CFD'`); the resolver would refuse it, because it is not one of the listed options.

## The whole workflow (80 synthetic applications, 5 questions each, simulated model)
"Before" is `main` at d3f58e6, "fix" is this branch with BAML off. Cost covers these questions only.

| Damaged replies (assumed) | Version | Right | To the person | Billed calls missing from the books | Dearer retries | Est. $ per 1,000 applications |
|---|---|---|---|---|---|---|
| none | all three | 400 / 400 | 0 | 0 | 0 | 1.45 |
| 5%, Claude (schema enforced) | before | 375 | 25 | 25 | 0 | 1.36 recorded |
| | fix | 399 | 1 | 0 | 25 | 3.25 |
| | fix + repair | 399 | 1 | 0 | 19 | 2.81 |
| 5%, schema not enforced | before | 376 | 24 | 24 | 0 | 1.36 recorded |
| | fix | 399 | 1 | 0 | 23 | 3.10 |
| | fix + repair | 399 | 1 | 0 | 9 | 2.10 |
| 20%, schema not enforced | before | 332 | 68 | 68 | 0 | 1.20 recorded |
| | fix | 389 | 11 | 0 | 64 | 6.09 |
| | fix + repair | 398 | 2 | 0 | 29 | 3.56 |

No version typed a wrong answer. "Before" looks cheaper because it gave up and did not record the lost calls.
Estimated model time per application at 5% (Claude): 13.6 s before, 14.5 s with the fix, 14.3 s with repair. A repair
takes about 0.2 ms. The first use loads the package in about 75 ms and adds about 30 MB of memory.

## What this does not show
- The damage rates are assumed. Tokens, cost and model time are estimates; no model was called.
- With Claude, the schema is enforced while the answer is written. Of the damage simulated there, BAML could repair
  only a differently capitalized `decision`, and a small Pydantic validator could do that without a new dependency.
- BAML's description of the type is shorter than our JSON schema (about 163 against 297 tokens, estimated), but using
  it means giving up the enforced schema. That version was removed (it is in b7b88c9) and needs a paid test.

## Before expanding it
1. Measure the need. Answers that can't be read now have their own status, `unparsed` (this includes answers cut off
   or refused, so it is an upper limit):
   `SELECT status, COUNT(*) FROM llm_usage WHERE purpose = 'resolve' GROUP BY status`
   An answer BAML repaired counts as `ok`; each one also logs "Read a malformed resolve answer without another model call".
2. If it is rare, remove BAML and keep the fix. If it is common, consider one more workflow.
3. Essays gain least and risk most: their text goes to employers word for word.
4. `baml-py` v0 (0.226.3) is in maintenance; BAML's main line is now a different, pre-1.0 language. Plan for no fixes.
