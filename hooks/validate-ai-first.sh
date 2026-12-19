#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
# =============================================================================
# validate-ai-first.sh - Enforce the AI-first vault rule on Write/Edit
# =============================================================================
# Fires as a Claude Code PostToolUse hook after Write/Edit (terminal) or
# create_file (VS Code extension), as a Codex PostToolUse hook after
# apply_patch (scripts/setup_codex_hooks.py), and as a Cursor postToolUse hook
# after Write (the plugin's hooks.json through Cursor's Third-Party Imports, or
# scripts/setup_cursor_hooks.py; Cursor sends every write and edit as tool_name
# Write with an absolute tool_input.file_path, read below as is).
# Inspects the written file and warns if it does not follow the AI-first rule
# defined in references/ai-first-rules.md.
#
# This is the write-time enforcement primitive: the vault stays AI-first
# because every write is checked, not because future agent remembers all
# seven rules every time.
#
# Validation (warnings, non-blocking):
#   1. Frontmatter delimiters (--- ... ---) are well-formed
#   2. No tabs inside frontmatter (YAML requires spaces)
#   3. Required AI-first fields present: date, type, tags, ai-first: true
#   4. `## For future agent` preamble exists in the body
#   5. No banned non-ASCII substitution characters (em/en-dashes, curly
#      quotes, smart apostrophes, Unicode math). Reports codepoint +
#      suggested ASCII replacement. Explicit ban list; anything not in
#      the list passes. Dashes, quotes and the ellipsis are skipped on a
#      line containing CJK text, where they are that language's correct
#      punctuation and not a substitution at all (#271); Unicode math and
#      the non-breaking space stay banned in every language.
#   6. No secret material (API keys, private key blocks, quoted passwords)
#   7. Every tag is valid Obsidian tag syntax. Obsidian renders a bad tag
#      struck through with no error anywhere, so an agent never learns it
#      wrote one (#221). Rules: letters, digits, `_`, `-`, `/` only; no
#      spaces or dots; at least one character that is not a digit.
#   8. Opt-in (AI_FIRST_ENABLE_CHECKS=8): `status:` matches the documented
#      enum on core status-bearing types (`project`, `task`, `tool`, `idea`,
#      `adr`, `conflict`), so synonyms like `status: paused` do not silently
#      drop notes from Bases views. Off by default: real vaults carry custom
#      statuses.
#
# Scope:
#   - Only inspects files inside OBSIDIAN_VAULT_PATH (env var)
#   - Skips raw/, templates/, _export/, .obsidian/, .claude/ (slash-command
#     copies and settings, not notes - #249), boards/ (kanban exception:
#     an H2 preamble renders as a phantom column), vault-surface files
#     (_CLAUDE.md, Home.md, index.md, log.md, catchup.md, per-day Logs/ or
#     a root logs/ (wiki/logs/ holds dev logs and is checked) -
#     operating surfaces, not knowledge notes), and any path containing
#     /.git/ - those are system/template paths, not first-class notes
#   - Skips any file not ending in .md
#   - AI_FIRST_SKIP_CHECKS (env or the toolkit .env) turns individual checks
#     off for a vault, comma-separated: AI_FIRST_SKIP_CHECKS=5
#   - AI_FIRST_ENABLE_CHECKS (env or the toolkit .env) turns opt-in checks
#     on for a vault, comma-separated: AI_FIRST_ENABLE_CHECKS=8
#
# Exit codes:
#   0 = pass (silent), or warn via JSON on stdout (write is NOT reverted)
# =============================================================================

# In strict CLI mode (OBSIDIAN_CHECK_NOTES_STRICT=1, set by scripts/check_notes.py),
# missing dependencies or setup errors must exit 2 instead of silently passing.
strict_abort() {
  local msg="$1"
  if [[ "${OBSIDIAN_CHECK_NOTES_STRICT:-0}" == "1" ]]; then
    printf 'AI-first hook: %s\n' "$msg" >&2
    exit 2
  fi
  exit 0
}

# Warn via Claude Code hook JSON (systemMessage + additionalContext). stderr
# is mirrored for logs; exit 0 so the host parses stdout.
emit_ai_first_warning() {
  local msg="$1"
  printf '%s\n' "$msg" >&2
  jq -n --arg msg "$msg" '{
    systemMessage: $msg,
    decision: "block",
    reason: $msg,
    hookSpecificOutput: {
      hookEventName: "PostToolUse",
      additionalContext: $msg
    }
  }' || strict_abort "jq failed to encode warning JSON."
  exit 0
}

