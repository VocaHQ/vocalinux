"use client";

import React, { useRef } from "react";
import { useInViewport, usePageVisible } from "@/components/home/motion";

/**
 * Distro / desktop ticker. Scrolls only while on screen and the tab is
 * visible; the Pause motion control stops it via `.motion-paused`, and
 * reduced motion turns it into a static wrapped list (globals.css).
 */
export function Ribbon({ items }: { items: string[] }) {
  const ref = useRef<HTMLElement>(null);
  const inView = useInViewport(ref, 0);
  const visible = usePageVisible();

  return (
    <section
      className="ribbon"
      aria-label="Supported Linux environments"
      ref={ref}
    >
      <div
        className="ribbon-track"
        style={{ animationPlayState: inView && visible ? undefined : "paused" }}
      >
        {[0, 1].map((copy) => (
          <div
            className="ribbon-group"
            key={copy}
            aria-hidden={copy === 1 ? true : undefined}
          >
            {Array.from({ length: 4 }, (_, repeat) =>
              items.map((item) => (
                <React.Fragment key={`${copy}-${repeat}-${item}`}>
                  <span>{item}</span>
                  <b aria-hidden="true">·</b>
                </React.Fragment>
              )),
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
