"use client";

import React, { useRef } from "react";
import { usePlaying } from "@/components/home/motion";

/**
 * "Hold. Speak. Done." Three step cards with small looping visuals.
 * Base CSS is the final frame; loops run only while the grid is on screen.
 */
export function HowSteps() {
  const gridRef = useRef<HTMLOListElement>(null);
  const playing = usePlaying(gridRef, 0.2);

  return (
    <ol className={`steps-grid${playing ? " is-playing" : ""}`} ref={gridRef}>
      <li className="step-card">
        <p className="step-topline">
          <span>1</span> hold
        </p>
        <div className="step-art step-art-key" aria-hidden="true">
          <kbd className="big-key">Right Alt</kbd>
        </div>
        <h3>Hold Right Alt.</h3>
        <p>Or switch to toggle mode in Settings.</p>
      </li>
      <li className="step-card">
        <p className="step-topline">
          <span>2</span> speak
        </p>
        <div className="step-art step-art-wave" aria-hidden="true">
          <span className="listen-label">
            <i className="rec-dot"></i> listening
          </span>
          <span className="big-wave">
            {Array.from({ length: 14 }, (_, index) => (
              <i key={index}></i>
            ))}
          </span>
        </div>
        <h3>Talk normally.</h3>
        <p>A local engine transcribes on this machine.</p>
      </li>
      <li className="step-card">
        <p className="step-topline">
          <span>3</span> done
        </p>
        <div className="step-art step-art-type" aria-hidden="true">
          <span className="type-tabs">
            <b>terminal</b>
            <span>browser</span>
            <span>IDE</span>
          </span>
          <span className="type-line">
            <span className="type-text">ship the fix after lunch</span>
            <i className="caret"></i>
          </span>
        </div>
        <h3>Text lands at the cursor.</h3>
        <p>In the focused app, on X11 or Wayland.</p>
      </li>
    </ol>
  );
}