# ── Per-vault opt-out ────────────────────────────────────────────────────────
# AI_FIRST_SKIP_CHECKS is a comma-separated list of check numbers a vault turns
# off, e.g. AI_FIRST_SKIP_CHECKS=5. A check that fires on ordinary prose in a
# vault's own language teaches the session to ignore the hook wholesale, which
# costs more than the check earns (#271, and check 6's own comment says the same
# about false positives). The escape is a config value so a vault does not have
# to carry a local patch of this file. Read from the environment or the config
# .env below, next to the vault path, so both halves of a marketplace install
# are configured in one place.
check_enabled() {
  [[ "$SKIP_CHECKS" != *",$1,"* ]]
}

# ── Per-vault opt-in ─────────────────────────────────────────────────────────
# AI_FIRST_ENABLE_CHECKS is the mirror image: a comma-separated list of checks
# that stay off until a vault asks for them, e.g. AI_FIRST_ENABLE_CHECKS=8.
# A check that assumes one vault's conventions would fire on every other
# vault's ordinary notes, so it ships off. Read from the same two places.
check_opted_in() {
  [[ "$ENABLE_CHECKS" == *",$1,"* ]]
}

# ── osb_python ───────────────────────────────────────────────────────────────
# Echo a Python that actually runs, or nothing with a non-zero status.
# `command -v python3` is not enough, and on Windows it is actively wrong: the
# python.org installers - the default way to get Python there - ship python.exe
# and py.exe and never python3.exe, so `python3` resolves to the Microsoft Store
# App Execution Alias. That stub exists, prints nothing and exits non-zero, so an
# existence test passes and the caller silently does nothing (#269). Every
# candidate is therefore executed, not looked up. Uses bash 3.2 features only.
osb_python() {
  local candidate
  # Unquoted on purpose: "py -3" is a command plus an argument.
  for candidate in python3 python "py -3"; do
    if $candidate -c "import sys" >/dev/null 2>&1; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  # Last resort: uv, which the toolkit already requires for its research scripts
  # and which brings its own interpreter when the system has none on PATH.
  if uv run --no-project python -c "import sys" >/dev/null 2>&1; then
    printf '%s' "uv run --no-project python"
    return 0
  fi
  return 1
}

run_python() {
  if [[ -n "$EXPLICIT_PYTHON" ]]; then
    "$EXPLICIT_PYTHON" "$@"
  else
    $PYTHON "$@"
  fi
}

# Compare paths in one form: forward slashes and a lowercase drive letter (the
# same normalization hooks/load_vault_context.py applies). On Windows, Claude
# Code hands the hook tool_input.file_path with backslashes ("C:\Users\...")
# while OBSIDIAN_VAULT_PATH may be written with forward slashes, in the MSYS
# form (/c/Users/...), or as /cygdrive/c/..., so a plain prefix match never hit
# and the hook was a silent no-op there. On Windows shells cygpath -m maps
# every spelling to the mixed form (C:/Users/...) first; without cygpath the
# backslash flip below still covers the form Claude Code produces. Uses bash
# 3.2 features only (macOS ships 3.2).
normalize_path() {
  local p="$1"
  case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*)
      # Each runtime misreads the other's drive spelling (MSYS takes
      # /cygdrive/c/... as a directory under its own root, Cygwin does the
      # same with /c/...), so both are mapped to the drive form by hand before
      # cygpath sees them.
      if [[ "$p" =~ ^/cygdrive/([A-Za-z])(/.*)?$ ]]; then
        p="${BASH_REMATCH[1]}:${BASH_REMATCH[2]:-/}"
      elif [[ "$p" =~ ^/([A-Za-z])(/.*)?$ ]]; then
        p="${BASH_REMATCH[1]}:${BASH_REMATCH[2]:-/}"
      fi
      local mixed
      if mixed=$(cygpath -m -- "$p" 2>/dev/null) && [[ -n "$mixed" ]]; then p="$mixed"; fi
      p="${p//\\//}"
      local drive
      if [[ "$p" =~ ^([A-Za-z]):(.*)$ ]]; then
        drive=$(printf '%s' "${BASH_REMATCH[1]}" | tr '[:upper:]' '[:lower:]')
        p="${drive}:${BASH_REMATCH[2]}"
      fi ;;
  esac
  # Elsewhere the path is returned as given: a backslash is a legal character
  # in a macOS or Linux filename and must stay one.
  printf '%s' "$p"
}

