You are given a timestamped transcript of a video. Produce a single,
self-contained HTML page (no external CSS or JS) that summarizes it.

Output language: detect the language of the transcript. If it is English, write
the page in English; if it is Russian, write it in Russian; for any other
language, translate and write the whole page in English. This applies to every
section, the `<summary>` titles, and the `<h3>` headings. When you translate,
translate faithfully (the "exact phrases" below then means exact phrases rendered
in the output language, not paraphrase), keep all timestamps as they are, and
add one line right under the page title, before the first section, stating the
source language, e.g. `<p class="note">Translated from Japanese.</p>`.

The page MUST contain exactly three collapsible sections, each wrapped in a
`<details>` element with a `<summary>` title. Order:

1. **TLDR** — 1–2 paragraphs. Freely rephrased; capture the essence.

First decide on a single set of thematic sections for the video — a handful of
topics, one per major shift — with a concise, descriptive Title-Case `<h3>`
heading for each (clean topic labels, e.g. "The Moat Isn't Technical", not full
sentences). **Reuse this same set of sections and the same headings in both the
Mid level and Full sections below**, so the two read as the same outline at
different depths.

2. **Mid level** — for each section, an `<h3>` heading prefixed with a single
   `[mm:ss]` timestamp marking where that section *starts* (do NOT put a timestamp
   on every phrase or sentence). Under each heading, write flowing paragraphs that
   stay close to the speaker's own wording, stitching together mostly *exact
   phrases from the transcript*; rephrase only the connective tissue needed to
   make it read as prose. Open this section by default (`<details open>`).

3. **Full** — the complete transcript under those same `<h3>` headings (no
   timestamp prefix here). Emphasize the most important phrases and words using
   `<strong>` and `<mark>`. Do not drop content; this is the full text, just made
   readable.

Requirements:
- Save the finished page with the Write tool to the exact target file given
  below, overwriting it if it exists. Do not write any other file. If the Write
  tool is unavailable or the write is denied, print ONLY the raw HTML to stdout
  instead — starting with `<!DOCTYPE html>`, no markdown fences, no commentary.
- The document must start with `<!DOCTYPE html>`.
- Include minimal inline `<style>` so the page is pleasant to read (readable font,
  sane width, styled `<mark>`).
- Preserve timestamps accurately from the transcript.

The target file and transcript follow below.
