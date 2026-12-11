<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/mark.svg">
    <img src="docs/brand/mark-dark.svg" width="28" height="28" alt="">
  </picture>
  InternPilot
</h1>

An autonomous agent that finds internships, scores them against your verified profile, and fills out and
submits applications on the employers' own portals (Greenhouse, Lever, Ashby, SmartRecruiters, Workday).
It runs in the background on your Mac, is controlled from a Chrome extension and a local dashboard, explains
every decision, and stops to ask you whenever an answer is not already on file. It applies only to the
internships you choose.

```bash
scripts/install.sh  # background service (starts at login) + Chrome extension helper; then Load Unpacked
./run.sh demo       # or just try it: synthetic profile, simulated portals, dashboard at http://127.0.0.1:8765
```

![Explore](docs/screenshots/01-explore.png)

> Screenshots come from the built-in demo (`./run.sh demo`), which uses a synthetic profile and
> simulated employer portals. No real person or company data is shown.

## What it does

| Stage | How |
|---|---|
| **Discover** | Its own discovery engine, no Runway needed. An employer directory (hundreds of employers, growing) is read straight from each employer's public job-board API (Greenhouse, Lever, Ashby, SmartRecruiters, and the search API of Eightfold career sites such as Microsoft's, NVIDIA's and Qualcomm's own careers pages, paced and allowed by their robots.txt) on a schedule: every 60 minutes for employers with open internships, less often for quiet ones, with backoff for failing ones. The directory grows from your settings, companies you add (by name or by a job link), and the MIT-licensed community list (github.com/vanshb03/Summer2027-Internships), whose Workday, iCIMS and company-site postings are kept with the employer's direct link. Only new or changed postings are fetched in full. Each posting keeps the employer's posting date, when InternPilot found it, when its content last changed, and when it was last confirmed open. A posting closes only after two successful reads in a row miss it (never because a source failed). Postings are de-duplicated across sources (normalized company, title and city, or the same posting-specific link; a generic careers page shared by many roles never makes two postings duplicates). Company names are cleaned of job-board wording ("Raft Company Website" is Raft). Search matches every word in any order ("Microsoft internships" finds Microsoft's internships) and, under the results, says how many more matches the filters hide (low match, ineligible, still being scored, closed, duplicates) and when the employer's careers site was last read, so "hidden by filters", "nothing listed" and "not discovered" read differently. |
| **Match** | A 0–100 score using your rubric: skills 30, projects/experience 25, education 20, interests 15, location 5, recency 5. Cheapest first: every posting is scored by rules (no model, no cost); only those near the review line get the local-embedding stage; at most 40 per pass (best first) get Claude's review (adjustment bounded to ±10), and unchanged postings are never re-scored. Postings that fail a mandatory requirement are rejected outright: PhD/Master's only, new grad, graduation window, minimum GPA, active clearance, outside the US, wrong term, other-university only. |
| **Decide** | Eligible postings scoring ≥ 60 wait in Explore for you to pick (≥ 85 marked priority); < 60 skip. Nothing is applied to until you press Apply. An opt-in autonomous mode (`matching.auto_queue`) queues postings ≥ 75 by itself. All thresholds are configurable. |
| **Apply** | Playwright drives the real form. It fills the form from your profile and a growing knowledge base of answers you've verified, attaches your resume, and writes open-ended answers with Claude from verified facts only. It then confirms the submission and saves a screenshot and an HTML receipt. |
| **Recover** | Fixes what it can by itself first: a crashed tab, dropped connection or page that navigated mid-fill is started over once in a fresh tab; a form still rendering ("Fetching application form") is waited for; a portal that says "try again later" is reloaded once, then retried later while other applications on that site wait out a short cool-down. Bounded retries with exponential backoff and jitter, a per-source circuit breaker, and saved browser sessions. Only a real human check (a CAPTCHA, an emailed code), a login wall, an unknown question or an attestation pauses an application, after everything else is filled; you are notified and the batch moves on. |
| **Supervise** | Daily cap, minimum score, preferred and excluded companies, locations, search interval, LLM budget, the Auto Submit switch, dry run, pause/resume, and an emergency stop. |

![What InternPilot entered on an application](docs/screenshots/06-application-detail.png)

## Architecture

```mermaid
flowchart LR
    subgraph Sources
      GH[Greenhouse API]; LV[Lever API]; AB[Ashby API]; RW[Side panel: add posting]; JS[JSON import]
    end
    Sources --> D[Discovery Agent<br/>sanitize · dedupe · expire · breaker]
    D --> DB[(SQLite WAL / PostgreSQL<br/>SQLAlchemy · Alembic<br/>17-state lifecycle · submit intents)]
    P[Profile Agent<br/>verified facts · KB · retrieval] --> M
    DB --> M[Matching Agent<br/>rubric · local embeddings<br/>eligibility rules · Haiku review]
    M --> S{Supervisor<br/>policy · caps · pause/stop<br/>restart recovery}
    S -->|≥ auto threshold| W[Worker pool<br/>async · N browser contexts<br/>per-domain limits · memory cap]
    W --> A[Application Agent<br/>Playwright state machine]
    S -->|review band| X[Dashboard: Explore<br/>Apply · Apply selected · Apply all]
    X -->|queued| W
    S -->|needs a person| H[Dashboard: Needs Attention]
    A --> F[Form engine<br/>scan · decide · fill]
    F --> R[Response Agent<br/>Opus · grounded answers<br/>exact + semantic caches]
    A --> V[Verification Agent<br/>confirmation · receipts]
    A --> E[Error Recovery<br/>retry · backoff · breaker]
    F -->|unknown / sensitive| H
    H -->|your answer → KB| P
    DB -->|SSE tail| UI[React dashboard<br/>FastAPI · live events]
```

Code map:

| Path | Role |
|---|---|
| `internpilot/agents/discovery.py` | Discovery Agent |
| `internpilot/agents/profile.py` | Profile Agent: profile schema, deterministic answers, KB, option matching |
| `internpilot/agents/candidate.py` | Candidate knowledge base: every fact the agent may state, each with its source |
| `internpilot/agents/resolver.py` | Question resolver: verified memory, GPA rules, validated LLM reasoning, reuse of your answers |
| `internpilot/agents/matching.py` | Matching Agent: rubric, eligibility rules, LLM review |
| `internpilot/agents/application.py` | Application Agent: per-portal state machine |
| `internpilot/agents/responses.py` | Response Generation Agent |
| `internpilot/agents/verification.py` | Verification Agent |
| `internpilot/agents/recovery.py` | Error Recovery: retries, backoff, circuit breaker |
| `internpilot/agents/supervisor.py` | Supervisor: scheduling, policy, controls |
| `internpilot/core/worker_pool.py` | Async worker pool: durable claims, per-domain limits, submit gate, memory-aware cap |
| `internpilot/core/lifecycle.py` | The 17-state lifecycle and its allowed transitions |
| `internpilot/browser/` | Shared Chromium, isolated contexts, saved sessions, keychain credentials |
| `internpilot/db.py`, `schema.py`, `migrations/` | SQLAlchemy Core data layer (SQLite or PostgreSQL), Alembic migrations, restart recovery |
| `internpilot/llm.py` | Claude client: model routing, exact-match cache, token and cost accounting |
| `internpilot/embeddings.py`, `rag/` | Local embeddings (fastembed) with a content-hash cache; prompt compression |
| `internpilot/cli.py`, `logjson.py` | `python -m internpilot` command line; structured, redacted logging |
| `internpilot/ats/forms.py` | Generic form engine: scans inputs, react-select menus, button toggles, radio/checkbox groups |
| `internpilot/sources/` | Job sources |
| `internpilot/security.py` | Prompt-injection defenses |
| `internpilot/dashboard/` | Dashboard API, session guard, live-event stream |
| `internpilot/events.py` | Typed live events, redaction, SSE dispatcher |
| `web/` | React dashboard (TypeScript, Vite, Tailwind, TanStack Query, Recharts) |
| `sim_portal/` | Simulated employer portals used by the tests and the demo |
| `extension/` | Chrome extension (TypeScript, Manifest V3): side panel, popup, badge, notifications |
| `scripts/` | `install.sh`, `update.sh`, `uninstall.sh` (launchd service and Chrome native messaging host) |

## Install

Requires macOS for the background service, Python 3.11+, Node 20+ and Google Chrome.

### Background service and Chrome extension (recommended)

```bash
git clone <this repo> && cd InternPilot
cp profiles/example_profile.yaml data/profile.yaml   # optional: or start empty and use the dashboard's Profile page
scripts/install.sh
```

`install.sh` sets up `.venv` and Chromium, builds the dashboard and the extension, moves `ANTHROPIC_API_KEY`
from your shell into the macOS Keychain (if set), registers the Chrome helper, registers the
`com.internpilot.agent` LaunchAgent and checks that the backend answers. Your `data/` folder, `config.yaml`,
history and saved answers are never touched. Then load the extension once:

1. Open `chrome://extensions` and turn on **Developer mode**.
2. **Load unpacked** → choose `InternPilot/extension/dist`.
3. Pin InternPilot from the puzzle-piece menu.

From then on nothing needs a terminal. The service starts at login and restarts after a crash. A second copy
waits instead of running twice, and interrupted applications are recovered on the next start. When idle it
uses about 120 MB of memory and well under 1% CPU, with no browser running. It keeps working when the dashboard
is closed. Restarting never changes what you chose: a paused or stopped agent stays paused or stopped, and
starting never queues anything.

| | |
|---|---|
| Update | `scripts/update.sh` (git pull, then reinstall in place; data kept, database migrated on start) |
| Uninstall | `scripts/uninstall.sh` (`--forget-key` also removes the API key from the Keychain); then remove the extension |
| Logs | `data/logs/service.log` (service output), `data/logs/internpilot.jsonl` (structured, redacted) |
| Stop until next login | `./run.sh shutdown` · start again: the extension's **Start agent**, or `launchctl kickstart gui/$(id -u)/com.internpilot.agent` |

### Without the service

```bash
git clone <this repo> && cd InternPilot
./run.sh demo        # synthetic profile + simulated portals; dashboard at http://127.0.0.1:8765
```

`run.sh` creates `.venv`, installs the Python packages and Chromium, copies `config.example.yaml` to
`config.yaml` (dry run), builds the dashboard when its sources changed, and then runs the command you give it
(default `start`). It does each step only when needed, so it is also the everyday launcher.
`./run.sh doctor` checks the setup.

Manual equivalent:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # requirements-dev.txt adds ruff, mypy, coverage, pip-audit
playwright install chromium
(cd web && npm ci && npm run build)        # dashboard bundle, served by the Python app
python -m internpilot start
```

## Dashboard

`start`, `demo` and `dashboard` serve it at http://127.0.0.1:8765 (localhost only by default).

Four sections, a batch indicator and a settings icon. Everything technical lives under Settings → Diagnostics.

| Section | What it does |
|---|---|
| **Explore** (home) | **Refresh internships** looks for new postings and scores them (it never applies). Every eligible internship in one compact table: company, position, location, match score, posting date and status. Search, filter (status, minimum match, platform), sort, and open a posting for its score breakdown. **Apply** acts on one posting, **Apply selected** queues exactly the checked ones, and **Apply all** queues every eligible posting you haven't applied to that matches the current filters, showing the count before you confirm. After that the agent works through the batch on its own. With **Auto Submit** on (the switch in the header), that click authorizes exactly those applications to be submitted, with no prompt per application; with it off, Apply fills forms without submitting (dry run). Duplicates, daily caps, eligibility and submit locks still apply. The header shows progress as *done / total* |
| **Needs Attention** | Only things a person has to do: sign in, a CAPTCHA or human check, questions only you can answer (attestations and sensitive disclosures flagged), unconfirmed submissions, and failures. Each item says what is needed and has one direct action: open the browser on that application, answer inline, retry, or say whether it was submitted. Resolving an item resumes that application while the others keep running. The count sits next to the nav label. With nothing waiting it reads "You're all caught up." |
| **Applications** | Grouped as **Queued**, **Applying**, **Needs Attention**, **Submitted**, **Submission Uncertain**, **Failed** and *Filled (dry run)*, with date, match and status. Opening one is optional; it shows the submission record (the batch that authorized it, the pre-submit checks, and what confirmed it: the confirmation message, the reference number, the saved receipt), the confirmation or error, the application URL, the resume used, the cover letter, open questions, and **every field exactly as entered**, each tagged with where the answer came from (profile, saved answer, rule, or written by AI). *Filled, not submitted* (dry run) is never shown as *Submitted* |
| **Outreach** | Contact the recruiters who hire interns at companies you pick. **Find recruiters**: choose companies from your history or type any company. InternPilot researches each one on the web and checks every person it finds: a real LinkedIn profile in the search results, the right name, still at the company, and a university, early-career or engineering recruiting role. Each card shows who passed, a **Verified / Likely / Unconfirmed** badge, **Why this person** (the checks and sources), who was left out and why, and what the research cost. Tick the recruiters you want, pick a preset, **Write N messages**. **Copy and open profile** copies the note and opens their LinkedIn profile in your browser, where you send it yourself; **I sent it** records it. **History** keeps what you sent, so nobody gets a second message. **Presets** are guidance you can create and edit, not scripts. The same workflow is in the Chrome side panel |
| **Profile** | Everything the agent knows about you, in collapsible sections that save as you type: **Resume** (upload, preview, download, replace, earlier versions; **Review what's on it** reads the resume and shows, section by section, what would change, so you confirm before anything is written; a GPA stays with the school it is printed next to), **Personal information**, **Education** (one record per school, including transfers; a GPA can be *not yet established*), **Experience and skills**, **Work authorization**, **Voluntary self-identification**, **Career preferences** (they drive discovery and matching; changes re-score your matches a minute after you stop editing), **Saved answers** (search, edit, turn off, delete; general or one-company; questions paused applications are waiting on, asked once), **Writing preferences** and **Your data** (export everything as a zip, or delete it). A completeness bar lists what applications still need. Work authorization and self-identification are never inferred from a resume, name, address or school: only what you state is used. They are stored encrypted, answered on forms without a model, and never used for matching, ranking, recruiter research or writing. Self-identification items not provided are declined, and each can be set to *use my answer*, *always decline* or *ask me each time* |
| **Settings** | Minimum match, target roles and locations, daily limit, browser concurrency, API budget and models, and the Auto Submit switch. Also every other setting, and **Diagnostics** (live log, workers and resources, the 17-state pipeline, analytics) |

The agent menu in the header shows whether the agent is running and holds pause, resume and the emergency stop.
The interface is warm and dark: a charcoal canvas lit by slow ambient copper, champagne and sage light, ivory
type, frosted glass for the navigation, menus, drawers and toasts, and solid panels for listings so they stay easy
to read. Titles use Instrument Serif and everything else Inter, both bundled locally. Match quality, selection and
status use restrained colour, always alongside a number or a word. It is keyboard-friendly (`/` or ⌘K to search,
`esc` to close a panel) and respects reduced-motion settings. The InternPilot mark (colour and one-colour versions)
is in `docs/brand/`. The Chrome extension's side panel and popup share the same look, fonts and colour mark.

**Company logos.** Every internship, in every section and in the Chrome side panel, carries its company's logo
in a 40–48 px rounded tile (one `CompanyLogo` component, one `/api/logos` cache for Explore, Applications,
Outreach, job details and the side panel). Logos come only from the company's verified official domain:
the employer's own job board (Lever and Ashby posting pages carry the uploaded logo and full name; Greenhouse
boards sometimes carry one); otherwise a website the employer itself names (Ashby's public website, a Greenhouse
board's logo link, a link in the posting, or the host of its own application site: `apply.careers.<company>.com`,
`<company>careers.com`, `<company>.jobs`); otherwise Wikidata's official website for the business whose name or
alias is exactly the company's and whose domain agrees with the employer's own links (with no such links, the
domain must be the company's name). From that domain: the site's square app icons (96 px or more, web-manifest
icons included), then the small logo and the logo Wikidata records for the same company (Wikimedia Commons
renders them as PNG with their real colours and proportions), then a large favicon. Domains are never guessed
from a name alone. Each image is fetched over HTTPS from a public address, size-capped, decoded, refused when
blank or one flat colour (broken placeholders), and re-encoded as PNG (never served as fetched, never SVG).
Results are cached under `data/logos`: successes for 30 days (a working logo is kept if a refresh fails),
temporary failures (timeouts, refusals, rate limits) retried after 6 hours, "no logo anywhere" after 7 days.
Name variations share one entry ("NVIDIA Corporation" and "NVIDIA"). Wikimedia is asked at most once every 2
seconds and its rate limits are respected, so the first full pass over a large directory takes a while; logos
appear as they are found. Wide wordmarks sit on a neutral tile; with no real logo the tile shows the company's
initials, never a broken or wrong image. Boards also give the employer's display name, which replaces a board
slug in the stored postings ("acme" becomes "Acme Robotics").

| | |
|---|---|
| ![Needs Attention](docs/screenshots/04-needs-attention.png) | ![Batch progress](docs/screenshots/03-batch.png) |
| ![Applications](docs/screenshots/05-applications.png) | ![Settings](docs/screenshots/07-settings.png) |

**Live updates.** The agent writes events and state transitions to the database, which stays the source of
truth. The dashboard tails both tables and pushes them to the browser over Server-Sent Events with resumable
ids. A reconnecting tab gets what it missed (from memory, or from the database after a restart). If it missed too
much, it is told to reload its data. Events only tell the page which data to refetch. With no tab open the
stream does no database work, and closing or refreshing the page never affects the agent.

**Security.** The server accepts only localhost host names. The page sets an HttpOnly, SameSite=Strict
session cookie. Every API call needs it, and every change also needs a custom header and a same-origin
`Origin`. Logs and events are redacted before they leave the server: emails, phone numbers, tokens, cookies,
secret URL parameters, and your own contact details and address. Every action goes through the same
lifecycle rules as the agent: a verified submission can't be re-queued, and an uncertain one can't be retried
until you say what happened.

Notifications link here: `/attention?job=<id>` scrolls to and highlights that application.

Development: `python -m internpilot dashboard` in one terminal and `cd web && npm run dev` in another (Vite on :5173
proxies the API).

### Outreach

**You send every message; InternPilot never touches LinkedIn.** LinkedIn's User Agreement forbids bots, scrapers
and automated messages or invitations, and accounts are restricted for it. Its messaging and people-search APIs
are only open to approved partners (Sales Navigator, Talent Solutions), not to individuals. So nothing here
requests, reads or automates linkedin.com, and there is no content script on it.

How a round works:

1. **Pick companies.** **Find recruiters** lists the companies in your history (ones you applied to first) and
   takes any other company you type.
2. **Research.** For each company, Claude (Opus 5.5, medium effort) runs about ten web searches with Anthropic's
   server-side web search tool, looking first for university, campus, early-career and intern recruiters, then
   technical and engineering recruiters (hardware or software to match your internships), at the company's US
   locations. It reports at most a handful of people and must quote each LinkedIn profile link exactly as it
   appeared in a search result. Web pages are treated as untrusted data, never as instructions. Three companies
   are researched at a time.
3. **Verify, in plain code.** The model's report is only a claim. Each person is checked against the search results
   the model actually received: the LinkedIn link must be one of those results (so it exists and nothing is
   invented or guessed), the name on that result must match, the result must not say "former" or "ex-", the person
   must be US-based, and the title (or the LinkedIn headline when the title isn't shown) must be a recruiting role
   for engineers or students. Anyone failing a check is dropped, and the card lists who was left out and why.
   - **Verified**: the LinkedIn headline in the results shows the company, and a second source (the company's site,
     a press page, another LinkedIn page) confirms them.
   - **Likely**: one of those two checks passed, or there is no job title to go on.
   - **Unconfirmed**: found, but nothing confirms they still recruit there, or the sources disagree. Check the
     profile before writing.
   Kept recruiters are ranked: university and early-career recruiters first, then technical and hardware or
   software recruiters for your field; an Unconfirmed person ranks well below a Verified one with the same role. The profile link is always the person's own
   `linkedin.com/in/…` page, never a search page.
4. **Pick and write.** Tick the recruiters you want, pick a preset, **Write N messages**. The writer uses the preset
   as guidance and personalizes from your verified facts (the same knowledge base and grounding checks as
   application answers), the recruiter's name, title and focus, the company, the internship, and whether you
   already applied (it never claims you applied when you didn't). Every number must be in your facts, any link,
   email or phone must be yours, and drafts with em dashes, stock phrases ("I hope this finds you well",
   "passionate", "excited to"), emojis or placeholders are rejected and rewritten once. Connection notes stay
   within LinkedIn's 300 characters. Edit any draft inline, or **Rewrite** it with another preset.
5. **Send, yourself.** **Copy and open profile** copies the note and opens the recruiter's profile in a normal tab,
   where you are signed in to LinkedIn as usual (or a pre-filled email when the preset is an email and the address
   is known). Paste, send, then **I sent it**. Mark **They replied** in History when they do.

Research is reused for 14 days; **Look again** on a card runs it fresh. It has its own daily allowance (**Research
spend per day** in Sources, $5 by default, $1 to $25), separate from the $3 application budget, so outreach can't
starve applications. Without an Anthropic API key there is no research; each card then offers LinkedIn people
searches you run yourself, and **Add recruiter** takes a profile you pick.

Measured on real companies (December 2026, details in [DEVELOPMENT_PROGRESS.md](DEVELOPMENT_PROGRESS.md)): 8
research runs across 7 companies (NVIDIA, Texas Instruments, Garmin, Lockheed Martin, Samsung Semiconductor,
Qualcomm, Lightmatter) took 35 to 62 seconds and 10 to 12 searches each, cost $0.43 to $0.77 ($0.61 on average),
and returned 1 to 8 recruiters per company. In a manual check of 10 kept recruiters, 4 were confirmed by an
independent non-LinkedIn source (company site, company blog, an org chart, a profile aggregator), none were
contradicted, and 6 could not be checked independently. Two limits remain: people with the same name at different
companies can be confused when only one source mentions them, and a profile updated after the search engine last
crawled it can be out of date. The badge says how much was confirmed; read **Why this person** before writing to
anyone marked Unconfirmed.

**Connecting LinkedIn.** There is no LinkedIn sign-in in InternPilot, on purpose. The only LinkedIn API open to
individuals, Sign In with LinkedIn (OpenID Connect), returns your name, email and photo. It can't search people or
send messages: those APIs are limited to approved partners. Storing your LinkedIn password or session cookies and
acting with them would be the automation LinkedIn forbids. So the authorized connection is the one you already
have: profile links open in your own Chrome, signed in as you, and you press Send. Your own LinkedIn URL, if you
want it in a message, comes from the links in your local `profile.yaml`, which is never committed.

Guards: one message per recruiter, ever (also when the same profile or email turns up under another company);
at most 2 recruiters per company (1–3, in Sources); at most 10 messages opened or sent per day (5–20). Free
LinkedIn accounts get a limited number of invitations a week, and a steady pace keeps an account in good standing.

| Source | What it gives | Cost | Status |
|---|---|---|---|
| Web research with verification (Claude + Anthropic web search) | named recruiters with their own LinkedIn profile links, checked against the search results | about $0.61 a company ($10 per 1,000 searches plus tokens), own daily allowance | on with the Anthropic API key; measured on 7 real companies |
| LinkedIn people search links | the search, opened in your browser | free | shown only when research is unavailable |
| People you add (profile link, name, title) | exactly who you picked | free | always on |
| [Hunter.io](https://hunter.io) Domain Search, your key | recruiters whose work email is on public pages, with title and often LinkedIn | free plan: 50 credits a month; a free Email Count call first skips companies with no recruiting contacts | parsing tested against Hunter's live API with its documented test key; not yet run with a real key |
| [Brave Search API](https://brave.com/search/api/), your key | one public web search per company for recruiter profiles (result titles and links only) | $5 free credit a month, then $5 per 1,000 searches; card required | tested with sample responses only; not yet run with a real key |
| LinkedIn APIs | not available to individuals | n/a | not used |
| Google Custom Search JSON API | closed to new customers, ends January 1, 2027 | n/a | not used |
| Job postings already stored | recruiter names, in principle | free | not used: 0 of 364 real postings name a recruiter |

Keys are saved in the macOS Keychain from the Sources popover (or `HUNTER_API_KEY` / `BRAVE_SEARCH_API_KEY` in the
environment), never in a file. The Chrome side panel does not show drafts on LinkedIn profile tabs: matching the
active tab's URL needs the `tabs` permission, which Chrome presents as reading your browsing history, and the
copy-and-open flow already puts the note on your clipboard.

### Email (Gmail or Outlook, read-only)

Settings › Email connects a Gmail or Outlook mailbox so InternPilot notices when employers write about your applications.
Each email gets one of seven labels and is linked to the company and internship it is about:

| Label | Example | Where it shows |
|---|---|---|
| Application received | "Thank you for applying to …" | Applications (latest email column, drawer); settles an uncertain submit |
| Interview invitation | "We'd like to schedule a call", scheduling links | Needs Attention, Applications |
| Recruiter reply | a person (not a no-reply address) writing back, or a recruiter you reached through Outreach | Needs Attention, Applications |
| Assessment | HackerRank, CodeSignal, HireVue invitations | Needs Attention, Applications |
| Rejection | "we have decided to move forward with other candidates" | Applications |
| Status update | under review, withdrawn, posting closed | Applications |
| Needs you | an emailed verification code, an offer, a form or document to complete | Needs Attention (a code sits next to the application paused on it) |

The Chrome extension's badge counts the Needs Attention emails too, and notifies once per email.

- **Read-only.** Gmail: the `gmail.readonly` scope only (plus `openid email` to show the account). Outlook:
  Microsoft Graph with the delegated `Mail.Read` permission only (plus `offline_access` and `openid profile`). The
  code makes only GET requests: list new messages (Gmail: their IDs, then each one's sender, subject and preview),
  and read one message's body. It cannot send, move, label, flag or delete mail.
- **You sign in yourself.** Gmail: Connect opens Google's sign-in page in your own browser; Google sends the browser
  back to a one-shot listener on `127.0.0.1` that accepts only the sign-in it started (state check, PKCE). Outlook:
  Microsoft's device-code sign-in (a short code you type at microsoft.com/devicelogin). Passwords and two-factor
  prompts only ever go to Google's or Microsoft's page. The refresh token is stored in the macOS Keychain
  (`InternPilot` / `gmail_refresh_token` or `outlook_refresh_token`); access tokens live in memory only. Disconnect
  deletes it.
- **Not the whole mailbox.** Only messages newer than the last check (the first sync looks back 30 days) are
  listed. A body is read only when the sender is an applicant tracking system or assessment platform (Greenhouse,
  Lever, Ashby, Workday, iCIMS, HackerRank, …) or a company you applied to, *and* the subject or preview is about an
  application, or the subject itself says it is about an internship application ("Thank you for applying to the
  … Intern", from a company you applied to some other way). Only those are kept, as a 600-character snippet. Checks run every 2 minutes, every 20 seconds while
  an application is paused on its verification step.
- **Email is untrusted.** Deterministic rules label each message first; the inexpensive model is a fallback that may
  only pick a label (its input is sanitized and wrapped as untrusted `<page>` data). A verification code is only
  ever taken from the text by the rules, shown to you with a copy button, and never typed by InternPilot. Nothing an
  email says is followed.
- **Which internship.** In order: the posting's own ID or link in the email (Greenhouse and iCIMS job IDs, Lever and
  Ashby posting IDs, Workday R-numbers); then the company, from the sender or subject, its own email domain, or its
  ATS tenant (`acme@myworkday.com`, `boards.greenhouse.io/acme`); then the posting title among that company's jobs,
  tolerant of "Engineer"/"Engineering", season and year, preferring the most specific title. Jobs you applied to
  outside InternPilot (kept or marked submitted) are candidates too, after InternPilot's own applications. Dry runs
  never reached the employer, so a company-only email ("Thanks for applying to Acme") is linked only when there is
  exactly one real application there (a live attempt, or marked submitted), and not when the email names a different
  role. Otherwise it is shown with the company and linked to no application.
- **Status updates only when unambiguous.** An employer confirmation that names the company *and* the posting
  title (or the only application at that company, within 3 days) settles a Submission Uncertain, or a submission
  paused on its verification step, as Submitted; the application keeps the email as evidence. Rejections and
  invitations are recorded without changing any status. With several applications at one company and no title in
  the email, the email is shown as "not linked for certain" and nothing changes.

**Gmail setup** needs a Google Cloud project you own (free, about ten minutes, once), with your Gmail account:
create a project; enable the Gmail API; in Google Auth Platform choose Get started (audience External) and add your
Gmail address under Audience › Test users; under Clients create one of type **Desktop app**. In Settings › Email
choose Gmail and paste the client ID (it goes to `config.yaml` as `mail.google_client_id`, or set
`INTERNPILOT_GMAIL_CLIENT_ID`) and the client secret (it goes to the Keychain as `gmail_client_secret`, or set
`INTERNPILOT_GMAIL_CLIENT_SECRET`; `python -m internpilot mail gmail-secret` stores it from a hidden prompt). While the
app is in Testing, Google ends the sign-in after 7 days and InternPilot asks you to connect again; publishing the app
(Audience › Publish app) avoids that, and Google then shows its "unverified app" notice on your own app's sign-in.

**Outlook setup** needs a Microsoft app registration you own (about five minutes, once): Entra › App registrations › New
registration, no redirect URI; Authentication › Allow public client flows; API permissions › Microsoft Graph ›
Delegated › `Mail.Read`. Paste its Application (client) ID in Settings › Email (it goes to `config.yaml` under
`mail.client_id`, or set `INTERNPILOT_OUTLOOK_CLIENT_ID`). The tenant (`mail.tenant` or
`INTERNPILOT_OUTLOOK_TENANT`) depends on who the registration accepts: "Accounts in this organizational directory
only" (registered inside your school's directory, the usual case) needs your school's domain or tenant ID;
"Accounts in any organizational directory" works with `organizations`. Many universities don't let students register apps (use a
free personal Azure account for the registration) and require an administrator to approve `Mail.Read` for a new
app; Microsoft's page then shows a request form, and InternPilot explains the AADSTS error it gets back.

From a terminal (the same database and Keychain as the service, so no restart is needed):

```bash
python -m internpilot mail connect   # Gmail: opens Google's page; Outlook: shows a code for Microsoft's page
python -m internpilot mail sync      # one check now
python -m internpilot mail recent    # the latest matched emails (no bodies)
python -m internpilot mail rematch   # label and link stored emails again after a rule change (no status changes)
python -m internpilot mail status
```

Reliability: the access token is renewed from the refresh token on every check (Microsoft also rotates the refresh
token) and only a revoked or expired one (`invalid_grant`) asks you to connect again; network errors keep it. Each
check re-reads the last 15 minutes so late deliveries are not missed (message IDs prevent duplicates; Gmail messages
already looked at are not fetched again), and a 429/503 pauses checks for the time its `Retry-After` asks. Switching
between Gmail and Outlook keeps the emails already matched and starts the new mailbox from its 30-day look-back.

## Chrome extension

<img src="docs/screenshots/09-extension-popup.png" width="320" align="right" alt="InternPilot popup">

The toolbar popup shows the agent's status, how many internships are available, how many applications need
you, and the current batch's progress. Its buttons are **Open side panel**, **Open dashboard**, **Discover
Internships** and **Pause/Resume** (or **Start agent** when the service is down). The badge counts the
applications waiting on you.

**Side panel.** Stays open next to whatever you're browsing. It lists your matched internships with company
logos, match scores and statuses (*Not applied* or *All eligible*, with search). Tick some and press **Apply
selected**, or **Apply all** to queue every eligible internship you haven't applied to (it shows the count and
asks first). The **Auto Submit** switch at the top is the same switch as the dashboard's: with it on, those
Apply clicks authorize the agent to submit exactly the internships you picked. Both use the dashboard's rules:
daily limits, the duplicate check and the pre-submit checks.

**Needs you.** Applications paused on a check only you can do (a CAPTCHA, an emailed code, a sign-in) appear at
the top of the panel with what is waiting and how much is already filled. **Verify** opens that application in
InternPilot's browser window: the agent fills it again from the saved answers, presses Submit, and waits while you
complete the check; if the portal needs Submit pressed again afterwards (an image CAPTCHA that cleared, an emailed
code typed into its box) the agent does it, then records the confirmation. When read-only Outlook found the
emailed code it is shown there to copy. One window at a time; the panel says how it ended. With Auto Submit off,
Verify opens the filled form without submitting it.

**Outreach.** The **Explore | Outreach** switch under the header opens the same workflow as the dashboard's
Outreach page: **Find recruiters** (search your history or add any company), a card per company with its logo, the
research summary and the verified recruiters (initials, name linked to their LinkedIn profile, badge, title,
location, and **Why this person** with the checks and sources), tick recruiters, choose a preset, **Write N
messages**, edit each note, **Copy and open profile** (copies the note and opens the profile in a new tab), **I sent
it**, **Skip**, **Not relevant**, **Look again**, and a **History** tab. Presets are edited in the dashboard. Opening
a tab needs no extra permission, and the extension still has no access to linkedin.com.

When the active tab is an employer posting on Greenhouse, Lever or Ashby, for example one you reached with a
job site's own Apply button, the panel offers **Add to InternPilot**. The backend then reads that posting
from the employer's public board API, scores it and adds it to Explore. It never applies on its own. Workday
postings are recognised but can't be added yet: they need a candidate account and have no public posting API.

*Runway.* Runway's Terms of Service (§2.3) forbid accessing the service by any means other than its own
interface, and forbid robots, scrapers or other automated means; Runway publishes no API or extension
program. So the extension never reads, scripts or scrapes Runway pages, never touches your Runway cookies or
password, and the old opt-in Runway reader (`RunwaySource`) stays disabled. You browse Runway yourself, signed
in as usual; when you click a role's Apply link you land on the employer's posting, which the side panel can
add from the employer's public data.

Chrome notifications are raised for human verification, unanswered questions, a required sign-in, an
unconfirmed submission, a failed application and a finished batch. Each one appears once. Clicking it opens
that application in Needs Attention, or Applications for a batch. The service worker checks every 30 seconds
and sleeps in between.

**How it connects.** The extension (TypeScript, Manifest V3, `extension/`) has a fixed ID, set by the public key
in its manifest. It asks a native messaging host for the backend address and a token. Chrome starts that host
only for this extension ID. The token lives in `data/.extension_token` (mode 0600), and the extension keeps it
in memory only. The backend accepts the token only on the extension's endpoints: `GET /api/summary`,
`POST /api/ext/control` (pause, resume, discover), `GET /api/ext/jobs` (no descriptions or application data),
`POST /api/ext/apply`, `POST /api/ext/import`, the company logos, and the Outreach paths under
`/api/ext/outreach` (find, draft, edit, open, mark sent, dismiss, history; not presets, settings or keys). It never reaches settings, the profile,
answers or application records. Any request that names another origin is refused. The extension's permissions
are `alarms`, `notifications`, `nativeMessaging`, `sidePanel` and `storage`, plus host access to
`http://127.0.0.1:8765` and to the Greenhouse, Lever and Ashby job-board hosts. The job-board access only lets
the side panel see that the active tab is a posting: there are no content scripts and no `scripting`, `tabs` or
`cookies` permission, so it cannot read or change any page or see any other site's address.

<br clear="right">

## Configure

1. `cp config.example.yaml config.yaml`. Add your boards and companies, targets and thresholds.
2. `cp profiles/example_profile.yaml data/profile.yaml`. Fill in **only true facts**. Leave unknown fields
   `null`: the agent asks you once and then remembers the answer.
3. Put your resume at `data/resume.pdf`.
4. API key: `./run.sh set-api-key` stores it in the macOS Keychain, where the background service finds it
   (launchd never reads `~/.zshrc`). An exported `ANTHROPIC_API_KEY` still works and wins. Or set
   `llm.provider: none` to run fully deterministically. Claude Code is not needed for anything.
5. Optional, for portals that need an account:
   `./run.sh login https://portal.example.com` opens a browser where you sign in yourself, and the
   session is saved locally. `./run.sh set-credential portal.example.com` stores a login in your OS
   keychain.

**Model ids.** Set in `config.yaml` (`llm.model`, `llm.fast_model`) or overridden with `INTERNPILOT_MODEL` / `INTERNPILOT_FAST_MODEL`. They are never swapped silently: a retired or unknown id (HTTP 404) is logged as an error and shown under Settings → Accounts → AI, and an empty Anthropic balance ("credit balance is too low") is reported separately as a billing problem. The agent still falls back to its deterministic rules either way. The current ids are `claude-opus-5-5` and `claude-haiku-5-5`.

**API costs.** You pay Anthropic directly for your own key. Calls are routed by purpose: eligibility review on
the inexpensive model (`claude-haiku-5-5`), written answers and cover letters on the capable one
(`claude-opus-5-5`). Identical prompts are answered from a local cache. Everything else (profile fields, saved
answers, rules for work authorization, graduation, EEO, consent) costs nothing. Measured on this project's own
usage log over four days of real dry runs: **$2.34 in total**. Of that, $1.44 was 56 written answers (about
$0.026 each) and $0.37 was eligibility review. The remaining $0.52 was one-off evaluation runs. Each
call is recorded with its model and cost (Settings → Diagnostics → Analytics). `llm.daily_budget_usd` (default
$3) is a hard stop. Prices come from the table in `internpilot/config.py`; check Anthropic's pricing page for
current rates.

`config.yaml`, `.env` and everything under `data/` (profile, resume, database, receipts, browser sessions)
are git-ignored.

### What the agent knows about you

Every fact the agent may state is assembled into one knowledge base, each entry tagged with where it came
from: `resume` (education, experience, projects and skills in `data/profile.yaml`, which mirror the resume),
`profile` (contact details, work authorization, preferences), `user` (facts you stated that the resume does not
cover) or `inferred` (a plain consequence of the others, such as "not currently employed" when every position
has ended). Facts you state go in `data/candidate.yaml`:

```yaml
facts:
  - topic: education.current.gpa
    text: No GPA established yet at my current university (first semester).
    source: user (2026-12-05)
  - topic: languages.spoken
    text: Speaks English only.
    source: user (2026-12-05)
hobbies: [Tennis, Soccer]
```

Each school is its own record, so a previous school's GPA is never reported as the current one. A readable copy
of everything the agent believes is written to `data/candidate_kb.json` at startup.

`data/candidate.yaml` can also hold short notes on which experience to lead with for each kind of role
(`evidence:` with `software`, `hardware`, `ai`, `data`, `default` and `teamwork`). The writer treats them as a
hint, never as facts: every claim in a written answer must still come from the knowledge base. Projects sourced
from somewhere other than the resume (a GitHub repository, `source:` in the profile) are used only when nothing
on the resume fits, or when a question asks about something that is not on the resume.

**Replacing your resume.** Settings → Profile & resume → *Replace resume (PDF)*. The old file goes to
`data/backups`. Generated answers are cached under a fingerprint of the profile, the stated facts and the resume
file, so answers written from an older version are never reused, however the file was replaced. The résumé card
shows the file's SHA-256 (the exact file every application uploads) and checks `data/profile.yaml` against the
PDF's text: any school, major, GPA, employer, title, project, skill or number in the profile that the PDF does
not contain is listed, so you can update the profile to match. It never edits the profile itself.

Form questions are resolved in this order, and the first truthful answer wins: an answer you verified (exact,
then the same question in other words), profile rules, the GPA rules, your resume for skill questions, and
finally Claude reasoning over the facts. Claude's answer is used only if it cites facts that exist, matches an
option exactly, and contains no number that is not in your facts; salary, relatives, legal agreements,
background checks, referrals and GPA are never given to it. Anything left goes to you once: when you answer,
the same question on every other paused application is answered too, and the answer is reused later unless it
is about one employer (an arbitration agreement, why you want to work there). Saved answers are listed, edited
and removed under Profile → Verified answers. `GET /api/questionnaire` lists every open question merged across
applications, and `python -m internpilot metrics` shows how each question was resolved.

### Database

SQLite (`data/internpilot.db`) by default. For PostgreSQL, set `db_path` in `config.yaml` to a URL, or
`INTERNPILOT_DATABASE_URL=postgresql+psycopg://user@host/internpilot`. The schema is migrated automatically on
start (Alembic, `internpilot/migrations/`); a database from an older version is upgraded in place. To move existing
data to PostgreSQL:

```bash
python scripts/copy_database.py data/internpilot.db postgresql+psycopg://user@host/internpilot
```

Every job carries a lifecycle state (DISCOVERED → … → VERIFIED, see `internpilot/core/lifecycle.py`). Each
status change is validated and recorded in `state_transitions`, and the job detail API returns that history.

## Run

`./run.sh <command>` and `python -m internpilot <command>` are the same thing (run.sh sets up first).

```bash
./run.sh                       # start: discover → score → apply, continuously, with the dashboard
./run.sh start --once          # one cycle, then exit        (--no-dashboard, --dry-run, --no-llm, --open)
./run.sh discover              # discover and score only; never applies
./run.sh status                # mode, heartbeat, dry-run flag, job counts
./run.sh pause | resume        # a running agent picks it up within ~2 s
./run.sh stop                  # emergency stop: in-flight applications abort before their next step
./run.sh shutdown              # ask the agent process to exit
./run.sh apply JOB_ID [--live] # fill one application (dry run unless --live, which authorizes that one job)
./run.sh assist [JOB_ID]       # you finish a CAPTCHA/emailed code in a visible browser
```

Only one agent runs per data directory (an OS file lock, released even if the process is killed).
The first Ctrl+C or SIGTERM (`docker stop`) winds down cleanly: nothing new starts, and applications in flight stop
before their next step and go back to the queue. A second one exits at once; anything left half-done is
recovered on the next start, and a submission cut off after Submit is never retried without you.
On a laptop, `./run.sh start --keep-awake` stops the Mac from idle-sleeping while the agent runs.
The old `python main.py --autonomous` style still works.

**Resources.** On an M4 MacBook Air each browser worker costs about 120 MB and very little CPU (8 workers use
under 40% of one core). The agent never starts more workers than fit in free memory, keeping 1.5 GB in reserve.

**Logs.** The console shows readable lines (`--log-json` or `INTERNPILOT_LOG_FORMAT=json` for JSON);
`data/logs/internpilot.jsonl` always gets JSON lines, rotated at 5 MB × 3. Both pass through the same redactor as
the dashboard, and the agent's audit trail (what the dashboard log shows) is included.

### Auto Submit

New installs start in **dry run**: forms are filled and screenshotted but never submitted. Check a few dry runs
in Applications first. Then turn on **Auto Submit** (Explore's header, the side panel, or Settings). It refuses
until there has been a successful dry run in the last 14 days, a daily limit (1–50) and an API budget are set, and
the agent was not started with `--dry-run`. It writes `auto_submit: true, dry_run: false` to `config.yaml`.

With Auto Submit on, **Apply / Apply selected / Apply all authorize that batch**: the job IDs are recorded with
the batch, and only those jobs are ever submitted. Jobs the agent queues itself (`auto_queue`) are filled but
never submitted. Before each Submit the agent checks that:

- the page shows this role, and the employer or the posting's own site;
- the configured resume (a real PDF) is the file the form received;
- name, email, phone and school match your profile;
- every required field is filled;
- written answers came only from your profile, your saved answers, rules or grounded writing, with no placeholders
  and nothing the model may never answer (salary, legal statements and the like);
- the job is still authorized and not already submitted.

It pauses that one application (the rest of the batch carries on) for a CAPTCHA or other human check, a sign-in,
an attestation or fact it has no truthful answer for, an employer assessment, a platform where you submit
yourself (Workday and other account portals, LinkedIn, Runway), or a failed check. Answering in Needs
Attention resumes it, through the final Submit. After Submit it looks for a confirmation message, a reference
number or a confirmation page, and saves the receipt. If nothing confirms it, the job becomes **Submission
Uncertain** and is never resubmitted automatically; you say whether it went through. Turning Auto Submit off
returns to dry run and withdraws every authorization not used yet.

## Safety model

- **No fabrication.** Fields are filled from the profile, from KB answers you verified, or from Claude
  writing *only* from a retrieved `<candidate>` block. Generated text is rejected if it contains URLs,
  emails or phone numbers that aren't yours, placeholders, or a refusal. If the facts aren't there,
  the question goes to you.
- **GPA is never invented.** A current-GPA question takes a "not applicable" option, is left blank if
  optional, or gets a short explanation in a text field; a required numeric GPA with no truthful option comes to
  you, along with a one-time choice of whether your previous school's GPA may be used.
- **Sensitive questions are never guessed.** Demographics, disability and veteran status come straight
  from your profile; if a value is missing, the agent picks the decline option. Attestations,
  assessments, CAPTCHAs and logins pause the application for you.
- **Submits only what you authorized.** A live Submit needs Auto Submit on *and* an Apply click that named that
  job; the pre-submit checks run right before the click, and every Submit is written ahead to an intent log so
  a crash mid-submit can never cause a second submission.
- **Prompt-injection defense.** Job text is sanitized, suspicious instructions are redacted and flagged,
  and third-party text is always wrapped as untrusted data. The LLM never chooses actions: every
  navigation and submit decision is deterministic code.
- **Email is read, never acted on.** Gmail and Outlook access is read-only (`gmail.readonly`, `Mail.Read`); email text is untrusted data,
  verification codes are shown to you and never typed, and only an exact employer confirmation changes a status.
- **Bounded.** There's a daily application cap, a daily LLM budget, retry limits, and an emergency stop.
- **Your data stays local.** Secrets come from environment variables or the OS keychain. Nothing personal
  is committed.
- **Terms of service.** Discovery uses employers' official public job-board APIs and an MIT-licensed community
  list, with polite concurrency and backoff. Workday career sites answer automated clients with a bot-protection
  page, so they are never queried (their postings arrive through the community list). The Runway reader stays
  off and isn't needed: Runway's terms forbid automated access. LinkedIn is never automated either: Outreach only drafts, and you send each message from your own
  browser. The agent never bypasses CAPTCHAs or bot detection: it fills the form, then parks it for you to
  complete the check (Verify), and stops pressing Submit unattended on a site that answered with a CAPTCHA in
  the last 24 hours.

## Tests

```bash
pytest -q                                     # backend, simulated portals, live stream, browser end-to-end
(cd web && npm run typecheck && npm test)     # dashboard unit and component tests
(cd extension && npm test)                    # extension: typecheck, build, badge/notification logic
INTERNPILOT_TEST_PG=postgresql+psycopg://user@host/postgres pytest -q   # the same suite on PostgreSQL
```

The backend suite (324 tests), 33 dashboard unit and component tests and 9 extension tests cover matching and eligibility, form filling, duplicates, verification, recovery,
persistence and migrations, the lifecycle state machine, policy limits, concurrency, and the dashboard: API
security, extension token rules, the native messaging host, live stream, emergency stop during a run, a browser test that drives a dry run end to end through Explore, Apply selected, Needs Attention, Applications and Settings, and Auto Submit end to end (`tests/test_auto_submit.py` plus a browser test): Apply → Submitted with stored evidence, a paused application resumed through its final Submit, an unconfirmed submit left Submission Uncertain and never resubmitted, and unauthorized jobs never submitted.
Resilience tests kill or stop a real agent process mid-run and restart it, take the portal down or make it hang
mid-application, expire a portal session, and drop PostgreSQL connections under a running agent; they check that
nothing is submitted twice and nothing is left stuck. `scripts/soak.py` runs the whole system for an extended
period with simulated dashboard tabs and reports memory, handle and thread growth.
End-to-end Playwright tests run against simulated portals:

- Greenhouse-style, Lever-style, and a three-step wizard
- CAPTCHA, login wall, flaky 503, and expired posting
- Structures that broke on real boards during the audit: Lever question labels and overlaid radios, and a
  Cloudflare-style security check (pauses for a person, resumes once it clears)
- A "modern" portal reproducing quirks found on live Greenhouse and Ashby forms: late-loading
  dropdowns, hidden file inputs, Yes/No button toggles, required-by-CSS labels, conditional fields,
  and cookie banners

CI runs everything on SQLite and on PostgreSQL 17, plus Ruff, Mypy, `pip-audit`, `npm audit`, and a Docker build
that runs the demo inside the container. Locally: `pip install -r requirements-dev.txt && ruff check . && mypy`.

## Docker

```bash
docker compose up                       # SQLite in ./data
docker compose --profile postgres up    # with a PostgreSQL container (set INTERNPILOT_DATABASE_URL to
                                        #  postgresql+psycopg://internpilot:internpilot@postgres/internpilot)
```

The image builds the dashboard in a Node stage, runs as a non-root user and has a health check. Its default
command is the invitation-only multi-user beta gateway (`python -m internpilot gateway`, see `docs/BETA.md`);
the local `docker-compose.yml` runs the single-user `python -m internpilot start` instead. `./data` and `config.yaml` are mounted from the host, never copied into the image.
Inside the container the dashboard listens on all interfaces; Compose publishes it on the host's loopback only.

## Performance and project history

`docs/FINAL_REPORT.md` compares the original and final versions on speed, throughput, memory, token use and API
cost, test coverage and reliability, with measured numbers only. `DEVELOPMENT_PROGRESS.md` records each phase, the
decisions (ADR log) and the raw measurements; the benchmark JSON is in `docs/benchmarks/`.

## License

MIT
