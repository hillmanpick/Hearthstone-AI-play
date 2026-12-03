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

## Build the Windows executable

Install the build dependency with `py -3.12 -m pip install -r requirements-build.txt`, then run `pyinstaller --clean TavernAgentDesktop.spec`. The onedir output contains `TavernAgentDesktop.exe` and its `_internal` runtime directory.

## Django demo

`Start.cmd` starts the local Django demo at `http://127.0.0.1:8767`. The demo simulator is separate from live desktop control.

## Checks

Run the focused regression scenarios from the repository root:

```powershell
py -3.12 tests\check_buy_recovery.py
py -3.12 tests\check_economy_turn.py
py -3.12 tests\check_closed_loop.py
```

The live agent is experimental. Vision quality, relay latency, game updates, and card-specific mechanics affect results; a complete match is not guaranteed.

TavernGym uses the AutoTavern Windows build at commit `1c2086a997afde46d68c6c5992cab194ddcfce88`; its license is included with the bundled wheel. [AutoTavern](https://github.com/MCG-NJU/AutoTavern/tree/1c2086a997afde46d68c6c5992cab194ddcfce88)
