#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use std::{
    fs::{self, File, OpenOptions},
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc, Mutex,
    },
    time::{Duration, Instant},
};
mod transport;
use serde_json::{json, Value};
use tauri::{Emitter, Manager};
use tokio::sync::watch;
use transport::{clamp_timeout_ms, make_nova_error, Router, StreamSink, PROTOCOL_V2};

#[derive(Clone, Debug)]
enum HelloState {
    Pending,
    Ready(Value),
    Closed(String),
}

#[cfg(windows)]
mod win_job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    type Handle = *mut c_void;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x2000;

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    #[derive(Default)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    extern "system" {
        fn CreateJobObjectW(lp_job_attributes: *mut c_void, lp_name: *const u16) -> Handle;
        fn SetInformationJobObject(
            h_job: Handle,
            job_object_information_class: u32,
            lp_job_object_information: *const c_void,
            cb_job_object_information_length: u32,
        ) -> i32;
        fn AssignProcessToJobObject(h_job: Handle, h_process: Handle) -> i32;
        fn CloseHandle(h_object: Handle) -> i32;
    }

    pub struct JobGuard(Handle);
    unsafe impl Send for JobGuard {}
    unsafe impl Sync for JobGuard {}

    impl JobGuard {
        pub fn attach(child: &Child) -> Option<Self> {
            unsafe {
                let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
                if job.is_null() {
                    return None;
                }
                let mut info = JobObjectExtendedLimitInformation::default();
                info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok_set = SetInformationJobObject(
                    job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    (&info as *const JobObjectExtendedLimitInformation).cast::<c_void>(),
                    std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
                );
                if ok_set == 0 {
                    CloseHandle(job);
                    return None;
                }
                let ok_assign = AssignProcessToJobObject(job, child.as_raw_handle());
                if ok_assign == 0 {
                    CloseHandle(job);
                    return None;
                }
                Some(Self(job))
            }
        }
    }

    impl Drop for JobGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    CloseHandle(self.0);
                }
                self.0 = std::ptr::null_mut();
            }
        }
    }
}

const STDIN_QUEUE_CAPACITY: usize = 256;
const SHUTDOWN_GRACE_PERIOD: Duration = Duration::from_secs(10);

enum WriterCmd {
    Control(String),
    Request {
        wire_id: String,
        deadline: Instant,
        line: String,
    },
    Shutdown,
}

#[derive(Clone)]
struct StdinWriter {
    tx: mpsc::SyncSender<WriterCmd>,
    shutdown_requested: Arc<AtomicBool>,
    router: Arc<Router>,
}

impl StdinWriter {
    fn spawn(input: ChildStdin, router: Arc<Router>) -> Self {
        Self::spawn_with_writer(input, router)
    }

    fn spawn_with_writer<W: Write + Send + 'static>(mut input: W, router: Arc<Router>) -> Self {
        let (tx, rx) = mpsc::sync_channel::<WriterCmd>(STDIN_QUEUE_CAPACITY);
        let shutdown_requested = Arc::new(AtomicBool::new(false));
        let flag = Arc::clone(&shutdown_requested);
        let router_clone = Arc::clone(&router);
        let _ = std::thread::Builder::new()
            .name("nova-bridge-stdin".into())
            .spawn(move || {
                let send_shutdown = |pipe: &mut W| {
                    let frame = json!({"v": PROTOCOL_V2, "kind": "shutdown"}).to_string();
                    let _ = writeln!(pipe, "{frame}").and_then(|_| pipe.flush());
                };
                while let Ok(cmd) = rx.recv() {
                    if flag.load(Ordering::SeqCst) {
                        send_shutdown(&mut input);
                        return;
                    }
                    let line = match cmd {
                        WriterCmd::Control(line) => line,
                        WriterCmd::Request {
                            wire_id,
                            deadline,
                            line,
                        } => {
                            if !router_clone.begin_send(&wire_id, deadline) {
                                continue;
                            }
                            line
                        }
                        WriterCmd::Shutdown => {
                            send_shutdown(&mut input);
                            return;
                        }
                    };
                    if let Err(error) = writeln!(input, "{line}").and_then(|_| input.flush()) {
                        router_clone.fail(format!("Python 写入失败：{error}"));
                        return;
                    }
                }
            });
        Self {
            tx,
            shutdown_requested,
            router,
        }
    }

    fn enqueue(&self, cmd: WriterCmd) -> Result<(), Value> {
        if self.shutdown_requested.load(Ordering::SeqCst) {
            return Err(make_nova_error(
                "bridge/transport_closed",
                "NOVA 桌面正在关闭。",
                false,
            ));
        }
        match self.tx.try_send(cmd) {
            Ok(()) => Ok(()),
            Err(mpsc::TrySendError::Full(_)) => Err(make_nova_error(
                "bridge/timeout",
                "Python 写入管道阻塞，后端可能无响应。",
                true,
            )),
            Err(mpsc::TrySendError::Disconnected(_)) => {
                Err(self.router.fail("Python 写入通道已关闭。".into()))
            }
        }
    }

    fn send_control(&self, frame: &Value) -> Result<(), Value> {
        self.enqueue(WriterCmd::Control(frame.to_string()))
    }

    fn send_request(&self, wire_id: String, deadline: Instant, frame: &Value) -> Result<(), Value> {
        self.enqueue(WriterCmd::Request {
            wire_id,
            deadline,
            line: frame.to_string(),
        })
    }

    fn send_cancel(&self, wire_id: &str, reason: &str) {
        if self.shutdown_requested.load(Ordering::SeqCst) {
            return;
        }
        let frame = json!({
            "v": PROTOCOL_V2,
            "kind": "cancel",
            "id": wire_id,
            "reason": reason,
        });
        let _ = self.tx.try_send(WriterCmd::Control(frame.to_string()));
    }

    fn request_shutdown(&self) {
        self.shutdown_requested.store(true, Ordering::SeqCst);
        let _ = self.tx.try_send(WriterCmd::Shutdown);
    }
}

