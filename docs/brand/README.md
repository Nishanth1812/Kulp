# Kulp brand guide

![Kulp banner](../images/banner.svg)

**Line:** Find the commit that broke it.

## Idea

Kulp is a forensic bisect workbench. Its visual system is intentionally stripped to black on white; the only colours are Git's own — green for passing commits and added lines, red for failing commits and removed lines.

Every commit on a bisect trail encodes state by **shape as well as colour**: an open green ring passes, a dashed grey ring was skipped, a solid red disc fails, and a ringed red disc marks the culprit commit.

## Mark and wordmark

- **Wordmark:** Geometric monoline lowercase `kulp` (`docs/images/banner.svg`, `src/kulp/web/templates/base.html`) with the crimson fault node sitting on the vertex of `k`.
- **App icon / favicon:** [mark.svg](mark.svg) (`src/kulp/web/static/icon.svg`) — the `k` branch and crimson node on `#1a1a1a`.

## Colour

| Role | Light | Dark | Use |
|---|---|---|---|
| Canvas | `#ffffff` | `#1b1b1b` | Page background |
| Panel | `#f5f5f5` | `#262626` | Diff headers, code blocks |
| Ink | `#1a1a1a` | `#ededed` | Primary copy, wordmark, decision buttons |
| Quiet | `#616161` | `#a6a6a6` | Captions, line numbers, skipped commits |
| Rule | `#dcdcdc` | `#3b3b3b` | Dividers, borders |
| Pass / Added | `#1a7f37` | `#4cc26a` | Passing bisect commits, green diff checks |
| Fail / Culprit | `#cf222e` | `#ff6f69` | Failing commits, culprit ring, fault dot |

## Typography

- **UI & headings:** Clean grotesque (`Inter` / `Segoe UI Variable Text` / system sans).
- **Code, SHAs & diffs:** Monospace (`JetBrains Mono` / `Cascadia Code`) with **`font-variant-ligatures: none`** so `!=`, `<=`, and `==` always display literal characters during code review.

## Files

| File | Use |
|---|---|
| [../images/banner.svg](../images/banner.svg) | README header (`1200×300`, light/dark adaptive) |
| [mark.svg](mark.svg) | Favicon and square mark |
| [social-preview.png](social-preview.png) | GitHub social preview and Open Graph card (`1280×640`) |
| [../images/review-page.png](../images/review-page.png) | Real approval review page screenshot |
