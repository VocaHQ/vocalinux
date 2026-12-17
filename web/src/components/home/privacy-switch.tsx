"use client";

import React, { useRef, useState } from "react";
import Link from "next/link";
import { usePlaying } from "@/components/home/motion";

type Path = "local" | "remote";

const paths: Record<
  Path,
  {
    button: string;
    label: string;
    tag: string;
    nodes: { name: string; sub: string; away?: boolean }[];
    note: React.ReactNode;
  }
> = {
  local: {
    button: "This machine",
    tag: "all on this machine",
    label:
      "Diagram: audio goes from the microphone to a local speech engine to your cursor, all on this Linux machine.",
    nodes: [
      { name: "Microphone", sub: "you hold the hotkey" },
      { name: "Local engine", sub: "runs on this machine" },
      { name: "Your cursor", sub: "the focused app" },
    ],
    note: "Model and audio stay here. Network use is for model downloads and update checks.",
  },
  remote: {
    button: "Your Remote API",
    tag: "one hop off this machine",
    label:
      "Diagram: audio goes from the microphone to a server you configure, and the transcript comes back to your cursor.",
    nodes: [
      { name: "Microphone", sub: "local VAD still applies" },
      { name: "Your server", sub: "a URL you configure", away: true },
      { name: "Your cursor", sub: "transcript comes back" },
    ],
    note: (
      <>
        Optional. Use a trusted LAN, a private network, or HTTPS.{" "}
        <Link href="/remote-api/">Remote API guide</Link>.
      </>
    ),
  },
};

/**
 * Two-button switch that redraws where audio goes. Claims match PRODUCT.md:
 * local engines by default, Remote API only when the user configures it.
 */
export function PrivacySwitch() {
  const [path, setPath] = useState<Path>("local");
  const routeRef = useRef<HTMLDivElement>(null);
  const playing = usePlaying(routeRef, 0.3);
  const current = paths[path];

  return (
    <div className="privacy-switch min-w-0">
      <div
        className="path-toggle"
        role="group"
        aria-label="Where speech-to-text runs"
      >
        {(Object.keys(paths) as Path[]).map((key) => (
          <button
            key={key}
            type="button"
            className="path-toggle-btn"
            aria-pressed={path === key}
            onClick={() => setPath(key)}
          >
            {paths[key].button}
          </button>
        ))}
      </div>

      <div
        ref={routeRef}
        className={`route-map min-w-0${playing ? " is-playing" : ""}`}
        data-path={path}
        role="img"
        aria-label={current.label}
      >
        <span className="route-map-label" aria-hidden="true">
          {current.tag}
        </span>
        <ol className="route-map-nodes" aria-hidden="true">
          {current.nodes.map((node) => (
            <li
              key={`${path}-${node.name}`}
              className={`route-map-node${node.away ? " is-away" : ""}`}
            >
              <b>{node.name}</b>
              <small>{node.sub}</small>
            </li>
          ))}
        </ol>
      </div>

      <p className="privacy-note" aria-live="polite">
        {current.note}
      </p>

      <ul className="privacy-chips">
        <li>
          <b>account</b> none
        </li>
        <li>
          <b>telemetry</b> none
        </li>
        <li>
          <b>Voca speech cloud</b> none
        </li>
        <li>
          <b>source</b> AGPL-3.0
        </li>
      </ul>
    </div>
  );
}
