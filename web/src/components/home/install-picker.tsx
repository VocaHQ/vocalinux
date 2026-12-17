"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Check, Copy } from "lucide-react";
import { TerminalPrompt } from "@/components/terminal-block";
import { usePlaying } from "@/components/home/motion";
import { GITHUB_REPO_URL } from "@/lib/seo";

const GITHUB_REPO_PATH = GITHUB_REPO_URL.replace("https://github.com/", "");
const GITHUB_RAW_BASE = `https://raw.githubusercontent.com/${GITHUB_REPO_PATH}`;
const RELEASES_URL = `${GITHUB_REPO_URL}/releases`;

export type InstallMethod = {
  id: string;
  tab: string;
  label: string;
  command: string;
  note: React.ReactNode;
};

/*
 * Every command here is copied from docs/INSTALL.md or an existing site page.
 * Do not add a method the project does not ship.
 */
export const installMethods: InstallMethod[] = [
  {
    id: "installer",
    tab: "Installer",
    label: "install.sh --interactive",
    command: `curl -fsSL ${GITHUB_RAW_BASE}/main/install.sh -o /tmp/vl.sh && bash /tmp/vl.sh --interactive`,
    note: "Any distro. Detects hardware, lets you pick an engine, and wires the desktop app.",
  },
  {
    id: "deb",
    tab: "Debian / Ubuntu",
    label: "apt",
    command: "sudo apt install ./vocalinux_*_amd64.deb",
    note: (
      <>
        Debian 12+, Ubuntu 24.04+. Get the .deb from{" "}
        <a href={RELEASES_URL} rel="noopener noreferrer">
          GitHub Releases
        </a>
        .
      </>
    ),
  },
  {
    id: "rpm",
    tab: "Fedora",
    label: "dnf",
    command: "sudo dnf install ./vocalinux-*.x86_64.rpm",
    note: (
      <>
        Get the .rpm from{" "}
        <a href={RELEASES_URL} rel="noopener noreferrer">
          GitHub Releases
        </a>
        .
      </>
    ),
  },
  {
    id: "aur",
    tab: "Arch",
    label: "yay",
    command: "yay -S vocalinux",
    note: (
      <>
        From the{" "}
        <a
          href="https://aur.archlinux.org/packages/vocalinux"
          rel="noopener noreferrer"
        >
          AUR
        </a>
        . vocalinux-bin is the prebuilt package.
      </>
    ),
  },
  {
    id: "flatpak",
    tab: "Flatpak",
    label: "flatpak",
    command:
      "flatpak install https://vocahq.github.io/vocalinux-flatpak/com.vocalinux.Vocalinux.flatpakref",
    note: (
      <>
        VocaHQ remote, not Flathub. <Link href="/flatpak/">Flatpak notes</Link>.
      </>
    ),
  },
  {
    id: "snap",
    tab: "Snap",
    label: "snap",
    command: "sudo snap install vocalinux --edge",
    note: (
      <>
        <a href="https://snapcraft.io/vocalinux" rel="noopener noreferrer">
          Snap Store
        </a>{" "}
        edge channel, amd64 only for now.
      </>
    ),
  },
  {
    id: "appimage",
    tab: "AppImage",
    label: "AppImage",
    command: `chmod +x Vocalinux-*-x86_64.AppImage   # or aarch64
./Vocalinux-*-x86_64.AppImage`,
    note: (
      <>
        No root. Download from{" "}
        <a href={RELEASES_URL} rel="noopener noreferrer">
          GitHub Releases
        </a>
        .
      </>
    ),
  },
];

/**
 * One install method at a time. The chosen command types itself into the
 * terminal while the picker is on screen and motion is on; otherwise the full
 * command is shown (final frame). Copy always copies the full command.
 */
export function InstallPicker() {
  const wrapRef = useRef<HTMLDivElement>(null);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const playing = usePlaying(wrapRef, 0.35);
  const [activeIndex, setActiveIndex] = useState(0);
  const [typed, setTyped] = useState(installMethods[0].command.length);
  const [copied, setCopied] = useState(false);
  // Which tab has already typed itself, so a tab types once per selection.
  const typedFor = useRef<number | null>(null);

  const active = installMethods[activeIndex];
  const { command } = active;

  useEffect(() => {
    if (!playing) {
      setTyped(command.length);
      return undefined;
    }
    if (typedFor.current === activeIndex) {
      setTyped(command.length);
      return undefined;
    }

    let count = 0;
    setTyped(0);
    const timer = window.setInterval(() => {
      count += 2;
      if (count >= command.length) {
        window.clearInterval(timer);
        typedFor.current = activeIndex;
        setTyped(command.length);
      } else {
        setTyped(count);
      }
    }, 22);

    return () => window.clearInterval(timer);
  }, [playing, activeIndex, command]);

  useEffect(() => {
    setCopied(false);
  }, [activeIndex]);

  const handleCopy = useCallback(() => {
    void navigator.clipboard?.writeText(command);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }, [command]);

  const select = (index: number, focus = false) => {
    const next = (index + installMethods.length) % installMethods.length;
    typedFor.current = null;
    setActiveIndex(next);
    if (focus) tabRefs.current[next]?.focus();
  };

  const onTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      event.preventDefault();
      select(activeIndex + 1, true);
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      event.preventDefault();
      select(activeIndex - 1, true);
    } else if (event.key === "Home") {
      event.preventDefault();
      select(0, true);
    } else if (event.key === "End") {
      event.preventDefault();
      select(installMethods.length - 1, true);
    }
  };

  const isTyping = typed < command.length;

  return (
    <div className="install-picker min-w-0" ref={wrapRef}>
      <div className="install-tabs" role="tablist" aria-label="Install method">
        {installMethods.map((method, index) => {
          const selected = index === activeIndex;
          return (
            <button
              key={method.id}
              ref={(node) => {
                tabRefs.current[index] = node;
              }}
              type="button"
              role="tab"
              id={`install-tab-${method.id}`}
              aria-selected={selected}
              aria-controls="install-panel"
              tabIndex={selected ? 0 : -1}
              className="install-tab"
              onClick={() => select(index)}
              onKeyDown={onTabKeyDown}
            >
              {method.tab}
            </button>
          );
        })}
      </div>

      <div
        className="install-panel min-w-0"
        role="tabpanel"
        id="install-panel"
        aria-labelledby={`install-tab-${active.id}`}
      >
        <div className="terminal-panel min-w-0">
          <div className="terminal-chrome">
            <button
              type="button"
              onClick={handleCopy}
              title={copied ? "Copied" : "Copy"}
              className={`terminal-copy${copied ? " is-copied" : ""}`}
              aria-label={copied ? "Copied to clipboard" : "Copy command"}
            >
              {copied ? (
                <Check className="h-4 w-4" strokeWidth={2} />
              ) : (
                <Copy className="h-4 w-4" strokeWidth={1.75} />
              )}
            </button>
            <span className="window-title">{active.label}</span>
            <span className="linux-controls" aria-hidden="true">
              <i></i>
              <i></i>
              <i className="close"></i>
            </span>
          </div>
          <pre className="max-w-full min-w-0 overflow-x-auto break-all">
            <TerminalPrompt />
            {isTyping ? (
              <>
                <span className="sr-only">{command}</span>
                <span aria-hidden="true">{command.slice(0, typed)}</span>
                <i className="caret" aria-hidden="true"></i>
              </>
            ) : (
              command
            )}
          </pre>
        </div>
        <p className="install-note">{active.note}</p>
      </div>
    </div>
  );
}
