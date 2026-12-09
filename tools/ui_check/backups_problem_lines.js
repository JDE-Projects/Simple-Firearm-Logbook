// ui_drive backups-problem-lines scenario. The fixture renews three records
// because the launch deep check can otherwise clear the unchecked record.
export default async function backupsProblemLines(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backups_summary === 'function'", 10000);
  check("the fixture created its committed backup", fixture.ok === true, JSON.stringify(fixture));
  await waitFor("(window.__problemLines = window.__problemLines || (api().get_backups_summary().then(r => { window.__problemLinesReady = !!(r && r.problems && r.problems.length === 3); window.__problemLines = null; }), true)) && window.__problemLinesReady", 30000);
  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open')", 10000);
  await waitFor("document.querySelectorAll('#backupsProblem .bk-problem-line').length === 3", 10000);
  const result = await evaluate("({text: document.getElementById('backupsProblem').textContent, advice: !!document.querySelector('#backupsProblem .bk-problem-advice')})");
  const summary = await evaluate("api().get_backups_summary()");
  check("Backups shows all three planted problem lines without advice",
    summary.problems.length === 3 && summary.problems.every(problem => result.text.includes(problem.message)) && !result.advice,
    JSON.stringify({problems: summary.problems, text: result.text}));
  await screenshot("problem-lines-dark");
}
