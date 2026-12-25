## superpowers:using-git-worktrees

### ⚠ Amends an existing rule — "1a. Native Worktree Tools"

The plugin copy says:

> Only proceed to Step 1b if you have no native worktree tool available.

**Read it as this instead:**

- **Inside a submodule or any nested repository, skip 1a and use 1b.** A native
  worktree tool is bound to the repository the session started in: given a
  worktree created inside a submodule it can fail, and it may not let you name
  an explicit base such as the submodule's own upstream branch. Create the
  worktree with git from inside the nested repository, from an explicit base.
  A worktree made this way is invisible to the harness, so you remove it with
  git yourself when the work is finished.
- **Whichever path you took, confirm where the session actually is.** A tool
  can report failure while the session's working directory has already moved.
  Before Step 2, ask git for the top-level directory of the current working
  directory and compare it with the worktree you meant to enter.
