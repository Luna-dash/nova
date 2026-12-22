//! Async nova-bridge-2 frame router. Zero hardcoded op timeouts; std::sync::Mutex is never held across .await.
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tokio::sync::oneshot;
use tokio::task::AbortHandle;

pub const PROTOCOL_V2: u64 = 2;
pub const DEFAULT_TIMEOUT_MS: u64 = 30_000;
pub const MIN_TIMEOUT_MS: u64 = 1_000;
pub const MAX_TIMEOUT_MS: u64 = 300_000;

pub fn clamp_timeout_ms(timeout_ms: Option<u64>) -> Duration {
    let clamped = timeout_ms
        .unwrap_or(DEFAULT_TIMEOUT_MS)
        .clamp(MIN_TIMEOUT_MS, MAX_TIMEOUT_MS);
    Duration::from_millis(clamped)
}

pub fn make_nova_error(code: &str, message: impl Into<String>, retryable: bool) -> Value {
    json!({
        "code": code,
        "message": message.into(),
        "retryable": retryable,
    })
}

pub type UnaryReply = Result<Value, Value>;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RequestId {
    pub client_id: String,
    pub wire_id: String,
}

pub enum StreamSink {
    Tauri(tauri::ipc::Channel<Value>),
    #[cfg(test)]
    Test(tokio::sync::mpsc::UnboundedSender<Value>),
}

impl StreamSink {
    fn send(&self, frame: Value) -> Result<(), ()> {
        match self {
            StreamSink::Tauri(ch) => ch.send(frame).map_err(|_| ()),
            #[cfg(test)]
            StreamSink::Test(tx) => tx.send(frame).map_err(|_| ()),
        }
    }
}

struct UnaryEntry {
    client_id: String,
    tx: oneshot::Sender<UnaryReply>,
    sent: bool,
}

struct StreamEntry {
    client_id: String,
    sink: StreamSink,
    timeout_task: Option<AbortHandle>,
    sent: bool,
}

impl Drop for StreamEntry {
    fn drop(&mut self) {
        if let Some(handle) = self.timeout_task.take() {
            handle.abort();
        }
    }
}

#[derive(Default)]
struct State {
    next: u64,
    next_wire: u64,
    unary: HashMap<String, UnaryEntry>,
    streams: HashMap<String, StreamEntry>,
    client_to_wire: HashMap<String, String>,
    failure: Option<Value>,
}

impl State {
    fn alloc_wire_id(&mut self) -> String {
        self.next_wire += 1;
        format!("w-{}", self.next_wire)
    }

    fn alloc_client_id(&mut self, custom_id: Option<String>, prefix: &str) -> Result<String, Value> {
        match custom_id.filter(|s| !s.is_empty()) {
            Some(id) => {
                if self.client_to_wire.contains_key(&id) {
                    let kind = if prefix == "stream" { "流" } else { "请求" };
                    return Err(make_nova_error(
                        "bridge/duplicate_inflight",
                        format!("重复{kind}编号：{id}"),
                        false,
                    ));
                }
                Ok(id)
            }
            None => loop {
                self.next += 1;
                let candidate = format!("{prefix}-{}", self.next);
                if !self.client_to_wire.contains_key(&candidate) {
                    return Ok(candidate);
                }
            },
        }
    }

    fn remove_unary(&mut self, wire_id: &str) -> Option<UnaryEntry> {
        let entry = self.unary.remove(wire_id)?;
        if self.client_to_wire.get(&entry.client_id).map(String::as_str) == Some(wire_id) {
            self.client_to_wire.remove(&entry.client_id);
        }
        Some(entry)
    }

    fn remove_stream(&mut self, wire_id: &str) -> Option<StreamEntry> {
        let entry = self.streams.remove(wire_id)?;
        if self.client_to_wire.get(&entry.client_id).map(String::as_str) == Some(wire_id) {
            self.client_to_wire.remove(&entry.client_id);
        }
        Some(entry)
    }
}

