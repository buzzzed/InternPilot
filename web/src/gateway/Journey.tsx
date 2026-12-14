import { useEffect, useRef, useState } from "react";
import departures from "./art/trip-departures.webp";
import gate from "./art/trip-gate.webp";
import takeoff from "./art/trip-takeoff.webp";
import cruise from "./art/trip-cruise.webp";
import descent from "./art/trip-descent.webp";
import landing from "./art/trip-landing.webp";

const trip = [
  [departures, "Departures", "Overhead signs point the way to the departure gates"],
  [gate, "Boarding", "A blue airliner waits behind the terminal windows"],
  [takeoff, "Takeoff", "An aircraft lifts off above the runway"],
  [cruise, "In flight", "A wing above the clouds at cruising altitude"],
  [descent, "Approach", "Evening sun lights the city and river below"],
  [landing, "Touchdown", "An airliner meets the runway at dusk"],
] as const;

type Props = { log: string[][]; stage: number; advance: (i: number) => void };

export function Journey({ log, stage, advance }: Props) {
  const section = useRef<HTMLDivElement>(null);
  const touch = useRef<[number, number] | null>(null);
  const [inView, setInView] = useState(false);
  const [paused, pause] = useState(() => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? true);
  const playing = inView && !paused;
  useEffect(() => {
    if (!window.IntersectionObserver) return;
    const observer = new IntersectionObserver(([entry]) => setInView(!!entry?.isIntersecting), { threshold: .45 });
    observer.observe(section.current!);
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const stop = () => pause(true);
    motion.addEventListener("change", stop);
    return () => { observer.disconnect(); motion.removeEventListener("change", stop); };
  }, []);
  useEffect(() => {
    if (!playing) return;
    const timer = window.setTimeout(() => {
      if (stage === trip.length - 1) pause(true);
      else advance(stage + 1);
    }, 7500);
    return () => window.clearTimeout(timer);
  }, [stage, playing, advance]);

  function select(i: number) {
    pause(true);
    advance(Math.max(0, Math.min(trip.length - 1, i)));
  }

  return <div ref={section} className="journey" data-playing={playing}>
    <div className="flight-story" onTouchStart={e => {
      const t = e.touches[0]!;
      touch.current = [t.clientX, t.clientY];
    }} onTouchEnd={e => {
      if (!touch.current) return;
      const [x, y] = touch.current;
      touch.current = null;
      const t = e.changedTouches[0]!;
      const dx = t.clientX - x;
      if (Math.abs(dx) > Math.max(48, Math.abs(t.clientY - y))) select(stage - Math.sign(dx));
    }}>
      <div className="airframe">
        {trip.map(([src, name, alt], i) => <img key={name} src={src} className="flight-photo"
          width="1600" height="1080" loading="lazy" alt={alt} aria-label={alt} aria-hidden={i !== stage} />)}
      </div>
      <div className="flight-copy" aria-live={playing ? "off" : "polite"}>
        {log.map(([label, heading, detail], i) => (
          <div key={label} hidden={stage !== i} id={`entry-${i}`}>
            <h3>{heading}</h3>
            <p>{detail}</p>
          </div>
        ))}
      </div>
      <button className="trip-play" onClick={() => {
        if (paused && stage === trip.length - 1) advance(0);
        pause(!paused);
      }} aria-label={paused ? "Play journey" : "Pause journey"}>
        <svg viewBox="0 0 20 20" width="18" height="18" fill="currentColor" aria-hidden="true">
          <path d={paused ? "M5 3L17 10 5 17Z" : "M4 3h4v14H4zM12 3h4v14h-4z"} />
        </svg>
      </button>
    </div>
    <div className="flight-stops" role="group" aria-label="Follow the example application">
      {log.map(([label, heading], i) => (
        <button key={label} aria-label={label + " · " + trip[i]![1] + (i === 3 ? " · " + heading : "")}
          aria-expanded={stage === i} aria-controls={`entry-${i}`} data-past={stage > i} onClick={() => select(i)}>
          <span>{trip[i]![1]}</span>{label}
        </button>
      ))}
    </div>
  </div>;
}