struct BridgeProcess {
    child: Child,
    #[cfg(windows)]
    _job: Option<win_job::JobGuard>,
}

struct Bridge {
    process: Option<BridgeProcess>,
    writer: StdinWriter,
    router: Arc<Router>,
    hello_rx: watch::Receiver<HelloState>,
}

#[derive(Default)]
struct DesktopState {
    bridge: Mutex<Option<Bridge>>,
    closing: AtomicBool,
    stopped: AtomicBool,
}

impl DesktopState {
    fn begin_shutdown(&self) -> bool {
        !self.closing.swap(true, Ordering::SeqCst)
    }
    fn accepts_requests(&self) -> bool {
        !self.closing.load(Ordering::SeqCst)
    }
    fn exit_ready(&self) -> bool {
        self.stopped.load(Ordering::SeqCst)
    }
}

type BridgeState = Arc<DesktopState>;
const STDERR_LOG_MAX_BYTES: u64 = 2 * 1024 * 1024;

#[derive(Debug, PartialEq)]
enum StdoutPacket {
    Empty,
    Noise(String),
    HomeLocked,
    HelloAck(Value),
    Event(Value),
    Stream(Value),
    Response(Value),
}

fn classify_stdout_line(line: &str) -> StdoutPacket {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return StdoutPacket::Empty;
    }
    match serde_json::from_str::<Value>(trimmed) {
        Ok(packet) if packet.is_object() => {
            if packet.get("v").and_then(Value::as_u64) == Some(PROTOCOL_V2) {
                match packet.get("kind").and_then(Value::as_str) {
                    Some("startup_error") if packet["code"] == "home_locked" => StdoutPacket::HomeLocked,
                    Some("hello_ack") => StdoutPacket::HelloAck(packet),
                    Some("event" | "resync_required") => StdoutPacket::Event(packet),
                    Some("stream_chunk" | "stream_end") => StdoutPacket::Stream(packet),
                    Some("res") => StdoutPacket::Response(packet),
                    _ => StdoutPacket::Noise(trimmed.to_owned()),
                }
            } else {
                StdoutPacket::Noise(trimmed.to_owned())
            }
        }
        _ => StdoutPacket::Noise(trimmed.to_owned()),
    }
}

fn resolve_nova_root(
    env_root: Option<PathBuf>,
    exe_dir: Option<PathBuf>,
    manifest_dir: &Path,
) -> Result<PathBuf, String> {
    if let Some(root) = env_root {
        if root.join("src/nova/desktop.py").is_file() {
            return Ok(root);
        }
        return Err(format!("NOVA_ROOT 未指向 NOVA 源码目录：{}", root.display()));
    }
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(dir) = exe_dir {
        let mut cur = Some(dir.as_path());
        for _ in 0..5 {
            if let Some(p) = cur {
                candidates.push(p.to_path_buf());
                candidates.push(p.join("nova"));
                cur = p.parent();
            }
        }
    }
    candidates.push(manifest_dir.join("../.."));
    for candidate in &candidates {
        if candidate.join("src/nova/desktop.py").is_file() {
            return Ok(candidate.clone());
        }
    }
    Err("未找到 NOVA 源码目录（src/nova/desktop.py），请设置环境变量 NOVA_ROOT。".into())
}

fn open_stderr_log(path: &Path, max_bytes: u64) -> Option<File> {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(meta) = fs::metadata(path) {
        if meta.len() >= max_bytes {
            let rotated = PathBuf::from(format!("{}.1", path.display()));
            let _ = fs::remove_file(&rotated);
            let _ = fs::rename(path, &rotated);
        }
    }
    OpenOptions::new().create(true).append(true).open(path).ok()
}

fn append_log_line(
    log_file: &Arc<Mutex<Option<File>>>,
    line: &str,
) {
    if let Ok(mut guard) = log_file.lock() {
        if let Some(file) = guard.as_mut() {
            let _ = writeln!(file, "{line}");
            let _ = file.flush();
        }
    }
}

