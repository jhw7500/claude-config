"""Bounded, non-executing recognition of direct ``gh pr create`` commands."""

from dataclasses import dataclass, field, replace
from enum import Enum
import posixpath
import re

from . import shell_scan_floor


MAX_COMMAND_BYTES = 256 * 1024
MAX_TOKENS = 4096
MAX_RECURSION = 16
TARGET_ENV_NAMES = frozenset(
    {
        "GH_REPO",
        "GH_HOST",
        "GH_CONFIG_DIR",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_SYSTEM",
    }
)
_ENV_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?:\+)?=")
_SAFE_GIT_ENV_NAMES = frozenset(
    {
        "GIT_CURL_VERBOSE",
        "GIT_FLUSH",
        "GIT_OPTIONAL_LOCKS",
        "GIT_PAGER",
        "GIT_TERMINAL_PROMPT",
        "GIT_TRACE",
        "GIT_TRACE_PACKET",
        "GIT_TRACE_PERFORMANCE",
        "GIT_TRACE_SETUP",
    }
)
_TRUSTED_GH_EXECUTABLES = frozenset({"/usr/bin/gh"})
_TRUSTED_GIT_PATH_ASSIGNMENT = "PATH=/usr/bin:/bin"
_EXECUTION_WRAPPERS = frozenset(
    {
        "chrt",
        "ionice",
        "nice",
        "nohup",
        "setsid",
        "stdbuf",
        "sudo",
        "taskset",
        "timeout",
    }
)

_ALWAYS_AMBIGUOUS_FAILURES = {
    "ANSI_C_QUOTE",
    "BASE_OPTION",
    "BRACE_EXPANSION",
    "DYNAMIC_PR_ARGUMENT",
    "DYNAMIC_SHELL_SCRIPT",
    "ENV_SPLIT_STRING",
    "EXECUTABLE_UNTRUSTED",
    "PR_CREATE_ALIAS",
    "SHELL_STDIN_SCRIPT",
    "TARGET_BINDING",
    "TARGET_OVERRIDE",
    "UNKNOWN_LAUNCHER",
    "UNMODELED_EXPANSION",
    "UNSAFE_PR_CONTEXT",
}


class ScanKind(str, Enum):
    NO_MATCH = "no_match"
    PR_CREATE = "pr_create"
    AMBIGUOUS_CANDIDATE = "ambiguous_candidate"


@dataclass(frozen=True)
class ScanResult:
    kind: ScanKind
    reason: str | None = None


class ScanFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _ShellEnvironment:
    startup_file_unknown: bool = False
    trace_prompt_set: bool = False
    startup_xtrace: bool = False
    directory_unknown: bool = False


@dataclass
class _Budget:
    count: int = 0
    limited: bool = True
    has_function_definition: bool = False
    environment: _ShellEnvironment = _ShellEnvironment()

    def take(self) -> None:
        self.count += 1
        if self.limited and self.count > MAX_TOKENS:
            raise ScanFailure("TOKEN_LIMIT")

    def refund(self) -> None:
        self.count -= 1


@dataclass
class _Word:
    text: str
    quoted: bool = False
    dynamic: bool = False
    ansi_c: bool = False
    literal_ansi_escapes: bool = False
    assignment: bool = False
    shell_expansion: bool = False
    nested: list["_Context"] = field(default_factory=list)
    # What the body of a heredoc with this unquoted delimiter runs: bash
    # expands that body before the command reads it.
    heredoc_body: list["_Context"] = field(default_factory=list)
    # An unquoted brace group opened in the word and did not close in it.
    split_brace: bool = False
    # Expansion can remove this word or produce several arguments.
    may_expand_to_multiple_words: bool = False
    # The word's source is exactly `$?`, `$#`, `$$` or `$!` (#312).
    digit_parameter: bool = False
    # The text with _NAME_END after each unbraced expansion in double quotes and
    # in the place of each substitution there, or empty when the word has none:
    # the text alone reads `"$P"gh` as `$Pgh` and drops `$(...)`.
    named_text: str = ""
    name_ends: list[int] = field(default_factory=list)


@dataclass
class _Token:
    kind: str
    start: int
    end: int
    value: str = ""
    word: _Word | None = None
    role: str = "NORMAL"
    nested: "_Context | None" = None
    descriptor: str | None = None


@dataclass
class _Context:
    depth: int
    tokens: list[_Token] = field(default_factory=list)


_GH_VALUE_OPTIONS = {"--repo", "-R", "--hostname", "--config"}
_GH_FLAG_OPTIONS = {"--help", "--version"}
_PR_CONTENT_LONG_VALUE_OPTIONS = {
    "--assignee",
    "--body",
    "--body-file",
    "--label",
    "--milestone",
    "--project",
    "--recover",
    "--reviewer",
    "--template",
    "--title",
}
_PR_CONTENT_SHORT_VALUE_OPTIONS = set("abFlmprTt")
_PR_BOOLEAN_SHORT_OPTIONS = set("defw")
_ANSI_C_SIMPLE_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
}
_ENV_SPLIT_LONG_OPTION = "--split-string"
_ENV_LONG_OPTIONS = frozenset(
    {
        "--block-signal",
        "--chdir",
        "--debug",
        "--default-signal",
        "--help",
        "--ignore-environment",
        "--ignore-signal",
        "--list-signal-handling",
        "--null",
        _ENV_SPLIT_LONG_OPTION,
        "--unset",
        "--version",
    }
)
_ENV_LONG_VALUE_OPTIONS = {"--chdir", "--unset"}
_ENV_SHORT_FLAGS = frozenset("iv0")
_SHELLS = {
    "sh",
    "bash",
    "rbash",
    "dash",
    "ash",
    "zsh",
    "ksh",
    "mksh",
    "lksh",
    "oksh",
    "pdksh",
    "posh",
    "yash",
    "fish",
    "csh",
    "tcsh",
}
# The shells whose options _shell_option_action models, when named directly.
_MODELED_SHELLS = frozenset({"sh", "bash", "dash"})
# Multi-call binaries that run the applet their first word names.
_MULTI_CALL_BINARIES = frozenset({"busybox", "toybox"})
_SOURCE_COMMANDS = frozenset({"source", "."})
_DIRECTORY_MUTATORS = _SOURCE_COMMANDS | {"cd", "pushd", "popd", "eval"}
# Issue #321: in a non-interactive bash 5.1.16 these builtins run code the gate
# cannot read. `fc` runs a history line (`history -s` stores one); with one of
# its listed options, `mapfile` (and `readarray`) or `compgen` runs a command
# string (`-C`), `compgen` expands a word list (`-W`), and `hash` makes a name run
# a path (`-p`).
_HISTORY_RUNNERS = frozenset({"fc"})
_CODE_OPTION_BUILTINS = {"mapfile": "C", "readarray": "C", "compgen": "CW", "hash": "p"}
_ISOLATED_COMMAND_OPERATORS = frozenset({"|", "&"})
# Options with which a shell only prints and exits.
_SHELL_EXIT_OPTIONS = frozenset({"--help", "--version"})
_SHELL_LONG_VALUE_OPTIONS = {"--init-file", "--rcfile"}
_SHELL_CONTROL_PREFIXES = {
    "!",
    "{",
    "do",
    "elif",
    "else",
    "for",
    "if",
    "select",
    "then",
    "until",
    "while",
}
# Bash in its default mode expands an alias on a reserved word where a command
# starts before it reads the word as reserved (bash 5.1.16 does so for each of
# these, and for `fi` and `done` where they close their compound command; POSIX
# mode for none). An alias such as `alias do='do gh'` keeps the word's syntax
# and makes the words after it gh's arguments (#318).
_ALIASABLE_PREFIXES = frozenset(
    {
        "!",
        "case",
        "coproc",
        "do",
        "done",
        "elif",
        "else",
        "esac",
        "fi",
        "for",
        "function",
        "if",
        "in",
        "select",
        "then",
        "time",
        "until",
        "while",
        "{",
        "}",
        "[[",
        "]]",
    }
)
_TIME_FLAGS = {
    "-a",
    "--append",
    "-p",
    "--portability",
    "-q",
    "--quiet",
    "-v",
    "--verbose",
}
_TIME_VALUE_OPTIONS = {"-f", "--format", "-o", "--output"}
_SHELL_OPERATORS = ("&&", "||", ";", "|", "&")
_SHELL_REDIRECTIONS = (
    "&>>",
    "&>",
    "<<<",
    "<<-",
    "<<",
    ">>",
    "<&",
    ">&",
    "<>",
    ">|",
    "<",
    ">",
)


# Every command the scanner refused before this file changed for #294 stays
# refused: shell_scan_floor.py keeps that scanner (d12f61d) byte for byte, and it
# judges each command too. Its verdict is the floor of this one, so a route this
# file models more precisely cannot drop a refusal it used to make. One gate call
# site lets no_match through and another lets only pr_create through, so a
# verdict passes only when both scanners give it; any disagreement is refused.
# The gate asks them only about a command whose text shows a PR creation
# (gate.py, #312); any other command passes whatever they would say.
# The floor changes only by copying a merged revision of this file byte for
# byte, with the digest pinned in tests/pre_pr_tribunal/test_shell_scan.py.
_CD_SPLIT_REASON = "UNSAFE_PR_CONTEXT"


def scan_pr_create(command: str, *, expected_base: str | None = None) -> ScanResult:
    try:
        own = _scan_own(command, expected_base=expected_base)
        floor = _floor_verdict(command, expected_base)
        if own.kind is floor.kind and own.kind is not ScanKind.AMBIGUOUS_CANDIDATE:
            return own
        refusals = [
            result
            for result in (own, floor)
            if result.kind is ScanKind.AMBIGUOUS_CANDIDATE
        ]
        if not refusals:
            return ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "SCAN_DISAGREEMENT")
        # Only UNSAFE_PR_CONTEXT lets the gate retry the rest of a `cd <abs> &&`
        # command, so any other refusal reason wins.
        for result in refusals:
            if result.reason != _CD_SPLIT_REASON:
                return result
        return refusals[0]
    except Exception:
        # Both scanners must finish before either allow verdict can be used.
        return ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "SCAN_FAILURE")


def _floor_verdict(command: str, expected_base: str | None) -> ScanResult:
    result = shell_scan_floor.scan_pr_create(command, expected_base=expected_base)
    return ScanResult(ScanKind(result.kind.value), result.reason)


def _scan_own(command: str, *, expected_base: str | None = None) -> ScanResult:
    if not isinstance(command, str) or "\x00" in command:
        return ScanResult(ScanKind.NO_MATCH)
    if expected_base is not None and (
        not isinstance(expected_base, str) or not expected_base
    ):
        return ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "TARGET_BINDING")
    try:
        if len(command.encode("utf-8", "surrogatepass")) > MAX_COMMAND_BYTES:
            candidate_hint = _has_unquoted_candidate_hint(command)
            kind = ScanKind.AMBIGUOUS_CANDIDATE if candidate_hint else ScanKind.NO_MATCH
            return ScanResult(kind, "COMMAND_LIMIT")
        return _scan_context(command, depth=0, expected_base=expected_base)
    except (RecursionError, ScanFailure) as error:
        code = "RECURSION_LIMIT" if isinstance(error, RecursionError) else error.code
        if code in _ALWAYS_AMBIGUOUS_FAILURES:
            return ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, code)
        candidate_hint = _has_unquoted_candidate_hint(command)
        kind = ScanKind.AMBIGUOUS_CANDIDATE if candidate_hint else ScanKind.NO_MATCH
        return ScanResult(kind, code)
    finally:
        _clear_scan_caches()


# A `${...}` or `$[...]` is read only when it is simple: bash then ends it at
# its first `}` or `]` too, and it stays inside the word. Anything else refuses
# the command instead of modeling bash's grammar for it: quotes, escapes,
# backticks, nested braces or substitutions, `@` transforms such as `${x@P}`
# that run code, a leading blank or `|` (a bash 5.3 command substitution), a
# line continuation after `$`, and, outside double quotes, a blank or a shell
# operator. Brackets must pair up inside `${...}`: bash runs a subscript
# `${name[` to its matching `]`, past a `}`.
_NAME_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_"
)
_SIMPLE_PARAMETER_CHARS = _NAME_CHARS | frozenset(":#%/=+-.,*?!^~[]@")
_SIMPLE_ARITHMETIC_CHARS = _NAME_CHARS | frozenset("+-*/%<>=!&|^~,.")
_DOUBLE_QUOTED_EXTRA_CHARS = frozenset(" \t;|&<>()")
_PARAMETER_SPECIALS = frozenset("?$!#*@-")


_ARRAY_ALL_ELEMENTS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\[@\]")


def _previous_logical_character(command: str, index: int) -> str:
    """The character before index once bash has removed each backslash-newline (#321)."""
    while command[index - 2 : index] == "\\\n":
        index -= 2
    return command[index - 1 : index]


def _names_code_option(text: str, letters: str) -> bool:
    """An option word that holds one of letters, alone or among others (#321)."""
    return text.startswith("-") and any(letter in text[1:] for letter in letters)


def _runs_code_through_option(name: str, words: list[_Word]) -> bool:
    letters = _CODE_OPTION_BUILTINS.get(name)
    return letters is not None and any(
        word.dynamic or word.shell_expansion or _names_code_option(word.text, letters)
        for word in words
    )


def _starts_field_splitting_expansion(text: str, dollar: int) -> bool:
    following = text[dollar + 1 : dollar + 2]
    return following in _NAME_CHARS or following in _PARAMETER_SPECIALS or following in {"{", "["}


def _quoted_parameter_expands_to_multiple_words(
    text: str, dollar: int, region_end: int | None
) -> bool:
    following = text[dollar + 1 : dollar + 2]
    if following == "@":
        return True
    if following != "{" or region_end is None:
        return False
    parameter = text[dollar + 2 : region_end - 1]
    # Positional lists, indirect parameters and array elements may supply argv.
    return parameter.startswith(("@", "!")) or _ARRAY_ALL_ELEMENTS.match(parameter) is not None


def _is_simple_region(content: str, opening: str, quoted: bool) -> bool:
    if opening == "{" and content[:1] in {" ", "\t", "|"}:
        return False
    allowed = _SIMPLE_PARAMETER_CHARS if opening == "{" else _SIMPLE_ARITHMETIC_CHARS
    if quoted:
        allowed = allowed | _DOUBLE_QUOTED_EXTRA_CHARS
    depth = 0
    for position, char in enumerate(content):
        if char == "$":
            if content[position + 1 : position + 2] not in _NAME_CHARS:
                return False
        elif char == "@":
            subscript = (
                content[position - 1 : position] == "["
                and content[position + 1 : position + 2] == "]"
            )
            if not subscript and content[:position] not in {"", "#", "!"}:
                return False
        elif char not in allowed:
            return False
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _dollar_region_end(command: str, index: int, *, quoted: bool) -> int | None:
    """Return the end of a simple region opened by the `$` at ``index``.

    ``None`` means the `$` opens no `${...}` or `$[...]`. An unmodeled region
    raises ``UNMODELED_EXPANSION``.
    """
    following = command[index + 1 : index + 2]
    if following == "\\" and command[index + 2 : index + 3] == "\n":
        raise ScanFailure("UNMODELED_EXPANSION")
    if following not in {"{", "["}:
        return None
    closing = command.find("}" if following == "{" else "]", index + 2)
    if closing < 0 or not _is_simple_region(
        command[index + 2 : closing], following, quoted
    ):
        raise ScanFailure("UNMODELED_EXPANSION")
    return closing + 1


# Stands after an unbraced expansion in _Word.named_text, and for a substitution.
_NAME_END = "\0"
_UNBRACED_EXPANSION = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])")
_UNKNOWN_VALUE = re.compile(_UNBRACED_EXPANSION.pattern + r"\0?|\0")


def _note_name_end(ends: list[int], length: int, command: str, index: int) -> None:
    """Record where the expansion at ``index`` ends, counted in the word's
    pieces: each of its characters becomes one piece."""
    expansion = _UNBRACED_EXPANSION.match(command, index)
    if expansion is not None:
        ends.append(length + expansion.end() - index)


def _text_with_name_ends(pieces: list[str], ends: list[int]) -> str:
    if not ends:
        return ""
    marked: list[str] = []
    start = 0
    for end in ends:
        marked += pieces[start:end]
        marked.append(_NAME_END)
        start = end
    return "".join(marked + pieces[start:])


_BACKQUOTE_BOUNDARY = re.compile(r"\\[\\$`]|`")
_FUNCTION_HEADER = re.compile(
    r"(?:[A-Za-z_][\w.-]*[ \t]*\([ \t]*\)|"
    r"function[ \t]+[A-Za-z_][\w.-]*(?:[ \t]*\([ \t]*\))?)(?=[ \t\n]*[({])",
    re.ASCII,
)
_ARITHMETIC_LITERAL = re.compile(r"\[[0-9]+\]")
_ARITHMETIC_BOUNDARY = re.compile(r"""[()[\]$`\\]""")


def _arithmetic_literal_end(command: str, start: int) -> int:
    char = command[start]
    if char == "[":
        match = _ARITHMETIC_LITERAL.match(command, start)
        if match is not None:
            return match.end()
    else:
        end = command.find(char, start + 1)
        if end >= 0 and _ARITHMETIC_BOUNDARY.search(command, start + 1, end) is None:
            return end + 1
    # Arithmetic expansion can evaluate array subscripts and expand tokens
    # within quotes. Treat those boundaries as unknown when we cannot model them.
    raise ScanFailure("UNMODELED_EXPANSION")


def _unquoted_case(text: str, *, quoted: bool, dynamic: bool) -> bool:
    return text == "case" and not quoted and not dynamic


def _ends_with_line_continuation(line: str) -> bool:
    """Whether an odd run of backslashes ends the line, joining it with the
    next one."""
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


