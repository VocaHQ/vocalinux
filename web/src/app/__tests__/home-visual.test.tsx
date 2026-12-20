import React from "react";
import fs from "fs";
import path from "path";
import { fireEvent, render, screen, within } from "@testing-library/react";
import HomePage from "../page";
import {
  InstallPicker,
  installMethods,
} from "@/components/home/install-picker";
import { MotionProvider, MotionToggle } from "@/components/home/motion";
import { PrivacySwitch } from "@/components/home/privacy-switch";
import { HeroDemo } from "@/components/home/hero-demo";

jest.mock("next/image", () => ({
  __esModule: true,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  default: (props: any) => {
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { priority, loading, ...imgProps } = props;
    // eslint-disable-next-line @next/next/no-img-element
    return <img {...imgProps} alt={props.alt} />;
  },
}));

const webRoot = process.cwd();
const repoRoot = path.resolve(webRoot, "..");
const read = (...parts: string[]) =>
  fs.readFileSync(path.join(...parts), "utf-8");

function setReducedMotion(reduce: boolean) {
  (window.matchMedia as jest.Mock).mockImplementation((query: string) => ({
    matches: reduce && query.includes("prefers-reduced-motion"),
    media: query,
    onchange: null,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    addListener: jest.fn(),
    removeListener: jest.fn(),
    dispatchEvent: jest.fn(),
  }));
}

/** Words a visitor can read in <main>: no JSON-LD, sr-only, marquee copy or closed answers. */
function visibleMainWords(container: HTMLElement): number {
  const main = container.querySelector("main") ?? container;
  const clone = main.cloneNode(true) as HTMLElement;
  clone
    .querySelectorAll(
      "script, .sr-only, .ribbon [aria-hidden='true'], details:not([open]) > div",
    )
    .forEach((node) => node.remove());
  const walker = document.createTreeWalker(clone, NodeFilter.SHOW_TEXT);
  const chunks: string[] = [];
  while (walker.nextNode()) chunks.push(walker.currentNode.textContent ?? "");
  return chunks
    .join(" ")
    .split(/\s+/)
    .filter((word) => /[A-Za-z0-9]/.test(word)).length;
}

afterEach(() => {
  setReducedMotion(false);
});

