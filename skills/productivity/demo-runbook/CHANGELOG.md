# Changelog — demo-runbook

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Bump `version:` in SKILL.md and add a matching section; the release workflow publishes it.

## [0.2.0] - 2026-12-26

- Video frames show an address bar with the live URL and the mouse pointer, with a ring on each click.
- `cdp.py`: `clickel`, `typeinto` and `key` send real input events.
- `record-journey.sh`: `shots` mode for stills and a dry run; `PY` selects the Python.
- Setup uses a venv with Hermes' `PYTHONPATH` unset, which otherwise breaks Pillow.
- Recordings made with 0.1.0 have no URL or pointer log and must be recorded again.
- Default idle-gap cap is 4 s (was 2.5 s).

## [0.1.0] - 2026-11-07

- Initial tracked version.
