# InternPilot competitive analysis

Researched 2026-12-16. Every row is tagged with a source key from the table below; every source was fetched or searched on 2026-12-16 ("checked"). "Unverified" means no official page could be read, only third-party or conflicting reports. Review sites are self-selected samples (Trustpilot says it does not fact-check reviews); many "review" blogs are run by competitors, so they are used only for pricing hints and are marked.

## Sources (all checked 2026-12-16)

| Key | URL | Type |
|---|---|---|
| S1 | https://help.simplify.jobs/articles/5623502-whats-included-in-simplify-features-and-pricing | Official |
| S2 | https://simplify.jobs/ | Official |
| S3 | https://help.simplify.jobs/ | Official (category list only) |
| S4 | https://www.trustpilot.com/review/simplify.jobs | Reviews |
| S5 | https://premium.linkedin.com/careers/compare-plans | Official (no price shown) |
| S6 | https://www.ere.net/articles/texas-takes-aim-at-linkedin-over-ghost-jobs | News, dated 2026-07-29 |
| S7 | https://support.joinhandshake.com/hc/en-us/articles/38856960612631-About-AI-powered-features-in-Handshake-for-students | Official, via search snippet (page returned 403 on fetch) |
| S8 | https://www.trustpilot.com/review/app.joinhandshake.com | Reviews |
| S9 | https://aiapply.co/pricing | Official (no dollar amounts) |
| S10 | https://www.trustpilot.com/review/aiapply.co | Reviews |
| S11 | https://www.loopcv.pro/pricing/ | Official (no dollar amounts) |
| S12 | https://www.trustpilot.com/review/loopcv.pro | Reviews |
| S13 | https://www.trustpilot.com/review/jobright.ai | Reviews |
| S14 | https://www.remotejobassistant.com/blog/jobright-ai-review (and other 2026 blogs found by search) | Third party, may be biased |
| S15 | https://www.trustpilot.com/review/tealhq.com | Reviews |
| S16 | https://frontdeskreview.com/software/resume-builders/teal/ | Third party (Teal's own pricing page returned 403) |
| S17 | https://bestjobsearchapps.com/articles/en/linkedin-premium-career-pricing-features-value-for-job-seekers-in-2026 | Third party |
| S18 | https://blog.loopcv.pro/lazyapply-review/ | Third party, a competitor |
| S19 | https://www.remotejobassistant.com/blog/sonara-ai-review | Third party |
| S20 | https://learn.joinhandshake.com/career-centers/trust-and-safety-on-handshake/ | Handshake self-reported data, via search snippet |
| S21 | https://uk.trustpilot.com/review/simplify.jobs | Reviews (conflicting snapshot: 3/5, 9 reviews) |

## InternPilot today (from `docs/dev/STATE.md` and `docs/LAUNCH_READINESS.md`)

* Own discovery engine: verified employer directory of 430 employers over public ATS APIs and official careers APIs; staged intern/co-op classifier; term-aware dedupe. Workday refused on purpose.
* Field-neutral engineering matching (19 fields, 216 skills); eligibility, fit, preferences and confidence kept apart. Held-out NDCG@10 0.76 across 15 disciplines, 0% false exclusions (benchmark, not user data).
* Autonomous fill and submit on Greenhouse, Lever, Ashby, SmartRecruiters. State table: dry run done on all four; auto-submit built with **1 confirmed real submission** (Greenhouse); no real SmartRecruiters run yet; `dry_run: true` locally.
* Grounded AI essays (decision 071; claim verification and quality gate; not yet merged or deployed; no model benchmark because API credit ran out 2026-12-16), recruiter research plus drafted outreach (user sends; verified on 7 companies, nothing sent), Gmail read-only inbox reader, Chrome extension, live agent view, stop reasons and Needs Attention queue.
* Invitation-only beta (about 5-10 students supported on the current server); one server; Landlock isolation 20/20. No billing live, no paying customers. No LinkedIn automation. Intended price $14.99/month (not live).
* Launch blockers listed by the repo: no AI key for beta users in production, MFA, SMTP, backup key.

## Competitor profiles

