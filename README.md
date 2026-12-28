# NinjaFuturesLogger

A self-hosted web application for reviewing and analyzing your NinjaTrader 8 futures trades. It runs on your own machine, imports trade executions automatically as you trade, and gives you a searchable journal with charts and statistics.

**Already have it? See [Updating](#updating).**

---

## How It Works

Understanding the moving parts before you start makes every step obvious:

1. **NinjaTrader writes CSV files.** An indicator you install in NinjaTrader (`ExecutionExporter`) writes a CSV file every time you execute a trade. It writes to a folder on your hard drive that you choose.
2. **The app watches that folder.** A Docker container running on your machine monitors the same folder. The moment a new CSV appears, it imports the trades automatically.
3. **You open a browser.** The app is available at `http://localhost:8000`. No internet connection required after setup.

The critical connection is that **the folder NinjaTrader writes to and the folder the app watches must be the same folder.** Setting this up correctly is the most important part of the install.

---

## Two Ways to Install

- **Windows app (easiest):** download **NinjaFuturesLogger-Setup** from the [latest release](https://github.com/qsor27/NinjaFuturesLogger/releases/latest) and run it. It has its own window and doesn't need Docker. Then do Steps 4 to 6 below; the setup screen shows you the inbox folder to use.
- **Docker:** follow all the steps below.

---

## What You Need

- A Windows PC running NinjaTrader 8
- [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/) (free), for the Docker install only
- About 10 minutes

---

## Step 1 — Install Docker Desktop

Docker Desktop is the software that runs the app in an isolated container on your machine. Think of it as a lightweight, self-contained environment — it keeps the app and all its dependencies from interfering with anything else on your PC.

1. Download Docker Desktop from [docker.com/products/docker-desktop](https://www.docker.com/products/docker-desktop/).
2. Run the installer. Accept all defaults.
3. Restart your PC if prompted.
4. After restarting, Docker Desktop will start automatically (look for the whale icon in your system tray).
5. Verify it's working: open a Command Prompt and run:
   ```
   docker --version
   ```
   You should see something like `Docker version 28.x.x`. If you get an error, make sure Docker Desktop is running.

> **Note:** Docker Desktop must be running whenever you want to use NinjaFuturesLogger. It starts with Windows by default after installation.

---

## Step 2 — Create Your Data Folder

This folder is where all your trade data lives — the database, the imported CSVs, and the logs. You will point both the app and the NinjaTrader indicator at this location.

### Pick a location

Choose a folder on a **local drive** (your C: drive or another internal/external hard drive). The location is entirely up to you.

**Avoid any folder that syncs to the cloud.** This means do not use:
- OneDrive (`C:\Users\YourName\OneDrive\...`)
- Dropbox
- Google Drive (with local sync)
- Box Drive
- iCloud Drive
- SharePoint synced folders

**Why this matters:** Sync software continuously monitors files and locks them while uploading. This can corrupt your trade database, cause the app to miss incoming CSVs, or prevent the app from starting. This is not a fixable edge case — it will cause silent data problems. Use a plain local folder.

**Recommended location:** Create a folder directly on your C: drive, for example:
```
C:\FuturesTradingLog
```

### Create the folder structure

Inside your chosen folder, create one subfolder called `inbox` and one called `config`. You can do this in File Explorer or by running these commands in a Command Prompt (adjusting the path if you chose a different location):

```
mkdir C:\FuturesTradingLog\inbox
mkdir C:\FuturesTradingLog\config
```

Your folder should look like this:
```
C:\FuturesTradingLog\
├── config\
└── inbox\        ← NinjaTrader will write CSV files here
```

The app will create all other subfolders (archive, logs, database) automatically on first run.

### Create the configuration file

The app requires a configuration file at `config\app.json` inside your data folder. Create a new file called `app.json` inside the `config` folder and paste in the following content exactly as shown:

```json
{
  "data_dir": "data",
  "db_path": "data/trading_log.db",
  "inbox_dir": "data/inbox",
  "archive_dir": "data/archive",
  "log_dir": "data/logs",
  "session": {
    "exchange_timezone": "America/Chicago",
    "trade_date_rollover": "16:00",
    "archive_job_time": "18:00"
  },
  "thread_pool": {
    "max_workers": 4
  },
  "scheduler": {
    "heartbeat_seconds": 60
  }
}
```

To create this file: open Notepad, paste the content above, then go to **File → Save As**, navigate to your `config` folder, set "Save as type" to **All Files**, and save the file as `app.json` (not `app.json.txt`).

Your folder should now look like this:
```
C:\FuturesTradingLog\
├── config\
│   └── app.json
└── inbox\
```

---

## Step 3 — Start the App

### Download the compose file

Download [`docker-compose.yml`](docker-compose.yml) from this repository. You only need this one file — you do not need to clone or download the entire project.

To download it directly: click the file name above, then click the **Raw** button on GitHub, then right-click the page and choose **Save As**. Save it anywhere convenient, such as your Desktop or your data folder.

### Edit the volume path

Open `docker-compose.yml` in Notepad. Find this line:

```
- C:/FuturesTradingLog:/app/data
```

Replace `C:/FuturesTradingLog` with the path to your data folder. **Use forward slashes (`/`), not backslashes (`\`), even on Windows.**

Examples:
- `C:/FuturesTradingLog:/app/data` — if your folder is `C:\FuturesTradingLog`
- `D:/Trading/Data:/app/data` — if your folder is `D:\Trading\Data`

Save the file.

### Pull and start the container

Open a Command Prompt in the folder where you saved `docker-compose.yml`. The easiest way: hold Shift and right-click the folder in File Explorer, then choose **Open PowerShell window here** (or **Open command window here**).

Run:
```
docker compose pull
docker compose up -d
```

The first command downloads the app image (a few hundred MB — one time only). The second starts it in the background. After a few seconds, verify it's running:

```
docker compose ps
```

You should see one container named `ninjafutureslogger` with status `Up (healthy)`.

Open your browser and go to:
```
http://localhost:8000
```

You should see the NinjaFuturesLogger interface. It will be empty until you start trading with the indicator installed.

---

## Step 4 — Install the NinjaTrader Indicator

The `ExecutionExporter` indicator runs inside NinjaTrader and writes a CSV file every time you execute a trade. It is a NinjaScript indicator. NinjaTrader does not have a "import a single `.cs` file" button — you place the source file into NinjaTrader's `Custom` folder and then compile it from inside the NinjaScript Editor. The steps below are the ones that actually work.

### 4a. Download the two files

Download [`ExecutionExporter.cs`](ninjascript/ExecutionExporter.cs) and [`TradeValidationShared.cs`](ninjascript/TradeValidationShared.cs) from this repository. The first needs the second to compile. On GitHub, open each file and click the **Download raw file** button (or right-click **Raw** → **Save link as...**). Save them somewhere temporary like your Downloads folder.

### 4b. Find your NinjaTrader `Custom\Indicators` folder

Open File Explorer, click once in the address bar, paste the line below, and press Enter:

```
%USERPROFILE%\Documents\NinjaTrader 8\bin\Custom\Indicators
```

Windows will expand `%USERPROFILE%` to your user profile. This resolves correctly whether or not your `Documents` folder is redirected into OneDrive — Windows uses the same path for either case.

If the `Indicators` subfolder does not exist, NinjaTrader 8 is not fully installed yet — open it once first so it creates the folder structure, then come back.

### 4c. Copy the files

Move (or copy) `ExecutionExporter.cs` from your Downloads folder into `...\NinjaTrader 8\bin\Custom\Indicators\`. The file must sit **directly** in `Indicators\` — do not place it inside a sub-folder.

Copy `TradeValidationShared.cs` into the **AddOns** folder, which is next to `Indicators`: `...\NinjaTrader 8\bin\Custom\AddOns\`.

### 4d. Compile inside NinjaTrader

1. Open NinjaTrader 8.
2. In the **Control Center** window's top menu, go to **New → NinjaScript Editor**.
3. In the NinjaScript Editor's left-hand tree, double-click the **Indicators** folder to expand it, then double-click any indicator in the list (for example `ExecutionExporter`, which will be there now that you copied it in). The indicator's source opens in the editor — this is only to give the editor focus so the compile button is active.
4. Press **F5**. (Alternative: right-click inside the code window and choose **Compile**.)
5. Watch the **Errors** tab at the bottom of the editor. It should say `0 errors` and the status bar should read something like `Compile succeeded`.
6. Close the NinjaScript Editor.

If the compile fails with errors that do not mention `ExecutionExporter`, you have a pre-existing broken indicator from elsewhere in `bin\Custom\` — NinjaTrader compiles the entire `Custom` tree into one DLL, so any broken file blocks the whole compile. Fix or remove the offending file and try again.

---

## Step 5 — Connect NinjaTrader to the App

This step is the most important. The indicator needs to know exactly where to write its CSV files, and that location must match the `inbox` folder inside your data folder.

### Add the indicator to a chart

1. Open any chart in NinjaTrader (any instrument, any timeframe).
2. Right-click anywhere on the chart and choose **Indicators...**
3. In the Indicators window, find **ExecutionExporter** in the list on the left. Double-click it to add it, or select it and click **Add**.
4. The indicator's settings panel appears on the right side.

### Set the Export Path

In the indicator settings, find the **Export Path** field. Set it to the full path of your `inbox` folder — the one you created in Step 2.

For example, if your data folder is `C:\FuturesTradingLog`:
```
C:\FuturesTradingLog\inbox
```

If you used a different location, use that path instead. This must be the `inbox` subfolder, not the data folder itself.

Leave all other settings at their defaults.

5. Click **OK**.

### Why this path is the critical link

```
NinjaTrader → writes CSV → C:\FuturesTradingLog\inbox\
                                          ↕  (same folder)
Docker container → reads CSV → /app/data/inbox/
                                          ↕
                          App imports trades automatically
```

NinjaTrader writes files into `inbox`. The Docker container mounts your data folder and sees those same files as `/app/data/inbox`. If the paths don't align — for example, if the indicator writes to a different folder — no trades will ever appear in the app. Double-check this path carefully.

---

## Step 6 — Verify Everything Is Working

1. With the indicator on a chart, execute a trade in NinjaTrader (a real trade, a sim trade, or a replay will all work).
2. Open your `inbox` folder in File Explorer. You should see a CSV file named something like `NinjaTrader_Executions_20260415.csv` appear within a few seconds of the trade.
3. Open `http://localhost:8000` in your browser. Your trade should appear in the positions list within a few seconds.

If the CSV file appears in `inbox` but the trade does not appear in the app, the volume path in `docker-compose.yml` is likely pointing at the wrong folder. Re-check Step 3.

If no CSV file appears in `inbox` after trading, the indicator's Export Path is pointing at the wrong folder. Re-check Step 5.

---

## Updating

Updating keeps your trades, notes and settings. They live in your **data folder**, which is separate from the app.

**You need to do two things:**

1. Update the **app**. Use the one section below that matches how you installed it.
2. Update the **NinjaTrader files**, but only if the [release page](https://github.com/qsor27/NinjaFuturesLogger/releases/latest) says they changed.

### Which install do I have?

| What you see on your PC | You have | Go to |
|---|---|---|
| You open **NinjaFuturesLogger** from the Start menu or a desktop icon, and it has its own window | The Windows app | [Update the Windows app](#update-the-windows-app) |
| You open `http://localhost:8000` in a browser, and Docker Desktop (the whale icon) is running | Docker | [Update the Docker version](#update-the-docker-version) |
| You downloaded the whole project with `git clone` and build it yourself | Source code | [Update a source code install](#update-a-source-code-install) |

### Before any update

1. Pick a time when you are **not trading**.
2. Read the [release page](https://github.com/qsor27/NinjaFuturesLogger/releases/latest). It says what changed and whether the NinjaTrader files changed.
3. **Never uninstall first.** You don't need to, and the uninstaller offers to delete your trades.

---

### Update the Windows app

About 5 minutes.

**Step 1: Close the app.** Click the **X** on the NinjaFuturesLogger window.

**Step 2: Make a safety copy of your trades.**

1. Open File Explorer.
2. Click the address bar at the top, paste this and press Enter:
   ```
   %LOCALAPPDATA%\NinjaFuturesLogger
   ```
3. Right-click the **data** folder and choose **Copy**.
4. Right-click your Desktop and choose **Paste**.

If you chose a different data folder when you installed, copy that folder instead.

**Step 3: Download the new version.**

1. Open the [latest release](https://github.com/qsor27/NinjaFuturesLogger/releases/latest).
2. Under **Assets**, click the file that starts with **NinjaFuturesLogger-Setup** and ends with **.exe**.

**Step 4: Run it.**

1. Open your Downloads folder and double-click the file.
2. If Windows shows a blue **"Windows protected your PC"** box, click **More info**, then **Run anyway**. It appears because the installer isn't signed. Only do this for a file you downloaded from the release page above.
3. **Select Destination Location:** don't change it. Click **Next**. If it says the folder already exists, click **Yes**.
4. **Select Data Directory: stop and check this one.** It must show the folder your trades are in now. If it doesn't, click **Browse** and choose that folder. Then click **Next**.
5. **Select Network Port:** click **Next**. Your current port is kept, whatever this page shows.
6. Click **Next** on any other page, then **Install**, then **Finish**.

**Step 5: Check that it worked.**

1. Open NinjaFuturesLogger. Your trades should be there.
2. Open Windows **Settings → Apps → Installed apps** and find **NinjaFuturesLogger**. The version should match the release page.

Then go to [Update the NinjaTrader files](#update-the-ninjatrader-files) if the release page says they changed. You can delete the safety copy after a few days.

> **The app opens but your trades are missing?** They are almost certainly safe. The app is looking in the wrong folder. Close it, run the installer again, and choose your real data folder in step 4.

---

### Update the Docker version

About 5 minutes. Docker Desktop must be running (look for the whale icon near the clock).

**Step 1: Open PowerShell.** Press the **Windows key**, type `powershell`, press Enter.

**Step 2: Find your two folders.** Paste each line and press Enter:

```
docker inspect ninjafutureslogger | findstr working_dir
docker inspect ninjafutureslogger | findstr Source
```

- The first shows the folder that holds your `docker-compose.yml` file.
- The second shows your data folder.

The paths may show doubled backslashes (`C:\\Trading`). Read them as single ones (`C:\Trading`).

**Step 3: Go to the first folder.** Type `cd`, a space, then the folder in quotes. For example:

```
cd "C:\FuturesTradingLog"
```

**Step 4: Stop the app.**

```
docker compose down
```

**Step 5: Make a safety copy of your trades.** In File Explorer, right-click your data folder, choose **Copy**, then paste it on your Desktop.

**Step 6: Download the new version and start it.** Run these one at a time:

```
docker compose pull
docker compose up -d
```

**Step 7: Check that it worked.**

```
docker exec ninjafutureslogger printenv FTL_IMAGE_TAG
```

This prints the version you are running. It should match the release page. Then open `http://localhost:8000` and press **Ctrl + F5** once. Your trades should be there.

Then go to [Update the NinjaTrader files](#update-the-ninjatrader-files) if the release page says they changed.

> **"no configuration file provided"** means PowerShell is in the wrong folder. Repeat step 3.
>
> **"Cannot connect to the Docker daemon"** or **"error during connect"** means Docker Desktop isn't running. Start it from the Start menu, wait a minute, and try again.
>
> **The version didn't change?** Pulling the image inside Docker Desktop doesn't update the running app. Use the commands above.

---

### Update a source code install

Only for people who used `git clone`. Open PowerShell in the project folder.

1. Stop the app the same way you normally do.
2. Copy your data folder somewhere safe. With `docker-compose.dev.yml` it is the `data` folder inside the project.
3. Get the new code:
   ```
   git pull
   ```
4. Start it again with the line that matches how you run it:
   ```
   docker compose up -d --build
   docker compose -f docker-compose.dev.yml up -d --build
   ```
   If you run it with Python instead of Docker, run `pip install -r requirements.txt`, then start it as you normally do.

> **"Your local changes would be overwritten"** and the file is `data/config/app.json`? Those are your own settings. Copy that file to your Desktop, run `git checkout -- data/config/app.json`, run `git pull` again, then copy your file back over the new one.

---

### Update the NinjaTrader files

**Skip this if the release page says the NinjaTrader files didn't change.** Updating the app does not update these.

**Step 1: Download the files.**

1. Open the [latest release](https://github.com/qsor27/NinjaFuturesLogger/releases/latest).
2. Under **Assets**, click **Source code (zip)**.
3. In your Downloads folder, right-click the zip and choose **Properties**. If there is an **Unblock** box at the bottom, tick it and click **OK**.
4. Right-click the zip again and choose **Extract All**, then **Extract**.
5. Open the extracted folder, then open the **ninjascript** folder inside it.

**Step 2: Open your NinjaTrader folder.** Open a second File Explorer window, paste this in the address bar and press Enter:

```
%USERPROFILE%\Documents\NinjaTrader 8\bin\Custom
```

If Windows can't find it, your Documents folder is probably in OneDrive. Try `%OneDrive%\Documents\NinjaTrader 8\bin\Custom`.

**Step 3: Copy the files you use.** Choose **Replace the files in the destination** when Windows asks. Only copy add-ons you already have.

| You use | Copy these files | Into this folder |
|---|---|---|
| Trade import (everyone) | `ExecutionExporter.cs` | `Indicators` |
| | `TradeValidationShared.cs` | `AddOns` |
| Trade Feedback | `TradeFeedbackIndicator.cs` | `Indicators` |
| | `TradeFeedbackAddOn.cs` | `AddOns` |
| Setup Gate | See below | |

- `ExecutionExporter.cs` **needs** `TradeValidationShared.cs`. Without it, NinjaTrader shows errors.
- Keep only **one** copy of each file. Two copies in different folders also cause errors.
- Don't copy any file whose name ends in `Tests.cs`.

**Setup Gate:** it has its own installer, which also updates `ExecutionExporter.cs`. In the extracted folder that contains **ninjascript**, click the address bar, type `powershell` and press Enter. Paste this and press Enter:

```
powershell -ExecutionPolicy Bypass -File ninjascript\install-gate.ps1
```

Your Setup Gate settings are kept.

**Step 4: Compile.**

1. Open NinjaTrader.
2. In the Control Center, click **New → NinjaScript Editor**.
3. Double-click **ExecutionExporter** under **Indicators**, then press **F5**.
4. Wait for it to finish. There should be no errors at the bottom.
5. Close NinjaTrader completely and open it again.

**Step 5: Check that it worked.** Make a simulated trade. It should appear in NinjaFuturesLogger within a few seconds.

> **Errors that mention "TradeValidationShared" or "PositionValidationTracker"?** `TradeValidationShared.cs` is missing. Copy it into `AddOns` and press F5 again.
>
> **Errors that say "already contains a definition"?** There are two copies of a file. Delete the older one and press F5 again.

**TradingView script:** if you use Rejection Levels, open it in TradingView's Pine Editor, select everything, paste in the new contents of `tradingview\rejection-levels.pine`, and click **Save**.

---

### If an update goes wrong

Your safety copy has everything. To go back:

1. Close the app, or run `docker compose down`.
2. Rename your current data folder, for example to `data-broken`. Don't delete it.
3. Copy your safety copy back to the original place, with the original name.
4. Install the older version:
   - **Windows app:** download the older setup file from [all releases](https://github.com/qsor27/NinjaFuturesLogger/releases) and run it.
   - **Docker:** in `docker-compose.yml`, change `:latest` at the end of the `image:` line to the older version without the "v", such as `:0.8.0`. Then run `docker compose pull` and `docker compose up -d`. Change it back to `:latest` when you want updates again.

Still stuck? If the app opens, go to **System** in the menu and click **Download Support Bundle**. Send that file to whoever is helping you.

---

## Troubleshooting

**The app won't start / container exits immediately**

Check the logs:
```
docker compose logs
```
The most common cause is a missing or malformed `app.json`. Make sure the file exists at `<your data folder>\config\app.json` and that the content is valid JSON (no trailing commas, correct quotes).

**No trades appear after trading**

Work through the chain:
1. Check `inbox` — is there a CSV file? If yes, the indicator is working. If no, the indicator's Export Path is wrong (Step 5).
2. If there is a CSV in `inbox` but no trades in the app, the volume path in `docker-compose.yml` is wrong (Step 3). The path on the left side of the `:` must exactly match your data folder.

**Port 8000 is already in use**

Something else on your machine is using port 8000. In `docker-compose.yml`, change `"8000:8000"` to `"8080:8000"` (or any other open port), then run `docker compose up -d` again. Access the app at `http://localhost:8080`.

**Docker Desktop is not running**

The container only runs while Docker Desktop is running. If you restart your PC, Docker Desktop starts automatically and the container restarts as well (it has `restart: unless-stopped`). If you manually stop Docker Desktop, restart it from the system tray or Start menu.

**I moved my data folder**

Update the volume path in `docker-compose.yml` to the new location, then run:
```
docker compose down
docker compose up -d
```
