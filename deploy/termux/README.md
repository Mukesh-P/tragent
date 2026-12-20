# Running Tragent 24/7 on a spare Android phone

A spare phone is a genuinely good host for this. One reason matters more than
the rest: **it has a residential IP address.** Yahoo Finance and several other
sources rate-limit datacenter IPs hard — that is exactly why Tragent needed a
provider fallback chain during development. A phone on your home connection
usually gets clean access where a cloud VM does not.

It is also free, silent, and already paid for.

---

## Before you start

Install these three apps **from F-Droid, not the Play Store**. The Play Store
versions are abandoned and will not work together.

| App | Why |
|---|---|
| **Termux** | The Linux environment itself |
| **Termux:API** | Provides `termux-wake-lock` — without it Android suspends the watcher |
| **Termux:Boot** | Restarts the watcher after a reboot. Open it once after installing |

---

## Install

```bash
# In Termux
pkg install -y git
git clone <your-repo> tragent      # or copy the folder over with syncthing/scp
cd tragent
bash deploy/termux/setup.sh
```

The script installs Python and dependencies, creates the venv, seeds `.env`,
runs a first collection, and registers the boot job plus a 15-minute watchdog.
Expect 10–20 minutes, mostly dependency compilation.

Then do these four by hand — **the script cannot do them, and it will not stay
running without the first three:**

1. Open **Termux:Boot** once (this is what arms restart-on-reboot).
2. Open **Termux:API** once.
3. Android **Settings → Apps → Termux → Battery → Unrestricted**.
4. Disable adaptive battery for Termux if your OEM offers it (Xiaomi, Samsung
   and OnePlus are the aggressive ones — search "*your phone* + don't kill my app").

---

## Daily use

```bash
./deploy/termux/watchdog.sh     # start (idempotent — safe to re-run)
tail -f logs/watcher.log        # watch it work
pkill -f scripts/watch.py       # stop
```

The watcher prints one line per cycle:

```
14:31:02  +7 articles · 48 unchanged · 3.1s
14:41:05  +0 articles · 55 unchanged · quiet x1.5 · 2.8s
14:56:11  +23 articles · 31 unchanged · BURST (RBI monetary policy) · 4.2s
```

`unchanged` is feeds answering **304 Not Modified** — the mechanism that makes
frequent polling cheap. `quiet x1.5` means nothing has published recently so the
interval stretched. `BURST` means a high-importance event is today and polling
sped up.

---

## Battery: the one real cost

Leaving a phone at 100% charge continuously is what kills batteries — swelling
within 6–12 months is common. Pick one:

- **Charge limiter** — many OEMs cap at 80% in settings (Samsung "Protect
  battery", OnePlus "Optimized charging"). Best option if available.
- **Smart plug on a schedule** — charge 4 hours a day, run on battery otherwise.
  Tragent idles at very low power between cycles.
- **Accept it** — a spare phone's battery is not what you are protecting. Just
  don't leave it charging under a pillow.

Keep it somewhere ventilated and face-down-on-cloth is not that. A phone doing
this work is barely warm; a phone charging at 100% all day in a drawer is not.

---

## Reaching it from your Mac

Do **not** port-forward this to the internet. Use Tailscale — free, and it puts
both devices on a private network:

```bash
# On the phone
pkg install tailscale && tailscaled &
tailscale up

# Then from the Mac
curl http://<phone-name>:8100/api/live
```

To serve the API on the phone, run alongside the watcher:

```bash
nohup .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8100 >> logs/api.log 2>&1 &
```

Both processes write to the same SQLite file. That is fine — `init_db()` enables
WAL mode, so the watcher can write while the API reads.

---

## Is it healthy?

```bash
curl -s http://127.0.0.1:8100/api/live
```

The field that matters is `freshness_seconds` — how long since a cycle
completed. If it exceeds roughly three times your news interval, the watcher is
wedged or Android killed it. `healthy` computes that for you.

`struggling_feeds` lists any source currently backing off, with its error. Feeds
die permanently now and then (three did during development); this is how you
find out without watching logs.

---

## Backups

The whole state is one SQLite file. Weekly is plenty:

```bash
mkdir -p ~/storage/shared/tragent-backups
cp tragent.db ~/storage/shared/tragent-backups/tragent-$(date +%F).db
```

Add to crontab (`crontab -e`) to automate:

```
0 3 * * 0 cd ~/tragent && cp tragent.db ~/storage/shared/tragent-backups/tragent-$(date +\%F).db
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Stops when screen goes off | No wake lock | `termux-wake-lock`; install Termux:API |
| Doesn't survive reboot | Termux:Boot never opened | Install it and open it once |
| Dies after hours | OEM battery killer | Battery → Unrestricted; check dontkillmyapp.com |
| `another watcher is running` | Stale lock from a killed process | `rm .tragent.lock` (the watchdog does this) |
| numpy fails to build | No wheel for this ABI | `pkg install clang cmake ninja` then retry |
| Storage filling up | Article history growing | See retention note below |

**Retention.** Roughly 1,500–2,000 articles a day, a few hundred KB. That is
~100 MB/year — fine. If you want it bounded, delete enriched articles older than
90 days; the driver states and analysis runs are already aggregates and are what
you actually keep.
