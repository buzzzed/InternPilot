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
      // Let the document move normally. Only the shared Earth backdrop is sticky.
      const voyage = root.querySelector<HTMLElement>(".voyage")!;
      const sky = voyage.querySelector<HTMLElement>(".sky")!;
      const planet = sky.querySelector<HTMLElement>(".planet")!;
      const horizon = voyage.querySelector<HTMLElement>(".hero-controls")!;
      const intro = voyage.querySelector<HTMLElement>(".poster")!;
      const destination = voyage.querySelector<HTMLElement>(".destinations")!;
      const narrow = () => window.innerWidth <= 760;
      const start = () =>
        horizon.getBoundingClientRect().bottom -
        intro.getBoundingClientRect().top +
        planet.offsetWidth / 2 +
        (narrow() ? 35 : 50);
      const side = () => (narrow() ? 0 : Math.min(350, window.innerWidth * 0.235));
      const split = gsap.timeline({
        scrollTrigger: {
          trigger: intro,
          start: "top top",
          endTrigger: destination,
          end: "center center",
          scrub: true,
          invalidateOnRefresh: true,
        },
      });
      split.fromTo(
        planet,
        { y: start, x: 0, xPercent: -50, yPercent: -50, scale: 1, rotation: -10 },
        {
          y: () => sky.clientHeight * (narrow() ? 0.26 : 0.5),
          x: side,
          scale: () =>
            Math.min(
              narrow() ? 0.68 : 0.62,
              (sky.clientHeight * (narrow() ? 0.42 : 0.72)) / planet.offsetWidth,
            ),
          rotation: 6,
          ease: "power1.inOut",
        },
      );
      const zoom = gsap.timeline({
        scrollTrigger: {
          trigger: destination,
          start: "center center",
          endTrigger: voyage.querySelector(".closeup")!,
          end: "center center",
          scrub: true,
          invalidateOnRefresh: true,
        },
      });
      zoom
        .to(
          planet,
          {
            y: () => sky.clientHeight * 0.18,
            x: () => -side() * 0.78,
            scale: 1.8,
            rotation: 26,
            ease: "power1.inOut",
            immediateRender: false,
          },
          0,
        )
        .to(sky.querySelector(".twilight"), { opacity: 1 }, 0);
      const wave = root.querySelector(".paper-wave")!;
      // A winding trail of company marks approaches the viewer as the section passes.
      const trail = gsap.timeline({
        scrollTrigger: { trigger: wave, start: "top bottom", end: "bottom top", scrub: true },
      });
      Array.from(wave.children).forEach((card, i) => {
        const angle = i * 2.4;
        const x = Math.cos(angle) * 172;
        const y = Math.sin(angle) * 139;
        trail.fromTo(card,
          { xPercent: -50, yPercent: -50, scale: 0.08, opacity: 0 },
          { xPercent: x - 50, yPercent: y - 50, scale: 1.35, duration: 1, ease: "power1.in" },
          i * 0.094,
        ).to(card, { opacity: 1, duration: 0.14 }, i * 0.094);
      });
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