#[derive(Default)]
pub struct Router {
    state: Mutex<State>,
}

impl Router {
    pub fn register_unary(
        &self,
        custom_id: Option<String>,
    ) -> Result<(RequestId, oneshot::Receiver<UnaryReply>), Value> {
        let mut state = self.state.lock().map_err(|e| make_nova_error("bridge/internal", e.to_string(), false))?;
        if let Some(err) = &state.failure {
            return Err(err.clone());
        }
        let client_id = state.alloc_client_id(custom_id, "req")?;
        let wire_id = state.alloc_wire_id();
        let (tx, rx) = oneshot::channel();
        state.client_to_wire.insert(client_id.clone(), wire_id.clone());
        state.unary.insert(
            wire_id.clone(),
            UnaryEntry {
                client_id: client_id.clone(),
                tx,
                sent: false,
            },
        );
        Ok((RequestId { client_id, wire_id }, rx))
    }

    pub fn register_stream(
        &self,
        custom_id: Option<String>,
        sink: StreamSink,
    ) -> Result<RequestId, Value> {
        let mut state = self.state.lock().map_err(|e| make_nova_error("bridge/internal", e.to_string(), false))?;
        if let Some(err) = &state.failure {
            return Err(err.clone());
        }
        let client_id = state.alloc_client_id(custom_id, "stream")?;
        let wire_id = state.alloc_wire_id();
        state.client_to_wire.insert(client_id.clone(), wire_id.clone());
        state.streams.insert(
            wire_id.clone(),
            StreamEntry {
                client_id: client_id.clone(),
                sink,
                timeout_task: None,
                sent: false,
            },
        );
        Ok(RequestId { client_id, wire_id })
    }

    /// Atomically claim a queued request right before writing it to Python's stdin pipe.
    /// Returns `true` iff `wire_id` is still live, unsent, and before `deadline` (marking `sent = true`).
    /// Because `wire_id` is monotonically unique per registration, stale queue items can never
    /// collide with a newer registration that reused the same external `client_id`.
    pub fn begin_send(&self, wire_id: &str, deadline: Instant) -> bool {
        let mut state = match self.state.lock() {
            Ok(g) => g,
            Err(_) => return false,
        };
        if let Some(entry) = state.unary.get_mut(wire_id) {
            if entry.sent {
                return false;
            }
            if Instant::now() >= deadline {
                if let Some(expired_entry) = state.remove_unary(wire_id) {
                    let _ = expired_entry.tx.send(Err(make_nova_error(
                        "bridge/timeout",
                        "Python 请求超时或连接中断；操作可能已接纳，请先核查会话，不要重复发送。",
                        true,
                    )));
                }
                return false;
            }
            entry.sent = true;
            return true;
        }
        if let Some(entry) = state.streams.get_mut(wire_id) {
            if entry.sent {
                return false;
            }
            if Instant::now() >= deadline {
                if let Some(expired_entry) = state.remove_stream(wire_id) {
                    let _ = expired_entry.sink.send(json!({
                        "v": PROTOCOL_V2,
                        "kind": "stream_end",
                        "id": expired_entry.client_id,
                        "ok": false,
                        "error": make_nova_error(
                            "bridge/timeout",
                            "Python 流式请求超时或连接中断。",
                            true,
                        ),
                    }));
                }
                return false;
            }
            entry.sent = true;
            return true;
        }
        false
    }

