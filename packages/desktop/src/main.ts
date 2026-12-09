/**
 * delta-py 桌面壳 —— Electron main 进程。
 *
 * 架构（Python 版）：main 进程 spawn Python serve 后端（uvicorn，仅监听 127.0.0.1），
 * 轮询 /api/health 就绪后 BrowserWindow 加载 http://127.0.0.1:{port}/。
 * 后端静态托管 Web 控制台构建产物（packages/host/static.py），鉴权/会话均在后端。
 *
 * 后端解析顺序：
 * 1. env DELTA_BACKEND_CMD（显式覆盖，整条命令空格分隔）
 * 2. 打包形态：electron-builder extraResources（resources/backend/delta-serve，
 *    PyInstaller onefile 二进制）
 * 3. 开发形态：spawn `uv run delta-py serve`（cwd = 仓库根）
 *
 * 安全基线：contextIsolation + sandbox 开启、nodeIntegration 关闭；
 * 后端仅监听回环地址。退出时回收后端子进程。
 */
import * as fs from 'node:fs';
import * as nodeNet from 'node:net';
import { spawn, type ChildProcess } from 'node:child_process';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  app,
  BrowserWindow,
  dialog,
  ipcMain,
  Menu,
  nativeImage,
  nativeTheme,
  net,
  shell,
  Tray,
} from 'electron';

const APP_ID = 'com.delta.agent.py';

/** 单实例锁：防双实例并发写 ~/.delta-py/ 存储 */
if (!app.requestSingleInstanceLock()) {
  app.quit();
}

// 控制台为纯深色 UI：强制 dark 原生主题，避免白色标题栏/窗框与深色页面割裂
nativeTheme.themeSource = 'dark';

if (process.platform === 'win32') {
  app.setAppUserModelId(APP_ID);
}

/** 后端子进程句柄（退出时 kill） */
let backend: ChildProcess | null = null;
/** 后端监听端口（健康检查与 loadURL 用） */
let backendPort = 0;
/** 后端手动退出标记（避免 kill 后 close 事件误报崩溃） */
let backendStopped = false;

/** 后端 stderr 尾部环形缓冲（弹窗展示最近错误，完整日志见 backend.log） */
const stderrTail: string[] = [];
const STDERR_TAIL_MAX = 20;

/** 原生弹窗：后端异常统一走这里（模态、必达，不依赖窗口/UI 是否可用） */
function fatalDialog(title: string, detail: string): void {
  const logPath = path.join(app.getPath('logs'), 'delta-py', 'backend.log');
  dialog.showErrorBox(
    title,
    `${detail}\n\n常见原因：未配置模型 Provider Key（运行 \`delta-py models add\`，或设置 ANTHROPIC_API_KEY / DEEPSEEK_API_KEY / DASHSCOPE_API_KEY / OPENAI_API_KEY 之一）。\n\n完整日志：${logPath}`,
  );
}

/** 后端日志流（~/Library/Logs/delta-py/backend.log，诊断 spawn 失败用） */
function openBackendLog(): fs.WriteStream {
  const dir = path.join(app.getPath('logs'), 'delta-py');
  fs.mkdirSync(dir, { recursive: true });
  return fs.createWriteStream(path.join(dir, 'backend.log'), { flags: 'a' });
}

/** 打包形态资源根（resources/）；开发形态为 undefined */
function resourcesRoot(): string | undefined {
  return app.isPackaged ? process.resourcesPath : undefined;
}

/** 仓库根（desktop 包向上两级）；开发形态用于 spawn uv */
function repoRoot(): string {
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
}

/** 解析一个空闲回环端口（内核随机分配，绑定后立即释放） */
function pickFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = nodeNet.createServer();
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      if (addr && typeof addr === 'object') {
        const port = addr.port;
        srv.close(() => resolve(port));
      } else {
        srv.close();
        reject(new Error('failed to pick a free port'));
      }
    });
    srv.on('error', reject);
  });
}

