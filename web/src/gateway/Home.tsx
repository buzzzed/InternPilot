import { useState } from "react";
import { Link } from "react-router-dom";
import { Mark } from "../components/Logo";
import { Arrow, LinkButton, PublicFooter, PublicHeader } from "./PublicChrome";
import dawn from "./art/dawn.webp";
import "./flight.css";

// Each example follows one fictional student and one opening. No API, forms or real employers.
const examples = [
  [
    "Mechanical",
    "Thermal Systems",
    "Helio Works",
    "Boulder, CO",
    "heat transfer",
    "SolidWorks",
    "battery cooling rig",
    "92",
  ],
  [
    "Civil",
    "Water Resources",
    "Brookline Civil",
    "Portland, OR",
    "hydrology",
    "Civil 3D",
    "stormwater model",
    "89",
  ],
  ["Electrical", "Power Electronics", "Kite Grid", "Austin, TX", "circuit design", "KiCad", "solar inverter", "94"],
  [
    "Software",
    "Platform Engineering",
    "Larch Labs",
    "Chicago, IL",
    "distributed systems",
    "Python",
    "campus bus tracker",
    "87",
  ],
  [
    "Biomedical",
    "Medical Devices",
    "Fern Devices",
    "Boston, MA",
    "biomechanics",
    "MATLAB",
    "prosthetic grip study",
    "91",
  ],
  [
    "Chemical",
    "Process Engineering",
    "Tern Materials",
    "Houston, TX",
    "mass transfer",
    "Aspen Plus",
    "distillation project",
    "90",
  ],
] as const;
const stages = ["Discover", "Match", "Prepare", "Review"];

function FlightPath() {
  return (
    <div className="flight-path" aria-hidden>
      <svg width="100%" height="100%" viewBox="0 0 1440 320" preserveAspectRatio="none">
        <defs>
          <linearGradient id="trail">
            <stop stopColor="#fff" stopOpacity="0" />
            <stop offset=".35" stopColor="#ffddae" />
            <stop offset="1" stopColor="#fff7e7" />
          </linearGradient>
        </defs>
        <path
          d="M-10 155 C320 20 433 306 828 172 S1120 147 1228 43"
          stroke="url(#trail)"
          strokeWidth="1.5"
          fill="none"
          strokeDasharray="4 6"
          vectorEffect="non-scaling-stroke"
        />
      </svg>
      {[
        [314, 141],
        [635, 209],
        [1018, 116],
      ].map(([x, y]) => (
        <i key={x} style={{ left: x! / 14.4 + "%", top: y! / 3.2 + "%" }} />
      ))}
      <span className="glider">
        <Mark size={54} />
      </span>
    </div>
  );
}

