//! One owned, hidden onedir engine per desktop instance. A lifecycle mutex
//! serializes startup, restart, update shutdown and normal shutdown. The runtime
//! mutex protects only short state snapshots and non-blocking child polls.

use std::io::Read;
use std::net::{Ipv4Addr, TcpListener};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager, State};

const ENGINE_HOST: &str = "127.0.0.1";
const ENGINE_DIRECTORY: &str = "electro-engine-x86_64-pc-windows-msvc";
const ENGINE_EXECUTABLE: &str = "electro-engine-x86_64-pc-windows-msvc.exe";
const PORT_BASE: u16 = 18080;
const PORT_SCAN_RANGE: u16 = 64;
const READY_TIMEOUT: Duration = Duration::from_secs(240);
const HEALTH_POLL_INTERVAL: Duration = Duration::from_millis(700);
const HEALTH_RESPONSE_LIMIT: u64 = 4096;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Clone, Default, Serialize)]
pub(crate) struct BackendConnection {
    port: u16,
    token: String,
    ready: bool,
    error: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct EngineStatus {
    port: u16,
    ready: bool,
    error: Option<String>,
}

#[derive(Default)]
struct EngineRuntime {
    child: Option<EngineChild>,
    connection: BackendConnection,
}

#[derive(Default)]
pub(crate) struct EngineState {
    lifecycle: Mutex<()>,
    runtime: Mutex<EngineRuntime>,
    stop_requested: AtomicBool,
    shutting_down: AtomicBool,
    next_generation: AtomicU64,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

fn stop_requested(state: &EngineState) -> bool {
    state.stop_requested.load(Ordering::SeqCst) || state.shutting_down.load(Ordering::SeqCst)
}

struct EngineChild {
    child: Child,
    generation: u64,
    #[cfg(windows)]
    job: windows_job::Job,
}

impl EngineChild {
    fn kill_tree(mut self) {
        #[cfg(windows)]
        {
            // Jobs retain descendants even after their parent exits. Closing
            // the last handle also kills the tree if this desktop app crashes.
            if self.job.terminate().is_err() && matches!(self.child.try_wait(), Ok(None)) {
                hidden_taskkill(self.child.id());
            }
        }
        if matches!(self.child.try_wait(), Ok(None)) {
            let _ = self.child.kill();
        }
        let _ = self.child.wait();
    }
}

#[cfg(windows)]
fn hidden_taskkill(pid: u32) {
    use std::os::windows::process::CommandExt;
    // Use an absolute system path, never a PATH-searchable command.
    if let Some(system_root) = std::env::var_os("SystemRoot") {
        let _ = Command::new(PathBuf::from(system_root).join("System32/taskkill.exe"))
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }
}

fn find_free_port(base: u16) -> Result<u16, String> {
    for offset in 0..PORT_SCAN_RANGE {
        let Some(port) = base.checked_add(offset) else {
            break;
        };
        if TcpListener::bind((Ipv4Addr::LOCALHOST, port)).is_ok() {
            return Ok(port);
        }
    }
    // A busy base range is not fatal: ask Windows for another loopback port.
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
        .map_err(|_| "Unable to reserve a local engine port.".to_string())?;
    listener
        .local_addr()
        .map(|address| address.port())
        .map_err(|_| "Unable to determine the local engine port.".to_string())
}

#[derive(Deserialize)]
struct HealthResponse {
    engine: String,
    version: String,
    session_token: String,
    ffmpeg: bool,
}

fn valid_health_response(body: &[u8], version: &str, token: &str) -> bool {
    serde_json::from_slice::<HealthResponse>(body)
        .map(|health| {
            health.engine == "electro-engine"
                && health.version == version
                && health.session_token == token
                && !token.is_empty()
                && health.ffmpeg
        })
        .unwrap_or(false)
}

fn http_health_ok(
    client: &reqwest::blocking::Client,
    port: u16,
    version: &str,
    token: &str,
) -> bool {
    let Ok(response) = client
        .get(format!("http://{ENGINE_HOST}:{port}/api/health"))
        .header("X-Electro-Token", token)
        .send()
    else {
        return false;
    };
    if response.status() != reqwest::StatusCode::OK {
        return false;
    }
    let mut body = Vec::new();
    if response
        .take(HEALTH_RESPONSE_LIMIT + 1)
        .read_to_end(&mut body)
        .is_err()
        || body.len() as u64 > HEALTH_RESPONSE_LIMIT
    {
        return false;
    }
    valid_health_response(&body, version, token)
}

struct EngineResources {
    executable: PathBuf,
    ffmpeg: PathBuf,
    ffprobe: PathBuf,
    home: PathBuf,
}

fn locate_engine_resources(app: &AppHandle) -> Result<EngineResources, String> {
    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|_| "Unable to locate installed application resources.".to_string())?;
    let executable = resource_dir
        .join("binaries")
        .join(ENGINE_DIRECTORY)
        .join(ENGINE_EXECUTABLE);
    let executable_dir = std::env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(Path::to_path_buf))
        .ok_or_else(|| "Unable to locate the installed application directory.".to_string())?;
    let ffmpeg = executable_dir.join("ffmpeg.exe");
    let ffprobe = executable_dir.join("ffprobe.exe");

