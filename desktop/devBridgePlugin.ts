/**
 * Vite dev-only middleware bridging browser preview requests to a real local
 * `python -m nova.desktop` subprocess over the canonical `nova-bridge-2` JSONL stdio protocol.
 *
 * - Runs ONLY during `vite serve` (`apply: 'serve'`); never included in production bundles.
 * - Spawns Python lazily on the first `/__nova_dev_bridge/*` request, so `tauri dev`
 *   (which runs inside WebView2 and uses Rust's DesktopStdioTransport) never starts a duplicate bridge.
 * - Defaults to an isolated temporary `NOVA_DATA_DIR` + `--desktop-demo` so browser preview
 *   never locks or mutates live desktop data unless the developer explicitly opts in via env vars:
 *     - `NOVA_PYTHON`: Python executable (default: `python`)
 *     - `NOVA_DEV_DATA_DIR` / `NOVA_DATA_DIR`: persistent data dir override
 *     - `NOVA_DEV_CONFIG_DIR` / `NOVA_CONFIG_DIR`: config dir override
 *     - `NOVA_DEV_LIVE=1`: omit `--desktop-demo` and run against live models/providers
 */
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import fs from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import type { Plugin, ViteDevServer } from 'vite';

const PREFIX = '/__nova_dev_bridge';
const MAX_BODY_BYTES = 32 * 1024 * 1024;
const CALL_DEFAULT_TIMEOUT_MS = 30_000;

function seedDemoConfigDir(configDir: string): void {
  fs.mkdirSync(configDir, { recursive: true });
  const channelsPath = path.join(configDir, 'channels.toml');
  const modelsPath = path.join(configDir, 'models.toml');
  const settingsPath = path.join(configDir, 'settings.toml');
  if (!fs.existsSync(channelsPath)) {
    fs.writeFileSync(
      channelsPath,
      [
        '[channels.demo_openai]',
        'base_url = "https://demo-openai.example.invalid/v1"',
        'api_key = "sk-demo-openai-preview"',
        '',
        '[channels.demo_anthropic]',
        'base_url = "https://demo-anthropic.example.invalid"',
        'api_key = "sk-demo-anthropic-preview"',
        '',
      ].join('\n'),
      'utf8',
    );
  }
  if (!fs.existsSync(modelsPath)) {
    fs.writeFileSync(
      modelsPath,
      [
        '[defaults]',
        'context_window = 128000',
        'max_tokens = 8192',
        '',
        '[models.demo-main]',
        'channel = "demo_openai"',
        'model_id = "gpt-demo-main"',
        'protocol = "oai_chat"',
        'vision = true',
        '',
        '[models.demo-main.reasoning]',
        'options = ["medium", "high", "max"]',
        'default = "medium"',
        '',
        '[models.demo-fast]',
        'channel = "demo_openai"',
        'model_id = "gpt-demo-mini"',
        'protocol = "oai_chat"',
        '',
        '[models.demo-claude]',
        'channel = "demo_anthropic"',
        'model_id = "claude-demo-sonnet"',
        'protocol = "anthropic_messages"',
        'vision = true',
        '',
      ].join('\n'),
      'utf8',
    );
  }
  if (!fs.existsSync(settingsPath)) {
    fs.writeFileSync(
      settingsPath,
      [
        'session_models = ["demo-main", "demo-fast", "demo-claude"]',
        '',
        '[selection]',
        'main = "demo-main"',
        'compaction = "demo-fast"',
        '',
      ].join('\n'),
      'utf8',
    );
  }
}

interface PendingCall {
  resolve: (frame: Record<string, unknown>) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout> | null;
}

interface ActiveStream {
  res: ServerResponse;
  ended: boolean;
}

function isLoopbackAddress(addr: string | undefined): boolean {
  if (!addr) return false;
  return addr === '127.0.0.1' || addr === '::1' || addr === '::ffff:127.0.0.1';
}

function makeNovaError(code: string, message: string, retryable = false) {
  return { code, message, retryable };
}

function writeJson(res: ServerResponse, status: number, body: unknown): void {
  if (res.writableEnded) return;
  const payload = JSON.stringify(body);
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.end(payload);
}

