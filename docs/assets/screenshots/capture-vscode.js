// Capture the VS Code extension screenshots used in the docs.
//
// Drives a real VS Code (code-server) with the packaged extension installed,
// against `wattch-powerd --backend synthetic`. Steps and prerequisites are in
// docs/development/docs-site.md ("Figures and screenshots").
//
// node capture-vscode.js <workspace-dir> <out-dir> <light|dark> <code-server User/settings.json>
const { chromium } = require('playwright');
const fs = require('fs');
const [,, ws, outDir, mode, settingsPath] = process.argv;
const theme = mode === 'light' ? 'Default Light Modern' : 'Default Dark Modern';
const settings = JSON.parse(fs.readFileSync(settingsPath, 'utf8'));
settings['workbench.colorTheme'] = theme;
fs.writeFileSync(settingsPath, JSON.stringify(settings, null, 2));

async function command(page, title) {
  await page.keyboard.press('F1');
  await page.waitForSelector('.quick-input-widget input', { state: 'visible' });
  await page.keyboard.type(title, { delay: 10 });
  await page.waitForTimeout(600);
  await page.keyboard.press('Enter');
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 620 }, deviceScaleFactor: 1.5 });
  await page.goto(`http://127.0.0.1:8080/?folder=${ws}`);
  await page.waitForSelector('.monaco-workbench', { timeout: 60000 });
  await page.waitForTimeout(4000);
  // Close any editors and the panel left from a previous run.
  await command(page, 'View: Close All Editors');
  await page.waitForTimeout(500);
  // Open the test file for context, then the Energy Tests view.
  await page.click('text=energy_test_demo.py');
  await page.waitForTimeout(1500);
  await page.click('.activitybar [aria-label="Energy Tests"]');
  await page.waitForTimeout(2500);
  await command(page, 'Energy Tests: Run All');
  // Results open in a webview tab; give the three tests time to run.
  await page.waitForTimeout(12000);
  await page.screenshot({ path: `${outDir}/vscode-energy-tests.${mode}.png` });

  await command(page, 'View: Close All Editors');
  await page.waitForTimeout(500);
  await command(page, 'Wattch: Measure Command Energy Impact');
  await page.waitForSelector('.quick-input-widget input', { state: 'visible' });
  await page.waitForTimeout(400);
  await page.keyboard.type('python3 -c "sum(i * i for i in range(10**7))"', { delay: 5 });
  await page.keyboard.press('Enter');
  await page.waitForTimeout(25000);
  await page.screenshot({ path: `${outDir}/vscode-impact.${mode}.png` });
  await browser.close();
})();
