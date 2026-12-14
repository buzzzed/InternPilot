import climb from "./art/jet-climb.webp";
import engine from "./art/jet-engine.webp";
import wing from "./art/jet-wing.webp";
import nose from "./art/jet-nose.webp";
import tail from "./art/jet-tail.webp";
import cruise from "./art/jet-cruise.webp";

const views = [
  [climb, "Airliner banking into a climb"],
  [engine, "Turbofan and intake beneath the wing"],
  [wing, "Swept wing and upturned wingtip"],
  [nose, "Cockpit windows and nose"],
  [tail, "Blue tail and horizontal stabilizer"],
  [cruise, "Airliner viewed from the front quarter"],
] as const;

export function Airliner({ stage }: { stage: number }) {
  const [src, description] = views[stage]!;
  return <img key={src} className="airliner" width={1320} height={984} loading="lazy"
    src={src} alt={description} aria-label={description} draggable={false} />;
}