function readJsonBody(req: IncomingMessage): Promise<Record<string, unknown>> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    req.on('data', (chunk: Buffer) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        reject(new Error('request_body_too_large'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      try {
        const raw = Buffer.concat(chunks).toString('utf8').trim();
        const parsed = raw ? JSON.parse(raw) : {};
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          reject(new Error('invalid_json_object'));
          return;
        }
        resolve(parsed as Record<string, unknown>);
      } catch (err) {
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    });
    req.on('error', reject);
  });
}

class PythonBridgeProcess {
  private readonly repoRoot: string;
  private child: ChildProcessWithoutNullStreams | null = null;
  private tempDataDir: string | null = null;
  private startPromise: Promise<Record<string, unknown>> | null = null;
  private helloAck: Record<string, unknown> | null = null;
  private closedReason: string | null = null;
  private stderrTail: string[] = [];
  private readonly pendingCalls = new Map<string, PendingCall>();
  private readonly activeStreams = new Map<string, ActiveStream>();
  private readonly sseClients = new Set<ServerResponse>();
  private keepAliveTimer: ReturnType<typeof setInterval> | null = null;
  private shutdownPromise: Promise<void> | null = null;

  constructor(repoRoot: string) {
    this.repoRoot = repoRoot;
  }

  private writeFrame(frame: Record<string, unknown>): void {
    if (!this.child || this.child.stdin.destroyed || !this.child.stdin.writable) {
      throw new Error(this.closedReason || 'bridge_stdin_closed');
    }
    this.child.stdin.write(`${JSON.stringify(frame)}\n`);
  }

  private broadcastSse(frame: Record<string, unknown>): void {
    const line = `data: ${JSON.stringify(frame)}\n\n`;
    for (const res of Array.from(this.sseClients)) {
      if (res.writableEnded) {
        this.sseClients.delete(res);
        continue;
      }
      try {
        res.write(line);
      } catch {
        this.sseClients.delete(res);
      }
    }
  }

  private failAll(reason: string): void {
    if (this.closedReason) return;
    this.closedReason = reason;
    const errPayload = makeNovaError('bridge/transport_closed', reason, false);

    for (const [id, pending] of this.pendingCalls.entries()) {
      if (pending.timer) clearTimeout(pending.timer);
      pending.resolve({ v: 2, kind: 'res', id, ok: false, error: errPayload });
    }
    this.pendingCalls.clear();

    for (const [id, stream] of this.activeStreams.entries()) {
      if (!stream.ended && !stream.res.writableEnded) {
        stream.ended = true;
        try {
          stream.res.write(`data: ${JSON.stringify({ v: 2, kind: 'stream_end', id, ok: false, error: errPayload })}\n\n`);
          stream.res.end();
        } catch {
          // Ignore client disconnect errors.
        }
      }
    }
    this.activeStreams.clear();

    this.broadcastSse({
      v: 2,
      kind: 'bridge_closed',
      fatal: true,
      reason,
      error: errPayload,
    });
  }

  private ensureKeepAlive(): void {
    if (this.keepAliveTimer) return;
    this.keepAliveTimer = setInterval(() => {
      for (const res of Array.from(this.sseClients)) {
        if (res.writableEnded) {
          this.sseClients.delete(res);
          continue;
        }
        try {
          res.write(': keepalive\n\n');
        } catch {
          this.sseClients.delete(res);
        }
      }
    }, 20_000);
    this.keepAliveTimer.unref?.();
  }

