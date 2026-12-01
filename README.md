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
- Single-firearm HTML export with embedded photos, ready to share or archive standalone.
- Full-collection zip export: an HTML report, a CSV of every field, and the original photos.
- Backup and restore: save a single zip holding your whole logbook (database, photos, and documents), then restore it later with a preview and a safe swap that keeps your current data until the restore succeeds.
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
winget install --exact --id JDEProjects.SimpleFirearmLogbook
```

Windows only, no Python or setup required. Unsigned, so SmartScreen may warn the
first time: More info > Run anyway.

## Updating

Simple Firearm Logbook doesn't update itself. **Help > Check for updates** tells you when a newer release is out; when the startup check finds one, an **Update available** label appears beside the menus. Get the new version from the [Releases](../../releases) page the same way you first installed it.

- **Installer:** download the new `SimpleFirearmLogbook-vX.Y.Z-setup.exe` and run it. It installs over your current copy and keeps your logbook database, photos, and documents.
- **Portable .zip:** download and extract the new `SimpleFirearmLogbook-vX.Y.Z.zip`. To keep your logbook database, photos, and documents, copy `simple_firearm_logbook.db`, the `photos\` folder, the `attachments\` folder, and the `.pref` file from the old folder into the new one.
- **WinGet:** run `winget upgrade --exact --id JDEProjects.SimpleFirearmLogbook`. It runs the installer over your current copy, same as above. The WinGet listing can trail a new release by a few days while Microsoft reviews it.

Everything the app stores lives in the database, the photos folder, and the attachments folder next to the exe, so there's nothing else to carry over.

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
6. Export a single firearm to HTML, or export the full collection to a zip with a report, CSV, and photos, for your own records.

## Backup and restore
The File menu has **Back up logbook…** and **Restore from backup…** items for keeping a complete, restorable copy of your logbook.

- **Back up logbook…** saves one `.zip` file (default name like `SFL_Backup_09012026_1430.zip`) holding a safe copy of your database, every photo, and every document, plus a small inventory list. Put it somewhere off the machine (a USB stick or another drive) so a lost or dead PC doesn't take your records with it. If a photo or document the logbook expects is missing from disk, the backup records that rather than failing quietly.
- **Restore from backup…** reads a backup `.zip` back in. You first see a preview of what it contains (how many firearms, photos, and documents, plus any warnings) before anything changes. When you confirm, the app first saves a backup of your current logbook on its own, with no question asked, into the `backups` folder next to the app. If that backup can't be made, the restore stops and nothing changes. Your current logbook is then moved aside, not deleted, and only removed once the restore succeeds, so a problem partway through leaves your existing data intact. If the app is closed or crashes partway through a restore, the next time it opens it either finishes the restore or undoes it, so you get either your old logbook or the backup's, never a mix of the two. The database has to be complete and readable for a restore to go ahead; a few missing photos or documents are only a warning, not a stop.

Restore replaces your whole logbook with the backup's contents, so use it to move your collection to another machine or to recover, not to merge two logbooks.

## Security and privacy
- Everything is stored locally next to the exe: the database, the photos folder, and the attachments folder.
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
