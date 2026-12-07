# PixelBro Worker for Windows (Lenovo Legion)

Lets PixelBro on the Mac hand generation jobs to this PC's NVIDIA GPU over your home network, so they run at the
same time as the Mac's own work instead of waiting in line.

| Job | Where it runs once paired | Engine on the PC |
|---|---|---|
| Images | **PC** | Stable Diffusion XL Turbo (diffusers, CUDA) |
| Songs, and scores for movies | **PC** (a movie's score is composed while the Mac renders its shots) | ACE-Step 1.5, 2B models + 0.6B planner |
| Coding specialist | **PC** | Ollama, `qwen2.5-coder:7b` |
| Deep reasoning | **PC** | Ollama, `deepseek-r1:8b` |
| Chat while the Mac renders a video or movie | **PC** | Ollama, `qwen2.5:7b-instruct` (instead of the Mac's small standby model) |
| Everyday chat | Mac | the Mac's main model, unchanged |
| Videos and movies | Mac | LTX-2.3 runs on Apple Silicon only, and needs far more than 8 GB of video memory |

Each job type can be switched on or off on the Mac. If the PC is off, asleep or paused, or a job fails
there, the Mac simply does the job itself. Jobs from private chats stay on the Mac unless you allow them.

## What you need

- Windows 10 or 11, 64-bit, signed in with your normal account.
- An NVIDIA GPU with a current driver. RTX 50-series cards (like the RTX 5070 in this Legion) need driver **570 or
  newer**: update it with the NVIDIA App or Lenovo Vantage > System Update.
- About **45 GB** free disk space and a decent internet connection (about 35 GB is downloaded).
- The PC and the Mac on the same network.

## Install (one time)

1. Copy this whole `legion_worker` folder to the PC (USB stick, or a shared folder on the network).
2. Double-click **`Install PixelBro Worker.cmd`**. It runs two scripts:
   - `install.ps1` installs everything into `%LOCALAPPDATA%\PixelBroWorker` (takes 30-60 minutes, mostly
     downloads). Safe to run again: finished steps are skipped, and an interrupted download resumes.
   - `setup.ps1` creates the pairing code, opens the firewall for your home network, offers to keep the PC awake
     while it's plugged in, and starts the worker now and whenever you sign in to Windows. Windows asks for
     administrator permission once.
3. At the end the PC shows its **address** and a **pairing code**, for example:

   ```
   PC address:    192.168.1.40
   Pairing code:  K7QF-2M9X-...
   ```

4. On the Mac, open PixelBro > **Settings** > **Legion GPU helper**, enter both, and press **Pair**.
   Pick which jobs it takes, and which of its models to use. Done.

> If the PC's network is marked **Public**, Windows blocks the Mac. Setup offers to switch it to **Private**: say
> yes for your home network (never for café or hotel Wi-Fi).

Tip: give the PC a fixed address in your router (a "DHCP reservation") so the Mac always finds it.

## Dashboard

Click **PixelBro Worker** in the Start menu (or on the desktop). It starts the worker if it isn't running and opens
its dashboard in your browser at `http://127.0.0.1:6970` (this PC only; it isn't reachable from the network):

- live GPU load (with a 2-minute graph), temperature, power and video memory; CPU load; RAM
- what it's doing right now, what it holds in memory (and whether the image model is in video memory), when the Mac
  last called
- a history of jobs: images, songs and text answers, with model, size, who sent it, how long it waited and took,
  and how it ended (prompts are never kept)
- **Pause / Resume**, and **Stop worker**: a clean shutdown (the music engine is stopped too, and nothing restarts
  it until you click the shortcut again or type `pixelbro-worker start`)

## Day to day

Open any terminal on the PC (it's already running in the background; there is no window):

```
pixelbro-worker open        open the dashboard (starts the worker first if needed)
pixelbro-worker status      what it's doing
pixelbro-worker pause       stop taking jobs (before gaming: frees the GPU right away)
pixelbro-worker resume      take jobs again
pixelbro-worker restart     after an update, or if something seems stuck
pixelbro-worker logs        follow the log
pixelbro-worker pairing     show the address and code again
pixelbro-worker new-code    make a new pairing code (pair again on the Mac afterwards)
pixelbro-worker uninstall   remove everything (Ollama stays installed)
```

The worker lets go of the GPU after 5 idle minutes, so games and other apps get it back. While it's paused, the
Mac sees that and does every job itself.

**Laptop tips:** keep it plugged in (the GPU is limited on battery), and leave the lid open or set Windows'
*"When I close the lid"* to *"Do nothing"* (plugged in) if you want it to keep working closed.

## Updating

**From the Mac (after a one-time setup):** in PixelBro, Settings > Legion GPU helper > Updates, set an update
passphrase. Then copy the `legion_worker` folder to the PC and run the installer once more: it pins the Mac's update
key. From then on, when the Mac has newer worker code, an update icon appears on the Legion card in PixelBro; click
it and enter the passphrase. The PC checks the signature against the pinned key, installs the new code, restarts,
and goes back to the previous code by itself if the new code won't stay running. An update can also bring new
Python packages (the PC installs them on restart, before loading anything) and new models (listed in the worker's
models.json; the PC downloads any that are missing in the background). PixelBro can remember the passphrase on the
Mac so updates are one click. Changes to Windows settings (firewall, sign-in task) and ACE-Step itself still need
the installer.

**By hand:** copy a newer `legion_worker` folder to the PC and double-click `Install PixelBro Worker.cmd` again. Your pairing code
and downloaded models are kept, so the Mac doesn't need to pair again.

## Advanced options

```
powershell -ExecutionPolicy Bypass -File install.ps1 -SkipMusic                  # no ACE-Step (saves ~15 GB)
powershell -ExecutionPolicy Bypass -File install.ps1 -OllamaModels qwen3:8b,deepseek-r1:8b
powershell -ExecutionPolicy Bypass -File install.ps1 -InstallDir D:\PixelBroWorker
powershell -ExecutionPolicy Bypass -File setup.ps1 -MacAddress 192.168.1.20      # only the Mac may connect
powershell -ExecutionPolicy Bypass -File setup.ps1 -Port 7000 -Name "Gaming PC"
```

More text models: `ollama pull <name>` on the PC; they then appear in the Mac's model lists for the Legion. Models
of 7-8B parameters fit entirely in an 8 GB GPU and run fast; bigger ones spill into the PC's memory and slow down a lot.

Settings live in `%LOCALAPPDATA%\PixelBroWorker\config.json` (restart the worker after editing):
`idle_unload_min` (default 5), `ace_lm_model` (`acestep-5Hz-lm-0.6B`; `acestep-5Hz-lm-1.7B` on 12 GB+ cards),
`image_models`, `allow_model_downloads`.

## Troubleshooting

| Problem | Fix |
|---|---|
| "No NVIDIA driver found" / GPU check failed | Update the NVIDIA driver (570+ for RTX 50-series), restart, run the installer again. In Lenovo Vantage, make sure the GPU isn't disabled. |
| The Mac says *Offline* | `pixelbro-worker status` on the PC. Same network? PC asleep? Network set to Public? Run `setup.ps1` again to repair the firewall. |
| The Mac says the certificate changed | The worker was reinstalled from scratch: pair again with the code from `pixelbro-worker pairing`. |
| Songs fail | `pixelbro-worker logs`, and `%LOCALAPPDATA%\PixelBroWorker\logs\ace_step.log`. Close games or GPU-heavy apps. If DLLs are reported missing, install the *Microsoft Visual C++ Redistributable (x64)*. |
| "The GPU ran out of memory" | Something else is using the GPU (a game, a browser with hardware acceleration, another AI app). Pause the worker while gaming. |
| It was fine, then stopped | `pixelbro-worker restart`. |

## Security

- The worker serves **HTTPS only**, with its own certificate. The Mac pins that certificate when it pairs: it
  checks that the PC knows the pairing code before trusting it, and sends the code only after that.
- **Locked to one Mac.** Right after pairing, the Mac gives the PC its own certificate, and from then on the PC's
  network port only completes a connection with that Mac's key. Any other device, even one that has the pairing
  code, is cut off before it can send a single request. Traffic both ways is encrypted (TLS 1.2+), so someone on
  your network can't read or change it. To pair a different Mac, make a new pairing code on the PC (`pixelbro-worker
  new-code`, or setup with `-NewPairingCode`): that also forgets the old Mac.
- Every request also needs the pairing code; repeated wrong codes from one address are locked out for 10 minutes.
- Picture edits send the picture to change along with the job; the PC checks it's a real PNG, JPEG or WebP of a sensible size before opening it.
- **If the Mac itself were hacked**, it still can only ask for images, songs and text answers. It can't run
  programs on the PC, read its files, or change its settings. It can't fetch image models the PC hasn't approved, or
  Ollama models from outside Ollama's official library. Every job setting is range-checked first.
- The firewall opens the port to your local network only (or just the Mac with `-MacAddress`).
- Ollama and the music engine listen on this PC only (`127.0.0.1`); the Mac reaches them through the worker, which
  allows only the calls PixelBro needs (it can't delete or replace models).
- Nothing is kept: images and songs are handed to the Mac and deleted from the PC; prompts aren't logged.

## How it fits together

```
 Mac: PixelBro (backend/legion.py)  --HTTPS, pinned cert + code-->  PC: pixelbro_worker (port 6971)
                                                                      |- images:  diffusers SDXL (CUDA)
                                                                      |- songs:   ACE-Step API  (127.0.0.1:8001)
                                                                      '- text:    Ollama        (127.0.0.1:11434)
```

One job uses the GPU at a time (an 8 GB card can't hold SDXL, ACE-Step and a 7B model at once); switching engines
unloads the previous one. Files: `worker/pixelbro_worker/` (the service), `install.ps1`, `setup.ps1`,
`pixelbro-worker.ps1`, `lib/common.ps1`.