class _Parser:
    def __init__(
        self,
        command: str,
        budget: _Budget,
        *,
        tolerant: bool = False,
    ) -> None:
        self.command = command
        self.length = len(command)
        self.index = 0
        self.budget = budget
        self.tolerant = tolerant
        # The terminator and pending heredocs of every group being parsed,
        # outermost first. bash keeps a heredoc pending across a `( )`
        # subshell, while this parser reads each group on its own, so a body
        # read across a group boundary is refused.
        self.groups: list[tuple[str | None, list[tuple[str, bool, _Word | None]]]] = []

    def parse(self, depth: int, terminator: str | None = None) -> _Context:
        heredocs: list[tuple[str, bool, _Word | None]] = []
        self.groups.append((terminator, heredocs))
        try:
            return self._parse_group(depth, terminator, heredocs)
        finally:
            self.groups.pop()

    def _parse_group(
        self,
        depth: int,
        terminator: str | None,
        heredocs: list[tuple[str, bool, _Word | None]],
    ) -> _Context:
        if not self.tolerant and depth > MAX_RECURSION:
            raise ScanFailure("RECURSION_LIMIT")
        context = _Context(depth)

        while self.index < self.length:
            char = self.command[self.index]
            if terminator is not None and char == terminator:
                # bash would read the body after the group closes.
                if heredocs:
                    raise ScanFailure("UNMODELED_EXPANSION")
                self.index += 1
                return context
            if char in " \t":
                self.index += 1
                continue
            if char == "\\" and self._peek(1) == "\n":
                self.index += 2
                continue
            if char == "#":
                newline = self.command.find("\n", self.index)
                self.index = self.length if newline < 0 else newline
                continue
            if char == "\n":
                # bash would read an outer group's pending body here.
                if any(pending for _, pending in self.groups[:-1]):
                    raise ScanFailure("UNMODELED_EXPANSION")
                self._add(context, _Token("OP", self.index, self.index + 1, "\n"))
                self.index += 1
                if heredocs:
                    self._consume_heredocs(heredocs, depth, terminator)
                    heredocs.clear()
                continue
            if char == ")":
                if self.tolerant:
                    self._add(context, _Token("OP", self.index, self.index + 1, ";"))
                    self.index += 1
                    continue
                raise ScanFailure("PARSE_ERROR")
            if char == "(":
                if self._peek(1) == "(":
                    start = self.index
                    self.index += 2
                    word = _Word("arithmetic", dynamic=True)
                    word.nested.extend(self._parse_arithmetic(depth))
                    self._add(
                        context,
                        _Token("WORD", start, self.index, word=word, role="ARITHMETIC"),
                    )
                    continue
                if context.tokens and context.tokens[-1].kind not in {"OP", "NESTED"}:
                    if not self.tolerant:
                        # A `(` after a word (a function definition, an extglob,
                        # an array assignment) inside a group. `<(` and `>(`
                        # stay parse errors that the hint reads.
                        if self.command[self.index - 1] not in "<>" and any(
                            group == ")" for group, _ in self.groups
                        ):
                            raise ScanFailure("UNMODELED_EXPANSION")
                        raise ScanFailure("PARSE_ERROR")
                start = self.index
                self.index += 1
                nested = self.parse(depth + 1, ")")
                self._add(
                    context,
                    _Token("NESTED", start, self.index, nested=nested),
                )
                continue
            redirection = self._redirection()
            if redirection is not None:
                self._parse_redirection(
                    context, heredocs, redirection, depth, terminator
                )
                continue
            operator = self._operator()
            if operator is not None:
                start = self.index
                self.index += len(operator)
                self._add(context, _Token("OP", start, self.index, operator))
                continue

            if (
                (not context.tokens or context.tokens[-1].kind == "OP")
                and _FUNCTION_HEADER.match(self.command, self.index) is not None
            ):
                self.budget.has_function_definition = True
            word, start, end = self._parse_word(depth, terminator)
            self._add(context, _Token("WORD", start, end, word=word))

        if heredocs and not self.tolerant:
            raise ScanFailure("PARSE_ERROR")
        if terminator is not None and not self.tolerant:
            raise ScanFailure("PARSE_ERROR")
        return context

    def _parse_word(
        self, depth: int, terminator: str | None = None
    ) -> tuple[_Word, int, int]:
        start = self.index
        pieces: list[str] = []
        word = _Word("")
        assignment_prefix_valid = True
        literal_escape = False
        ansi_escapes = False
        glob_bracket_open = False
        groups = 0
        while self.index < self.length:
            char = self.command[self.index]
            if terminator is not None and char == terminator:
                break
            if char in " \t\n;<>()|&":
                break
            if char == "\\":
                if self.index + 1 >= self.length:
                    if not self.tolerant:
                        raise ScanFailure("PARSE_ERROR")
                    self.index += 1
                    break
                escaped = self.command[self.index + 1]
                self.index += 2
                if escaped != "\n":
                    literal_escape = True
                    if not word.assignment:
                        assignment_prefix_valid = False
                    pieces.append(escaped)
                continue
            if char == "$" and self._peek(1) == "'":
                if not word.assignment:
                    assignment_prefix_valid = False
                word.quoted = True
                word.ansi_c = True
                ansi_escapes |= self._parse_ansi_c_quoted(word, pieces)
                continue
            if char == "'":
                if not word.assignment:
                    assignment_prefix_valid = False
                word.quoted = True
                self.index += 1
                closing = self.command.find("'", self.index)
                if closing < 0:
                    pieces.append(self.command[self.index :])
                    self.index = self.length
                    if not self.tolerant:
                        raise ScanFailure("PARSE_ERROR")
                    break
                pieces.append(self.command[self.index : closing])
                self.index = closing + 1
                continue
            if char == '"':
                if not word.assignment:
                    assignment_prefix_valid = False
                word.quoted = True
                self.index += 1
                self._parse_double_quoted(word, pieces, depth)
                continue
            if char == "$" and self.command.startswith("$((", self.index):
                word.dynamic = word.may_expand_to_multiple_words = True
                self.index += 3
                word.nested.extend(self._parse_arithmetic(depth))
                continue
            if char == "$" and self._peek(1) == "(":
                if not word.assignment:
                    assignment_prefix_valid = False
                word.dynamic = word.may_expand_to_multiple_words = True
                self.index += 2
                word.nested.append(self.parse(depth + 1, ")"))
                continue
            if char == "`":
                if not word.assignment:
                    assignment_prefix_valid = False
                word.dynamic = word.may_expand_to_multiple_words = True
                word.nested.append(self._parse_backquote(depth))
                continue
            if char == "$":
                if not word.assignment:
                    assignment_prefix_valid = False
                word.dynamic = True
                word.may_expand_to_multiple_words |= _starts_field_splitting_expansion(
                    self.command, self.index
                )
                end = _dollar_region_end(self.command, self.index, quoted=False)
                if end is not None:
                    word.shell_expansion = True
                    pieces.append(self.command[self.index : end])
                    self.index = end
                    continue
            if char == "~" and (
                self.index == start
                or word.assignment
                and _previous_logical_character(self.command, self.index) in ("=", ":")
            ):
                # Issue #317: bash replaces a tilde prefix at the start of a word,
                # or after the `=` or a `:` of an assignment-shaped word, with
                # $HOME, $OLDPWD, $PWD or a home directory: one word of a value
                # the command can set. A backslash-newline between them is
                # removed before words are split (#321).
                word.dynamic = word.shell_expansion = True
            if char in "?*+@!" and self._peek(1) == "(":
                raise ScanFailure("UNMODELED_EXPANSION")
            if char in "*?[{}":
                word.shell_expansion = True
            if char in "*?" or (char == "]" and glob_bracket_open):
                word.may_expand_to_multiple_words = True
            glob_bracket_open |= char == "["
            if char == "{":
                groups += 1
            elif char == "}" and groups:
                groups -= 1
            if (
                char == "="
                and not word.assignment
                and assignment_prefix_valid
                and not word.dynamic
                and re.fullmatch(
                    r"[A-Za-z_][A-Za-z0-9_]*\+?", "".join(pieces)
                )
            ):
                word.assignment = True
            pieces.append(char)
            self.index += 1
        word.text = "".join(pieces)
        word.named_text = _text_with_name_ends(pieces, word.name_ends)
        if ansi_escapes:
            word.literal_ansi_escapes = not word.dynamic
            # The other word consumers still treat escaped ANSI-C arguments
            # conservatively, even when their characters could be decoded.
            word.dynamic = True
        if (
            not self.tolerant
            and _unquoted_case(
                word.text, quoted=word.quoted or literal_escape, dynamic=word.dynamic
            )
            and any(group == ")" for group, _ in self.groups)
        ):
            # A case pattern can change which parenthesis closes the group.
            raise ScanFailure("UNMODELED_EXPANSION")
        # A lone `{` is a reserved word.
        word.split_brace = groups > 0 and word.text != "{"
        # The source, not the text: arithmetic expansion leaves no text.
        word.digit_parameter = self.command[start : self.index] in _DIGIT_PARAMETERS
        return word, start, self.index

    def _parse_backquote(self, depth: int, *, allow_unclosed: bool = False) -> _Context:
        start = self.index + 1
        boundary = _BACKQUOTE_BOUNDARY.search(self.command, start)
        if boundary is None:
            if not allow_unclosed:
                raise ScanFailure("PARSE_ERROR")
            end = self.length
            next_index = end
        elif boundary[0] != "`":
            # Legacy escapes can alter the command before its own lexer sees it.
            raise ScanFailure("UNMODELED_EXPANSION")
        else:
            end = boundary.start()
            next_index = boundary.end()
        parser = _Parser(self.command[start:end], self.budget, tolerant=self.tolerant)
        parser.groups = [*self.groups, ("`", [])]
        self.index = next_index
        # The outer delimiter applies even if it cuts off an inner quoted word.
        try:
            return parser.parse(depth + 1)
        except ScanFailure as error:
            if error.code == "PARSE_ERROR":
                raise ScanFailure("UNMODELED_EXPANSION") from error
            raise

    def _parse_ansi_c_quoted(self, word: _Word, pieces: list[str]) -> bool:
        literal_escapes = False
        self.index += 2
        while self.index < self.length:
            char = self.command[self.index]
            if char == "'":
                self.index += 1
                return literal_escapes
            if char == "\\":
                self.index += 1
                if self.index >= self.length:
                    word.dynamic = True
                    break
                escape = self.command[self.index]
                if escape in _ANSI_C_SIMPLE_ESCAPES:
                    literal_escapes = True
                    pieces.append(_ANSI_C_SIMPLE_ESCAPES[escape])
                    self.index += 1
                    continue
                word.dynamic = True
                if escape == "\n":
                    self.index += 1
                    continue
                if escape in {"x", "u", "U"}:
                    limit = {"x": 2, "u": 4, "U": 8}[escape]
                    start = self.index + 1
                    end = start
                    while (
                        end < self.length
                        and end - start < limit
                        and self.command[end] in "0123456789abcdefABCDEF"
                    ):
                        end += 1
                    if end == start:
                        pieces.extend(("\\", escape))
                        self.index += 1
                        continue
                    try:
                        pieces.append(chr(int(self.command[start:end], 16)))
                    except ValueError:
                        pieces.append("\ufffd")
                    self.index = end
                    continue
                if escape in "01234567":
                    start = self.index
                    end = start
                    while (
                        end < self.length
                        and end - start < 3
                        and self.command[end] in "01234567"
                    ):
                        end += 1
                    pieces.append(chr(int(self.command[start:end], 8)))
                    self.index = end
                    continue
                if escape == "c" and self.index + 1 < self.length:
                    controlled = self.command[self.index + 1]
                    pieces.append(chr(ord(controlled.upper()) & 0x1F))
                    self.index += 2
                    continue
                pieces.extend(("\\", escape))
                self.index += 1
                continue
            pieces.append(char)
            self.index += 1
        if not self.tolerant:
            raise ScanFailure("PARSE_ERROR")
        word.dynamic |= literal_escapes
        return False

    def _parse_double_quoted(
        self, word: _Word, pieces: list[str], depth: int, *, heredoc: bool = False
    ) -> None:
        while self.index < self.length:
            char = self.command[self.index]
            if char == '"' and not heredoc:
                self.index += 1
                return
            if char == "\\":
                following = self._peek(1)
                if following in {"$", "`", "\\"} or (following == '"' and not heredoc):
                    pieces.append(following)
                    self.index += 2
                    continue
                if following == "\n":
                    self.index += 2
                    continue
                pieces.append("\\")
                self.index += 1
                continue
            if char == "$" and self.command.startswith("$((", self.index):
                word.dynamic = True
                self.index += 3
                word.nested.extend(self._parse_arithmetic(depth))
                continue
            if char == "$" and self._peek(1) == "(":
                word.dynamic = True
                word.name_ends.append(len(pieces))
                self.index += 2
                word.nested.append(self.parse(depth + 1, ")"))
                continue
            if char == "`":
                word.dynamic = True
                word.name_ends.append(len(pieces))
                word.nested.append(self._parse_backquote(depth))
                continue
            if char == "$":
                word.dynamic = True
                end = _dollar_region_end(self.command, self.index, quoted=True)
                if not heredoc:
                    word.may_expand_to_multiple_words |= _quoted_parameter_expands_to_multiple_words(
                        self.command, self.index, end
                    )
                if end is not None:
                    pieces.append(self.command[self.index : end])
                    self.index = end
                    continue
                _note_name_end(word.name_ends, len(pieces), self.command, self.index)
            pieces.append(char)
            self.index += 1
        if heredoc:
            return
        if not self.tolerant:
            raise ScanFailure("PARSE_ERROR")

    def _parse_arithmetic(self, depth: int) -> list[_Context]:
        nested: list[_Context] = []
        parentheses = 2
        # The count before each `((` opened. bash reads a `((` whose inner `)`
        # is not followed by `)` as a subshell or a command substitution.
        opens = [0]
        while self.index < self.length:
            char = self.command[self.index]
            if char == "\\":
                self.index += min(2, self.length - self.index)
                continue
            if char in {"'", '"', "["}:
                self.index = _arithmetic_literal_end(self.command, self.index)
                continue
            if char == "$" and self.command.startswith("$((", self.index):
                opens.append(parentheses)
                parentheses += 2
                self.index += 3
                continue
            if char == "$" and self._peek(1) == "(":
                self.index += 2
                nested.append(self.parse(depth + 1, ")"))
                continue
            if char == "`":
                nested.append(self._parse_backquote(depth))
                continue
            if char == "$":
                end = _dollar_region_end(self.command, self.index, quoted=False)
                if end is not None:
                    self.index = end
                    continue
            if char == "(":
                parentheses += 1
            elif char == ")":
                parentheses -= 1
                if (
                    not self.tolerant
                    and parentheses == opens[-1] + 1
                    and self._peek(1) != ")"
                ):
                    raise ScanFailure("UNMODELED_EXPANSION")
                if parentheses == opens[-1]:
                    opens.pop()
                if parentheses == 0:
                    self.index += 1
                    return nested
            self.index += 1
        if not self.tolerant:
            raise ScanFailure("PARSE_ERROR")
        return nested

    def _parse_redirection(
        self,
        context: _Context,
        heredocs: list[tuple[str, bool, _Word | None]],
        operator: str,
        depth: int,
        terminator: str | None,
    ) -> None:
        start = self.index
        descriptor = None
        if (
            context.tokens
            and context.tokens[-1].kind == "WORD"
            and context.tokens[-1].end == start
            and context.tokens[-1].word is not None
            and context.tokens[-1].role == "NORMAL"
        ):
            spelling = self.command[context.tokens[-1].start:start].replace("\\\n", "")
            if spelling.isascii() and spelling.isdigit():
                descriptor = spelling.lstrip("0") or "0"
                context.tokens.pop()
                self.budget.refund()
        self.index += len(operator)
        # bash ends a backtick substitution at its first backtick, even one
        # inside a heredoc body, so a heredoc inside backticks is refused.
        if operator in {"<<", "<<-"} and any(
            group_terminator == "`" for group_terminator, _ in self.groups
        ):
            raise ScanFailure("UNMODELED_EXPANSION")
        self._add(
            context, _Token("REDIR", start, self.index, operator, descriptor=descriptor)
        )
        while self.index < self.length and self.command[self.index] in " \t":
            self.index += 1
        if (
            self.index >= self.length
            or self.command[self.index] == "\n"
            or self.command[self.index] == "#"
        ):
            if not self.tolerant:
                raise ScanFailure("PARSE_ERROR")
            return
        word, word_start, word_end = self._parse_word(depth, terminator)
        role = "HEREDOC" if operator in {"<<", "<<-"} else "REDIR"
        self._add(
            context,
            _Token("WORD", word_start, word_end, word=word, role=role),
        )
        if role == "HEREDOC":
            # Any quoting of the delimiter, a backslash included, keeps bash
            # from expanding the body.
            raw = self.command[word_start:word_end]
            # bash does not expand the delimiter, and with a leading tab `<<-`
            # compares lines before and after stripping; such a delimiter is
            # refused rather than modeled.
            if (
                "$" in raw
                or "`" in raw
                or "\n" in word.text
                or (operator == "<<-" and word.text.startswith("\t"))
            ):
                raise ScanFailure("UNMODELED_EXPANSION")
            expands = not any(char in raw for char in "'\"\\")
            heredocs.append((word.text, operator == "<<-", word if expands else None))

    def _consume_heredocs(
        self,
        heredocs: list[tuple[str, bool, _Word | None]],
        depth: int,
        terminator: str | None,
    ) -> None:
        for delimiter, strip_tabs, body_word in heredocs:
            body: list[str] = []
            while self.index <= self.length:
                newline = self.command.find("\n", self.index)
                end = self.length if newline < 0 else newline
                line = self.command[self.index : end]
                compared = line.lstrip("\t") if strip_tabs else line
                if compared == delimiter:
                    self.index = end if newline < 0 else end + 1
                    break
                # Inside a substitution bash also ends the body at the delimiter
                # followed by the closing character; with an unquoted delimiter
                # it joins a line ending in a backslash with the next before
                # comparing. Both are refused rather than modeled.
                if terminator is not None and compared.startswith(delimiter):
                    raise ScanFailure("UNMODELED_EXPANSION")
                if body_word is not None and _ends_with_line_continuation(line):
                    raise ScanFailure("UNMODELED_EXPANSION")
                body.append(compared + "\n")
                if newline < 0:
                    self.index = self.length
                    if not self.tolerant:
                        raise ScanFailure("PARSE_ERROR")
                    break
                self.index = newline + 1
            if body_word is not None:
                parser = _Parser("".join(body), self.budget, tolerant=self.tolerant)
                body_word.heredoc_body.extend(parser._parse_heredoc_body(depth))

    def _parse_heredoc_body(self, depth: int) -> list[_Context]:
        # bash reads the body up to its delimiter line first, then expands it
        # as it would a double-quoted word in which `"` is an ordinary character.
        word = _Word("")
        self._parse_double_quoted(word, [], depth, heredoc=True)
        return word.nested

    def _operator(self) -> str | None:
        for operator in _SHELL_OPERATORS:
            if self.command.startswith(operator, self.index):
                return operator
        return None

    def _redirection(self) -> str | None:
        for operator in _SHELL_REDIRECTIONS:
            if self.command.startswith(operator, self.index):
                return operator
        return None

    def _peek(self, offset: int) -> str:
        index = self.index + offset
        return "" if index >= self.length else self.command[index]

    def _add(self, context: _Context, token: _Token) -> None:
        self.budget.take()
        context.tokens.append(token)


def _scan_context(
    command: str, depth: int, expected_base: str | None = None
) -> ScanResult:
    budget = _Budget(environment=_shell_environment(command))
    context = _Parser(command, budget).parse(depth)
    _settle_literal_references(command, context)
    if _scan_parsed_context(context, budget, expected_base, inherited_stdin=False):
        return ScanResult(ScanKind.PR_CREATE)
    if budget.has_function_definition and _has_unquoted_candidate_hint(command):
        raise ScanFailure("UNMODELED_EXPANSION")
    return ScanResult(ScanKind.NO_MATCH)


def _scan_parsed_context(
    context: _Context,
    budget: _Budget,
    expected_base: str | None = None,
    *,
    inherited_stdin: bool,
) -> bool:
    has_nested_execution = False
    segment_count = 0
    segment: list[_Token] = []
    piped = False
    candidate: list[_Token] | None = None
    first_segment_error: RecursionError | ScanFailure | None = None
    environment = budget.environment
    try:
        for token in context.tokens + [_Token("OP", -1, -1, ";")]:
            fed = inherited_stdin or piped
            if token.kind == "NESTED" and token.nested is not None:
                children = (token.nested,)
            elif token.kind == "WORD" and token.word is not None:
                children = (
                    token.word.heredoc_body if token.role == "HEREDOC" else token.word.nested
                )
            else:
                children = ()
            for child in children:
                has_nested_execution = True
                if _scan_parsed_context(child, budget, expected_base, inherited_stdin=fed):
                    raise ScanFailure("UNSAFE_PR_CONTEXT")

            if token.kind not in {"OP", "NESTED"}:
                segment.append(token)
                continue
            if segment:
                # Inspect completed commands in order so later children see their
                # environment. Preserve the earlier priority of nested refusals.
                segment_count += 1
                try:
                    if _scan_simple_command(
                        segment,
                        context.depth,
                        budget,
                        expected_base,
                        piped=fed,
                        isolated=token.kind == "OP" and token.value in _ISOLATED_COMMAND_OPERATORS,
                    ):
                        if candidate is not None:
                            raise ScanFailure("UNSAFE_PR_CONTEXT")
                        candidate = segment
                except (RecursionError, ScanFailure) as error:
                    if first_segment_error is None:
                        first_segment_error = error
                segment = []
                piped = token.kind == "OP" and token.value == "|"
            elif not (piped and token.kind == "OP" and token.value in {"&", "\n"}):
                # A pipe survives the stderr operator and a following line break.
                piped = token.kind == "OP" and token.value == "|"
    finally:
        budget.environment = environment

    if first_segment_error is not None:
        raise first_segment_error
    if candidate is not None:
        if (
            has_nested_execution
            or segment_count != 1
            or any(token.kind == "REDIR" for token in candidate)
            or any(
                token.kind == "WORD"
                and token.word is not None
                and bool(token.word.nested)
                for token in candidate
            )
        ):
            raise ScanFailure("UNSAFE_PR_CONTEXT")
        return True
    return False