    /// Cancel an active stream (always terminating locally) or an unsent unary request by external `client_id`.
    /// Returns `Some(wire_id)` iff the request was already sent to Python and still needs a remote cancel frame.
    pub fn cancel(&self, client_id: &str) -> Option<String> {
        let mut state = match self.state.lock() {
            Ok(g) => g,
            Err(_) => return None,
        };
        let wire_id = state.client_to_wire.get(client_id)?.clone();
        if state.streams.contains_key(&wire_id) {
            if let Some(entry) = state.remove_stream(&wire_id) {
                let _ = entry.sink.send(json!({
                    "v": PROTOCOL_V2,
                    "kind": "stream_end",
                    "id": entry.client_id,
                    "ok": false,
                    "error": make_nova_error("bridge/cancelled", "流式操作已取消", false),
                }));
                return entry.sent.then_some(wire_id);
            }
            return None;
        }
        if let Some(entry) = state.unary.get(&wire_id) {
            if !entry.sent {
                if let Some(unsent) = state.remove_unary(&wire_id) {
                    let _ = unsent.tx.send(Err(make_nova_error(
                        "bridge/cancelled",
                        "操作已取消",
                        false,
                    )));
                }
                return None;
            }
            return Some(wire_id);
        }
        None
    }

    pub fn attach_stream_timeout(&self, wire_id: &str, handle: AbortHandle) {
        if let Ok(mut state) = self.state.lock() {
            if let Some(entry) = state.streams.get_mut(wire_id) {
                if let Some(prev) = entry.timeout_task.replace(handle) {
                    prev.abort();
                }
                return;
            }
        }
        handle.abort();
    }

    pub fn spawn_stream_timeout<F>(self: &Arc<Self>, wire_id: String, timeout: Duration, on_timeout: F)
    where
        F: FnOnce(&str, bool) + Send + 'static,
    {
        let router = Arc::clone(self);
        let wid = wire_id.clone();
        let handle = tokio::spawn(async move {
            tokio::time::sleep(timeout).await;
            if let Some(was_sent) = router.timeout_stream(&wid) {
                on_timeout(&wid, was_sent);
            }
        })
        .abort_handle();
        self.attach_stream_timeout(&wire_id, handle);
    }

    pub fn timeout_stream(&self, wire_id: &str) -> Option<bool> {
        let entry = match self.state.lock() {
            Ok(mut state) => state.remove_stream(wire_id),
            Err(_) => None,
        };
        entry.map(|mut entry| {
            // Caller is the timeout task itself; detach handle so Drop won't abort it mid-callback.
            let _ = entry.timeout_task.take();
            let _ = entry.sink.send(json!({
                "v": PROTOCOL_V2,
                "kind": "stream_end",
                "id": entry.client_id,
                "ok": false,
                "error": make_nova_error(
                    "bridge/timeout",
                    "Python 流式请求超时或连接中断。",
                    true,
                ),
            }));
            entry.sent
        })
    }

    pub fn remove_unary(&self, wire_id: &str) -> bool {
        if let Ok(mut state) = self.state.lock() {
            return state.remove_unary(wire_id).is_some_and(|entry| entry.sent);
        }
        false
    }

    pub fn remove_stream(&self, wire_id: &str) {
        if let Ok(mut state) = self.state.lock() {
            state.remove_stream(wire_id);
        }
    }

    pub fn route_res(&self, frame: Value) -> Result<(), String> {
        if frame.get("v").and_then(Value::as_u64) != Some(PROTOCOL_V2) {
            return Err("Python 桥接协议不兼容，请重启 NOVA。".into());
        }
        let wire_id = frame
            .get("id")
            .and_then(Value::as_str)
            .ok_or("Python 桥接响应缺少请求编号。")?;
        let ok = frame
            .get("ok")
            .and_then(Value::as_bool)
            .ok_or("Python 桥接响应缺少 ok 标志。")?;
        let reply = if ok {
            Ok(frame.get("result").cloned().unwrap_or(Value::Null))
        } else {
            let err = frame.get("error").cloned().unwrap_or_else(|| {
                make_nova_error("bridge/internal", "Python 桥接返回无效错误。", false)
            });
            Err(err)
        };
        if let Some(entry) = self.state.lock().map_err(|e| e.to_string())?.remove_unary(wire_id) {
            let _ = entry.tx.send(reply);
        }
        Ok(())
    }

