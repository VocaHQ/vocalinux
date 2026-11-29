"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { TerminalPrompt } from "@/components/terminal-block";
import { MotionToggle, usePlaying } from "@/components/home/motion";

type Phase = "ready" | "listening" | "typing" | "done";

const phrases = [
  "the words go where you are already working",
  "move the standup notes into the team doc",
  "reply to the thread once the build is green",
];

const headerCopy: Record<Phase, { title: string; hint: string }> = {
  ready: { title: "Ready to dictate", hint: "Hold Right Alt to record" },
  listening: { title: "Listening", hint: "Release to insert text" },
  typing: { title: "Typing", hint: "Into notes.txt" },
  done: { title: "Text inserted", hint: "Hold Right Alt to record" },
};

const panelStatus: Record<Phase, string> = {
  ready: "ready",
  listening: "listening",
  typing: "typing",
  done: "inserted",
};

function formatPanelClock(date: Date): string {
  const hours = date.getHours().toString().padStart(2, "0");
  const minutes = date.getMinutes().toString().padStart(2, "0");
  return `${hours}:${minutes}`;
}

function usePanelClock(): string {
  const [panelClock, setPanelClock] = useState("");

  useEffect(() => {
    const tick = () => setPanelClock(formatPanelClock(new Date()));
    tick();
    const msToNextMinute = 60_000 - (Date.now() % 60_000);
    let intervalId = 0;
    const timeoutId = window.setTimeout(() => {
      tick();
      intervalId = window.setInterval(tick, 60_000);
    }, msToNextMinute);
    return () => {
      window.clearTimeout(timeoutId);
      window.clearInterval(intervalId);
    };
  }, []);

  return panelClock;
}

/**
 * The hero workbench. The server-rendered state ("done", full sentence) is the
 * final frame; the scene only plays while it is on screen and motion is on.
 */
export function HeroDemo() {
  const panelClock = usePanelClock();
  const wrapRef = useRef<HTMLDivElement>(null);
  const playing = usePlaying(wrapRef);
  const [phase, setPhase] = useState<Phase>("done");
  const [phraseIndex, setPhraseIndex] = useState(0);
  const [typed, setTyped] = useState(phrases[0].length);

  useEffect(() => {
    if (!playing) {
      // Freeze on the final frame.
      setPhase("done");
      setTyped(phrases[phraseIndex].length);
      return undefined;
    }

    let cancelled = false;
    let timer = 0;
    const phrase = phrases[phraseIndex];
    const wait = (ms: number, next: () => void) => {
      timer = window.setTimeout(() => {
        if (!cancelled) next();
      }, ms);
    };

    const typeNext = (count: number) => {
      setTyped(count);
      if (count < phrase.length) {
        wait(34, () => typeNext(count + 1));
      } else {
        setPhase("done");
        wait(2600, () =>
          setPhraseIndex((index) => (index + 1) % phrases.length),
        );
      }
    };

    setPhase("ready");
    setTyped(0);
    wait(900, () => {
      setPhase("listening");
      wait(2100, () => {
        setPhase("typing");
        typeNext(1);
      });
    });

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [playing, phraseIndex]);

  const phrase = phrases[phraseIndex];
  const header = headerCopy[phase];

  return (
    <div className="hero-demo min-w-0" ref={wrapRef}>
      <div
        className={`workbench min-w-0${playing ? " is-playing" : ""}`}
        data-phase={phase}
        role="img"
        aria-label="Animated illustration: hold Right Alt, speak, and Vocalinux types the sentence into a Linux editor"
      >
        <div className="panel-bar">
          <span>Vocalinux</span>
          <span className="panel-status">
            <i className="rec-dot" aria-hidden="true"></i>
            {panelStatus[phase]}
          </span>
          <span className="panel-clock">{panelClock}</span>
        </div>
        <div className="linux-window">
          <div className="linux-titlebar">
            <span className="window-title">notes.txt</span>
            <span className="linux-controls" aria-hidden="true">
              <i></i>
              <i></i>
              <i className="close"></i>
            </span>
          </div>
          <div className="window-body">
            <div className="workbench-header">
              <div>
                <strong>{header.title}</strong>
                <span className="workbench-hint">{header.hint}</span>
              </div>
              <kbd className="demo-key" aria-hidden="true">
                Right Alt
              </kbd>
            </div>
            <div className="waveform" aria-hidden="true">
              {Array.from({ length: 28 }, (_, index) => (
                <i key={index}></i>
              ))}
            </div>
            <div className="editor-line">
              <span className="editor-text">{phrase.slice(0, typed)}</span>
              <i className="caret" aria-hidden="true"></i>
            </div>
            <div className="workbench-meta">
              <span className="status-badge">
                <i aria-hidden="true"></i> local
              </span>
              <span className="chip">whisper.cpp default</span>
              <Link className="chip" href="/faster-whisper/">
                Faster Whisper
              </Link>
              <span className="chip">Whisper</span>
              <span className="chip">VOSK</span>
              <Link className="chip" href="/parakeet/">
                Parakeet
              </Link>
              <span className="chip">Remote API</span>
            </div>
          </div>
        </div>
        <div className="workbench-terminal">
          <div className="terminal-chrome">
            <span className="window-title">~/bin</span>
            <span className="linux-controls" aria-hidden="true">
              <i></i>
              <i></i>
              <i className="close"></i>
            </span>
          </div>
          <pre>
            <TerminalPrompt />
            vocalinux
            {"\n"}
            <span className="terminal-comment">
              # audio stays on this machine
            </span>
          </pre>
        </div>
      </div>
      <div className="demo-foot">
        <p className="demo-caption">Animated illustration, not a screenshot.</p>
        <MotionToggle />
      </div>
    </div>
  );
}