def _scan_simple_command(
    tokens: list[_Token],
    depth: int,
    budget: _Budget,
    expected_base: str | None = None,
    *,
    piped: bool = False,
    isolated: bool = False,
    invocation_environment: _ShellEnvironment | None = None,
) -> bool:
    words = [
        token.word
        for token in tokens
        if token.kind == "WORD" and token.role == "NORMAL" and token.word is not None
    ]
    if not words:
        return False
    fed = piped or _redirects_stdin(tokens)
    invocation_environment = invocation_environment or budget.environment
    # Bash turns a brace word into one word per alternative before the command
    # runs, so an alternative can land in any role, an option's value or a
    # script. Modeling that kept missing forms, so a command with a brace word
    # is refused without analysis. That includes echo and the other printing
    # builtins, since the command may redefine them.
    if any(_is_brace_word(word) for word in words):
        raise ScanFailure("BRACE_EXPANSION")
    # The parser still ends a word inside `$(case ...)` or `<(...)`, where
    # bash does not, which can cut a brace group into pieces that are not
    # brace words. Such a piece may still stand for several words.
    if any(word.split_brace for word in words) and _could_contain_gh_pr_create(words):
        raise ScanFailure("BRACE_EXPANSION")
    # Bash keeps the command hash table that `hash -p` writes in the array
    # BASH_CMDS, so a word naming it may make a name run gh (#321). Its writers
    # include assignments, declare, read, printf -v and namerefs.
    if any("BASH_CMDS" in word.text for word in words):
        raise ScanFailure("UNKNOWN_LAUNCHER")

    index = 0
    target_assignment = False
    assignment_count = 0
    trusted_git_path_assignments = 0
    coproc_context = False
    control_context = False
    execution_wrapper = False
    unsafe_wrapper_context = False
    # Words launchers consume as their own options, option values and operands.
    consumed: list[tuple[int, int]] = []
    while index < len(words):
        assignment_end = index
        while assignment_end < len(words) and _is_assignment(words[assignment_end]):
            assignment_end += 1
        for assignment in words[index:assignment_end]:
            if assignment.may_expand_to_multiple_words and (
                execution_wrapper or control_context or coproc_context
            ):
                raise ScanFailure("DYNAMIC_PR_ARGUMENT")
            assignment_count += 1
            invocation_environment = _environment_after_assignment(
                invocation_environment,
                assignment.text,
                unresolved=assignment.dynamic or assignment.shell_expansion,
            )
            trusted_git_path = _is_trusted_git_path_assignment(assignment)
            if trusted_git_path:
                trusted_git_path_assignments += 1
            assignment_targets_repository = _is_target_assignment(
                assignment
            ) and not trusted_git_path
            if expected_base is not None and (
                assignment.dynamic or assignment.shell_expansion
            ) and _could_contain_gh_pr_create(words[assignment_end:]):
                if assignment_targets_repository:
                    code = "TARGET_OVERRIDE"
                else:
                    code = (
                        "ANSI_C_QUOTE"
                        if assignment.ansi_c
                        else "DYNAMIC_PR_ARGUMENT"
                    )
                raise ScanFailure(code)
            target_assignment = target_assignment or assignment_targets_repository
        index = assignment_end
        if index >= len(words):
            break
        executable = words[index]
        # A lone `{` opens a group, though the parser marks it as an expansion.
        # Bash expands an alias on `{` before it reads the reserved word, so `{`
        # may stand for gh or for a launcher: it is refused whenever it would be
        # as an expansion (below), and only then are its words scanned.
        if (
            executable.text == "{"
            and not executable.quoted
            and not executable.dynamic
        ):
            if _could_follow_gh_to_pr_create(
                words[index + 1 :]
            ) or _could_contain_gh_pr_create(words[index:]):
                raise ScanFailure("DYNAMIC_PR_ARGUMENT")
            control_context = True
            index += 1
            continue
        # The parser marks `[[` and `}` as expansions, so this comes first.
        if (
            not executable.quoted
            and executable.text in _ALIASABLE_PREFIXES
            and _could_follow_gh_to_pr_create(words[index + 1 :])
        ):
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        if executable.dynamic or executable.shell_expansion:
            break
        name = _basename(executable.text)
        if not executable.quoted and name in _SHELL_CONTROL_PREFIXES:
            control_context = True
            index += 1
            continue
        if name == "coproc":
            coproc_context = True
            index += 1
            if (
                index + 1 < len(words)
                and not words[index].quoted
                and not words[index].dynamic
                and not words[index].shell_expansion
                and not words[index + 1].quoted
                and words[index + 1].text == "{"
            ):
                index += 1
            continue
        start = index + 1
        if name == "exec":
            execution_wrapper = True
            index = _skip_exec(words, start)
            consumed.append((start, index))
            continue
        if name == "time":
            execution_wrapper = True
            unsafe_wrapper_context = True
            index = _skip_time(words, start)
            consumed.append((start, index))
            continue
        if name == "builtin":
            execution_wrapper = True
            unsafe_wrapper_context = True
            index = _skip_builtin(words, start)
            consumed.append((start, index))
            continue
        if name == "command":
            execution_wrapper = True
            index = _skip_command(words, start)
            consumed.append((start, index))
            continue
        if name == "env":
            execution_wrapper = True
            index, invocation_environment = _skip_env(
                words,
                start,
                depth=depth,
                budget=budget,
                inherited_stdin=fed,
                invocation_environment=invocation_environment,
                isolated=isolated,
                expected_base=expected_base,
                enforce_target_binding=expected_base is not None,
            )
            consumed.append((start, index))
            continue
        if name in _EXECUTION_WRAPPERS:
            execution_wrapper = True
            unsafe_wrapper_context = True
            index = _skip_execution_wrapper(words, start, name)
            consumed.append((start, index))
            continue
        break

    _reject_launcher_values(words, consumed)
    if index >= len(words):
        if fed and execution_wrapper and any(
            word.dynamic or word.shell_expansion for word in words
        ):
            raise ScanFailure("SHELL_STDIN_SCRIPT")
        if assignment_count and not (execution_wrapper or coproc_context):
            budget.environment = invocation_environment
        return False
    executable = words[index]
    arguments = words[index + 1 :]
    # Wrapper names guide argument parsing. Only a syntax boundary proves
    # isolation from the caller, including when the executable spells a path.
    if executable.dynamic or executable.shell_expansion:
        if invocation_environment.startup_xtrace:
            raise ScanFailure("UNMODELED_EXPANSION")
        if (
            _could_form_pr_create(arguments)
            or _could_contain_gh_pr_create(words[index:])
            or _word_traits(executable) & _TRAIT_GH
            and _could_pair_unknown_role(arguments)
        ):
            code = "ANSI_C_QUOTE" if executable.ansi_c else "DYNAMIC_PR_ARGUMENT"
            raise ScanFailure(code)
        if executable.may_expand_to_multiple_words:
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        if _may_run_arguments_as_code(
            executable, arguments, depth, budget, inherited_stdin=fed
        ):
            raise ScanFailure("UNKNOWN_LAUNCHER")
        if fed:
            raise ScanFailure("SHELL_STDIN_SCRIPT")
        if not isolated:
            budget.environment = replace(budget.environment, directory_unknown=True)
        return False
    name = _basename(executable.text)
    if name in _HISTORY_RUNNERS or _runs_code_through_option(name, arguments):
        raise ScanFailure("UNKNOWN_LAUNCHER")
    if name == "gh":
        matched = _scan_gh(arguments, expected_base=expected_base, resolved=True)
        if any(word.may_expand_to_multiple_words for word in arguments):
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        if matched and (
            coproc_context or control_context or unsafe_wrapper_context
        ):
            raise ScanFailure("UNSAFE_PR_CONTEXT")
        if matched and expected_base is not None and (
            target_assignment
            or assignment_count != 1
            or trusted_git_path_assignments != 1
        ):
            raise ScanFailure("TARGET_OVERRIDE")
        if (
            matched
            and expected_base is not None
            and (
                execution_wrapper
                or executable.text not in _TRUSTED_GH_EXECUTABLES
            )
        ):
            raise ScanFailure("EXECUTABLE_UNTRUSTED")
        return matched
    if name in _ENVIRONMENT_WRITERS and not isolated:
        for word in arguments:
            budget.environment = _environment_after_writer_argument(
                budget.environment,
                word.text,
                unresolved=word.dynamic or word.shell_expansion,
                fixed_assignment=word.assignment,
            )
    if name == "eval":
        if any(word.may_expand_to_multiple_words for word in arguments):
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        environment = budget.environment
        budget.environment = invocation_environment
        try:
            _scan_eval(arguments, depth, budget, inherited_stdin=fed)
        finally:
            budget.environment = environment
    if name == "trap":
        # Bash runs the action as shell code when the signal or exit arrives
        # (#321), so it is read like eval's arguments.
        environment = budget.environment
        budget.environment = invocation_environment
        try:
            _scan_eval(_trap_action(arguments), depth, budget, inherited_stdin=fed)
        finally:
            budget.environment = environment
    if name in _SOURCE_COMMANDS:
        if _source_reads_stdin(
            arguments, fed, directory_unknown=invocation_environment.directory_unknown
        ):
            raise ScanFailure("SHELL_STDIN_SCRIPT")
        if any(word.may_expand_to_multiple_words for word in arguments):
            raise ScanFailure("UNKNOWN_LAUNCHER")
    if name in _DIRECTORY_MUTATORS and not isolated:
        budget.environment = replace(budget.environment, directory_unknown=True)
    if name == "cd" and any(word.may_expand_to_multiple_words for word in arguments):
        # The gate requires a literal path before considering a cd prefix.
        raise ScanFailure(_CD_SPLIT_REASON)
    if name == "eval":
        return False
    modeled_shell = name in _MODELED_SHELLS
    if name in _MULTI_CALL_BINARIES and arguments:
        applet = arguments[0]
        if applet.dynamic or applet.shell_expansion:
            if fed:
                raise ScanFailure("SHELL_STDIN_SCRIPT")
            if invocation_environment.startup_xtrace:
                raise ScanFailure("UNMODELED_EXPANSION")
            # The gate cannot tell which applet runs: a glob may match a
            # shell's name, and a word that may vanish lets the next word name
            # the applet (#312).
            raise ScanFailure("UNKNOWN_LAUNCHER")
        elif _basename(applet.text) in _SHELLS:
            name = _basename(applet.text)
            arguments = arguments[1:]
    if name in _SHELLS:
        if fed and invocation_environment.startup_file_unknown:
            raise ScanFailure("SHELL_STDIN_SCRIPT")
        if invocation_environment.startup_xtrace:
            # Startup tracing can expand a prompt from the environment or
            # from a startup file before the script we inspected begins.
            raise ScanFailure("UNMODELED_EXPANSION")
        if _shell_reads_stdin(arguments, fed, environment=invocation_environment):
            raise ScanFailure("SHELL_STDIN_SCRIPT")
        if not modeled_shell:
            # Its options are not modeled here, so its words are judged as any
            # launcher's are (see below) before the shell's own rules.
            _reject_launched_pr_create(arguments)
        script = _shell_command_string(arguments)
        positional = _shell_positional_arguments(arguments, script)
        if script is None:
            _reject_launched_pr_create(positional)
            return False
        if (
            (script.dynamic and not script.literal_ansi_escapes)
            or script.shell_expansion
            or script.nested
        ):
            # The literal remainder does not say what code the shell will read.
            raise ScanFailure("ANSI_C_QUOTE" if script.ansi_c else "DYNAMIC_SHELL_SCRIPT")
        if script.literal_ansi_escapes and _has_unquoted_candidate_hint(script.text):
            raise ScanFailure("ANSI_C_QUOTE")
        parser = _Parser(script.text, budget)
        nested = parser.parse(depth + 1)
        descriptor_argument = any(_is_device_path(word.text) for word in positional)
        environment = budget.environment
        budget.environment = invocation_environment
        try:
            matched = _scan_parsed_context(
                nested, budget, inherited_stdin=fed or descriptor_argument
            )
        finally:
            budget.environment = environment
        if matched and (coproc_context or expected_base is not None):
            raise ScanFailure("UNSAFE_PR_CONTEXT")
        if not matched:
            _reject_launched_pr_create(positional)
        return matched
    # Data commands get no exemption here: a function, an alias, a definition
    # imported from the environment or sourced, or `enable` can make them run
    # their words, and those ways cannot all be listed.
    _reject_launched_pr_create(arguments)
    return False


def _scan_eval(
    arguments: list[_Word], depth: int, budget: _Budget, *, inherited_stdin: bool
) -> None:
    index = 0
    if (
        arguments
        and not arguments[0].dynamic
        and not arguments[0].shell_expansion
        and arguments[0].text == "--"
    ):
        index = 1

    if any(word.dynamic or word.shell_expansion for word in arguments[index:]):
        # eval runs the expanded value as shell code, so a value the scanner
        # cannot know may hold any command, even inside an assignment such as
        # `eval a=~` (#317). The hint refuses the same arguments.
        raise ScanFailure("UNSAFE_PR_CONTEXT")
    command = " ".join(word.text for word in arguments[index:])
    if not command:
        return

    try:
        nested = _Parser(command, budget).parse(depth + 1)
        matched = _scan_parsed_context(nested, budget, inherited_stdin=inherited_stdin)
    except (RecursionError, ScanFailure) as error:
        code = "RECURSION_LIMIT" if isinstance(error, RecursionError) else error.code
        if code in _ALWAYS_AMBIGUOUS_FAILURES or _has_unquoted_candidate_hint(
            command
        ):
            raise ScanFailure("UNSAFE_PR_CONTEXT") from error
        raise
    if matched:
        raise ScanFailure("UNSAFE_PR_CONTEXT")


# A word with no blank and no shell syntax names one command at most, so it
# holds no candidate even when a command runs it as code (#321).
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./:,+@%=-]*")
# Code passed to an executable of unknown value is read only when it names gh
# as a word (#321); code that spells gh only through quotes or expansions is
# outside the model.
_GH_WORD = re.compile(r"(?<![A-Za-z0-9_.@%+-])gh(?![A-Za-z0-9_.@%+-])")
# A program may read code out of an argument in a form of its own (#340): env
# splits an option's word and reads options out of the result, git runs an alias
# after `!`, and make, perl or ssh have theirs. So gh is found by where it
# stands: after an expansion, after short options, or as a word of an option's
# text or behind a `!`. `-high` or `-rough` in an expression is no option: -i and
# -u take no code in env, git, make, perl, script, ssh or a shell.
_GLUED_GH = re.compile(
    r"[$}]gh(?![A-Za-z0-9_.@%+-])"
    r"|(?<![A-Za-z0-9_.@%+-])-(?:[A-Za-z0-9_]+-)*[A-Za-z0-9_]*(?<![iu])gh(?![A-Za-z0-9_.@%+}-])"
    r"|\A(?:-(?=\S)|[^!]*!).*(?<![A-Za-z0-9_.@%+-])gh(?![A-Za-z0-9_.@%+-])",
    re.DOTALL,
)
# The words of a PR creation, looked for in this order in any argument.
_PR_CREATION_WORDS = (
    re.compile(r"(?<![A-Za-z0-9_])gh(?![A-Za-z0-9_.@+-])"),
    re.compile(r"(?<![A-Za-z0-9_-])pr(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![A-Za-z0-9_-])(?:create|new)(?![A-Za-z0-9_-])"),
)
_CREATE = frozenset({"create", "new"})
# What a program drops when it reads code.
_QUOTES = str.maketrans("", "", "\\'\"")
_GH_COMMAND = re.compile(
    r"(?:\A\s*(?:--\s+)?|[;&|({`\n][^\S\n]*)(?:[^\s;&|({`]*/)?gh\s"
)
_ENDS_IN_GH = re.compile(r"(?<![A-Za-z0-9_])gh\Z")
# A repository that is one word in any program: a quote around it closes, and no
# substitution or default value in it holds a blank.
_REPO = re.compile(r"""(\\*['"]|)(?:[A-Za-z0-9_./:$-]|\$\{[A-Za-z0-9_]+\})+\1""")
# An empty value glued to -R makes it take the next word, so none with a `$` counts.
_GLUED_REPO = re.compile(
    r"(?:-R=|--repo=)" + _REPO.pattern + r"""|-R(\\*['"]|)[A-Za-z0-9_./:-]+\2"""
)
# What makes a word more than symbols, which join two lines or strings: `\\`, `''`, `+`.
_NOT_SYMBOLS = re.compile(r"[\w$-]")
# What stands between the strings of a list, as in 'gh', ['pr', '$x'], and after a
# key. A comma that is not between two quotes is text or stands before a keyword.
_LIST_SEPARATOR = re.compile(
    r"(?<=['\"])[\s)\]}]*,(?=[\s(\[{\\]*['\"])[\s(\[{]*"
)
_AFTER_KEY = re.compile(r"(?<=['\"])\s*:")
# An escape that a program may decode to a blank or a line break.
_ESCAPE = re.compile(
    r"\\(?:x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,4}|[A-Za-z_])"
)
# `[` and `[[` have an unquoted `[`, so they look like a program of unknown
# value, but they only compare their arguments.
_TEST_COMMANDS = frozenset({"[", "[["})
# Stands for an argument of unknown value where arguments are joined as code.
_UNKNOWN_WORD = '"$__unknown"'


def _has_unknown_gh_command(text: str) -> bool:
    """Whether a gh in ``text`` has an unknown value, `$`, where it reads `pr` or
    `create`: gh skips options first, and the word after one may be its value."""
    place = ""
    option = ""
    for word in text.split():
        if _ENDS_IN_GH.search(word):
            place, option = "pr", ""
        elif not place:
            continue
        elif word.startswith("-"):
            option = word
        elif option in {"-R", "--repo"}:
            option = ""
        elif "$" in word:
            return True
        elif word == place:
            place, option = "create", ""
        elif option:
            option = ""
        else:
            place = ""
    return False


def _may_reach_pr_creation(text: str) -> bool:
    """Whether a gh in ``text``, which keeps its quotes, may read `pr` and `create`
    or `new`, each as it stands or as an unknown value, `$`. Every program reads
    quotes its own way, so where the value of an option ends is unknown, and any
    such word after the option counts. Only -R and --repo with a plain value are
    skipped, and words of symbols alone, which gh may never see (#345). Other words
    may hide the place too, such as `2>&1` after --repo=o/r, so this only adds to
    what _has_unknown_gh_command() refuses."""
    if _has_unknown_gh_command(text.translate(_QUOTES)):
        return True
    raw = text.split()
    words = [word.translate(_QUOTES) for word in raw]
    unknown = max((i for i, word in enumerate(words) if "$" in word), default=0)
    create = max((i for i, word in enumerate(words) if word in _CREATE), default=0)
    pr = max((i for i, word in enumerate(words[:create]) if word == "pr"), default=0)
    # Where the run of skipped words at each word ends, read from the back so that
    # every word is read once however many gh words stand before it.
    after = list(range(len(raw) + 1))
    for index in range(len(raw) - 1, -1, -1):
        after[index] = after[index + _skipped_size(raw[index : index + 2])]
    for start, word in enumerate(words):
        if not _ENDS_IN_GH.search(word):
            continue
        index = after[start + 1]
        if index <= max(unknown, pr) and words[index] == "pr":
            index, last, role = after[index + 1], max(unknown, create), _CREATE
        else:
            last, role = max(unknown, pr), frozenset()
        if index <= last and (
            words[index].startswith("-") or "$" in words[index] or words[index] in role
        ):
            return True
    return False


def _skipped_size(words: list[str]) -> int:
    """How many words at the start of ``words`` take no place of `pr` or `create`: a
    word of symbols, or a -R or --repo option whose value holds no blank."""
    if not _NOT_SYMBOLS.search(words[0]) or _GLUED_REPO.fullmatch(words[0]):
        return 1
    if len(words) > 1 and words[0] in {"-R", "--repo"} and _REPO.fullmatch(words[1]):
        return 2
    return 0


def _may_run_gh(text: str) -> bool:
    """Whether joined arguments, their quotes dropped, have a gh where a command
    starts or before a word that a PR creation needs. In `which gh "$x"` the gh is
    only a word."""
    if _GH_COMMAND.search(text):
        return True
    gh, *roles = _PR_CREATION_WORDS
    match = gh.search(text)
    return match is not None and any(role.search(text, match.end()) for role in roles)


def _may_hold_code_naming_gh(text: str) -> bool:
    """Whether an argument may give its program code that runs gh (#340).

    ``text`` is a word's named_text, so an expansion's name never counts as gh.
    Programs drop quotes and backslashes from such code or decode the escapes in
    it, so both readings are searched, and again with the strings of a list as
    words. What follows a glued gh is not read: each program splits it its own
    way, and part of it may be unknown."""
    text = _UNKNOWN_VALUE.sub("$", text)
    readings = {text, _ESCAPE.sub(" ", text)}
    readings |= {
        _AFTER_KEY.sub(" : ", _LIST_SEPARATOR.sub(" ", reading)) for reading in readings
    }
    for reading in readings:
        if _may_reach_pr_creation(reading):
            return True
        reading = reading.translate(_QUOTES)
        if _GLUED_GH.search(reading):
            return True
        end = 0
        for word in _PR_CREATION_WORDS:
            match = word.search(reading, end)
            if match is None:
                break
            end = match.end()
        else:
            return True
    return False


def _may_run_arguments_as_code(
    executable: _Word,
    arguments: list[_Word],
    depth: int,
    budget: _Budget,
    *,
    inherited_stdin: bool,
) -> bool:
    """An executable of unknown value may run its arguments as code (#321).

    A shell reads one argument after -c, trap its first operand, and others
    choose their own, so each static argument with a blank or shell syntax is
    read as eval would read it. eval joins every argument, so an executable that
    may be eval has the joined arguments read as code, an argument of unknown
    value standing as one unknown word. Only code that names gh is read.

    An argument with an expansion whose text names gh is also read as its text,
    alone and in a second joined code, the expansion staying an expansion of
    unknown value (#325). The first joined code still keeps it one unknown word:
    its text's own syntax may comment out or quote the words after it, while
    eval reads the expanded value, where a backslash it holds escapes them.

    An argument that may hold code naming gh in the program's own form is
    refused unread (#340)."""
    if (executable.dynamic or executable.text not in _TEST_COMMANDS) and any(
        _may_hold_code_naming_gh(word.named_text or word.text) for word in arguments
    ):
        return True
    codes = [
        [_Word(word.text) if word.dynamic or word.shell_expansion else word]
        for word in arguments
        if not _PLAIN_WORD.fullmatch(word.text) and _GH_WORD.search(word.text)
    ]
    if arguments and _could_be_eval(executable):
        # eval reads an unknown value after gh as any words, quoted or not.
        text = " ".join(word.named_text or word.text for word in arguments)
        text = _UNKNOWN_VALUE.sub("$", text)
        if _may_run_gh(text.translate(_QUOTES)) and _may_reach_pr_creation(text):
            return True
        joined = [
            _Word(_UNKNOWN_WORD) if word.dynamic or word.shell_expansion else word
            for word in arguments
        ]
        if _GH_WORD.search(" ".join(word.text for word in joined)):
            codes.append(joined)
        if any(
            (word.dynamic or word.shell_expansion) and _GH_WORD.search(word.text)
            for word in arguments
        ):
            codes.append(
                [
                    _Word(word.text)
                    if (word.dynamic or word.shell_expansion)
                    and _GH_WORD.search(word.text)
                    else kept
                    for word, kept in zip(arguments, joined)
                ]
            )
    environment = budget.environment
    try:
        for code in codes:
            try:
                _scan_eval(code, depth, budget, inherited_stdin=inherited_stdin)
            except ScanFailure as error:
                # Any other failure means the hint found no candidate in code
                # the parser cannot read, as for eval's own arguments.
                if error.code == "UNSAFE_PR_CONTEXT":
                    return True
    finally:
        budget.environment = environment
    return False

def _trap_action(arguments: list[_Word]) -> list[_Word]:
    """The word trap runs as code: its first operand after an optional `--`.
    `-` resets the signals, and -l or -p only print, so neither runs code."""
    index = 0
    if arguments and not (arguments[0].dynamic or arguments[0].shell_expansion):
        if arguments[0].text == "--":
            index = 1
        elif arguments[0].text.startswith("-") and arguments[0].text != "-":
            return []
    if index >= len(arguments):
        return []
    action = arguments[index]
    if not (action.dynamic or action.shell_expansion) and action.text == "-":
        return []
    return [action]


def _shell_command_string(arguments: list[_Word]) -> _Word | None:
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word.dynamic or word.shell_expansion:
            # The scanner cannot distinguish an option from a file operand.
            raise ScanFailure("DYNAMIC_SHELL_SCRIPT")
        if word.text in _SHELL_EXIT_OPTIONS:
            return None
        action = _shell_option_action(word.text)
        if action == "value":
            if index + 1 >= len(arguments):
                return None
            operand = arguments[index + 1]
            if operand.dynamic or operand.shell_expansion:
                raise ScanFailure("DYNAMIC_SHELL_SCRIPT")
            index += 2
            continue
        if action == "option":
            index += 1
            continue
        if action == "end":
            return None
        if action == "script":
            if index + 1 >= len(arguments):
                raise ScanFailure("DYNAMIC_SHELL_SCRIPT")
            return arguments[index + 1]
    return None


def _supplies_input(operator: str, descriptor: str | None) -> bool:
    return operator.startswith("<") or (operator == ">&" and descriptor == "0")


def _redirects_stdin(tokens: list[_Token]) -> bool:
    for index, token in enumerate(tokens):
        if token.kind != "REDIR" or not _supplies_input(token.value, token.descriptor):
            continue
        target = tokens[index + 1] if index + 1 < len(tokens) else None
        if (
            token.value == "<"
            and target is not None
            and target.kind == "WORD"
            and target.word is not None
            and not target.word.dynamic
            and not target.word.shell_expansion
            and target.word.text == "/dev/null"
        ):
            continue
        return True
    return False


def _shell_reads_stdin(
    arguments: list[_Word], fed: bool, *, environment: _ShellEnvironment
) -> bool:
    """Whether a shell started with these arguments reads its commands from stdin.

    Those commands come from a pipe, a here-string, a heredoc or whatever stdin
    the shell inherits, none of which the scanner reads as commands, so such a
    shell is refused whatever feeds it. A word whose value is unknown may be
    `-s` or a stdin path, and so may a script operand the scanner cannot place
    (see _names_unknown_file); either is taken for a script unless the command
    visibly feeds stdin or changes the directory used to resolve the path."""
    directory_unknown = environment.directory_unknown
    trace_prompt_set = environment.trace_prompt_set
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word.dynamic or word.shell_expansion:
            if trace_prompt_set:
                raise ScanFailure("UNMODELED_EXPANSION")
            return fed or directory_unknown
        if word.text in _SHELL_EXIT_OPTIONS:
            return False
        value = arguments[index + 1] if index + 1 < len(arguments) else None
        option_value = value.text if value is not None else ""
        if trace_prompt_set and (
            _has_trace_option(word.text, option_value) or (
                word.text == "-o" and value is not None and (value.dynamic or value.shell_expansion)
            )
        ):
            raise ScanFailure("UNMODELED_EXPANSION")
        if _has_stdin_option(word.text) or _shell_option_reads_descriptor(
            word.text, option_value, fed=fed, directory_unknown=directory_unknown
        ):
            return True
        if (
            word.text in _SHELL_LONG_VALUE_OPTIONS
            and value is not None
            and (fed or directory_unknown)
        ):
            if value.dynamic or value.shell_expansion:
                return True
        action = _shell_option_action(word.text)
        if action == "script":
            return False
        if action == "end":
            if word.text in {"--", "-", "+"}:
                index += 1
            break
        index += 2 if action == "value" else 1
    if index >= len(arguments):
        return True
    operand = arguments[index]
    if operand.dynamic or operand.shell_expansion:
        return fed or directory_unknown
    if _is_device_path(operand.text, fed=fed, directory_unknown=directory_unknown):
        return True
    return fed and _names_unknown_file(operand.text)