impl Bridge {
    fn start(app: tauri::AppHandle) -> Result<Self, Value> {
        let state = app.state::<Result<paths::DesktopPaths, String>>();
        let paths = state
            .inner()
            .as_ref()
            .map_err(|code| make_nova_error("bridge/transport_closed", code.clone(), false))?;
        let mut command = portable::python();
        command
            .env("PYTHONIOENCODING", "utf-8")
            .args(["-u", "-m", "nova.desktop"]);
        paths.configure(&mut command);
        if portable::slot().is_some() {
            command.env_remove("PYTHONPATH");
        }
        if let Some(path) = std::env::var_os("NOVA_CONFIG_DIR") {
            command.arg("--config-dir").arg(path);
        }
        if std::env::var_os("NOVA_DESKTOP_DEMO").is_some() {
            command.arg("--desktop-demo");
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }
        let log_path = paths.stderr_log();
        let log_file = Arc::new(Mutex::new(open_stderr_log(&log_path, STDERR_LOG_MAX_BYTES)));
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| {
                append_log_line(&log_file, &format!("无法启动 Python：{e}"));
                make_nova_error("bridge/transport_closed", "startup/python", false)
            })?;
        #[cfg(windows)]
        let job_guard = win_job::JobGuard::attach(&child);
        let input = child
            .stdin
            .take()
            .ok_or_else(|| make_nova_error("bridge/transport_closed", "Missing stdin", false))?;
        let output = BufReader::new(
            child
                .stdout
                .take()
                .ok_or_else(|| make_nova_error("bridge/transport_closed", "Missing stdout", false))?,
        );
        if let Some(stderr) = child.stderr.take() {
            let err_log = log_file.clone();
            std::thread::spawn(move || {
                for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                    #[cfg(debug_assertions)]
                    eprintln!("[nova-py] {line}");
                    append_log_line(&err_log, &line);
                }
            });
        }

        let router = Arc::new(Router::default());
        let writer = StdinWriter::spawn(input, Arc::clone(&router));
        let (hello_tx, hello_rx) = watch::channel(HelloState::Pending);

        // Send nova-bridge-2 hello handshake immediately so Python locks into v2 mode before any req.
        let hello = json!({
            "v": PROTOCOL_V2,
            "kind": "hello",
            "client": "desktop-tauri",
            "client_version": env!("CARGO_PKG_VERSION"),
            "surface": "desktop",
            "capabilities": ["stream", "cancel"],
        });
        writer.send_control(&hello)?;

        let reader = router.clone();
        let out_log = log_file.clone();
        std::thread::spawn(move || {
            let emit_closed = |reason: String| {
                let err = reader.fail(reason.clone());
                let _ = hello_tx.send(HelloState::Closed(reason.clone()));
                let _ = app.emit(
                    "nova-bridge-event",
                    json!({
                        "v": PROTOCOL_V2,
                        "kind": "bridge_closed",
                        "fatal": true,
                        "reason": reason,
                        "error": err,
                    }),
                );
            };
            let mut ready = false;
            for line in output.lines() {
                let raw = match line {
                    Ok(text) => text,
                    Err(error) => {
                        emit_closed(format!("Python 输出读取错误：{error}"));
                        return;
                    }
                };
                let outcome = match classify_stdout_line(&raw) {
                    StdoutPacket::Empty => Ok(()),
                    StdoutPacket::Noise(noise) => {
                        append_log_line(&out_log, &format!("[stdout-noise] {noise}"));
                        Ok(())
                    }
                    StdoutPacket::HomeLocked => {
                        if !ready {
                            emit_closed("startup/home_locked".into());
                            return;
                        }
                        Ok(())
                    }
                    StdoutPacket::HelloAck(packet) => {
                        if !ready {
                            portable::acknowledge();
                        }
                        ready = true;
                        let _ = hello_tx.send(HelloState::Ready(packet.clone()));
                        let _ = app.emit("nova-bridge-event", packet);
                        Ok(())
                    }
                    StdoutPacket::Event(packet) => {
                        if let Err(error) = app.emit("nova-bridge-event", packet) {
                            append_log_line(&out_log, &format!("[emit-warn] {error}"));
                        }
                        Ok(())
                    }
                    StdoutPacket::Stream(packet) => reader.route_stream(packet),
                    StdoutPacket::Response(packet) => reader.route_res(packet),
                };
                if let Err(error) = outcome {
                    emit_closed(format!("Python 协议错误：{error}"));
                    return;
                }
            }
            // Do not forward arbitrary stderr or local paths to the webview.
            emit_closed(if ready { "Python 服务已退出" } else { "startup/backend" }.into());
        });
        Ok(Self {
            process: Some(BridgeProcess {
                child,
                #[cfg(windows)]
                _job: job_guard,
            }),
            writer,
            router,
            hello_rx,
        })
    }

    fn write_request(&self, wire_id: String, deadline: Instant, frame: &Value) -> Result<(), Value> {
        self.writer.send_request(wire_id, deadline, frame)
    }

    fn shutdown_with_deadline(&mut self, deadline: Instant) {
        let Some(mut proc_handle) = self.process.take() else {
            return;
        };
        self.router.fail("NOVA 桌面正在关闭。".into());
        // Non-blocking shutdown signal: total grace budget is enforced even if stdin pipe is full.
        self.writer.request_shutdown();
        while Instant::now() < deadline {
            if !matches!(proc_handle.child.try_wait(), Ok(None)) {
                return;
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            std::thread::sleep(remaining.min(Duration::from_millis(50)));
        }
        let _ = proc_handle.child.kill();
        let _ = proc_handle.child.wait();
    }
}

impl Drop for Bridge {
    fn drop(&mut self) {
        self.shutdown_with_deadline(Instant::now() + SHUTDOWN_GRACE_PERIOD);
    }
}

fn ensure_bridge<'a>(
    guard: &'a mut Option<Bridge>,
    state: &DesktopState,
    app: &tauri::AppHandle,
) -> Result<&'a mut Bridge, Value> {
    if !state.accepts_requests() {
        return Err(make_nova_error("bridge/transport_closed", "NOVA 桌面正在关闭。", false));
    }
    if guard.is_none() {
        *guard = Some(Bridge::start(app.clone())?);
    }
    Ok(guard.as_mut().unwrap())
}

#[tauri::command]
async fn bridge_hello(
    state: tauri::State<'_, BridgeState>,
    app: tauri::AppHandle,
) -> Result<Value, Value> {
    let state = state.inner().clone();
    let mut rx = {
        let mut guard = state
            .bridge
            .lock()
            .map_err(|e| make_nova_error("bridge/internal", e.to_string(), false))?;
        let bridge = ensure_bridge(&mut guard, &state, &app)?;
        bridge.hello_rx.clone()
    };
    let wait_res = tokio::time::timeout(
        Duration::from_secs(10),
        rx.wait_for(|s| !matches!(s, HelloState::Pending)),
    )
    .await;
    match wait_res {
        Ok(Ok(guard)) => match &*guard {
            HelloState::Ready(ack) => Ok(ack.clone()),
            HelloState::Closed(reason) => Err(make_nova_error(
                "bridge/transport_closed",
                reason.clone(),
                false,
            )),
            HelloState::Pending => Err(make_nova_error("bridge/timeout", "Python 桥接握手超时。", true)),
        },
        Ok(Err(_)) => Err(make_nova_error(
            "bridge/transport_closed",
            "Python 桥接通道在握手完成前已关闭。",
            false,
        )),
        Err(_) => Err(make_nova_error("bridge/timeout", "Python 桥接握手超时。", true)),
    }
}

