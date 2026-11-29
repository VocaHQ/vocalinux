"use client";

import React from "react";
import Link from "next/link";
import Image from "next/image";
import { SiteChrome } from "@/components/site-chrome";
import { HeroDemo } from "@/components/home/hero-demo";
import { HowSteps } from "@/components/home/how-steps";
import { InstallPicker } from "@/components/home/install-picker";
import { MotionProvider } from "@/components/home/motion";
import { PrivacySwitch } from "@/components/home/privacy-switch";
import { Ribbon } from "@/components/home/ribbon";
import {
  AUTHOR_PERSON,
  GITHUB_REPO_URL,
  VOCAHQ_ORGANIZATION,
  VOCALINUX_WIKIDATA_URL,
} from "@/lib/seo";

const homeJsonLd = [
  {
    "@context": "https://schema.org",
    "@type": "SoftwareApplication",
    "@id": "https://vocalinux.com/#softwareapplication",
    name: "Vocalinux",
    applicationCategory: "UtilitiesApplication",
    operatingSystem: "Linux",
    isAccessibleForFree: true,
    license: `${GITHUB_REPO_URL}/blob/main/LICENSE`,
    offers: {
      "@type": "Offer",
      price: "0",
      priceCurrency: "USD",
    },
    description:
      "Offline voice dictation and speech-to-text for Linux with whisper.cpp, Faster Whisper, Whisper, VOSK, and Parakeet.",
    softwareVersion: "0.18.6",
    author: AUTHOR_PERSON,
    creator: AUTHOR_PERSON,
    publisher: VOCAHQ_ORGANIZATION,
    sameAs: [VOCALINUX_WIKIDATA_URL],
    url: "https://vocalinux.com/",
    downloadUrl: GITHUB_REPO_URL,
    screenshot: "https://vocalinux.com/og-image.png",
    featureList: [
      "Local speech recognition with whisper.cpp, Faster Whisper, Whisper, VOSK, and Parakeet",
      "Remote API speech recognition for compatible self-hosted transcription servers",
      "Silero neural voice activity detection with amplitude fallback",
      "Works with X11 and Wayland",
      "Toggle and push-to-talk shortcut modes",
      "Left/right modifier key distinction for shortcuts",
      "Optional voice commands with VOSK-aware defaults",
      "Searchable sidebar settings",
      "AppImage, .deb, .rpm, and Flatpak packages for x86_64 and aarch64",
      "Snap package on the Ubuntu Snap Store",
      "Expanded speech-language catalog including Hungarian (per-engine availability)",
      "Auto-capitalize sentences after punctuation",
      "Trailing space after completed transcriptions for continuous dictation",
      "Auto-pause competing apps and idle model keep-alive unload",
      "Vulkan discrete GPU auto-select with manual device selection",
      "IBus via ibus-wayland on compositors that previously skipped IBus",
      "Adaptive audio and IBus-aware text injection",
      "Clipboard fallback for unsupported Wayland compositors",
      "Sound effects toggle for audio feedback",
      "whisper.cpp, Faster Whisper, Whisper, VOSK, Parakeet, and Remote API support",
      "Advanced whisper.cpp anti-hallucination settings",
      "Auto-recover speech recognition after system suspend/resume",
      "Safe engine switching without segfaults",
      "Keyboard layout preserved during IBus activation",
      "IBus runtime recovery and non-ASCII text injection fallback",
      "Push-to-talk mode with improved silence detection",
      "Linux desktop integration",
    ],
  },
  {
    "@context": "https://schema.org",
    "@type": "FAQPage",
    mainEntity: [
      {
        "@type": "Question",
        name: "Does Vocalinux work offline?",
        acceptedAnswer: {
          "@type": "Answer",
          text: "Local engines process speech on your Linux machine. Remote API is optional and only talks to servers you configure.",
        },
      },
      {
        "@type": "Question",
        name: "Does Vocalinux collect usage telemetry?",
        acceptedAnswer: {
          "@type": "Answer",
          text: "No. The installed app does not send usage telemetry, analytics events, or background usage pings. Even the project maintainer cannot see how many people install or actively use Vocalinux.",
        },
      },
      {
        "@type": "Question",
        name: "Which Linux distributions are supported?",
        acceptedAnswer: {
          "@type": "Answer",
          text: "Vocalinux supports Ubuntu, Fedora, Debian, Arch, Linux Mint, Pop!_OS, and other modern Linux distributions across X11 and Wayland.",
        },
      },
      {
        "@type": "Question",
        name: "Is Vocalinux free?",
        acceptedAnswer: {
          "@type": "Answer",
          text: "Yes. Free and open source under AGPL-3.0, no premium tiers.",
        },
      },
    ],
  },
  {
    "@context": "https://schema.org",
    "@type": "HowTo",
    name: "Install Vocalinux on Linux",
    description: "Install offline voice dictation on Linux in a few minutes.",
    totalTime: "PT10M",
    step: [
      {
        "@type": "HowToStep",
        name: "Run the install command",
        text: "Copy the install command from vocalinux.com and run it in terminal.",
        url: "https://vocalinux.com/#install",
      },
      {
        "@type": "HowToStep",
        name: "Complete the guided setup",
        text: "Pick your speech engine and model size in the interactive installer.",
        url: "https://vocalinux.com/#install",
      },
      {
        "@type": "HowToStep",
        name: "Start dictating",
        text: "Launch vocalinux and hold Right Alt (Option) to begin dictation, or choose toggle mode in Settings.",
        url: "https://vocalinux.com/#install",
      },
    ],
  },
];