def _source_reads_stdin(
    arguments: list[_Word], fed: bool, *, directory_unknown: bool = False
) -> bool:
    """Whether `source` or `.` with these arguments may read stdin as commands."""
    index = 0
    if (
        arguments
        and not arguments[0].dynamic
        and not arguments[0].shell_expansion
        and arguments[0].text == "--"
    ):
        index = 1
    if index >= len(arguments):
        return False
    operand = arguments[index]
    if operand.dynamic or operand.shell_expansion:
        return fed or directory_unknown
    if operand.text.startswith("-") or _is_device_path(
        operand.text, fed=fed, directory_unknown=directory_unknown
    ):
        return True
    return fed and _names_unknown_file(operand.text)


def _shell_option_reads_descriptor(
    option: str, operand: str = "", *, fed: bool = False, directory_unknown: bool = False
) -> bool:
    name, separator, value = option.partition("=")
    return name in _SHELL_LONG_VALUE_OPTIONS and _is_device_path(
        value if separator else operand, fed=fed, directory_unknown=directory_unknown
    )


def _has_trace_option(option: str, operand: str = "") -> bool:
    if option == "-o":
        return operand == "xtrace"
    return option.startswith("-") and not option.startswith("--") and "x" in option[1:]


def _has_stdin_option(value: str) -> bool:
    """`-s` reads commands from stdin; `-i` makes the shell interactive, so it
    runs the file ENV or --rcfile names, which may be stdin."""
    return (
        value.startswith("-")
        and not value.startswith("--")
        and any(flag in value[1:] for flag in "si")
    )


def _names_unknown_file(text: str) -> bool:
    """Whether a static script operand names a file the scanner cannot place.

    Bash looks a name without a slash up in PATH, which the command may have
    pointed at /dev, and a leading `~` expands to a home directory."""
    return text.startswith("~") or "/" not in text or _is_device_path(text, fed=True)


def _is_device_path(
    text: str, *, fed: bool = False, directory_unknown: bool = False
) -> bool:
    """Recognize paths that could refer to a device under the known context."""
    normalized = posixpath.normpath(text)
    if normalized.startswith("/"):
        path = "/" + normalized.lstrip("/")
    elif text and directory_unknown:
        return True
    elif fed and normalized.startswith("../"):
        start = 0
        while normalized.startswith("../", start):
            start += 3
        path = "/" + normalized[start:]
    else:
        return False
    if path == "/dev/null":
        return False
    return path in {"/dev", "/proc"} or path.startswith(("/dev/", "/proc/"))


def _shell_option_action(value: str) -> str:
    if value in _SHELL_LONG_VALUE_OPTIONS:
        return "value"
    if any(value.startswith(option + "=") for option in _SHELL_LONG_VALUE_OPTIONS):
        return "option"
    if value == "--" or (not value.startswith(("-", "+"))) or value in {"-", "+"}:
        return "end"
    if value.startswith("--"):
        return "option"
    options = value[1:]
    if "c" in options:
        return "script"
    if "O" in options or "o" in options:
        return "value"
    return "option"


def _skip_command(words: list[_Word], index: int) -> int:
    while index < len(words):
        word = words[index]
        if word.dynamic or word.shell_expansion:
            return index
        value = word.text
        if value == "--":
            return index + 1
        if value == "-p":
            index += 1
            continue
        if value.startswith("-"):
            if _has_remaining_gh(words, index + 1):
                raise ScanFailure("UNKNOWN_COMMAND_OPTION")
            _reject_launched_pr_create(words[index + 1 :])
            return len(words)
        return index
    return index


def _skip_exec(words: list[_Word], index: int) -> int:
    while index < len(words):
        word = words[index]
        if word.dynamic or word.shell_expansion:
            return index
        value = word.text
        if value == "--":
            return index + 1
        if not value.startswith("-") or value == "-":
            return index
        short = value[1:]
        alternate_name = short.find("a")
        flag_prefix = short if alternate_name < 0 else short[:alternate_name]
        if any(flag not in "cl" for flag in flag_prefix):
            if _could_contain_gh_pr_create(words[index + 1 :]):
                raise ScanFailure("UNKNOWN_EXEC_OPTION")
            return len(words)
        if alternate_name < 0:
            index += 1
            continue
        if alternate_name == len(short) - 1:
            if index + 1 >= len(words):
                raise ScanFailure("INCOMPLETE_EXEC_OPTION")
            index += 2
        else:
            index += 1
    return index


def _skip_time(words: list[_Word], index: int) -> int:
    while index < len(words):
        word = words[index]
        if word.dynamic or word.shell_expansion:
            return index
        value = word.text
        if value in _TIME_FLAGS:
            index += 1
            continue
        if value in _TIME_VALUE_OPTIONS:
            if index + 1 >= len(words):
                raise ScanFailure("INCOMPLETE_TIME_OPTION")
            if value in {"-o", "--output"} and _could_contain_gh_pr_create(
                words[index + 2 :]
            ):
                raise ScanFailure("UNSAFE_PR_CONTEXT")
            index += 2
            continue
        if (
            value.startswith("--format=")
            or value.startswith("--output=")
            or (len(value) > 2 and value[:2] in {"-f", "-o"})
        ):
            if (
                value.startswith("--output=") or value.startswith("-o")
            ) and _could_contain_gh_pr_create(words[index + 1 :]):
                raise ScanFailure("UNSAFE_PR_CONTEXT")
            index += 1
            continue
        if value == "--":
            return index + 1
        if value.startswith("-"):
            if _could_contain_gh_pr_create(words[index + 1 :]):
                raise ScanFailure("UNKNOWN_TIME_OPTION")
            return len(words)
        return index
    return index


def _skip_builtin(words: list[_Word], index: int) -> int:
    while index < len(words):
        word = words[index]
        if word.dynamic or word.shell_expansion:
            return index
        value = word.text
        if value == "--":
            index += 1
            break
        if value.startswith("-") and value != "-":
            if _could_contain_gh_pr_create(words[index + 1 :]):
                raise ScanFailure("UNSAFE_PR_CONTEXT")
            return len(words)
        break
    # The builtin it names is scanned like any command: `source` may read stdin,
    # and the command may have redefined `builtin` itself.
    return index


def _skip_execution_wrapper(
    words: list[_Word], index: int, wrapper: str
) -> int:
    required_positionals = 1 if wrapper in {"chrt", "taskset", "timeout"} else 0
    while index < len(words):
        word = words[index]
        if word.dynamic or word.shell_expansion:
            return index
        value = word.text
        if value == "--":
            index += 1
            break
        option_arity = _execution_wrapper_option_arity(wrapper, value)
        if option_arity == 1:
            index += 1
            continue
        if option_arity == 2:
            if index + 1 >= len(words):
                return len(words)
            index += 2
            continue
        if value.startswith("-") and value != "-":
            if _could_contain_gh_pr_create(words[index + 1 :]):
                raise ScanFailure("UNSAFE_PR_CONTEXT")
            return len(words)
        break
    if index + required_positionals > len(words):
        return len(words)
    return index + required_positionals


def _execution_wrapper_option_arity(wrapper: str, value: str) -> int | None:
    if wrapper == "timeout":
        if value in {"-k", "--kill-after", "-s", "--signal"}:
            return 2
        if value.startswith(("-k", "-s", "--kill-after=", "--signal=")):
            return 1
        if value in {
            "--foreground",
            "--preserve-status",
            "--verbose",
        }:
            return 1
        return None
    if wrapper == "taskset":
        if value in {"--all-tasks", "--cpu-list"} or re.fullmatch(
            r"-[ac]+", value
        ):
            return 1
        return None
    if wrapper == "chrt":
        if value in {
            "-D",
            "--sched-deadline",
            "-P",
            "--sched-period",
            "-T",
            "--sched-runtime",
        }:
            return 2
        if value.startswith(
            (
                "-D",
                "-P",
                "-T",
                "--sched-deadline=",
                "--sched-period=",
                "--sched-runtime=",
            )
        ):
            return 1
        if value in {
            "-b",
            "--batch",
            "-d",
            "--deadline",
            "-f",
            "--fifo",
            "-i",
            "--idle",
            "-o",
            "--other",
            "-r",
            "--rr",
            "-R",
            "--reset-on-fork",
            "-v",
            "--verbose",
        }:
            return 1
        return None
    if wrapper == "ionice":
        if value in {
            "-c",
            "--class",
            "-n",
            "--classdata",
        }:
            return 2
        if value.startswith(("-c", "-n", "--class=", "--classdata=")):
            return 1
        if value in {"-t", "--ignore"}:
            return 1
        return None
    if wrapper == "nice":
        if re.fullmatch(r"-[0-9]+", value):
            return 1
        if value in {"-n", "--adjustment"}:
            return 2
        if value.startswith("-n") or value.startswith("--adjustment="):
            return 1
        return None
    if wrapper == "stdbuf":
        if value in {"-i", "-o", "-e", "--input", "--output", "--error"}:
            return 2
        if (
            len(value) > 2
            and value[:2] in {"-i", "-o", "-e"}
            or value.startswith(("--input=", "--output=", "--error="))
        ):
            return 1
        return None
    if wrapper == "setsid":
        if value in {"--ctty", "--fork", "--wait"} or (
            value.startswith("-")
            and value[1:]
            and set(value[1:]) <= set("cfw")
        ):
            return 1
        return None
    if wrapper == "sudo" and value in {"-n", "--non-interactive"}:
        return 1
    return None


def _skip_env(
    words: list[_Word],
    index: int,
    *,
    depth: int,
    budget: _Budget,
    inherited_stdin: bool,
    invocation_environment: _ShellEnvironment,
    isolated: bool,
    expected_base: str | None = None,
    enforce_target_binding: bool = False,
) -> tuple[int, _ShellEnvironment]:
    read_options = True
    while index < len(words):
        word = words[index]
        value = word.text
        if _is_exported_function_assignment(value):
            raise ScanFailure("UNMODELED_EXPANSION")
        assignment_name = _env_assignment_name(word)
        if assignment_name is not None:
            invocation_environment = _environment_after_assignment(
                invocation_environment,
                value,
                unresolved=word.dynamic or word.shell_expansion,
            )
            if read_options and enforce_target_binding and (
                word.dynamic or word.shell_expansion
            ) and _could_contain_gh_pr_create(words[index + 1 :]):
                if is_target_environment_name(assignment_name):
                    code = "TARGET_OVERRIDE"
                else:
                    code = "ANSI_C_QUOTE" if word.ansi_c else "DYNAMIC_PR_ARGUMENT"
                raise ScanFailure(code)
            if (
                read_options
                and enforce_target_binding
                and is_target_environment_name(assignment_name)
                and _could_contain_gh_pr_create(words[index + 1 :])
            ):
                raise ScanFailure("TARGET_OVERRIDE")
            index += 1
            continue
        if not read_options:
            return index, invocation_environment
        if value == "--":
            read_options = False
            index += 1
            continue
        long_option = _env_long_option(value)
        if long_option is not None:
            separator = value.find("=")
            has_attached_value = separator >= 0
            attached = value[separator + 1 :] if has_attached_value else ""
            if long_option == _ENV_SPLIT_LONG_OPTION:
                if word.dynamic or word.shell_expansion:
                    raise ScanFailure("ENV_SPLIT_STRING")
                if has_attached_value:
                    split_word = _Word(
                        attached,
                        quoted=word.quoted,
                        dynamic=word.dynamic,
                        ansi_c=word.ansi_c,
                        shell_expansion=word.shell_expansion,
                        nested=list(word.nested),
                    )
                    suffix = words[index + 1 :]
                else:
                    if index + 1 >= len(words):
                        raise ScanFailure("INCOMPLETE_ENV_OPTION")
                    split_word = words[index + 1]
                    suffix = words[index + 2 :]
                _scan_env_split_string(
                    split_word,
                    suffix,
                    depth,
                    budget,
                    expected_base,
                    inherited_stdin=inherited_stdin,
                    invocation_environment=invocation_environment,
                    isolated=isolated,
                )
                return len(words), invocation_environment
            if long_option in _ENV_LONG_VALUE_OPTIONS:
                if has_attached_value:
                    next_index = index + 1
                else:
                    if index + 1 >= len(words):
                        raise ScanFailure("INCOMPLETE_ENV_OPTION")
                    next_index = index + 2
                if long_option == "--chdir":
                    if _could_contain_gh_pr_create(words[next_index:]):
                        raise ScanFailure("UNSAFE_PR_CONTEXT")
                    invocation_environment = replace(invocation_environment, directory_unknown=True)
                index = next_index
                continue
            index += 1
            continue
        short_option = _env_short_option(value)
        if short_option is not None:
            option, attached = short_option
            if option == "flag":
                index += 1
                continue
            if attached:
                next_index = index + 1
                split_word = _Word(
                    attached,
                    quoted=word.quoted,
                    dynamic=word.dynamic,
                    ansi_c=word.ansi_c,
                    shell_expansion=word.shell_expansion,
                    nested=list(word.nested),
                )
            else:
                if index + 1 >= len(words):
                    raise ScanFailure("INCOMPLETE_ENV_OPTION")
                next_index = index + 2
                split_word = words[index + 1]
            if option == "S":
                if word.dynamic or word.shell_expansion:
                    raise ScanFailure("ENV_SPLIT_STRING")
                _scan_env_split_string(
                    split_word,
                    words[next_index:],
                    depth,
                    budget,
                    expected_base,
                    inherited_stdin=inherited_stdin,
                    invocation_environment=invocation_environment,
                    isolated=isolated,
                )
                return len(words), invocation_environment
            if option == "C":
                if _could_contain_gh_pr_create(words[next_index:]):
                    raise ScanFailure("UNSAFE_PR_CONTEXT")
                invocation_environment = replace(invocation_environment, directory_unknown=True)
            index = next_index
            continue
        if word.dynamic or word.shell_expansion:
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        if value == "-":
            index += 1
            continue
        if value.startswith("-"):
            if _has_remaining_gh(words, index + 1):
                raise ScanFailure("UNKNOWN_ENV_OPTION")
            _reject_launched_pr_create(words[index + 1 :])
            return len(words), invocation_environment
        return index, invocation_environment
    return index, invocation_environment