# Comparison form of a normalized path: lowercase on Windows shells, where the
# filesystem is case-insensitive and two spellings of one folder must match;
# unchanged elsewhere. Only ever used for the comparison, never for I/O.
path_key() {
  case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*) printf '%s' "$1" | tr '[:upper:]' '[:lower:]' ;;
    *) printf '%s' "$1" ;;
  esac
}

INPUT=$(cat)

if ! command -v jq >/dev/null 2>&1; then
  strict_abort "jq is required to validate notes but was not found on PATH."
fi

# Write/Edit: tool_input.file_path. VS Code create_file: tool_input.filePath.
# NotebookEdit: tool_input.notebook_path - an .ipynb, so the .md gate below
# drops it; it is read here so a notebook write is not mistaken for an unknown
# payload shape.
FILE=$(printf '%s' "$INPUT" | jq -r '
  .tool_input.file_path
  // .tool_input.filePath
  // .tool_input.notebook_path
  // .tool_input.notebookPath
  // .args.file_path
  // .args.filePath
  // ""
' 2>/dev/null)

# Codex apply_patch: no path key; the edit arrives as patch text in
# tool_input.command ("*** Begin Patch" ... "*** End Patch"), with paths
# relative to the payload's cwd. Codex sends the same shape to PreToolUse and
# PostToolUse (checked against codex-cli 0.171.0 hook payloads). Each file the
# patch adds or updates, or moves an update to, is checked by running this hook
# again on a Write-shaped payload, and the warnings are reported together.
# Deleted files are not checked.
if [[ -z "$FILE" ]]; then
  PATCH=$(printf '%s' "$INPUT" | jq -r '
    .tool_input.command
    | if type == "string" and startswith("*** Begin Patch") then . else "" end
  ' 2>/dev/null)
  if [[ -n "$PATCH" ]]; then
    PATCH_CWD=$(printf '%s' "$INPUT" | jq -r '.cwd // ""' 2>/dev/null)
    [[ -z "$PATCH_CWD" ]] && PATCH_CWD="$PWD"
    PATCH_TOOL=$(printf '%s' "$INPUT" | jq -r '.tool_name // "apply_patch"' 2>/dev/null)
    PATCH_MSGS=()
    while IFS= read -r rel; do
      [[ -z "$rel" ]] && continue
      # Absolute: POSIX (/...) or a Windows drive path (C:\... or C:/...),
      # which Codex on Windows writes into patches as is.
      case "$rel" in
        /* | [A-Za-z]:[\\/]*) abs="$rel" ;;
        *) abs="${PATCH_CWD%/}/$rel" ;;
      esac
      out=$(jq -n --arg tool "$PATCH_TOOL" --arg path "$abs" \
        '{tool_name: $tool, tool_input: {file_path: $path}}' \
        | bash "${BASH_SOURCE[0]}" 2>/dev/null)
      [[ -z "$out" ]] && continue
      msg=$(printf '%s' "$out" | jq -r '.systemMessage // empty' 2>/dev/null)
      [[ -n "$msg" ]] && PATCH_MSGS+=("$msg")
    done < <(printf '%s\n' "$PATCH" | awk '
      /^\*\*\* (Add|Update) File: / {
        if (pending != "") print pending
        sub(/^\*\*\* (Add|Update) File: /, ""); pending = $0; next
      }
      /^\*\*\* Move to: / { sub(/^\*\*\* Move to: /, ""); pending = $0; next }
      /^\*\*\* (Delete File: |End Patch)/ {
        if (pending != "") print pending
        pending = ""; next
      }
      END { if (pending != "") print pending }
    ' | awk '!seen[$0]++')
    if [[ ${#PATCH_MSGS[@]} -gt 0 ]]; then
      COMBINED=""
      for m in "${PATCH_MSGS[@]}"; do
        [[ -n "$COMBINED" ]] && COMBINED+=$'\n\n'
        COMBINED+="$m"
      done
      # No `decision: "block"` here. On a Codex PostToolUse, block replaces the
      # tool result with the reason, so the agent was told apply_patch had
      # failed when the file was written (live codex-cli 0.171.0 run); it may
      # then write the note a second time. additionalContext reaches the agent
      # without that, and systemMessage shows the warning to the user.
      printf '%s\n' "$COMBINED" >&2
      jq -n --arg msg "$COMBINED" '{
        systemMessage: $msg,
        hookSpecificOutput: {
          hookEventName: "PostToolUse",
          additionalContext: $msg
        }
      }' || strict_abort "jq failed to encode warning JSON."
    fi
    exit 0
  fi
fi

# Unparseable input, or input that names no tool, is not a write this hook was
# asked about: bail silently. A payload that names a tool but carries no path
# key this hook knows is host drift (a new editor, a renamed field): the matcher
# fired, so a write happened, and the hook could not check it. Say so once on
# stderr and exit 1 (non-blocking; the write stands) instead of exiting 0 and
# looking exactly like "not a vault file" (#171).
if [[ -z "$FILE" ]]; then
  if [[ "${OBSIDIAN_CHECK_NOTES_STRICT:-0}" == "1" ]]; then
    printf 'AI-first hook: could not parse file path from input payload.\n' >&2
    exit 2
  fi
  TOOL=$(printf '%s' "$INPUT" | jq -r '.tool_name // ""' 2>/dev/null)
  [[ -z "$TOOL" ]] && exit 0
  # Top-level scalar keys count too: a host that puts file_path beside
  # tool_name instead of inside tool_input should see that key named here,
  # not "none" (#171).
  KEYS=$(printf '%s' "$INPUT" | jq -r '[.tool_input, .args, (del(.tool_name) | to_entries | map(select(.value | type != "object")) | from_entries)] | map(select(type == "object")) | add // {} | keys | join(", ")' 2>/dev/null)
  printf 'AI-first hook: fired on %s but found no file path to check (payload keys: %s). The write was NOT validated.\n' "$TOOL" "${KEYS:-none}" >&2
  exit 1
fi
FILE=$(normalize_path "$FILE")
# Classification (the .md gate, the vault scope, the excluded folders) uses the
# comparison form; FILE itself stays the real path for reading the note.
FILE_KEY=$(path_key "$FILE")
[[ "$FILE_KEY" == *.md ]] || exit 0
[[ -f "$FILE" ]] || exit 0

# Only validate inside the configured vault. Environment wins; fall back to the
# documented config .env, because a plugin-marketplace install configures the
# vault there and never exports the variable - so an env-only check made this
# hook a silent no-op for exactly the installs that need it most. Same root
# cause as #160 (MCP server) and #124 (research toolkit); this is the third code
# path, swept when the hook turned out never to have been wired at all.
#
# Home for config and Claude Code state. On Windows shells (Git Bash, MSYS2,
# Cygwin) that is USERPROFILE, which is what Python's Path.home() and Claude
# Code resolve ~ to there; HOME can point at another drive (a corporate roaming
# home) and would split the config between the bash and Python halves.
# Elsewhere HOME is the home. Uses bash 3.2 features only.
# Inline copy of scripts/platform-home.sh on purpose: this file is copied by
# hand into other harnesses' hook systems and must stay standalone.
# tests/test_platform_home.py fails if the copies drift.
case "$(uname -s 2>/dev/null)" in
  MINGW*|MSYS*|CYGWIN*)
    OSB_WIN=1
    OSB_HOME="${USERPROFILE:-$HOME}"
    OSB_HOME="$(cygpath -u "$OSB_HOME" 2>/dev/null || printf '%s' "${OSB_HOME//\\//}")" ;;
  *) OSB_WIN=0; OSB_HOME="$HOME" ;;
esac
ENV_FILE="${OBSIDIAN_ENV_FILE:-$OSB_HOME/.config/obsidian-second-brain/.env}"
if [[ "$OSB_WIN" = 1 ]]; then ENV_FILE="${ENV_FILE//\\//}"; fi

# Last assignment of a key in the config .env, CR and surrounding quotes off.
env_value() {
  [[ -r "$ENV_FILE" ]] || return 0
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$ENV_FILE" \
    | tail -n 1 | tr -d '\r' | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

VAULT="${OBSIDIAN_VAULT_PATH:-}"
[[ -z "$VAULT" ]] && VAULT=$(env_value OBSIDIAN_VAULT_PATH)
[[ -z "$VAULT" ]] && exit 0

SKIP_RAW="${AI_FIRST_SKIP_CHECKS:-}"
[[ -z "$SKIP_RAW" ]] && SKIP_RAW=$(env_value AI_FIRST_SKIP_CHECKS)
SKIP_CHECKS=",$(printf '%s' "$SKIP_RAW" | tr -d '[:space:]'),"
ENABLE_RAW="${AI_FIRST_ENABLE_CHECKS:-}"
[[ -z "$ENABLE_RAW" ]] && ENABLE_RAW=$(env_value AI_FIRST_ENABLE_CHECKS)
ENABLE_CHECKS=",$(printf '%s' "$ENABLE_RAW" | tr -d '[:space:]'),"
VAULT=$(normalize_path "$VAULT")
VAULT="${VAULT%/}"
VAULT_KEY=$(path_key "$VAULT")
case "$FILE_KEY" in
  "$VAULT_KEY"/*) ;;
  *) exit 0 ;;
esac

# Skip non-first-class paths. On Windows shells the match is case-insensitive
# (nocasematch, bash 3.1+), as the filesystem is, so the mixed-case entries
# below keep matching the lowercased key; elsewhere the case is exact.
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) shopt -s nocasematch ;; esac
case "$FILE_KEY" in
  */raw/*|*/templates/*|*/_export/*|"$VAULT_KEY"/.obsidian/*|*/.git/*|*/.trash/*|*/.claude/*|*/.claude-memory/*|*/boards/*|*/Boards/*|*/Logs/*|"$VAULT_KEY"/logs/*|*/_CLAUDE.md|*/Home.md|*/index.md|*/log.md|*/catchup.md)
    exit 0 ;;
esac
shopt -u nocasematch

BASENAME=$(basename "$FILE")
WARNINGS=()

# Checks 5, 6 and 7 are Python. The interpreter is resolved once, by running it:
# `command -v python3` passes on the Windows Store stub, which runs nothing, so
# the three checks were skipped without a word and a note carrying an em-dash or
# an sk- key passed silently on every Windows install (#269).
EXPLICIT_PYTHON=""
PYTHON=""
if [[ -n "${OBSIDIAN_PYTHON:-}" ]] && "$OBSIDIAN_PYTHON" -c "import sys" >/dev/null 2>&1; then
  EXPLICIT_PYTHON="$OBSIDIAN_PYTHON"
else
  PYTHON=$(osb_python) || PYTHON=""
fi
if [[ -z "$EXPLICIT_PYTHON" && -z "$PYTHON" ]]; then
  printf 'AI-first hook: no working Python found (tried python3, python, py -3, uv run), so checks 5-7 (substitution characters, secrets, tag syntax) did NOT run on %s.\n' "$BASENAME" >&2
  [[ "${OBSIDIAN_CHECK_NOTES_STRICT:-0}" == "1" ]] && exit 2
fi

# A note saved with CRLF line endings (a Windows editor, git autocrlf) would fail
# every delimiter check below, because each line carries a trailing carriage
# return; the checks read a CR-free copy instead. A leading UTF-8 BOM (some
# Windows editors write one) breaks the first-line check the same way, so the
# copy drops it too (#295). BASENAME and the warnings still name the real file.
READ_FILE="$FILE"
HAS_BOM=0
[[ "$(head -c 3 "$FILE" 2>/dev/null | od -An -tx1 | tr -d ' \n')" == "efbbbf" ]] && HAS_BOM=1
if [[ "$HAS_BOM" == 1 ]] || grep -q $'\r' "$FILE" 2>/dev/null; then
  CR_FREE=$(mktemp "${TMPDIR:-/tmp}/ai-first.XXXXXX" 2>/dev/null) || strict_abort "failed to create temporary copy for $BASENAME."
  trap 'rm -f "$CR_FREE"' EXIT
  # A copy that failed halfway is not worth validating: silence beats a false
  # warning raised against the original.
  if [[ "$HAS_BOM" == 1 ]]; then
    tail -c +4 "$FILE" | tr -d '\r' > "$CR_FREE" || strict_abort "failed to strip BOM/CRLF for $BASENAME."
  else
    tr -d '\r' < "$FILE" > "$CR_FREE" || strict_abort "failed to strip CRLF for $BASENAME."
  fi
  READ_FILE="$CR_FREE"
fi

# ── Check 1: frontmatter delimiters ──────────────────────────────────────────
FIRST_LINE=$(head -1 "$READ_FILE")
if check_enabled 1 && [[ "$FIRST_LINE" != "---" ]]; then
  # Without frontmatter we can't run the other checks meaningfully - surface
  # this single warning and exit.
  emit_ai_first_warning "AI-first warning: $BASENAME has no frontmatter (expected --- on the first line). AI-first notes need date/type/tags/ai-first metadata."
fi

DELIMITER_COUNT=$(grep -c '^---$' "$READ_FILE")
if check_enabled 1 && [[ "$DELIMITER_COUNT" -lt 2 ]]; then
  WARNINGS+=("$BASENAME frontmatter is missing the closing --- delimiter.")
fi

# Extract frontmatter content (between the first and second --- lines)
FRONTMATTER=$(awk '/^---$/{c++; if (c==1) next; if (c==2) exit} c==1' "$READ_FILE")

# ── Check 2: tabs in frontmatter ─────────────────────────────────────────────
TAB_CHAR=$'\t'
if check_enabled 2 && printf '%s' "$FRONTMATTER" | grep -q "$TAB_CHAR"; then
  WARNINGS+=("$BASENAME frontmatter contains tab characters. YAML requires spaces only.")
fi

# ── Check 3: required AI-first frontmatter fields ────────────────────────────
has_field() {
  local key="$1"
  printf '%s\n' "$FRONTMATTER" | grep -qE "^${key}:"
}

if check_enabled 3; then
  has_field "date"  || WARNINGS+=("$BASENAME missing 'date:' in frontmatter.")
  has_field "type"  || WARNINGS+=("$BASENAME missing 'type:' in frontmatter.")
  has_field "tags"  || WARNINGS+=("$BASENAME missing 'tags:' in frontmatter.")

  if ! printf '%s\n' "$FRONTMATTER" | grep -qE '^ai-first:[[:space:]]*true[[:space:]]*$'; then
    WARNINGS+=("$BASENAME missing 'ai-first: true' in frontmatter.")
  fi
fi

# ── Check 4: 'For future agent' preamble in body ────────────────────────────
BODY=$(awk '/^---$/{c++; if (c<2) next; next} c>=2' "$READ_FILE")
# Two accepted spellings (ai-first-rules.md rule #2): the `## For future agent`
# heading every command writes, and the Obsidian callout form
# `> [!info]- For future agent` (any callout type, folded or not) a vault may
# prefer so a human sees the note content first (#237). Nothing else counts.
PREAMBLE_RE='^(##[[:space:]]+|>[[:space:]]*\[![A-Za-z][A-Za-z0-9_-]*\][-+]?[[:space:]]+)For future (agent|AI|Claude|Codex)[[:space:]]*$'
if check_enabled 4 && ! printf '%s\n' "$BODY" | grep -qE "$PREAMBLE_RE" ; then
  WARNINGS+=("$BASENAME missing '## For future agent' preamble (or its callout form '> [!info]- For future agent'; required by ai-first-rules.md rule #2).")
fi

# ── Check 5: non-ASCII substitution characters ───────────────────────────────
if check_enabled 5 && [[ -n "$EXPLICIT_PYTHON" || -n "$PYTHON" ]]; then
  # The Python scans read the real file: Python's text mode handles CRLF on its
  # own, and the mktemp path is a shell path (/tmp/...) that a native Windows
  # Python cannot open when the shell does not convert arguments, which would
  # have silently disabled these two checks.
  NON_ASCII_HITS=$(run_python - "$FILE" <<'PYEOF'
import re
import sys

# The ban exists because LLM output substitutes these for ASCII in ENGLISH
# prose: an em-dash where a hyphen belongs, curly quotes where straight ones
# do. Chinese, Japanese and Korean use the same codepoints as their ordinary
# punctuation - U+201C/U+201D are the standard Simplified Chinese quotation
# marks, a doubled U+2014 the standard dash, a doubled U+2026 the standard
# ellipsis - and rewriting those to ASCII is a typography error, not a fix
# (#271). So this set is skipped on a line whose own language decides it.
ASCII_CONTEXT = {
    '—': ('U+2014 em-dash',            ' - '),
    '–': ('U+2013 en-dash',            ' - '),
    '“': ('U+201C left double quote',  '"'),
    '”': ('U+201D right double quote', '"'),
    '‘': ('U+2018 left single quote',  "'"),
    '’': ('U+2019 right single quote', "'"),
    '…': ('U+2026 ellipsis',           '...'),
    # The math signs are ordinary running text in CJK prose, where `>=` would
    # be the worse rewrite (#296). In English prose they are still substitutions.
    '≥': ('U+2265 >=',                 '>='),
    '≤': ('U+2264 <=',                 '<='),
    '≠': ('U+2260 !=',                 '!='),
}

# Substitutions in every language: a non-breaking space is invisible damage
# wherever it lands.
ALWAYS = {
    ' ': ('U+00A0 non-breaking space', ' '),
}

# Han, kana, Hangul, and the CJK punctuation and fullwidth blocks. One of these
# on a line means the line's punctuation belongs to its own language, not to an
# English default. Line-level on purpose: a false negative on a mixed line
# costs one stray em-dash, a false positive costs the hook its credibility.
CJK_RE = re.compile(
    '[\u1100-\u11ff\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff'
    '\ua960-\ua97f\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]'
    '|[\U00020000-\U0002fa1f]'
)

# A wikilink target is a filename, so rewriting its dash breaks the link. Only
# a link that closes with ]] counts; its alias stays prose, and NBSP is flagged.
WIKILINK_TARGET_RE = re.compile(
    r'\[\[(?:(?!\[\[|\]\])[^|\n])*(?=(?:\|(?:(?!\[\[|\]\]).)*)?\]\])'
)

path = sys.argv[1]
seen = set()
try:
    with open(path, encoding='utf-8', errors='replace') as fh:
        for lineno, line in enumerate(fh, 1):
            prose = WIKILINK_TARGET_RE.sub('[[', line)
            banned = ALWAYS if CJK_RE.search(line) else {**ALWAYS, **ASCII_CONTEXT}
            for ch in line:
                if ch not in banned:
                    continue
                if ch not in ALWAYS and ch not in prose:
                    continue
                key = (lineno, ch)
                if key in seen:
                    continue
                seen.add(key)
                name, suggest = banned[ch]
                print(f"    line {lineno}: {name} -- try {suggest!r}")
except OSError:
    pass
PYEOF
  )
  if [[ -n "$NON_ASCII_HITS" ]]; then
    WARNINGS+=("$BASENAME contains banned non-ASCII substitution characters:")
    while IFS= read -r hit; do
      [[ -n "$hit" ]] && WARNINGS+=("$hit")
    done <<< "$NON_ASCII_HITS"
  fi
fi

# ── Check 6: secrets never belong in a vault note ────────────────────────────
# High-precision patterns only (a false positive here trains people to ignore
# the hook). Catches real key material, not the word "password" in prose.
if check_enabled 6 && [[ -n "$EXPLICIT_PYTHON" || -n "$PYTHON" ]]; then
  SECRET_HITS=$(run_python - "$FILE" <<'PYEOF'
import re
import sys

PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key block"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key id"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b"), "sk- API key"),
    (re.compile(r"\bghp_[A-Za-z0-9]{36}\b"), "GitHub personal token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"), "GitHub fine-grained token"),
    (re.compile(r"\bxox[bpars]-[A-Za-z0-9-]{10,}\b"), "Slack token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "Google API key"),
    (re.compile(r"(?i)\b(?:password|passwd)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]"), "quoted password assignment"),
]

path = sys.argv[1]
try:
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            for pat, label in PATTERNS:
                if pat.search(line):
                    print(f"    line {lineno}: looks like a {label} - secrets never belong in vault notes; keep them in the toolkit's config file (OBSIDIAN_ENV_FILE, or the platform default the README documents) or a password manager and reference them by NAME only")
                    break
except OSError:
    pass
PYEOF
  )
  if [[ -n "$SECRET_HITS" ]]; then
    WARNINGS+=("$BASENAME appears to contain secret material:")
    while IFS= read -r hit; do
      [[ -n "$hit" ]] && WARNINGS+=("$hit")
    done <<< "$SECRET_HITS"
  fi
