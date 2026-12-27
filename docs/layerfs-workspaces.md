# LayerFS workspaces for skydive-lab

LayerFS is the backing store on the owner's Mac: a branch tree lives in
`~/.layerfs/home/store/tenghu/store.sqlite` and is mounted over NFS at an
arbitrary host path. Git stays the history/GitHub layer inside the workspace.

## Per-thread workflow

```bash
export PATH="$HOME/.local/bin:$PATH"
export LAYERFS_CALLER=jam_<thread-code>        # or pass --caller on every call

# 1. fork a branch from LayerFS main and mount it at your own path
layerfs branch fork tenghu/skydive-lab feat-<topic> --caller "$LAYERFS_CALLER"
mkdir -p ~/mycode/skydive-lab-<topic>          # must be empty
layerfs workspace mount tenghu/skydive-lab feat-<topic> --host \
  --path ~/mycode/skydive-lab-<topic> --caller "$LAYERFS_CALLER"

# 2. work in the mount exactly like a git checkout
cd ~/mycode/skydive-lab-<topic>
# ... edit ...
git add -A && git commit -m "..."

# 3. save the tree into the LayerFS branch, then move main
layerfs workspace commit host:feat-<topic> -m "..." --caller "$LAYERFS_CALLER"
layerfs branch publish tenghu/skydive-lab feat-<topic> --caller "$LAYERFS_CALLER"

# 4. GitHub hosting: push the git commit from inside the workspace
git push origin HEAD:main
```

## Notes (measured 2026-12-27)

- `--host` mounts a host NFS workspace; `--path` accepts any empty folder
  (e.g. `~/mycode/skydive-lab-lf`). Without `--path` it lands under
  `~/.layerfs/home/sandbox/host/workspaces/<name>`.
- Creating one more branch for the same repo is nearly free in LayerFS
  (deduplicated), whereas each `git worktree` checkout costs its full tree size.
- `git add && git commit` inside the workspace costs ~415 ms median for a small
  edit vs ~138 ms in a plain APFS checkout; `layerfs workspace commit` takes
  ~0.5-2.5 s.
- Do not `rsync --delete` into a mounted workspace: LayerFS rejects some
  temp-file renames. Use git (`git reset --hard origin/main`, `git clean -fdx`)
  for syncing.
- LayerFS main must be kept in step with GitHub main; a production branch is
  `layerfs branch fork`ed only after the previous thread has published.
