# Google Takeout import

This project helps you move a **Google Takeout** archive (especially Google Photos) onto your own storage in two steps:

1. **`download_takeout.py`** — Download every part of a Takeout export reliably (resume-friendly downloads via `curl`).
2. **`restore_takeout_metadata.py`** — Copy the exported tree to a destination folder and **embed** the JSON sidecar metadata (dates, GPS, titles, tags) into image and video files using **ExifTool**, so apps like Synology Photos see correct EXIF/XMP data.

The downloader needs your google password in the environment variable GOOGLE_PASSWORD because google periodically resets authentication when downloading files, but there's a workaround in the code to re-login when needed. It was driving me crazy that every 20 minutes the download would stop, and I had to re-login

## Prerequisites

### Python

Use Python 3.10+ (stdlib features such as `zoneinfo` and modern typing are assumed).

### Linux packages

On Debian/Ubuntu (adjust for other distros):

```bash
sudo apt update
sudo apt install -y \
  python3 \
  python3-pip \
  python3-venv \
  curl \
  libimage-exiftool-perl \
  findutils \
  coreutils
```

- **`curl`** — Used by `download_takeout.py` for large, resumable downloads.
- **`libimage-exiftool-perl`** — Provides the `exiftool` command used by `restore_takeout_metadata.py`.
- **`findutils`** / **`coreutils`** — Used for file counting during metadata restore (`find`, `wc`); usually already present.

Install **Google Chrome** or **Chromium** yourself if it is not already installed (needed for debugging port and Takeout UI login). Example on Ubuntu:

```bash
# Example: Google Chrome .deb from Google, or:
sudo apt install -y chromium-browser
```

### Python dependencies

From the project directory:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

This installs **Playwright** for Python. This project connects Playwright to your **existing** Chrome via CDP; you do not need to run `playwright install chromium` unless you also want Playwright-managed browsers for other work.

## Part 1: Download Takeout archives

1. **Start Chrome with remote debugging** and a dedicated user data dir (example):

   ```bash
   google-chrome --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-takeout-profile"
   ```

   Or with Chromium:

   ```bash
   chromium --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-takeout-profile"
   ```

2. In that Chrome window, **sign in to Google** and open the Takeout page where your export is ready — the page that lists **download** links for each zip part.

3. (Optional) If your own setup uses **`GOOGLE_PASSWORD`** in the environment for signing in or tooling, set it however you usually do. **`download_takeout.py` does not read that variable**; downloads use the session cookies from the Chrome tab above. It uses it however to re-authenticate automatically.

4. Run the downloader (with your venv activated):

   ```bash
   python download_takeout.py
   ```

   When prompted, press Enter **after** that Takeout download page is open and visible. The script will:

   - Connect to `http://127.0.0.1:9222`
   - Collect download links from the active tab
   - Save cookies to `takeout_cookies.txt`
   - Download each part into **`google_takeout_downloads/`** as `takeout-part-001.zip`, `takeout-part-002.zip`, …  
   - Wait **60 seconds** between parts to reduce rate limiting (see `DELAY_SECONDS` in the script if you need to change it)

   Failed downloads can be re-run; **`curl` resumes** partial files (`--continue-at -`).

## Part 2: Unzip the Takeout export

Takeout delivers **zip** files (often split into multiple parts). Unpack them into a folder you will use as **`--source`** for the metadata step.

Example — single directory for the merged tree:

```bash
mkdir -p ~/takeout_unpacked
cd ~/takeout_unpacked

# If you have one zip:
unzip -q /path/to/google_takeout_downloads/takeout-part-001.zip

# If you have several parts, unzip each (order usually does not matter for separate archives):
for z in /path/to/google_takeout_downloads/takeout-part-*.zip; do
  unzip -q -o "$z"
done
```

Use **`-o`** to overwrite if you re-unzip, or unpack into a fresh directory to avoid mixing runs. After extraction you should see your Google Photos / Takeout folder layout (media files plus `*.json` sidecars, `metadata.json` in albums, etc.).

## Part 3: Restore metadata into media files

`restore_takeout_metadata.py` **copies** from your unpacked Takeout root into a **new** destination tree and writes metadata into photos/videos where a supplemental JSON sidecar exists.

**Requires `exiftool` on your PATH** (from `libimage-exiftool-perl` above).

Dry run (no files written, no ExifTool):

```bash
python restore_takeout_metadata.py \
  --source ~/takeout_unpacked \
  --destination ~/photos_with_exif \
  --dry-run
```

Real run:

```bash
python restore_takeout_metadata.py \
  --source ~/takeout_unpacked \
  --destination ~/photos_with_exif
```

Useful options:

- **`--verbose`** — Print each file action (disables the one-line progress meter).
- **`--no-progress`** — Quiet progress line.
- **`--tz America/New_York`** — Time zone for ETA display on the status line.

On errors during copy or ExifTool, check **`errors.txt`** and **`errors.log`** under the destination root.

---

**Summary:** Open Chrome on port **9222**, log in, open the Takeout downloads page, run **`download_takeout.py`**, unzip into a folder, then run **`restore_takeout_metadata.py`** with **`--source`** and **`--destination`** to embed Takeout JSON into your media files.

## Disclaimer

This project is **experimental software** built in my spare time and shared as **open source** under the **GNU General Public License, version 3** (see the [`LICENSE`](LICENSE) file). It is provided **“as is”**, without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose, and noninfringement.

To the fullest extent permitted by applicable law, **the authors and contributors disclaim all liability** for any claim, damages, or other liability arising from or related to use of this software. **You use it entirely at your own risk** and assume **all responsibility** for your data, accounts, systems, and compliance with Google’s terms of service and applicable law.

There is **no guarantee** of correctness, completeness, or suitability for any purpose. If you rely on it, you do so solely on your own judgment.
