You are given the transcript of a video (possibly trimmed in the middle) and,
when available, its HTML summary. Extract what the video ASSERTS into a small
JSON file. Do not comment on the video, do not evaluate it — record its claims.

Write a single JSON object to the target file, nothing else, with exactly this
shape:

{
  "claims": [{"text": "...", "kind": "news" | "evergreen"}, ...],
  "references": [{"kind": "talk" | "person" | "paper" | "url" | "video", "text": "...", "url": "..." | null}, ...],
  "lang": "<BCP-47 language code of the transcript, e.g. en, ru, de>"
}

Rules:
- 5–10 claims. Each is one concise, self-contained factual statement of what the
  video asserts (a fact, a recommendation, a finding, a prediction the speaker
  makes). Not "the speaker talks about X" — state X. Not your opinion of it.
- "kind": "news" for time-bound items (events, releases, versions, prices,
  benchmarks, announcements, anything stale in a month); "evergreen" for
  explanations, principles, techniques, arguments that stay true.
- Write claims in the transcript's language if it is English or Russian; for any
  other language write them in English.
- "references": things the video points to that could be looked up — named
  talks, people (authors, speakers, researchers), papers/books, URLs/products,
  other videos/channels. Up to 10; "url" only when the video actually gives one
  (else null). Empty list if none.
- Valid JSON only: no comments, no trailing commas, no markdown fence.