  async ensureStarted(): Promise<Record<string, unknown>> {
    if (this.helloAck && !this.closedReason) {
      return this.helloAck;
    }
    if (this.startPromise) {
      return this.startPromise;
    }

    this.closedReason = null;
    this.helloAck = null;
    this.stderrTail = [];

    this.startPromise = new Promise<Record<string, unknown>>((resolve, reject) => {
      const pythonBin = process.env.NOVA_PYTHON || 'python';
      const explicitDataDir = process.env.NOVA_DEV_DATA_DIR || process.env.NOVA_DATA_DIR;
      let dataDir = explicitDataDir;
      if (!dataDir) {
        this.tempDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nova-dev-bridge-'));
        dataDir = this.tempDataDir;
      }

      const env: NodeJS.ProcessEnv = {
        ...process.env,
        PYTHONUNBUFFERED: '1',
        PYTHONIOENCODING: 'utf-8',
        NOVA_DATA_DIR: dataDir,
      };
      const explicitConfigDir = process.env.NOVA_DEV_CONFIG_DIR || process.env.NOVA_CONFIG_DIR;
      if (explicitConfigDir) {
        env.NOVA_CONFIG_DIR = explicitConfigDir;
      } else if (this.tempDataDir) {
        seedDemoConfigDir(path.join(this.tempDataDir, 'config'));
      }

      const srcDir = path.join(this.repoRoot, 'src');
      env.PYTHONPATH = env.PYTHONPATH ? `${srcDir}${path.delimiter}${env.PYTHONPATH}` : srcDir;

      const pyArgs = ['-m', 'nova.desktop'];
      if (explicitConfigDir) {
        pyArgs.push('--config-dir', explicitConfigDir);
      }
      const liveMode = process.env.NOVA_DEV_LIVE === '1' || process.env.NOVA_DEV_LIVE === 'true';
      if (!liveMode) {
        pyArgs.push('--desktop-demo');
      }

      const child = spawn(pythonBin, pyArgs, {
        cwd: this.repoRoot,
        env,
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      });
      this.child = child;
      this.ensureKeepAlive();

      let settled = false;
      const finishStartErr = (msg: string) => {
        if (!settled) {
          settled = true;
          this.startPromise = null;
          reject(new Error(msg));
        }
        this.failAll(msg);
      };

      const startTimer = setTimeout(() => {
        finishStartErr('Python 桥接启动握手超时（15s）');
        try {
          child.kill();
        } catch {
          // Ignore kill errors.
        }
      }, 15_000);

      const stderrRl = readline.createInterface({ input: child.stderr });
      stderrRl.on('line', line => {
        this.stderrTail.push(line);
        if (this.stderrTail.length > 40) this.stderrTail.shift();
        if (process.env.NOVA_DEV_BRIDGE_LOG === '1') {
          console.error(`[nova-dev-bridge:py] ${line}`);
        }
      });

      const stdoutRl = readline.createInterface({ input: child.stdout });
      stdoutRl.on('line', line => {
        const trimmed = line.trim();
        if (!trimmed) return;
        let frame: Record<string, unknown>;
        try {
          const parsed = JSON.parse(trimmed);
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return;
          frame = parsed as Record<string, unknown>;
        } catch {
          return;
        }
        if (frame.v !== 2 || typeof frame.kind !== 'string') return;

        if (frame.kind === 'hello_ack') {
          this.helloAck = frame;
          if (!settled) {
            settled = true;
            clearTimeout(startTimer);
            resolve(frame);
          }
          this.broadcastSse(frame);
          return;
        }

        if (frame.kind === 'event' || frame.kind === 'resync_required') {
          this.broadcastSse(frame);
          return;
        }

        if (frame.kind === 'res' && typeof frame.id === 'string') {
          const pending = this.pendingCalls.get(frame.id);
          if (pending) {
            this.pendingCalls.delete(frame.id);
            if (pending.timer) clearTimeout(pending.timer);
            pending.resolve(frame);
          }
          return;
        }

        if ((frame.kind === 'stream_chunk' || frame.kind === 'stream_end') && typeof frame.id === 'string') {
          const stream = this.activeStreams.get(frame.id);
          if (!stream || stream.ended) return;
          if (!stream.res.writableEnded) {
            try {
              stream.res.write(`data: ${JSON.stringify(frame)}\n\n`);
            } catch {
              stream.ended = true;
              this.activeStreams.delete(frame.id);
              return;
            }
          }
          if (frame.kind === 'stream_end') {
            stream.ended = true;
            this.activeStreams.delete(frame.id);
            if (!stream.res.writableEnded) stream.res.end();
          }
        }
      });

      child.on('error', err => {
        clearTimeout(startTimer);
        finishStartErr(`无法启动 Python 桥接 (${pythonBin}): ${err.message}`);
      });

      child.on('exit', (code, signal) => {
        clearTimeout(startTimer);
        this.child = null;
        const tail = this.stderrTail.slice(-6).join(' | ');
        const detail = tail ? ` (${tail})` : '';
        const reason = `Python 桥接已退出 (code=${code ?? 'null'}, signal=${signal ?? 'null'})${detail}`;
        this.startPromise = null;
        finishStartErr(reason);
      });

      try {
        this.writeFrame({
          v: 2,
          kind: 'hello',
          client: 'vite-dev-bridge',
          client_version: 'dev',
          surface: 'desktop',
          capabilities: ['stream', 'cancel'],
        });
      } catch (err) {
        clearTimeout(startTimer);
        finishStartErr(err instanceof Error ? err.message : String(err));
      }
    });

    return this.startPromise;
  }