    // Release binaries never scan directories or use developer/PATH fallbacks.
    #[cfg(debug_assertions)]
    let (executable, ffmpeg, ffprobe) = {
        let dev_binaries = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("binaries");
        (
            if executable.is_file() {
                executable
            } else {
                dev_binaries.join(ENGINE_DIRECTORY).join(ENGINE_EXECUTABLE)
            },
            if ffmpeg.is_file() {
                ffmpeg
            } else {
                dev_binaries.join("ffmpeg-x86_64-pc-windows-msvc.exe")
            },
            if ffprobe.is_file() {
                ffprobe
            } else {
                dev_binaries.join("ffprobe-x86_64-pc-windows-msvc.exe")
            },
        )
    };

    if !executable.is_file()
        || !executable
            .parent()
            .is_some_and(|directory| directory.join("_internal").is_dir())
    {
        return Err(
            "The bundled engine is missing or incomplete. Repair or reinstall ElectroShorts."
                .into(),
        );
    }
    if !ffmpeg.is_file() || !ffprobe.is_file() {
        return Err("Bundled FFmpeg/FFprobe is missing. Repair or reinstall ElectroShorts.".into());
    }
    // Keep the existing activation/database directory across app versions.
    let home = app
        .path()
        .data_dir()
        .map_err(|_| "Unable to locate the user data directory.".to_string())?
        .join("ElectroShorts");
    std::fs::create_dir_all(home.join("logs"))
        .map_err(|_| "ElectroShorts cannot write to its user data directory.".to_string())?;
    Ok(EngineResources {
        executable,
        ffmpeg,
        ffprobe,
        home,
    })
}

fn drain_output<T: Read + Send + 'static>(output: Option<T>) {
    if let Some(mut output) = output {
        std::thread::spawn(move || {
            // Bounded chunks prevent deadlock and unbounded log-line memory.
            // Raw output is not relayed: it can include API/license material.
            let mut buffer = [0u8; 8192];
            loop {
                match output.read(&mut buffer) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {}
                }
            }
        });
    }
}

fn stop_engine_locked(app: &AppHandle, error: Option<String>) {
    let state: State<EngineState> = app.state();
    let (child, was_ready) = {
        let mut runtime = lock(&state.runtime);
        let was_ready = runtime.connection.ready;
        runtime.connection = BackendConnection {
            error,
            ..BackendConnection::default()
        };
        (runtime.child.take(), was_ready)
    };
    if let Some(child) = child {
        child.kill_tree();
    }
    if was_ready {
        let _ = app.emit("engine://stopped", ());
    }
}

