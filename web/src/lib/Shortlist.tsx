import { createContext, useContext, useState, type ReactNode } from "react";
import type { JobRow } from "../api/types";
export type Saved = Pick<JobRow, "id" | "company" | "title">;
const Shortlist = createContext<{ saved: Saved[]; toggleSaved: (job: Saved) => void }>({
  saved: [],
  toggleSaved: () => {},
});
export const useShortlist = () => useContext(Shortlist);
// Mounted within one authenticated workspace. Never write selections to shared browser storage.
export function ShortlistProvider({ children }: { children: ReactNode }) {
  const [saved, set] = useState<Saved[]>([]);
  function toggleSaved({ id, title, company }: Saved) {
    set((list) =>
      list.some((j) => j.id === id) ? list.filter((j) => j.id !== id) : [...list, { id, title, company }],
    );
  }
  return <Shortlist.Provider value={{ saved, toggleSaved }}>{children}</Shortlist.Provider>;
}
