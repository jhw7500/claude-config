#!/usr/bin/python3 -I
"""Say whether a pre-PR review round is running, right before an install, a checkout update or a fetch.

  home               every .review under the home folder, at any depth, and every worktree that the repositories there name
  repository [DIR]   the same search, but only the reviews of the repository of DIR (default: the current folder), each with
                     its state. A running one that git puts in no repository stops too
  exclude FILE       list old copies that "home" and "repository" skip: one .review path per line, spelled as the STOP line
                     spells it, all of them blocking now. Only after the user approved exactly these. A copy blocks again
                     when a byte below its .review changes

Exit 0: no round is running. Exit 4: a round is running, or a state could not be read. Do not go on after any exit but 0.
A folder or repository that could not be read stops until it can be read; "exclude" does not take it.
Outside the home folder only what git names is seen. Symbolic links to folders are not followed.
Only "exclude" writes, and only the list."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import sys

HOME = os.path.realpath(os.path.expanduser("~"))
LIST = os.path.join(HOME, ".local/state/claude-config/round-scan/known-old-rounds.json")
FINISHED = {"pass", "fail", "inconclusive", "skipped"}
STOP = 4


def read_state(review):
    """The stored state and base of a review. The state is None when no verdict is stored."""
    path = os.path.join(review, "verdict.json")
    try:
        with open(path, encoding="utf-8") as file:
            verdict = json.load(file)
        state = verdict["gate"]["status"]
        base = (verdict.get("base") or {}).get("ref")
    except (FileNotFoundError, NotADirectoryError):
        return ("unreadable" if os.path.lexists(path) else None), None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "unreadable", None
    return (state if isinstance(state, str) else "unreadable"), base


def walk(root):
    """The .review folders and the repositories under root, and the folders that could not be read."""
    reviews, repositories, unread = [], [], []

    def failed(error):
        if not isinstance(error, FileNotFoundError) or error.filename == root:
            unread.append(error.filename)

    for folder, subs, files in os.walk(root, onerror=failed):
        if ".review" in subs:
            reviews.append(os.path.join(folder, ".review"))
        data = "HEAD" in files and "objects" in subs and "refs" in subs
        if data and os.path.basename(folder) != ".git" or ".git" in subs or ".git" in files:
            repositories.append(folder)
        subs[:] = [name for name in subs if name != ".review"]
        if data and "/.git/" in folder + "/":
            # Of a git folder, only these can hold other repositories: those of its submodules.
            subs[:] = [name for name in subs if name in ("modules", "worktrees")]
    return reviews, repositories, unread


def git(*arguments):
    """What git prints, or None when it fails."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(["git", *arguments], env=environment, stdin=subprocess.DEVNULL, capture_output=True)
    return None if result.returncode else os.fsdecode(result.stdout)


def place(folder, which):
    """The folder that git names for the repository of folder, or None."""
    answer = git("-C", folder, "rev-parse", "--path-format=absolute", which)
    return answer and os.path.realpath(answer[:-1])


def holds_nothing(entry):
    """Whether a .git that git refuses is an empty folder, a file of another kind, or leads to nothing."""
    try:
        if os.path.isfile(entry):
            with open(entry, "rb") as file:
                target = file.read(8192)
            if not target.startswith(b"gitdir: "):
                return True
            os.stat(os.path.join(os.path.dirname(entry), os.fsdecode(target[8:].rstrip(b"\r\n"))))
            return False
        return not os.listdir(entry)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False


