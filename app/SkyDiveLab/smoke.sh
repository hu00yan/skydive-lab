#!/bin/bash
# Smoke test the built menu-bar app on an idle machine: launch it, confirm the
# app and its harness child are alive, then quit and confirm the child exited.
set -uo pipefail
APP="$HOME/Applications/SkyDiveLab.app"
LOG="$HOME/Library/Application Support/SkyDiveLab/skydivelab.log"
echo "idle before: $(ioreg -c IOHIDSystem | awk -F'= ' '/HIDIdleTime/ {print int($2/1000000000); exit}') s"
open -a "$APP"
sleep 4
echo "app:    $(pgrep -f "SkyDiveLab.app/Contents/MacOS/SkyDiveLab" | tr '\n' ' ')"
echo "child:  $(pgrep -f "harness.voice_command listen" | tr '\n' ' ')"
echo "hotkey: $(pgrep -f "voice-hotkey" | tr '\n' ' ')"
[ -f "$LOG" ] && tail -3 "$LOG"
osascript -e 'tell application "SkyDiveLab" to quit' >/dev/null 2>&1 || pkill -f "SkyDiveLab.app/Contents/MacOS/SkyDiveLab"
sleep 1.5
left="$(pgrep -f "harness.voice_command listen" | tr '\n' ' ')"
if [ -z "$left" ]; then echo "child stopped: yes"; else echo "child stopped: NO ($left)"; pkill -f "harness.voice_command listen"; fi
left="$(pgrep -f "voice-hotkey" | tr '\n' ' ')"
if [ -z "$left" ]; then echo "hotkey helper stopped: yes"; else echo "hotkey helper stopped: NO ($left)"; pkill -f "voice-hotkey"; fi
