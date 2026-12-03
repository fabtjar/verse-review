# Verse Review

A local diff browser for Verse code in UEFN projects that use lore (Unreal Revision Control), built for working with coding agents such as Claude Code.

- Shows your Verse changes since your last real check-in (UEFN's `[Automatic Backup]` revisions are skipped), side by side or inline, with Verse syntax highlighting, in a dark or light theme.
- Drag over line numbers to leave comments on any line of a changed file, including removed lines.
- Comments are saved to a JSON file the agent reads. Say "implement my comments" and the agent makes the changes and deletes each comment it has done.
- Comments are cleared automatically after your next check-in.

![Side-by-side diff with comments on new and removed code](docs/side-by-side-dark.png)

Only the Python standard library is needed. Windows only (it uses UEFN's `lore.exe`).

## Setup

1. Clone this repo into a `_Tools` folder inside your UEFN projects folder:
   ```
   <Fortnite Projects>/_Tools/verse-review/
   ```
   The project dropdown lists every folder in `<Fortnite Projects>` that has a `.lore` folder. To keep the tool somewhere else, set `VERSE_REVIEW_PROJECTS` to your projects folder.
2. Install the Claude Code skill: copy `skill/SKILL.md` to `~/.claude/skills/verse-review/SKILL.md`, and replace `<TOOL_DIR>` in it with the folder you cloned to.
3. If `lore.exe` is not at the default Fortnite install path, set `LORE_EXE` to its full path.

## Use

Ask the agent: **"show me verse review"**. It runs:

```
python verse_review.py open        # from inside a lore project
```

which starts a local server on `127.0.0.1:8765` and opens the page. The server only listens on your machine, and it exits about 2 minutes after the last page is closed.

Then comment in the page and ask the agent to **"implement my comments"**.

![Writing a comment on a range of lines](docs/writing-comment.png)

![Inline view in the light theme](docs/inline-light.png)

Other commands:

```
python verse_review.py comments    # open comments with their code, for agents
python verse_review.py done 3 4    # delete comments 3 and 4
python verse_review.py diff        # plain unified diff of the Verse changes
```

All commands take `--project <path>` to use a project other than the current folder.

## How it works

- **Base:** the latest revision in `lore history` whose message isn't `[Automatic Backup]`.
- **Changes:** files changed between the base and the latest backup (`lore revision diff`), plus working changes (`lore status --scan Content`), filtered to `.verse`. Old versions come from `lore file write`; new versions are the files on disk.
- **Comments:** `comments/<Project>.json` (ignored by git). Each comment stores its code and a little context, so it can be found again after the line numbers move.
- **Clearing:** each comment records your latest check-in when it was written. Once you check in again (matched against `lore auth info`), older comments are deleted. Teammates' check-ins don't clear your comments.
