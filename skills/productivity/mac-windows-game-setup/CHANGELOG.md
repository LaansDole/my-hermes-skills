# Changelog — mac-windows-game-setup

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Bump `version:` in SKILL.md and add a matching section; the release workflow publishes it.

## [1.0.0] - 2026-12-11

- New skill: run Windows-only Steam games on a Mac with CrossOver, NotProton and MacGameFix, including the fix for black or crashing Unreal Engine videos.
- Checks which of CrossOver, Mac Steam, NotProton and MacGameFix are already installed before downloading anything.
- Downloads MacGameFix itself and verifies it against the author's published SHA-256 before installing it.
- Troubleshooting for a missing Compatibility tab (the Windows Steam inside CrossOver is open), games showing as not installed in Mac Steam, Steam updates breaking NotProton, and NotProton's Install button doing nothing while Steam runs.