| Product | Features today | Price | Target user | What users complain about | Src |
|---|---|---|---|---|---|
| Simplify / Simplify+ | Free: Copilot autofill (user reviews and submits), resume builder, tracker, Gmail connection, job board and matches. Simplify+: AI resume tailoring, multiple resumes, AI cover letters and answers, AI email drafting, referral-connection tools. Autopilot submits without a review step; free users earn 5 one-day credits by viewing 5 matches; Simplify+ gets 100 credits a week (1 credit per successful submit; failed runs refund). Referral "Bounties" exist | Simplify+ $19.99 per week, $39.99 per month, $89.99 per 3 months (web, standard); trial reported at $2.97 for 3 days. No annual plan listed | Students and early-career job seekers (inferred from review content; not stated) | Trustpilot 2.5/5 from 24 reviews (59% 1-star; unclaimed profile). Autopilot still needed manual work; wrong or blank autofill answers with no warning; job board ran out of matches; filters reset; refunds refused, charges after cancelling; slow support; "overpriced". Praise: tracker, extension, resume tools. A second snapshot shows 3/5 from 9 reviews, also mostly billing | S1 S2 S3 S4 S21 |
| LinkedIn (Easy Apply, Premium Career) | Easy Apply "where enabled". Premium Career: top-applicant jobs, AI insights on job posts, AI coaching, 5 InMails a month, profile-viewer list, LinkedIn Learning. Refund within 7 days if unused | **Unverified**: official page shows no price; third-party guides say $29.99 per month or about $239.88 per year (some say $39.99) | Everyone; weakest fit for first-time interns | Ghost jobs: Texas AG opened an investigation on 2026-07-14 into whether LinkedIn misled Premium Career buyers about ghost jobs (claims 20-27% of listings; allegation, not finding). Easy Apply is one-click so listings draw very large applicant pools (general reports; no student-specific Reddit evidence found) | S5 S6 S17 |
| Handshake | Campus-integrated job board and employer network. AI-assisted natural-language search, jobs ranked by predicted engagement, "employer visible" resumes (launched 2026-05-29), public profiles indexed by search engines (2026-06-03). Handshake states its AI assistant does not apply for you | Free for students (no student price found) | College students and career centers | Trustpilot 1.2/5, 145 reviews, but most complaints are about Handshake AI contractor pay and offboarding, not the job board; also support, account deletion. Fake listings appear in university warnings and one Trustpilot review; Handshake self-reports 75 fraudulent jobs of 750,000+ (0.01%). A 2025 Inside Higher Ed report said a fake company was created in under two hours (secondhand, not fetched) | S7 S8 S20 |
| AIApply | Resume builder, cover letters, interview prep, job board; Auto-Apply sources roles, tailors documents and submits; drafts can be reviewed; credits sold in packs | **Unverified** (official page lists no dollar amounts). Third parties: toolkit about $29 per month; credit packs about $39 per 100 or $49 per 100 | Active job seekers broadly; student discount mentioned | Trustpilot 4.3/5, 2,444 reviews. Credits burned on poorly matched jobs; applications sent to unwanted industries with no approval step; refund and cancellation disputes; hard-to-reach support. A third-party source says its Terms let it cap or delay submissions | S9 S10 |
| LoopCV | Scans 20+ boards daily, matches CV, applies, sends follow-up emails; extension for login-gated boards; free plan | **Unverified** (no amounts on page). Free, Pro, Premium; 7-day refund if at most 10% of quota used | Job seekers; also sells to universities and recruiters | Trustpilot 3.9/5, 134 reviews (20% 1-star). Auto-apply failures; few relevant matches; wrong recipients or closed roles; still manual work; slow refund; pricey | S11 S12 |
| Jobright | AI job matching, resume and cover-letter tailoring, autofill, outreach drafts (LinkedIn requests); an AI agent with supervised and autopilot modes, launched 2025 (third-party description) | **Unverified**: no public pricing page (404). Blogs report Turbo $29.99 rising to $39.99 per month; a 2025 AMA claim of half price with .edu email | Students and new grads (inferred) | Trustpilot 4.8/5, 3,924 reviews (page says it screens reviews with software). Complaints: daily autofill limits, suggestions miss, fake "remote" tags, ghost postings, glitches, auto-renew billing (blogs). Reviews call the agent immature | S13 S14 |
| Teal | Job tracker, extension to save jobs, resume builder, keyword match analysis, AI credits; not an auto-applier | **Unverified** (official page 403): Teal+ reported at $13 per week, $29 per month, $79 per quarter | Job seekers who want organization | Trustpilot 4.3/5, 123 reviews. Resume editing tedious; limited templates; stale or inactive listings; emails | S15 S16 |
| LazyApply | Mass auto-apply on LinkedIn, Indeed and others | Annual only, reported $99 / $149 / $999 (competitor blog; unverified) | Volume applicants | About 2/5 on Trustpilot per the blog; skipped or mis-filled applications, refund disputes | S18 |
| Sonara | AI auto-apply | **Unverified**; status contested (reported shut 2024, relaunched) | Unclear | Not assessed | S19 |

