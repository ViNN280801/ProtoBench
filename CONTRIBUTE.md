# Contributing to ProtoBench

## Commit messages

Commits follow the LLVM style, with these additions.

- **Subject:** `type(scope)?: summary.` The type is one of `feat`, `fix`, `chore`,
  `test`, `style`, `docs`, `refactor`, `build`, `ci`, `perf`. The scope is optional and
  uses `[a-z0-9_/-]`. The summary is in the past tense and ends with a period. At most
  80 characters.
- A blank line after the subject.
- **Body:** prose that explains why, wrapped at 72 columns.
- **`ChangeLog:` block:** the line `ChangeLog:`, a blank line, then one entry per file or
  per tightly related group of files, indented by one tab: `* path: what changed.` A
  long entry wraps onto a line indented by one tab.
- **Trailers:** `Signed-off-by` is required (`git commit -s`).

One commit per piece of work. The history stays linear: rebase, no merge commits.

### Example

```
fix(shortcuts): kept every key when the recorder is left or used.

Leaving the key recorder recorded its first key again and replaced all
keys of the action; stored and imported keys were compared as plain
text, so "ctrl+t" bound a second action to Ctrl+T; and the four-key cap
cut the platform defaults, which lost Ctrl+PgUp for the previous
session on Linux.

The recorder now ignores an unchanged sequence and replaces only the
key it showed; stored keys go through Qt's portable text and an
override with an unknown key is refused; the cap applies only to the
keys the user adds.

ChangeLog:

	* src/protobench/presentation/shortcut_editor.py: ignore an
	unchanged recorder; record and reassign replace or add one key.
	* src/protobench/application/shortcut_settings.py: normalise stored
	keys through a normaliser; refuse an override that does not parse.
	* src/protobench/application/shortcuts.py: never cut defaults; cap
	the added keys only.
	* src/protobench/presentation/main_window.py: pass the normaliser.
	* tests/unit/test_model.py, tests/qt/test_actions_qt.py,
	tests/qt/test_shortcut_editor.py: every key of actions.toml works,
	an imported profile, the recorder cases.

Signed-off-by: Vladislav Semykin <vladislav.semykin@gmail.com>
```

## Before a push

`python ci.py` (the `gate` preset) must end with `CI OK` before a commit is pushed.

Versions and the changelog follow [VERSIONING.md](VERSIONING.md).
