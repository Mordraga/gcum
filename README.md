# GCUM

Your Klipper printer's motion data, mapped to a Lovense toy. Fast travel
moves ramp intensity up, retractions and layer changes fire distinct
pulses, idle/standby drops to zero. Heart-monitor-styled live graph
because if we're doing this we're doing it with a bit.

Nobody asked for this. That's the point.

## How it works

```
Moonraker (websocket, motion_report)
        -> IntensityMapper (EMA smoothing + event pulse detection)
        -> LovenseClient (Lovense Connect local HTTP API)
        -> your business
```

## Requirements

- A Klipper printer with Moonraker running and reachable on your network
- Lovense Connect running locally with a paired toy
- Python 3.10+

## Setup

```bash
pip install -e .
```

Edit `gcum/main.py`:
- `MOONRAKER_HOST` — your Klipper host's IP (the machine running Moonraker,
  usually the Pi/SBC attached to the printer)
- `DRY_RUN` — leave this `True` until you've watched the graph behave
  sanely for a bit. Dry run logs what *would* be sent without hitting
  the Lovense API.

Run it:

```bash
python -m gcum.main
```

## Tuning

All exposed live in the UI:
- **min/max velocity** — the mm/s range that maps to strength 0-20.
  Defaults are 0-150mm/s, tune to your printer's typical travel speeds.
- **smoothing (EMA alpha)** — lower = smoother/slower to react, higher =
  twitchier and more responsive. Start around 0.25.
- **event pulses** — retraction and z-hop pulses are currently tuned in
  `gcum/core/mapping.py` (`MappingConfig`). Not yet exposed in the UI,
  PRs welcome (there are no PRs, there is no one else, but the sentiment
  stands).

## Known rough edges

- Accelerometer-based "true vibration" mode isn't wired up yet — current
  version derives everything from `motion_report` velocity, which is
  plenty reactive on its own but isn't literally reading your ADXL345.
  Burst-sampling accel data is a planned v2 if the velocity-only version
  isn't unhinged enough.
- Lovense Connect's command API has drifted across versions in the past —
  if commands aren't landing, check `gcum/core/lovense_client.py` against
  whatever your local Connect install actually expects.
- No config file yet, everything's hardcoded in `main.py`. Deal with it,
  it's a v0.1.

## Disclaimer

This sends real commands to a real device based on real machine data with
zero safety rails beyond a rate limiter. Test in dry-run mode first.
Don't leave it running unsupervised at max sensitivity on a printer doing
a 14-hour print. Use your judgment.
