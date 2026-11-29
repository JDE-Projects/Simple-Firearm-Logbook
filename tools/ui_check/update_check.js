// ui_drive update-check scenario for Simple Firearm Logbook. It replaces the
// bridge check with a delayed stub so the shared request and all update entry
// points can be checked without contacting GitHub.

export default async function updateCheck(helpers) {
  const { evaluate, waitFor, click, check } = helpers;

  await waitFor("typeof api === 'function' && api() && STATE.startupCheck !== 'pending'", 10000);
  await evaluate(
    "window.updateCheckCalls = 0;" +
    "api().check_update = () => new Promise(resolve => { window.updateCheckCalls += 1;" +
    " setTimeout(() => resolve({update:true, version:'10.10.10', current:'1.0.0'}), 300); }); true"
  );

  await evaluate("STATE.startupUpdateCheck = true; runStartupUpdateCheck(); true");
  await waitFor("STATE.startupCheck === 'ran'", 5000);
  check("the startup check makes one request and shows the label",
    await evaluate("window.updateCheckCalls === 1 && !$('updateLabel').hidden"),
    await evaluate("JSON.stringify({calls:window.updateCheckCalls, hidden:$('updateLabel').hidden})"));

  await click("#updateLabel");
  check("the header label opens the kept update result",
    await evaluate("$('updateModalScrim').classList.contains('open') && $('updateModalMsg').textContent.includes('10.10.10') && window.updateCheckCalls === 1"),
    await evaluate("$('updateModalMsg').textContent"));
  await click("#updateModalClose");

  await click("#menu-help");
  check("Help shows the available update item", await evaluate("!!document.querySelector('[data-menu-item=\"update-available\"]')"), "");
  await click('[data-menu-item="update-available"]');
  check("the Help update item opens the kept result without another request",
    await evaluate("$('updateModalScrim').classList.contains('open') && window.updateCheckCalls === 1"),
    await evaluate("String(window.updateCheckCalls)"));
  await click("#updateModalClose");

  await click("#menu-help");
  await click('[data-menu-item="check-updates"]');
  await waitFor("window.updateCheckCalls === 2", 5000);
  await waitFor("UPDATE.inFlight === null", 5000);
  check("Help check for updates makes a fresh request", await evaluate("window.updateCheckCalls === 2"), "");
  await click("#updateModalClose");

  await evaluate("Promise.all([runUpdateCheck(), runUpdateCheck()]).then(() => true)");
  check("two simultaneous checks share one request", await evaluate("window.updateCheckCalls === 3"),
    await evaluate("String(window.updateCheckCalls)"));

  await evaluate("api().check_update = () => Promise.resolve({offline:true, reason:'Test reason'}); true");
  await click("#menu-help");
  await click('[data-menu-item="check-updates"]');
  await waitFor("$('updateModalMsg').textContent.includes('Test reason')", 5000);
  check("an offline check shows the GitHub message and reason",
    await evaluate("$('updateModalMsg').textContent.includes(\"Couldn't reach GitHub\") && $('updateModalMsg').textContent.includes('Test reason')"),
    await evaluate("$('updateModalMsg').textContent"));
}
