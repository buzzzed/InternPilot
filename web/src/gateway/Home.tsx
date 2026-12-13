import { useState, useRef, useEffect } from "react";
import { Link } from "react-router-dom";
import { Mark } from "../components/Logo";
import { Arrow, LinkButton, PublicFooter, PublicHeader } from "./PublicChrome";
import { Aircraft } from "./Aircraft";
import "./flight.css";
import dawn from "./art/dawn.webp";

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

type Tour = { field: number; choose: (id: number) => void; step: number; go: (stage: number) => void };

// Use actual pinned travel even when the viewport is taller than the scene.
function travel(root: HTMLElement) {
  return getComputedStyle(root).getPropertyValue("--pinned").trim() === "1"
    ? Math.max(0, root.offsetHeight - root.querySelector<HTMLElement>(".tour-frame")!.offsetHeight)
    : 0;
}

function seek(root: HTMLElement, stage: number) {
  const run = travel(root);
  if (!run) return false;
  window.scrollTo({
    top: window.scrollY + root.getBoundingClientRect().top + (run * (stage + 0.25)) / stages.length,
    behavior: "instant",
  });
  return true;
}

function Walkthrough({ field, choose, step, go }: Tour) {
  const track = useRef<HTMLElement>(null);
  const [, title, employer, location, subject, tool, project, score] = examples[field]!;
  // On roomy screens the four steps share one sticky scene. Every step also has a direct button.
  useEffect(() => {
    const root = track.current!;
    let last = -1;
    const advance = () => {
      const run = travel(root);
      if (!run) return;
      const y = -root.getBoundingClientRect().top;
      if (y < -4 || y > run + 4) {
        last = -1;
        return;
      }
      const next = Math.max(0, Math.min(3, Math.floor((4 * y) / run)));
      if (last !== next) {
        last = next;
        go(next);
      }
    };
    window.addEventListener("scroll", advance, { passive: true });
    return () => window.removeEventListener("scroll", advance);
  }, [go]);
  function jump(next: number) {
    go(next);
    seek(track.current!, next);
  }
  const content = [
    [
      "New on the careers page",
      "InternPilot checks supported employer sites for openings in your term. It groups duplicate listings into a single role.",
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
    <section id="how" ref={track} tabIndex={-1} className="scroll-tour" aria-labelledby="demo-heading">
      <div className="tour-frame">
        <div className="demo-scene ip-width">
          <div className="contours" aria-hidden>
            <svg viewBox="0 0 580 124" fill="none">
              {Array.from({ length: 16 }, (_, i) => (
                <path
                  key={i}
                  d={`M0 ${90 + i * 2} C100 ${-24 + i * 12} 122 ${143 - i * 5} 260 ${75 + i * 3} S408 ${-16 + i * 5} 580 ${80 + i * 2}`}
                  stroke="currentColor"
                  opacity={1 - i * 0.055}
                />
              ))}
              <g
                style={{
                  transform: "translate(" + [82, 225, 348, 498][step] + "px," + [47, 88, 29, 36][step] + "px)",
                }}
              >
                <circle r="12" fill="#ffc38a" opacity=".16" />
                <circle r="4" fill="#ffb67e" />
              </g>
            </svg>
            <div key={step}>
              {["Find an opening.", "Check the fit.", "Reuse your answers.", "Your call."][step]}
            </div>
          </div>
          <div className="walk">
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
                    <button key={name} aria-pressed={step === i} onClick={() => jump(i)}>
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
                    className="shrink-0 rounded-md bg-[#ffcea1]"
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
                <button className="walk-next" onClick={() => jump((step + 1) % 4)}>
                  {["See why it fits", "Preview form", "Review draft", "Back to discovery"][step]} <Arrow />
                </button>
              </div>
            </div>
            <div className="stage-distance" aria-hidden>
              <i style={{ transform: "scaleX(" + (step + 1) / 4 + ")" }} />
            </div>
          </div>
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
  const [field, choose] = useState(0);
  const [step, go] = useState(0);
  const [, title, employer, , , , project, score] = examples[field]!;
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
        <Aircraft />
        <section className="sky">
          <img className="dawn" alt="" src={dawn} fetchPriority="high" />
          <svg className="route" viewBox="0 0 1000 240" preserveAspectRatio="none" aria-hidden>
            <path
              d="M-40 150 C235 66 420 286 695 120 Q785 64 848 16"
              strokeDasharray="4 7"
              stroke="currentColor"
              fill="none"
              vectorEffect="non-scaling-stroke"
            />
          </svg>
          <div className="sky-copy ip-width">
            <div className="designation">
              <i aria-hidden />
              Invitation-only beta
            </div>
            <h1>
              <span>Internships that fit</span> <span>what you’ve built.</span>
            </h1>
            <p>
              InternPilot finds engineering internships that match your projects and prepares applications for you
              to review.
            </p>
            <div className="hero-actions">
              {action}
              <a href="#how" onClick={() => go(0)}>
                Try the demo <Arrow className="rotate-90" />
              </a>
            </div>
          </div>
          <a
            className="sample-lockup"
            href="#how"
            onClick={(event) => {
              const node = document.getElementById("how")!;
              if (seek(node, 1)) {
                event.preventDefault();
                node.focus({ preventScroll: true });
              }
              go(1);
            }}
          >
            <span>
              Sample match <span aria-hidden>/</span> {score} of 100
            </span>
            <strong>
              {title} Intern <Arrow className="-rotate-45" />
            </strong>
            <span>{employer} · Summer 2027</span>
          </a>
        </section>
        <Walkthrough field={field} choose={choose} step={step} go={go} />
        <section id="features" className="after ip-width">
          <h2>
            When they write back,
            <br />
            pick up where you left off.
          </h2>
          <p>
            Track applications and see what needs a reply. Connect Gmail in read-only mode to bring updates into the
            same view.
          </p>
          <div className="thread">
            <div className="thread-head">
              <span>
                {employer} / {title} Intern
              </span>
              <span>Fictional example</span>
            </div>
            <ol>
              <li>
                <time dateTime="03-03">Mar 03</time>
                <div>
                  <strong>Application confirmed</strong>
                  <p>Summer 2027 · Résumé attached</p>
                </div>
              </li>
              <li>
                <time dateTime="03-07">Mar 07</time>
                <div>
                  <strong>Interview request</strong>
                  <p>“We’d love to hear more about your {project}. Are you free next Thursday?”</p>
                </div>
              </li>
              <li>
                <span className="draft">Draft</span>
                <div>
                  <strong>Your follow-up</strong>
                  <p>Turn your project notes into a message for the recruiter. You edit it and send it yourself.</p>
                </div>
              </li>
            </ol>
          </div>
        </section>
        <section id="trust" className="story ip-width">
          <div>
            <h2>Before you join</h2>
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
          <h2>{signedIn ? "Your workspace is ready." : "Join the private beta."}</h2>
          {!signedIn && <p>InternPilot is invitation-only. Request a place with your email.</p>}
          {action}
          {!signedIn && <Link to="/join">Already have an invitation?</Link>}
        </section>
      </main>
      <PublicFooter signedIn={signedIn} />
    </div>
  );
}