fn wait_until_ready(
    state: &EngineState,
    port: u16,
    version: &str,
    token: &str,
    generation: u64,
    timeout: Duration,
    poll_interval: Duration,
) -> Result<(), String> {
    crate::ensure_tls();
    let client = reqwest::blocking::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_millis(500))
        .timeout(Duration::from_secs(2))
        .build()
        .map_err(|_| "Unable to initialize the engine health check.".to_string())?;
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if stop_requested(state) {
            return Err("Engine startup was stopped for application shutdown or update.".into());
        }
        {
            let mut runtime = lock(&state.runtime);
            let child = runtime
                .child
                .as_mut()
                .filter(|child| child.generation == generation)
                .ok_or_else(|| "Engine startup was interrupted.".to_string())?;
            match child.child.try_wait() {
                Ok(Some(status)) => {
                    return Err(format!(
                        "The bundled engine exited before becoming ready (code {}). Check the engine log in your user data directory.",
                        status.code().unwrap_or(-1)
                    ));
                }
                Err(_) => return Err("Unable to monitor the bundled engine process.".into()),
                Ok(None) => {}
            }
        }
        if http_health_ok(&client, port, version, token) {
            // Never publish readiness for a child that died during HTTP.
            let mut runtime = lock(&state.runtime);
            if stop_requested(state) {
                return Err(
                    "Engine startup was stopped for application shutdown or update.".into(),
                );
            }
            if let Some(child) = runtime
                .child
                .as_mut()
                .filter(|child| child.generation == generation)
            {
                if matches!(child.child.try_wait(), Ok(None)) {
                    runtime.connection.ready = true;
                    return Ok(());
                }
            }
            return Err("The engine stopped during its health check.".into());
        }
        std::thread::sleep(poll_interval);
    }
    Err("The bundled engine did not pass its authenticated health check within four minutes. Restart ElectroShorts or check the engine log.".into())
}

fn monitor_exit(app: AppHandle, generation: u64) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(500));
        let state: State<EngineState> = app.state();
        let code = {
            let mut runtime = lock(&state.runtime);
            let Some(child) = runtime
                .child
                .as_mut()
                .filter(|child| child.generation == generation)
            else {
                return;
            };
            match child.child.try_wait() {
                Ok(None) => continue,
                Ok(Some(status)) => status.code().unwrap_or(-1),
                Err(_) => -1,
            }
        };
        // A restart can replace the child after this poll. Never clear/kill
        // state belonging to a newer engine generation. Serialize event emission
        // too, so a delayed old exit event cannot follow a new ready event.
        let _lifecycle = lock(&state.lifecycle);
        let child = {
            let mut runtime = lock(&state.runtime);
            if !runtime
                .child
                .as_ref()
                .is_some_and(|child| child.generation == generation)
            {
                return;
            }
            let child = runtime.child.take();
            runtime.connection = BackendConnection {
                error: Some(format!("The engine stopped unexpectedly (code {code}). Restart the engine to continue.")),
                ..BackendConnection::default()
            };
            child
        };
        if let Some(child) = child {
            child.kill_tree();
        }
        log::error!("ENGINE_FAILED exit_code={code}");
        let _ = app.emit("engine://exited", code);
        return;
    });
}

fn start_engine_locked(app: &AppHandle) -> Result<u16, String> {
    let state: State<EngineState> = app.state();
    if stop_requested(&state) {
        return Err("Engine startup is paused for application shutdown or update.".into());
    }
    {
        let mut runtime = lock(&state.runtime);
        if runtime.connection.ready {
            if let Some(child) = runtime.child.as_mut() {
                if matches!(child.child.try_wait(), Ok(None)) {
                    return Ok(runtime.connection.port);
                }
            }
        }
    }
    stop_engine_locked(app, None);
    let resources = locate_engine_resources(app)?;
    let port = find_free_port(PORT_BASE)?;
    let token = uuid::Uuid::new_v4().to_string();
    let version = app.package_info().version.to_string();
    let generation = state.next_generation.fetch_add(1, Ordering::SeqCst) + 1;
    log::info!("ENGINE_STARTING port={port}");
    let mut command = Command::new(&resources.executable);
    command
        .args(["--host", ENGINE_HOST, "--port", &port.to_string()])
        .current_dir(
            resources
                .executable
                .parent()
                .expect("bundled engine parent"),
        )
        .env("ELECTRO_ENGINE_TOKEN", &token)
        .env("ELECTRO_APP_VERSION", &version)
        .env("ELECTRO_HOME", &resources.home)
        .env("ELECTRO_FFMPEG", &resources.ffmpeg)
        .env("ELECTRO_FFPROBE", &resources.ffprobe)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = command
        .spawn()
        .map_err(|error| format!("Unable to start the bundled engine: {error}"))?;
    #[cfg(windows)]
    let job = match windows_job::Job::assign(&child) {
        Ok(job) => job,
        Err(_) => {
            hidden_taskkill(child.id());
            let _ = child.kill();
            let _ = child.wait();
            return Err("Windows could not supervise the engine process tree. Restart ElectroShorts; if it persists, contact support.".into());
        }
    };
    drain_output(child.stdout.take());
    drain_output(child.stderr.take());
    {
        let mut runtime = lock(&state.runtime);
        runtime.child = Some(EngineChild {
            child,
            generation,
            #[cfg(windows)]
            job,
        });
        runtime.connection = BackendConnection {
            port,
            token: token.clone(),
            ready: false,
            error: None,
        };
    }
    wait_until_ready(
        &state,
        port,
        &version,
        &token,
        generation,
        READY_TIMEOUT,
        HEALTH_POLL_INTERVAL,
    )?;
    log::info!("ENGINE_READY port={port}");
    let _ = app.emit("engine://ready", port);
    monitor_exit(app.clone(), generation);
    Ok(port)
}