def worktrees(folder):
    """The checkouts that git names for the repository in folder: [] when there is none, None when git cannot tell."""
    entry = os.path.join(folder, ".git")
    if not os.path.lexists(entry):
        entry = folder
    # With --git-dir, git does not go on to a repository around a damaged one. With --work-tree, it does not first enter the
    # checkout that core.worktree names: that fails once a submodule is removed, and git keeps its repository.
    listed = git("--git-dir", entry, "--work-tree", "/", "worktree", "list", "--porcelain", "-z")
    if listed is None:
        return [] if holds_nothing(entry) else None
    common = git("--git-dir", entry, "--work-tree", "/", "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common is None:
        return None
    common = common[:-1]
    trees = [line[9:] for line in listed.split("\0") if line.startswith("worktree ")]
    # The list leaves out the checkout that core.worktree names, such as that of a submodule.
    named = git("--git-dir", common, "--work-tree", "/", "config", "-z", "--get", "core.worktree")
    if named:
        trees.append(os.path.join(common, named[:-1]))
    return [os.path.realpath(tree) for tree in trees]


def find_under_home():
    reviews, repositories, unread = walk(HOME)
    with ThreadPoolExecutor(8) as pool:
        listed = list(pool.map(worktrees, repositories))
    unread += [folder for folder, trees in zip(repositories, listed) if trees is None]
    return set(reviews) | {os.path.join(tree, ".review") for trees in listed for tree in trees or ()}, unread


def find_in_repository(folder):
    """What the search of home finds for one repository. Its checkouts share the common folder of git, whatever git lists."""
    common = place(folder, "--git-common-dir")
    trees = common and worktrees(common)
    if not trees:
        return set(), [os.path.realpath(folder)]
    own = {os.path.join(tree, ".review") for tree in (*trees, place(folder, "--show-toplevel")) if tree}
    found, unread = find_under_home()
    others = sorted(found - own)
    with ThreadPoolExecutor(8) as pool:
        owners = list(pool.map(lambda review: place(os.path.dirname(review), "--git-common-dir"), others))
    for review, owner in zip(others, owners):
        if owner == common or owner is None and read_state(review)[0] not in {None, *FINISHED}:
            own.add(review)
    return own, unread


def digest(review):
    """One digest over every name and byte below review, or None when a part cannot be read."""
    total = hashlib.sha256()

    def failed(error):
        raise error

    try:
        for folder, subs, files in os.walk(review, onerror=failed):
            subs.sort()
            for name in sorted(files + [sub for sub in subs if os.path.islink(os.path.join(folder, sub))]):
                path = os.path.join(folder, name)
                body = b"special file"
                if os.path.islink(path):
                    body = os.readlink(path).encode()
                elif os.path.isfile(path):
                    with open(path, "rb") as file:
                        body = file.read()
                total.update(json.dumps([os.path.relpath(path, review), hashlib.sha256(body).hexdigest()]).encode())
    except (OSError, ValueError):
        return None
    return total.hexdigest()


def read_list():
    try:
        with open(LIST, encoding="utf-8") as file:
            rounds = json.load(file)["rounds"]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"{LIST} cannot be read: {error!r}")
    if not isinstance(rounds, dict):
        sys.exit(f"{LIST} holds no list of rounds")
    return rounds


def judge(reviews, excluded):
    """Split the reviews into finished ones, excluded copies and the ones that stop."""
    finished, skipped, blocking = [], [], []
    for review in sorted(reviews):
        state, base = read_state(review)
        if state is None:
            continue
        if state in FINISHED:
            finished.append((state, base, review))
        elif review not in excluded:
            blocking.append((state, base, review))
        elif digest(review) != excluded[review]:
            blocking.append((f"{state}, changed since it was excluded,", base, review))
        else:
            skipped.append(review)
    return finished, skipped, blocking


def exclude(path, excluded):
    with open(path, encoding="utf-8") as file:
        wanted = {line for line in file.read().split("\n") if line}
    # Another spelling of a path would be listed and never match.
    spelled = {line for line in wanted if line == os.path.join(os.path.realpath(os.path.dirname(line)), ".review")}
    added = {review: digest(review) for _, _, review in judge(spelled, excluded)[2]}
    if not wanted or set(added) != wanted or None in added.values():
        sys.exit(f"nothing was added: {len(added)} of {len(wanted)} paths are blocking now")
    os.makedirs(os.path.dirname(LIST), mode=0o700, exist_ok=True)
    with open(LIST + ".new", "w", encoding="utf-8") as file:
        json.dump({"rounds": {**excluded, **added}}, file, indent=1)
    os.replace(LIST + ".new", LIST)
    print(f"excluded {len(added)} more, {len({**excluded, **added})} in all")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("home")
    modes.add_parser("repository").add_argument("folder", nargs="?", default=".")
    modes.add_parser("exclude").add_argument("file")
    arguments = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")

    excluded = read_list()
    if arguments.mode == "exclude":
        exclude(arguments.file, excluded)
        return 0
    inside = arguments.mode == "repository"
    reviews, unread = find_in_repository(arguments.folder) if inside else find_under_home()
    finished, skipped, blocking = judge(reviews, excluded)
    for state, base, review in finished if inside else ():
        print(f"{state} base {base} {review}")
    for folder in unread:
        print(f"STOP could not be read or listed: {folder}")
    for state, base, review in blocking:
        print(f"STOP {state} base {base} {review}")
    print(f"finished {len(finished)}, excluded {len(skipped)}, stopping {len(unread) + len(blocking)}")
    return STOP if unread or blocking else 0


if __name__ == "__main__":
    sys.exit(main())