_ENV_CHARACTER_ESCAPES = {"t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r"}
_ENV_ESCAPED_PART = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\\.""", re.DOTALL)


def _decode_env_escapes(text: str) -> str:
    """env -S turns `\\t` or `\\n` outside single quotes into that character, kept
    inside its word, and a shell the command starts splits there (#340)."""

    def decode(part: re.Match[str]) -> str:
        if part[0].startswith("'"):
            return part[0]
        if part[0].startswith('"'):
            return re.sub(
                r"\\(.)",
                lambda escape: _ENV_CHARACTER_ESCAPES.get(escape[1], escape[0]),
                part[0],
                flags=re.DOTALL,
            )
        character = _ENV_CHARACTER_ESCAPES.get(part[0][1])
        return part[0] if character is None else f'"{character}"'

    return _ENV_ESCAPED_PART.sub(decode, text)


def _scan_env_split_string(
    word: _Word,
    suffix: list[_Word],
    depth: int,
    budget: _Budget,
    expected_base: str | None,
    *,
    inherited_stdin: bool,
    invocation_environment: _ShellEnvironment | None = None,
    isolated: bool = False,
) -> None:
    if word.dynamic or word.shell_expansion:
        raise ScanFailure("ENV_SPLIT_STRING")
    if "$" in word.text or "`" in word.text or "\\c" in word.text:
        raise ScanFailure("ENV_SPLIT_STRING")
    try:
        candidate_text = _decode_env_escapes(word.text).replace("\\_", " ")
        parser = _Parser(candidate_text, budget)
        nested = parser.parse(depth + 1)
        if any(
            token.kind != "WORD"
            or token.role != "NORMAL"
            or token.word is None
            or token.word.nested
            for token in nested.tokens
        ):
            raise ScanFailure("ENV_SPLIT_STRING")
        environment = budget.environment
        invocation_environment = invocation_environment or environment
        try:
            budget.environment = invocation_environment
            for argument in suffix:
                for child in argument.nested:
                    if _scan_parsed_context(
                        child, budget, expected_base, inherited_stdin=inherited_stdin
                    ):
                        raise ScanFailure("ENV_SPLIT_STRING")
        finally:
            budget.environment = environment

        tokens = (
            [_Token("WORD", -1, -1, word=_Word("env"))]
            + nested.tokens
            + [_Token("WORD", -1, -1, word=argument) for argument in suffix]
        )
        # These words belong to the command whose boundary we already know.
        if not _scan_simple_command(
            tokens,
            nested.depth,
            budget,
            expected_base,
            piped=inherited_stdin,
            isolated=isolated,
            invocation_environment=invocation_environment,
        ):
            return
    except (RecursionError, ScanFailure) as error:
        if isinstance(error, ScanFailure) and error.code == "ENV_SPLIT_STRING":
            raise
        raise ScanFailure("ENV_SPLIT_STRING")
    raise ScanFailure("ENV_SPLIT_STRING")


def _env_long_option(value: str) -> str | None:
    name = value.split("=", 1)[0]
    if name in _ENV_LONG_OPTIONS:
        return name
    if len(name) <= 2:
        return None
    matches = [option for option in _ENV_LONG_OPTIONS if option.startswith(name)]
    return matches[0] if len(matches) == 1 else None


def _env_short_option(value: str) -> tuple[str, str] | None:
    if not value.startswith("-") or value.startswith("--"):
        return None
    if value == "-":
        return "flag", ""
    for index, option in enumerate(value[1:], start=1):
        if option in {"u", "C", "S"}:
            return option, value[index + 1 :]
        if option not in _ENV_SHORT_FLAGS:
            return None
    return "flag", ""


def _scan_gh(
    arguments: list[_Word],
    expected_base: str | None = None,
    *,
    resolved: bool = False,
    literal_gh: bool = True,
) -> bool:
    index = 0
    target_override = False
    while index < len(arguments):
        word = arguments[index]
        if word.dynamic or word.shell_expansion:
            if (
                (resolved and word.may_expand_to_multiple_words)
                or _suffix_summary(arguments[index:]) & (_PAIR | _REACH_G)
                or _could_name_role(word, "pr")
                and any(
                    _could_equal(later, "create") or _could_equal(later, "new")
                    for later in arguments[index + 1 :]
                )
                or _could_reach_gh_role(
                    arguments, index, "pr", any_command=not literal_gh
                )
            ):
                code = "ANSI_C_QUOTE" if word.ansi_c else "DYNAMIC_PR_ARGUMENT"
                raise ScanFailure(code)
            return False
        option = _gh_global_option(arguments, index)
        if option is not None:
            index, overrides_target = option
            target_override = target_override or overrides_target
            continue
        value = word.text
        if value.startswith("-"):
            if _suffix_summary(arguments[index + 1 :]) & (
                _LITERAL_PAIR | _REACH_G | _REACH_GV
            ) or _could_reach_gh_role(
                arguments, index, "pr", any_command=not literal_gh
            ):
                raise ScanFailure("UNKNOWN_GH_OPTION")
            return False
        break
    if index >= len(arguments) or not _could_equal(arguments[index], "pr"):
        return False
    if arguments[index].dynamic or arguments[index].shell_expansion:
        code = "ANSI_C_QUOTE" if arguments[index].ansi_c else "DYNAMIC_PR_ARGUMENT"
        raise ScanFailure(code)
    index += 1

    while index < len(arguments):
        word = arguments[index]
        if word.dynamic or word.shell_expansion:
            if (
                (resolved and word.may_expand_to_multiple_words)
                or _suffix_summary(arguments[index:]) & (_ANY_CREATE | _REACH_R)
                or _could_name_role(word, "create")
                or _could_name_role(word, "new")
                or _could_reach_gh_role(
                    arguments, index, "create", any_command=not literal_gh
                )
            ):
                code = "ANSI_C_QUOTE" if word.ansi_c else "DYNAMIC_PR_ARGUMENT"
                raise ScanFailure(code)
            return False
        option = _gh_global_option(arguments, index)
        if option is not None:
            index, overrides_target = option
            target_override = target_override or overrides_target
            continue
        if word.text.startswith("-"):
            if _suffix_summary(arguments[index + 1 :]) & (
                _ANY_CREATE | _REACH_R | _REACH_RV
            ) or _could_reach_gh_role(
                arguments, index, "create", any_command=not literal_gh
            ):
                raise ScanFailure("UNKNOWN_GH_OPTION")
            return False
        break

    if (
        index < len(arguments)
        and not arguments[index].dynamic
        and not arguments[index].shell_expansion
        and arguments[index].text == "new"
    ):
        raise ScanFailure("PR_CREATE_ALIAS")
    if index >= len(arguments) or not _could_equal(arguments[index], "create"):
        return False
    if arguments[index].dynamic or arguments[index].shell_expansion:
        code = "ANSI_C_QUOTE" if arguments[index].ansi_c else "DYNAMIC_PR_ARGUMENT"
        raise ScanFailure(code)
    if expected_base is not None:
        if target_override:
            raise ScanFailure("TARGET_OVERRIDE")
        _validate_pr_create_target(arguments[index + 1 :], expected_base)
    return True


def _gh_global_option(arguments: list[_Word], index: int) -> tuple[int, bool] | None:
    value = arguments[index].text
    if value in _GH_VALUE_OPTIONS:
        if index + 1 >= len(arguments):
            raise ScanFailure("INCOMPLETE_GH_OPTION")
        if arguments[index + 1].may_expand_to_multiple_words:
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        return index + 2, True
    if (
        value.startswith("--repo=")
        or value.startswith("--hostname=")
        or value.startswith("--config=")
    ):
        return index + 1, True
    if value.startswith("-R") and value != "-R":
        return index + 1, True
    if value in _GH_FLAG_OPTIONS:
        return index + 1, False
    return None


def _validate_pr_create_target(arguments: list[_Word], expected_base: str) -> None:
    bases: list[str] = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        value = word.text

        if word.shell_expansion:
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")

        if value in {"--repo", "-R", "--hostname", "--config"}:
            raise ScanFailure("TARGET_OVERRIDE")
        if (
            value.startswith("--repo=")
            or value.startswith("--hostname=")
            or value.startswith("--config=")
        ):
            raise ScanFailure("TARGET_OVERRIDE")
        if value in {"--head", "-H"} or value.startswith("--head="):
            raise ScanFailure("TARGET_OVERRIDE")
        if value == "--base":
            base, index = _required_static_value(arguments, index, "BASE_OPTION")
            bases.append(base)
            continue
        if value.startswith("--base="):
            if word.dynamic:
                raise ScanFailure("TARGET_BINDING")
            bases.append(value.split("=", 1)[1])
            index += 1
            continue
        if value in _PR_CONTENT_LONG_VALUE_OPTIONS:
            _, index = _required_content_value(arguments, index)
            continue
        if any(
            value.startswith(option + "=") for option in _PR_CONTENT_LONG_VALUE_OPTIONS
        ):
            if word.dynamic:
                raise ScanFailure("DYNAMIC_PR_ARGUMENT")
            index += 1
            continue
        if value.startswith("--"):
            if word.dynamic:
                raise ScanFailure("DYNAMIC_PR_ARGUMENT")
            index += 1
            continue
        if value.startswith("-") and value != "-":
            index = _scan_pr_short_options(arguments, index, bases)
            continue
        if word.dynamic:
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        index += 1

    if bases != [expected_base]:
        raise ScanFailure("TARGET_BINDING")


def _required_static_value(
    arguments: list[_Word], index: int, code: str
) -> tuple[str, int]:
    if index + 1 >= len(arguments):
        raise ScanFailure("INCOMPLETE_GH_OPTION")
    value = arguments[index + 1]
    if value.dynamic or value.shell_expansion:
        raise ScanFailure(code)
    return value.text, index + 2


def _required_content_value(arguments: list[_Word], index: int) -> tuple[str, int]:
    if index + 1 >= len(arguments):
        raise ScanFailure("INCOMPLETE_GH_OPTION")
    value = arguments[index + 1]
    if value.dynamic or value.shell_expansion:
        raise ScanFailure("DYNAMIC_PR_ARGUMENT")
    return value.text, index + 2


def _scan_pr_short_options(arguments: list[_Word], index: int, bases: list[str]) -> int:
    word = arguments[index]
    if word.shell_expansion:
        raise ScanFailure("DYNAMIC_PR_ARGUMENT")
    options = word.text[1:]
    position = 0
    while position < len(options):
        option = options[position]
        remainder = options[position + 1 :]
        if option in {"R", "H"}:
            raise ScanFailure("TARGET_OVERRIDE")
        if option == "B":
            if remainder:
                if word.dynamic:
                    raise ScanFailure("TARGET_BINDING")
                bases.append(remainder)
                return index + 1
            base, next_index = _required_static_value(arguments, index, "BASE_OPTION")
            bases.append(base)
            return next_index
        if option in _PR_CONTENT_SHORT_VALUE_OPTIONS:
            if remainder:
                if word.dynamic:
                    raise ScanFailure("DYNAMIC_PR_ARGUMENT")
                return index + 1
            _, next_index = _required_content_value(arguments, index)
            return next_index
        if option in _PR_BOOLEAN_SHORT_OPTIONS:
            position += 1
            continue
        if word.dynamic:
            raise ScanFailure("DYNAMIC_PR_ARGUMENT")
        return index + 1
    return index + 1


# Issue #287: reachability of a gh pr create invocation across words that are
# not literal. A word that is a glob, a brace expansion or a parameter
# expansion is matched as a pattern against what each role needs, assuming the
# shell options that widen globbing (nocaseglob, globstar, nullglob) are on.
# The scan of a word list runs right to left once per suffix and is cached for
# the duration of one scan_pr_create call.

_MATCH_TEXT_LIMIT = 4096
# Matcher loop steps, including star-run tables, one scan may spend; past it a
# word is assumed to match anything.
_MATCH_STEP_BUDGET = 1 << 20
_OTHER_CHAR = "\x00"

_TRAIT_GH = 1
_TRAIT_OPTION = 2
_TRAIT_PR = 4
_TRAIT_CREATE = 8
_TRAIT_NEW = 16
# The lexical word can produce more than one argument.
_TRAIT_SEVERAL = 32
_ROLE_TRAITS = _TRAIT_PR | _TRAIT_CREATE | _TRAIT_NEW
_FILENAME_GLOB_WITH_EXTENSION = re.compile(
    r"[A-Za-z0-9_./*?+-]*(?:\[[A-Za-z0-9_-]+\][A-Za-z0-9_./*?+-]*)*\.[A-Za-z0-9_]+"
)
_VALUE_TRAITS = {"pr": _TRAIT_PR, "create": _TRAIT_CREATE, "new": _TRAIT_NEW}
# Special parameters whose unquoted expansion holds only digits.
_DIGIT_PARAMETERS = frozenset({"$?", "$#", "$$", "$!"})

# Parse states of `[launcher args] gh [options] pr [options] create|new`.
_REACH_P = 1
_REACH_G = 2
_REACH_GV = 4
_REACH_R = 8
_REACH_RV = 16
_REACH_A = 32
# Summaries the earlier pair scans used, kept so no verdict loosens beyond the
# glob matcher.
_FIRST_CREATE = 64
_ANY_CREATE = 128
_PAIR = 256
_FIRST_LITERAL_CREATE = 512
_LITERAL_PAIR = 1024
_LAUNCHED_GH = 2048

# A suffix is keyed by its first and last word and its length. That identifies
# it because every word list the scanner builds keeps the parser's word order
# and is contiguous: lists that share a first and a last word at the same length
# hold the same words. Entries hold the words, so their ids are not reused
# while cached. A change that reorders or filters words into a new list breaks
# this key.
_suffix_cache: dict[tuple[int, int, int], tuple[_Word, _Word, int]] = {}
_trait_cache: dict[int, tuple[_Word, int]] = {}
_match_steps = [0]


def _clear_scan_caches() -> None:
    _suffix_cache.clear()
    _trait_cache.clear()
    _match_steps[0] = 0


_DYNAMIC_EXPORT = re.compile(
    r"(?:^|[;&|(\n])[ \t]*(?:export|declare|typeset)[ \t]+"
    r"(?:-[a-zA-Z]+[ \t]+)*[^ \t\n;|&=]*[$`]"
)
_ENVIRONMENT_WRITERS = frozenset({"export", "declare", "typeset"})


def _environment_after_assignment(
    environment: _ShellEnvironment, text: str, *, unresolved: bool
) -> _ShellEnvironment:
    name, separator, value = text.partition("=")
    if not separator:
        return environment
    variable = name.removesuffix("+")
    if variable == "PS4":
        return replace(environment, trace_prompt_set=True)
    if variable == "SHELLOPTS" and (
        unresolved or name.endswith("+") or "xtrace" in value.split(":")
    ):
        return replace(environment, startup_xtrace=True)
    return environment


def _environment_after_writer_argument(
    environment: _ShellEnvironment,
    text: str,
    *,
    unresolved: bool,
    fixed_assignment: bool,
) -> _ShellEnvironment:
    # The writers' flags take no separate value. Literal flags and the option
    # terminator leave the state alone; every subsequent word is still checked.
    if unresolved and not fixed_assignment:
        return replace(
            environment, startup_file_unknown=True, trace_prompt_set=True, startup_xtrace=True
        )
    if text == "PS4":
        return replace(environment, trace_prompt_set=True)
    if text == "SHELLOPTS":
        return replace(environment, startup_xtrace=True)
    return _environment_after_assignment(environment, text, unresolved=unresolved)


def _is_exported_function_assignment(value: str) -> bool:
    if not value.startswith("BASH_FUNC_"):
        return False
    name, separator, _ = value.partition("=")
    return bool(separator and name.endswith("%%"))


def _shell_environment(
    command: str, inherited: _ShellEnvironment = _ShellEnvironment()
) -> _ShellEnvironment:
    text = command.replace("\\\n", "")
    text = text.translate({ord(char): None for char in "'\"\\"})
    return replace(
        inherited,
        startup_file_unknown=(
            inherited.startup_file_unknown or "BASH_ENV" in text
            or _DYNAMIC_EXPORT.search(text) is not None
        ),
    )


@dataclass(frozen=True)
class _Automaton:
    table: dict[str, tuple[int, ...]]
    one: tuple[int, ...]
    star: tuple[int, ...]
    anything: tuple[int, ...]
    start: int
    accept: int


def _build_automaton(
    state_count: int,
    step,
    alphabet: str,
    accepting: int,
) -> _Automaton:
    size = 1 << state_count
    chars = tuple(dict.fromkeys(alphabet + "/" + _OTHER_CHAR))

    def apply(mask: int, char: str) -> int:
        result = 0
        for state in range(state_count):
            if mask >> state & 1:
                target = step(state, char)
                if target is not None:
                    result |= 1 << target
        return result

    table = {char: tuple(apply(mask, char) for mask in range(size)) for char in chars}
    nonslash = tuple(char for char in chars if char != "/")

    def closure(mask: int, allowed: tuple[str, ...]) -> int:
        while True:
            grown = mask
            for char in allowed:
                grown |= table[char][mask]
            if grown == mask:
                return mask
            mask = grown

    one = []
    for mask in range(size):
        result = 0
        for char in nonslash:
            result |= table[char][mask]
        one.append(result)
    return _Automaton(
        table=table,
        one=tuple(one),
        star=tuple(closure(mask, nonslash) for mask in range(size)),
        anything=tuple(closure(mask, chars) for mask in range(size)),
        start=1,
        accept=1 << accepting,
    )


def _literal_automaton(value: str) -> _Automaton:
    def step(state: int, char: str) -> int | None:
        if state < len(value) and char == value[state]:
            return state + 1
        return None

    return _build_automaton(len(value) + 1, step, value, len(value))


def _gh_step(state: int, char: str) -> int | None:
    # 0: component start, 1: "g", 2: "gh" (accepting), 3: other component text
    if char == "/":
        return 0
    if state == 0 and char == "g":
        return 1
    if state == 1 and char == "h":
        return 2
    return 3


def _option_step(state: int, char: str) -> int | None:
    if state == 0:
        return 1 if char == "-" else None
    return 1


_GH_AUTOMATON = _build_automaton(4, _gh_step, "gh", 2)
_OPTION_AUTOMATON = _build_automaton(2, _option_step, "-", 1)
_ROLE_AUTOMATA = (
    (_TRAIT_PR, _literal_automaton("pr")),
    (_TRAIT_CREATE, _literal_automaton("create")),
    (_TRAIT_NEW, _literal_automaton("new")),
)


def _text_could_match(
    text: str, automaton: _Automaton, *, glob: bool, dynamic: bool
) -> bool:
    length = len(text)
    allowance = _MATCH_STEP_BUDGET - _match_steps[0]
    if length > _MATCH_TEXT_LIMIT or allowance <= 0:
        return True
    table = automaton.table
    other = table[_OTHER_CHAR]
    states = [0] * (length + 2)
    states[0] = automaton.start
    # End of each star run, built the first time a live state reaches a star.
    # Its cost counts against the budget like the scan itself.
    run_end: list[int] = []
    spent = 0
    bracket_open = 0
    parameter_open = 0
    furthest = 0
    position = 0
    while position < length:
        if position + spent >= allowance:
            _match_steps[0] += position + spent
            return True
        char = text[position]
        if glob and char == "]" and bracket_open:
            states[position + 1] |= bracket_open
            furthest = max(furthest, position + 1)
        if dynamic and char == "}" and parameter_open:
            states[position + 1] |= parameter_open
            furthest = max(furthest, position + 1)
        mask = states[position]
        if not mask:
            if position >= furthest and not bracket_open and not parameter_open:
                break
            position += 1
            continue
        if glob and char == "*":
            if not run_end:
                spent += length
                if position + spent >= allowance:
                    _match_steps[0] += position + spent
                    return True
                run_end = [length] * (length + 1)
                for index in range(length - 1, -1, -1):
                    run_end[index] = (
                        run_end[index + 1] if text[index] == "*" else index
                    )
            end = run_end[position]
            if end - position > 1 or position > 0 and text[position - 1] == "*":
                spread = automaton.anything[mask]
                states[end] |= spread
                furthest = max(furthest, end)
                if end < length and text[end] == "/":
                    states[end + 1] |= spread
                    furthest = max(furthest, end + 1)
            else:
                states[end] |= automaton.star[mask]
                furthest = max(furthest, end)
        elif glob and char == "?":
            states[position + 1] |= automaton.one[mask]
            furthest = max(furthest, position + 1)
        else:
            literal = char.lower() if glob else char
            stepped = table.get(literal, other)[mask]
            if stepped:
                states[position + 1] |= stepped
                furthest = max(furthest, position + 1)
            if glob and char == "[":
                bracket_open |= automaton.one[mask]
            elif glob and char == "\\":
                states[position + 1] |= mask
                furthest = max(furthest, position + 1)
        if dynamic and char == "$" and position + 1 < length:
            following = text[position + 1]
            if following == "{":
                parameter_open |= automaton.anything[mask]
            elif following == "_" or following.isascii() and following.isalpha():
                end = position + 2
                while end < length and (
                    text[end] == "_" or text[end].isascii() and text[end].isalnum()
                ):
                    end += 1
                states[end] |= automaton.anything[mask]
                furthest = max(furthest, end)
            elif following.isascii() and following.isdigit() or (
                following in _PARAMETER_SPECIALS
            ):
                states[position + 2] |= automaton.anything[mask]
                furthest = max(furthest, position + 2)
        if dynamic and char == "~" and (position == 0 or text[position - 1] in "=:"):
            # A tilde prefix, up to the next slash, may be any value (#317).
            end = text.find("/", position + 1)
            end = length if end < 0 else end
            spent += end - position
            if position + spent >= allowance:
                _match_steps[0] += position + spent
                return True
            states[end] |= automaton.anything[mask]
            furthest = max(furthest, end)
        position += 1
    _match_steps[0] += position + spent
    return bool(states[length] & automaton.accept)


def _word_traits(word: _Word) -> int:
    cached = _trait_cache.get(id(word))
    if cached is not None and cached[0] is word:
        return cached[1]
    traits = _compute_word_traits(word)
    _trait_cache[id(word)] = (word, traits)
    return traits


def _compute_word_traits(word: _Word) -> int:
    if word.may_expand_to_multiple_words:
        if (
            word.shell_expansion
            and not word.dynamic
            and not word.quoted
            and _FILENAME_GLOB_WITH_EXTENSION.fullmatch(word.text)
        ):
            # Every result retains the extension and cannot name an execution
            # role. A leading dash can still make a match an option.
            return _TRAIT_OPTION | _TRAIT_SEVERAL
        if (
            word.shell_expansion
            and not word.dynamic
            and not word.quoted
            and not word.nested
            and not word.split_brace
            and not word.ansi_c
            and not _is_brace_text(word.text)
            and "~" not in word.text
        ):
            # Issue #312: every word pathname expansion yields matches the
            # pattern, so the automata a single glob word uses bound each of
            # them; only their number stays open.
            return _pattern_traits(word) | _TRAIT_SEVERAL
        if word.digit_parameter:
            # Digits only: no word for `$!` without a background job, or
            # several digit or empty words when IFS holds a digit, but never
            # gh, pr, create, new or an option.
            return _TRAIT_SEVERAL
        # Other multiword expansions can fill arbitrary argument roles.
        return _TRAIT_GH | _TRAIT_OPTION | _ROLE_TRAITS | _TRAIT_SEVERAL
    text = word.text
    if not word.dynamic and not word.shell_expansion:
        traits = _VALUE_TRAITS.get(text, 0)
        if _basename(text) == "gh":
            traits |= _TRAIT_GH
        if text.startswith("-"):
            traits |= _TRAIT_OPTION
        return traits
    # A dynamic word that is not a glob cannot name pr, create or new; ANSI-C
    # text the parser could not decode can name anything. Arithmetic expansion
    # leaves no trace in the text and can print a negative number, so a
    # dynamic word may always be an option.
    # A brace word, or a piece of one, may become any words.
    role_traits = _ROLE_TRAITS if word.shell_expansion else 0
    several = 0
    if word.split_brace or word.shell_expansion and _is_brace_text(word.text):
        several = _TRAIT_SEVERAL
    if word.ansi_c and word.dynamic:
        return _TRAIT_GH | _TRAIT_OPTION | _ROLE_TRAITS | several
    if word.nested or several:
        return _TRAIT_GH | _TRAIT_OPTION | role_traits | several
    return _pattern_traits(word)


def _pattern_traits(word: _Word) -> int:
    text = word.text
    candidates = [(_TRAIT_GH, _GH_AUTOMATON)]
    if not word.dynamic:
        candidates.append((_TRAIT_OPTION, _OPTION_AUTOMATON))
    if word.shell_expansion:
        candidates.extend(_ROLE_AUTOMATA)
    traits = _TRAIT_OPTION if word.dynamic else 0
    for trait, automaton in candidates:
        if _text_could_match(
            text, automaton, glob=word.shell_expansion, dynamic=word.dynamic
        ):
            traits |= trait
    return traits


def _literal_gh_option_states(value: str) -> tuple[int, int] | None:
    """Return the states after a literal gh option word, before and after pr."""
    if value in _GH_VALUE_OPTIONS:
        return _REACH_GV, _REACH_RV
    if (
        value.startswith(("--repo=", "--hostname=", "--config="))
        or value.startswith("-R")
        and value != "-R"
        or value in _GH_FLAG_OPTIONS
    ):
        return _REACH_G, _REACH_R
    if value.startswith("-"):
        return _REACH_G | _REACH_GV, _REACH_R | _REACH_RV
    return None


# Issue #312: a variable the command itself assigned one plain word. Bash splits
# and globs an unquoted reference to it into exactly that word, so the reference
# is judged as its double-quoted form: only the number of words is settled, and
# every rule for a quoted word of unknown value still applies.
#
# Only the arguments of a program that is known to run none of them are judged so.
# The rules for quoted words miss some words that another program runs, as in
# `"$E" '-Sgh ...'` (#340), so there an unquoted reference stays unsettled.
#
# The variable's own name, outside plain references, stands in the text only
# once, at the assignment, and nothing is settled in a command that may change a
# variable its text does not name.
_REFERENCE = re.compile(
    r"\$(?:([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_])|\{([A-Za-z_][A-Za-z0-9_]*)\})"
)
_PLAIN_VALUE = re.compile(r"[A-Za-z0-9_./:,+@%=-]+")
# The source of a word whose only expansions are plain references.
_REFERENCE_WORD = re.compile(
    rf"(?:[A-Za-z0-9_./:,+@%=-]|{_REFERENCE.pattern}|'[^'\"$]*'"
    rf"|\"(?:[^'\"$`\\]|{_REFERENCE.pattern})*\")+"
)
_LITERAL_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)
_WORD_CHARACTERS = re.compile(r"[A-Za-z0-9_]+")
# Text the settling pass does not read: a backquoted command; a line break after a
# backslash, which joins two lines or, as in a comment, does not; arithmetic and
# subscripts, which evaluate a variable's value as an expression; and the `${...}`
# forms other than `${name}`, some of which do so too, or fail.
_UNREAD_TEXT = re.compile(
    r"`|\S\\\n\S|\(\(|\$\[|[A-Za-z0-9_]\[|\$\{(?![A-Za-z_][A-Za-z0-9_]*\})"
)
# `IFS`, and the variables bash sets itself or whose new value it evaluates.
_SHELL_SET_VARIABLES = frozenset(
    {
        "_", "BASHOPTS", "BASHPID", "BASH_ALIASES", "BASH_ARGC", "BASH_ARGV",
        "BASH_ARGV0", "BASH_CMDS", "BASH_COMMAND", "BASH_EXECUTION_STRING",
        "BASH_LINENO", "BASH_REMATCH", "BASH_SOURCE", "BASH_SUBSHELL",
        "BASH_VERSINFO", "BASH_VERSION", "COLUMNS", "COMPREPLY", "COMP_CWORD",
        "COMP_KEY", "COMP_LINE", "COMP_POINT", "COMP_TYPE", "COMP_WORDBREAKS",
        "COMP_WORDS", "COPROC", "COPROC_PID", "DIRSTACK", "EPOCHREALTIME",
        "EPOCHSECONDS", "EUID", "FUNCNAME", "GROUPS", "HISTCMD", "IFS", "LINENO",
        "LINES", "MAPFILE", "OLDPWD", "OPTARG", "OPTERR", "OPTIND", "PIPESTATUS",
        "PPID", "PWD", "RANDOM", "READLINE_LINE", "READLINE_MARK",
        "READLINE_POINT", "REPLY", "SECONDS", "SHELLOPTS", "SHLVL", "SRANDOM",
        "UID",
    }
)
# Variables that choose the program a name runs, or name a program to start.
_PROGRAM_VARIABLE = re.compile(
    r"PATH|BROWSER|VISUAL|[A-Z_]*(?:PAGER|EDITOR)|(?:GIT|GH)(?:_[A-Z0-9_]*)?"
    r"|LESS(?!ON)[A-Z0-9_]*|MAN(?!AGE|DATORY|IFEST|UAL)[A-Z0-9_]*"
)
# Programs that run none of their arguments, whatever these are, and the forms of
# git, gh and sed that do not: `git -c alias.x=!...`, `git fetch --upload-pack`,
# `gh repo clone -- -u ...` and sed's `e` do.
_RUN_NO_ARGUMENT = frozenset(
    {
        "basename", "cat", "cd", "chmod", "cksum", "cmp", "cp", "cut", "date",
        "diff", "dirname", "du", "echo", "egrep", "fgrep", "file", "grep", "head",
        "jq", "ln", "ls", "md5sum", "mkdir", "mv", "readlink", "realpath", "rm",
        "rmdir", "sha1sum", "sha256sum", "stat", "tail", "tee", "touch", "tr",
        "uniq", "wc",
    }
)
_GIT_READS = frozenset(
    {
        "add", "blame", "cat-file", "check-ignore", "describe", "diff",
        "for-each-ref", "log", "ls-files", "ls-tree", "merge-base", "rev-list",
        "rev-parse", "show", "show-ref", "status",
    }
)
_GH_READS = frozenset(
    {
        ("issue", "list"), ("issue", "view"), ("pr", "checks"), ("pr", "diff"),
        ("pr", "list"), ("pr", "view"), ("run", "list"), ("run", "view"),
    }
)
_SED_PRINTS = re.compile(r"(?:(?:[0-9]+|\$)(?:,(?:[0-9]+|\$))?p(?:;|$))+")
# The builtins but `cd` and `echo`, and three reserved words. Many of them assign a
# variable, or run code, that the text does not name.
_UNREAD_COMMANDS = frozenset(
    {
        ".", ":", "[", "alias", "bg", "bind", "break", "builtin", "caller",
        "command", "compgen", "complete", "compopt", "continue", "coproc",
        "declare", "dirs", "disown", "enable", "eval", "exec", "exit", "export",
        "false", "fc", "fg", "function", "getopts", "hash", "help", "history",
        "jobs", "kill", "let", "local", "logout", "mapfile", "popd", "printf",
        "pushd", "pwd", "read", "readarray", "readonly", "return", "set", "shift",
        "shopt", "source", "suspend", "test", "time", "times", "trap", "true",
        "type", "typeset", "ulimit", "umask", "unalias", "unset", "wait",
    }
)
# Reserved words after which a command starts, and the words that may stand before
# one of them in the same statement.
_COMMAND_INTRODUCERS = frozenset(
    {"!", "do", "elif", "else", "if", "then", "until", "while", "{"}
)
_BEFORE_INTRODUCERS = frozenset({"done", "esac", "fi", "for", "select", "}"})


