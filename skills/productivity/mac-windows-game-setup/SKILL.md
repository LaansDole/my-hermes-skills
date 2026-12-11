---
name: mac-windows-game-setup
description: Use when a Windows-only Steam game has to run on a Mac through CrossOver, especially when in-game videos or cutscenes are black, frozen or crash, or when a game's Properties window in Steam has no Compatibility tab.
version: 1.0.0
metadata:
  hermes:
    tags: [macos, crossover, steam, notproton, macgamefix, unreal-engine, gaming]
    requires_toolsets: [terminal]
---

# mac-windows-game-setup

Run Windows-only Steam games on a Mac with CrossOver, and fix the black or crashing in-game videos that Unreal Engine games show under it. Uses three pieces: CrossOver (paid translator), NotProton (connects CrossOver to the Mac Steam client), MacGameFix (per-game fixes, including the video one).

## When to use

- A Steam game has no Mac version and the user wants to play it on a Mac.
- The game runs under CrossOver but its cutscenes or intro videos are black, frozen, or crash it.
- Steam's game Properties window has no **Compatibility** tab.

Not for games Steam already lists as Mac-compatible, and not for a CrossOver free trial (the trial cannot run this).

## Check what is already there

```bash
ls /Applications | grep -iE 'steam|notproton|macgamefix'
ls ~/Applications | grep -i cross
ls ~/Library/Application\ Support/Steam/compatibilitytools.d   # NotProton is installed when notproton-<build> is here
```

## One-time setup

The user does the GUI steps; do the downloads for them.

1. **CrossOver** — paid, from CodeWeavers. It installs to `~/Applications/CrossOver.app`.
2. **Mac Steam** — from store.steampowered.com. Must be the Mac app in `/Applications/Steam.app`.
3. **NotProton** — `github.com/NotProtonNot/NotProton/releases`.
4. **MacGameFix** — `github.com/MathiasKowoll/MacGameFix/releases`. Fetch the latest release, check the zip against the `.sha256` the author publishes next to it, unzip, move `MacGameFix.app` to `/Applications`:
   ```bash
   ZIP=$(curl -s https://api.github.com/repos/MathiasKowoll/MacGameFix/releases/latest \
         | jq -r '.assets[] | select(.name | test("^MacGameFix-[0-9.]+\\.zip$")) | .browser_download_url')
   curl -sLO "$ZIP" && curl -sLO "$ZIP.sha256" && shasum -a 256 -c "$(basename "$ZIP").sha256"
   unzip -q "$(basename "$ZIP")" -d macgamefix && mv macgamefix/MacGameFix.app /Applications/
   ```
   The check must print `OK`. If the API call is rate-limited, take the asset URLs from the releases page instead.
5. **Quit Steam** — menu bar **Steam → Quit Steam**. Closing the window is not enough.
6. **Open NotProton** — click **Install** next to NotProton, then **Set Up** next to CrossOver. Every circle must show a tick. Then quit NotProton.
7. **Open MacGameFix** — on the **Improvements** tab install **"Unreal Engine videos"**, then quit MacGameFix.

## Per game

8. **Open Mac Steam**, Library, right-click the game, **Properties**.
9. **Compatibility** — tick **"Force the use of a specific Steam Play compatibility tool"** and choose **NotProton**. Under **Game Fixes**, switch on **"Unreal Engine videos"**.
10. **Play**.

## Common mistakes

| Symptom | Cause and fix |
|---|---|
| No **Compatibility** tab in Properties | The wrong Steam is open. Windows-style `_ □ X` buttons in the top-right mean it is the Windows Steam inside CrossOver. Quit it and open `/Applications/Steam.app`. Never launch Steam from the CrossOver folder. |
| Game shows as not installed after switching to Mac Steam | It was installed in CrossOver's Windows Steam. Set Compatibility first, then install it again in Mac Steam. |
| It worked before, broke after a Steam update | Turn on **"Block Steam client updates"** on NotProton's Status screen. |
| Install button in NotProton does nothing | Steam is still running. Quit Steam and press the refresh button in NotProton's top-right corner. |

## Verify

```bash
ls ~/Library/Application\ Support/Steam/compatibilitytools.d   # notproton-<build> exists
pgrep -l steam_osx                                            # Mac Steam running
```
