# Hearthstone Battlegrounds Agent

Windows desktop agent for Hearthstone Battlegrounds, with an optional local Django demo.

## Desktop app

- Windows 10/11, x64, Python 3.12, and the Hearthstone client are required.
- Install the bundled dependencies from the repository root:

  ```powershell
  py -3.12 -m venv .venv
  .venv\Scripts\python.exe -m pip install --no-index --find-links wheels -r requirements.txt
  ```

- Start the desktop console with `.venv\Scripts\pythonw.exe app_desktop.pyw`.
- In the console, configure a vision-capable model endpoint, test the image connection, and start the live agent. API credentials are stored locally using Windows DPAPI for the current Windows user.
- During live play, screenshots are sent to the configured model endpoint. The agent uses fresh observations, local recruit strategy, game-log data when available, and validated mouse input.

## Desktop strategy coach

The desktop application now starts a read-only coach. Open Hearthstone yourself,
click **开始策略教练**, then switch to the game. The overlay shows the next
recommended action, reason, alternatives, conditions for the following step,
uncertainty and observation time. Mouse clicks, drags, end-turn inputs, automatic
queueing, game resizing and focus recovery are disabled in this desktop mode.
The former `--start-live` flag starts observation only.

A single background vision request runs while local frames are checked every
400 ms. Card/hand/resource-region changes or advice expiry invalidate the last
suggestion; unchanged frames suppress repeat requests until an eight-second
refresh. This is not a claim of millisecond model inference or globally optimal
play. Advice still depends on screenshot quality, current card knowledge and relay
latency. The local `coach-advice.json` contains the latest advice and validity flag.
Use `--coach-report PATH` to verify the packaged input guards without a game or API.

## Build the Windows executable

Build in the same virtual environment that contains the runtime dependencies:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.venv\Scripts\python.exe -c "import taverngym; print(taverngym.game_version())"
.venv\Scripts\python.exe -m PyInstaller --clean TavernAgentDesktop.spec
```

The onedir output contains `TavernAgentDesktop.exe` and its `_internal` runtime directory. A global PyInstaller installation may miss the native TavernGym wheel installed in `.venv`; use the environment's Python explicitly. Validate the packaged catalog with `dist\TavernAgentDesktop\TavernAgentDesktop.exe --catalog-report catalog-check.json` before starting a live game.

## Django demo

`Start.cmd` starts the local Django demo at `http://127.0.0.1:8767`. The demo simulator is separate from live desktop control.

## Checks

Run the focused regression scenarios from the repository root:

```powershell
py -3.12 tests\check_buy_recovery.py
py -3.12 tests\check_economy_turn.py
py -3.12 tests\check_closed_loop.py
py -3.12 tests\check_continuity_regressions.py
py -3.12 tests\check_match_lifecycle.py
py -3.12 tests\check_fast_observation.py
```

The live agent is experimental. Vision quality, relay latency, game updates, and card-specific mechanics affect results; a complete match is not guaranteed.

The live loop separates complete recruit observations from short hand/discover follow-ups after a purchase, discover choice, or spell. A short follow-up reads fresh hand positions and board capacity without repeating opponent history, combat estimates, or strategic prose. It permits only free play/spell/magnetic/discover candidates; purchases, sales, rerolls, hero powers, and end-turn actions are filtered locally. One failed or empty short observation falls back to the complete observation. This reduces requested information; it is not a guarantee of a faster live model response.

Once a recruit countdown has been read, the live runner uses an absolute per-turn deadline: model waiting is capped at `remaining seconds - 3 seconds`. Inside that reserve, it makes at most one end-turn attempt from a newly captured frame, after foreground/fresh-pixel validation; later probes are short and never send another paid recruit action for that expired turn. The log labels this as an attempted input, not a confirmed turn end. If the countdown is unread, the reserve cannot be armed yet, so the first phase-observation request remains subject to the ordinary request timeout.

The deadline fallback is an emergency loss-prevention policy, not a value-maximizing move: if the timer is inside the 3-second reserve, it attempts the previously verified end-turn control rather than wait for another model response. It does not prove the end click was accepted, and Hearthstone/network/animation delays can still defeat the attempt.

Local action confirmation follows the exact matched entity across zones and rejects unknown card identity, ambiguous source entities, or a different game epoch. For clients representing Bob's shop in PLAY, purchase confirmation requires a shop entity first matched to the visible screenshot; a cross-controller hand transfer is then allowed for that entity only. A log-confirmed input is not automatically retried merely because pixels look unchanged. The next action always uses a fresh screenshot.

Live sessions write a bounded local `match-audit.json` beside the existing local settings. It records observed phases, sent inputs, confirmed/unresolved effects, expired replies, API failure stage/category/elapsed time (without credentials or response bodies), and an observed result. An input being sent is not reported as a confirmed gameplay effect. Regression replay results are offline tests and do not certify live playing strength. OpenAI-compatible vision requests use server-sent events (when supported) so the relay can return headers before model generation finishes; unsupported relays fall back once and cache that capability per endpoint/model. After a buy/play/sell drag, the agent samples source and destination zones twice. It retries once only if both remain pixel-stable, the game stays foreground, and the whole scene shows no phase transition; animation or focus loss discards the old coordinates. Local Power.log data may enrich an already-visible minion in the board, hand, or shop only when the exact ordered card IDs uniquely match one controller; stale, partial, ambiguous, hidden, or empty zones are not merged. After a matching buy/play/sell zone transition, the pending action is confirmed from the log within a bounded 320 ms poll instead of waiting for the next vision response solely to confirm the mouse event. The next action still requires fresh coordinates. The offline catalog diagnostic does not enumerate desktop windows or require a running game. The client also uses a smaller JPEG quality and a 3,000-token output cap to reduce avoidable transfer/generation work. Streaming cannot make slow model generation or an overloaded relay fast, and local log corroboration cannot replace screenshot coordinates or guarantee correct strategy.

TavernGym uses the AutoTavern Windows build at commit `1c2086a997afde46d68c6c5992cab194ddcfce88`; its license is included with the bundled wheel. [AutoTavern](https://github.com/MCG-NJU/AutoTavern/tree/1c2086a997afde46d68c6c5992cab194ddcfce88)
