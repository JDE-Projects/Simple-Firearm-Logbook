// ui_drive empty-logbook File menu check. Export works only on existing rows;
// Backup & Restore and Import remain available to bring data into the app.

export default async function menuBarEmpty(helpers) {
  const { click, evaluate, waitFor, check, fixture } = helpers;

  check("the fixture starts with an empty logbook", fixture.empty_logbook === true, JSON.stringify(fixture));
  await waitFor("typeof api === 'function' && api() && typeof api().list_firearms === 'function'", 10000);
  const firearms = await evaluate("api().list_firearms()");
  check("the logbook has no firearm rows", firearms.ok === true && firearms.firearms.length === 0, JSON.stringify(firearms));

  await click("#menu-file");
  const items = await evaluate(`(() => {
    const item = id => document.querySelector('[data-menu-item="' + id + '"]');
    return {
      backupRestore: item('backup-restore').disabled,
      import: item('import').disabled,
      export: item('export').disabled,
    };
  })()`);
  check("empty logbook greys out Export all only", !items.backupRestore && !items.import && items.export, JSON.stringify(items));
}
