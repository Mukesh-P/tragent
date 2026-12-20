# Pick up here — phone deployment

Everything below assumes the Mac and the phone are on the **same wifi**.

---

## Where things stand

**Done on the phone:**
- Termux, Termux:API, Termux:Boot installed from F-Droid
- Python deps installed — numpy from `pkg install python-numpy`, the rest via pip
  into a venv created with `--system-site-packages`
- Tragent transferred to `~/Tragent`, `.env` created
- `scripts/collect.py` ran successfully once
- tmux installed (session `build`)

**Not done:**
- The phone still has the **old** `app/collectors/base.py`. Four feeds
  (Moneycontrol and friends) return 403 from the phone's IP. Not fatal — they
  back off automatically and Google News covers the same stories.
- Watcher not yet running continuously
- Sleep test and reboot test not yet passed

**The open question this is all for:** does the phone's residential IP get
`55/55` series where the Mac only gets `50/55`? If yes, it recovers India VIX,
Sensex and Bank Nifty, and the phone earns its place. If it also gets 50/55,
the phone buys you nothing the Mac doesn't already do.

---

## Step 1 — Get the Mac's IP (it changes daily)

On the **Mac**:

```bash
ipconfig getifaddr en0
```

Write it down. Everywhere below, replace `MACIP` with what this prints.

---

## Step 2 — Serve the project from the Mac

```bash
cd "/Users/mukeshp/Desktop/College Projects/Tragent"
python3 -m http.server 8899 --bind 0.0.0.0
```

Expect `Serving HTTP on 0.0.0.0 port 8899`. **Leave this terminal open.**

Serving the project folder directly — no tarball, so nothing can be stale.

---

## Step 3 — Check the phone can reach it

On the **phone**, in Chrome, visit `http://MACIP:8899/`

- File listing → good, continue
- "Can't be reached" → Mac firewall (`System Settings → Network → Firewall`
  → off), or you're on different wifi / guest SSID / mobile data

Don't proceed until Chrome shows the listing.

---

## Step 4 — Pull the three changed files

In Termux:

```bash
cd ~/Tragent
termux-wake-lock

curl -fL -o app/collectors/base.py    http://MACIP:8899/app/collectors/base.py
curl -fL -o scripts/smoke_test.py     http://MACIP:8899/scripts/smoke_test.py
curl -fL -o requirements-termux.txt   http://MACIP:8899/requirements-termux.txt

grep -c "_ACCEPT_ENCODING" app/collectors/base.py
```

That last line must print **3 or more**.

If it prints `0`, the download didn't work. Check:
```bash
head -3 app/collectors/base.py
```
If it starts with `<!DOCTYPE html>` you saved an error page — the URL is wrong
or the server isn't running.

Then confirm the fix is live:

```bash
.venv/bin/python -c "from app.collectors.base import _ACCEPT_ENCODING as e; print(e)"
```

Must print `gzip, deflate`.

---

## Step 5 — Collect

```bash
tmux new -s build          # or: tmux attach -t build
cd ~/Tragent
termux-wake-lock
.venv/bin/python scripts/collect.py
```

**Two numbers to report back:**

1. `news ... (N/55 feeds unavailable)` — want `0/55`
2. `series ... N/55 series live` — **this is the one that matters.**
   Mac gets 50/55. If the phone gets 55/55, the residential IP paid off.

Detach with `Ctrl-b` then `d` if you need to walk away.

---

## Step 6 — Start the watcher

```bash
cd ~/Tragent
mkdir -p logs
chmod +x deploy/termux/*.sh
./deploy/termux/watchdog.sh
tail -f logs/watcher.log
```

Lines should appear every ~10 minutes:

```
09:41:05  +7 articles · 48 unchanged · 3s
```

`Ctrl-C` stops the tailing, not the watcher.

---

## Step 7 — The two tests that actually matter

**Sleep test.** Lock the screen, wait 30 min, come back:
```bash
tail -5 ~/Tragent/logs/watcher.log
```
New timestamps = wake lock holding. This one already failed once, so it's the
important one. If it fails: Termux:API missing, or
`Settings → Apps → Termux → Battery` isn't set to **Unrestricted**.

**Reboot test.** Restart the phone, wait 5 min:
```bash
tail -5 ~/Tragent/logs/watcher.log
```
New lines = Termux:Boot armed. If nothing, you never opened the Termux:Boot
app — open it once and reboot again.

---

## Daily commands

```bash
cd ~/Tragent
./deploy/termux/watchdog.sh          # start (safe to re-run)
tail -f logs/watcher.log             # watch
pkill -f scripts/watch.py            # stop
make live                            # health check
.venv/bin/python scripts/report.py   # the market view
```

---

## Gotchas already hit today

| Problem | Cause | Fix |
|---|---|---|
| `cannot link executable` | Stale package index | `pkg update && pkg upgrade -y` |
| numpy build fails on `ctanhl` | Android bionic has no long-double complex math | `pkg install python-numpy`; venv needs `--system-site-packages` |
| Session died on sleep | No wake lock | `termux-wake-lock`; Battery → Unrestricted; run long jobs in `tmux` |
| `sessions should be nested` | Already inside tmux | You're in it — just carry on |
| `binary output can mess up your terminal` | `-O` got mangled | Use `curl -fL -o filename URL` |
| `could not connect` | Mac IP changed overnight | Re-run `ipconfig getifaddr en0` |
| Downloaded file was yesterday's | Stale tarball | Serve the project folder directly, no tarball |

---

## If the transfer keeps fighting you

Don't burn another evening on it. Run the collection with the code already on
the phone:

```bash
cd ~/Tragent && termux-wake-lock && .venv/bin/python scripts/collect.py
```

The 403 feeds back off on their own and cost you very little. The `series`
number — the thing worth knowing — doesn't depend on the fix at all.

And the honest fallback: **everything runs on the Mac today** with `make watch`.
The phone is an optimisation, not a requirement.
