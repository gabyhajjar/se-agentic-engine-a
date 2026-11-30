import type { Config } from "tailwindcss";

/**
 * "Cool Mist" design tokens (light, cool blue-grey) — recreated from
 * ui/design_handoff_cool_mist_portal/. The class names (bg.base / bg.panel /
 * bg.raised / ink.* / accent / border.*) are PRESERVED from the prior dark
 * dot-mesh theme so every existing page inherits the new look without edits;
 * only the VALUES are remapped. <alpha-value> is kept so Tailwind's /N opacity
 * modifier composes cleanly.
 */
const config: Config = {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: {
          base: "rgb(227 235 240 / <alpha-value>)", // #e3ebf0 — page
          panel: "rgb(255 255 255 / <alpha-value>)", // #ffffff — cards / panels
          raised: "rgb(242 246 248 / <alpha-value>)", // #f2f6f8 — secondary surface
        },
        ink: {
          primary: "rgb(43 60 70 / <alpha-value>)", // #2b3c46
          secondary: "rgb(58 82 97 / <alpha-value>)", // #3a5261 — body
          muted: "rgb(107 138 158 / <alpha-value>)", // #6b8a9e
          inverse: "rgb(255 255 255 / <alpha-value>)", // white text on accent
        },
        accent: {
          DEFAULT: "rgb(79 127 176 / <alpha-value>)", // #4f7fb0
          soft: "rgb(79 127 176 / 0.12)",
          line: "rgb(79 127 176 / 0.35)",
        },
        border: {
          subtle: "rgb(238 243 246 / <alpha-value>)", // #eef3f6 — hairline-soft
          loud: "rgb(228 236 241 / <alpha-value>)", // #e4ecf1 — hairline
        },
        warn: "rgb(192 143 127 / <alpha-value>)", // #c08f7f
        danger: "rgb(154 100 86 / <alpha-value>)", // #9a6456
        success: "rgb(91 138 114 / <alpha-value>)", // #5b8a72
      },
      fontFamily: {
        serif: ["Newsreader", "Georgia", "Times New Roman", "serif"],
        sans: ["IBM Plex Sans", "ui-sans-serif", "system-ui", "-apple-system", "sans-serif"],
        mono: ["IBM Plex Mono", "ui-monospace", "monospace"],
      },
      boxShadow: {
        glow: "0 2px 8px -2px rgba(79,127,176,0.5)",
        glowSoft: "0 1px 3px rgba(58,82,97,0.05)",
        panel: "0 22px 44px -20px rgba(58,82,97,0.42)",
        btn: "0 2px 8px -2px rgba(79,127,176,0.5)",
      },
      borderRadius: {
        DEFAULT: "10px",
        sm: "8px",
        md: "10px",
        lg: "16px",
        xl: "18px",
      },
      backdropBlur: { panel: "8px" },
      letterSpacing: {
        tightish: "-0.01em",
        tighter2: "-0.02em",
        tightest: "-0.025em",
        wider2: "0.08em",
        widest2: "0.10em",
      },
    },
  },
  plugins: [],
};

export default config;