def _reference_text(source: str, known: dict[str, str]) -> str | None:
    """The one word source becomes, or None unless known gives every reference."""
    if _REFERENCE_WORD.fullmatch(source) is None:
        return None
    names = [first or second for first, second in _REFERENCE.findall(source)]
    if any(name not in known for name in names):
        return None
    if len(source) + sum(len(known[name]) for name in names) > _MATCH_TEXT_LIMIT:
        return None
    text = _REFERENCE.sub(lambda match: known[match[1] or match[2]], source)
    return text.replace("'", "").replace('"', "")


def _names_written(command: str) -> dict[str, int]:
    """How often each name stands in the command other than as `$name` or `${name}`."""
    written: dict[str, int] = {}
    for match in _WORD_CHARACTERS.finditer(command):
        start, end = match.span()
        if command[start - 1 : start] == "$" or (
            command[max(0, start - 2) : start] == "${" and command[end : end + 1] == "}"
        ):
            continue
        written[match[0]] = written.get(match[0], 0) + 1
    return written


def _settle_literal_references(command: str, context: _Context) -> None:
    written = _names_written(command)
    if not _SHELL_SET_VARIABLES.isdisjoint(written) or _UNREAD_TEXT.search(command):
        return
    if any(_PROGRAM_VARIABLE.fullmatch(name) for name in written):
        return
    settled: list[_Word] = []
    if _collect_literal_references(command, context, {}, written, settled):
        for word in settled:
            word.quoted = True
            word.shell_expansion = word.may_expand_to_multiple_words = False


def _collect_literal_references(
    command: str,
    context: _Context,
    known: dict[str, str],
    written: dict[str, int],
    settled: list[_Word],
) -> bool:
    """Collect the unquoted references known settles; False settles none at all."""
    known = dict(known)
    segment: list[_Token] = []
    in_block = joined = ran = False
    line_start = True
    for token in context.tokens + [_Token("OP", -1, -1, ";")]:
        children: list[_Context] = []
        if token.kind == "NESTED" and token.nested is not None:
            children = [token.nested]
        elif token.word is not None:
            children = token.word.nested
        for child in children:
            if not _collect_literal_references(command, child, known, written, settled):
                return False
        if token.kind not in {"OP", "NESTED"}:
            segment.append(token)
            source = command[token.start : token.end]
            if token.word is not None and token.role == "NORMAL" and "$" in source:
                text = _reference_text(source, known)
                if text is not None and (text in _VALUE_TRAITS or _basename(text) == "gh"):
                    return False
            continue
        if segment:
            ran = True
            for (program, _, name), *arguments in _simple_commands(command, segment, known):
                if name is None or name in _UNREAD_COMMANDS:
                    return False
                if _runs_no_argument(program, [text for _, _, text in arguments]):
                    settled += [
                        word
                        for word, source, text in arguments
                        if "$" in source and text is not None
                    ]
            first = segment[0].word
            in_block |= (
                first is not None and not first.quoted and first.text in _ALIASABLE_PREFIXES
            )
            # A statement of its own runs in this shell, unless an error before
            # or in it made bash drop the rest of its line.
            assigned: dict[str, str] = {}
            if line_start and not in_block and not joined and token.value in {";", "\n"}:
                assigned = _literal_assignments(command, segment, known, written)
                known.update(assigned)
            line_start = bool(assigned)
            segment = []
        if token.kind == "NESTED":
            ran, line_start = True, False
        elif token.value in {"&&", "||", "|"}:
            joined, ran = True, False
        elif ran or token.value == ";":
            # A line break, and the `&` of `|&`, leave the list open.
            joined = ran = False
        line_start |= token.value == "\n"
    return True


def _literal_assignments(
    command: str,
    segment: list[_Token],
    known: dict[str, str],
    written: dict[str, int],
) -> dict[str, str]:
    """The variables of a statement that only gives variables one plain word each."""
    assigned: dict[str, str] = {}
    for token in segment:
        match = _LITERAL_ASSIGNMENT.fullmatch(command[token.start : token.end])
        if token.kind != "WORD" or token.role != "NORMAL" or match is None:
            return {}
        value = _reference_text(match[2], known | assigned)
        if (
            value is None
            or _PLAIN_VALUE.fullmatch(value) is None
            or written.get(match[1]) != 1
        ):
            return {}
        assigned[match[1]] = value
    return assigned


def _simple_commands(
    command: str, segment: list[_Token], known: dict[str, str]
) -> list[list[tuple[_Word, str, str | None]]]:
    """The commands of a statement: the words of each, from its program on, with
    their source and their text, or None for a word the gate cannot read."""
    commands: list[list[tuple[_Word, str, str | None]]] = []
    name: str | None = None
    for token in segment:
        word = token.word
        if token.kind != "WORD" or token.role != "NORMAL" or word is None:
            continue
        source = command[token.start : token.end]
        if not word.dynamic and (not word.shell_expansion or source in {"{", "}"}):
            text: str | None = word.text
        else:
            text = _reference_text(source, known)
        if text in _COMMAND_INTRODUCERS and (name is None or name in _BEFORE_INTRODUCERS):
            name = None
        elif name is not None:
            commands[-1].append((word, source, text))
        elif not _is_assignment(word):
            commands.append([(word, source, text)])
            name = text or ""
    return commands


def _runs_no_argument(program: _Word, arguments: list[str | None]) -> bool:
    """Whether a program, named literally, is known to run none of these."""
    if program.dynamic or program.shell_expansion:
        return False
    directory, _, name = program.text.rpartition("/")
    if directory not in {"", "/bin", "/usr/bin"}:
        return False
    if name == "git":
        while arguments[:1] in (["-C"], ["--no-pager"]):
            arguments = arguments[2 if arguments[0] == "-C" else 1 :]
        return bool(arguments) and arguments[0] in _GIT_READS
    if name == "gh":
        return tuple(arguments[:2]) in _GH_READS
    if name == "sed":
        # An option may stand after the operands, and may carry a script.
        return (
            arguments[:1] == ["-n"]
            and len(arguments) > 1
            and _SED_PRINTS.fullmatch(arguments[1] or "") is not None
            and all(text is not None and text[:1] != "-" for text in arguments[2:])
        )
    return name in _RUN_NO_ARGUMENT


def _summary_step(word: _Word, after: int) -> int:
    if not _word_traits(word) & _TRAIT_SEVERAL:
        return _one_word_summary_step(word, after)
    # The word may stand for any run of words that each have its traits,
    # including none. The step only adds states as its input grows, so this
    # stops within one pass per state bit.
    summary = after
    while True:
        grown = after | _one_word_summary_step(word, summary)
        if grown == summary:
            return summary
        summary = grown


def _one_word_summary_step(word: _Word, after: int) -> int:
    traits = _word_traits(word)
    summary = _REACH_A
    if after & _REACH_P or traits & _TRAIT_GH and after & _REACH_G:
        summary |= _REACH_P
    if word.dynamic or word.shell_expansion:
        # The word may vanish, may be an option that takes a value, or may name
        # the role itself.
        before_pr = _REACH_G
        after_pr = _REACH_R
        if traits & _TRAIT_OPTION:
            before_pr |= _REACH_GV
            after_pr |= _REACH_RV
        if traits & _TRAIT_PR:
            before_pr |= _REACH_R
        if traits & (_TRAIT_CREATE | _TRAIT_NEW):
            after_pr |= _REACH_A
        value_before_pr = _REACH_G | _REACH_GV
        value_after_pr = _REACH_R | _REACH_RV
    else:
        option_states = _literal_gh_option_states(word.text)
        if option_states is not None:
            before_pr, after_pr = option_states
        else:
            before_pr = _REACH_R if word.text == "pr" else 0
            after_pr = _REACH_A if word.text in {"create", "new"} else 0
        value_before_pr = _REACH_G
        value_after_pr = _REACH_R
    if before_pr & after:
        summary |= _REACH_G
    if value_before_pr & after:
        summary |= _REACH_GV
    if after_pr & after:
        summary |= _REACH_R
    if value_after_pr & after:
        summary |= _REACH_RV

    summary |= after & (_ANY_CREATE | _PAIR | _LITERAL_PAIR | _LAUNCHED_GH)
    if traits & _TRAIT_CREATE:
        summary |= _FIRST_CREATE | _ANY_CREATE
    if traits & _TRAIT_PR and after & _FIRST_CREATE:
        summary |= _PAIR
    if not word.dynamic:
        if word.text == "create":
            summary |= _FIRST_LITERAL_CREATE
        if word.text == "pr" and after & _FIRST_LITERAL_CREATE:
            summary |= _LITERAL_PAIR
        if _basename(word.text) == "gh":
            summary |= _LAUNCHED_GH
    return summary


def _suffix_summary(words: list[_Word]) -> int:
    if not words:
        return _REACH_A
    last = words[-1]
    count = len(words)
    cached = _suffix_cache.get((id(words[0]), id(last), count))
    if cached is not None and cached[0] is words[0] and cached[1] is last:
        return cached[2]
    summary = _REACH_A
    for index in range(count - 1, -1, -1):
        word = words[index]
        key = (id(word), id(last), count - index)
        cached = _suffix_cache.get(key)
        if cached is not None and cached[0] is word and cached[1] is last:
            summary = cached[2]
            continue
        summary = _summary_step(word, summary)
        _suffix_cache[key] = (word, last, summary)
    return summary


def _could_form_pr_create(words: list[_Word]) -> bool:
    return (
        len(words) >= 2
        and _could_equal(words[0], "pr")
        and _could_equal(words[1], "create")
    )


def _could_follow_gh_to_pr_create(words: list[_Word]) -> bool:
    """Whether gh followed by these words may form `gh … pr create` or
    `gh … pr new`, as after a reserved word an alias may end with gh. gh is
    no literal word there, so a role word of unknown value needs a literal
    partner, as for an executable of unknown value (#321, #325)."""
    if _could_form_pr_create(words):
        return True
    try:
        return _scan_gh(words, literal_gh=False)
    except ScanFailure:
        return True


def _gh_option_successors(word: _Word, index: int) -> tuple[int, int] | tuple[int]:
    """Where gh's next slot may start when the word of unknown value at index is
    one of its options (#325): right after it, or after the next word as its
    value. A word that stays one word and starts with `--repo=`, `--hostname=`
    or `--config=` keeps its own value, as _gh_global_option reads a literal
    one: an expansion that leaves no trace in the text, arithmetic, adds only a
    number, so the `=` remains."""
    if not word.may_expand_to_multiple_words and word.text.startswith(
        ("--repo=", "--hostname=", "--config=")
    ):
        return (index + 1,)
    return (index + 1, index + 2)


def _could_reach_gh_role(
    arguments: list[_Word], index: int, role: str, *, any_command: bool = False
) -> bool:
    """Whether gh's own slots from index may hold pr and then create or new
    (role "pr"), or create or new (role "create"), past its options (#325).

    A word of unknown value may name the role, as _could_name_role reads it, or,
    when its traits allow an option, be one, with or without the next word as
    its value. A literal word is read as _literal_gh_option_states reads it:
    gh's global options as _gh_global_option does, and any other option with
    or without a value.

    With any_command the executable may be any command, or gh is no literal
    word, as after a reserved word an alias may end with it, so as #321 asks
    of such arguments, a word of unknown value in the pr slot needs a literal
    role word after it, only a word of unknown value fills the create slot,
    and an option gh does not know ends the path.

    Each (index, role) state is read once, so the walk stays linear in the
    number of words."""
    later_role = [False] * (len(arguments) + 1)
    if any_command:
        for position in range(len(arguments) - 1, -1, -1):
            later_role[position] = (
                later_role[position + 1]
                or _could_equal(arguments[position], "create")
                or _could_equal(arguments[position], "new")
            )
    seen: set[tuple[int, str]] = set()
    pending = [(index, role)]
    while pending:
        state = pending.pop()
        if state in seen:
            continue
        seen.add(state)
        position, wanted = state
        if position >= len(arguments):
            continue
        word = arguments[position]
        unknown = word.dynamic or word.shell_expansion
        if wanted == "pr":
            if not unknown:
                if word.text == "pr":
                    pending.append((position + 1, "create"))
            elif _could_name_role(word, "pr"):
                if not any_command:
                    pending.append((position + 1, "create"))
                elif word.dynamic and later_role[position + 1]:
                    return True
        elif not unknown:
            if not any_command and word.text in {"create", "new"}:
                return True
        elif (not any_command or word.dynamic) and (
            _could_name_role(word, "create") or _could_name_role(word, "new")
        ):
            return True
        if unknown:
            if _word_traits(word) & _TRAIT_OPTION:
                pending.extend(
                    (successor, wanted)
                    for successor in _gh_option_successors(word, position)
                )
            continue
        try:
            option = _gh_global_option(arguments, position)
        except ScanFailure:
            continue
        if option is not None:
            pending.append((option[0], wanted))
        elif word.text.startswith("-") and not any_command:
            pending.extend(((position + 1, wanted), (position + 2, wanted)))
    return False


def _could_pair_unknown_role(arguments: list[_Word]) -> bool:
    """Whether arguments of an executable that may be gh hold the pairs
    _scan_gh refuses (#321): a quoted word of unknown value in the pr slot with
    a role word after it, or `pr` with one in the create slot. Unlike _scan_gh
    this refuses nothing else, since the executable may be any command. A
    word of unknown value before the slot may be one of gh's options (#325)."""
    return _could_reach_gh_role(arguments, 0, "pr", any_command=True)


def _could_equal(word: _Word, value: str) -> bool:
    return bool(_word_traits(word) & _VALUE_TRAITS[value])


_ROLE_AUTOMATON_BY_TRAIT = dict(_ROLE_AUTOMATA)
_EVAL_AUTOMATON = _literal_automaton("eval")


def _could_be_eval(word: _Word) -> bool:
    """Whether an executable of unknown value may be eval (#321): a
    substitution may be anything, and a fixed part such as a `/` rules it out."""
    if word.nested:
        return True
    return _text_could_match(
        word.text, _EVAL_AUTOMATON, glob=word.shell_expansion, dynamic=word.dynamic
    )


def _could_name_role(word: _Word, value: str) -> bool:
    """Whether a word in one of gh's own slots may be value (#321).

    Word traits keep a quoted word of unknown value from naming pr, create or
    new, since in an ordinary command such words are file names and messages.
    After gh, or a word that may run gh, the word is one argument whose value
    may be the role, so callers ask this only for those slots.
    """
    if _could_equal(word, value):
        return True
    if not word.dynamic or word.digit_parameter:
        return False
    if word.nested:
        return True
    return _text_could_match(
        word.text,
        _ROLE_AUTOMATON_BY_TRAIT[_VALUE_TRAITS[value]],
        glob=word.shell_expansion,
        dynamic=True,
    )


def _could_contain_gh_pr_create(words: list[_Word]) -> bool:
    summary = _suffix_summary(words)
    if summary & _LAUNCHED_GH and any(
        not word.dynamic
        and _basename(word.text) == "gh"
        and _scan_gh(words[index + 1 :])
        for index, word in enumerate(words)
    ):
        return True
    return bool(summary & _REACH_P)


def _reject_launched_pr_create(words: list[_Word]) -> None:
    if _could_contain_gh_pr_create(words):
        raise ScanFailure("UNKNOWN_LAUNCHER")


def _reject_launcher_values(
    words: list[_Word], consumed: list[tuple[int, int]]
) -> None:
    """Refuse a launcher's own words that, with the words after them, may form
    `gh ... pr create`: a function named like the launcher may run them.

    Also refuse any of them that may become no word or several (#312): the
    launcher takes a fixed number of words, so a later word, such as a shell
    given `-c`, may become the program it runs."""
    for start, end in consumed:
        for index in range(start, min(end, len(words))):
            traits = _word_traits(words[index])
            if traits & _TRAIT_SEVERAL:
                raise ScanFailure("UNKNOWN_LAUNCHER")
            if traits & _TRAIT_GH and _could_contain_gh_pr_create(words[index:]):
                raise ScanFailure("UNKNOWN_LAUNCHER")


# A bash sequence expression: integers or single characters, optional step.
_BRACE_SEQUENCE = re.compile(
    r"\{(?:[+-]?\d+\.\.[+-]?\d+|[^{}]\.\.[^{}])(?:\.\.[+-]?\d+)?\}"
)


def _is_brace_text(text: str) -> bool:
    """Whether bash may brace-expand text whose `{` was unquoted.

    A brace group needs a `,` between `{` and `}`, or is a sequence
    expression. Quotes are already removed from the text, so a quoted `,` or
    `}` also counts; that only refuses more."""
    opening = text.find("{")
    closing = text.rfind("}")
    if 0 <= opening < closing and "," in text[opening:closing]:
        return True
    return _BRACE_SEQUENCE.search(text) is not None


def _is_brace_word(word: _Word) -> bool:
    return word.shell_expansion and _is_brace_text(word.text)


def _shell_positional_arguments(
    arguments: list[_Word], script: _Word | None
) -> list[_Word]:
    if script is None:
        return arguments
    for index, word in enumerate(arguments):
        if word is script:
            return arguments[index + 1 :]
    return arguments


def _has_remaining_gh(words: list[_Word], index: int) -> bool:
    return any(
        not word.dynamic and not word.shell_expansion and _basename(word.text) == "gh"
        for word in words[index:]
    )


def _is_assignment(word: _Word) -> bool:
    return word.assignment


def _is_target_assignment(word: _Word) -> bool:
    name = _env_assignment_name(word)
    return _is_assignment(word) and name is not None and is_target_environment_name(name)


def _is_trusted_git_path_assignment(word: _Word) -> bool:
    return (
        _is_assignment(word)
        and not word.quoted
        and not word.dynamic
        and not word.shell_expansion
        and word.text == _TRUSTED_GIT_PATH_ASSIGNMENT
    )


def _env_assignment_name(word: _Word) -> str | None:
    match = _ENV_ASSIGNMENT.match(word.text)
    return None if match is None else match.group(1)


def is_target_environment_name(name: str) -> bool:
    if name == "PATH" or name.startswith(("LD_", "DYLD_")):
        return True
    if name.startswith("GIT_"):
        return name not in _SAFE_GIT_ENV_NAMES
    return name in TARGET_ENV_NAMES


def _basename(value: str) -> str:
    return value.rsplit("/", 1)[-1]


_HINT_FRAME_LIMIT = MAX_RECURSION + 1
_HINT_CAPTURE_LIMIT = MAX_COMMAND_BYTES


@dataclass(frozen=True)
class _HintHeredoc:
    delimiter: str
    strip_tabs: bool
    expands: bool
    inherited_stdin: bool
    environment: _ShellEnvironment


@dataclass
class _HintFrame:
    kind: str = "COMMAND"
    terminator: str | None = None
    compound: bool = False
    phase: str = "EXEC"
    quote: str | None = None
    chars: list[str] = field(default_factory=list)
    name_ends: list[int] = field(default_factory=list)
    started: bool = False
    quoted: bool = False
    dynamic: bool = False
    may_expand_to_multiple_words: bool = False
    shell_expansion: bool = False
    glob_bracket_open: bool = False
    brace: bool = False
    groups: int = 0
    assignment: bool = False
    assignment_prefix_valid: bool = True
    truncated: bool = False
    skip_operand: str | None = None
    saved_phase: str = "EXEC"
    heredocs: list[_HintHeredoc] = field(default_factory=list)
    arithmetic_depth: int = 0
    # The depth before each `$((` opened (see _Parser._parse_arithmetic).
    arithmetic_opens: list[int] = field(default_factory=lambda: [0])
    # The current command's stdin is visibly fed, and a shell or `source` in it
    # was given a word of unknown value.
    fed: bool = False
    pipeline_stdin: bool = False
    inherited_stdin: bool = False
    shell_unknown: bool = False
    # The static arguments of an executable of unknown value, None when the
    # executable is known (#321): each as the joined reading keeps it, and as
    # read with the text of an expansion that names gh (#325).
    unknown_arguments: list[tuple[str, str]] | None = None
    # That executable is `[`, which only looks unknown and is no eval (#340).
    test_command: bool = False
    shell_script: str | None = None
    eval_arguments: list[str] | None = None
    env_split_text: str | None = None
    env_split_arguments: list[_Word] = field(default_factory=list)
    shell_option: str = ""
    environment: _ShellEnvironment = _ShellEnvironment()
    entry_environment: _ShellEnvironment = _ShellEnvironment()
    command_environment: _ShellEnvironment | None = None
    writer_environment: _ShellEnvironment | None = None
    changes_directory: bool = False
    command_word_seen: bool = False
    # The last operator was `|` and no word has followed it yet.
    after_pipe: bool = False
    # Only a shell consumes startup files as part of command launch.
    shell_command: bool = False
    # Progress through `<word that may be gh> [options] pr create` (see
    # _track_launched_gh).
    gh_state: int = 0
    gh_option: bool = False
    # A word of unknown value stood in gh's pr slot after a word that may run
    # gh, so a later create or new pairs with it (#321).
    gh_unknown_pr: bool = False

    def reset_word(self) -> None:
        self.chars.clear()
        self.name_ends.clear()
        self.started = False
        self.quoted = False
        self.dynamic = False
        self.may_expand_to_multiple_words = False
        self.shell_expansion = False
        self.glob_bracket_open = False
        self.brace = False
        self.groups = 0
        self.assignment = False
        self.assignment_prefix_valid = True
        self.truncated = False