/** 后端启动命令与参数（见文件头解析顺序） */
async function resolveBackendCommand(): Promise<{ cmd: string; args: string[] }> {
  const explicit = process.env.DELTA_BACKEND_CMD;
  if (explicit) {
    const [cmd, ...args] = explicit.split(' ').filter(Boolean);
    return { cmd: cmd!, args };
  }
  const bundled = path.join(resourcesRoot() ?? '', 'backend', 'delta-serve');
  if (fs.existsSync(bundled)) {
    return { cmd: bundled, args: ['--port', 'PLACEHOLDER'] };
  }
  // 开发形态：uv run delta-py serve（仓库根）
  return { cmd: 'uv', args: ['run', 'delta-py', 'serve'] };
}

/** spawn 后端（注入 DELTA_WEB_DIST 指向打包资源内的 web 产物） */
async function startBackend(): Promise<number> {
  const port = await pickFreePort();
  const { cmd, args } = await resolveBackendCommand();
  const finalArgs = args.map((a) => (a === 'PLACEHOLDER' ? String(port) : a)).concat(
    cmd === 'uv' ? ['--port', String(port)] : [],
  );
  const env: NodeJS.ProcessEnv = { ...process.env, DELTA_SERVE_PORT: String(port) };
  const webDist = path.join(resourcesRoot() ?? '', 'web');
  if (fs.existsSync(webDist)) env.DELTA_WEB_DIST = webDist;
  backendStopped = false;
  stderrTail.length = 0;
  backend = spawn(cmd, finalArgs, {
    cwd: cmd === 'uv' ? repoRoot() : undefined,
    env,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  const log = openBackendLog();
  log.write(`\n[${new Date().toISOString()}] spawn: ${cmd} ${finalArgs.join(' ')} (cwd=${cmd === 'uv' ? repoRoot() : '<inherit>'})\n`);
  backend.stdout?.pipe(log, { end: false });
  backend.stderr?.on('data', (chunk: Buffer) => {
    const text = chunk.toString();
    log.write(text);
    for (const line of text.split('\n')) {
      if (line.trim()) {
        stderrTail.push(line);
        if (stderrTail.length > STDERR_TAIL_MAX) stderrTail.shift();
      }
    }
  });
  backend.on('error', (e) => {
    log.write(`[${new Date().toISOString()}] spawn error: ${(e as Error).message}\n`);
    log.end();
    fatalDialog('delta-py — 后端启动失败', `无法启动后端进程：${(e as Error).message}`);
  });
  backend.on('close', (code) => {
    log.write(`[${new Date().toISOString()}] backend exited (code=${code ?? 'signal'})\n`);
    log.end();
    if (!backendStopped) {
      const tail = stderrTail.length ? `\n\n最近输出：\n${stderrTail.join('\n')}` : '';
      fatalDialog('delta-py — 后端进程退出', `后端异常退出（code=${code ?? 'signal'}），应用即将关闭。${tail}`);
      app.quit();
    }
  });
  return port;
}

/** 轮询 /api/health 直到就绪（超时 30s） */
async function waitBackendReady(port: number, timeoutMs = 30_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await new Promise<boolean>((resolve) => {
      const req = net.request({ host: '127.0.0.1', port, path: '/api/health', method: 'GET' });
      req.on('response', (res) => resolve(res.statusCode === 200));
      req.on('error', () => resolve(false));
      req.end();
    });
    if (ok) return;
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`后端就绪超时（127.0.0.1:${port} /api/health）`);
}

/** 停止后端子进程（SIGTERM → 1.5s 后 SIGKILL） */
function stopBackend(): void {
  if (!backend || backend.exitCode !== null) return;
  backendStopped = true;
  backend.kill('SIGTERM');
  const proc = backend;
  setTimeout(() => {
    if (proc.exitCode === null) proc.kill('SIGKILL');
  }, 1500);
}

/** 窗口/托盘图标：打包与开发形态均相对 main.js 解析 ../icons/icon.png */
function resolveWindowIcon(): string | undefined {
  const iconPath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../icons/icon.png');
  return fs.existsSync(iconPath) ? iconPath : undefined;
}

let trayActive = false;

function createTray(iconPath: string): Tray {
  if (process.platform !== 'darwin') return new Tray(iconPath);
  const svg = [
    '<svg xmlns="http://www.w3.org/2000/svg" width="36" height="36" viewBox="0 0 36 36">',
    '<path fill="none" stroke="#000" stroke-width="3" stroke-linejoin="round" d="M18 4 33 32H3z"/>',
    '</svg>',
  ].join('');
  let image = nativeImage.createFromDataURL(`data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}`);
  let template = true;
  if (image.isEmpty()) {
    image = nativeImage.createFromPath(iconPath);
    template = false;
  } else {
    image.setTemplateImage(true);
  }
  return new Tray(template ? image : image);
}

function createWindow(): BrowserWindow {
  const icon = resolveWindowIcon();
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 960,
    minHeight: 640,
    title: 'delta-py',
    ...(icon ? { icon } : {}),
    backgroundColor: '#101014',
    webPreferences: {
      preload: path.join(path.dirname(fileURLToPath(import.meta.url)), 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });
  // 外链交给系统浏览器，避免窗口被导航劫持
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('http://127.0.0.1') || url.startsWith('http://localhost')) return { action: 'allow' };
    void shell.openExternal(url);
    return { action: 'deny' };
  });
  // 渲染进程崩溃：原生弹窗（不静默），用户确认后重载
  win.webContents.on('render-process-gone', (_e, details) => {
    fatalDialog('delta-py — 页面崩溃', `渲染进程异常退出（reason=${details.reason}），应用即将关闭。`);
    app.quit();
  });
  return win;
}

