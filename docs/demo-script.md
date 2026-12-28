# Demo script — 60–90 s screen recording

Two clips fit the launch thread. Use A for a live voice command, or B for an
excerpt of the 34-task suite. Both are local-only: the agent takes the shared
screen lock, and `--min-idle 0` is only for a Mac that is yours.

Pre-flight (one time):

```bash
cd ~/mycode/skydive-lab
python3 -m harness.cli --doctor       # Accessibility / Screen Recording / mic permissions
tools/skydive probe                   # STT engine + hotkey helper
```

The terminal running `screencapture` needs **Screen Recording** permission;
the `tools/skydive` voice loop needs **Accessibility** and **Microphone**.

## A. Live voice command (recommended, ~40 s inside a 75 s clip)

What to show: the hotkey press → HUD pill `listening` → transcript → verified
steps acting in TextEdit → pill `✓ done: … (4/4 steps, plan template:textedit, N ms)`.
Close unrelated windows first so the screen only shows TextEdit and the pill.

Terminal 1 — start recording (main display, 75 s, click highlights):

```bash
cd ~/mycode/skydive-lab
screencapture -v -V 75 -k -D 1 ~/Desktop/skyfall-voice-demo.mov
```

Terminal 2 — start the voice loop while the recording runs:

```bash
cd ~/mycode/skydive-lab
tools/skydive talk --min-idle 0
```

Then press **ctrl+alt+space** (or the pill appears), say:

> TextEdit, new document, type hello from skydive

Pause ~0.5 s. The pill shows the transcript and then the verified result; the
steps take ~4 s after the transcript (`results/voice-hotkey-smoke.json`,
commit `77319af`). Leave a second of dead air before the 75 s clip ends so the
"done" state is readable.

Optional: add `-g` to the `screencapture` line to capture the microphone audio.

## B. 34-task suite excerpt (a 3-task slice inside a 70 s clip)

The full run 15 pass (`results/skyfall-live-eval/results-run15.md`, commit
`0136d4c`) took 195.6 s for 34 tasks; a 3-task slice fits a 60–90 s clip.
Build a temporary task file from `tasks36.json`:

```bash
python3 - <<'EOF'
import json
src = json.load(open("results/skyfall-live-eval/tasks36.json"))
ids = {"E1", "E2", "E3"}
src["tasks"] = [t for t in src["tasks"] if t["id"] in ids]
json.dump(src, open("/tmp/skyfall-demo-tasks.json", "w"), ensure_ascii=False, indent=1)
EOF
```

Record and run:

```bash
cd ~/mycode/skydive-lab
screencapture -v -V 70 -k -D 1 ~/Desktop/skyfall-suite-demo.mov &
sleep 2
python3 results/skyfall-live-eval/run_live_eval.py \
  --tasks /tmp/skyfall-demo-tasks.json \
  --runs /tmp/skyfall-demo-run \
  --summary /tmp/skyfall-demo-summary.json
wait
```

What to show: Finder switching list/column/icon view through AXPress, each
step verified by a tree re-read. The runner prints the per-task result and
writes the summary JSON to `/tmp/skyfall-demo-summary.json`.

## One screenshot for the X thread

`results/voice-hotkey-shots/pill-20261227-122800.png` — the HUD pill after
the live hotkey smoke: `✓ done: TextEdit, new document, type hello from
skydive (4/4 steps, plan template:textedit, 4035 ms)`. Crop to the pill plus
the spoken-text area; the raw frame is 4.1 MB and contains the whole desktop.

After recording, check the output with `ls -lh ~/Desktop/skyfall-*-demo.mov`
and `open ~/Desktop/skyfall-voice-demo.mov`.
