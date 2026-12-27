# HTTP vision grounder (Magpie) — DeepSeek attempt, status and fallback numbers

Thread jam_01MATH8Z1XE9PAQDG8MQH1S3GE · 2026-12-27 · offline (localhost gateway, no screen).

## Shipped

- `harness/skyfall_grounder_http.py` — `DeepSeekGrounder`, an OpenAI-compatible
  chat-completions vision grounder for the local Magpie gateway
  (`http://127.0.0.1:3425/v1`), returning the same `GroundResult` as the
  on-device Gemma grounder (grid on 0-1000 → display points via
  `skyfall_vision.grid_to_point`). Retries 429/5xx with backoff.
- `make_grounder(name)` + `SKYFALL_GROUNDER` env and `--vision-grounder`
  on `harness/skyfall_agent.py` (`--crop-vision` now selects the grounder).
- `experiments/vision_grounder_probe.py` — runs an HTTP grounder over the five
  saved image-link crops and the T32 window crop, with a hit test against the
  GO link's AX rect (229, 190, 80, 46).
- 5 unit tests for the grounder (`harness/tests/test_skyfall_grounder_http.py`).

## DeepSeek through the gateway: blocked right now (2026-12-27 10:06-10:15 CST)

| model | answer |
| --- | --- |
| `workbuddy/deepseek-v4.1-flash` | HTTP 200, error `insufficient_quota` — "WorkBuddy requires an active credit package even for 0-rate free models" |
| `auto/deepseek-v4.1-flash` | 403 `permission_error` — WorkBuddy restricted the account |
| `workbuddy-ai/deepseek-v4.1-flash` / `-sg` | 403 `permission_error` — WorkBuddy restricted the account |
| `opencode-zen-free/deepseek-v4.1-flash-free` | 429 — "Free usage limit reached … not asked again before 11:06 UTC+8" (Retry-After 3572 s) |

Text-only probe of `opencode-zen-free/deepseek-v4.1-flash-free` succeeded once
(answered "Hi") before the limit; the image call then hit the 429.

## Same HTTP grounder with the only working vision model on the gateway

`sensenova/sensenova-6.8-flash-lite` (via the same `/v1/chat/completions`
path, images accepted), `results/vision-grounder-probe-sensenova.json`:

| set | result |
| --- | --- |
| 5 saved link crops (`link-vision-1..5.png`) | 1×1 placeholder skipped; 4 valid 160×92 crops: **1/4 returned a point** (`{"point": [500,250]}` → inside the link); 3/4 answered with empty content ("no usable point"); retry of `link-vision-2` returned `[500, 250]` |
| T32 window crop (2400×1640, rect 221,60,1200,820) | grid `[286, 43]` → display point **(273, 295)** — x inside the GO rect (229–309) but **y 295 is below it (190–236): miss**; other calls returned empty content |
| latency | median 5.3 s, range 3.9–9.5 s per call |

For comparison: the on-device Gemma 4 E2B grounder was **0/5** on the same link
crops (it said "I cannot see an arrow link" — the crops only show a green GO
image), and on the window crop it landed in the Safari toolbar (430, 78).

To retry DeepSeek once the free limit resets (11:06 CST):

    python3 experiments/vision_grounder_probe.py \
        --model opencode-zen-free/deepseek-v4.1-flash-free --repeats 3 \
        --out results/vision-grounder-probe-deepseek.json


## Retry 12:01 and 12:54 CST — still blocked

- 12:01 CST: `opencode-zen-free/deepseek-v4.1-flash-free` → 429, "not asked again
  before 12:54 UTC+8" (Retry-After 3175 s).
- 12:54 CST (just after that reset): 429 again, message changed to "Free usage
  limit reached … this 429 until 00:00 UTC" (Retry-After 3948 s). The free
  allowance is exhausted for the day.
- `workbuddy/deepseek-v4.1-flash`: `insufficient_quota`; `workbuddy-ai/*` and
  `auto/deepseek-v4.1-flash`: 403 account restricted — unchanged at 12:54 CST.

No DeepSeek measurement exists yet; the HTTP grounder is in place and the
probe command above runs unchanged when a DeepSeek route answers.