## Pain-point coverage (what the evidence supports)

| Complaint | Seen at | Evidence strength |
|---|---|---|
| Inaccurate autofill | Simplify, LoopCV | Several Trustpilot reviews (S4, S12) |
| Low-quality AI writing | Not directly found as a top complaint; reviews mention generic tailoring on Teal ("tedious") | Weak; unverified as a market-wide issue |
| Irrelevant or stale postings | Simplify, Teal, LoopCV, Jobright, Handshake, LinkedIn | Strong (S4 S6 S12 S13 S15) |
| Limited ATS coverage | Simplify (Workday brittleness on Firefox add-on reviews, via search) | Moderate; official ATS lists not published |
| Too much manual work | Simplify, LoopCV | Moderate |
| Generic resumes | Not found directly | Unverified |
| Price and billing | Simplify, AIApply, LoopCV, Jobright, LazyApply | Strong; refunds and auto-renewal are the top theme |
| Opaque automation | AIApply (no approval step; terms allow delay or cap), Simplify Autopilot has no review step | Moderate |
| Mass-apply spam | LazyApply, AIApply; Simplify criticised on Reddit as fuelling volume (secondhand via Adzuna blog) | Weak to moderate |
| Weak recruiter networking | Only Simplify (referral tools), Jobright (outreach drafts), LinkedIn (InMail) offer any | Gap in market, not a complaint |

## Feature matrix

Priority: P0 blocks a credible beta; P1 next quarter; P2 later; P3 optional. Complexity S/M/L is an engineering estimate for this codebase, not measured. All "proposed improvement", priority and criterion columns are proposals.