const engines = [
  {
    name: "whisper.cpp",
    badge: "Default",
    summary: "C++ Whisper with Vulkan. Fast install, multi-vendor GPU.",
    points: [
      "About 1-2 min default setup",
      "AMD / Intel / NVIDIA via Vulkan",
      "Tiny model ~74MB",
    ],
  },
  {
    name: "Whisper",
    summary: "Original OpenAI PyTorch path for NVIDIA CUDA workflows.",
    points: [
      "Same model family accuracy",
      "CUDA when you already live in PyTorch",
      "Larger install footprint",
    ],
  },
  {
    name: "VOSK",
    summary: "Small footprint for older machines and tight RAM budgets.",
    points: [
      "CPU-friendly streaming",
      "Models around ~40MB",
      "Great on modest hardware",
    ],
  },
  {
    name: "Remote API",
    summary:
      "Offload to a server you trust while keeping desktop injection local.",
    points: [
      "OpenAI-compatible endpoints",
      "whisper.cpp server support",
      "Local VAD still applies",
    ],
  },
];

const ribbonItems = [
  "Ubuntu",
  "Fedora",
  "Debian",
  "Arch",
  "X11",
  "Wayland",
  "on-device",
  "open source",
  "no account",
  "system tray",
  "whisper.cpp",
  "no telemetry",
];

const faqs: { question: string; answer: React.ReactNode; open?: boolean }[] = [
  {
    question: "Does Vocalinux work offline?",
    answer: (
      <>
        Local engines (whisper.cpp, Faster Whisper, Whisper, VOSK, and Parakeet)
        process speech on your machine. Remote API is optional and only talks to
        servers you configure. <Link href="/offline/">Offline details</Link>.
      </>
    ),
    open: true,
  },
  {
    question: "Does Vocalinux collect usage telemetry?",
    answer:
      "No. The installed app does not send usage telemetry, analytics events, or background usage pings.",
  },
  {
    question: "Which Linux distributions are supported?",
    answer: (
      <>
        Ubuntu 24.04+, Debian 12+, Fedora 39+, Arch, openSUSE Tumbleweed, and
        most modern desktops on X11 or Wayland.{" "}
        <Link href="/install/">Install guides</Link>.
      </>
    ),
  },
  {
    question: "Is Vocalinux free?",
    answer: (
      <>
        Yes. Free and open source under AGPL-3.0, no premium tiers.{" "}
        <Link href="/open-source/">About the project</Link>.
      </>
    ),
  },
];