fn start_and_record_locked(app: &AppHandle) -> Result<u16, String> {
    match start_engine_locked(app) {
        Ok(port) => Ok(port),
        Err(error) => {
            stop_engine_locked(app, Some(error.clone()));
            let state: State<EngineState> = app.state();
            if !stop_requested(&state) {
                log::error!("ENGINE_FAILED reason={error}");
                let _ = app.emit("engine://error", &error);
            }
            Err(error)
        }
    }
}

pub(crate) fn spawn_engine(app: &AppHandle) -> Result<u16, String> {
    let state: State<EngineState> = app.state();
    let _lifecycle = lock(&state.lifecycle);
    start_and_record_locked(app)
}

pub(crate) fn shutdown_engine(app: &AppHandle) {
    let state: State<EngineState> = app.state();
    // Signal before locking so readiness releases the mutex promptly.
    state.shutting_down.store(true, Ordering::SeqCst);
    state.stop_requested.store(true, Ordering::SeqCst);
    let _lifecycle = lock(&state.lifecycle);
    stop_engine_locked(app, None);
}

pub(crate) fn stop_engine_for_update(app: &AppHandle) {
    let state: State<EngineState> = app.state();
    state.stop_requested.store(true, Ordering::SeqCst);
    let _lifecycle = lock(&state.lifecycle);
    stop_engine_locked(app, None);
}

pub(crate) fn start_engine_after_failed_update(app: &AppHandle) {
    let state: State<EngineState> = app.state();
    if state.shutting_down.load(Ordering::SeqCst) {
        return;
    }
    state.stop_requested.store(false, Ordering::SeqCst);
    let handle = app.clone();
    std::thread::spawn(move || {
        let _ = spawn_engine(&handle);
    });
}

#[tauri::command]
pub(crate) fn get_backend_port(state: State<EngineState>) -> u16 {
    lock(&state.runtime).connection.port
}

#[tauri::command]
pub(crate) fn get_backend_connection(state: State<EngineState>) -> BackendConnection {
    lock(&state.runtime).connection.clone()
}

#[tauri::command]
pub(crate) fn get_engine_status(state: State<EngineState>) -> EngineStatus {
    let runtime = lock(&state.runtime);
    EngineStatus {
        port: runtime.connection.port,
        ready: runtime.connection.ready,
        error: runtime.connection.error.clone(),
    }
}

#[tauri::command]
pub(crate) async fn restart_engine(app: AppHandle) -> Result<u16, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state: State<EngineState> = app.state();
        let _lifecycle = lock(&state.lifecycle);
        if stop_requested(&state) {
            return Err(
                "Engine restart is unavailable during application shutdown or update.".into(),
            );
        }
        stop_engine_locked(&app, None);
        start_and_record_locked(&app)
    })
    .await
    .map_err(|_| "The engine restart task could not complete.".to_string())?
}