  async call(payload: {
    id: string;
    op: string;
    args: Record<string, unknown>;
    timeoutMs: number | null;
    idempotencyKey: string | null;
  }): Promise<Record<string, unknown>> {
    await this.ensureStarted();
    const timeoutMs =
      typeof payload.timeoutMs === 'number' && Number.isFinite(payload.timeoutMs) && payload.timeoutMs > 0
        ? payload.timeoutMs
        : CALL_DEFAULT_TIMEOUT_MS;

    return new Promise<Record<string, unknown>>(resolve => {
      const timer = setTimeout(() => {
        const pending = this.pendingCalls.get(payload.id);
        if (!pending) return;
        this.pendingCalls.delete(payload.id);
        this.cancel(payload.id, 'timeout');
        resolve({
          v: 2,
          kind: 'res',
          id: payload.id,
          ok: false,
          error: makeNovaError('bridge/timeout', `操作 ${payload.op} 超时（${timeoutMs}ms）`, true),
        });
      }, timeoutMs + 2_000);

      this.pendingCalls.set(payload.id, {
        resolve,
        reject: err =>
          resolve({
            v: 2,
            kind: 'res',
            id: payload.id,
            ok: false,
            error: makeNovaError('bridge/transport_closed', err.message, false),
          }),
        timer,
      });

      try {
        const frame: Record<string, unknown> = {
          v: 2,
          kind: 'req',
          id: payload.id,
          op: payload.op,
          args: payload.args ?? {},
        };
        if (payload.timeoutMs !== null && payload.timeoutMs !== undefined) {
          frame.timeout_ms = payload.timeoutMs;
        }
        if (payload.idempotencyKey) {
          frame.idempotency_key = payload.idempotencyKey;
        }
        this.writeFrame(frame);
      } catch (err) {
        clearTimeout(timer);
        this.pendingCalls.delete(payload.id);
        resolve({
          v: 2,
          kind: 'res',
          id: payload.id,
          ok: false,
          error: makeNovaError('bridge/transport_closed', err instanceof Error ? err.message : String(err), false),
        });
      }
    });
  }

  async openStream(
    payload: { id: string; op: string; args: Record<string, unknown>; timeoutMs: number | null },
    req: IncomingMessage,
    res: ServerResponse,
  ): Promise<void> {
    await this.ensureStarted();
    res.statusCode = 200;
    res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache, no-transform');
    res.setHeader('Connection', 'keep-alive');
    res.flushHeaders?.();

    const state: ActiveStream = { res, ended: false };
    this.activeStreams.set(payload.id, state);

    req.on('close', () => {
      if (!state.ended) {
        state.ended = true;
        this.activeStreams.delete(payload.id);
        this.cancel(payload.id, 'client_disconnected');
      }
    });

    try {
      const frame: Record<string, unknown> = {
        v: 2,
        kind: 'req',
        id: payload.id,
        op: payload.op,
        args: payload.args ?? {},
      };
      if (payload.timeoutMs !== null && payload.timeoutMs !== undefined) {
        frame.timeout_ms = payload.timeoutMs;
      }
      this.writeFrame(frame);
    } catch (err) {
      state.ended = true;
      this.activeStreams.delete(payload.id);
      const errFrame = {
        v: 2,
        kind: 'stream_end',
        id: payload.id,
        ok: false,
        error: makeNovaError('bridge/transport_closed', err instanceof Error ? err.message : String(err), false),
      };
      res.write(`data: ${JSON.stringify(errFrame)}\n\n`);
      res.end();
    }
  }

