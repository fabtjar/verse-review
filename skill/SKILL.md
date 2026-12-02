---
name: verse-review
description: 'Verse Review, a diff browser with line comments for UEFN lore projects. Use when the user says "show me verse review", "show me verse diff", "open the diff", "implement my comments", "do my comments", "what are my comments", or asks to review their Verse changes since the last check-in.'
---

# Verse Review

Tool: `<TOOL_DIR>/verse_review.py` (replace `<TOOL_DIR>` with the folder you cloned this repo to). Run it from the project root (the folder with `.lore`), or pass `--project <path>`.

The page diffs Verse files on disk against the last real lore check-in (not `[Automatic Backup]` revisions). The user drags line numbers in the page to leave comments, which are stored in `<TOOL_DIR>/comments/<Project>.json`. Comments written before the user's latest check-in are deleted automatically.

## "Show me verse review" / "show me verse diff"

```
python "<TOOL_DIR>/verse_review.py" open
```

This starts the local server (detached; it exits about 2 minutes after the page is closed) and opens the browser on the current project. Reply with one line; don't summarise the diff unless asked.

## "Implement my comments"

1. List them:
   ```
   python "<TOOL_DIR>/verse_review.py" comments
   ```
   Each comment has an id, a file, the current line range, the comment text and the commented code (`>` lines) with a little context.
   - `[OLD code ...]` means the user commented on the checked-in version (often removed lines), e.g. "bring this back". The line numbers are for that old version, not the working file.
   - `[code no longer found ...]` means the code has changed since the comment; use the snippet and text to work out what's meant, or ask.
2. Read the file around each location before editing. Follow the project's Verse rules and memories (code ownership, style).
3. After implementing a comment, delete it so the page only shows what is left:
   ```
   python "<TOOL_DIR>/verse_review.py" done <id> [<id> ...]
   ```
4. If a comment is unclear or you disagree, leave it in place and ask in the chat. Never reply inside the comments file; the user handles everything in the chat.
5. Report briefly in the chat: what changed per comment, and what is still open and why.

The open page refreshes itself when files or comments change.

## Other commands

- `verse_review.py diff`: plain unified diff of the Verse changes, for reviewing them in the chat.
- Logs: `<TOOL_DIR>/server.log`. The server runs on `127.0.0.1:8765`; `open` restarts it when the tool's code has changed.