#[cfg(windows)]
mod windows_job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    type Handle = *mut c_void;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: i32 = 9;

    #[repr(C)]
    #[derive(Default)]
    pub(super) struct BasicLimitInformation {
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
    pub(super) struct ExtendedLimitInformation {
        basic_limit_information: BasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(attributes: *const c_void, name: *const u16) -> Handle;
        fn SetInformationJobObject(job: Handle, class: i32, info: *const c_void, size: u32) -> i32;
        fn AssignProcessToJobObject(job: Handle, process: Handle) -> i32;
        fn TerminateJobObject(job: Handle, exit_code: u32) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
    }

    pub(super) struct Job(Handle);

    // Windows kernel handles can be used from any thread. This wrapper alone
    // owns the handle, and Drop closes it exactly once.
    unsafe impl Send for Job {}

    impl Job {
        pub(super) fn assign(child: &Child) -> std::io::Result<Self> {
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return Err(std::io::Error::last_os_error());
                }
                let job = Self(handle);
                let mut limits = ExtendedLimitInformation::default();
                limits.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                if SetInformationJobObject(
                    job.0,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    &limits as *const _ as *const c_void,
                    std::mem::size_of::<ExtendedLimitInformation>() as u32,
                ) == 0
                    || AssignProcessToJobObject(job.0, child.as_raw_handle()) == 0
                {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(job)
            }
        }

        pub(super) fn terminate(&self) -> std::io::Result<()> {
            unsafe {
                if TerminateJobObject(self.0, 1) == 0 {
                    return Err(std::io::Error::last_os_error());
                }
            }
            Ok(())
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    const GOOD_HEALTH: &[u8] =
        br#"{"engine":"electro-engine","version":"1.0.0","session_token":"session","ffmpeg":true}"#;

    fn serve_once(status: &str, body: Vec<u8>) -> (u16, std::thread::JoinHandle<String>) {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        listener.set_nonblocking(true).unwrap();
        let status = status.to_string();
        let server = std::thread::spawn(move || {
            let deadline = Instant::now() + Duration::from_secs(5);
            let (mut socket, _) = loop {
                match listener.accept() {
                    Ok(socket) => break socket,
                    Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                        assert!(
                            Instant::now() < deadline,
                            "health request did not reach test server"
                        );
                        std::thread::sleep(Duration::from_millis(10));
                    }
                    Err(error) => panic!("test health listener failed: {error}"),
                }
            };
            // Windows accepted sockets inherit listener non-blocking mode.
            socket.set_nonblocking(false).unwrap();
            socket
                .set_read_timeout(Some(Duration::from_secs(3)))
                .unwrap();
            let mut request = Vec::new();
            let mut byte = [0u8; 1];
            while !request.ends_with(b"\r\n\r\n") && request.len() < 8192 {
                socket.read_exact(&mut byte).unwrap();
                request.extend_from_slice(&byte);
            }
            socket.write_all(format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len()).as_bytes()).unwrap();
            let _ = socket.write_all(&body);
            String::from_utf8(request).unwrap()
        });
        (port, server)
    }

    fn test_client() -> reqwest::blocking::Client {
        crate::ensure_tls();
        reqwest::blocking::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(2))
            .build()
            .unwrap()
    }

    #[test]
    fn health_requires_matching_engine_version_and_session() {
        let body = br#"{"engine":"electro-engine","version":"1.0.0","session_token":"session","ffmpeg":true}"#;
        assert!(valid_health_response(body, "1.0.0", "session"));
        assert!(!valid_health_response(body, "1.0.1", "session"));
        assert!(!valid_health_response(body, "1.0.0", "other-session"));
        assert!(!valid_health_response(body, "1.0.0", ""));
        assert!(!valid_health_response(
            br#"{"status":"ok"}"#,
            "1.0.0",
            "session"
        ));
        assert!(!valid_health_response(br#"{"engine":"other-service","version":"1.0.0","session_token":"session","ffmpeg":true}"#, "1.0.0", "session"));
        assert!(!valid_health_response(br#"{"engine":"electro-engine","version":"1.0.0","session_token":"session","ffmpeg":false}"#, "1.0.0", "session"));
    }

    #[test]
    fn loopback_health_sends_auth_header_and_requires_identity() {
        let (port, server) = serve_once("200 OK", GOOD_HEALTH.to_vec());
        assert!(http_health_ok(&test_client(), port, "1.0.0", "session"));
        let request = server.join().unwrap().to_ascii_lowercase();
        assert!(request.starts_with("get /api/health http/1.1"));
        assert!(request.contains("x-electro-token: session\r\n"));

        let (port, server) = serve_once("200 OK", br#"{"status":"ok"}"#.to_vec());
        assert!(!http_health_ok(&test_client(), port, "1.0.0", "session"));
        server.join().unwrap();
    }

    #[test]
    fn health_rejects_wrong_status_invalid_and_oversize_responses() {
        for (status, body) in [
            ("401 Unauthorized", GOOD_HEALTH.to_vec()),
            ("302 Found", GOOD_HEALTH.to_vec()),
            ("200 OK", b"not json".to_vec()),
            ("200 OK", vec![b'x'; HEALTH_RESPONSE_LIMIT as usize + 1]),
        ] {
            let (port, server) = serve_once(status, body);
            assert!(!http_health_ok(&test_client(), port, "1.0.0", "session"));
            server.join().unwrap();
        }
    }

    #[test]
    fn health_does_not_follow_a_redirect_or_disclose_the_session_token() {
        let destination = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        destination.set_nonblocking(true).unwrap();
        let location = destination.local_addr().unwrap();
        let (port, server) = serve_once(
            &format!("302 Found\r\nLocation: http://{location}/api/health"),
            GOOD_HEALTH.to_vec(),
        );
        assert!(!http_health_ok(&test_client(), port, "1.0.0", "session"));
        server.join().unwrap();
        assert!(
            matches!(destination.accept(), Err(error) if error.kind() == std::io::ErrorKind::WouldBlock)
        );
    }

    #[test]
    fn port_conflict_selects_another_loopback_port() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let occupied_port = listener.local_addr().unwrap().port();
        assert_ne!(find_free_port(occupied_port).unwrap(), occupied_port);
    }

    #[test]
    fn fully_occupied_scan_range_uses_an_ephemeral_loopback_port() {
        let first = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let base = first.local_addr().unwrap().port();
        let mut listeners = vec![first];
        for offset in 1..PORT_SCAN_RANGE {
            if let Some(port) = base.checked_add(offset) {
                if let Ok(listener) = TcpListener::bind((Ipv4Addr::LOCALHOST, port)) {
                    listeners.push(listener);
                }
            }
        }
        let port = find_free_port(base).unwrap();
        assert!(port < base || (port as u32) >= base as u32 + PORT_SCAN_RANGE as u32);
        assert!(TcpListener::bind((Ipv4Addr::LOCALHOST, port)).is_ok());
    }

    #[test]
    fn shutdown_cancels_readiness_without_waiting_for_timeout() {
        let state = EngineState::default();
        state.stop_requested.store(true, Ordering::SeqCst);
        let start = Instant::now();
        let error = wait_until_ready(
            &state,
            0,
            "1.0.0",
            "session",
            1,
            Duration::from_secs(30),
            Duration::from_millis(20),
        )
        .unwrap_err();
        assert!(error.contains("shutdown or update"));
        assert!(start.elapsed() < Duration::from_secs(2));
    }

    #[cfg(windows)]
    fn hidden_test_child(exit_after_seconds: u16) -> EngineChild {
        use std::os::windows::process::CommandExt;
        let executable = PathBuf::from(std::env::var_os("SystemRoot").unwrap())
            .join("System32/WindowsPowerShell/v1.0/powershell.exe");
        let child = Command::new(executable)
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                &format!("Start-Sleep -Seconds {exit_after_seconds}; exit 17"),
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .unwrap();
        let job = windows_job::Job::assign(&child).unwrap();
        EngineChild {
            child,
            generation: 1,
            job,
        }
    }

    #[cfg(windows)]
    #[test]
    fn engine_early_exit_is_reported_before_the_startup_deadline() {
        let state = EngineState::default();
        lock(&state.runtime).child = Some(hidden_test_child(1));
        let start = Instant::now();
        let error = wait_until_ready(
            &state,
            0,
            "1.0.0",
            "session",
            1,
            Duration::from_secs(20),
            Duration::from_millis(30),
        )
        .unwrap_err();
        lock(&state.runtime).child.take().unwrap().kill_tree();
        assert!(error.contains("exited before becoming ready (code 17)"));
        assert!(start.elapsed() < Duration::from_secs(5));
        assert!(!lock(&state.runtime).connection.ready);
    }

    #[cfg(windows)]
    #[test]
    fn engine_readiness_times_out_and_does_not_publish_ready() {
        let state = EngineState::default();
        lock(&state.runtime).child = Some(hidden_test_child(10));
        let start = Instant::now();
        let error = wait_until_ready(
            &state,
            0,
            "1.0.0",
            "session",
            1,
            Duration::from_millis(150),
            Duration::from_millis(20),
        )
        .unwrap_err();
        lock(&state.runtime).child.take().unwrap().kill_tree();
        assert!(
            error.contains("did not pass its authenticated health check"),
            "unexpected startup error: {error}"
        );
        assert!(start.elapsed() < Duration::from_secs(3));
        assert!(!lock(&state.runtime).connection.ready);
    }

    #[cfg(windows)]
    #[test]
    fn authenticated_health_marks_only_the_owned_running_child_ready() {
        let state = EngineState::default();
        lock(&state.runtime).child = Some(hidden_test_child(10));
        let (port, server) = serve_once("200 OK", GOOD_HEALTH.to_vec());
        let result = wait_until_ready(
            &state,
            port,
            "1.0.0",
            "session",
            1,
            Duration::from_secs(2),
            Duration::from_millis(20),
        );
        let ready = lock(&state.runtime).connection.ready;
        lock(&state.runtime).child.take().unwrap().kill_tree();
        server.join().unwrap();
        assert!(result.is_ok());
        assert!(ready);
    }

    #[cfg(windows)]
    #[test]
    fn closing_job_object_kills_the_owned_process() {
        let EngineChild { mut child, job, .. } = hidden_test_child(30);
        assert!(child.try_wait().unwrap().is_none());
        drop(job);
        let deadline = Instant::now() + Duration::from_secs(5);
        while child.try_wait().unwrap().is_none() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        let killed = child.try_wait().unwrap().is_some();
        if !killed {
            let _ = child.kill();
        }
        let _ = child.wait();
        assert!(killed, "closing the Job Object must terminate its process");
    }

    #[cfg(windows)]
    #[test]
    fn closing_job_object_also_kills_the_owned_descendant() {
        use std::ffi::c_void;
        use std::io::BufRead;
        use std::os::windows::process::CommandExt;

        #[link(name = "kernel32")]
        extern "system" {
            fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut c_void;
            fn WaitForSingleObject(handle: *mut c_void, milliseconds: u32) -> u32;
            fn CloseHandle(handle: *mut c_void) -> i32;
        }

        let executable = PathBuf::from(std::env::var_os("SystemRoot").unwrap())
            .join("System32/WindowsPowerShell/v1.0/powershell.exe");
        let mut parent = Command::new(executable)
            .args(["-NoProfile", "-NonInteractive", "-Command", r#"$child = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList '-NoProfile','-NonInteractive','-Command','Start-Sleep -Seconds 60' -PassThru -WindowStyle Hidden; [Console]::WriteLine($child.Id); Start-Sleep -Seconds 60"#])
            .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW).spawn().unwrap();
        let job = windows_job::Job::assign(&parent).unwrap();
        let stdout = parent.stdout.take().unwrap();
        let (sender, receiver) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut pid = String::new();
            let _ = std::io::BufReader::new(stdout).read_line(&mut pid);
            let _ = sender.send(pid);
        });
        let child_pid: u32 = receiver
            .recv_timeout(Duration::from_secs(5))
            .expect("owned test descendant did not start")
            .trim()
            .parse()
            .unwrap();
        let child_handle = unsafe { OpenProcess(0x0010_0000, 0, child_pid) };
        assert!(
            !child_handle.is_null(),
            "cannot open owned descendant handle"
        );
        assert_eq!(
            unsafe { WaitForSingleObject(child_handle, 0) },
            258,
            "the owned descendant must still be running before the job closes"
        );
        drop(job);
        let result = unsafe { WaitForSingleObject(child_handle, 5000) };
        unsafe {
            CloseHandle(child_handle);
        }
        let _ = parent.kill();
        let _ = parent.wait();
        if result != 0 {
            hidden_taskkill(child_pid);
        }
        assert_eq!(
            result, 0,
            "the descendant must exit when the Job Object closes"
        );
    }

    #[cfg(windows)]
    #[test]
    fn job_object_struct_layout_matches_windows_x64_abi() {
        assert_eq!(std::mem::size_of::<usize>(), 8);
        assert_eq!(
            std::mem::size_of::<windows_job::BasicLimitInformation>(),
            64
        );
        assert_eq!(
            std::mem::size_of::<windows_job::ExtendedLimitInformation>(),
            144
        );
    }
}
