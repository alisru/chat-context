# Plain-English Git Guide & Branch-as-a-Folder Worktrees

If you already know how to **commit** (saving a snapshot of your work), you already understand the hardest part of Git. Everything else in Git feels intimidating mostly because nobody tells you **what each command actually does to the real files sitting in your folder on disk**.

This guide explains every major Git command in plain English — focused strictly on what happens to your actual files, whether you can undo it, and how **Git Worktrees** eliminate the fear of switching branches forever.

---

## The One Mental Model That Makes Git Click

Inside your project folder, there is a hidden `.git` folder. Think of it as a **fireproof filing cabinet** that stores every committed snapshot you have ever saved.

Your visible project folder — the files you see in Peek Explorer — is just **one workbench** where Git lays out whichever snapshot (branch) you are currently looking at.

When you only know `commit`, you assume: *"My folder IS my project."*
In reality:
- The hidden `.git` folder holds **all versions** of your project.
- Your visible folder is just **one view** of one branch at a time — **unless you use a Worktree** to set up a second workbench.

---

## Why `checkout` / `switch` Feels Scary (And How `worktree` Solves It)

### `git switch` (formerly `git checkout`)
**What it actually does to your files on disk:**
When you switch from `main` to `feature/tile-modes`, Git **replaces the files inside your current folder in place**.
- Files that only existed on `main` temporarily disappear from your folder.
- Files that exist on `feature/tile-modes` appear in their place.
- Modified files get rewritten to match `feature/tile-modes`.

Nothing committed was deleted — it is all still safe inside `.git` — **but watching your files vanish and morph inside your one folder feels terrifying**, especially if you have open editor tabs, running apps, or half-finished edits. (If you have uncommitted edits that clash with the other branch, Git stops and refuses to switch until you commit or stash them.)

### `git worktree` — Branch-as-a-Folder (The Stress-Free Alternative)
**What it actually does to your files on disk:**
Instead of swapping files inside your current folder, `git worktree add` creates a **brand-new sibling folder right next to your main repo**:

```text
Projects/
├── PeekExplorer/                                ← Your main folder (100% UNTOUCHED)
└── PeekExplorer__branch__feature-tile-modes/    ← Separate folder for the other branch
```

- Your original folder (`PeekExplorer`) is **never modified** — not a single file is replaced, and your unsaved edits stay right where you left them.
- Both folders share the same `.git` history automatically, so commits you make in the sibling folder immediately exist in your main repo too.
- In **Peek Explorer**, you can open both folders side by side as separate Landscape rooms, compare files visually, and close/remove the extra worktree folder when you are done.
- **Removing a worktree folder does NOT delete your branch or its commits.** It only removes that extra desk; all your saved snapshots remain safely in Git.

> **One rule to know:** Git will not let you check out the *exact same* branch in two different worktree folders at the same time (so you cannot accidentally edit the same branch in two places at once). If a branch is already open in a worktree, Peek Explorer tells you where it is so you can jump straight to that folder.

---

## Everyday Git Commands — What They Really Do to Your Files

### `commit` — Save a Permanent Snapshot
- **What happens to your files:** Nothing changes on disk. Git takes a permanent photograph of your staged changes and files it in `.git`.
- **Reversible?** Yes. Committing never destroys files; it is your safety net.
- **When to use:** Whenever you finish a small step or before trying something experimental.

### `stash` — Tuck Unfinished Edits in a Side Drawer
- **What happens to your files:** Git sweeps your uncommitted edits off your desk into a temporary hidden drawer and resets your folder back to the last commit. Your edits temporarily disappear from the folder until you run `stash pop` (put them back and empty the drawer) or `stash apply` (put them back and keep a copy in the drawer).
- **Reversible?** Yes while the stash exists. Running `stash drop` or `stash clear` permanently throws away those tucked-away edits.
- **When to use:** When you have half-finished edits you are not ready to commit, and you need a clean folder for a minute. *(Tip: if you only wanted to look at another branch, use a **worktree** instead of stashing!)*

### `fetch` — Check the Mailbox Without Touching Your Desk
- **What happens to your files:** **Zero files change on disk.** Git quietly downloads new commits and branch updates from the remote server (like GitHub) into your hidden `.git` folder so you can see what is new.
- **Reversible?** 100% safe — it never touches your working files or local branches.
- **When to use:** Anytime you want to check if new work was pushed online before deciding what to do next.

