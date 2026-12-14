import type { CSSProperties } from "react";
import "./flaps.css";

export function SplitFlap({ text, size = 0 }: { text: string; size?: number }) {
  return (
    <span className="tiles" title={text}>
      <span className="sr-only">{text}</span>
      {Array.from(text.padEnd(size), (letter, i) => (
        <span className="tile" key={i} aria-hidden="true"
          data-roll={/[0-9]/.test(letter) ? (Number(letter) + 7) % 10 : String.fromCharCode(65 + (i * 7 + 4) % 26)}
          style={{ "--letter": i } as CSSProperties}>
          {letter}
        </span>
      ))}
    </span>
  );
}