#[tauri::command]
async fn bridge_call(
    id: Option<String>,
    op: String,
    args: Option<Value>,
    timeout_ms: Option<u64>,
    idempotency_key: Option<String>,
    state: tauri::State<'_, BridgeState>,
    app: tauri::AppHandle,
) -> Result<Value, Value> {
    let state = state.inner().clone();
    let timeout = clamp_timeout_ms(timeout_ms);
    let deadline = Instant::now() + timeout;
    let (router, writer, wire_id, rx) = {
        let mut guard = state
            .bridge
            .lock()
            .map_err(|e| make_nova_error("bridge/internal", e.to_string(), false))?;
        let bridge = ensure_bridge(&mut guard, &state, &app)?;
        let (req, rx) = bridge.router.register_unary(id)?;
        let mut frame = json!({
            "v": PROTOCOL_V2,
            "kind": "req",
            "id": req.wire_id,
            "op": op,
            "args": args.unwrap_or_else(|| json!({})),
            "timeout_ms": timeout.as_millis() as u64,
        });
        if let Some(idem) = idempotency_key.filter(|s| !s.is_empty()) {
            frame["idempotency_key"] = json!(idem);
        }
        if let Err(err) = bridge.write_request(req.wire_id.clone(), deadline, &frame) {
            bridge.router.remove_unary(&req.wire_id);
            return Err(err);
        }
        (bridge.router.clone(), bridge.writer.clone(), req.wire_id, rx)
    }; // Never hold bridge mutex across .await!

    match router.wait_unary(&wire_id, rx, timeout).await {
        Ok(val) => Ok(val),
        Err((err, should_cancel)) => {
            if should_cancel {
                writer.send_cancel(&wire_id, "timeout");
            }
            Err(err)
        }
    }
}

#[tauri::command]
async fn bridge_stream(
    id: Option<String>,
    op: String,
    args: Option<Value>,
    timeout_ms: Option<u64>,
    on_frame: tauri::ipc::Channel<Value>,
    state: tauri::State<'_, BridgeState>,
    app: tauri::AppHandle,
) -> Result<String, Value> {
    let state = state.inner().clone();
    let timeout = clamp_timeout_ms(timeout_ms);
    let deadline = Instant::now() + timeout;
    let (router, writer, req) = {
        let mut guard = state
            .bridge
            .lock()
            .map_err(|e| make_nova_error("bridge/internal", e.to_string(), false))?;
        let bridge = ensure_bridge(&mut guard, &state, &app)?;
        let req = bridge
            .router
            .register_stream(id, StreamSink::Tauri(on_frame))?;
        let frame = json!({
            "v": PROTOCOL_V2,
            "kind": "req",
            "id": req.wire_id,
            "op": op,
            "args": args.unwrap_or_else(|| json!({})),
            "timeout_ms": timeout.as_millis() as u64,
        });
        if let Err(err) = bridge.write_request(req.wire_id.clone(), deadline, &frame) {
            bridge.router.remove_stream(&req.wire_id);
            return Err(err);
        }
        (bridge.router.clone(), bridge.writer.clone(), req)
    };
    router.spawn_stream_timeout(req.wire_id, timeout, move |wid, was_sent| {
        if was_sent {
            writer.send_cancel(wid, "timeout");
        }
    });
    Ok(req.client_id)
}

#[tauri::command]
async fn bridge_cancel(
    id: String,
    reason: Option<String>,
    state: tauri::State<'_, BridgeState>,
) -> Result<(), String> {
    let handles = {
        let guard = state.bridge.lock().map_err(|e| e.to_string())?;
        guard
            .as_ref()
            .map(|bridge| (bridge.router.clone(), bridge.writer.clone()))
    };
    if let Some((router, writer)) = handles {
        if let Some(wire_id) = router.cancel(&id) {
            let why = reason.as_deref().unwrap_or("client_cancelled");
            writer.send_cancel(&wire_id, why);
        }
    }
    Ok(())
}

#[tauri::command]
async fn pick_images() -> Vec<String> {
    rfd::AsyncFileDialog::new()
        .set_title("选择文件或图片")
        .add_filter("所有文件", &["*"])
        .add_filter(
            "常用图片、文档与代码",
            &[
                "png", "jpg", "jpeg", "gif", "webp", "pdf", "docx", "xlsx", "pptx", "md",
                "markdown", "csv", "tsv", "txt", "log", "json", "jsonl", "ndjson", "yaml", "yml",
                "xml", "html", "htm", "toml", "ini", "cfg", "conf", "sql", "css", "scss", "diff",
                "patch", "py", "js", "jsx", "mjs", "cjs", "ts", "tsx", "rs", "go", "java", "kt",
                "c", "cc", "cpp", "h", "hpp", "cs", "rb", "php", "sh", "bash", "zsh", "ps1", "bat",
                "cmd", "zip", "parquet", "sqlite", "db",
            ],
        )
        .add_filter("图片", &["png", "jpg", "jpeg", "gif", "webp"])
        .add_filter(
            "文档与办公",
            &[
                "pdf", "docx", "xlsx", "pptx", "md", "markdown", "csv", "tsv", "txt", "log",
                "json", "jsonl", "yaml", "yml",
            ],
        )
        .add_filter(
            "代码与配置",
            &[
                "py", "js", "jsx", "mjs", "cjs", "ts", "tsx", "rs", "go", "java", "kt", "c", "cc",
                "cpp", "h", "hpp", "cs", "rb", "php", "html", "htm", "xml", "css", "scss", "sql",
                "toml", "ini", "cfg", "conf", "sh", "bash", "zsh", "ps1", "bat", "cmd", "diff",
                "patch",
            ],
        )
        .pick_files()
        .await
        .unwrap_or_default()
        .into_iter()
        .map(|file| file.path().to_string_lossy().into_owned())
        .collect()
}