### `pull` — Fetch + Blend Remote Changes Into Your Folder
- **What happens to your files:** `pull` is really two steps glued together: `fetch` + `merge` (or `rebase`). First it downloads the remote commits, then it immediately updates the files in your current folder to include them. If you and the remote both edited the same lines, Git pauses and marks those lines as a **merge conflict** for you to choose which version to keep.
- **Reversible?** If a conflict looks confusing, you can run `git merge --abort` to cancel immediately and return your folder to how it looked before the pull.
- **When to use:** When your folder is clean (everything committed) and you are ready to bring in the latest updates from the remote server.

### `merge` — Combine Another Branch Into Your Current Branch
- **What happens to your files:** Git takes all commits from another branch and blends them into your current folder, creating a tie-together "merge commit" that records where the two paths joined.
- **Reversible?** Yes. Before finishing, `git merge --abort` cancels cleanly. Afterward, you can undo it safely with `revert`.
- **When to use:** When a feature branch is finished and you want to bring its work into `main` while keeping an honest history of both branches.

### `rebase` — Replay Your Commits on a Newer Starting Point
- **What happens to your files:** Imagine your branch started from Tuesday's `main`, and now it is Friday. `rebase` temporarily lifts your commits off your desk, updates your folder to Friday's `main`, and then replays your commits one by one on top of Friday. The files end up combined like a merge, **but Git rewrites your commit IDs** so history looks like one straight line.
- **Reversible?** While in progress, `git rebase --abort` cancels safely. After finishing, never rebase commits you have already pushed to a shared branch, because rewriting shared commit IDs confuses everyone else's copies.
- **When to use:** Only on your own private, unpushed branch when you want a tidy straight-line history.

### `cherry-pick` — Grab Just One Specific Commit
- **What happens to your files:** Instead of merging an entire branch, `cherry-pick` copies the file changes from **one single commit** on another branch and applies them as a new commit right on top of your current folder.
- **Reversible?** Yes — it is just a normal commit (or `git cherry-pick --abort` if it hits a conflict).
- **When to use:** When another branch has 15 experimental commits, and you only want that *one* bugfix commit right now.

### `revert` — Safe Undo Without Erasing History
- **What happens to your files:** Creates a brand-new commit that does the exact opposite of an earlier commit, undoing its changes on disk while keeping the original commit in the history log.
- **Reversible?** Yes — you can even revert the revert. This is the safest way to undo a mistake that has already been pushed.
- **When to use:** Whenever you want to undo a past commit safely without rewriting history.

---

## Quick Reference: What Happens to My Files on Disk?

| Command | Touches Your Current Folder? | Safe If You Have Unsaved Edits? | Easy to Undo? |
| :--- | :--- | :--- | :--- |
| **`commit`** | No (saves snapshot to `.git`) | Yes | Yes (`revert`) |
| **`fetch`** | No (downloads to `.git` only) | Yes | Always safe |
| **`worktree`** | **No** (creates a separate sibling folder) | **Yes — main folder untouched** | **Yes** (removing folder keeps branch) |
| **`switch` / `checkout`** | **Yes** (replaces files in place) | Blocked if edits clash | Yes (switch back) |
| **`stash`** | **Yes** (hides uncommitted edits) | Designed for unsaved edits | Yes (`stash pop`), until dropped |
| **`pull`** | **Yes** (updates files from remote) | Best with a clean folder | Yes (`merge --abort` / `revert`) |
| **`merge`** | **Yes** (blends another branch in) | Best with a clean folder | Yes (`merge --abort` / `revert`) |
| **`cherry-pick`** | **Yes** (applies one commit's diff) | Best with a clean folder | Yes (`cherry-pick --abort` / `revert`) |
| **`rebase`** | **Yes** (replays commits & rewrites IDs) | Must have a clean folder | Abortable in progress; avoid on shared branches |
| **`revert`** | **Yes** (applies inverse of one commit) | Best with a clean folder | Yes (non-destructive) |

---

## How Peek Explorer Spawns Branch Folders Safely

When you open a branch as a folder in Peek Explorer (`GitWorktreeSpaceManager`), it follows four strict guardrails:

1. **Clean, Windows-safe folder names:** Slashes like `feature/tile-modes` become `feature-tile-modes`. Path traversal (`..`), null bytes, invalid Windows characters (`< > : " | ? * \`), and reserved device names (`CON`, `NUL`, etc.) are automatically rejected.
2. **Sibling placement only:** New worktrees are always placed *beside* your main repository (`<parent>/<repoName>__branch__<slug>`), never inside it and never overwriting it.
3. **Conflict check before running Git:** If the branch is already checked out in another worktree or the target folder is already registered, Peek Explorer warns you in plain English before running any Git command.
4. **Non-destructive cleanup:** Removing a worktree folder runs `git worktree remove <path>` (refusing to ever target your main repo folder), cleaning up only the extra folder while preserving your branch and all commits in `.git`.
