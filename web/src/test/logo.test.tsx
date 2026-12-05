import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CompanyLogo, initials, useCompanyName } from "../components/CompanyLogo";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function wrap(ui: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const index = {
  pending: 0,
  companies: {
    palantir: { key: "palantir", name: "Palantir Technologies", logo: "/api/logos/palantir.png?v=1", tile: "light" },
    Amperesand: { key: "amperesand", name: "Amperesand", logo: null, tile: null },
  },
};

function Name({ c }: { c: string }) {
  return <span>{useCompanyName(c)}</span>;
}

afterEach(() => vi.restoreAllMocks());

describe("initials", () => {
  it("reads like a monogram", () => {
    expect(initials("Palantir Technologies")).toBe("PT");
    expect(initials("anduril")).toBe("An");
    expect(initials("Method, a GlobalLogic company")).toBe("Me");
    expect(initials("xona-space")).toBe("XS");
    expect(initials("")).toBe("?");
  });
});

describe("CompanyLogo", () => {
  it("shows initials until the employer's logo has loaded, then the logo", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(index));
    const { container } = wrap(<><CompanyLogo company="palantir" /><Name c="palantir" /></>);
    const tile = screen.getByTestId("company-logo");
    expect(tile.dataset.logo).toBe("initials");
    expect(await screen.findByText("Palantir Technologies")).toBeInTheDocument();
    const img = await waitFor(() => { const i = container.querySelector("img"); if (!i) throw new Error("no img"); return i; });
    expect(img.getAttribute("src")).toBe("/api/logos/palantir.png?v=1");
    fireEvent.load(img);
    expect(tile.dataset.logo).toBe("image");
    expect(tile.textContent).toBe("PT"); // the fallback stays underneath, hidden
  });

  it("never shows a broken image: a failed load falls back to initials", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(index));
    const { container } = wrap(<CompanyLogo company="palantir" />);
    const img = await waitFor(() => { const i = container.querySelector("img"); if (!i) throw new Error("no img"); return i; });
    fireEvent.error(img);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByTestId("company-logo").dataset.logo).toBe("initials");
  });

  it("uses initials when the employer publishes no logo or the index is unavailable", async () => {
    const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(json(index));
    const { container } = wrap(<CompanyLogo company="Amperesand" />);
    await waitFor(() => expect(f).toHaveBeenCalled());
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByTestId("company-logo").textContent).toBe("Am");
    f.mockResolvedValue(json({ detail: "x" }, 500));
    const other = wrap(<CompanyLogo company="Nobody Inc" />);
    expect(other.container.querySelector("img")).toBeNull();
    expect(other.container.textContent).toBe("NI");
  });
});