#[tauri::command]
async fn pick_workspace(
    window: tauri::WebviewWindow,
    initial: Option<String>,
) -> Result<Option<String>, String> {
    let mut dialog = rfd::AsyncFileDialog::new()
        .set_title("选择工作文件夹")
        .set_parent(&window);
    if let Some(path) = initial.filter(|path| std::path::Path::new(path).is_dir()) {
        dialog = dialog.set_directory(path);
    }
    Ok(dialog
        .pick_folder()
        .await
        .map(|folder| folder.path().to_string_lossy().into_owned()))
}
mod window_layout;

fn stop_bridge(app: &tauri::AppHandle, code: i32) {
    let state = app.state::<BridgeState>().inner().clone();
    if !state.begin_shutdown() {
        return;
    }
    // Count total shutdown budget immediately from the close request, independent of pipe writes.
    let deadline = Instant::now() + SHUTDOWN_GRACE_PERIOD;
    let app = app.clone();
    std::thread::spawn(move || {
        // Keep the UI event loop pumping while Python settles cancellation and storage.
        let bridge = state.bridge.lock().ok().and_then(|mut guard| guard.take());
        if let Some(mut bridge) = bridge {
            bridge.shutdown_with_deadline(deadline);
        }
        state.stopped.store(true, Ordering::SeqCst);
        app.exit(code);
    });
}

mod artifact_preview;
mod font_store;
mod paths;
mod portable;
#[cfg(windows)]
mod instance;

fn main() {
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--portable-version")) {
        println!("nova-portable-1:{}", env!("CARGO_PKG_VERSION"));
        return;
    }
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf));
    let paths = if let Some(slot) = portable::slot() {
        Ok(slot.parent().unwrap().parent().unwrap().to_path_buf())
    } else {
        resolve_nova_root(
            std::env::var_os("NOVA_ROOT").map(PathBuf::from),
            exe_dir,
            Path::new(env!("CARGO_MANIFEST_DIR")),
        )
    }
    .map_err(|_| String::from("startup/root"))
    .and_then(|root| {
        paths::DesktopPaths::resolve(&root, std::env::var_os("NOVA_DATA_DIR").map(PathBuf::from))
            .map_err(|_| String::from("startup/data"))
    });
    #[cfg(windows)]
    let instance = match &paths {
        Ok(paths) => match instance::claim(&paths.data) {
            Ok(None) => return,
            Ok(event) => event,
            Err(_) => None, // HomeLock remains authoritative if Windows IPC is unavailable.
        },
        Err(_) => None,
    };
    let builder = artifact_preview::register(tauri::Builder::default());
    // Surface invalid paths via bridge_hello; never serve fonts from a fallback directory.
    let builder = match &paths {
        Ok(paths) => font_store::register(builder, &paths.data),
        Err(_) => builder,
    };
    builder
        .manage(paths)
        .setup(move |app| {
            window_layout::show_main(app);
            #[cfg(windows)]
            if let Some(event) = instance {
                instance::listen(app.handle().clone(), event);
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                stop_bridge(window.app_handle(), 0);
            }
            if matches!(
                event,
                tauri::WindowEvent::ScaleFactorChanged { .. } | tauri::WindowEvent::Focused(true)
            ) {
                if let Some(webview) = window.app_handle().get_webview_window(window.label()) {
                    window_layout::fit(&webview, false);
                }
            }
        })
        .manage(Arc::new(DesktopState::default()))
        .invoke_handler(tauri::generate_handler![
            portable::desktop_update,
            bridge_hello,
            bridge_call,
            bridge_stream,
            bridge_cancel,
            pick_workspace,
            pick_images,
            artifact_preview::publish_preview
        ])
        .build(tauri::generate_context!())
        .expect("NOVA desktop startup failed")
        .run(|app, event| {
            if let tauri::RunEvent::ExitRequested { api, code, .. } = event {
                if !app.state::<BridgeState>().exit_ready() {
                    api.prevent_exit();
                    stop_bridge(app, code.unwrap_or(0));
                }
            }
        });
}

#[cfg(test)]
mod lifecycle_tests {
    use super::*;

    #[test]
    fn shutdown_blocks_new_requests_before_exit_is_allowed() {
        let state = DesktopState::default();
        assert!(state.accepts_requests());
        assert!(!state.exit_ready());
        assert!(state.begin_shutdown());
        assert!(!state.accepts_requests());
        assert!(!state.exit_ready());
        assert!(!state.begin_shutdown());
        state.stopped.store(true, Ordering::SeqCst);
        assert!(state.exit_ready());
        assert!(!state.accepts_requests());
        assert!(!state.begin_shutdown());
    }

    #[test]
    fn concurrent_close_requests_start_only_one_cleanup() {
        let state = Arc::new(DesktopState::default());
        let workers: Vec<_> = (0..16)
            .map(|_| {
                let state = state.clone();
                std::thread::spawn(move || state.begin_shutdown())
            })
            .collect();
        let count = workers
            .into_iter()
            .map(|worker| usize::from(worker.join().unwrap()))
            .sum::<usize>();
        assert_eq!(count, 1);
        assert!(!state.accepts_requests());
        assert!(!state.exit_ready());
    }