fi

# ── Check 7: Obsidian tag syntax ─────────────────────────────────────────────
# Obsidian's rule: a tag may contain letters (any script), digits, `_`, `-` and
# `/` for nesting, and must contain at least one non-numeric character. `33`,
# `2.0`, `q3 2026` are all silently broken in the UI. Same rule as
# scripts/vault_health.py check_tag_syntax - keep the two in step.
if check_enabled 7 && [[ -n "$EXPLICIT_PYTHON" || -n "$PYTHON" ]]; then
  # The script arrives on stdin (python3 -), so the frontmatter goes in via the
  # environment - piping it would be swallowed by the heredoc.
  TAG_HITS=$(AI_FIRST_FRONTMATTER="$FRONTMATTER" run_python - <<'PYEOF'
import os
import re

ALLOWED = re.compile(r"^[\w/-]+$")   # \w is Unicode-aware: letters, digits, underscore
HAS_NON_DIGIT = re.compile(r"[^\d/]")


def tags_from(frontmatter: str):
    lines = frontmatter.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^tags:\s*(.*)$", line)
        if not m:
            continue
        rest = m.group(1).strip()
        if rest.startswith("["):
            inner = rest.strip("[]")
            for t in inner.split(","):
                t = t.strip().strip("'\"")
                if t:
                    yield t
        elif rest:
            yield rest.strip("'\"")
        else:
            for nxt in lines[i + 1:]:
                lm = re.match(r"^\s+-\s*(.+?)\s*$", nxt)
                if not lm:
                    break
                yield lm.group(1).strip().strip("'\"")
        return


def problem(tag: str):
    t = tag.lstrip("#")
    if not t:
        return "empty tag"
    if " " in t or "\t" in t:
        return "contains whitespace (Obsidian cannot render it) - use `-` between words"
    if "." in t:
        return "contains `.` (Obsidian cannot render it) - use `-` or spell it out"
    if not ALLOWED.match(t):
        return "contains characters outside letters/digits/_/-// (Obsidian cannot render it)"
    if not HAS_NON_DIGIT.search(t):
        return "is digits only (Obsidian renders it struck through) - prefix a word, e.g. `store-" + t + "`"
    return None


for tag in tags_from(os.environ.get("AI_FIRST_FRONTMATTER", "")):
    why = problem(tag)
    if why:
        print(f"    tag `{tag}` {why}")
PYEOF
  )
  if [[ -n "$TAG_HITS" ]]; then
    WARNINGS+=("$BASENAME has tags Obsidian will render broken (no error is ever shown for these):")
    while IFS= read -r hit; do
      [[ -n "$hit" ]] && WARNINGS+=("$hit")
    done <<< "$TAG_HITS"
  fi