describe("visual-first home page", () => {
  it("keeps the main content under 600 words", () => {
    const { container } = render(<HomePage />);
    expect(visibleMainWords(container)).toBeLessThan(600);
  });

  it("keeps hero, how it works, engines, proof, privacy, install, FAQ and family", () => {
    const { container } = render(<HomePage />);
    for (const id of [
      "top",
      "how-it-works",
      "engines",
      "proof",
      "privacy",
      "install",
      "faq",
      "ecosystem",
    ]) {
      expect(container.querySelector(`#${id}`)).not.toBeNull();
    }
    expect(
      screen.getByRole("heading", { level: 1, name: /Dictate locally/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { level: 2, name: "Hold. Speak. Done." }),
    ).toBeInTheDocument();
    expect(screen.getByText("Hold Right Alt.")).toBeInTheDocument();
    // Three real screenshots stay on the home page.
    expect(container.querySelectorAll("#proof figure img")).toHaveLength(3);
  });

  it("shows exactly four FAQs and keeps the honesty answers", () => {
    const { container } = render(<HomePage />);
    const faq = container.querySelector("#faq") as HTMLElement;
    expect(faq.querySelectorAll("details")).toHaveLength(4);
    expect(
      within(faq).getByText("Does Vocalinux collect usage telemetry?"),
    ).toBeInTheDocument();
    expect(faq.textContent).toContain(
      "The installed app does not send usage telemetry, analytics events, or background usage pings.",
    );
    expect(faq.textContent).toContain("Remote API is optional");
  });

  it("lists the Voca family in a compact strip", () => {
    const { container } = render(<HomePage />);
    const strip = container.querySelector(".family-strip") as HTMLElement;
    const names = Array.from(strip.querySelectorAll("strong")).map(
      (n) => n.textContent,
    );
    expect(names).toEqual([
      "Vocalinux",
      "VocaMac",
      "VocaWin",
      "VocaPhone",
      "VocaGateway",
    ]);
    expect(strip.querySelector("[aria-current='page']")?.textContent).toContain(
      "Vocalinux",
    );
  });

  it("keeps the release version and the Vocalinux spelling", () => {
    const pageSource = read(webRoot, "src/app/page.tsx");
    expect(pageSource).toMatch(/softwareVersion: "\d+\.\d+\.\d+[^"]*"/);
    expect(pageSource).toContain('name: "Vocalinux"');
    expect(pageSource).not.toContain("VocaLinux");
  });
});

describe("install picker", () => {
  it("offers only install commands the docs or site already publish", () => {
    const installDoc = read(repoRoot, "docs/INSTALL.md");
    const installPage = read(webRoot, "src/app/install/page.tsx");
    for (const method of installMethods) {
      const published =
        installDoc.includes(method.command) ||
        installPage.includes(method.command);
      expect({ method: method.id, published }).toEqual({
        method: method.id,
        published: true,
      });
    }
  });

  it("shows one command at a time and switches with the tabs", () => {
    render(<InstallPicker />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual(
      installMethods.map((m) => m.tab),
    );
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");

    const panel = screen.getByRole("tabpanel");
    expect(panel.textContent).toContain(installMethods[0].command);

    fireEvent.click(screen.getByRole("tab", { name: "Arch" }));
    expect(screen.getByRole("tab", { name: "Arch" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("tabpanel").textContent).toContain(
      "yay -S vocalinux",
    );
    expect(screen.getByRole("tabpanel").textContent).not.toContain(
      "install.sh",
    );
  });

  it("moves between tabs with the arrow keys", () => {
    render(<InstallPicker />);
    const first = screen.getAllByRole("tab")[0];
    fireEvent.keyDown(first, { key: "ArrowRight" });
    expect(screen.getAllByRole("tab")[1]).toHaveAttribute(
      "aria-selected",
      "true",
    );
    fireEvent.keyDown(screen.getAllByRole("tab")[1], { key: "End" });
    expect(screen.getAllByRole("tab").at(-1)).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("copies the full command for the selected tab", () => {
    const writeText = jest.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<InstallPicker />);
    fireEvent.click(screen.getByRole("tab", { name: "Flatpak" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy command" }));
    expect(writeText).toHaveBeenCalledWith(
      "flatpak install https://vocahq.github.io/vocalinux-flatpak/com.vocalinux.Vocalinux.flatpakref",
    );
  });

  it("moved the uninstall block to /install", () => {
    const homeSource = read(webRoot, "src/app/page.tsx");
    const installPage = read(webRoot, "src/app/install/page.tsx");
    expect(homeSource).not.toContain("uninstall.sh");
    expect(homeSource).toContain('href="/install/#uninstall"');
    expect(installPage).toContain('id="uninstall"');
    expect(installPage).toContain(
      "https://raw.githubusercontent.com/VocaHQ/vocalinux/main/uninstall.sh -o /tmp/vul.sh && bash /tmp/vul.sh",
    );
  });
});

describe("privacy switch", () => {
  it("redraws the audio path between this machine and a Remote API", () => {
    render(<PrivacySwitch />);
    const local = screen.getByRole("button", { name: "This machine" });
    const remote = screen.getByRole("button", { name: "Your Remote API" });
    expect(local).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("img", { name: /all on this Linux machine/ }),
    ).toBeInTheDocument();

    fireEvent.click(remote);
    expect(remote).toHaveAttribute("aria-pressed", "true");
    expect(local).toHaveAttribute("aria-pressed", "false");
    expect(
      screen.getByRole("img", { name: /server you configure/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("Your server")).toBeInTheDocument();
  });
});

describe("motion rules", () => {
  it("shows the hero final frame and labels it as an illustration", () => {
    render(
      <MotionProvider>
        <HeroDemo />
      </MotionProvider>,
    );
    expect(
      screen.getByText("the words go where you are already working"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Animated illustration, not a screenshot."),
    ).toBeInTheDocument();
  });

  it("offers a Pause motion control that toggles", () => {
    render(
      <MotionProvider>
        <MotionToggle />
      </MotionProvider>,
    );
    const button = screen.getByRole("button", { name: "Pause motion" });
    expect(button).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(button);
    expect(screen.getByRole("button", { name: "Play motion" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(document.documentElement).toHaveClass("motion-paused");
  });

  it("hides the motion control when reduced motion is requested", () => {
    setReducedMotion(true);
    render(
      <MotionProvider>
        <MotionToggle />
      </MotionProvider>,
    );
    expect(screen.queryByRole("button", { name: /motion/ })).toBeNull();
  });

  it("only animates under .is-playing so base CSS is the final frame", () => {
    const css = read(webRoot, "src/styles/globals.css");
    for (const selector of [
      ".is-playing .rec-dot::after",
      ".is-playing .caret",
      '.workbench.is-playing[data-phase="listening"] .waveform i',
      ".steps-grid.is-playing .big-key",
      ".motion-paused .ribbon-track",
    ]) {
      expect(css).toContain(selector);
    }
    // No unconditional infinite loops on the hero waveform or caret.
    expect(css).not.toMatch(/\n {2}\.waveform i \{[^}]*animation:/);
    expect(css).not.toMatch(/\n {2}\.caret \{[^}]*animation:/);
  });
});