# A shell whose command ends in one of these phases has no operand left and
# reads its commands from stdin.
_HINT_STDIN_SHELL_PHASES = frozenset(
    {"SHELL_OPTION", "SHELL_OPTION_VALUE", "SHELL_OPERAND"}
)
# Phases where a process substitution would be a shell's or source's script or
# option value: a /dev/fd path another command writes.
_HINT_SCRIPT_PHASES = _HINT_STDIN_SHELL_PHASES | {"SOURCE_OPERAND", "MULTI_CALL"}
_HINT_ASSIGNMENT_PHASES = frozenset({
    "BUILTIN", "COMMAND", "COPROC", "EXEC", "EXEC_OPTION", "TIME_OPTION", "WRAPPED_EXEC",
    "WRAPPER_ARGS",
})
_HINT_EXECUTABLE_PHASES = _HINT_ASSIGNMENT_PHASES | {"COPROC_NAME", "ENV", "ENV_COMMAND", "MULTI_CALL"}
# Phases whose word is a launcher's option value.
_HINT_VALUE_PHASES = frozenset({"ENV_VALUE", "EXEC_VALUE", "TIME_VALUE"})
_HINT_ARGUMENT_PHASES = frozenset({"COMMAND_ARGUMENTS", "UNKNOWN_WRAPPER"})
# Bits of _HintFrame.gh_state: after a word that may be gh (a launcher's option
# value, an executable of unknown value, a reserved word an alias may end with
# gh), after an argument of unknown value, and after either one and `pr`.
_HINT_GH = 1
_HINT_GH_PR = 2
_HINT_ARGUMENT = 4
_HINT_ARGUMENT_PR = 8


def _has_glob_character(text: str) -> bool:
    return any(char in text for char in "*?[{}")


@dataclass
class _HintWork:
    pending: list[tuple[str, bool, _ShellEnvironment]] = field(default_factory=list)
    queued_bytes: int = 0
    split_tokens: int = 0

    def add(
        self, script: str, *, inherited_stdin: bool = False,
        environment: _ShellEnvironment = _ShellEnvironment(),
    ) -> bool:
        """Queue a script with the input supplied by its parent command."""
        encoded = len(script.encode("utf-8", "surrogatepass"))
        if (
            len(self.pending) >= MAX_TOKENS
            or self.queued_bytes + encoded > _HINT_CAPTURE_LIMIT
        ):
            return False
        self.pending.append((script, inherited_stdin, environment))
        self.queued_bytes += encoded
        return True

    def pop(self) -> tuple[str, bool, _ShellEnvironment]:
        script, inherited_stdin, environment = self.pending.pop()
        self.queued_bytes -= len(script.encode("utf-8", "surrogatepass"))
        return script, inherited_stdin, environment


