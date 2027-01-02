# Simple Firearm Logbook
A private, offline logbook for your personal firearm collection: records, photos, documents, dispositions, imports, and exports.
Built by [JDE-Projects](https://jde-projects.com), home of the Simple X Tools suite.

If you enjoyed this project and would like to buy me a coffee, check out my [Ko-fi](https://ko-fi.com/jdeprojects).

## Preview
<p align="center">
  <img src="screenshots/simple_firearm_logbook-light-dark.png" width="900" alt="Simple Firearm Logbook in dark and light themes">
  <br><em>Dark and light themes</em>
</p>

## Highlights
- Sequential 5-digit log numbers, assigned automatically to each firearm.
- Photo attachments for each firearm: drag image files onto the add-photo window or browse for them, with a starred primary photo used in lists and exports.
- An enlarged photo view with Previous and Next (or the arrow keys), an actual-size view, and a button to save a copy of any photo to your computer.
- Previous and Next buttons on each firearm's page to move through your collection.
- A count of the firearms you own, shown at the top of every screen.
- Document attachments for each firearm (receipts, permits, paperwork), with a count shown in the list.
- NFA and trust tracking: flag NFA items (form type and stamp date) and firearms held in a trust, each shown as a badge in the list.
- Search the list by make, model, type, status, and more, and filter it by group (General, NFA, Trust; tick several to see any of them) or show disposed firearms.
- Disposition tracking (sold, traded, lost, stolen) that keeps the record instead of deleting it.
- CSV import to bring in an existing collection, with a preview and per-row checks before anything is saved.
- Single-firearm export: an HTML page with embedded photos, ready to share or archive standalone, or a zip that adds the original photos and documents.
- Full-collection zip export: an HTML report, a CSV of every field, and the original photos.
- Backup and restore: automatic copies at launch and close, plus a saved zip you can keep elsewhere and restore later.
- Print-friendly export layout, independent of the app's own theme.
- Fully offline: your collection data never leaves the machine.

## How it works
- Backend: Python with SQLite (standard library). Data is stored in `simple_firearm_logbook.db` next to the exe, with photos copied into a `photos\` folder and documents into an `attachments\` folder alongside it.
- Window: pywebview on the Qt backend, UI in sfl/resources/simple_firearm_logbook-UI.html.

## Download and run
Two ways to get it from the [Releases](../../releases) page, pick one:
- **Installer (recommended):** download `SimpleFirearmLogbook-vX.Y.Z-setup.exe` and
  run it. Installs the app, adds a Start menu shortcut, and can be removed later
  from Add or Remove Programs. Installs just for you, no admin needed.
- **Portable .zip:** download `SimpleFirearmLogbook-vX.Y.Z.zip`, extract it, and run
  `Simple Firearm Logbook.exe` from inside the extracted folder. No install, good for
  a locked-down PC or a USB stick. Keep the folder together.

Or install the same installer from the command line with WinGet:

```
winget install --exact --id JDE-Projects.SimpleFirearmLogbook
```

Windows only, no Python or setup required. Unsigned, so SmartScreen may warn the
first time: More info > Run anyway.

## Updating

Simple Firearm Logbook doesn't update itself. **Help > Check for updates** tells you when a newer release is out; when the startup check finds one, an **Update available** label appears beside the menus. Get the new version from the [Releases](../../releases) page the same way you first installed it.

- **Installer:** download the new `SimpleFirearmLogbook-vX.Y.Z-setup.exe` and run it. It installs over your current copy and keeps your logbook database, photos, documents, and automatic backups.
- **Portable .zip:** download and extract the new `SimpleFirearmLogbook-vX.Y.Z.zip`. To keep your logbook database, photos, and documents, copy `simple_firearm_logbook.db`, the `photos\` folder, the `attachments\` folder, and the `.pref` file from the old folder into the new one. Also copy the `backups\` folder to keep your automatic backups available to **Restore**. If you leave it behind, the app starts a new set and the old backups stay in the old folder.
- **WinGet:** run `winget upgrade --exact --id JDE-Projects.SimpleFirearmLogbook`. It runs the installer over your current copy, same as above. The WinGet listing can trail a new release by a few days while Microsoft reviews it.
  If you installed with the older ID, `JDEProjects.SimpleFirearmLogbook` (no hyphen), or WinGet says it can't find an installed package, run `winget install --exact --id JDE-Projects.SimpleFirearmLogbook` once. It installs over your current copy and keeps your logbook, and later updates work with the command above. If you installed the app for all users (possible up to v1.8.3), run the new setup file from the Releases page instead. It offers to copy your logbook across, which WinGet does not.

Everything the app stores lives next to the exe: the database, the `.pref` file, and the photos, attachments, and backups folders. There's nothing else to carry over.

## Verify this download (optional)
This release was built on GitHub from this public source, not on a personal
machine, and is signed with a build-provenance attestation. To confirm your
download is genuine, install the [GitHub CLI](https://cli.github.com) and run:
```
gh attestation verify SimpleFirearmLogbook-vX.Y.Z.zip --repo JDE-Projects/Simple-Firearm-Logbook --signer-repo JDE-Projects/Build-Tools
```
A `Verification succeeded!` line means the file was built by the published
pipeline from this repo. You can also check the file against the published
`.sha256`.

## Build from source (optional)
- Python 3 on PATH.
- `pip install -r requirements.txt` (pinned versions; includes PySide6 and pywebview)
  Keep `simple_firearm_logbook.py`, the `sfl/` folder, and the `.ico` together.
- Run from source: `python simple_firearm_logbook.py`
- Build the .exe: `Build_Simple_Firearm_Logbook.bat` -> `dist\Simple Firearm Logbook\`

## Using it
1. Add a firearm with its make, model, type, and whatever other details you know, including NFA or trust status.
2. Add photos to it and star one as the primary photo, and attach documents like receipts or permits.
3. Already have a collection in a spreadsheet? Import it from a CSV, review the preview, then save.
4. Search or filter the list to find a firearm fast.
5. When a firearm leaves your collection, record a disposition (sold, traded, lost, or stolen) instead of deleting it.
6. Export a single firearm to HTML or a zip, or export the full collection to a zip with a report, CSV, and photos, for your own records. **File > Export all…** is greyed out until the logbook has at least one firearm.

## Backup and restore
Use **File > Backup & Restore** to keep and recover a complete copy of your logbook.

- The app automatically saves a copy when it opens and when it closes, whenever something has changed since the last one. The copies hold your logbook, photos, and documents, live in the `backups` folder next to the app, and go back about a month. Your first automatic backup runs after the window opens, behind a cover that shows how many photos and documents have been copied. Each time it opens, unless it has just saved a new backup (which is checked as it is saved), the app checks the newest automatic backup in the background, looking over part of the stored photos and documents each time so the whole set is covered across several launches. Stored photos and documents that a cloud sync tool such as OneDrive keeps online-only are skipped by that check rather than downloaded. If it finds damage, it makes a fresh replacement. If that fails, a warning bar appears on the main screen until you dismiss it, and returns weekly while the problem lasts, and the problem stays listed on the **Backup** tab until a later check finds a good backup. The **Backup** tab shows the last automatic backup, how many are kept and their space used, any backup problem, and a button to delete all automatic backups. If the app's folder or its `backups` folder is inside a OneDrive, Dropbox, or Google Drive folder in its usual location, the **Backup** tab also says so, since sync tools can damage backups. This check runs on your computer only. Deleting them does not change your current logbook, but it permanently removes those recovery copies.
- On the **Backup** tab, **Save a backup…** saves one zip file holding your whole logbook, including your database, photos, and documents. Put it somewhere off the machine, such as a USB stick or another drive, so a lost or dead PC does not take your records with it. If a photo or document the logbook expects is missing from disk, the saved backup records that rather than failing quietly.
- The **Restore** tab lets you choose an automatic backup or a zip you saved yourself, then shows its details before you confirm. The app first saves your current logbook as a **Pre-restore** backup. If that cannot be made, the restore stops and nothing changes. After restoring, choose that Pre-restore backup from **File > Backup & Restore** to undo the restore. Your current logbook is moved aside until the restore succeeds, so an interrupted restore finishes or is undone the next time the app opens. The database has to be complete and readable for a restore to go ahead; missing photos or documents are a warning, not a stop.

Restore replaces your whole logbook with the backup's contents, so use it to move your collection to another machine or to recover, not to merge two logbooks.

## Security and privacy
- Everything is stored locally next to the exe: the database, the `.pref` file, and the photos, attachments, and backups folders.
- **Network use.** Other than the job you ask of it, the app's only network call is a check to GitHub for a newer release, which sends only a version request. It runs at startup while **Settings > Check for updates at startup** is on (the default; turn it off and the app makes no network call on its own), and whenever you choose **Help > Check for updates**. It collects and sends no personal data, usage data, or analytics.
- **Privacy policy.** The full privacy policy for this app and the other JDE-Projects tools is at https://jde-projects.com/privacy.

## A note on how this was built
This project was built with AI assistance. The design decisions, feature
direction, and real-world testing were directed by me. The code was written
and revised with an AI assistant against that direction. Treat it like any
community tool: review and test it before relying on it.

## License
Released under the PolyForm Noncommercial 1.0.0 license. See LICENSE. If the tool bundles
third-party code, see THIRD-PARTY-LICENSES.txt.

For commercial licensing, see the [JDE-Projects support page](https://jde-projects.com/support/#commercial-licensing).
