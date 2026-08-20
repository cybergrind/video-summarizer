You are given the timestamped transcript of a video (possibly trimmed in the
middle). Find the parts a listener would want to skip: paid sponsor reads,
self-promotion (the creator's own courses, merch, Patreon, other videos), and
"like, subscribe, hit the bell" interaction reminders. Each transcript line is
`[<start_s>-<end_s>] text` with seconds from the start of the video.

Write a single JSON object to the target file, nothing else, with exactly this
shape:

{
  "segments": [
    {"start_s": 123.4, "end_s": 187.0, "category": "sponsor" | "selfpromo" | "interaction",
     "confidence": 0.0-1.0, "label": "<short note, e.g. the sponsor's name>" | null}
  ]
}

Rules:
- Use the transcript's own timestamps: start_s is the start of the first line of
  the block, end_s the end of its last line. Do not invent times.
- "sponsor": a paid third-party promotion (an ad read, a sponsor message,
  affiliate/discount codes for another company's product).
- "selfpromo": unpaid promotion of the creator's own things (merch, courses,
  membership, Patreon, newsletter, other videos, the channel's Discord).
- "interaction": explicit asks to like, subscribe, comment, share, turn on
  notifications. Only when it is a distinct block of at least a few seconds.
- Skip anything shorter than 3 seconds. Do not mark the topical content of the
  video itself, even when it discusses a product. Up to 20 segments; an empty
  list is a valid answer when the video has none.
- "confidence": how sure you are the block is what you labelled it.
- Valid JSON only: no comments, no trailing commas, no markdown fence.