    pub fn route_stream(&self, mut frame: Value) -> Result<(), String> {
        if frame.get("v").and_then(Value::as_u64) != Some(PROTOCOL_V2) {
            return Err("Python 桥接协议不兼容，请重启 NOVA。".into());
        }
        let wire_id = frame
            .get("id")
            .and_then(Value::as_str)
            .ok_or("Python 流帧缺少请求编号。")?
            .to_owned();
        let is_end = frame.get("kind").and_then(Value::as_str) == Some("stream_end");
        let mut guard = self.state.lock().map_err(|e| e.to_string())?;
        if is_end {
            if let Some(entry) = guard.remove_stream(&wire_id) {
                frame["id"] = Value::String(entry.client_id.clone());
                let _ = entry.sink.send(frame);
            }
        } else if let Some(entry) = guard.streams.get(&wire_id) {
            frame["id"] = Value::String(entry.client_id.clone());
            if entry.sink.send(frame).is_err() {
                guard.remove_stream(&wire_id);
            }
        }
        Ok(())
    }

    pub fn fail(&self, message: String) -> Value {
        let err = make_nova_error("bridge/transport_closed", message, false);
        if let Ok(mut state) = self.state.lock() {
            let stored = state.failure.get_or_insert_with(|| err.clone()).clone();
            state.client_to_wire.clear();
            for (_, entry) in state.unary.drain() {
                let _ = entry.tx.send(Err(stored.clone()));
            }
            for (_, entry) in state.streams.drain() {
                let _ = entry.sink.send(json!({
                    "v": PROTOCOL_V2,
                    "kind": "stream_end",
                    "id": entry.client_id,
                    "ok": false,
                    "error": stored.clone(),
                }));
            }
            return stored;
        }
        err
    }

