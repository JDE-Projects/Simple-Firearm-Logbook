// ui_drive extension-seam scenario for Simple Firearm Logbook.

export default async function extensionSeam(helpers) {
  const { evaluate, waitFor, click, check } = helpers;
  const sendKey = (key, alt = false) => evaluate(`(() => { document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:${JSON.stringify(key)}, altKey:${alt}, bubbles:true, cancelable:true})); return true; })()`);
  const open = key => `document.getElementById('menu-dropdown-${key}').classList.contains('open')`;
  const closed = key => `activeMenu === null && !document.getElementById('menu-${key}').classList.contains('open') && !document.getElementById('menu-dropdown-${key}').classList.contains('open') && document.getElementById('menu-${key}').getAttribute('aria-expanded') === 'false'`;

  const resetMenus = () => evaluate("(() => { closeMenus(); const core = menuDefinitions.filter(d => !d.extension); menuDefinitions.splice(0, menuDefinitions.length, ...core); renderMenuBar(); return true; })()");

  await waitFor("typeof api === 'function' && api() && document.getElementById('menu-help')", 10000);

  await click('#menu-help');
  await sendKey('ArrowDown');
  const t1 = await evaluate("(() => { SFL.addMenu({key:'test-a', label:'Test A', mnemonic:'A', build(){return [{id:'a-item', label:'A item'}];}}); return {closed:activeMenu === null, focus:document.activeElement && document.activeElement.id, button:!!$('menu-test-a')}; })()");
  await click('#menu-test-a');
  check('T1 registration closes Help and the new menu opens', t1.closed && t1.button && await evaluate(open('test-a')), JSON.stringify(t1));

  await evaluate("SFL.addMenu({key:'test-b', label:'Test B', mnemonic:'B', build(){return [{id:'b-item', label:'B item'}];}}); true");
  check('T2 extension menus appear before Help in registration order', await evaluate("JSON.stringify(Array.from(document.querySelectorAll('#menuBar .mb-item')).map(el => el.textContent)) === JSON.stringify(['File','Settings','Test A','Test B','Help'])"), await evaluate("Array.from(document.querySelectorAll('#menuBar .mb-item')).map(el => el.textContent).join(',')"));

  await evaluate("window.extensionBuilds = 0; SFL.addMenu({key:'counter', label:'Counter', mnemonic:'C', build(){window.extensionBuilds += 1; return [{id:'counter-item', label:'Open '+window.extensionBuilds}];}}); true");
  await click('#menu-counter');
  const firstLabel = await evaluate("document.querySelector('[data-menu-item=\"counter-item\"]').textContent");
  await click('#menu-counter');
  await click('#menu-counter');
  const secondLabel = await evaluate("document.querySelector('[data-menu-item=\"counter-item\"]').textContent");
  check('T3 extension menus rebuild on every open', Number(secondLabel.replace('Open ', '')) === Number(firstLabel.replace('Open ', '')) + 1, JSON.stringify({firstLabel, secondLabel}));

  await evaluate("window.extensionActionCalls = 0; SFL.addMenu({key:'action', label:'Action', mnemonic:'I', build(){return [{id:'run-action', label:'Run', action(){window.extensionActionCalls += 1;}}];}}); true");
  await click('#menu-action');
  await click('[data-menu-item="run-action"]');
  check('T4 extension item runs once and closes its menu', await evaluate("window.extensionActionCalls === 1 && activeMenu === null"), await evaluate("String(window.extensionActionCalls)"));

  await evaluate("SFL.addMenu({key:'plain', label:'Plain', build(){return [{id:'plain-item', label:'Plain item'}];}}); document.getElementById('menu-settings').focus(); true");
  await sendKey('a', true);
  const altOpened = await evaluate(open('test-a'));
  await sendKey('Escape');
  await evaluate("document.getElementById('menu-settings').focus(); true");
  await sendKey('ArrowRight');
  const movedToExtension = await evaluate("document.activeElement.id === 'menu-test-a'");
  const movedToHelp = await evaluate("(() => { for (let i = 0; i < menuDefinitions.length && document.activeElement.id !== 'menu-help'; i += 1) document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true, cancelable:true})); return document.activeElement.id === 'menu-help'; })()");
  await click('#menu-plain');
  const plainOpened = await evaluate(open('plain'));
  await evaluate("document.getElementById('menu-file').focus(); true");
  await sendKey('f', true);
  check('T5 mnemonics, arrows, no-mnemonic menu, and core Alt keys work', altOpened && movedToExtension && movedToHelp && plainOpened && await evaluate(open('file')), JSON.stringify({altOpened, movedToExtension, movedToHelp, plainOpened}));
  await evaluate('closeMenus(); true');

  const refused = await evaluate(`(() => { const before = menuDefinitions.length; const bad = [
    () => SFL.addMenu({key:'test-a', label:'Duplicate', build(){return [];}}),
    () => SFL.addMenu({key:'help', label:'Core', build(){return [];}}),
    () => SFL.addMenu({key:'Bad Key', label:'Bad', build(){return [];}}),
    () => SFL.addMenu({key:'blank', label:' ', build(){return [];}}),
    () => SFL.addMenu({key:'not-function', label:'Bad', build:null}),
    () => SFL.addMenu({key:'two-letter', label:'Bad', mnemonic:'AB', build(){return [];}}),
    () => SFL.addMenu({key:'file-clash', label:'Bad', mnemonic:'f', build(){return [];}})
  ]; return {allThrow:bad.every(fn => { try { fn(); return false; } catch (error) { return error instanceof Error && !!error.message; } }), unchanged:before === menuDefinitions.length}; })()`);
  check('T6 refused menu registrations throw and leave the bar unchanged', refused.allThrow && refused.unchanged, JSON.stringify(refused));

  // Only a few menus fit beside the header at 1000 px, so earlier test menus are cleared.
  await resetMenus();
  await evaluate("SFL.addMenu({key:'throw-build', label:'Throw build', mnemonic:'T', build(){throw new Error('build exploded');}}); true");
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); true");
  await click('#menu-throw-build');
  check('T7 a throwing builder reports and leaves its menu closed', await evaluate("$('extErrModalScrim').classList.contains('open') && $('ext-err-msg').textContent.includes('Extension menu failed: build exploded') && " + closed('throw-build')), await evaluate("$('ext-err-msg').textContent"));
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); true");
  await click('#menu-file');
  check('T7 File still opens after a builder failure', await evaluate(open('file')), '');
  await evaluate('closeMenus(); true');

  await evaluate("SFL.addMenu({key:'not-array', label:'Not array', mnemonic:'N', build(){return {};}}); SFL.addMenu({key:'null-item', label:'Null item', mnemonic:'L', build(){return [null];}}); true");
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); true");
  await click('#menu-not-array');
  const notArray = await evaluate("$('extErrModalScrim').classList.contains('open') && " + closed('not-array'));
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); true");
  await click('#menu-null-item');
  const nullItem = await evaluate("$('extErrModalScrim').classList.contains('open') && " + closed('null-item'));
  check('T8 non-array and malformed extension menu entries report and close', notArray && nullItem, JSON.stringify({notArray, nullItem}));
  await resetMenus();
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); SFL.addMenu({key:'bad-actions', label:'Bad actions', mnemonic:'D', build(){return [{id:'sync-fail', label:'Sync', action(){throw new Error('sync failed');}}, {id:'reject-fail', label:'Reject', action(){return Promise.reject(new Error('reject failed'));}}];}}); true");
  await click('#menu-bad-actions');
  await click('[data-menu-item="sync-fail"]');
  const syncError = await evaluate("$('extErrModalScrim').classList.contains('open') && $('ext-err-msg').textContent.includes('sync failed')");
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); true");
  await click('#menu-bad-actions');
  await click('[data-menu-item="reject-fail"]');
  await waitFor("$('extErrModalScrim').classList.contains('open')", 5000);
  check('T9 throwing and rejecting extension actions show Extension problem', syncError && await evaluate("$('ext-err-msg').textContent.includes('reject failed')"), await evaluate("$('ext-err-msg').textContent"));
  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); true");

  const coreFailure = await evaluate("(() => { const definition = menuDefinitions.find(d => d.key === 'file'); const original = definition.build; definition.build = () => [{id:'core-fail', label:'Core fail', action(){throw new Error('core failed');}}]; window.coreMenuRestore = () => { definition.build = original; }; return true; })()");
  await click('#menu-file');
  await click('[data-menu-item="core-fail"]');
  const coreToast = await evaluate("$('toast').textContent === \"Couldn't complete that menu action.\" && !$('extErrModalScrim').classList.contains('open')");
  await evaluate("window.coreMenuRestore(); renderMenuBar(); true");
  check('T10 a synchronous core action failure shows only the core toast', coreFailure && coreToast, String(coreToast));

  const themeRefused = await evaluate(`(() => { const before = themeDefinitions.length; const bad = [
    () => SFL.addTheme({key:'Bad Key', label:'Bad'}), () => SFL.addTheme({key:'light', label:'Light again'}), () => SFL.addTheme({key:'empty', label:' '})
  ]; return {allThrow:bad.every(fn => { try { fn(); return false; } catch (error) { return true; } }), unchanged:before === themeDefinitions.length}; })()`);
  check('T11 refused theme registrations throw and leave the list unchanged', themeRefused.allThrow && themeRefused.unchanged, JSON.stringify(themeRefused));

  await evaluate("SFL.addTheme({key:'ocean', label:'Ocean'}); true");
  await click('#menu-settings');
  check('T12 a page-only theme stays hidden from Settings', await evaluate("!document.querySelector('[data-menu-item=\"theme-ocean\"]')"), '');
  await evaluate('closeMenus(); true');

  const previousTheme = await evaluate('currentTheme');
  await evaluate("STATE.allowedThemes.push('ocean'); true");
  await click('#menu-settings');
  await click('[data-menu-item="theme-ocean"]');
  await waitFor(`currentTheme === ${JSON.stringify(previousTheme)}`, 5000);
  const realRefusal = await evaluate(`(async () => ({
    restored: currentTheme === ${JSON.stringify(previousTheme)},
    toast: $('toast').textContent.includes('Could not save the theme setting'),
    saved: (await api().get_config()).theme === ${JSON.stringify(previousTheme)}
  }))()`);
  check('T13 a backend-refused custom theme restores the previous theme', realRefusal.restored && realRefusal.toast && realRefusal.saved, JSON.stringify(realRefusal));

  const customTheme = await evaluate(`(() => { const bridge = api(); window.saveThemeOriginal = bridge.save_theme; bridge.save_theme = () => Promise.resolve({ok:true}); const style = document.createElement('style'); style.id = 'test-ocean-style'; style.textContent = 'body.theme-ocean { --bg: rgb(1, 2, 3); }'; document.head.appendChild(style); return true; })()`);
  await click('#menu-settings');
  await click('[data-menu-item="theme-ocean"]');
  await waitFor("document.body.classList.contains('theme-ocean')", 5000);
  const customApplied = await evaluate("document.body.classList.contains('theme-ocean') && getComputedStyle(document.body).getPropertyValue('--bg').trim() === 'rgb(1, 2, 3)'");
  await evaluate("api().save_theme = window.saveThemeOriginal; $('test-ocean-style').remove(); true");
  check('T14 a successful custom theme applies extension presentation', customTheme && customApplied, String(customApplied));

  const startupTheme = await evaluate(`(async () => { const bridge = api(); window.extensionStartupOriginal = {get_config:bridge.get_config, get_extension:bridge.get_extension}; const real = await bridge.get_config(); bridge.get_config = () => Promise.resolve({...real, theme:'startup-ocean', themes:[...real.themes, 'startup-ocean'], startup_update_check:false}); bridge.get_extension = () => Promise.resolve({ok:true, errors:[], stylesheet:'body.theme-startup-ocean { --bg: rgb(1, 2, 3); }', script:"SFL.addTheme({key:'startup-ocean', label:'Startup Ocean'});"}); await boot(); const result = document.body.classList.contains('theme-startup-ocean'); bridge.get_config = window.extensionStartupOriginal.get_config; bridge.get_extension = window.extensionStartupOriginal.get_extension; return result; })()`);
  check('T15 a saved custom theme applies after its extension registers it at startup', startupTheme, String(startupTheme));

  const slotMetrics = await evaluate(`(() => { const slot = SFL.slots.searchRow; slot.replaceChildren(); const marker = document.createElement('div'); marker.style.width='80px'; marker.style.height='20px'; slot.appendChild(marker); const box = el => { const r=el.getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width}; }; const toolbar=box(document.querySelector('.toolbar')); const search=box($('searchInput')); const add=box(document.querySelector('.toolbar-right .btn.primary')); const markerBox=box(marker); const buttons=[1,2,3].map(i => { const b=document.createElement('button'); b.textContent='Extra '+i; b.style.width='120px'; b.style.height='28px'; SFL.slots.toolbar.appendChild(b); return b; }); const overlaps=(a,b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top; const marker2=box(marker); const search2=box($('searchInput')); const add2=box(document.querySelector('.toolbar-right .btn.primary')); const extras=buttons.map(box); const filters=box(document.querySelector('.toolbar-filters')); const tb=document.querySelector('.toolbar'); return {searchBox:[search.top,search.bottom], addBox:[add.top,add.bottom], width:window.innerWidth, center:Math.abs((markerBox.left+markerBox.right)/2-(toolbar.left+toolbar.right)/2), sameRow:Math.abs((search.top+search.bottom)/2-(add.top+add.bottom)/2) < 6, overlap:overlaps(markerBox,search)||overlaps(markerBox,add), overlapWithExtras:overlaps(marker2,search2)||overlaps(marker2,add2)||extras.some(e => overlaps(marker2,e)), overflow:tb.scrollWidth > tb.clientWidth + 1 || box(tb).right > document.documentElement.clientWidth, filtersBelow:filters.top >= Math.max(search2.bottom, add2.bottom, ...extras.map(e => e.bottom))}; })()`);
  check('T16 at 1000 px the slot is centered and nothing overlaps or overflows, with and without toolbar extras', slotMetrics.width <= 1010 && slotMetrics.center <= 2 && slotMetrics.sameRow && !slotMetrics.overlap && !slotMetrics.overlapWithExtras && !slotMetrics.overflow && slotMetrics.filtersBelow, JSON.stringify(slotMetrics));

  const listOnly = await evaluate("$('listWrap').contains($('searchRowSlot')) && getComputedStyle($('detailWrap')).display === 'none'");
  check('T17 the search-row slot belongs only to the list screen', listOnly, String(listOnly));

  const emptyLayout = await evaluate(`(() => { SFL.slots.searchRow.replaceChildren(); SFL.slots.toolbar.replaceChildren(); const box=el=>el.getBoundingClientRect(); const toolbar=box(document.querySelector('.toolbar')); const search=box($('searchInput')); const add=box(document.querySelector('.toolbar-right .btn.primary')); const filters=box(document.querySelector('.toolbar-filters')); const style=getComputedStyle(document.querySelector('.toolbar')); return {left:Math.abs(search.left-toolbar.left-parseFloat(style.paddingLeft)), right:Math.abs(toolbar.right-add.right-parseFloat(style.paddingRight)), below:filters.top >= Math.max(search.bottom, add.bottom)}; })()`);
  check('T18 an empty slot keeps the search and Add firearm at toolbar edges', emptyLayout.left <= 1 && emptyLayout.right <= 1 && emptyLayout.below, JSON.stringify(emptyLayout));

  await evaluate("closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); delete dialogHooks.backups; true");
  const noHook = await evaluate(`(async () => { $('backupsKeptValue').textContent = ''; const shown = await openBackupsModal().then(() => $('backupsModalScrim').classList.contains('open')); const result = {shown, filled: $('backupsKeptValue').textContent !== '', err: $('backups-err').textContent, extError: $('extErrModalScrim').classList.contains('open')}; closeBackupsModal(); return result; })()`);
  check('T19 the Backup tab fills in with no extension hook', noHook.shown && noHook.filled && noHook.err === '' && !noHook.extError, JSON.stringify(noHook));

  const hookRuns = await evaluate(`(async () => {
    window.backupsHookCalls = []; SFL.onDialog('backups', {open(context){ window.backupsHookCalls.push(context); }});
    await openBackupsModal(); const onOpen = window.backupsHookCalls.length;
    await refreshBackupsSummary(); const onRefresh = window.backupsHookCalls.length;
    const bridge = api(); const original = bridge.get_backups_summary; bridge.get_backups_summary = () => Promise.resolve({ok:false, error:'summary read failed'});
    try { await refreshBackupsSummary(); } finally { bridge.get_backups_summary = original; }
    const result = {onOpen, onRefresh, afterFailedRead: window.backupsHookCalls.length, coreErr: $('backups-err').textContent, context: JSON.stringify(window.backupsHookCalls[0])};
    closeBackupsModal(); return result; })()`);
  check('T20 the backups hook runs on open, on refresh, and after a failed core read', hookRuns.onOpen === 1 && hookRuns.onRefresh === 2 && hookRuns.afterFailedRead === 3 && hookRuns.coreErr === 'summary read failed' && hookRuns.context === '{}', JSON.stringify(hookRuns));

  const throwingHook = await evaluate(`(async () => {
    delete dialogHooks.backups; SFL.onDialog('backups', {open(){ throw new Error('backups hook exploded'); }});
    $('backupsKeptValue').textContent = ''; await openBackupsModal();
    const result = {shown: $('backupsModalScrim').classList.contains('open'), filled: $('backupsKeptValue').textContent !== '', extError: $('extErrModalScrim').classList.contains('open') && $('ext-err-msg').textContent.includes('backups hook exploded')};
    closeBackupsModal(); closeExtensionErrorModal(); $('ext-err-msg').replaceChildren(); delete dialogHooks.backups; return result; })()`);
  check('T21 a throwing backups hook shows Extension problem and the window still fills in', throwingHook.shown && throwingHook.filled && throwingHook.extError, JSON.stringify(throwingHook));

  // An extension window built the way Pro builds its own: appended to the page,
  // closed by its own Escape listener, focus left on the page.
  const markedWindow = await evaluate(`(async () => {
    const scrim = document.createElement('div'); scrim.id = 'test-ext-window'; scrim.setAttribute('data-sfl-window', '');
    const before = menusBlocked();
    document.body.appendChild(scrim);
    const blocked = {before, menus: menusBlocked()};
    scrim.hidden = true; blocked.hiddenCounts = menusBlocked(); scrim.hidden = false;
    scrim.remove(); await openBackupsModal(); document.body.appendChild(scrim); document.activeElement.blur();
    const onEscape = e => { if (e.key === 'Escape') scrim.remove(); };
    document.addEventListener('keydown', onEscape);
    document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true}));
    document.removeEventListener('keydown', onEscape);
    const afterFirst = {extension: !!$('test-ext-window'), backups: $('backupsModalScrim').classList.contains('open')};
    document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true}));
    const afterSecond = {backups: $('backupsModalScrim').classList.contains('open')};
    if (afterSecond.backups) closeBackupsModal();
    return {blocked, afterFirst, afterSecond}; })()`);
  check('T22 a marked extension window keeps menus closed, unless it is hidden', !markedWindow.blocked.before && markedWindow.blocked.menus && !markedWindow.blocked.hiddenCounts, JSON.stringify(markedWindow));
  check('T23 Escape closes only the marked extension window, then Backup & Restore', !markedWindow.afterFirst.extension && markedWindow.afterFirst.backups && !markedWindow.afterSecond.backups, JSON.stringify(markedWindow));

  // An extension window that opens on its own (a timer, finished background
  // work) while a menu is open closes the menu, whether the window is added to
  // the page or a hidden one is shown.
  await click('#menu-file');
  const appendedOpen = await evaluate(open('file'));
  await evaluate("(() => { const w = document.createElement('div'); w.id = 'test-ext-appended'; w.setAttribute('data-sfl-window', ''); document.body.appendChild(w); return true; })()");
  const appendedClosed = await evaluate(closed('file'));
  await evaluate("$('test-ext-appended').remove(); closeMenus(); true");
  check('T24 a marked window added while a menu is open closes the menu', appendedOpen && appendedClosed, JSON.stringify({appendedOpen, appendedClosed}));

  await evaluate("(() => { const w = document.createElement('div'); w.id = 'test-ext-hidden'; w.setAttribute('data-sfl-window', ''); w.hidden = true; document.body.appendChild(w); return true; })()");
  await click('#menu-file');
  const hiddenOpen = await evaluate(open('file'));
  await evaluate("$('test-ext-hidden').hidden = false; true");
  const shownClosed = await evaluate(closed('file'));
  await evaluate("$('test-ext-hidden').remove(); closeMenus(); true");
  check('T25 a hidden marked window shown while a menu is open closes the menu', hiddenOpen && shownClosed, JSON.stringify({hiddenOpen, shownClosed}));
}