    #[test]
    fn stdout_classifier_handles_v2_frames_and_noise() {
        assert_eq!(classify_stdout_line("   "), StdoutPacket::Empty);
        assert!(matches!(
            classify_stdout_line("[W:onnxruntime:Default] CUDA init ok"),
            StdoutPacket::Noise(_)
        ));
        assert!(matches!(
            classify_stdout_line("12345"),
            StdoutPacket::Noise(_)
        ));
        let startup = json!({"v": 2, "kind": "startup_error", "code": "home_locked"});
        assert_eq!(classify_stdout_line(&startup.to_string()), StdoutPacket::HomeLocked);
        assert!(matches!(classify_stdout_line(r#"{"v":2,"kind":"startup_error","code":"unknown"}"#), StdoutPacket::Noise(_)));
        let ack = json!({"v": 2, "kind": "hello_ack", "epoch": "e1", "seq": 0}).to_string();
        assert!(matches!(classify_stdout_line(&ack), StdoutPacket::HelloAck(_)));
        let event_line = json!({"v": 2, "kind": "event", "topic": "models", "event": "updated", "payload": {}}).to_string();
        assert!(matches!(classify_stdout_line(&event_line), StdoutPacket::Event(_)));
        let chunk_line = json!({"v": 2, "kind": "stream_chunk", "id": "s-1", "chunk_seq": 1, "data": {}}).to_string();
        assert!(matches!(classify_stdout_line(&chunk_line), StdoutPacket::Stream(_)));
        let resp_line = json!({"v": 2, "kind": "res", "id": "req-1", "ok": true, "result": {}}).to_string();
        assert!(matches!(classify_stdout_line(&resp_line), StdoutPacket::Response(_)));
        let legacy_line = json!({"protocol": "nova-desktop-1", "type": "event", "session": "s1"}).to_string();
        assert!(matches!(classify_stdout_line(&legacy_line), StdoutPacket::Noise(_)));
    }

    #[test]
    fn resolve_nova_root_discovers_portable_ancestor_and_validates_env() {
        let tmp = std::env::temp_dir().join(format!("nova-root-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(tmp.join("src/nova")).unwrap();
        fs::write(tmp.join("src/nova/desktop.py"), "# stub\n").unwrap();
        let nested_exe_dir = tmp.join("desktop/src-tauri/target/release");
        fs::create_dir_all(&nested_exe_dir).unwrap();

        let found = resolve_nova_root(None, Some(nested_exe_dir), Path::new("/nonexistent")).unwrap();
        assert_eq!(found, tmp);
        assert!(resolve_nova_root(Some(tmp.join("missing")), None, Path::new("/nonexistent")).is_err());

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn stderr_log_rotates_when_exceeding_max_bytes() {
        let tmp = std::env::temp_dir().join(format!("nova-log-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let log = tmp.join("runtime/desktop-stderr.log");
        {
            let mut f = open_stderr_log(&log, 16).unwrap();
            writeln!(f, "0123456789abcdef012345").unwrap();
        }
        {
            let mut f = open_stderr_log(&log, 16).unwrap();
            writeln!(f, "fresh").unwrap();
        }
        let rotated = PathBuf::from(format!("{}.1", log.display()));
        assert!(rotated.is_file());
        assert!(fs::read_to_string(&log).unwrap().contains("fresh"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn shutdown_enforces_deadline_even_when_stdin_pipe_write_is_blocked() {
        #[cfg(windows)]
        let mut cmd = {
            use std::os::windows::process::CommandExt;
            let mut c = std::process::Command::new("cmd");
            c.args(["/C", "ping -n 30 127.0.0.1 >nul"]);
            c.creation_flags(0x08000000);
            c
        };
        #[cfg(not(windows))]
        let mut cmd = {
            let mut c = std::process::Command::new("sleep");
            c.arg("30");
            c
        };

        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn sleeping child");
        #[cfg(windows)]
        let job_guard = win_job::JobGuard::attach(&child);
        let stdin = child.stdin.take().expect("piped stdin");
        let router = Arc::new(Router::default());
        let writer = StdinWriter::spawn(stdin, Arc::clone(&router));
        let (_hello_tx, hello_rx) = watch::channel(HelloState::Pending);

        let mut bridge = Bridge {
            process: Some(BridgeProcess {
                child,
                #[cfg(windows)]
                _job: job_guard,
            }),
            writer,
            router: Arc::clone(&router),
            hello_rx,
        };

        // Enqueue a 256 KiB payload exceeding the OS anonymous pipe buffer while the child never reads stdin.
        let big_payload = "x".repeat(256 * 1024);
        let write_start = Instant::now();
        bridge
            .writer
            .send_control(&json!({"v": PROTOCOL_V2, "kind": "req", "id": "big-1", "op": "noop", "args": {"blob": big_payload}}))
            .expect("non-blocking enqueue must succeed immediately");
        assert!(
            write_start.elapsed() < Duration::from_millis(250),
            "write_control must not block on a full OS pipe"
        );

        // Give the writer thread a moment to enter the blocking OS WriteFile call.
        std::thread::sleep(Duration::from_millis(50));

        // Total shutdown budget must still terminate the child promptly instead of hanging on pipe write.
        let close_start = Instant::now();
        bridge.shutdown_with_deadline(close_start + Duration::from_millis(250));
        let close_elapsed = close_start.elapsed();
        assert!(
            close_elapsed < Duration::from_secs(3),
            "shutdown hung behind blocked stdin pipe ({close_elapsed:?})"
        );
        assert!(bridge.process.is_none());
        assert!(router.register_unary(None).is_err());
    }

    #[test]
    fn queued_expired_and_cancelled_requests_are_dropped_when_blocked_pipe_recovers() {
        use std::sync::Condvar;

        struct GatedPipe {
            gate: Arc<(Mutex<(bool, bool)>, Condvar)>, // (first_entered, released)
            out: Arc<Mutex<Vec<u8>>>,
            blocked_once: bool,
        }

        impl Write for GatedPipe {
            fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
                if !self.blocked_once {
                    self.blocked_once = true;
                    let (lock, cv) = &*self.gate;
                    let mut state = lock.lock().unwrap();
                    state.0 = true;
                    cv.notify_all();
                    while !state.1 {
                        state = cv.wait(state).unwrap();
                    }
                }
                self.out.lock().unwrap().extend_from_slice(buf);
                Ok(buf.len())
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }

        tauri::async_runtime::block_on(async {
            let gate = Arc::new((Mutex::new((false, false)), Condvar::new()));
            let out = Arc::new(Mutex::new(Vec::<u8>::new()));
            let router = Arc::new(Router::default());
            let writer = StdinWriter::spawn_with_writer(
                GatedPipe {
                    gate: Arc::clone(&gate),
                    out: Arc::clone(&out),
                    blocked_once: false,
                },
                Arc::clone(&router),
            );

            // 1) Block the writer thread inside write #1 (simulating a full OS pipe while Python is paused).
            let (b_req, _b_rx) = router.register_unary(Some("blocker-1".into())).unwrap();
            writer
                .send_request(
                    b_req.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": b_req.wire_id, "op": "sessions.list", "args": {}}),
                )
                .unwrap();
            {
                let (lock, cv) = &*gate;
                let mut state = lock.lock().unwrap();
                while !state.0 {
                    state = cv.wait(state).unwrap();
                }
            }

            // 2) Enqueue an expiring sessions.create (times out via wait_unary while pipe is blocked).
            let (exp_req, exp_rx) = router.register_unary(Some("create-expired".into())).unwrap();
            writer
                .send_request(
                    exp_req.wire_id.clone(),
                    Instant::now() + Duration::from_millis(30),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": exp_req.wire_id, "op": "sessions.create", "args": {}}),
                )
                .unwrap();

            // 3) Enqueue another expiring sessions.create whose deadline passes before wait_unary wakes.
            let (race_req, race_rx) = router.register_unary(Some("create-expired-race".into())).unwrap();
            writer
                .send_request(
                    race_req.wire_id.clone(),
                    Instant::now() + Duration::from_millis(30),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": race_req.wire_id, "op": "sessions.create", "args": {}}),
                )
                .unwrap();

            // 4) Enqueue a cancelled sessions.create and cancel it while still queued in Rust.
            let (can_req, can_rx) = router.register_unary(Some("create-cancelled".into())).unwrap();
            writer
                .send_request(
                    can_req.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": can_req.wire_id, "op": "sessions.create", "args": {}}),
                )
                .unwrap();
            assert_eq!(
                router.cancel(&can_req.client_id),
                None,
                "unsent cancel must intercept locally without remote cancel"
            );
            let (can_err, _) = router.wait_unary(&can_req.wire_id, can_rx, Duration::from_secs(1)).await.unwrap_err();
            assert_eq!(can_err["code"], "bridge/cancelled");

            // 4b) Reuse the cancelled request ID for a brand-new sessions.list while the stale write is still queued.
            let (reused_can_req, reused_can_rx) =
                router.register_unary(Some("create-cancelled".into())).unwrap();
            writer
                .send_request(
                    reused_can_req.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": reused_can_req.wire_id, "op": "sessions.list", "args": {}}),
                )
                .unwrap();

            // 5) Enqueue a still-valid request that must still be written once the pipe recovers.
            let (ok_req, _ok_rx) = router.register_unary(Some("create-valid".into())).unwrap();
            writer
                .send_request(
                    ok_req.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": ok_req.wire_id, "op": "sessions.create", "args": {}}),
                )
                .unwrap();

            // Wait for create-expired to time out while the pipe is still blocked.
            let (exp_err, exp_should_cancel) = router
                .wait_unary(&exp_req.wire_id, exp_rx, Duration::from_millis(40))
                .await
                .unwrap_err();
            assert_eq!(exp_err["code"], "bridge/timeout");
            assert!(!exp_should_cancel, "unsent timed-out request must not queue a redundant cancel frame");

            // 2b) Reuse the timed-out request ID for a fresh sessions.list with a 5s budget while stale expired item is still queued.
            let (reused_exp_req, reused_exp_rx) =
                router.register_unary(Some("create-expired".into())).unwrap();
            writer
                .send_request(
                    reused_exp_req.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": reused_exp_req.wire_id, "op": "sessions.list", "args": {}}),
                )
                .unwrap();

            // Ensure create-expired-race is also past its deadline before unblocking.
            tokio::time::sleep(Duration::from_millis(30)).await;

            // Unblock pipe #1 and let writer drain remaining frames.
            {
                let (lock, cv) = &*gate;
                let mut state = lock.lock().unwrap();
                state.1 = true;
                cv.notify_all();
            }

            // create-expired-race must receive bridge/timeout directly from writer's begin_send check.
            let (race_err, race_should_cancel) = router
                .wait_unary(&race_req.wire_id, race_rx, Duration::from_secs(1))
                .await
                .unwrap_err();
            assert_eq!(race_err["code"], "bridge/timeout");
            assert!(!race_should_cancel);

            // Wait briefly for the final queued request (reused_exp_req) to flush, then inspect every written frame.
            let deadline = Instant::now() + Duration::from_secs(2);
            loop {
                let text = String::from_utf8_lossy(&out.lock().unwrap()).into_owned();
                if text.contains(&reused_exp_req.wire_id) || Instant::now() >= deadline {
                    break;
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            writer.request_shutdown();

            let raw = String::from_utf8_lossy(&out.lock().unwrap()).into_owned();
            let frames: Vec<Value> = raw
                .lines()
                .filter(|line| !line.trim().is_empty())
                .map(|line| serde_json::from_str(line).unwrap())
                .collect();
            let sent_reqs: Vec<(&str, &str)> = frames
                .iter()
                .filter(|f| f["kind"] == "req")
                .filter_map(|f| Some((f["id"].as_str()?, f["op"].as_str()?)))
                .collect();
            assert_eq!(
                sent_reqs,
                vec![
                    (b_req.wire_id.as_str(), "sessions.list"),
                    (reused_can_req.wire_id.as_str(), "sessions.list"),
                    (ok_req.wire_id.as_str(), "sessions.create"),
                    (reused_exp_req.wire_id.as_str(), "sessions.list"),
                ]
            );
            assert!(
                frames.iter().all(|f| f["kind"] != "cancel"),
                "no cancel frame should be emitted for intercepted unsent requests: {frames:?}"
            );

            // Both reused-ID requests must still be live in Router (neither stolen nor prematurely timed out),
            // and stale late replies for old wire_ids must be discarded.
            router
                .route_res(json!({"v": PROTOCOL_V2, "kind": "res", "id": can_req.wire_id, "ok": true, "result": ["stale-can"]}))
                .unwrap();
            router
                .route_res(json!({"v": PROTOCOL_V2, "kind": "res", "id": exp_req.wire_id, "ok": true, "result": ["stale-exp"]}))
                .unwrap();
            router
                .route_res(json!({"v": PROTOCOL_V2, "kind": "res", "id": reused_can_req.wire_id, "ok": true, "result": ["s-a"]}))
                .unwrap();
            router
                .route_res(json!({"v": PROTOCOL_V2, "kind": "res", "id": reused_exp_req.wire_id, "ok": true, "result": ["s-b"]}))
                .unwrap();
            assert_eq!(
                router
                    .wait_unary(&reused_can_req.wire_id, reused_can_rx, Duration::from_secs(1))
                    .await
                    .unwrap(),
                json!(["s-a"])
            );
            assert_eq!(
                router
                    .wait_unary(&reused_exp_req.wire_id, reused_exp_rx, Duration::from_secs(1))
                    .await
                    .unwrap(),
                json!(["s-b"])
            );
        });
    }

    #[test]
    fn sent_timeout_and_reused_client_id_isolates_wire_frames_and_late_replies() {
        struct CapturePipe(Arc<Mutex<Vec<u8>>>);
        impl Write for CapturePipe {
            fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
                self.0.lock().unwrap().extend_from_slice(buf);
                Ok(buf.len())
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }

        tauri::async_runtime::block_on(async {
            let out = Arc::new(Mutex::new(Vec::<u8>::new()));
            let router = Arc::new(Router::default());
            let writer = StdinWriter::spawn_with_writer(CapturePipe(Arc::clone(&out)), Arc::clone(&router));

            // 1) Send sessions.create with external ID "tail" and let it reach the pipe before timing out.
            let (first, first_rx) = router.register_unary(Some("tail".into())).unwrap();
            writer
                .send_request(
                    first.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": first.wire_id, "op": "sessions.create", "args": {}}),
                )
                .unwrap();
            let wait_deadline = Instant::now() + Duration::from_secs(2);
            loop {
                let text = String::from_utf8_lossy(&out.lock().unwrap()).into_owned();
                if text.contains(&first.wire_id) || Instant::now() >= wait_deadline {
                    break;
                }
                std::thread::sleep(Duration::from_millis(5));
            }

            let (err, should_cancel) = router
                .wait_unary(&first.wire_id, first_rx, Duration::from_millis(10))
                .await
                .unwrap_err();
            assert_eq!(err["code"], "bridge/timeout");
            assert!(should_cancel);
            writer.send_cancel(&first.wire_id, "timeout");

            // 2) Reuse external ID "tail" for a fresh sessions.list.
            let (second, second_rx) = router.register_unary(Some("tail".into())).unwrap();
            assert_ne!(first.wire_id, second.wire_id);
            writer
                .send_request(
                    second.wire_id.clone(),
                    Instant::now() + Duration::from_secs(5),
                    &json!({"v": PROTOCOL_V2, "kind": "req", "id": second.wire_id, "op": "sessions.list", "args": {}}),
                )
                .unwrap();
            let wait_deadline = Instant::now() + Duration::from_secs(2);
            loop {
                let text = String::from_utf8_lossy(&out.lock().unwrap()).into_owned();
                if text.contains(&second.wire_id) || Instant::now() >= wait_deadline {
                    break;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
            writer.request_shutdown();

            // Verify wire frames: create uses first.wire_id, cancel targets first.wire_id, list uses second.wire_id.
            let raw = String::from_utf8_lossy(&out.lock().unwrap()).into_owned();
            let frames: Vec<Value> = raw
                .lines()
                .filter(|line| !line.trim().is_empty())
                .map(|line| serde_json::from_str(line).unwrap())
                .collect();
            let summary: Vec<(&str, &str)> = frames
                .iter()
                .filter(|f| matches!(f["kind"].as_str(), Some("req" | "cancel")))
                .filter_map(|f| Some((f["kind"].as_str()?, f["id"].as_str()?)))
                .collect();
            assert_eq!(
                summary,
                vec![
                    ("req", first.wire_id.as_str()),
                    ("cancel", first.wire_id.as_str()),
                    ("req", second.wire_id.as_str()),
                ]
            );

            // 3) Python resumes and returns late create result for first.wire_id before list result for second.wire_id.
            router
                .route_res(json!({"v": PROTOCOL_V2, "kind": "res", "id": first.wire_id, "ok": true, "result": {"session": {"id": "s-new"}}}))
                .unwrap();
            router
                .route_res(json!({"v": PROTOCOL_V2, "kind": "res", "id": second.wire_id, "ok": true, "result": {"sessions": [{"id": "s-new"}]}}))
                .unwrap();
            assert_eq!(
                router
                    .wait_unary(&second.wire_id, second_rx, Duration::from_secs(1))
                    .await
                    .unwrap(),
                json!({"sessions": [{"id": "s-new"}]})
            );
        });
    }
}
