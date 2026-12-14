import { gsap } from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import Lenis from "lenis";
import type { RefObject } from "react";

gsap.registerPlugin(ScrollTrigger);
export function mount(
  root: HTMLElement,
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
              narrow() ? 0.49 : 0.47,
              (sky.clientHeight * (narrow() ? 0.38 : 0.61)) / planet.offsetWidth,
            ),
          rotation: 6,
          ease: "power1.inOut",
        },
      );
      const flights = planet.querySelector(".demo-orbits")!;
      split.fromTo(flights, { opacity: 0 }, { opacity: 1, duration: 0.16 }, 0.34);
      const world = planet.querySelector(".world")!;
      split.fromTo(world, { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.12 }, 0.38);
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
        .to(world, { autoAlpha: 0, duration: 0.12, immediateRender: false }, 0)
        .to(flights, { opacity: 0, duration: 0.12, immediateRender: false }, 0)
        .to(sky.querySelector(".twilight"), { opacity: 1 }, 0);
      const terminal = root.querySelector(".terminal")!;
      // Flip two strips per row instead of forcing a compositor layer per letter.
      gsap.from(terminal.querySelectorAll(".tiles"), {
        rotationX: -90, opacity: 0, duration: 0.34, stagger: 0.044,
        scrollTrigger: { trigger: terminal, start: "top 92%", toggleActions: "play none none reset" },
      });
      const wave = root.querySelector<HTMLElement>(".paper-wave")!;
      const track = wave.querySelector<HTMLElement>(".flight-track")!;
      const line = track.querySelector<SVGPathElement>(".itinerary-line")!;
      const plane = track.querySelector<SVGPathElement>(".guide-plane")!;
      const length = line.getTotalLength();
      // Pan the scene with the plane, leaving native scrolling and anchors intact.
      const travel = { distance: 0 };
      gsap.to(travel, {
        distance: length, ease: "none",
        scrollTrigger: { trigger: wave, start: "top 70%", end: "bottom 30%", scrub: 0.32 },
        onUpdate() {
          const d = travel.distance;
          const pos = line.getPointAtLength(d);
          const behind = line.getPointAtLength(Math.max(0, d - 2));
          const ahead = line.getPointAtLength(Math.min(length, d + 2));
          const bank = Math.atan2(ahead.y-behind.y, ahead.x-behind.x) * 180 / Math.PI;
          plane.setAttribute("transform", `translate(${pos.x} ${pos.y}) rotate(${bank})`);
          track.style.transform = `translate3d(calc(${20+60*pos.x/1600}vw - ${pos.x/16}%), ${(350-pos.y)/14}%, 0)`;
        },
      });
      // Ease the artwork, never the input. Keep text and controls visible during fast jumps.
      const drift = (selector: string, y: number, scale = 1) => {
        const el = root.querySelector<HTMLElement>(selector)!;
        gsap.from(el, {
          y: () => Math.min(90, innerHeight * y), scale, ease: "power1.out",
          scrollTrigger: { trigger: el.parentElement, start: "top 100%", end: "top 22%",
            scrub: 0.28, invalidateOnRefresh: true },
        });
      };
      drift("#opportunities .board", 0.08, 0.975);
      drift(".process .airframe", 0.105, 0.92);
      drift(".follow blockquote", 0.065);
      drift(".closing .measure", 0.055);
      gsap.from(root.querySelector(".daybreak"), {
        scaleY: 0.62, transformOrigin: "bottom", ease: "none",
        scrollTrigger: { trigger: ".daybreak", start: "top bottom", end: "bottom 65%", scrub: 0.35 },
      });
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
          el.querySelectorAll(".tile"),
          { rotationX: -80, opacity: 0.3 },
          {
            rotationX: 0,
            opacity: 1,
            duration: 0.26,
            stagger: 0.018,
            ease: "power3.out",
            overwrite: true,
            clearProps: "opacity,transform",
          },
        );
      };
      return () => {
        track.style.removeProperty("transform");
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