const family: {
  name: string;
  status: string;
  href?: string;
  icons: string[];
}[] = [
  { name: "Vocalinux", status: "you are here", icons: ["linux"] },
  {
    name: "VocaMac",
    status: "available",
    href: "https://vocamac.com",
    icons: ["apple"],
  },
  {
    name: "VocaWin",
    status: "beta",
    href: "https://vocawin.com",
    icons: ["windows"],
  },
  {
    name: "VocaPhone",
    status: "Google Play / TestFlight",
    href: "https://vocaphone.vocahq.com",
    icons: ["apple", "android"],
  },
  {
    name: "VocaGateway",
    status: "beta",
    href: "https://vocagateway.vocahq.com/",
    icons: ["server"],
  },
];

export default function HomePage() {
  return (
    <SiteChrome variant="home">
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(homeJsonLd) }}
      />

      <MotionProvider>
        <section className="hero" id="top" aria-labelledby="hero-title">
          <div className="shell hero-inner">
            <div className="hero-copy min-w-0">
              <p className="section-tag">local Linux voice typing</p>
              <h1 id="hero-title" className="font-display">
                Dictate locally.
                <br />
                <em>In any app.</em>
              </h1>
              <p className="hero-lede">
                Hold Right Alt. Text lands in the focused window. Local engines
                by default.
              </p>
              <div className="hero-cta">
                <div className="hero-actions">
                  <a className="btn btn-primary" href="#install">
                    Install Vocalinux{" "}
                    <span
                      className="btn-arrow btn-arrow-down"
                      aria-hidden="true"
                    >
                      ↓
                    </span>
                  </a>
                  <a
                    className="btn btn-secondary"
                    href={GITHUB_REPO_URL}
                    rel="noopener noreferrer"
                  >
                    View the source{" "}
                    <span className="btn-arrow" aria-hidden="true">
                      ↗
                    </span>
                  </a>
                </div>
                <p className="hero-cta-note">
                  No account. One install command.
                </p>
              </div>
              <div className="hero-proof">
                <span>X11 and Wayland</span>
                <span>No telemetry</span>
                <span>AGPL-3.0</span>
              </div>
            </div>

            <HeroDemo />
          </div>
        </section>

        <Ribbon items={ribbonItems} />

        <section
          className="band band-bright"
          id="how-it-works"
          aria-labelledby="how-title"
        >
          <div className="shell">
            <div className="section-head">
              <h2 className="section-title" id="how-title">
                Hold. Speak. <em>Done.</em>
              </h2>
            </div>
            <HowSteps />
          </div>
        </section>

        <section
          className="band band-deep"
          id="engines"
          aria-labelledby="engines-title"
        >
          <div className="shell">
            <div className="section-head">
              <h2 className="section-title" id="engines-title">
                The engine is a setting, not a mystery.
              </h2>
              <p className="section-lede">
                Local engines run on this machine. Remote API is optional.
              </p>
            </div>
            <div className="engine-list">
              {engines.map((engine) => (
                <div className="engine-row min-w-0" key={engine.name}>
                  <div>
                    <h3>{engine.name}</h3>
                    {engine.badge ? (
                      <span className="chip" style={{ marginTop: "0.45rem" }}>
                        {engine.badge}
                      </span>
                    ) : null}
                  </div>
                  <div className="min-w-0">
                    <p>{engine.summary}</p>
                    <ul className="engine-points">
                      {engine.points.map((point) => (
                        <li key={point}>{point}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              ))}
            </div>
            <p className="section-link">
              <Link href="/compare/">
                Full engine comparison{" "}
                <span className="btn-arrow" aria-hidden="true">
                  →
                </span>
              </Link>
            </p>
          </div>
        </section>

        <section className="band" id="proof" aria-labelledby="proof-title">
          <div className="shell">
            <div className="section-head">
              <h2 className="section-title" id="proof-title">
                A Linux app you can actually see working.
              </h2>
              <p className="section-lede">Real screenshots, not a mock.</p>
            </div>
            <div className="proof-grid">
              <figure className="shot shot-frame">
                <Image
                  src="/screenshots/00-transcription.png"
                  alt="Vocalinux dictating into a text editor with the tray menu open"
                  width={2518}
                  height={2057}
                  className="h-auto w-full"
                />
                <figcaption>
                  <strong>Dictation in the focused app</strong>
                </figcaption>
              </figure>
              <figure className="shot shot-frame">
                <Image
                  src="/screenshots/settings-speech-engine.png"
                  alt="Vocalinux settings dialog showing speech engine options"
                  width={2128}
                  height={1698}
                  className="h-auto w-full"
                />
                <figcaption>
                  <strong>Engine and model controls</strong>
                </figcaption>
              </figure>
              <figure className="shot shot-frame">
                <Image
                  src="/screenshots/02-system-tray.png"
                  alt="Vocalinux system tray icon and menu"
                  width={315}
                  height={466}
                  className="mx-auto h-auto max-h-[18rem] w-auto object-contain"
                />
                <figcaption>
                  <strong>Tray while you work</strong>
                </figcaption>
              </figure>
            </div>
            <p className="section-link">
              <Link href="/screenshots/">
                See the screenshot gallery{" "}
                <span className="btn-arrow" aria-hidden="true">
                  →
                </span>
              </Link>
            </p>
          </div>
        </section>

        <section
          className="band band-deep"
          id="privacy"
          aria-labelledby="privacy-title"
        >
          <div className="shell">
            <div className="section-head">
              <h2 className="section-title" id="privacy-title">
                Your voice has a path. We show you which one.
              </h2>
            </div>
            <PrivacySwitch />
          </div>
        </section>

        <section className="band" id="install" aria-labelledby="install-title">
          <div className="shell min-w-0">
            <div className="section-head">
              <h2 className="section-title" id="install-title">
                Install in one command.
              </h2>
              <p className="section-lede">
                Pick a method. Then launch <code>vocalinux</code>.
              </p>
            </div>
            <InstallPicker />
            <p className="section-link">
              <Link href="/install/">All distro guides</Link>
              {" · "}
              <Link href="/install/#uninstall">Uninstall</Link>
            </p>
          </div>
        </section>

        <section
          className="band band-deep"
          id="faq"
          aria-labelledby="faq-title"
        >
          <div className="shell">
            <div className="section-head">
              <h2 className="section-title" id="faq-title">
                Questions, answered.
              </h2>
            </div>
            <div className="faq-list">
              {faqs.map((item) => (
                <details key={item.question} open={item.open}>
                  <summary>
                    {item.question}
                    <span className="faq-mark" aria-hidden="true">
                      +
                    </span>
                  </summary>
                  <div>{item.answer}</div>
                </details>
              ))}
            </div>
            <p className="section-link">
              <Link href="/faq/">
                More questions{" "}
                <span className="btn-arrow" aria-hidden="true">
                  →
                </span>
              </Link>
            </p>
          </div>
        </section>

        <section
          className="band family-band"
          id="ecosystem"
          aria-labelledby="family-title"
        >
          <div className="shell">
            <div className="family-head">
              <h2 id="family-title">
                Part of the{" "}
                <a href="https://vocahq.com" rel="noopener noreferrer">
                  Voca family
                </a>
              </h2>
            </div>
            <ul className="family-strip">
              {family.map((item) => {
                const inner = (
                  <>
                    <span className="family-strip-icons">
                      {item.icons.map((icon) => (
                        <img
                          key={icon}
                          src={`/brand/platforms/${icon}.svg`}
                          alt=""
                          width={20}
                          height={20}
                        />
                      ))}
                    </span>
                    <strong>{item.name}</strong>
                    <small>{item.status}</small>
                  </>
                );
                return (
                  <li
                    key={item.name}
                    className={item.href ? undefined : "is-here"}
                    aria-current={item.href ? undefined : "page"}
                  >
                    {item.href ? (
                      <a href={item.href} rel="noopener noreferrer">
                        {inner}
                      </a>
                    ) : (
                      <span>{inner}</span>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        </section>

        <section
          className="band band-bright final-cta"
          aria-labelledby="final-cta-title"
        >
          <div className="shell">
            <h2 className="section-title" id="final-cta-title">
              Install and try a real dictation session.
            </h2>
            <div className="hero-cta">
              <div className="hero-actions">
                <a className="btn btn-primary" href="#install">
                  Install Vocalinux
                </a>
                <a
                  className="btn btn-secondary"
                  href={GITHUB_REPO_URL}
                  rel="noopener noreferrer"
                >
                  View the source
                </a>
              </div>
            </div>
          </div>
        </section>
      </MotionProvider>
    </SiteChrome>
  );
}
