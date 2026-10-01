# UI/UX references & working rules

## Working rules (apply whenever touching UI/UX)

1. **Always offer 4–7 variants when modifying UI/UX.** Taste varies; present a spread
   to compare side by side rather than committing to one look. (Leon, 2026-10-01.)
2. Current models are generally good at UI/UX — treat the references below as *inspiration*,
   not required inputs. Only reach for them when a design needs a lift.

## Stack note (important)

The panel is **vanilla JS, no build step, no React/Tailwind** (ADR 0010). So React/Tailwind
component libraries (e.g. shadcn) are **not drop-in** — mine them for patterns, transitions,
spacing, and interaction ideas, then re-implement in plain JS/CSS. A later phase could decide
to adopt a build step, but that's a deliberate, separate decision.

## References

- https://www.beautifului.dev/ — curated beautiful UI examples
- https://beui.dev/ — UI components / patterns
- https://www.rareui.com/ — distinctive UI inspiration
- https://transitions.dev/ — motion / transition patterns (re-implementable in plain CSS/JS)
- https://ui.shadcn.com/ — React+Tailwind component system (patterns only; not drop-in here)
