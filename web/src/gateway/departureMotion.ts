import { gsap } from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import Lenis from "lenis";
import type { RefObject } from "react";

gsap.registerPlugin(ScrollTrigger);
export function mount(
  root: HTMLElement,
  advance: (i: number) => void,
  flip: RefObject<((el: Element) => void) | null>,
) {
  const media = gsap.matchMedia();
  media.add(
    "(prefers-reduced-motion: no-preference)",
    () => {
      const wave = root.querySelector(".paper-wave")!;
      gsap.fromTo(
        wave.children,
        {
          rotationY: -65,
          rotationZ: -24,
          yPercent: 42,
        },
        {
          rotationY: 40,
          rotationZ: 18,
          yPercent: -32,
          stagger: 0.048,
          duration: 0.8,
          ease: "sine.inOut",
          scrollTrigger: { trigger: wave, start: "top bottom", end: "bottom top", scrub: true },
        },
      );
      const preview = root.querySelector(".specimen article")!;
      gsap.from(preview, {
        rotationX: 44,
        rotationZ: -12,
        transformPerspective: 850,
        scale: 0.88,
        scrollTrigger: { trigger: preview, start: "top bottom", end: "top 60%", scrub: true },
      });
      const rows = root.querySelectorAll<HTMLElement>("[data-stage]");
      for (const [i, row] of Array.from(rows).entries()) {
        ScrollTrigger.create({
          trigger: row,
          start: "top 53%",
          end: "bottom 53%",
          onEnter: () => advance(i),
          onEnterBack: () => advance(i),
        });
      }
      // Keep native wheel, keyboard and touch. Only explicit in-page jumps glide.
      const lenis = new Lenis({ autoRaf: false, smoothWheel: false, syncTouch: false });
      let deadline = 0;
      const tick = (time: number) => {
        lenis.raf(time * 1000);
        if (performance.now() > deadline) stop();
      };
      const stop = () => gsap.ticker.remove(tick);
      const cancel = () => {
        if (lenis.isScrolling === "smooth") lenis.scrollTo(window.scrollY, { immediate: true });
        stop();
      };
      function jump(e: MouseEvent) {
        if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
        const link = (e.target as Element).closest<HTMLAnchorElement>("a[href^='#']");
        const target = link && document.getElementById(link.hash.slice(1));
        if (!target || target.id === "main") return;
        e.preventDefault();
        cancel();
        target.tabIndex = -1;
        target.focus({ preventScroll: true });
        if (Math.abs(target.getBoundingClientRect().top) < 1) return;
        deadline = performance.now() + 900;
        gsap.ticker.add(tick);
        lenis.scrollTo(target, { duration: 0.55, easing: (t) => 1 - (1 - t) ** 4, onComplete: stop });
      }
      root.addEventListener("click", jump);
      window.addEventListener("wheel", cancel, { passive: true });
      window.addEventListener("touchstart", cancel, { passive: true });
      window.addEventListener("keydown", cancel);
      flip.current = (el) => {
        gsap.fromTo(
          el,
          { rotationX: -80, opacity: 0.3 },
          {
            rotationX: 0,
            opacity: 1,
            duration: 0.26,
            ease: "power3.out",
            overwrite: true,
            clearProps: "opacity,transform",
          },
        );
      };
      return () => {
        flip.current = null;
        gsap.killTweensOf(root.querySelectorAll(".flap"));
        root.removeEventListener("click", jump);
        window.removeEventListener("wheel", cancel);
        window.removeEventListener("touchstart", cancel);
        window.removeEventListener("keydown", cancel);
        stop();
        lenis.destroy();
      };
    },
    root,
  );
  return () => media.revert();
}