| Capability | Best competitor implementation | InternPilot today | Gap | Proposed improvement | Customer value | Eng. | Pri. | Measurable acceptance criterion |
|---|---|---|---|---|---|---|---|---|
| Autofill accuracy and honesty | Simplify Copilot is free and popular but reviewers report blanks and wrong answers (S4) | Entered values audited on 8 synthetic candidates x 4 portals; stop reasons explain what is missing | No public accuracy number; only 1 real submission | Publish per-field accuracy and a pre-submit "what I entered" receipt | Trust that nothing wrong is sent | M | P0 | Audit of 30 real dry runs: at least 98% of entered fields correct, 0 silent blanks on required fields |
| Auto-submit coverage | Simplify Autopilot (credit-based, no review step) (S1) | 4 ATS; Workday refused; SmartRecruiters only simulated | Real runs thin; no real SR run | Real supervised runs on SR, Lever, Ashby | Most intern postings sit on these ATSs (unverified share) | M | P0 | At least 10 real confirmed submissions per ATS with 0 duplicates |
| Review before send | AIApply allows draft review (S9); Simplify Autopilot has none | Fill-only versus authorized separation; dashboard dialogs for CAPTCHA | Per-employer approval mode not measured | One-click approve queue with diff of changed answers | Control; counters "opaque automation" | S | P1 | Median approve time under 20 s per application in usability test of 5 students |
| Job freshness and relevance | Handshake ranking; LinkedIn "verified" tags (S6) | 430 verified employers, ETag refresh every 20 min tiers, intern classifier, 7,923 listings | Employer coverage smaller than aggregators; no ghost-job score | Show "last seen open" and employer-verified badge on every posting | Fewer dead applications | M | P1 | Under 2% of queued applications hit a closed posting over 4 weeks |
| Match quality explanation | Jobright match scores (S13, third-party) | Eligibility / fit / preferences / confidence separated; false exclusions 0% in benchmark | Not validated on real student outcomes | "Why this match" panel plus user feedback thumbs | Trust, fewer wasted applications | S | P1 | At least 70% of matches rated "relevant" by beta users (n at least 100 ratings) |
| Tailored résumé | Simplify+, Jobright, Teal keyword tailoring | Résumé versions and saved answers; no per-posting tailoring called out in STATE | Per-posting résumé tailoring not stated | Grounded résumé variant per role using only profile facts | Addresses "generic résumés" | M | P1 | Blind rating: tailored beats base résumé in at least 60% of 50 pairs; 0 invented claims |
| AI essays and answers | Simplify+ AI answers, AIApply (S1, S9) | Grounded essays with claim verification (unmerged; no model benchmark yet) | Not deployed; no model evaluation | Merge, run model benchmark, show citations to profile evidence | Addresses low-quality AI writing | M | P0 | Factual score 1.00 and intervention rate at or below 0.26 on model run; students edit under 30% of words |
| Recruiter networking | Simplify referral tools, LinkedIn InMail (S1, S5) | Research plus drafted outreach, user sends; 7 companies verified | No tracking of replies; no send integration | Reply tracking via Gmail reader; follow-up reminders | Differentiator; the market is thin here | M | P1 | At least 25% of drafts sent by users; reply rate measured over 4 weeks |
| Inbox and status tracking | Simplify tracker with Gmail (S1); Teal tracker | Gmail read-only reader, tracking; Outlook blocked | Outlook missing | Keep Gmail; Outlook only after admin consent path | Less manual tracking | M | P2 | Status auto-updated correctly on at least 90% of 50 sample emails |
| Transparency and agent view | None found with a live view | Live agent view, Needs Attention reasons | Not packaged as a marketing proof | Daily report with every action and evidence | Counters opaque automation | S | P1 | 100% of submissions have a replayable log; shown in demo |
| Pricing and billing trust | Free tiers (Teal, Simplify); LoopCV 7-day refund (S11) | No billing live; planned $14.99 per month | Billing complaints dominate rivals | Monthly, cancel in 2 clicks, written refund policy, no auto-renew surprises | Directly answers top complaint | S | P0 | Cancel flow in at most 2 clicks; 0 billing-related support tickets in the first 50 payers |
| Scale and reliability | LinkedIn, Handshake | One server, 5-10 students, 1 agent at a time | Capacity cap | Precompute embeddings; larger server when demand exists | Faster first scoring | M | P2 | First scoring pass under 5 min for 10 concurrent new users |

## Where InternPilot can win

* **Intern-specific, verified supply.** Rivals draw stale and ghost-job complaints (S4 S6 S13 S15); InternPilot's directory is built from employers' own ATS and careers APIs with intern-only classification.
* **Honest automation.** Rivals are criticised for submitting to bad matches and offering no approval step (S10); InternPilot can show stop reasons, receipts and a live agent view.
* **Field-neutral engineering matching** for all disciplines (civil, mechanical, electrical, not only software), where most tools target software roles (unverified generalisation).
* **Grounded writing.** Claim verification against profile evidence is a clear answer to "AI writing" worries, once the essays work is merged and benchmarked.
* **Recruiter outreach on top of applying.** Only Simplify, Jobright and LinkedIn touch it; drafting plus reply tracking is thin competition.
* **Price and billing fairness.** $14.99 per month is below Simplify+ monthly ($39.99) and reported Jobright Turbo and Teal+ monthly ($29-$40); lead with a clear refund policy because billing is rivals' main weakness. This holds only if usage costs permit; no billing exists yet.
* **Student safety.** Isolation and per-user sandboxes (20/20 checks) support a privacy story, and the agent never sends outreach itself.

## Don't copy

* **Mass-apply volume mode** (LazyApply style): spam harms employer relations and user outcomes, and the review record is poor (S18).
* **Automation with no review option** (Simplify Autopilot's default): opposite of InternPilot's trust position.
* **Credit packs and weekly billing** (Simplify+ $19.99 per week, AIApply packs): the source of most refund disputes.
* **LinkedIn automation:** terms and account-ban risk (not researched here; unverified); the project already excludes it.
* **Workday auto-apply:** deliberate exclusion stays until accuracy can be proved.
* **Engagement-ranked feeds** (Handshake): optimises clicks, not fit.
* **Premium InMail-style paywalls**: networking should come from the student's own channels.
