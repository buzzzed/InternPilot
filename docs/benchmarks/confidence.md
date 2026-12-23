# Per-answer confidence: what it catches and what it costs (2026-12-23)

Decision 081. Mode is `shadow` by default: verdicts are recorded, nothing changes. Data:
`applications-confidence-tune.json`, `applications-confidence-held-out.json`, `applications-confidence-ordinary.json`.

    python scripts/benchmark_applications.py --hard held_out --label confidence-held-out   # about 15 s
    python scripts/benchmark_applications.py --confidence-mode enforce --skip-recovery     # ordinary forms, minutes

**What this can and cannot show.** All data is synthetic. The hard cases were built to go wrong, so they show whether
flagging works on those kinds of mistake, not how often real forms contain one. **Real model accuracy is unmeasured**:
model calls were off here, and model-answer scoring is tested only against mocked replies.

## Method
- 40 hard cases (`sim_portal/hard_cases.py`), 20 for tuning and 20 held out, with no question in common. The answer
  key was committed (`c0fa816`) before the benchmark ran on them. Code and thresholds were frozen (`2541332`) before
  the held-out set ran, once.
- Tuning used four profiles (example, mechanical, electrical_masters, civil_transfer), reporting the other four
  (chemical, aerospace, freshman with no experience, biomedical).
- Tuning moved no threshold. It added signals for three kinds of miss: a form option that says more than the answer
  ("Yes, I already live in Denver"), a "No" given only because the résumé doesn't mention a skill, and a saved question
  in which each side has a word the other lacks ("day shifts" / "night shifts").
- The profiles behave almost alike on these cases, so the honest sample size is distinct cases, not answers.

## Hard cases, held out (20 cases × 4 profiles)
| | off | enforce |
|---|---|---|
| Wrong answers entered with no flag | 11 cases (44 answers) | 0 |
| Questions asked | 1 case (4) | 2 cases (8) |
| Answers marked "Check this" | 0 | 14 cases (56) |

| Level | Cases (answers) | Right |
|---|---|---|
| high | 3 (12) | 3 of 3 |
| medium | 14 (56) | 5 of 14 |
| low | 2 (8) | 0 of 2 |

- Wrong answers flagged: 11 of 11 cases. Right answers flagged anyway: 5 of 8.
- On the tuning set, before the signals above: 8 of 11 flagged. After: 11 of 11, with 6 of 9 right answers flagged.
- 11 wrong cases is few. Catching all 11 is still consistent with missing up to about 1 in 4 of similar mistakes (95%
  bound, if the cases were independent). The held-out cases also mirror the tuning ones in kind and share an author,
  so expect worse on kinds of mistake nobody thought of.

## Ordinary forms (16 applications per set, first attempt)
| | tuning, off | tuning, enforce | held out, off | held out, enforce |
|---|---|---|---|---|
| Keyed answers at high, right | – | 228 of 228 | – | 224 of 224 |
| Keyed answers at medium, right | – | 7 of 11 | – | 3 of 7 |
| "Wrong" by the key, not flagged | 4 | 0 | 4 | 0 |
| Right answers flagged | 0 | 7 | 0 | 3 |
| Questions per application | 1.19 | 1.19 | 1.50 | 1.50 |
| Checks per application (all attempts) | 0 | 0.81 | 0 | 0.44 |

- **Too few wrong answers to conclude anything here.** All 4 per set are one Ashby essay that InternPilot wrote where
  the older key says to ask the person. They are unreviewed essays, not proven mistakes. Nothing else was wrong.
- Every first-attempt value entered was identical with off and enforce. No ordinary answer scored low.
- The right answers flagged were all skill questions answered "No" because the résumé doesn't mention the skill.
- Real checks may be more frequent: the simulated Greenhouse essay was asked rather than written in this benchmark, and
  every new AI-written essay is a check.
- The tuning columns ran just before a one-word fix to the yes/no wording rule; the held-out columns ran after it.

## Recommendation
Keep `shadow` for now, then switch to `enforce` **before** Auto Submit is ever turned on. On this evidence it adds under
one check per application and only ever adds a pause. First read the shadow verdicts from about 20 real dry runs
(Applications › an application): enforce if the high answers are right and the checks look worth making. If skill
questions dominate the checks, add the missing skills to the profile rather than loosening the rule.
