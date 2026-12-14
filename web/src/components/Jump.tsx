import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

const destinations = [
  ["/", "Application map"],
  ["/explore", "Explore internships"],
  ["/companies", "Companies"],
  ["/attention", "Needs Attention"],
  ["/applications", "Applications and queue"],
  ["/outreach", "Recruiter outreach"],
  ["/profile", "My Profile and résumé"],
  ["/settings", "Settings"],
] as const;

// A shortcut only for navigation. No command can queue, submit or send.
export function Jump() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [q, search] = useState("");
  const [index, pick] = useState(0);
  const navigate = useNavigate();
  const items = destinations.filter(([, label]) => label.toLowerCase().includes(q.trim().toLowerCase()));
  function open() {
    search("");
    pick(0);
    dialog.current?.showModal();
    dialog.current?.querySelector("input")?.focus();
  }
  function go(i: number) {
    const entry = items[i];
    if (entry) {
      dialog.current?.close();
      navigate(entry[0]);
    }
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) {
        e.preventDefault();
        open();
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  return (
    <>
      <button
        type="button"
        aria-label="Jump to a page"
        aria-keyshortcuts="Meta+k Control+k"
        onClick={open}
        className="hidden min-h-8 px-2 font-mono text-xs text-ink-2 min-[1500px]:block"
      >
        ⌘ K
      </button>
      <dialog
        aria-label="Jump to a page"
        className="m-auto w-[min(440px,92vw)] bg-panel p-4 text-ink backdrop:bg-black/40"
        ref={dialog}
      >
        <input
          aria-label="Find a page"
          role="combobox"
          aria-expanded="true"
          aria-controls="jump-list"
          aria-activedescendant={items.length ? "jump-" + index : undefined}
          value={q}
          onChange={(e) => {
            search(e.target.value);
            pick(0);
          }}
          placeholder="Find a page"
          className="mb-3 w-full border-b border-line p-3"
          onKeyDown={(e) => {
            if (e.key === "Enter") go(index);
            if (items.length && ["ArrowDown", "ArrowUp"].includes(e.key)) {
              e.preventDefault();
              pick((index + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length);
            }
          }}
        />
        <div role="listbox" id="jump-list" aria-label="Pages">
          {items.map(([path, title], i) => (
            <div
              key={path}
              id={"jump-" + i}
              role="option"
              aria-selected={index === i}
              className="cursor-pointer p-3 aria-selected:bg-accent/10 hover:underline"
              onClick={() => go(i)}
            >
              {title}
            </div>
          ))}
        </div>
        {!items.length && <p>No matching pages</p>}
        <button className="mt-2 p-2" onClick={() => dialog.current?.close()}>
          Close
        </button>
      </dialog>
    </>
  );
}