function setupMenu(): void {
  const template: Electron.MenuItemConstructorOptions[] = [
    {
      label: 'delta-py',
      submenu: [
        { role: 'about' },
        { type: 'separator' },
        { role: 'hide' },
        { role: 'hideOthers' },
        { role: 'unhide' },
        { type: 'separator' },
        { role: 'quit' },
      ],
    },
    { label: '编辑', submenu: [{ role: 'undo' }, { role: 'redo' }, { type: 'separator' }, { role: 'cut' }, { role: 'copy' }, { role: 'paste' }, { role: 'selectAll' }] },
    { label: '视图', submenu: [{ role: 'reload' }, { role: 'forceReload' }, { role: 'toggleDevTools' }, { type: 'separator' }, { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' }, { type: 'separator' }, { role: 'togglefullscreen' }] },
    { label: '窗口', submenu: [{ role: 'minimize' }, { role: 'zoom' }, { role: 'close' }] },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

/** 单实例二次启动：聚焦已有窗口 */
app.on('second-instance', () => {
  const [win] = BrowserWindow.getAllWindows();
  if (win) {
    if (win.isMinimized()) win.restore();
    win.focus();
  }
});

app.whenReady().then(async () => {
  // 目录选择 IPC（preload 桥接，通道固定）
  ipcMain.handle('dialog:pick-directory', async () => {
    const [win] = BrowserWindow.getAllWindows();
    const result = await dialog.showOpenDialog(win!, {
      properties: ['openDirectory', 'createDirectory'],
      message: '选择项目根目录',
    });
    if (result.canceled || result.filePaths.length === 0) return null;
    return result.filePaths[0]!;
  });

  setupMenu();
  try {
    backendPort = await startBackend();
    await waitBackendReady(backendPort);
  } catch (e) {
    fatalDialog('delta-py — 后端启动失败', `后端未就绪：${(e as Error).message}`);
    app.quit();
    return;
  }

  const icon = resolveWindowIcon();
  if (icon) {
    const tray = createTray(icon);
    tray.setToolTip('delta-py');
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: '打开控制台', click: () => BrowserWindow.getAllWindows()[0]?.show() },
        { type: 'separator' },
        { label: '退出', click: () => app.quit() },
      ]),
    );
    trayActive = true;
  }

  const win = createWindow();
  void win.loadURL(`http://127.0.0.1:${backendPort}/`);

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) void win.loadURL(`http://127.0.0.1:${backendPort}/`);
  });
});

// macOS 关窗驻留托盘；无托盘形态直接退出
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin' || !trayActive) app.quit();
});

app.on('before-quit', stopBackend);
app.on('will-quit', stopBackend);
process.on('exit', () => stopBackend());