  cancel(id: string, reason = 'user_aborted'): void {
    if (!id || !this.child || this.closedReason) return;
    try {
      this.writeFrame({ v: 2, kind: 'cancel', id, reason });
    } catch {
      // Ignore write failures when already closing.
    }
  }

  async attachEvents(req: IncomingMessage, res: ServerResponse): Promise<void> {
    res.statusCode = 200;
    res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache, no-transform');
    res.setHeader('Connection', 'keep-alive');
    res.flushHeaders?.();

    this.sseClients.add(res);
    req.on('close', () => {
      this.sseClients.delete(res);
    });

    try {
      const ack = await this.ensureStarted();
      if (!res.writableEnded) {
        res.write(`data: ${JSON.stringify(ack)}\n\n`);
      }
    } catch (err) {
      if (!res.writableEnded) {
        const msg = err instanceof Error ? err.message : String(err);
        res.write(
          `data: ${JSON.stringify({
            v: 2,
            kind: 'bridge_closed',
            fatal: true,
            reason: msg,
            error: makeNovaError('bridge/transport_closed', msg, false),
          })}\n\n`,
        );
      }
    }
  }

  shutdownSyncBestEffort(): void {
    if (this.keepAliveTimer) {
      clearInterval(this.keepAliveTimer);
      this.keepAliveTimer = null;
    }
    const child = this.child;
    this.child = null;
    if (child) {
      try {
        child.kill();
      } catch {
        // Ignore kill errors during process exit.
      }
    }
    const tempDir = this.tempDataDir;
    this.tempDataDir = null;
    if (tempDir) {
      try {
        fs.rmSync(tempDir, { recursive: true, force: true });
      } catch {
        // Best-effort sync cleanup on abrupt process exit.
      }
    }
  }

  async shutdown(): Promise<void> {
    if (this.shutdownPromise) return this.shutdownPromise;
    this.shutdownPromise = this.performShutdown();
    return this.shutdownPromise;
  }

  private async performShutdown(): Promise<void> {
    if (this.keepAliveTimer) {
      clearInterval(this.keepAliveTimer);
      this.keepAliveTimer = null;
    }
    for (const res of Array.from(this.sseClients)) {
      try {
        res.end();
      } catch {
        // Ignore close errors.
      }
    }
    this.sseClients.clear();

    for (const stream of Array.from(this.activeStreams.values())) {
      stream.ended = true;
      try {
        if (!stream.res.writableEnded) stream.res.end();
      } catch {
        // Ignore stream close errors.
      }
    }
    this.activeStreams.clear();

    const child = this.child;
    this.child = null;
    if (child) {
      const waitForExit =
        child.exitCode !== null || child.signalCode !== null
          ? Promise.resolve()
          : new Promise<void>(resolve => {
              let settled = false;
              const done = () => {
                if (settled) return;
                settled = true;
                clearTimeout(killTimer);
                clearTimeout(hardTimer);
                resolve();
              };
              const killTimer = setTimeout(() => {
                try {
                  child.kill();
                } catch {
                  // Ignore kill errors.
                }
              }, 1500);
              const hardTimer = setTimeout(done, 3000);
              child.once('exit', done);
            });
      try {
        if (!child.stdin.destroyed && child.stdin.writable) {
          child.stdin.write('{"v":2,"kind":"shutdown"}\n');
          child.stdin.end();
        }
      } catch {
        // Ignore stdin errors.
      }
      await waitForExit;
    }

    const tempDir = this.tempDataDir;
    this.tempDataDir = null;
    if (tempDir) {
      for (let attempt = 0; attempt < 10; attempt += 1) {
        try {
          fs.rmSync(tempDir, { recursive: true, force: true });
        } catch {
          // Windows SQLite handles may take a few milliseconds to release after child exit.
        }
        if (!fs.existsSync(tempDir)) break;
        await new Promise(resolve => setTimeout(resolve, 50));
      }
    }
  }
}