class _StreamingHint:
    """Find a candidate without building an AST for the entire input."""

    def __init__(
        self, command: str, work: _HintWork, *, inherited_stdin: bool,
        environment: _ShellEnvironment = _ShellEnvironment(),
    ) -> None:
        self.command = command
        self.length = len(command)
        self.index = 0
        self.frames = [
            _HintFrame(
                inherited_stdin=inherited_stdin,
                environment=environment,
                entry_environment=environment,
            )
        ]
        self.overflow_depth = 0
        self.overflow = _HintFrame(terminator=")")
        self.overflow_checkpoints: list[tuple[int, _HintFrame]] = []
        self.lost_context = False
        self.work = work
        self.has_function_definition = False

    def run(self) -> bool:
        while self.index < self.length:
            if self.lost_context:
                return True
            frame = self.overflow if self.overflow_depth else self.frames[-1]
            if frame.kind == "ARITHMETIC":
                if self._scan_arithmetic_char(frame):
                    return True
            elif self._scan_command_char(frame):
                return True
        if self.lost_context or (self.overflow_depth and self._end_command(self.overflow)):
            return True
        return any(self._end_command(frame) for frame in self.frames)

    def _scan_command_char(self, frame: _HintFrame) -> bool:
        char = self.command[self.index]
        if frame.quote == "SINGLE":
            if char == "'":
                frame.quote = None
                self.index += 1
            else:
                self._append(frame, char)
                self.index += 1
            return False
        if frame.quote == "DOUBLE":
            if char == '"':
                frame.quote = None
                self.index += 1
                return False
            if char == "\\":
                following = self._peek(1)
                if following in {"$", "`", '"', "\\"}:
                    self._append(frame, following)
                    self.index += 2
                elif following == "\n":
                    self.index += 2
                else:
                    self._append(frame, "\\")
                    self.index += 1
                return False
            if self.command.startswith("$((", self.index):
                frame.dynamic = True
                self.index += 3
                self._push_arithmetic()
                return False
            if self.command.startswith("$(", self.index):
                frame.dynamic = True
                frame.name_ends.append(len(frame.chars))
                self.index += 2
                self._push_command(")")
                return False
            if char == "`":
                frame.dynamic = True
                frame.name_ends.append(len(frame.chars))
                return self._scan_backquote()
            if char == "$":
                frame.dynamic = True
                try:
                    end = _dollar_region_end(self.command, self.index, quoted=True)
                except ScanFailure:
                    return True
                frame.may_expand_to_multiple_words |= _quoted_parameter_expands_to_multiple_words(
                    self.command, self.index, end
                )
                if end is not None:
                    for piece in self.command[self.index : end]:
                        self._append(frame, piece)
                    self.index = end
                    return False
                _note_name_end(frame.name_ends, len(frame.chars), self.command, self.index)
            self._append(frame, char)
            self.index += 1
            return False

        if frame.terminator is not None and char == frame.terminator:
            # The group boundaries the parser refuses (see _Parser._parse_group);
            # ending the command first records a delimiter word it finishes.
            if self._end_command(frame) or frame.heredocs:
                return True
            self.index += 1
            self._pop_frame()
            return False
        if char in " \t":
            if self._finish_word(frame):
                return True
            self.index += 1
            return False
        if char == "\\" and self._peek(1) == "\n":
            self.index += 2
            return False
        if frame.phase == "EXEC" and not frame.started and frame.skip_operand is None:
            header = _FUNCTION_HEADER.match(self.command, self.index)
            if header is not None:
                if self._in_parenthesized_group():
                    return True
                self.has_function_definition = True
                self.index = header.end()
                return False
        if char == "#" and not frame.started:
            newline = self.command.find("\n", self.index)
            self.index = self.length if newline < 0 else newline
            return False
        if char == "\n":
            ancestors = self.frames if self.overflow_depth else self.frames[:-1]
            if any(ancestor.heredocs for ancestor in ancestors):
                return True
            if frame.after_pipe and not frame.started:
                # A line break right after `|` continues the pipeline.
                self.index += 1
                if frame.heredocs and self._consume_heredocs(frame):
                    return True
                return False
            if self._end_command(frame):
                return True
            self.index += 1
            if frame.heredocs and self._consume_heredocs(frame):
                return True
            frame.phase = "EXEC"
            frame.skip_operand = None
            return False
        redirection = self._redirection()
        if redirection is not None:
            descriptor = None
            if self._is_numeric_fd(frame):
                descriptor = "".join(frame.chars).lstrip("0") or "0"
                frame.reset_word()
            elif self._finish_word(frame):
                return True
            process_substitution = (
                redirection in {"<", ">"} and self._peek(len(redirection)) == "("
            )
            if process_substitution and (
                frame.phase in _HINT_SCRIPT_PHASES or frame.environment.startup_file_unknown
            ):
                return True
            frame.saved_phase = frame.phase
            frame.skip_operand = "HEREDOC" if redirection in {"<<", "<<-"} else "REDIR"
            if (
                _supplies_input(redirection, descriptor)
                and not process_substitution
                and not (redirection == "<" and self._redirects_from_dev_null())
            ):
                frame.fed = True
            if frame.skip_operand == "HEREDOC":
                frame.saved_phase += "\t" if redirection == "<<-" else ""
            self.index += len(redirection)
            return False
        operator = self._operator()
        if operator is not None:
            if operator == "&" and frame.after_pipe and not frame.started:
                # `|&` pipes stderr too; the next command is still fed.
                self.index += 1
                return False
            if self._end_command(frame, isolated=operator in _ISOLATED_COMMAND_OPERATORS):
                return True
            frame.phase = "EXEC"
            frame.skip_operand = None
            frame.pipeline_stdin = operator == "|"
            frame.fed = frame.pipeline_stdin
            frame.after_pipe = frame.pipeline_stdin
            self.index += len(operator)
            return False
        if self.command.startswith("$((", self.index):
            frame.started = True
            frame.dynamic = frame.may_expand_to_multiple_words = True
            self.index += 3
            self._push_arithmetic()
            return False
        if self.command.startswith("$(", self.index):
            frame.started = True
            frame.dynamic = frame.may_expand_to_multiple_words = True
            self.index += 2
            self._push_command(")")
            return False
        if char == "`":
            frame.started = True
            frame.dynamic = frame.may_expand_to_multiple_words = True
            return self._scan_backquote()
        if char == "(" and self._peek(1) == "(" and not frame.started:
            self.index += 2
            self._push_arithmetic(compound=True)
            return False
        # The parser's rule for a `(` after a word inside a `)` group.
        if char == "(" and frame.started and (
            self.overflow_depth or any(f.terminator == ")" for f in self.frames)
        ):
            return True
        if char == "(" and not frame.started:
            process_substitution = (
                frame.skip_operand == "REDIR"
                and self.index > 0
                and self.command[self.index - 1] in "<>"
            )
            self.index += 1
            self._push_command(")", compound=not process_substitution)
            return False
        if char == ")":
            # A `)` that closes no frame ends a case pattern, or a line bash
            # refuses to run, so no shell before it reads stdin.
            if self._finish_word(frame) or not self._check_command_script(
                frame, isolated=True
            ):
                return True
            frame.fed = False
            frame.pipeline_stdin = False
            frame.shell_unknown = False
            frame.unknown_arguments = None
            frame.after_pipe = False
            frame.shell_command = False
            frame.command_environment = None
            frame.writer_environment = None
            frame.changes_directory = False
            frame.command_word_seen = False
            frame.gh_state = 0
            frame.gh_option = False
            frame.gh_unknown_pr = False
            frame.phase = "EXEC"
            self.index += 1
            return False
        if char == "\\":
            frame.started = True
            following = self._peek(1)
            if following:
                if following != "\n":
                    frame.quoted = True
                    self._append(frame, following)
                self.index += 2
            else:
                frame.quoted = True
                self.index += 1
            return False
        if char == "'":
            frame.started = True
            frame.quoted = True
            if not frame.assignment:
                frame.assignment_prefix_valid = False
            frame.quote = "SINGLE"
            self.index += 1
            return False
        if char == '"':
            frame.started = True
            frame.quoted = True
            if not frame.assignment:
                frame.assignment_prefix_valid = False
            frame.quote = "DOUBLE"
            self.index += 1
            return False
        if frame.phase in {
            "SHELL_SCRIPT", "EVAL_ARGUMENTS", "TRAP_OPTION", "TRAP_ACTION"
        } and self.command.startswith(
            "$'", self.index
        ):
            return self._read_ansi_script_word(frame)
        if char == "$":
            frame.dynamic = True
            frame.may_expand_to_multiple_words |= _starts_field_splitting_expansion(
                self.command, self.index
            )
            if not frame.assignment:
                frame.assignment_prefix_valid = False
            try:
                end = _dollar_region_end(self.command, self.index, quoted=False)
            except ScanFailure:
                return True
            if end is not None:
                if self.command[self.index + 1] == "{":
                    frame.brace = True
                frame.started = True
                for piece in self.command[self.index : end]:
                    self._append(frame, piece)
                self.index = end
                return False
        if char == "~" and (
            not frame.started
            or frame.assignment
            and _previous_logical_character(self.command, self.index) in ("=", ":")
        ):
            # The parser's rule for a tilde prefix (#317, #321).
            frame.dynamic = frame.shell_expansion = True
        if char in "?*+@!" and self._peek(1) == "(":
            return True
        frame.shell_expansion |= char in "*?[{}"
        if char in "*?" or (char == "]" and frame.glob_bracket_open):
            frame.may_expand_to_multiple_words = True
        frame.glob_bracket_open |= char == "["
        if char in "{}":
            frame.brace = True
        if char == "{":
            frame.groups += 1
        elif char == "}" and frame.groups:
            frame.groups -= 1
        if (
            char == "="
            and not frame.assignment
            and frame.assignment_prefix_valid
            and not frame.dynamic
            and not frame.truncated
            and re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*\+?", "".join(frame.chars)
            )
        ):
            frame.assignment = True
        frame.started = True
        self._append(frame, char)
        self.index += 1
        return False

    def _scan_arithmetic_char(self, frame: _HintFrame) -> bool:
        char = self.command[self.index]
        if char in {"'", '"', "["}:
            try:
                self.index = _arithmetic_literal_end(self.command, self.index)
            except ScanFailure:
                return True
            return False
        if char == "\\":
            self.index += min(2, self.length - self.index)
            return False
        if self.command.startswith("$((", self.index):
            frame.arithmetic_opens.append(frame.arithmetic_depth)
            frame.arithmetic_depth += 2
            self.index += 3
            return False
        if self.command.startswith("$(", self.index):
            self.index += 2
            self._push_command(")")
            return False
        if char == "`":
            return self._scan_backquote()
        if char == "$":
            try:
                end = _dollar_region_end(self.command, self.index, quoted=False)
            except ScanFailure:
                return True
            if end is not None:
                self.index = end
                return False
        if char == "(":
            frame.arithmetic_depth += 1
        elif char == ")":
            frame.arithmetic_depth -= 1
            if (
                frame.arithmetic_depth == frame.arithmetic_opens[-1] + 1
                and self._peek(1) != ")"
            ):
                return True
            if frame.arithmetic_depth == frame.arithmetic_opens[-1]:
                frame.arithmetic_opens.pop()
            if frame.arithmetic_depth == 0:
                self.index += 1
                self._pop_frame()
                return False
        self.index += 1
        return False

    def _in_parenthesized_group(self) -> bool:
        return self.overflow_depth > 0 or any(
            frame.terminator == ")" for frame in self.frames
        )

    def _scan_backquote(self) -> bool:
        frame = self.overflow if self.overflow_depth else self.frames[-1]
        parser = _Parser(self.command, _Budget(environment=frame.environment))
        parser.index = self.index
        if self._in_parenthesized_group():
            parser.groups.append((")", []))
        try:
            context = parser._parse_backquote(0, allow_unclosed=True)
            if (
                any(frame.heredocs for frame in self.frames) or self.overflow.heredocs
            ) and self.command.find("\n", self.index, parser.index) >= 0:
                return True
            self.index = parser.index
            return _scan_parsed_context(
                context, parser.budget, inherited_stdin=frame.inherited_stdin or frame.fed
            )
        except (RecursionError, ScanFailure):
            return True

    def _redirects_from_dev_null(self) -> bool:
        """Whether the `<` at the cursor reads the unquoted word /dev/null."""
        index = self.index + 1
        while index < self.length and self.command[index] in " \t":
            index += 1
        end = index + len("/dev/null")
        return self.command.startswith("/dev/null", index) and (
            end >= self.length or self.command[end] in " \t\n;&|)"
        )

    def _finish_word(self, frame: _HintFrame) -> bool:
        if not frame.started:
            return False
        frame.after_pipe = False
        text = "".join(frame.chars)
        if "BASH_CMDS" in text:
            # The parser's rule for the command hash table (#321).
            return True
        if _unquoted_case(
            text, quoted=frame.quoted, dynamic=frame.dynamic
        ) and self._in_parenthesized_group():
            return True
        if frame.skip_operand is not None:
            if frame.skip_operand == "HEREDOC":
                if frame.truncated or len(frame.heredocs) >= MAX_TOKENS:
                    return True
                strip_tabs = frame.saved_phase.endswith("\t")
                if (
                    frame.dynamic
                    or "\n" in text
                    or (strip_tabs and text.startswith("\t"))
                ):
                    # A delimiter the parser refuses (see _parse_redirection).
                    return True
                if self.overflow_depth or any(
                    ancestor.terminator == "`" for ancestor in self.frames
                ):
                    # A heredoc inside backticks, or nested too deep to tell.
                    return True
                frame.heredocs.append(
                    _HintHeredoc(
                        delimiter=text,
                        strip_tabs=strip_tabs,
                        expands=not frame.quoted,
                        inherited_stdin=frame.inherited_stdin or frame.pipeline_stdin,
                        environment=frame.environment,
                    )
                )
            frame.phase = frame.saved_phase.rstrip("\t")
            frame.skip_operand = None
            frame.reset_word()
            return False

        # The same rule as the parser's: a brace word may become any words, so
        # it is a candidate wherever it stands.
        if frame.brace and (
            _is_brace_text(text) or frame.groups > 0 and text != "{"
        ):
            return True
        static = not frame.dynamic and not frame.truncated
        name = _basename(text) if static else ""
        executable_gh = static and name == "gh"
        slot = frame.phase
        prefix_assignment = frame.assignment and slot in _HINT_ASSIGNMENT_PHASES
        # A leading shell assignment keeps its value outside argv.
        if frame.may_expand_to_multiple_words and (
            frame.command_word_seen or not prefix_assignment
        ):
            if (
                slot != "COMMAND_ARGUMENTS"
                or not static
                or not frame.shell_expansion
                or frame.quoted
                or frame.gh_state
                or not _FILENAME_GLOB_WITH_EXTENSION.fullmatch(text)
            ):
                return True
            # There is no earlier executable candidate, and this argument
            # cannot introduce one even if it becomes several arguments.
            frame.reset_word()
            return False
        frame.command_word_seen |= not prefix_assignment
        env_assignment = slot in {"ENV", "ENV_COMMAND"} and _ENV_ASSIGNMENT.match(text) is not None
        if frame.env_split_text is not None:
            self.work.split_tokens += 1
            if frame.truncated or self.work.split_tokens > MAX_TOKENS:
                return True
            frame.env_split_arguments.append(
                _Word(
                    text,
                    quoted=frame.quoted,
                    dynamic=frame.dynamic,
                    assignment=frame.assignment,
                    shell_expansion=frame.shell_expansion,
                    may_expand_to_multiple_words=frame.may_expand_to_multiple_words,
                )
            )
        unresolved = not static or frame.shell_expansion
        invocation_environment = frame.command_environment or frame.environment
        if prefix_assignment or env_assignment:
            environment = _environment_after_assignment(
                invocation_environment, text, unresolved=unresolved
            )
            if environment != invocation_environment:
                frame.command_environment = environment
                invocation_environment = environment
        if frame.writer_environment is not None:
            frame.writer_environment = _environment_after_writer_argument(
                frame.writer_environment,
                text,
                unresolved=unresolved,
                fixed_assignment=frame.assignment,
            )
        trace_prompt_set = invocation_environment.trace_prompt_set
        directory_unknown = invocation_environment.directory_unknown
        if slot in {"ENV", "ENV_COMMAND"} and _is_exported_function_assignment(text):
            return True
        executable_slot = (
            slot in _HINT_EXECUTABLE_PHASES and not (frame.assignment or env_assignment)
        )
        if executable_slot and unresolved:
            if invocation_environment.startup_xtrace or (
                not static and self.has_function_definition
            ):
                return True
            frame.changes_directory = True
            frame.shell_unknown = True
            if not (static and not frame.quoted and text in _ALIASABLE_PREFIXES):
                frame.unknown_arguments = []
                frame.test_command = static and text in _TEST_COMMANDS
        elif frame.unknown_arguments is not None and not prefix_assignment:
            # The parser's rule for an executable of unknown value (see
            # _may_run_arguments_as_code): a static argument with a blank or
            # shell syntax that names gh is read as a script, and the
            # arguments are joined as eval would join them when the command
            # ends. The hint keeps no substitution text, so any such
            # executable may be eval. An argument with an expansion whose
            # text names gh is also read as its text, as the parser reads it,
            # while the first joined reading keeps it one unknown word (#325).
            # One that may hold code in the program's own form is refused
            # unread (#340).
            named_text = _text_with_name_ends(frame.chars, frame.name_ends)
            if len(frame.unknown_arguments) >= MAX_TOKENS or (
                not frame.test_command and _may_hold_code_naming_gh(named_text or text)
            ):
                return True
            if unresolved and not _GH_WORD.search(text):
                frame.unknown_arguments.append((_UNKNOWN_WORD, _UNKNOWN_WORD))
            else:
                frame.unknown_arguments.append(
                    (_UNKNOWN_WORD if unresolved else text, text)
                )
                if (
                    not _PLAIN_WORD.fullmatch(text)
                    and _GH_WORD.search(text)
                    and not self.work.add(text)
                ):
                    return True
        if prefix_assignment:
            pass
        elif frame.phase in {"EXEC", "WRAPPED_EXEC", "ENV_COMMAND", "BUILTIN"}:
            if env_assignment:
                pass
            elif not static:
                frame.phase = "UNKNOWN_WRAPPER"
            elif frame.phase == "BUILTIN" and text == "--":
                # builtin ends its options at `--`, as _skip_builtin reads it.
                frame.phase = "WRAPPED_EXEC"
            elif self._enter_executable(frame, name, executable_gh):
                return True
        elif frame.phase == "COMMAND":
            if not static:
                frame.phase = "UNKNOWN_WRAPPER"
            elif text == "--":
                frame.phase = "WRAPPED_EXEC"
            elif text == "-p":
                pass
            elif text.startswith("-"):
                frame.phase = "UNKNOWN_WRAPPER"
            elif self._enter_executable(frame, name, executable_gh):
                return True
        elif frame.phase == "ENV":
            short_option = _env_short_option(text)
            long_option = _env_long_option(text)
            if long_option == "--chdir" or (
                short_option is not None and short_option[0] == "C"
            ):
                if unresolved:
                    return True
                frame.command_environment = replace(invocation_environment, directory_unknown=True)
            split_option = (
                short_option is not None and short_option[0] == "S"
                or long_option == _ENV_SPLIT_LONG_OPTION
            )
            split_attached: str | None = None
            if (
                short_option is not None
                and short_option[0] == "S"
                and short_option[1]
            ):
                split_attached = short_option[1]
            elif long_option == _ENV_SPLIT_LONG_OPTION and "=" in text:
                split_attached = text.split("=", 1)[1]
            if env_assignment or (
                static
                and (
                    text == "-"
                    or short_option == ("flag", "")
                    or long_option is not None
                    and long_option
                    not in _ENV_LONG_VALUE_OPTIONS | {_ENV_SPLIT_LONG_OPTION}
                )
            ):
                pass
            elif not static:
                if split_option:
                    return True
                frame.phase = "UNKNOWN_WRAPPER"
            elif text == "--":
                frame.phase = "ENV_COMMAND"
            elif split_option:
                if split_attached is None:
                    frame.phase = "ENV_SPLIT_VALUE"
                elif self._consume_env_split_hint(frame, split_attached):
                    return True
            elif (
                short_option is not None
                and short_option[0] in {"u", "C"}
                and not short_option[1]
                or long_option in _ENV_LONG_VALUE_OPTIONS and "=" not in text
            ):
                frame.phase = "ENV_VALUE"
            elif short_option is not None or long_option is not None:
                pass
            elif text.startswith("-"):
                frame.phase = "UNKNOWN_WRAPPER"
            elif self._enter_executable(frame, name, executable_gh):
                return True
        elif frame.phase == "ENV_VALUE":
            frame.phase = "ENV"
        elif frame.phase == "ENV_SPLIT_VALUE":
            if not static or self._consume_env_split_hint(frame, text):
                return True
        elif frame.phase == "EXEC_OPTION":
            if not static:
                frame.phase = "UNKNOWN_WRAPPER"
            elif text == "--":
                frame.phase = "WRAPPED_EXEC"
            elif text.startswith("-") and text != "-":
                short = text[1:]
                alternate_name = short.find("a")
                flag_prefix = short if alternate_name < 0 else short[:alternate_name]
                if any(flag not in "cl" for flag in flag_prefix):
                    frame.phase = "UNKNOWN_WRAPPER"
                elif alternate_name == len(short) - 1:
                    frame.phase = "EXEC_VALUE"
            elif self._enter_executable(frame, name, executable_gh):
                return True
        elif frame.phase == "EXEC_VALUE":
            frame.phase = "EXEC_OPTION"
        elif frame.phase == "TIME_OPTION":
            if not static:
                frame.phase = "UNKNOWN_WRAPPER"
            elif text in _TIME_FLAGS:
                pass
            elif text in _TIME_VALUE_OPTIONS:
                frame.phase = "TIME_VALUE"
            elif (
                text.startswith("--format=")
                or text.startswith("--output=")
                or len(text) > 2
                and text[:2] in {"-f", "-o"}
            ):
                pass
            elif text == "--":
                frame.phase = "WRAPPED_EXEC"
            elif text.startswith("-"):
                frame.phase = "UNKNOWN_WRAPPER"
            elif self._enter_executable(frame, name, executable_gh):
                return True
        elif frame.phase == "TIME_VALUE":
            frame.phase = "TIME_OPTION"
        elif frame.phase.startswith("CODE_OPTIONS:"):
            # The parser's rule for a builtin that runs code through an option
            # (#321): a word of unknown value may be that option.
            if executable_gh or unresolved or _names_code_option(
                text, frame.phase.partition(":")[2]
            ):
                return True
        elif frame.phase in {"TRAP_OPTION", "TRAP_ACTION"}:
            # The parser's rule for trap (#321, see _trap_action): its action
            # is read like eval's arguments, and a value it cannot know refused.
            if unresolved:
                return True
            if frame.phase == "TRAP_OPTION" and text == "--":
                frame.phase = "TRAP_ACTION"
            else:
                if text != "-" and not (
                    frame.phase == "TRAP_OPTION" and text.startswith("-")
                ):
                    frame.eval_arguments = [text]
                frame.phase = "COMMAND_ARGUMENTS"
        elif frame.phase in _HINT_ARGUMENT_PHASES:
            if executable_gh:
                return True
            if frame.shell_script is not None and static and _is_device_path(
                text, fed=frame.fed or frame.inherited_stdin
            ):
                frame.fed = True
        elif frame.phase == "SHELL_OPTION":
            if unresolved:
                # An unresolved option can change how the shell reads its code.
                return True
            elif text in _SHELL_EXIT_OPTIONS:
                frame.phase = "UNKNOWN_WRAPPER"
            elif _has_stdin_option(text) or _shell_option_reads_descriptor(
                text, directory_unknown=directory_unknown
            ):
                return True
            elif trace_prompt_set and _has_trace_option(text):
                return True
            else:
                action = _shell_option_action(text)
                if _shell_option_reads_descriptor(text, fed=True):
                    frame.shell_unknown = True
                if action == "script":
                    frame.phase = "SHELL_SCRIPT"
                elif action == "end":
                    if text in {"--", "-", "+"}:
                        frame.phase = "SHELL_OPERAND"
                    else:
                        if executable_gh or _is_device_path(
                            text, directory_unknown=directory_unknown
                        ):
                            return True
                        if _names_unknown_file(text):
                            frame.shell_unknown = True
                        frame.phase = "UNKNOWN_WRAPPER"
                elif action == "value":
                    frame.shell_option = text
                    frame.phase = "SHELL_OPTION_VALUE"
        elif frame.phase == "SHELL_OPTION_VALUE":
            if (
                unresolved
                or executable_gh
                or _shell_option_reads_descriptor(
                    frame.shell_option, text, directory_unknown=directory_unknown
                )
                or trace_prompt_set and _has_trace_option(frame.shell_option, text)
            ):
                return True
            if _shell_option_reads_descriptor(frame.shell_option, text, fed=True):
                frame.shell_unknown = True
            frame.shell_option = ""
            frame.phase = "SHELL_OPTION"
        elif frame.phase == "SHELL_OPERAND":
            if unresolved or _has_glob_character(text):
                if directory_unknown:
                    return True
                frame.shell_unknown = True
            elif executable_gh or _is_device_path(text, directory_unknown=directory_unknown):
                return True
            elif _names_unknown_file(text):
                frame.shell_unknown = True
            frame.phase = "UNKNOWN_WRAPPER"
        elif frame.phase == "SOURCE_OPERAND":
            if static and text == "--":
                pass
            elif unresolved or _has_glob_character(text):
                if directory_unknown:
                    return True
                frame.shell_unknown = True
                frame.phase = "UNKNOWN_WRAPPER"
            elif executable_gh or text.startswith("-") or _is_device_path(
                text, directory_unknown=directory_unknown
            ):
                return True
            else:
                if _names_unknown_file(text):
                    frame.shell_unknown = True
                frame.phase = "UNKNOWN_WRAPPER"
        elif frame.phase == "MULTI_CALL":
            # busybox and toybox run the applet their first word names.
            if executable_gh:
                return True
            if unresolved:
                frame.phase = "UNKNOWN_WRAPPER"
            else:
                frame.shell_command = name in _SHELLS
                frame.phase = "SHELL_OPTION" if name in _SHELLS else "UNKNOWN_WRAPPER"
        elif frame.phase == "WRAPPER_ARGS":
            # A wrapper's options and their values come before the command it
            # runs; a shell or environment wrapper may be that command.
            if executable_gh:
                return True
            if static and (name == "env" or name in _SHELLS or name in _SOURCE_COMMANDS):
                self._enter_executable(frame, name, False)
        elif frame.phase == "COPROC":
            if not static:
                frame.phase = "UNKNOWN_WRAPPER"
            elif self._enter_executable(frame, name, executable_gh):
                return True
            elif frame.phase in _HINT_ARGUMENT_PHASES:
                # The word may name the coprocess of a compound command.
                frame.phase = "COPROC_NAME"
        elif frame.phase == "COPROC_NAME":
            if executable_gh:
                return True
            frame.phase = (
                "EXEC" if text == "{" and not frame.quoted else "UNKNOWN_WRAPPER"
            )
        elif frame.phase == "SHELL_SCRIPT":
            if unresolved:
                return True
            frame.shell_script = text
            frame.phase = "UNKNOWN_WRAPPER"
        elif frame.eval_arguments is not None:
            if unresolved or len(frame.eval_arguments) >= MAX_TOKENS:
                return True
            frame.eval_arguments.append(text)
        if self._track_launched_gh(
            frame, slot, text, static, executable_gh, executable_slot
        ):
            return True
        frame.reset_word()
        return False

    @staticmethod
    def _track_launched_gh(
        frame: _HintFrame,
        slot: str,
        text: str,
        static: bool,
        executable_gh: bool,
        executable_slot: bool,
    ) -> bool:
        """The parser's rule for words a command may run: a word that may be gh,
        standing as a launcher's option value, as an executable of unknown
        value or as an argument of unknown value, may not be followed by
        `pr create` (options may come between). So may a reserved word in
        executable position, on which an alias may end with gh.

        As in _scan_gh and _could_pair_unknown_role (#321), a word of unknown
        value after a word that may be gh other than an argument may be pr,
        or create after `pr`, when a literal role word pairs with it. The hint
        does not keep a substitution's text, so any such word may be the role.
        An argument of unknown value counts only as a possible gh, as the
        parser's word traits treat it."""
        state = frame.gh_state
        role = static and text in {"create", "new"}
        if state & _HINT_GH_PR and (role or not static):
            return True
        if role and (state & _HINT_ARGUMENT_PR or frame.gh_unknown_pr):
            return True
        argument = slot in _HINT_ARGUMENT_PHASES and not static
        launcher = state & (_HINT_GH | _HINT_ARGUMENT)
        if (
            argument
            or (slot in _HINT_VALUE_PHASES and (executable_gh or not static))
            or (executable_slot and not static)
            or (
                executable_slot
                and static
                and not frame.quoted
                and text in _ALIASABLE_PREFIXES
            )
        ):
            frame.gh_unknown_pr |= bool(state & _HINT_GH) and not static
            frame.gh_state = _HINT_ARGUMENT if argument else _HINT_GH
            frame.gh_option = False
        elif launcher:
            if static and text.startswith("-"):
                frame.gh_option = True
            elif static and text == "pr":
                # An option such as `-Ro/r` holds its own value, so `pr` after
                # an option may be the subcommand.
                frame.gh_state = (_HINT_GH_PR if launcher & _HINT_GH else 0) | (
                    _HINT_ARGUMENT_PR if launcher & _HINT_ARGUMENT else 0
                )
            elif frame.gh_option:
                frame.gh_option = False
            else:
                frame.gh_state = 0
        else:
            frame.gh_state = 0
        return False

    def _consume_env_split_hint(self, frame: _HintFrame, text: str) -> bool:
        if "\\c" in text:
            return True
        if text:
            # Combine the split text and following arguments after this
            # command's input redirections have been read.
            frame.env_split_text = text
            frame.phase = "UNKNOWN_WRAPPER"
        else:
            frame.phase = "ENV"
        return False

    def _read_ansi_script_word(self, frame: _HintFrame) -> bool:
        parser = _Parser(self.command, _Budget())
        parser.index = self.index
        word = _Word("")
        pieces: list[str] = []
        try:
            parser._parse_ansi_c_quoted(word, pieces)
        except ScanFailure:
            return True
        if word.dynamic:
            return True
        self.index = parser.index
        frame.started = frame.quoted = True
        frame.assignment_prefix_valid = False
        for char in pieces:
            self._append(frame, char)
        return frame.truncated

    @staticmethod
    def _enter_executable(
        frame: _HintFrame, name: str, executable_gh: bool
    ) -> bool:
        if executable_gh:
            return True
        if name in _DIRECTORY_MUTATORS:
            frame.changes_directory = True
        if name in _SHELL_CONTROL_PREFIXES:
            frame.phase = "EXEC"
        elif name == "command":
            frame.phase = "COMMAND"
        elif name == "env":
            frame.phase = "ENV"
        elif name == "exec":
            frame.phase = "EXEC_OPTION"
        elif name == "time":
            frame.phase = "TIME_OPTION"
        elif name == "builtin":
            frame.phase = "BUILTIN"
        elif name == "coproc":
            frame.phase = "COPROC"
        elif name in _EXECUTION_WRAPPERS:
            frame.phase = "WRAPPER_ARGS"
        elif name in _SHELLS:
            frame.shell_command = True
            frame.phase = "SHELL_OPTION"
        elif name in _SOURCE_COMMANDS:
            frame.phase = "SOURCE_OPERAND"
        elif name in _MULTI_CALL_BINARIES:
            frame.phase = "MULTI_CALL"
        elif name == "eval":
            frame.eval_arguments = []
            frame.phase = "EVAL_ARGUMENTS"
        elif name == "trap":
            frame.phase = "TRAP_OPTION"
        elif name in _HISTORY_RUNNERS:
            return True
        elif name in _CODE_OPTION_BUILTINS:
            frame.phase = "CODE_OPTIONS:" + _CODE_OPTION_BUILTINS[name]
        elif name in _ENVIRONMENT_WRITERS:
            frame.writer_environment = frame.environment
            frame.phase = "UNKNOWN_WRAPPER"
        elif frame.changes_directory:
            frame.phase = "UNKNOWN_WRAPPER"
        else:
            # A resolved name still does not establish what its command does
            # with its arguments.
            frame.phase = "COMMAND_ARGUMENTS"
        return False

    def _end_command(self, frame: _HintFrame, *, isolated: bool = False) -> bool:
        """Finish the command and check its shell input and starting environment."""
        if self._finish_word(frame):
            return True
        fed = frame.fed or frame.inherited_stdin
        environment = frame.command_environment or frame.environment
        should_refuse = (
            frame.phase in _HINT_STDIN_SHELL_PHASES
            or (frame.shell_unknown and fed)
            or (
                frame.shell_command
                and (environment.startup_xtrace or (fed and environment.startup_file_unknown))
            )
            or not self._check_command_script(frame, isolated=isolated)
        )
        frame.fed = False
        frame.pipeline_stdin = False
        frame.shell_unknown = False
        frame.unknown_arguments = None
        frame.after_pipe = False
        frame.shell_command = False
        if frame.writer_environment is not None and not isolated:
            frame.environment = frame.writer_environment
        if frame.phase == "EXEC" and frame.command_environment is not None:
            frame.environment = frame.command_environment
        if frame.changes_directory and not isolated:
            frame.environment = replace(frame.environment, directory_unknown=True)
        frame.command_environment = None
        frame.writer_environment = None
        frame.changes_directory = False
        frame.command_word_seen = False
        frame.gh_state = 0
        frame.gh_option = False
        frame.gh_unknown_pr = False
        return should_refuse

    def _check_command_script(self, frame: _HintFrame, *, isolated: bool) -> bool:
        environment = frame.command_environment or frame.environment
        fed = frame.fed or frame.inherited_stdin
        if frame.env_split_text is not None:
            budget = _Budget(count=self.work.split_tokens, environment=frame.environment)
            try:
                _scan_env_split_string(
                    _Word(frame.env_split_text),
                    frame.env_split_arguments,
                    0,
                    budget,
                    None,
                    inherited_stdin=fed,
                    invocation_environment=environment,
                    isolated=isolated,
                )
                frame.environment = budget.environment
            except (RecursionError, ScanFailure):
                return False
            finally:
                self.work.split_tokens = budget.count
                frame.env_split_text = None
                frame.env_split_arguments.clear()
            return True

        unknown_arguments = frame.unknown_arguments
        frame.unknown_arguments = None
        if unknown_arguments and not frame.test_command:
            kept = " ".join(pair[0] for pair in unknown_arguments)
            read = " ".join(pair[1] for pair in unknown_arguments)
            for joined in (kept,) if read == kept else (kept, read):
                if _GH_WORD.search(joined) and not self.work.add(
                    joined, inherited_stdin=fed, environment=environment
                ):
                    return False
        script = frame.shell_script
        frame.shell_script = None
        if frame.eval_arguments is not None:
            arguments = frame.eval_arguments
            frame.eval_arguments = None
            if arguments and arguments[0] == "--":
                arguments = arguments[1:]
            script = " ".join(arguments)
        return not script or self.work.add(
            script, inherited_stdin=fed, environment=environment
        )

    def _push_command(self, terminator: str, *, compound: bool = False) -> None:
        self._push_frame(_HintFrame(terminator=terminator, compound=compound))

    def _push_arithmetic(self, *, compound: bool = False) -> None:
        self._push_frame(_HintFrame(kind="ARITHMETIC", arithmetic_depth=2, compound=compound))

    def _push_frame(self, frame: _HintFrame) -> None:
        parent = self.overflow if self.overflow_depth else self.frames[-1]
        frame.inherited_stdin = parent.inherited_stdin or parent.fed
        frame.environment = parent.environment
        frame.entry_environment = parent.environment
        if self.overflow_depth:
            self._checkpoint_overflow()
            self.overflow_depth += 1
            self.overflow = frame
        elif len(self.frames) < _HINT_FRAME_LIMIT:
            self.frames.append(frame)
        else:
            self.overflow_depth = 1
            self.overflow = frame

    def _pop_frame(self) -> None:
        if self.overflow_depth:
            closed = self.overflow
            self.overflow_depth -= 1
            if self.overflow_depth:
                if (
                    self.overflow_checkpoints
                    and self.overflow_checkpoints[-1][0] == self.overflow_depth
                ):
                    _, self.overflow = self.overflow_checkpoints.pop()
                else:
                    self.overflow = _HintFrame(
                        terminator=")", phase="ARGS",
                        inherited_stdin=self.overflow.inherited_stdin,
                        environment=closed.entry_environment,
                        entry_environment=closed.entry_environment,
                    )
                parent = self.overflow
            else:
                parent = self.frames[-1]
        elif len(self.frames) > 1:
            closed = self.frames.pop()
            parent = self.frames[-1]
        else:
            return
        if parent.kind == "COMMAND":
            if closed.compound:
                # After a subshell bash accepts no word, but after the `(` of a
                # case pattern the next word starts a command (#321).
                parent.phase = "EXEC"
                parent.after_pipe = False
            else:
                parent.started = True
                parent.dynamic = True

    def _checkpoint_overflow(self) -> None:
        frame = self.overflow
        needs_restore = (
            frame.kind != "COMMAND"
            or frame.terminator != ")"
            or frame.compound
            or frame.quote is not None
            or frame.phase != "EXEC"
            or frame.assignment
            or frame.may_expand_to_multiple_words
            or frame.glob_bracket_open
            or frame.skip_operand is not None
            or bool(frame.heredocs)
            or frame.fed
            or frame.inherited_stdin
            or frame.shell_unknown
            or frame.shell_script is not None
            or frame.environment != frame.entry_environment
            or frame.command_environment is not None
            or frame.env_split_text is not None
            or frame.writer_environment is not None
            or frame.changes_directory
            or frame.command_word_seen
            or frame.after_pipe
            or frame.shell_command
            or frame.gh_state != 0
        )
        if not needs_restore:
            return
        if len(self.overflow_checkpoints) == _HINT_FRAME_LIMIT:
            self.lost_context = True
            return
        self.overflow_checkpoints.append((self.overflow_depth, frame))

    @staticmethod
    def _is_numeric_fd(frame: _HintFrame) -> bool:
        return (
            frame.started
            and frame.skip_operand is None
            and not frame.quoted
            and not frame.dynamic
            and not frame.truncated
            and bool(frame.chars)
            and all(char.isascii() and char.isdigit() for char in frame.chars)
        )

    def _consume_heredocs(self, frame: _HintFrame) -> bool:
        """Inspect expansions in each body using the parser's heredoc grammar."""
        for document in frame.heredocs:
            body: list[str] = []
            while self.index <= self.length:
                newline = self.command.find("\n", self.index)
                end = self.length if newline < 0 else newline
                line = self.command[self.index : end]
                compared = line.lstrip("\t") if document.strip_tabs else line
                if compared == document.delimiter:
                    self.index = end if newline < 0 else end + 1
                    break
                # The boundaries the parser refuses (see _Parser._consume_heredocs).
                if frame.terminator is not None and compared.startswith(document.delimiter):
                    return True
                if document.expands:
                    if _ends_with_line_continuation(line):
                        return True
                    body.append(compared + "\n")
                if newline < 0:
                    self.index = self.length
                    break
                self.index = newline + 1
            if document.expands:
                text = "".join(body)
                if ("$" in text or "`" in text) and _hint_heredoc_has_candidate(
                    text,
                    environment=document.environment,
                    inherited_stdin=document.inherited_stdin,
                ):
                    return True
        frame.heredocs.clear()
        return False

    def _append(self, frame: _HintFrame, value: str) -> None:
        if len(frame.chars) < _HINT_CAPTURE_LIMIT:
            frame.chars.append(value)
        else:
            frame.truncated = True

    def _operator(self) -> str | None:
        for operator in _SHELL_OPERATORS:
            if self.command.startswith(operator, self.index):
                return operator
        return None

    def _redirection(self) -> str | None:
        for operator in _SHELL_REDIRECTIONS:
            if self.command.startswith(operator, self.index):
                return operator
        return None

    def _peek(self, offset: int) -> str:
        index = self.index + offset
        return "" if index >= self.length else self.command[index]


def _hint_heredoc_has_candidate(
    body: str, *, environment: _ShellEnvironment, inherited_stdin: bool
) -> bool:
    if len(body.encode("utf-8", "surrogatepass")) > _HINT_CAPTURE_LIMIT:
        return True
    parser = _Parser(body, _Budget(environment=environment))
    try:
        return any(
            _scan_parsed_context(child, parser.budget, inherited_stdin=inherited_stdin)
            for child in parser._parse_heredoc_body(0)
        )
    except (RecursionError, ScanFailure):
        return True


# Scripts queued from scripts can hold the same text again (a heredoc body
# inside another one), so the hint stops and refuses past this much reading.
_HINT_TOTAL_LIMIT = 4 * MAX_COMMAND_BYTES


def _has_unquoted_candidate_hint(command: str) -> bool:
    if len(command.encode("utf-8", "surrogatepass")) > _HINT_TOTAL_LIMIT:
        return True
    work = _HintWork()
    script, inherited_stdin, environment = command, False, _ShellEnvironment()
    scanned = 0
    while True:
        scanned += len(script.encode("utf-8", "surrogatepass"))
        if scanned > _HINT_TOTAL_LIMIT:
            return True
        scanner = _StreamingHint(
            script, work, inherited_stdin=inherited_stdin,
            environment=_shell_environment(script, environment),
        )
        if scanner.run():
            return True
        if not work.pending:
            break
        script, inherited_stdin, environment = work.pop()
    return False