function Walkthrough() {
  const [field, choose] = useState(0);
  const [step, go] = useState(0);
  const [, title, employer, location, subject, tool, project, score] = examples[field]!;
  const content = [
    [
      "New on the careers page",
      "InternPilot checks supported employer sites for openings in your term. It groups repeat listings so you only review this one once.",
      ["Source", employer + " careers"],
      ["Term", "Summer 2027"],
      ["Location", location],
    ],
    [
      "Why this role fits",
      "Your " +
        project +
        " shows experience with " +
        subject +
        ". The listing also asks for " +
        tool +
        ", which appears on your résumé.",
      ["Fit score", score + " / 100"],
      ["Skills", tool],
      ["Still to check", "Relocation support"],
    ],
    [
      "Ready to fill",
      "InternPilot can reuse facts you’ve confirmed on supported forms. You can correct a saved answer before it gets used again.",
      ["Degree", "B.S. in " + (field === 3 ? "Computer Science" : examples[field]![0] + " Engineering")],
      ["Graduation", "May 2028"],
      ["Résumé", "Summer 2027.pdf"],
    ],
    [
      "One question for you",
      "“Can you start on May 17?” A graduation date doesn’t tell us when finals end. InternPilot pauses for you instead of guessing.",
      ["Start date", "Needs your answer"],
      ["Application", "Draft"],
      ["Submission", "Nothing sent"],
    ],
  ] as const;
  const [headline, body, ...rows] = content[step]!;
  return (
    <section id="how" className="walk ip-width" aria-labelledby="demo-heading">
      <div className="walk-top">
        <h2 id="demo-heading">
          <Mark size={20} /> Inside InternPilot
        </h2>
        <span>Interactive demo · Fictional data</span>
      </div>
      <div className="walk-grid">
        <div className="steps">
          <label htmlFor="field">Sample profile</label>
          <select id="field" value={field} onChange={(e) => choose(Number(e.target.value))}>
            {examples.map(([name], i) => (
              <option key={name} value={i}>
                {name}
              </option>
            ))}
          </select>
          <div className="step-list" role="group" aria-label="Application stages">
            {stages.map((name, i) => (
              <button key={name} aria-pressed={step === i} onClick={() => go(i)}>
                <span>0{i + 1}</span>
                {name}
              </button>
            ))}
          </div>
        </div>
        <div className="walk-main" aria-live="polite" aria-atomic="true">
          <div className="job">
            <svg
              aria-hidden
              width="42"
              height="42"
              viewBox="0 0 42 42"
              className="shrink-0 rounded-xl bg-[#f7ceb0]"
            >
              {Array.from({ length: 12 }, (_, i) => (
                <ellipse
                  key={i}
                  cx="21"
                  cy="21"
                  rx="14"
                  ry="6"
                  transform={`rotate(${15 * i} 21 21)`}
                  fill="none"
                  stroke="#43271e"
                />
              ))}
            </svg>
            <div>
              <h3>{title} Intern</h3>
              <span>
                {employer} · {location}
              </span>
            </div>
          </div>
          <div key={step} className="walk-detail">
            <div>
              <h4>{headline}</h4>
              <p>{body}</p>
            </div>
            <dl>
              {rows.map(([key, value]) => (
                <div key={key}>
                  <dt>{key}</dt>
                  <dd>
                    {value}
                    {key === "Fit score" && (
                      <span className="fit-bar" aria-hidden>
                        <span style={{ width: score + "%" }} />
                      </span>
                    )}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
          <button className="walk-next" onClick={() => go((step + 1) % 4)}>
            {["See why it fits", "Preview form", "Review draft", "Back to discovery"][step]} <Arrow />
          </button>
        </div>
      </div>
    </section>
  );
}

const questions = [
  [
    "Does it cover my field?",
    "InternPilot matches engineering roles across 19 fields. Your projects, skills, degree and preferences shape the results. Try one of the six sample profiles above. Coverage varies by employer, and some career sites are out of reach.",
  ],
  [
    "Will it submit an application for me?",
    "The beta starts in dry run. Nothing is submitted without authorization. You can opt in to live submission only if the beta administrator enables it. Sign-ins, verification codes and human checks stay with you.",
  ],
  [
    "Do I need to connect my email?",
    "No. You can search and prepare applications without it. Connecting a supported inbox is optional. Recruiter messages stay drafts until you send them yourself.",
  ],
  [
    "What happens when I request access?",
    "We review requests as space opens in the invitation-only beta. A request doesn’t create an account or guarantee an invitation. InternPilot can help with the search, but it can't promise interviews or offers.",
  ],
] as const;

export default function Home({ signedIn = false }: { signedIn?: boolean }) {
  const action = (
    <LinkButton to={signedIn ? "/" : "/waitlist"} size="lg">
      {signedIn ? "Go to app" : "Request access"} <Arrow />
    </LinkButton>
  );
  return (
    <div className="ip-flight">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:z-50">
        Skip to content
      </a>
      <PublicHeader signedIn={signedIn} anchors />
      <main id="main">
        <section className="sky">
          <img className="dawn" alt="" src={dawn} fetchPriority="high" />
          <FlightPath />
          <div className="sky-copy">
            <p className="kicker">Invitation-only beta</p>
            <h1>
              Internships that fit.
              <br />
              <em>Keep your weekends.</em>
            </h1>
            <p>
              InternPilot finds engineering internships that match your skills and prepares applications for your
              review.
            </p>
            <div className="hero-actions">
              {action}
              <a href="#how">
                Try the demo <span aria-hidden>↓</span>
              </a>
            </div>
          </div>
        </section>
        <Walkthrough />
        <section id="features" className="story ip-width">
          <div>
            <p className="kicker">After you apply</p>
            <h2>
              Where did I<br />
              <em>apply again?</em>
            </h2>
          </div>
          <div className="chapters">
            <article>
              <h3>One place to check.</h3>
              <p>
                See which applications are waiting on an answer, which went through, and where you’re still waiting
                to hear back.
              </p>
            </article>
            <article>
              <h3>Put replies in context.</h3>
              <p>
                Connect Gmail in read-only mode to link employer updates to the right application. No more searching
                for the job description when someone writes back.
              </p>
            </article>
            <article>
              <h3>Follow up in your own words.</h3>
              <p>
                Start with a recruiter draft grounded in the role and your experience. Edit it, send it yourself, or
                leave it in drafts.
              </p>
            </article>
          </div>
        </section>
        <section id="trust" className="story ip-width">
          <div>
            <p className="kicker">Before you join</p>
            <h2>Good questions.</h2>
            <p>
              Read the{" "}
              <Link to="/privacy" className="underline underline-offset-4">
                privacy guide
              </Link>{" "}
              for details on what stays in your account and what goes to AI.
            </p>
          </div>
          <div>
            {questions.map(([q, a]) => (
              <details key={q}>
                <summary>{q}</summary>
                <p>{a}</p>
              </details>
            ))}
          </div>
        </section>
        <section className="land">
          <h2>
            Make room for <em>your next project.</em>
          </h2>
          {action}
          {!signedIn && <Link to="/join">Already have an invitation?</Link>}
        </section>
      </main>
      <PublicFooter signedIn={signedIn} />
    </div>
  );
}