export function novaDevBridgePlugin(repoRoot: string): Plugin {
  let bridge: PythonBridgeProcess | null = null;

  const getBridge = () => {
    if (!bridge) {
      bridge = new PythonBridgeProcess(repoRoot);
    }
    return bridge;
  };

  return {
    name: 'nova-dev-bridge',
    apply: 'serve',
    configureServer(server: ViteDevServer) {
      let shutdownPromise: Promise<void> | null = null;
      const shutdownBridge = (): Promise<void> => {
        if (!shutdownPromise) {
          const current = bridge;
          bridge = null;
          shutdownPromise = current ? current.shutdown() : Promise.resolve();
        }
        return shutdownPromise;
      };
      const onSignal = () => {
        void shutdownBridge();
      };
      const onExit = () => {
        bridge?.shutdownSyncBestEffort();
        bridge = null;
      };
      const origClose = server.close.bind(server);
      server.close = async () => {
        server.httpServer?.off('close', onSignal);
        process.off('SIGINT', onSignal);
        process.off('SIGTERM', onSignal);
        process.off('exit', onExit);
        try {
          await origClose();
        } finally {
          await shutdownBridge();
        }
      };
      server.httpServer?.once('close', onSignal);
      process.once('SIGINT', onSignal);
      process.once('SIGTERM', onSignal);
      process.once('exit', onExit);

      server.middlewares.use((req, res, next) => {
        const rawUrl = req.url || '';
        const pathname = rawUrl.split('?', 1)[0];
        if (!pathname.startsWith(PREFIX)) {
          next();
          return;
        }
        if (!isLoopbackAddress(req.socket.remoteAddress)) {
          writeJson(res, 403, { error: makeNovaError('bridge/access_denied', 'Dev bridge only allows loopback clients') });
          return;
        }

        const sub = pathname.slice(PREFIX.length);

        if (req.method === 'GET' && sub === '/hello') {
          void getBridge()
            .ensureStarted()
            .then(ack => writeJson(res, 200, ack))
            .catch(err =>
              writeJson(res, 503, {
                error: makeNovaError('bridge/transport_closed', err instanceof Error ? err.message : String(err), false),
              }),
            );
          return;
        }

        if (req.method === 'GET' && sub === '/events') {
          void getBridge().attachEvents(req, res);
          return;
        }

        if (req.method === 'POST' && sub === '/call') {
          void readJsonBody(req)
            .then(body =>
              getBridge().call({
                id: String(body.id || ''),
                op: String(body.op || ''),
                args: (body.args && typeof body.args === 'object' ? body.args : {}) as Record<string, unknown>,
                timeoutMs: typeof body.timeoutMs === 'number' ? body.timeoutMs : null,
                idempotencyKey: typeof body.idempotencyKey === 'string' ? body.idempotencyKey : null,
              }),
            )
            .then(frame => writeJson(res, 200, frame))
            .catch(err =>
              writeJson(res, 400, {
                ok: false,
                error: makeNovaError('bridge/invalid_args', err instanceof Error ? err.message : String(err), false),
              }),
            );
          return;
        }

        if (req.method === 'POST' && sub === '/stream') {
          void readJsonBody(req)
            .then(body =>
              getBridge().openStream(
                {
                  id: String(body.id || ''),
                  op: String(body.op || ''),
                  args: (body.args && typeof body.args === 'object' ? body.args : {}) as Record<string, unknown>,
                  timeoutMs: typeof body.timeoutMs === 'number' ? body.timeoutMs : null,
                },
                req,
                res,
              ),
            )
            .catch(err =>
              writeJson(res, 400, {
                ok: false,
                error: makeNovaError('bridge/invalid_args', err instanceof Error ? err.message : String(err), false),
              }),
            );
          return;
        }

        if (req.method === 'POST' && sub === '/cancel') {
          void readJsonBody(req)
            .then(body => {
              getBridge().cancel(String(body.id || ''), String(body.reason || 'user_aborted'));
              res.statusCode = 204;
              res.end();
            })
            .catch(() => {
              res.statusCode = 204;
              res.end();
            });
          return;
        }

        writeJson(res, 404, { error: makeNovaError('bridge/unknown_op', `Unknown dev bridge route: ${sub}`) });
      });
    },
  };
}
