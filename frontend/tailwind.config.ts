import type { Config } from "tailwindcss";

/**
 * Precision Coach design system (Sprint 4 Phase 3A, Concept D).
 * Colours are driven by CSS variables defined in app/globals.css, so light/dark
 * switch happens there (via [data-theme] + prefers-color-scheme) and Tailwind
 * utilities like `bg-background` / `text-foreground` resolve to the active theme.
 */
/**
 * Theme colour token backed by a CSS variable (light/dark switch lives in globals.css).
 *
 * A plain `"var(--x)"` string is opaque to Tailwind, so alpha utilities such as `border-warning/50`
 * silently emitted NO CSS (TD-W9-01). This function form keeps the unmodified utility byte-for-byte the
 * same (`var(--x)`) and, ONLY when an alpha modifier is used, emits a valid mix of the same token with
 * transparency, so the one colour system (the CSS variables) still drives light and dark.
 */
function token(name: string): string {
  const fn = ({ opacityValue }: { opacityValue?: string | number }) => {
    // Gradient utilities (`from-*` / `via-*` / `to-*`) pass a NUMBER here, not a string; without
    // coercion `startsWith` throws and the stylesheet fails to compile.
    if (opacityValue === undefined) return `var(--${name})`;
    const value = String(opacityValue);
    return value === "1" || value.startsWith("var(")
      ? `var(--${name})`
      : `color-mix(in srgb, var(--${name}) calc(${value} * 100%), transparent)`;
  };
  // Tailwind accepts a function colour at runtime; its `theme.extend` typing only lists strings.
  return fn as unknown as string;
}

const config: Config = {
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
    "./lib/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        background: token("background"),
        foreground: token("foreground"),
        surface: token("surface"),
        "surface-2": token("surface-2"),
        muted: token("muted"),
        border: token("border"),
        "border-strong": token("border-strong"),
        accent: token("accent"),
        "accent-foreground": token("accent-foreground"),
        secondary: token("secondary"),
        "secondary-foreground": token("secondary-foreground"),
        success: token("success"),
        warning: token("warning"),
        danger: token("danger"),
        // Marketing editorial palette: theme-aware brand surfaces for the public pages.
        "brand-cream": token("brand-cream"),
        "brand-paper": token("brand-paper"),
        "brand-lavender": token("brand-lavender"),
        "brand-peach": token("brand-peach"),
        "brand-mint": token("brand-mint"),
        "brand-ink": token("brand-ink"),
        "brand-ink-muted": token("brand-ink-muted"),
        "brand-ink-soft": token("brand-ink-soft"),
        "brand-deep": token("brand-deep"),
        "brand-deep-2": token("brand-deep-2"),
        "brand-plum": token("brand-plum"),
        "brand-plum-strong": token("brand-plum-strong"),
        "brand-plum-line": token("brand-plum-line"),
        "brand-lavender-strong": token("brand-lavender-strong"),
        "brand-mint-soft": token("brand-mint-soft"),
        "brand-mint-line": token("brand-mint-line"),
        "brand-mint-on-deep": token("brand-mint-on-deep"),
        "brand-teal-muted": token("brand-teal-muted"),
        "brand-peach-strong": token("brand-peach-strong"),
        "brand-peach-strong-alt": token("brand-peach-strong-alt"),
        "brand-peach-soft": token("brand-peach-soft"),
        "brand-peach-on-deep": token("brand-peach-on-deep"),
      },
      fontFamily: {
        sans: ["var(--font-sans)", "system-ui", "-apple-system", "Segoe UI", "Roboto", "sans-serif"],
      },
      /**
       * Body-size leading (WCAG 1.4.8, AAA): 1.5 minimum for running text. Tailwind's defaults
       * (1.33 for `text-xs` / 1.43 for `text-sm`) are too tight for multi-line prose, so the four
       * body sizes are pinned here while the display sizes keep their editorial leading.
       */
      fontSize: {
        xs: ["0.75rem", { lineHeight: "1.5" }],
        sm: ["0.875rem", { lineHeight: "1.5" }],
        base: ["1rem", { lineHeight: "1.6" }],
        lg: ["1.125rem", { lineHeight: "1.5" }],
      },
      /** One z-index scale; no arbitrary values in components. */
      zIndex: {
        base: "0",
        raised: "10",
        sticky: "20",
        nav: "30",
        overlay: "40",
        modal: "50",
        toast: "60",
      },
      borderRadius: {
        DEFAULT: "10px",
        lg: "14px",
      },
      boxShadow: {
        soft: "var(--shadow)",
      },
      maxWidth: {
        content: "1180px",
        reading: "68ch",
      },
    },
  },
  plugins: [],
};

export default config;
