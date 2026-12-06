import * as vscode from "vscode";
import { RunnerConfig, discoverTests, runTests } from "./runner";
import {
  ImpactRunnerConfig,
  calibrateImpactHost,
  checkImpactStatus,
  compareCommandImpacts,
  measureCommandImpact,
} from "./impactRunner";
import { ResultsPanel } from "./resultsPanel";
import { EnergyTestTreeProvider, TestNode } from "./tree";

function readConfig(): RunnerConfig | undefined {
  const workspace = vscode.workspace.workspaceFolders?.[0];
  const settings = vscode.workspace.getConfiguration("energyTests");
  const rootSetting = settings.get<string>("rootDir", "");
  const rootDir = rootSetting || workspace?.uri.fsPath;
  if (!rootDir) {
    void vscode.window.showWarningMessage(
      "Energy Tests: open a folder or set energyTests.rootDir."
    );
    return undefined;
  }
  return {
    pythonPath: settings.get<string>("pythonPath", "python3"),
    socketPath: settings.get<string>("socketPath", ""),
    intervalMs: settings.get<number>("intervalMs", 10),
    repeat: settings.get<number>("repeat", 0),
    rootDir,
  };
}

function readImpactConfig(): ImpactRunnerConfig | undefined {
  const base = readConfig();
  if (!base) {
    return undefined;
  }
  const settings = vscode.workspace.getConfiguration("energyTests");
  return {
    pythonPath: base.pythonPath,
    rootDir: base.rootDir,
    socketPath: base.socketPath,
    modelPath: settings.get<string>("impactModelPath", ""),
    preSeconds: settings.get<number>("impactPreSeconds", 3),
    postSeconds: settings.get<number>("impactPostSeconds", 3),
    quickCalibrate: settings.get<boolean>("impactQuickCalibrate", true),
  };
}

export function activate(context: vscode.ExtensionContext): void {
  const tree = new EnergyTestTreeProvider();
  const panel = new ResultsPanel();
  let lastCommand = "";

  const treeView = vscode.window.createTreeView("energyTests.testTree", {
    treeDataProvider: tree,
  });
  context.subscriptions.push(treeView);

  async function refresh(): Promise<void> {
    const config = readConfig();
    if (!config) {
      return;
    }
    try {
      const discovery = await discoverTests(config);
      tree.setTests(discovery.tests);
      if (discovery.errors.length) {
        void vscode.window.showWarningMessage(
          `Energy Tests: ${discovery.errors.length} file(s) failed to import: ` +
            discovery.errors.map((e) => e.file).join(", ")
        );
      }
    } catch (err) {
      tree.setTests([]);
      void vscode.window.showErrorMessage(
        `Energy Tests: discovery failed — ${(err as Error).message}`
      );
    }
  }

  async function run(testIds?: string[]): Promise<void> {
    const config = readConfig();
    if (!config) {
      return;
    }
    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: testIds?.length
          ? `Measuring energy of ${testIds.length} test(s)…`
          : "Measuring energy of all tests…",
        cancellable: false,
      },
      async () => {
        try {
          const report = await runTests(config, testIds);
          tree.applyResults(report.results);
          panel.show(report);
        } catch (err) {
          panel.showError((err as Error).message);
        }
      }
    );
  }

  async function checkStatus(): Promise<void> {
    const config = readImpactConfig();
    if (!config) return;
    try {
      const status = await checkImpactStatus(config);
      panel.showStatus(status);
    } catch (err) {
      panel.showError((err as Error).message);
    }
  }

  async function calibrateHost(): Promise<void> {
    const config = readImpactConfig();
    if (!config) return;
    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: config.quickCalibrate
          ? "Calibrating Wattch host model (~26 s quick sweep)…"
          : "Calibrating Wattch host model (~50 s full sweep)…",
        cancellable: false,
      },
      async () => {
        try {
          const cal = await calibrateImpactHost(config);
          const loo =
            cal.looMedAeW !== null ? `${cal.looMedAeW.toFixed(2)} W` : "n/a";
          void vscode.window.showInformationMessage(
            `Wattch host model calibrated (${cal.points} pts, digest ${cal.modelDigest}, LOO medAE ${loo}).`
          );
          const status = await checkImpactStatus(config);
          panel.showStatus(status);
        } catch (err) {
          panel.showError((err as Error).message);
        }
      }
    );
  }

  async function measureCommand(): Promise<void> {
    const config = readImpactConfig();
    if (!config) return;

    const activeFile = vscode.window.activeTextEditor?.document.uri.fsPath;
    const defaultCmd =
      lastCommand ||
      (activeFile && activeFile.endsWith(".py")
        ? `${config.pythonPath} "${activeFile}"`
        : "");

    const cmd = await vscode.window.showInputBox({
      title: "Wattch: Measure Command Energy Impact",
      prompt: "Shell command to execute and measure via wattch-impact",
      value: defaultCmd,
      placeHolder: "e.g. python3 benchmark.py",
    });
    if (!cmd || !cmd.trim()) return;
    lastCommand = cmd.trim();

    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: `Measuring energy impact of: ${lastCommand}`,
        cancellable: false,
      },
      async () => {
        try {
          const record = await measureCommandImpact(config, lastCommand);
          panel.showImpact(record);
        } catch (err) {
          panel.showError((err as Error).message);
        }
      }
    );
  }

  async function compareCommands(): Promise<void> {
    const config = readImpactConfig();
    if (!config) return;

    const cmdA = await vscode.window.showInputBox({
      title: "Wattch A/B Compare (1/2): Baseline Command A",
      prompt: "Baseline command A",
      value: lastCommand,
      placeHolder: "e.g. python3 baseline.py",
    });
    if (!cmdA || !cmdA.trim()) return;

    const cmdB = await vscode.window.showInputBox({
      title: "Wattch A/B Compare (2/2): Candidate Command B",
      prompt: "Candidate command B",
      placeHolder: "e.g. python3 optimized.py",
    });
    if (!cmdB || !cmdB.trim()) return;

    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: "Running balanced ABBA A/B energy comparison (4 runs)…",
        cancellable: false,
      },
      async () => {
        try {
          const report = await compareCommandImpacts(
            config,
            cmdA.trim(),
            cmdB.trim(),
            1
          );
          panel.showCompare(report);
        } catch (err) {
          panel.showError((err as Error).message);
        }
      }
    );
  }

  context.subscriptions.push(
    vscode.commands.registerCommand("energyTests.refresh", refresh),
    vscode.commands.registerCommand("energyTests.runAll", () => run()),
    vscode.commands.registerCommand("energyTests.runTest", (node?: TestNode) => {
      if (node instanceof TestNode) {
        return run([node.info.id]);
      }
      return run();
    }),
    vscode.commands.registerCommand("energyTests.openResults", () => panel.show()),
    vscode.commands.registerCommand("energyTests.checkStatus", checkStatus),
    vscode.commands.registerCommand("energyTests.calibrateHost", calibrateHost),
    vscode.commands.registerCommand("energyTests.measureCommand", measureCommand),
    vscode.commands.registerCommand("energyTests.compareCommands", compareCommands)
  );

  const watcher = vscode.workspace.createFileSystemWatcher(
    "**/*energy_test*.py"
  );
  watcher.onDidCreate(refresh);
  watcher.onDidDelete(refresh);
  watcher.onDidChange(refresh);
  context.subscriptions.push(watcher);

  void refresh();
}

export function deactivate(): void {}
