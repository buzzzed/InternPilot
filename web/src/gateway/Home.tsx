import { Takeoff } from "../components/ui";
import { SuccessCheck } from "../components/kit";
import { SplitFlap } from "../components/SplitFlap";
import { type CSSProperties, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { World } from "./World";
import { Airliner } from "./Airliner";
import { Arrow, LinkButton, PublicFooter, PublicHeader } from "./PublicChrome";
import { FlightDemo } from "./FlightDemo";
import "./departures.css";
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
  [
    "Electrical",
    "Power Electronics",
    "Kite Grid",
    "Austin, TX",
    "circuit design",
    "KiCad",
    "solar inverter",
    "94",
  ],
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
const questions = [
  [
    "Does it cover my field?",
    "InternPilot matches engineering roles across 19 fields. Your projects, skills, degree and preferences shape the results. Try one of the six sample profiles above. Coverage varies by employer, and some career sites are out of reach.",
  ],
  [
    "Will it submit an application for me?",
    "The beta starts in practice mode. Nothing is submitted without authorization. You can opt in to live submission only if the beta administrator enables it. Sign-ins, verification codes and human checks stay with you.",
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


const statuses = ["Discovered", "Matched", "Preparing", "Needs review", "Sent", "Confirmed"];
const next = [
  "See why it fits",
  "Preview form",
  "Review draft",
  "Simulate submission",
  "See confirmation",
  "Back to discovery",
];

const companies = [
  ["Intel", "#0068b5", "72%"],
  ["Adobe", "#eb1000", "51%"],
  ["Microsoft", "#f2f2f2", "47%"],
  ["Apple", "#161616", "52%"],
  ["NVIDIA", "#76b900", "67%"],
  ["Google", "#ffffff", "54%"],
  ["Tesla", "#e31937", "54%"],
  ["SpaceX", "#101c31", "75%"],
  ["Salesforce", "#d3f1ff", "78%"],
  ["Amazon", "#232f3e", "55%"],
] as const;

const showcase = [
  ["Boeing", "#193e96", "58%"],
  ["AMD", "#101010", "46%"],
  ["Cisco", "#007eaf", "67%"],
  ["IBM", "#0f62fe", "63%"],
  ["Atlassian", "#0052cc", "46%"],
  ["Cloudflare", "#ffab46", "62%"],
  ["Discord", "#5865f2", "49%"],
  ["Ford", "#003478", "66%"],
  ["Honda", "#c50018", "49%"],
  ["Uber", "#111111", "54%"],
] as const;

const marks = [
  "M12 0v24M0 12h24M3 3l18 18M3 21L21 3",
  "M1 5q6-5 11 0t11 0M1 12q6-5 11 0t11 0M1 19q6-5 11 0t11 0",
  "M4 2v20M12 2 8 12h9l-5 10M21 2v20",
  "M1 6l11-5 11 5-11 5zM1 12l11 5 11-5M1 18l11 5 11-5",
  "M1 12h6l3-9 4 18 3-9h6",
  "M4 5h16v14H4zM8 1v22M16 1v22",
];
function Seal({ index }: { index: number }) {
  return (
    <svg
      aria-hidden
      className="seal"
      viewBox="0 0 24 24"
      width="25"
      height="25"
      stroke="currentColor"
      strokeWidth="2.4"
      fill="none"
    >
      <path d={marks[index]} />
    </svg>
  );
}

export default function Home({ signedIn = false }: { signedIn?: boolean }) {
  const [paused, pause] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const arc = root.current?.querySelector<HTMLElement>(".arc");
    if (!arc || !window.IntersectionObserver) return;
    const observer = new IntersectionObserver(([entry]) => {
      arc.dataset.away = String(!entry?.isIntersecting);
    });
    observer.observe(arc);
    return () => observer.disconnect();
  }, []);
  const [field, choose] = useState(0);
  const [steps, setSteps] = useState([0, 0, 2, 3, 1, 1]);
  const [stage, advance] = useState(0);
  const [discipline, title, employer, location, subject, tool, project, score] = examples[field]!;
  const current = steps[field]!;
  const flip = useRef<((n: Element) => void) | null>(null);
  const active = useRef<number | null>(null);
  const nodes = useRef<(HTMLSpanElement | null)[]>([]);
  useEffect(() => {
    const node = root.current!;
    if (!window.matchMedia) return;
    let generation = 0,
      closed = false,
      dispose: (() => void) | undefined;
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    function setup() {
      const request = ++generation;
      dispose?.();
      dispose = undefined;
      flip.current = null;
      if (preference.matches) return;
      void import("./departureMotion")
        .then(({ mount }) => {
          if (request !== generation || closed || preference.matches || !node.isConnected) return;
          dispose = mount(node, flip);
        })
        .catch(() => {
          /* All steps and anchor links also work without the motion chunk. */
        });
    }
    setup();
    preference.addEventListener("change", setup);
    return () => {
      closed = true;
      dispose?.();
      preference.removeEventListener("change", setup);
    };
  }, []);
  useEffect(() => {
    if (active.current === null) return;
    const node = nodes.current[active.current];
    active.current = null;
    if (node) flip.current?.(node);
  }, [steps]);
  function select(i: number) {
    choose(i);
    advance(steps[i]!);
  }
  function inspect(i: number) {
    select(i);
    const info = root.current?.querySelector<HTMLElement>(".console");
    if (info && info.getBoundingClientRect().bottom > innerHeight) info.scrollIntoView({ block: "nearest" });
  }
  function change(i: number, step: number) {
    if (step !== steps[i]) active.current = i;
    choose(i);
    advance(step);
    setSteps((prev) => prev.map((value, k) => (k === i ? step : value)));
  }
  const copy = [
    [
      "New on the careers page",
      "InternPilot found this opening on " + employer + "’s careers page and checked it against your preferred term. Duplicate listings appear once.",
      location,
    ],
    [
      "Why this role fits",
      "Your " +
        project +
        " shows experience with " +
        subject +
        ". The role also calls for " +
        tool +
        ", listed on your résumé.",
      score + " / 100 · Sample match",
    ],
    [
      "Ready to fill",
      "InternPilot reuses verified details on supported forms. Review your résumé and correct saved answers before they’re used.",
      field === 3 ? "B.S. in Computer Science" : "B.S. in " + discipline + " Engineering",
    ],
    [
      "One question for you",
      "“Can you start on May 17?” Your graduation date doesn’t tell us when finals end. InternPilot waits for your answer.",
      "Nothing sent",
    ],
    [
      "Sent, awaiting confirmation",
      "In this example the student answers, approves the draft and authorizes submission. A click alone doesn’t prove the employer received it.",
      "No receipt yet",
    ],
    [
      "Receipt from the portal",
      "The fictional employer confirms receipt. Keep the reference and track any replies in your application history.",
      "Example only · No application sent",
    ],
  ];
  const log = [
    ["Discover", `${employer} is hiring.`, `A new ${title} internship in ${location} just appeared on the company’s careers page. It’s in Explore.`],
    ["Match", "You’ve done this before.", `They want ${subject}. Your ${project} and experience with ${tool} put this role near the top of your list.`],
    ["Fill", "Skip the repeat questions.", `Pick the role and InternPilot fills in the details you’ve verified, including your degree in ${field === 3 ? "computer science" : discipline.toLowerCase() + " engineering"}.`],
    ["Answer", "“Can you start May 17?”", "Your résumé doesn’t say when finals end. The form pauses so you can check your calendar and enter May 24."],
    ["Review", "You decide when to send.", "Read the answers, check the résumé and authorize submission. While the portal processes it, the role stays locked against a second submission."],
    ["Track", "They got it.", `${employer}’s portal confirms it received your application. Open the receipt in Applications or find ${location} on your map.`],
  ];
  const cta = (
    <LinkButton to={signedIn ? "/" : "/waitlist"} size="lg">
      {signedIn ? "Go to app" : "Request access"} <Arrow />
    </LinkButton>
  );
  return (
    <div ref={root} className="dep">
      <a className="sr-only focus:not-sr-only" href="#main">
        Skip to content
      </a>
      <PublicHeader anchors signedIn={signedIn} />
      <main id="main">
        <div className="night-flight">
        <div className="voyage">
          <div className="sky" aria-hidden="true">
            <div className="planet">
              <div className="sphere">
                <img src="/assets/brand/earth.webp" width="1280" height="1280" alt="" fetchPriority="high" />
                <World />
              </div>
              <FlightDemo paused={paused} />
            </div>
            <div className="twilight" />
          </div>
          <section className="poster">
            <div className="arc" data-paused={paused} aria-label="Company logos" role="group">
              {companies.map(([name, backgroundColor, width], i) => (
                <div className="company-slot" key={name} style={{ "--slot": i - 4.5 } as CSSProperties}>
                  <figure style={{ backgroundColor }}>
                    <img src={`/assets/companies/${name.toLowerCase()}.svg`} alt={name} style={{ width }} />
                  </figure>
                </div>
              ))}
            </div>
            <div className="intro">
              <h1>
                Find your next
                <br /> internship
              </h1>
              <p>Match your skills to open roles. Review each application before it goes out.</p>
              <div className="hero-controls">
                {cta}
                <button
                  className="orbit-toggle"
                  onClick={() => pause(!paused)}
                  aria-label={paused ? "Play company rotation" : "Pause company rotation"}
                >
                  <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                    <path d={paused ? "M4 2L14 8 4 14Z" : "M3 2h3v12H3zm7 0h3v12h-3z"} />
                  </svg>
                </button>
              </div>
              <a className="descend" href="#destinations" aria-label="See the application map overview">
                ↓
              </a>
            </div>
          </section>
          <section className="measure scene destinations" id="destinations">
            <div>
              <h2>Your applications, mapped.</h2>
              <p><span className="drag-hint">Drag the globe to explore. </span>On your personal map, each city pin opens the internships you’ve applied for there.</p>
              <button className="flight-control" aria-description="Use arrow keys to rotate the globe and Home to recenter." onClick={() => pause(!paused)}>
                {paused ? "Play demo" : "Pause demo"}
              </button>
              {signedIn ? <Link to="/">Open your map →</Link> : <a href="#journey">Follow an application ↓</a>}
            </div>
          </section>
          <section className="measure scene closeup" id="journey">
            <div className="terminal" aria-hidden="true">
              <strong>Companies</strong>
              {examples.map(([, , company], i) => (
                <div key={company} className={field === i ? "current" : ""}>
                  <SplitFlap text={company} size={15} />
                  <SplitFlap text={statuses[steps[i]!]!} size={12} />
                </div>
              ))}
            </div>
            <div>
              <h2>Track each application</h2>
              <p>
                Pick a sample profile below. See why a role fits, review the form and follow it through to a receipt.
              </p>
              <a href="#opportunities">Try the opportunity board ↓</a>
            </div>
          </section>
        </div>
        <section id="opportunities" aria-label="Inside InternPilot" className="measure">
          <div className="board">
            <header>
              <h2><svg aria-hidden="true" width="26" height="26" viewBox="0 0 24 24" fill="currentColor">
                <path d="M2 20h20v2H2zm1-8 2-1 3 2 4-2-6-7 2-1 9 6 3-1q4-1 2 2L7 17z" />
              </svg>Opportunity board</h2>
              <span>Fictional demo</span>
            </header>
            <div className="board-line legend" aria-hidden>
              <span>Company</span>
              <span>Internship</span>
              <span>Location</span>
              <span>Status</span>
            </div>
            {examples.map(([, position, name, city], i) => (
              <button key={name} className="board-line" aria-pressed={field === i} onClick={() => inspect(i)}>
                <span>
                  <Seal index={i} />
                  {name}
                </span>
                <span>{position} Intern</span>
                <span><SplitFlap text={city} size={12} /></span>
                <span
                  className="flap"
                  ref={(node) => {
                    nodes.current[i] = node;
                  }}
                >
                  <SplitFlap text={statuses[steps[i]!]!} size={12} />
                </span>
              </button>
            ))}
          </div>
          <div className="console">
            <div>
              <label htmlFor="field">Sample profile</label>
              <select id="field" value={field} onChange={(e) => select(Number(e.target.value))}>
                {examples.map(([name], i) => (
                  <option key={name} value={i}>
                    {name}
                  </option>
                ))}
              </select>
            </div>
            <div className="readout" aria-live="polite">
              <span className="readout-status">
                {employer} · {statuses[current]}
              </span>
              <h3>{copy[current]![0]}</h3>
              <p>{copy[current]![1]}</p>
              <strong>{copy[current]![2]}</strong>
            </div>
            <div className="actions">
              <button onClick={() => change(field, (current + 1) % 6)}>
                {next[current]} {current === 4 ? <Takeoff /> : current === 5 ? <SuccessCheck /> : <Arrow />}
              </button>
              {current === 3 && <button onClick={() => change(field, 0)}>Back to discovery</button>}
            </div>
          </div>
        </section>
        <div className="paper-wave" aria-hidden>
          <div className="flight-window">
          <div className="flight-track">
          <svg viewBox="0 0 1600 700" fill="none">
            <path className="itinerary-line" d="M0 380 C260 400 300 100 535 242 S840 590 1060 405 S1380 150 1600 330"
              stroke="#a8bace" strokeWidth="2" strokeDasharray="3 10" />
            <path className="guide-plane" fill="#ffdb79" d="M30 0Q28-4 19-4H7L-8-27H-14L-7-4H-20L-26-12H-30L-27 0L-30 12H-26L-20 4H-7L-14 27H-8L7 4H19Q28 4 30 0Z"/>
          </svg>
          {showcase.map(([name, backgroundColor, width]) => (
            <i key={name} style={{ backgroundColor }}>
              <img src={`/assets/companies/${name.toLowerCase()}.svg`} alt="" style={{ width }} />
            </i>
          ))}
        </div>
          </div>
        </div>
        <section id="how" className="process" aria-label="How it works">
          <div className="measure logbook">
            <header>
              <h2>How it works</h2>
              <a href="#opportunities" aria-label={"Sample match · " + title + " Intern"} onClick={() => change(field, 1)}>
                Example · {title} Intern <Arrow />
              </a>
            </header>
            <div className="flight-story">
              <div className="airframe">
                <div className="wind-tunnel" aria-hidden="true">
                  {Array.from({ length: 54 }, (_, i) => {
                    const phase = i / 53 * Math.PI * 2;
                    const turn = phase + stage * .83;
                    return <i key={i} style={{
                      transform: `translateY(${Math.cos(turn) * 28}%) rotateZ(${Math.sin(turn) * 26}deg) rotateY(${Math.cos(turn) * 49}deg)`,
                      background: `linear-gradient(155deg, hsl(${192 + 14*Math.cos(phase)} 65% ${70+20*Math.sin(turn)}%), #284458 48%, #101a21 69%, #99bace)`,
                    }} />;
                  })}
                </div>
                <Airliner stage={stage} />
              </div>
              <div className="flight-copy" aria-live="polite">
                {log.map(([label, heading, detail], i) => (
                  <div key={label} hidden={stage !== i} id={`entry-${i}`}>
                    <h3>{heading}</h3>
                    <p>{detail}</p>
                  </div>
                ))}
              </div>
            </div>
            <div className="flight-stops" role="group" aria-label="Follow the example application">
              {log.map(([label], i) => (
                <button key={label} aria-label={i === 3 ? label + " · " + log[i]![1] : label} aria-expanded={stage === i} aria-controls={`entry-${i}`} onClick={() => advance(i)}>
                  {label}
                </button>
              ))}
            </div>
          </div>
        </section>
        <div className="daybreak" aria-hidden="true" />
        </div>
        <section className="measure follow" id="features">
          <h2>Employer replies</h2>
          <div>
            <p>
              Track applications and see what needs a reply. Connect Gmail in read-only mode to bring updates
              into the same view.
            </p>
            <blockquote>“We’d love to hear about your {project}. Are you free next Thursday?”</blockquote>
            <span>Example reply from {employer}</span>
          </div>
        </section>
        <section className="measure answers" id="trust">
          <div>
            <h2>Questions</h2>
            <Link to="/privacy">Read the privacy guide ↗</Link>
            <br />
            <a href="/assets/campuses/credits.html">Image credits ↗</a>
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
        <section className="closing">
          <div className="measure">
            <h2>{signedIn ? "Open your workspace" : "Invitation-only beta"}</h2>
            {cta}
            {!signedIn && <Link to="/join">Use an invitation</Link>}
          </div>
        </section>
      </main>
      <PublicFooter signedIn={signedIn} />
    </div>
  );
}