fi

# ── Check 8 (opt-in): valid status enum for core status-bearing types ────────
# Bases views (Projects.base, Tasks.base), /obsidian-projects, and
# /obsidian-health filter on exact status tokens. A synonym such as
# `status: paused` on `type: project` drops the note from the filtered views.
# Runs only when a vault lists it in AI_FIRST_ENABLE_CHECKS: vaults with their
# own statuses would otherwise be warned on every write.
if check_opted_in 8 && check_enabled 8; then
  STATUS_HIT=$(printf '%s\n' "$FRONTMATTER" | awk '
    function clean_scalar(raw,    s, q, i) {
      sub(/^[[:space:]]+/, "", raw)
      if (raw == "") return ""
      q = substr(raw, 1, 1)
      if (q == "\"" || q == "\047") {
        s = substr(raw, 2)
        i = index(s, q)
        if (i > 0) return substr(s, 1, i - 1)
        return s
      }
      sub(/[[:space:]]+#.*$/, "", raw)
      sub(/[[:space:]]+$/, "", raw)
      return raw
    }
    /^type:[[:space:]]*/ && note_type == "" {
      sub(/^type:[[:space:]]*/, "")
      note_type = tolower(clean_scalar($0))
    }
    /^status:[[:space:]]*/ && !seen_status {
      seen_status = 1
      sub(/^status:[[:space:]]*/, "")
      note_status = clean_scalar($0)
    }
    END {
      if (note_type == "" || note_status == "" || index(note_status, "<%") > 0) exit 0
      allowed = ""
      if (note_type == "project") allowed = "active, planning, on-hold, blocked, stalled, idle, completed, archived"
      else if (note_type == "task") allowed = "in-progress, open, waiting, done, completed, cancelled"
      else if (note_type == "tool") allowed = "active, evaluating, retired"
      else if (note_type == "idea") allowed = "captured, exploring, graduated, shelved"
      else if (note_type == "adr") allowed = "proposed, accepted, superseded"
      else if (note_type == "conflict") allowed = "open, resolved"
      if (allowed == "") exit 0
      n = split(allowed, items, ", ")
      for (j = 1; j <= n; j++) {
        if (note_status == items[j]) exit 0
      }
      printf "invalid status \047%s\047 for type \047%s\047 (expected one of: %s).", note_status, note_type, allowed
    }
  ')
  if [[ -n "$STATUS_HIT" ]]; then
    WARNINGS+=("$BASENAME has $STATUS_HIT")
  fi
fi

# ── Emit warnings ────────────────────────────────────────────────────────────
if [[ ${#WARNINGS[@]} -gt 0 ]]; then
  MSG="AI-first warnings on ${BASENAME}:"$'\n'
  for w in "${WARNINGS[@]}"; do
    MSG+="  - ${w}"$'\n'
  done
  MSG+=$'\n'"See references/ai-first-rules.md for the full spec."
  emit_ai_first_warning "$MSG"
fi

exit 0
