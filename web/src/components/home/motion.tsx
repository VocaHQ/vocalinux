"use client";

/*
 * Motion helpers for the home page.
 *
 * Rules (shared with the other Voca sites):
 * - The server-rendered markup and base CSS are the final frame, so no-JS and
 *   reduced-motion visitors see the finished state.
 * - Animation runs only while the element is on screen and the tab is visible.
 * - One visible "Pause motion" control freezes every animation on the page.
 */

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

type MotionContextValue = {
  /** True once we know motion is allowed: JS ran and no reduced-motion preference. */
  motionOk: boolean;
  paused: boolean;
  togglePaused: () => void;
};

const MotionContext = createContext<MotionContextValue>({
  motionOk: false,
  paused: false,
  togglePaused: () => undefined,
});

export function usePrefersReducedMotion(): boolean {
  // Start as "reduced" so the first client render matches the static export
  // (final frame) and nothing moves before we have checked the preference.
  const [reduced, setReduced] = useState(true);

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) {
      setReduced(true);
      return undefined;
    }
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(query.matches);
    update();
    query.addEventListener?.("change", update);
    return () => query.removeEventListener?.("change", update);
  }, []);

  return reduced;
}

export function usePageVisible(): boolean {
  const [visible, setVisible] = useState(true);

  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    update();
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  return visible;
}

/** True while at least `threshold` of the element is in the viewport. */
export function useInViewport<T extends Element>(
  ref: React.RefObject<T>,
  threshold = 0.25,
): boolean {
  const [inView, setInView] = useState(false);

  useEffect(() => {
    const node = ref.current;
    if (!node || typeof IntersectionObserver === "undefined") return undefined;
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => setInView(entry.isIntersecting));
      },
      { threshold },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [ref, threshold]);

  return inView;
}

export function MotionProvider({ children }: { children: React.ReactNode }) {
  const reduced = usePrefersReducedMotion();
  const [paused, setPaused] = useState(false);
  const togglePaused = useCallback(() => setPaused((value) => !value), []);

  useEffect(() => {
    document.documentElement.classList.toggle("motion-paused", paused);
    return () => document.documentElement.classList.remove("motion-paused");
  }, [paused]);

  const value = useMemo(
    () => ({ motionOk: !reduced, paused, togglePaused }),
    [reduced, paused, togglePaused],
  );

  return (
    <MotionContext.Provider value={value}>{children}</MotionContext.Provider>
  );
}

export function useMotion(): MotionContextValue {
  return useContext(MotionContext);
}

/**
 * Whether an element should animate right now: motion allowed, not paused,
 * tab visible, and the element on screen.
 */
export function usePlaying<T extends Element>(
  ref: React.RefObject<T>,
  threshold = 0.25,
): boolean {
  const { motionOk, paused } = useMotion();
  const visible = usePageVisible();
  const inView = useInViewport(ref, threshold);
  return motionOk && !paused && visible && inView;
}

export function MotionToggle() {
  const { motionOk, paused, togglePaused } = useMotion();

  // Nothing to pause for reduced-motion visitors, and no button without JS.
  if (!motionOk) return null;

  return (
    <button
      type="button"
      className="motion-toggle"
      aria-pressed={paused}
      onClick={togglePaused}
    >
      <span
        className={`motion-icon${paused ? " is-paused" : ""}`}
        aria-hidden="true"
      ></span>
      {paused ? "Play motion" : "Pause motion"}
    </button>
  );
}
