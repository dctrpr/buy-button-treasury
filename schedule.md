# Scheduling the Lighter pipeline (macOS launchd)

`lighter_pipeline.py` runs the whole fee→HOOD flow hands-off:
bridge (WETH→USDC) → deposit (USDC→Lighter intent address) → press (extend 1x HOOD long).
Each step is a no-op when there's nothing to do, so running every few hours is safe.

**The only manual step is the claim** on NOXA (fun.noxa.fi) — that drops WETH into the
treasury on Robinhood Chain. Everything after is automatic. (Claim is left manual on
purpose: it's a nice content beat, and auto-claiming fees isn't worth the risk at this size.)

## Setup (once)

```
pip3 install -r requirements.txt
```

Create `~/Library/LaunchAgents/com.buybutton.treasury.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.buybutton.treasury</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>/path/to/buybutton/treasury/lighter_pipeline.py</string>
    <string>--run</string>
  </array>
  <key>StartInterval</key><integer>43200</integer>  <!-- every 12 hours -->
  <key>WorkingDirectory</key><string>/path/to/buybutton/treasury</string>
  <key>StandardOutPath</key><string>/path/to/buybutton/treasury/pipeline.log</string>
  <key>StandardErrorPath</key><string>/path/to/buybutton/treasury/pipeline.log</string>
</dict></plist>
```

Load it:
```
launchctl load ~/Library/LaunchAgents/com.buybutton.treasury.plist
```

Watch it: `tail -f pipeline.log`. Unload: `launchctl unload ~/Library/LaunchAgents/com.buybutton.treasury.plist`.

Notes:
- The script self-sets SSL_CERT_FILE from certifi, so launchd doesn't need extra env.
- The Mac must be awake for launchd to fire. For true 24/7, run the same command on a
  small always-on box (Pi / cheap VPS).
- Keep dust native ETH on BOTH Robinhood Chain and Arbitrum for gas, or steps skip.
- Nothing here can sell/close — there is no such code path.
```
