# Model download kit (Windows)

Downloads the uncensored open-weight models listed in `models.json` from Hugging Face onto a drive of your
choice. It's built for a download that takes many hours. Every file resumes where it stopped, every file is
checked against its published SHA-256 checksum, and the usual Windows problems are checked before it starts.

## What it downloads

The models turned on in `models.json` need about **905 GB**, which fits a 1 TB drive with about 90 GB to spare:

| Model | Size | Why |
|---|---|---|
| Kimi K3.1 Pro abliterated, 2-bit GGUF | 830 GB | Strongest open-weight model, with refusals removed |
| Meta Muse Glimmer 1.5 30B Uncensored, Q8_0 + vision | 36 GB | Best model that fits on one large GPU |
| Qwen4 35B-A3B Uncensored, Q4_K_M | 39 GB | Fast all-rounder; usable on a CPU with enough RAM |

Two more entries are switched off:

- **DeepSeek V4.1 Flash Uncensored (304 GB).** Turn it on *instead of* Kimi to save 525 GB.
- **A 17 GB copy of Muse Glimmer.**

To switch one on or off, open `models.json` in Notepad and change `"enabled": true` / `false`.

## How to use it

1. Copy this whole folder onto the drive the models should go on, for example `E:\model-download-kit`.
2. Double-click **START-HERE.cmd**. If Windows says "Windows protected your PC", click
   **More info > Run anyway**.
3. It checks the drive, the internet connection, any proxy, and Python. If Python is missing it offers to
   install Python 3.12 from python.org. It then shows exactly what it will download and asks before starting.
4. Leave it running. You can close the window whenever you like: run START-HERE.cmd again and every
   file continues from where it stopped.

The models go into `AI-Models` on the drive the kit is on (for example `E:\AI-Models`). If the kit is on
the Windows drive, it asks which drive to use. Each model gets its own folder. `README-MODELS.txt` in
`AI-Models` lists the models and the command that starts each one.

## Options

Add options after the name in a Command Prompt opened in this folder:

```
START-HERE.cmd -Dest E:\AI-Models         use this folder
START-HERE.cmd -DryRun                    show the plan and sizes, download nothing
START-HERE.cmd -Proxy http://proxy:8080   use a proxy (http://user:password@proxy:8080 if it needs a login)
START-HERE.cmd -HfEndpoint https://hf-mirror.com   use a mirror if huggingface.co is blocked where you are
START-HERE.cmd -Parallel 2                files downloaded at once (1-8, default 4)
START-HERE.cmd -Recheck                   check every finished file's checksum again
START-HERE.cmd -NoVerify                  skip checksums (not recommended)
START-HERE.cmd -Yes -SkipToken            no questions (for unattended runs)
```

## Things that can go wrong, and what the kit does about them

| Problem | What happens |
|---|---|
| Python missing, old, or a broken install | Finds any working Python 3.8+ (py launcher, PATH, usual folders, Anaconda). If none, offers the official installer, checks its digital signature, and installs it for your user only. No admin rights are needed. There's no venv and nothing to `pip install`: the downloader uses only Python's built-in modules. |
| Drive formatted FAT32 (4 GB file limit) | Stops before downloading and explains how to reformat as NTFS. exFAT works, with a warning. |
| Drive locked by BitLocker, unplugged, or read-only | Stops with a clear message before anything starts. |
| Folder inside OneDrive | Stops: OneDrive would try to upload hundreds of GB. |
| Ransomware protection (Controlled folder access) | Stops if the folder is protected, because it would silently block Python from saving. |
| Not enough space | Adds up the exact sizes first and refuses to start if they don't fit. If the drive fills up anyway, it stops cleanly. |
| Firewall or antivirus blocking Python | Says so, and shows the exact `python.exe` to allow. |
| Proxy (including automatic PAC setups) | Uses the same proxy Windows uses, or the one given with `-Proxy`. |
| Certificate errors | Python uses the Windows certificate store, so company certificates work. The pre-check also makes Windows fetch any missing root certificate. If it still fails, it explains the usual causes (wrong clock, HTTPS inspection). |
| Wi-Fi drops, router restarts, server errors | Retries by itself for about 3 hours per file, waiting longer each time. It obeys Hugging Face's "slow down" replies. |
| Window closed, PC restarted, power cut | Files continue from where they stopped. Progress is saved to the drive every 64 MB, so a power cut loses at most a few MB per file. |
| A file arrives corrupted | Its SHA-256 checksum won't match, so it is downloaded again. |
| A file changed on Hugging Face mid-way | It notices and starts that file again. |
| PC goes to sleep | It keeps Windows awake while it runs. A laptop can still sleep when the lid closes, so keep the lid open or set "When I close the lid" to "Do nothing" in Power Options. |
| Clicking in the window freezes it (QuickEdit) | It turns that console mode off while running. |
| Two copies started by accident | The second one refuses to start. |
| Hugging Face download limit (HTTP 402) | Stops cleanly and keeps everything. Wait a few hours and run it again, or add a free token. |
| Expired or wrong token | Carries on without the token. |
| Very long paths | Handled. Windows' 260-character limit doesn't apply. |

## Troubleshooting

- **"running scripts is disabled on this system"**: your PC's policy blocks PowerShell scripts. Install
  Python from <https://www.python.org/downloads/>, then run in a Command Prompt in this folder:
  `python downloader.py --dest E:\AI-Models --models models.json`
- **Firewall or antivirus**: allow the `python.exe` the error message shows, or try once with the antivirus web
  shield off. Downloads come from `huggingface.co` and its download servers (`*.hf.co`, `*.xethub.hf.co`).
- **Company proxy that needs your Windows login (NTLM)**: Python can't log in to those. Use
  `-Proxy http://user:password@proxy:port` if your IT allows basic login, or use another network.
- **Windows Update restarts**: pause updates for a week in Settings > Windows Update while it downloads.
  After a restart, run START-HERE.cmd again.
- **Downloads keep pausing with "file locked"**: real-time antivirus scanning of the big files. It retries
  by itself. If it happens a lot, add the `AI-Models` folder as an exclusion in Windows Security.
- **USB drive disconnects**: use a port on the back of the PC and a short, good cable. Run it again
  afterwards.
- **Speed**: about 20 hours on a 100 Mbit/s line and 2-5 hours on a fast one. `-Parallel 2` helps on weak Wi-Fi.
- **Logs**: `AI-Models\_logs` has a setup log and a download log for every run.

## Running the models

The models are GGUF files for [llama.cpp](https://github.com/ggml-org/llama.cpp/releases) (or apps built on
it). `README-MODELS.txt` has the exact command for each model. Muse Glimmer needs llama.cpp **b13502 or
newer** and Qwen4 needs **b12969 or newer**. Running Kimi at a usable speed needs about as much RAM plus GPU
memory as its size (830 GB). The two 30-35B models run on an ordinary gaming PC.

## Files

| File | What it is |
|---|---|
| `START-HERE.cmd` | Double-click this. It starts `download-models.ps1`. |
| `download-models.ps1` | Checks the PC, finds or installs Python, then runs the downloader. |
| `downloader.py` | Does the downloading (Python 3.8+, built-in modules only). Works on Linux and macOS too. |
| `models.json` | The list of models. Edit it to change what gets downloaded. |