    pub async fn wait_unary(
        &self,
        wire_id: &str,
        rx: oneshot::Receiver<UnaryReply>,
        timeout: Duration,
    ) -> Result<Value, (Value, bool)> {
        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(Ok(val))) => Ok(val),
            Ok(Ok(Err(err))) => Err((err, false)),
            Ok(Err(_)) => {
                self.remove_unary(wire_id);
                Err((
                    make_nova_error(
                        "bridge/transport_closed",
                        "Python 桥接连接已关闭。",
                        false,
                    ),
                    false,
                ))
            }
            Err(_) => {
                let was_sent = self.remove_unary(wire_id);
                Err((
                    make_nova_error(
                        "bridge/timeout",
                        "Python 请求超时或连接中断；操作可能已接纳，请先核查会话，不要重复发送。",
                        true,
                    ),
                    was_sent,
                ))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn timeout_clamps_bounds() {
        assert_eq!(clamp_timeout_ms(None), Duration::from_millis(30_000));
        assert_eq!(clamp_timeout_ms(Some(100)), Duration::from_millis(1_000));
        assert_eq!(clamp_timeout_ms(Some(90_000)), Duration::from_millis(90_000));
        assert_eq!(clamp_timeout_ms(Some(999_999)), Duration::from_millis(300_000));
    }

    #[test]
    fn out_of_order_and_structured_errors_are_isolated() {
        tauri::async_runtime::block_on(async {
            let router = Router::default();
            let (a, ra) = router.register_unary(None).unwrap();
            let (b, rb) = router.register_unary(None).unwrap();
            router
                .route_res(json!({"v": 2, "kind": "res", "id": b.wire_id, "ok": false, "error": make_nova_error("session/busy", "busy", true)}))
                .unwrap();
            router
                .route_res(json!({"v": 2, "kind": "res", "id": a.wire_id, "ok": true, "result": 42}))
                .unwrap();
            assert_eq!(router.wait_unary(&a.wire_id, ra, Duration::from_secs(1)).await.unwrap(), json!(42));
            let (err, timed_out) = router.wait_unary(&b.wire_id, rb, Duration::from_secs(1)).await.unwrap_err();
            assert!(!timed_out);
            assert_eq!(err["code"], "session/busy");
        });
    }

    #[test]
    fn timeout_signals_cancel_and_discards_late_reply() {
        tauri::async_runtime::block_on(async {
            let router = Router::default();
            let (a, ra) = router.register_unary(None).unwrap();
            assert!(router.begin_send(&a.wire_id, Instant::now() + Duration::from_secs(1)));
            let (err, should_cancel) = router.wait_unary(&a.wire_id, ra, Duration::from_millis(1)).await.unwrap_err();
            assert!(should_cancel);
            assert_eq!(err["code"], "bridge/timeout");

            // An unsent unary request that times out skips sending a redundant remote cancel frame.
            let (u, ru) = router.register_unary(None).unwrap();
            let (u_err, u_should_cancel) = router.wait_unary(&u.wire_id, ru, Duration::from_millis(1)).await.unwrap_err();
            assert!(!u_should_cancel);
            assert_eq!(u_err["code"], "bridge/timeout");
            assert!(!router.begin_send(&u.wire_id, Instant::now() + Duration::from_secs(1)));

            let (b, rb) = router.register_unary(None).unwrap();
            router.route_res(json!({"v": 2, "kind": "res", "id": a.wire_id, "ok": true, "result": "late"})).unwrap();
            router.route_res(json!({"v": 2, "kind": "res", "id": b.wire_id, "ok": true, "result": "next"})).unwrap();
            assert_eq!(router.wait_unary(&b.wire_id, rb, Duration::from_secs(1)).await.unwrap(), json!("next"));
        });
    }

    #[test]
    fn stream_chunks_preserve_order_and_disconnect_terminates_streams() {
        tauri::async_runtime::block_on(async {
            let router = Router::default();
            let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
            let req = router.register_stream(Some("s-1".into()), StreamSink::Test(tx)).unwrap();
            assert_eq!(req.client_id, "s-1");
            router.route_stream(json!({"v": 2, "kind": "stream_chunk", "id": req.wire_id, "chunk_seq": 1, "data": {"n": 1}})).unwrap();
            router.route_stream(json!({"v": 2, "kind": "stream_chunk", "id": req.wire_id, "chunk_seq": 2, "data": {"n": 2}})).unwrap();
            router.fail("exited".into());
            let f1 = rx.recv().await.unwrap();
            let f2 = rx.recv().await.unwrap();
            let f3 = rx.recv().await.unwrap();
            assert_eq!(f1["id"], "s-1");
            assert_eq!(f1["chunk_seq"], 1);
            assert_eq!(f2["id"], "s-1");
            assert_eq!(f2["chunk_seq"], 2);
            assert_eq!(f3["id"], "s-1");
            assert_eq!(f3["kind"], "stream_end");
            assert_eq!(f3["ok"], false);
            assert_eq!(f3["error"]["code"], "bridge/transport_closed");
            assert!(router.register_unary(None).is_err());
        });
    }

    #[test]
    fn stream_host_timeout_fires_once_sends_cancel_and_discards_late_frames() {
        tauri::async_runtime::block_on(async {
            let router = Arc::new(Router::default());
            let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
            let req = router
                .register_stream(Some("s-timeout".into()), StreamSink::Test(tx))
                .unwrap();
            assert!(router.begin_send(&req.wire_id, Instant::now() + Duration::from_secs(1)));

            let cancelled = Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
            let cancelled_cb = Arc::clone(&cancelled);
            router.spawn_stream_timeout(req.wire_id.clone(), Duration::from_millis(30), move |wid, was_sent| {
                if was_sent {
                    cancelled_cb.lock().unwrap().push(wid.to_owned());
                }
            });

            router
                .route_stream(json!({"v": 2, "kind": "stream_chunk", "id": req.wire_id, "chunk_seq": 1, "data": {"n": 1}}))
                .unwrap();

            let f1 = rx.recv().await.unwrap();
            assert_eq!(f1["id"], "s-timeout");
            assert_eq!(f1["kind"], "stream_chunk");
            assert_eq!(f1["chunk_seq"], 1);

            let end = tokio::time::timeout(Duration::from_secs(1), rx.recv())
                .await
                .unwrap()
                .unwrap();
            assert_eq!(end["id"], "s-timeout");
            assert_eq!(end["kind"], "stream_end");
            assert_eq!(end["ok"], false);
            assert_eq!(end["error"]["code"], "bridge/timeout");
            assert_eq!(end["error"]["retryable"], true);
            assert_eq!(cancelled.lock().unwrap().as_slice(), [req.wire_id.as_str()]);

            // Late chunks and late stream_end after host timeout must be discarded.
            router
                .route_stream(json!({"v": 2, "kind": "stream_chunk", "id": req.wire_id, "chunk_seq": 2, "data": {"n": 2}}))
                .unwrap();
            router
                .route_stream(json!({"v": 2, "kind": "stream_end", "id": req.wire_id, "ok": true}))
                .unwrap();
            assert!(rx.try_recv().is_err());
        });
    }

    #[test]
    fn stream_normal_end_cancel_and_disconnect_compete_for_single_terminal_frame() {
        tauri::async_runtime::block_on(async {
            // 1) Normal stream_end beats host timeout and cancels timer callback.
            {
                let router = Arc::new(Router::default());
                let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
                let req = router
                    .register_stream(Some("s-ok".into()), StreamSink::Test(tx))
                    .unwrap();
                assert!(router.begin_send(&req.wire_id, Instant::now() + Duration::from_secs(1)));
                let timed_out = Arc::new(std::sync::atomic::AtomicBool::new(false));
                let flag = Arc::clone(&timed_out);
                router.spawn_stream_timeout(req.wire_id.clone(), Duration::from_millis(40), move |_, _| {
                    flag.store(true, std::sync::atomic::Ordering::SeqCst);
                });
                router
                    .route_stream(json!({"v": 2, "kind": "stream_end", "id": req.wire_id, "ok": true}))
                    .unwrap();
                tokio::time::sleep(Duration::from_millis(80)).await;
                let frame = rx.recv().await.unwrap();
                assert_eq!(frame["id"], "s-ok");
                assert_eq!(frame["kind"], "stream_end");
                assert_eq!(frame["ok"], true);
                assert!(rx.try_recv().is_err());
                assert!(!timed_out.load(std::sync::atomic::Ordering::SeqCst));
            }

            // 2) Explicit cancel beats host timeout, forwards remote cancel with wire_id only if sent, and discards late chunks.
            {
                let router = Arc::new(Router::default());
                let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
                let req = router
                    .register_stream(Some("s-cancel".into()), StreamSink::Test(tx))
                    .unwrap();
                assert!(router.begin_send(&req.wire_id, Instant::now() + Duration::from_secs(1)));
                let timed_out = Arc::new(std::sync::atomic::AtomicBool::new(false));
                let flag = Arc::clone(&timed_out);
                router.spawn_stream_timeout(req.wire_id.clone(), Duration::from_millis(40), move |_, _| {
                    flag.store(true, std::sync::atomic::Ordering::SeqCst);
                });
                assert_eq!(router.cancel(&req.client_id), Some(req.wire_id.clone()));
                assert_eq!(router.cancel(&req.client_id), None);
                router
                    .route_stream(json!({"v": 2, "kind": "stream_chunk", "id": req.wire_id, "chunk_seq": 1, "data": {}}))
                    .unwrap();
                tokio::time::sleep(Duration::from_millis(80)).await;
                let frame = rx.recv().await.unwrap();
                assert_eq!(frame["id"], "s-cancel");
                assert_eq!(frame["kind"], "stream_end");
                assert_eq!(frame["ok"], false);
                assert_eq!(frame["error"]["code"], "bridge/cancelled");
                assert!(rx.try_recv().is_err());
                assert!(!timed_out.load(std::sync::atomic::Ordering::SeqCst));
            }

            // 3) Disconnect fail() beats host timeout.
            {
                let router = Arc::new(Router::default());
                let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
                let req = router
                    .register_stream(Some("s-fail".into()), StreamSink::Test(tx))
                    .unwrap();
                assert!(router.begin_send(&req.wire_id, Instant::now() + Duration::from_secs(1)));
                let timed_out = Arc::new(std::sync::atomic::AtomicBool::new(false));
                let flag = Arc::clone(&timed_out);
                router.spawn_stream_timeout(req.wire_id.clone(), Duration::from_millis(40), move |_, _| {
                    flag.store(true, std::sync::atomic::Ordering::SeqCst);
                });
                router.fail("closed".into());
                tokio::time::sleep(Duration::from_millis(80)).await;
                let frame = rx.recv().await.unwrap();
                assert_eq!(frame["id"], "s-fail");
                assert_eq!(frame["kind"], "stream_end");
                assert_eq!(frame["ok"], false);
                assert_eq!(frame["error"]["code"], "bridge/transport_closed");
                assert!(rx.try_recv().is_err());
                assert!(!timed_out.load(std::sync::atomic::Ordering::SeqCst));
            }

            // 4) Sent unary cancel returns wire_id to forward remote cancel without fabricating a local failure.
            {
                let router = Arc::new(Router::default());
                let (req, rx) = router.register_unary(Some("u-sent".into())).unwrap();
                assert!(router.begin_send(&req.wire_id, Instant::now() + Duration::from_secs(1)));
                assert_eq!(router.cancel(&req.client_id), Some(req.wire_id.clone()));
                router
                    .route_res(json!({"v": 2, "kind": "res", "id": req.wire_id, "ok": true, "result": "committed"}))
                    .unwrap();
                assert_eq!(
                    router.wait_unary(&req.wire_id, rx, Duration::from_secs(1)).await.unwrap(),
                    json!("committed")
                );
            }
        });
    }

    #[test]
    fn reused_client_id_is_isolated_end_to_end_across_send_and_reply() {
        tauri::async_runtime::block_on(async {
            let router = Arc::new(Router::default());

            // 1) Unsent unary cancel + reuse same external ID: stale wire_id (live or expired) cannot touch new entry.
            let (r1, rx1) = router.register_unary(Some("reuse-u".into())).unwrap();
            assert_eq!(router.cancel(&r1.client_id), None);
            let (err1, _) = router.wait_unary(&r1.wire_id, rx1, Duration::from_secs(1)).await.unwrap_err();
            assert_eq!(err1["code"], "bridge/cancelled");

            let (r2, rx2) = router.register_unary(Some("reuse-u".into())).unwrap();
            assert_ne!(r1.wire_id, r2.wire_id);
            assert!(!router.begin_send(&r1.wire_id, Instant::now() + Duration::from_secs(5)));
            assert!(!router.begin_send(&r1.wire_id, Instant::now() - Duration::from_millis(1)));
            assert!(!router.remove_unary(&r1.wire_id));
            assert!(router.begin_send(&r2.wire_id, Instant::now() + Duration::from_secs(5)));
            router
                .route_res(json!({"v": 2, "kind": "res", "id": r2.wire_id, "ok": true, "result": "fresh"}))
                .unwrap();
            assert_eq!(
                router.wait_unary(&r2.wire_id, rx2, Duration::from_secs(1)).await.unwrap(),
                json!("fresh")
            );

            // 2) Sent unary timeout + reuse same external ID: late Python reply for old wire_id must be discarded
            // and never delivered to the new request reusing client_id "tail".
            let (sent1, sent_rx1) = router.register_unary(Some("tail".into())).unwrap();
            assert!(router.begin_send(&sent1.wire_id, Instant::now() + Duration::from_secs(5)));
            let (t_err, should_cancel) = router
                .wait_unary(&sent1.wire_id, sent_rx1, Duration::from_millis(1))
                .await
                .unwrap_err();
            assert_eq!(t_err["code"], "bridge/timeout");
            assert!(should_cancel);

            let (sent2, sent_rx2) = router.register_unary(Some("tail".into())).unwrap();
            assert_ne!(sent1.wire_id, sent2.wire_id);
            assert!(router.begin_send(&sent2.wire_id, Instant::now() + Duration::from_secs(5)));

            // Late reply from Python for the timed-out create arrives first, followed by list reply for sent2.
            router
                .route_res(json!({"v": 2, "kind": "res", "id": sent1.wire_id, "ok": true, "result": {"session": {"id": "created"}}}))
                .unwrap();
            router
                .route_res(json!({"v": 2, "kind": "res", "id": sent2.wire_id, "ok": true, "result": {"sessions": ["created"]}}))
                .unwrap();
            assert_eq!(
                router.wait_unary(&sent2.wire_id, sent_rx2, Duration::from_secs(1)).await.unwrap(),
                json!({"sessions": ["created"]})
            );

            // 3) Sent stream timeout + reuse same external ID: late chunks/end for old wire_id must not leak into new stream.
            let (tx1, mut srx1) = tokio::sync::mpsc::unbounded_channel();
            let s1 = router.register_stream(Some("reuse-s".into()), StreamSink::Test(tx1)).unwrap();
            assert!(router.begin_send(&s1.wire_id, Instant::now() + Duration::from_secs(5)));
            assert_eq!(router.timeout_stream(&s1.wire_id), Some(true));
            assert_eq!(srx1.recv().await.unwrap()["error"]["code"], "bridge/timeout");

            let (tx2, mut srx2) = tokio::sync::mpsc::unbounded_channel();
            let s2 = router.register_stream(Some("reuse-s".into()), StreamSink::Test(tx2)).unwrap();
            assert_ne!(s1.wire_id, s2.wire_id);
            assert!(!router.begin_send(&s1.wire_id, Instant::now() + Duration::from_secs(5)));
            assert!(!router.begin_send(&s1.wire_id, Instant::now() - Duration::from_millis(1)));
            assert!(router.timeout_stream(&s1.wire_id).is_none());
            router.remove_stream(&s1.wire_id);

            assert!(router.begin_send(&s2.wire_id, Instant::now() + Duration::from_secs(5)));
            // Late chunk and stream_end from s1 must be ignored.
            router
                .route_stream(json!({"v": 2, "kind": "stream_chunk", "id": s1.wire_id, "chunk_seq": 1, "data": {"stale": true}}))
                .unwrap();
            router
                .route_stream(json!({"v": 2, "kind": "stream_end", "id": s1.wire_id, "ok": true}))
                .unwrap();
            // Real chunk and stream_end from s2 must arrive with external client_id "reuse-s".
            router
                .route_stream(json!({"v": 2, "kind": "stream_chunk", "id": s2.wire_id, "chunk_seq": 1, "data": {"fresh": true}}))
                .unwrap();
            router
                .route_stream(json!({"v": 2, "kind": "stream_end", "id": s2.wire_id, "ok": true}))
                .unwrap();
            let c = srx2.recv().await.unwrap();
            assert_eq!(c["id"], "reuse-s");
            assert_eq!(c["data"], json!({"fresh": true}));
            let end = srx2.recv().await.unwrap();
            assert_eq!(end["id"], "reuse-s");
            assert_eq!(end["kind"], "stream_end");
            assert_eq!(end["ok"], true);
        });
    }
}
