// ui_drive menu-bar scenario for Simple Firearm Logbook. The fixture plants
// one firearm and fills in the Windows Save dialog for the backup. Checks the
// header menu bar: its roles, Tab and arrow keys, Esc returning focus, mouse
// open and close, the blocking rules (no menu over a dialog, the photo view,
// or a busy operation), and that each File item opens what it should.
//
// Space and Alt+F are sent as page key events, since the driver's press()
// has neither key. Real Alt keys passing through Qt are covered by the
// menu-alt-keys scenario. Exit is not clicked (it would end the run); it is covered by pytest
// and the bridge check below.

export default async function menuBar(helpers) {
  const { click, press, evaluate, waitFor, check, screenshot, fixture } = helpers;
  const fileOpen = () => evaluate("document.getElementById('menu-dropdown-file').classList.contains('open')");
  const focusedId = () => evaluate("document.activeElement ? (document.activeElement.id || document.activeElement.dataset.menuItem || document.activeElement.tagName) : ''");
  const sendKey = (key, alt) => evaluate(`(() => { document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: ${JSON.stringify(key)}, altKey: ${!!alt}, bubbles: true, cancelable: true})); return true; })()`);
  const isOpen = id => `document.getElementById('${id}').classList.contains('open')`;

  check("the fixture planted a firearm", fixture && fixture.firearm_ok === true, JSON.stringify(fixture));
  await waitFor("typeof api === 'function' && api() && typeof api().get_config === 'function'", 10000);
  await waitFor("document.getElementById('menu-file') !== null", 10000);

  // a) roles and structure.
  const shape = await evaluate(`(() => {
    const bar = document.getElementById('menuBar');
    const button = document.getElementById('menu-file');
    const menu = document.getElementById('menu-dropdown-file');
    const settings = document.getElementById('menu-dropdown-settings');
    return {
      bar: bar.getAttribute('role'),
      button: [button.getAttribute('role'), button.getAttribute('aria-haspopup'), button.getAttribute('aria-expanded'), button.tabIndex],
      menu: [menu.getAttribute('role'), menu.getAttribute('aria-labelledby')],
      items: Array.from(menu.children).map(el => el.getAttribute('role') === 'separator' ? '|' : el.dataset.menuItem + ':' + el.getAttribute('role') + ':' + el.textContent),
      settings: Array.from(settings.children).map(el => el.classList.contains('dd-heading') ? 'heading:' + el.textContent + ':' + el.getAttribute('role') + ':' + el.tabIndex : el.getAttribute('role') === 'separator' ? '|' : el.dataset.menuItem + ':' + el.getAttribute('role') + ':' + el.getAttribute('aria-checked')),
    };
  })()`);
  check("the menu bar has the menubar role", shape.bar === "menubar", JSON.stringify(shape));
  check("File is a closed menu button in the Tab order",
    JSON.stringify(shape.button) === JSON.stringify(["menuitem", "menu", "false", 0]), JSON.stringify(shape.button));
  check("the File dropdown is a menu labelled by its button",
    shape.menu[0] === "menu" && shape.menu[1] === "menu-file", JSON.stringify(shape.menu));
  const expected = [
    "backup-restore:menuitem:Backup & Restore",
    "import:menuitem:Import from CSV…", "export:menuitem:Export all…", "|", "exit:menuitem:ExitAlt+F4",
  ];
  check("File lists its items in order", JSON.stringify(shape.items) === JSON.stringify(expected), JSON.stringify(shape.items));
  const settingsExpected = ["heading:Theme:presentation:-1", "theme-dark:menuitemradio:true", "theme-light:menuitemradio:false", "|", "debug:menuitemcheckbox:false", "startup-check:menuitemcheckbox:true"];
  check("Settings lists its heading and items in order", JSON.stringify(shape.settings) === JSON.stringify(settingsExpected), JSON.stringify(shape.settings));
  const gone = await evaluate("['runBackup()', 'openBackupsModal()', 'openImportModal()', 'openExportFullModal()'].filter(fn => document.querySelector(`.toolbar button[onclick='${fn}']`))");
  check("the four old toolbar buttons are gone", gone.length === 0, JSON.stringify(gone));
  const exitBridge = await evaluate("typeof api().exit_app === 'function'");
  check("the Exit bridge is exposed to the page", exitBridge, String(exitBridge));

  // b) Tab reaches the menu bar.
  await evaluate("document.activeElement && document.activeElement.blur(); true");
  let reached = false;
  for (let i = 0; i < 6 && !reached; i++) {
    await press("Tab");
    reached = (await focusedId()) === "menu-file";
  }
  check("Tab reaches the File menu", reached, await focusedId());

  // c) keyboard inside the menu.
  await press("Enter");
  check("Enter opens File", await fileOpen(), "");
  check("opening marks File expanded", await evaluate("document.getElementById('menu-file').getAttribute('aria-expanded') === 'true'"), "");
  check("Enter focuses the first item", (await focusedId()) === "backup-restore", await focusedId());
  await screenshot("menu-file-dark");
  await press("ArrowDown");
  check("Down moves to the next item", (await focusedId()) === "import", await focusedId());
  await press("End");
  check("End moves to the last item", (await focusedId()) === "exit", await focusedId());
  await press("ArrowDown");
  check("Down wraps from the last item to the first", (await focusedId()) === "backup-restore", await focusedId());
  await press("ArrowUp");
  check("Up wraps from the first item to the last", (await focusedId()) === "exit", await focusedId());
  await press("Home");
  check("Home moves to the first item", (await focusedId()) === "backup-restore", await focusedId());
  await press("Escape");
  check("Esc closes File", !(await fileOpen()), "");
  check("Esc returns focus to File", (await focusedId()) === "menu-file", await focusedId());
  check("closing marks File collapsed", await evaluate("document.getElementById('menu-file').getAttribute('aria-expanded') === 'false'"), "");

  await press("ArrowRight");
  check("Right from File moves to Settings", (await focusedId()) === "menu-settings", await focusedId());
  await press("ArrowLeft");
  check("Left from Settings moves back to File", (await focusedId()) === "menu-file", await focusedId());

  await press("ArrowDown");
  check("Down on File opens it", await fileOpen(), "");
  await press("Escape");
  await sendKey(" ");
  check("Space on File opens it", await fileOpen(), "");
  await press("Escape");

  await press("Enter");
  await press("Tab");
  check("Tab from an item closes the menu", !(await fileOpen()), "");
  check("Tab from an item moves focus out of the menu bar", await evaluate("!document.getElementById('menuBar').contains(document.activeElement)"), await focusedId());

  await sendKey("f", true);
  check("Alt+F opens File with its first item focused", (await fileOpen()) && (await focusedId()) === "backup-restore", await focusedId());
  await press("Escape");

  // d) mouse.
  await click("#menu-file");
  check("clicking File opens it", await fileOpen(), "");
  await click("#menu-file");
  check("clicking File again closes it", !(await fileOpen()), "");
  await click("#menu-file");
  await click("#searchInput");
  check("clicking elsewhere closes File", !(await fileOpen()), "");
  await click("#menu-file");
  await press("Escape");
  check("Esc closes a menu opened by mouse", !(await fileOpen()), "");
  check("Esc returns focus to File after a mouse open", (await focusedId()) === "menu-file", await focusedId());

  // e) blocking rules.
  await evaluate("openExportFullModal(); true");
  await waitFor(isOpen("exportFullModalScrim"), 5000);
  await evaluate("document.getElementById('menu-file').focus(); true");
  await press("Enter");
  check("Enter can't open File over a dialog", !(await fileOpen()), "");
  await sendKey("f", true);
  check("Alt+F can't open File over a dialog", !(await fileOpen()), "");
  await evaluate("document.getElementById('menu-settings').focus(); true");
  await press("Enter");
  check("Settings can't open over a dialog", !(await evaluate("document.getElementById('menu-dropdown-settings').classList.contains('open')")), "");
  await evaluate("closeExportFullModal(); true");

  await evaluate("document.getElementById('lightboxScrim').classList.add('open'); true");
  await evaluate("document.getElementById('menu-file').focus(); true");
  await press("Enter");
  check("File can't open over the photo view", !(await fileOpen()), "");
  await evaluate("document.getElementById('lightboxScrim').classList.remove('open'); true");

  await evaluate("window.menuBusyDone = false; withPageBusy(() => new Promise(r => setTimeout(r, 1500))).then(() => { window.menuBusyDone = true; }); true");
  await evaluate("document.getElementById('menu-file').focus(); true");
  await press("Enter");
  check("File can't open while an operation is busy", !(await fileOpen()), "");
  await waitFor("window.menuBusyDone === true", 5000);
  await press("Enter");
  check("File opens again once the operation ends", await fileOpen(), "");
  await press("Escape");

  await click("#menu-file");
  await evaluate("openExportFullModal(); true");
  const closedByDialog = await waitFor("!document.getElementById('menu-dropdown-file').classList.contains('open')", 3000)
    .then(() => true, () => false);
  check("a dialog opening closes an open menu", closedByDialog, "");
  await evaluate("closeExportFullModal(); true");

  // f) each File item opens what it should.
  await click("#menu-file");
  await click('[data-menu-item="export"]');
  check("Export all opens its dialog", await waitFor(isOpen("exportFullModalScrim"), 5000).then(() => true, () => false), "");
  check("the menu closes before the item runs", !(await fileOpen()), "");
  await evaluate("closeExportFullModal(); true");

  await evaluate("document.getElementById('menu-file').focus(); true");
  await press("Enter");
  await press("ArrowDown");
  await press("Enter");
  check("Import from CSV opens its dialog by keyboard", await waitFor(isOpen("importModalScrim"), 5000).then(() => true, () => false), "");
  await evaluate("closeImportModal(); true");

  const firearmId = await evaluate("api().list_firearms().then(r => r.firearms[0].id)");
  await evaluate(`openDetail(${JSON.stringify(firearmId)}).then(() => true)`);
  await waitFor("document.getElementById('detailWrap').style.display === 'flex'", 5000);
  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor(isOpen("backupsModalScrim"), 5000);
  await click("#backupsRestoreBtn");
  const restoreView = await evaluate("({list: document.getElementById('listWrap').style.display, detail: document.getElementById('detailWrap').style.display, msg: document.getElementById('restoreModalMsg').textContent})");
  check("Restore from a firearm's page goes to the list first",
    restoreView.list === "flex" && restoreView.detail === "none", JSON.stringify(restoreView));
  check("the restore dialog explains automatic protection before a restore",
    restoreView.msg.includes("backed up first"), restoreView.msg);
  await evaluate("closeBackupsModal(); true");

  await click("#menu-help");
  const helpItems = await evaluate("Array.from(document.getElementById('menu-dropdown-help').children).map(el => el.getAttribute('role') === 'separator' ? '|' : el.dataset.menuItem + ':' + el.textContent)");
  check("Help calls the update command Check for updates", helpItems.includes("check-updates:Check for updates"), JSON.stringify(helpItems));
  await press("Escape");

  await click("#menu-settings");
  await click('[data-menu-item="theme-light"]');
  await waitFor("document.body.classList.contains('light') && document.body.classList.contains('theme-light')", 5000);
  // The page switches theme at once and saves in the background, so wait for the save.
  let savedLight = null;
  for (let i = 0; i < 25; i += 1) {
    savedLight = await evaluate("api().get_config()");
    if (savedLight && savedLight.theme === "light") break;
    await new Promise((r) => setTimeout(r, 200));
  }
  check("choosing Light saves the theme", savedLight.theme === "light", JSON.stringify(savedLight));
  await click("#menu-settings");
  await screenshot("menu-settings-light");
  await press("Escape");
  await click("#menu-file");
  await screenshot("menu-file-light");
  await press("Escape");
  await click("#menu-settings");
  await click('[data-menu-item="theme-dark"]');
  await waitFor("!document.body.classList.contains('light') && document.body.classList.contains('theme-dark')", 5000);
  let savedDark = null;
  for (let i = 0; i < 25; i += 1) {
    savedDark = await evaluate("api().get_config()");
    if (savedDark && savedDark.theme === "dark") break;
    await new Promise((r) => setTimeout(r, 200));
  }
  check("choosing Dark saves the theme", savedDark.theme === "dark", JSON.stringify(savedDark));
  check("the old theme button is gone", await evaluate("document.getElementById('theme' + '-btn') === null"), "");

  await evaluate("showDebugWarning('ui check', true); true");
  await click("#menu-settings");
  check("a closed-menu debug warning is reflected when Settings opens", await evaluate("document.querySelector('[data-menu-item=\"debug\"]').getAttribute('aria-checked') === 'true'"), "");
  await press("Escape");
  await evaluate("showDebugWarning('ui check', false); true");
  await click("#menu-settings");
  check("a later debug warning clears the Settings mark", await evaluate("document.querySelector('[data-menu-item=\"debug\"]').getAttribute('aria-checked') === 'false'"), "");
  await press("Escape");

  await click("#menu-settings");
  await click('[data-menu-item="startup-check"]');
  await waitFor("api().get_config().then(cfg => cfg.startup_update_check === false)", 5000);
  await click("#menu-settings");
  const startupOff = await evaluate("({checked: document.querySelector('[data-menu-item=\"startup-check\"]').getAttribute('aria-checked')})");
  const startupOffCfg = await evaluate("api().get_config()");
  check("startup check saves off", startupOff.checked === "false" && startupOffCfg.startup_update_check === false, JSON.stringify({startupOff, startupOffCfg}));
  await click('[data-menu-item="startup-check"]');
  await waitFor("api().get_config().then(cfg => cfg.startup_update_check === true)", 5000);
  await click("#menu-settings");
  const startupOnCfg = await evaluate("api().get_config()");
  check("startup check saves on", await evaluate("document.querySelector('[data-menu-item=\"startup-check\"]').getAttribute('aria-checked') === 'true'") && startupOnCfg.startup_update_check === true, JSON.stringify(startupOnCfg));
  await press("Escape");
  check("the enabled startup check ran", await evaluate("STATE.startupCheck === 'ran'"), await evaluate("STATE.startupCheck"));

  // The menu is rebuilt each time it opens, so open it once the list has loaded.
  await waitFor("FIREARMS.length > 0", 10000);
  await click("#menu-file");
  const dataItems = await evaluate(`(() => {
    const item = id => document.querySelector('[data-menu-item="' + id + '"]');
    return {
      backupRestore: item('backup-restore').disabled,
      import: item('import').disabled,
      export: item('export').disabled,
    };
  })()`);
  check("a logbook with firearms keeps Backup & Restore, Import, and Export on",
    !dataItems.backupRestore && !dataItems.import && !dataItems.export, JSON.stringify(dataItems));
  await click('[data-menu-item="backup-restore"]');
  const backupsOpen = await waitFor(isOpen("backupsModalScrim"), 5000).then(() => true, () => false);
  check("Backup & Restore opens its window on the Backup tab", backupsOpen && await evaluate("document.getElementById('backupsBackupPanel').style.display === '' && document.getElementById('backupsBackupTab').getAttribute('aria-selected') === 'true'"), "");
  await click("#backupsRestoreBtn");
  const restoreListShown = await waitFor("document.getElementById('restoreAutomaticList').style.display === ''", 5000).then(() => true, () => false);
  check("switching to Restore shows the automatic backup list", restoreListShown, "");
  await click("#restoreCancelBtn");
  check("Close closes Backup & Restore", await waitFor("!document.getElementById('backupsModalScrim').classList.contains('open')", 5000).then(() => true, () => false), "");
  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor(isOpen("backupsModalScrim"), 5000);
  await click("#backupsManualBtn");
  const backedUp = await waitFor(isOpen("backupResultModalScrim"), 45000).then(() => true, () => false);
  const result = await evaluate("({title: document.getElementById('backupResultTitle').textContent, path: document.getElementById('backupResultPath').textContent})");
  check("Save a backup saves a backup through the Save dialog",
    backedUp && result.title === "Backup complete" && result.path.replace(/\//g, "\\").toLowerCase() === fixture.backup_path.toLowerCase(), JSON.stringify(result));
  await screenshot("menu-backup-done");
  if (backedUp) await evaluate("closeBackupResultModal(); true");
}
