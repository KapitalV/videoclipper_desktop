//! Signed Tauri updates. Trust roots are compiled into the application; the
//! webview supplies neither a URL nor installer arguments.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_updater::{Update, UpdaterExt};

const MAX_UPDATE_BYTES: u64 = 2 * 1024 * 1024 * 1024;
const UPDATE_CONNECT_TIMEOUT: Duration = Duration::from_secs(8);
const UPDATE_READ_TIMEOUT: Duration = Duration::from_secs(30);
const UPDATE_CHECK_TIMEOUT: Duration = Duration::from_secs(30);
const UPDATE_CHECK_ATTEMPTS: usize = 2;
const UPDATE_RETRY_DELAY: Duration = Duration::from_millis(500);
const MSI_MIGRATION_MESSAGE: &str = "Automatic updates require an MSI installation. Follow the manual MSI migration instructions from your official release provider. Keep your saved activation data in your user data folder. You can continue using this version.";

fn require_msi_update_bundle(
    bundle: Option<tauri::utils::config::BundleType>,
) -> Result<(), String> {
    if bundle == Some(tauri::utils::config::BundleType::Msi) {
        Ok(())
    } else {
        Err(MSI_MIGRATION_MESSAGE.to_string())
    }
}

fn require_raw_msi_artifact(bytes: &[u8]) -> Result<(), String> {
    const MSI_COMPOUND_FILE_PREFIX: [u8; 8] = [0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1];
    // This is a format gate after trusted signature verification, not a trust
    // boundary or full MSI validator. Windows Installer validates the actual
    // package. Production uses raw MSI artifacts, never NSIS or ZIP archives.
    if bytes.starts_with(&MSI_COMPOUND_FILE_PREFIX) {
        Ok(())
    } else {
        Err("The signed update is not a raw MSI installer. Check the release channel configuration and retry; the current installation remains available.".to_string())
    }
}

fn download_size(headers: &reqwest::header::HeaderMap) -> Result<u64, String> {
    // A HEAD response has an empty body, so Response::content_length() is
    // zero/unknown even when the server correctly announces the installer size.
    headers
        .get(reqwest::header::CONTENT_LENGTH)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.parse::<u64>().ok())
        .filter(|&size| size > 0 && size <= MAX_UPDATE_BYTES)
        .ok_or_else(|| {
            "Update server must provide a valid Content-Length (up to 2 GiB)".to_string()
        })
}

fn download_chunk_allowed(
    downloaded: &mut u64,
    chunk: usize,
    total: Option<u64>,
    expected: u64,
) -> bool {
    *downloaded = downloaded.saturating_add(chunk as u64);
    *downloaded <= expected && total.is_none_or(|total| total == expected)
}

async fn bounded_download<F>(
    download: F,
    mut exceeded: tauri::async_runtime::Receiver<()>,
) -> Result<Vec<u8>, String>
where
    F: std::future::Future<Output = Result<Vec<u8>, String>>,
{
    let mut download = Box::pin(download);
    std::future::poll_fn(move |context| {
        let changed_size = || Err("Update size changed or exceeded its announced limit. Check for an update before retrying.".to_string());
        if matches!(exceeded.poll_recv(context), std::task::Poll::Ready(Some(()))) {
            return std::task::Poll::Ready(changed_size());
        }
        let result = std::future::Future::poll(download.as_mut(), context);
        // A chunk callback can signal during the same poll that completes the
        // download. Reject that result too. Returning drops the network future
        // and its buffer, preserving the current working installation.
        if matches!(exceeded.poll_recv(context), std::task::Poll::Ready(Some(()))) {
            return std::task::Poll::Ready(changed_size());
        }
        result
    })
    .await
}

#[derive(Default)]
pub struct UpdateState {
    pending: Mutex<Option<Update>>,
    busy: AtomicBool,
}

#[derive(Serialize)]
pub struct UpdateStatus {
    configured: bool,
    available: bool,
    current_version: String,
    version: Option<String>,
    migration_required: bool,
}

struct BusyGuard<'a>(&'a AtomicBool);
impl Drop for BusyGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

fn trusted_config() -> Result<(reqwest::Url, String), String> {
    let config: serde_json::Value =
        serde_json::from_str(include_str!("../../backend/release-config.json"))
            .map_err(|_| "Release update configuration is invalid".to_string())?;
    let endpoint = config["updater_endpoint"].as_str().unwrap_or("");
    let public_key = config["updater_public_key"].as_str().unwrap_or("");
    if endpoint.is_empty() || public_key.is_empty() {
        return Err("Automatic updates require production configuration".to_string());
    }
    let url = reqwest::Url::parse(endpoint).map_err(|_| "Invalid update endpoint".to_string())?;
    require_https(&url)?;
    Ok((url, public_key.to_string()))
}

fn require_https(url: &reqwest::Url) -> Result<(), String> {
    if url.scheme() != "https"
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
    {
        return Err("Updates require an HTTPS endpoint without credentials".to_string());
    }
    Ok(())
}

fn secure_client(builder: reqwest::ClientBuilder) -> reqwest::ClientBuilder {
    // A bounded connect_timeout prevents hyper-util from waiting for the full OS
    // ~21s TCP SYN timeout on a stalled CDN or NAT64 IP before failing over.
    builder
        .connect_timeout(UPDATE_CONNECT_TIMEOUT)
        .read_timeout(UPDATE_READ_TIMEOUT)
        .redirect(reqwest::redirect::Policy::custom(|attempt| {
            if attempt.previous().len() >= 5 || require_https(attempt.url()).is_err() {
                attempt.error("Unsafe update redirect")
            } else {
                attempt.follow()
            }
        }))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct CheckErrorInfo {
    category: &'static str,
    retryable: bool,
    user_message: &'static str,
}

fn classify_reqwest_error(error: &reqwest::Error) -> CheckErrorInfo {
    if error.is_timeout() {
        CheckErrorInfo {
            category: "timeout",
            retryable: true,
            user_message:
                "Update check timed out. You can continue using this version and retry later.",
        }
    } else if error.is_connect() {
        CheckErrorInfo {
            category: "connect",
            retryable: true,
            user_message:
                "Could not reach the update server. Check your internet connection and retry.",
        }
    } else if error.is_redirect() {
        CheckErrorInfo {
            category: "redirect",
            retryable: false,
            user_message: "Update request was blocked by an unsafe or invalid redirect.",
        }
    } else {
        CheckErrorInfo {
            category: "network",
            retryable: true,
            user_message:
                "Could not contact the update server. You can continue using this version and retry later.",
        }
    }
}

fn classify_check_error(error: &tauri_plugin_updater::Error) -> CheckErrorInfo {
    match error {
        tauri_plugin_updater::Error::Reqwest(req) => classify_reqwest_error(req),
        tauri_plugin_updater::Error::Network(_)
        | tauri_plugin_updater::Error::Io(_)
        | tauri_plugin_updater::Error::ReleaseNotFound => CheckErrorInfo {
            category: "release_unavailable",
            retryable: true,
            user_message:
                "Could not reach the update release metadata. You can continue using this version and retry later.",
        },
        tauri_plugin_updater::Error::Serialization(_)
        | tauri_plugin_updater::Error::Semver(_)
        | tauri_plugin_updater::Error::UrlParse(_) => CheckErrorInfo {
            category: "invalid_manifest",
            retryable: false,
            user_message:
                "Update metadata could not be read. You can continue using this version.",
        },
        tauri_plugin_updater::Error::TargetNotFound(_)
        | tauri_plugin_updater::Error::TargetsNotFound(_)
        | tauri_plugin_updater::Error::UnsupportedArch
        | tauri_plugin_updater::Error::UnsupportedOs => CheckErrorInfo {
            category: "unsupported_platform",
            retryable: false,
            user_message: "No compatible Windows installer was found for this update.",
        },
        tauri_plugin_updater::Error::Minisign(_)
        | tauri_plugin_updater::Error::Base64(_)
        | tauri_plugin_updater::Error::SignatureUtf8(_)
        | tauri_plugin_updater::Error::SignedVersionMismatch { .. }
        | tauri_plugin_updater::Error::InsecureTransportProtocol => CheckErrorInfo {
            category: "verification_or_transport",
            retryable: false,
            user_message:
                "Update security validation failed. You can continue using this version.",
        },
        _ => CheckErrorInfo {
            category: "other",
            retryable: false,
            user_message:
                "Could not check for updates. The current installation is available; retry when online.",
        },
    }
}

async fn retry_check<T, E, F, Fut, C>(
    max_attempts: usize,
    retry_delay: Duration,
    mut attempt_fn: F,
    classify: C,
) -> Result<T, CheckErrorInfo>
where
    F: FnMut() -> Fut,
    Fut: std::future::Future<Output = Result<T, E>>,
    C: Fn(&E) -> CheckErrorInfo,
{
    let attempts = max_attempts.max(1);
    for attempt in 1..=attempts {
        match attempt_fn().await {
            Ok(value) => return Ok(value),
            Err(error) => {
                let info = classify(&error);
                if attempt < attempts && info.retryable {
                    log::info!(
                        "UPDATE_CHECK_RETRY attempt={} category={}",
                        attempt + 1,
                        info.category
                    );
                    if !retry_delay.is_zero() {
                        let _ = tauri::async_runtime::spawn_blocking(move || {
                            std::thread::sleep(retry_delay);
                        })
                        .await;
                    }
                    continue;
                }
                return Err(info);
            }
        }
    }
    unreachable!()
}

pub fn record_previous_install(app: &AppHandle) {
    let Ok(dir) = app.path().app_local_data_dir() else {
        return;
    };
    let path = dir.join("pending-update.json");
    let Ok(bytes) = std::fs::read(&path) else {
        return;
    };
    if let Ok(marker) = serde_json::from_slice::<serde_json::Value>(&bytes) {
        if marker["version"].as_str() == Some(app.package_info().version.to_string().as_str()) {
            log::info!("UPDATE_INSTALLED version={}", app.package_info().version);
        } else {
            log::warn!("UPDATE_FAILED reason=install_not_completed");
        }
    }
    let _ = std::fs::remove_file(path);
}

#[tauri::command]
pub async fn check_update(app: AppHandle) -> Result<UpdateStatus, String> {
    crate::ensure_tls();
    let state = app.state::<UpdateState>();
    if state.busy.swap(true, Ordering::SeqCst) {
        return Err("An update operation is already running".to_string());
    }
    let _busy = BusyGuard(&state.busy);
    log::info!("UPDATE_CHECK version={}", app.package_info().version);
    *state
        .pending
        .lock()
        .map_err(|_| "Update state unavailable")? = None;
    let current_version = app.package_info().version.to_string();
    let Ok((endpoint, public_key)) = trusted_config() else {
        return Ok(UpdateStatus {
            configured: false,
            available: false,
            current_version,
            version: None,
            migration_required: false,
        });
    };
    // The production channel now ships transactional MSI installers. Never
    // attempt an automatic NSIS-to-MSI migration or update an unknown bundle:
    // Tauri's immutable marker describes the currently installed binary.
    #[cfg(windows)]
    if require_msi_update_bundle(tauri::utils::platform::bundle_type()).is_err() {
        log::warn!("UPDATE_BLOCKED reason=manual_msi_migration_required");
        return Ok(UpdateStatus {
            configured: true,
            available: false,
            current_version,
            version: None,
            migration_required: true,
        });
    }
    let before_exit = app.clone();
    let builder = app
        .updater_builder()
        .pubkey(public_key)
        .endpoints(vec![endpoint])
        .map_err(|_| "Invalid update endpoint")?
        .timeout(UPDATE_CHECK_TIMEOUT)
        .configure_client(secure_client)
        .restart_after_install(true)
        .on_before_exit(move || {
            crate::stop_engine_for_update(&before_exit);
            log::info!("APP_SHUTDOWN reason=update_install");
        });
    let updater = builder
        .build()
        .map_err(|_| "Update service configuration is invalid")?;
    let update = retry_check(
        UPDATE_CHECK_ATTEMPTS,
        UPDATE_RETRY_DELAY,
        || updater.check(),
        classify_check_error,
    )
    .await
    .map_err(|info| {
        log::warn!("UPDATE_FAILED reason=check_failed category={}", info.category);
        info.user_message.to_string()
    })?;
    if let Some(ref update) = update {
        require_https(&update.download_url)?;
        if update.signature.is_empty() {
            return Err("The update has no signature".to_string());
        }
        log::info!("UPDATE_AVAILABLE version={}", update.version);
    }
    let status = UpdateStatus {
        configured: true,
        available: update.is_some(),
        current_version,
        version: update.as_ref().map(|u| u.version.clone()),
        migration_required: false,
    };
    *state
        .pending
        .lock()
        .map_err(|_| "Update state unavailable")? = update;
    Ok(status)
}

#[cfg(windows)]
fn free_space(path: &std::path::Path) -> Result<u64, String> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(
            path: *const u16,
            available: *mut u64,
            total: *mut u64,
            free: *mut u64,
        ) -> i32;
    }
    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut available = 0;
    if unsafe {
        GetDiskFreeSpaceExW(
            wide.as_ptr(),
            &mut available,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    } == 0
    {
        return Err("Could not check disk space for the update".to_string());
    }
    Ok(available)
}

#[cfg(not(windows))]
fn free_space(_path: &std::path::Path) -> Result<u64, String> {
    Ok(u64::MAX)
}

#[tauri::command]
pub async fn install_update(app: AppHandle) -> Result<(), String> {
    crate::ensure_tls();
    let state = app.state::<UpdateState>();
    if state.busy.swap(true, Ordering::SeqCst) {
        return Err("An update operation is already running".to_string());
    }
    let _busy = BusyGuard(&state.busy);
    // Recheck independently of the check result before obtaining a pending
    // artifact, issuing requests, or invoking the engine shutdown hook.
    #[cfg(windows)]
    require_msi_update_bundle(tauri::utils::platform::bundle_type())?;
    let mut update = state
        .pending
        .lock()
        .map_err(|_| "Update state unavailable")?
        .clone()
        .ok_or("Check for an update before installing")?;
    require_https(&update.download_url)?;
    let result = async {
        // Check staging and installation drives before stopping any work. The
        // extra 2 GiB covers onedir extraction and retained installation files.
        let client = secure_client(reqwest::Client::builder()).timeout(UPDATE_CHECK_TIMEOUT)
            .build().map_err(|_| "Could not initialize secure download")?;
        let response = retry_check(
            UPDATE_CHECK_ATTEMPTS,
            UPDATE_RETRY_DELAY,
            || client.head(update.download_url.clone()).send(),
            classify_reqwest_error,
        )
        .await
        .map_err(|info| {
            log::warn!("UPDATE_FAILED reason=head_failed category={}", info.category);
            "Could not check update download size; retry later".to_string()
        })?;
        if !response.status().is_success() { return Err("Update server rejected the download".to_string()); }
        let size = download_size(response.headers())?;
        let required = size.saturating_mul(2).saturating_add(2 * 1024 * 1024 * 1024);
        let install_dir = std::env::current_exe().map_err(|_| "Installation path unavailable")?
            .parent().ok_or("Installation path unavailable")?.to_path_buf();
        if free_space(&std::env::temp_dir())? < required || free_space(&install_dir)? < required {
            return Err("Insufficient disk space. Free space on the installation and temporary drives, then retry.".to_string());
        }
        update.timeout = Some(Duration::from_secs(15 * 60));
        let progress_app = app.clone();
        let mut downloaded: u64 = 0;
        let (limit_sender, limit_receiver) = tauri::async_runtime::channel(1);
        // Tauri verifies the minisign artifact AND signed version before this
        // returns. Failures leave both the current engine and installer intact.
        let bytes = bounded_download(async {
            update.download(move |chunk, total| {
                if !download_chunk_allowed(&mut downloaded, chunk, total, size) {
                    let _ = limit_sender.try_send(());
                    return;
                }
                let _ = progress_app.emit("update://progress", serde_json::json!({"downloaded": downloaded, "total": total}));
            }, || {}).await.map_err(|_| "Update download or signature verification failed. Retry later.".to_string())
        }, limit_receiver).await?;
        if bytes.len() as u64 != size {
            return Err("Update size changed during download. Check again before retrying.".to_string());
        }
        #[cfg(windows)]
        require_raw_msi_artifact(&bytes)?;
        let dir = app.path().app_local_data_dir().map_err(|_| "Update state directory unavailable")?;
        std::fs::create_dir_all(&dir).map_err(|_| "Could not save update state")?;
        std::fs::write(dir.join("pending-update.json"), serde_json::json!({"version": update.version}).to_string())
            .map_err(|_| "Could not save update state")?;
        log::info!("UPDATE_INSTALLING version={}", update.version);
        // Plugin launches the MSI installer with restart, checks launch failure,
        // and exits Windows only after the installer successfully starts.
        update.install(bytes).map_err(|_| "Could not launch the installer. The current version remains installed.")?;
        Ok(())
    }.await;
    if result.is_err() {
        log::warn!("UPDATE_FAILED reason=download_verify_or_install");
        crate::start_engine_after_failed_update(&app);
        if let Ok(dir) = app.path().app_local_data_dir() {
            let _ = std::fs::remove_file(dir.join("pending-update.json"));
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[test]
    fn only_msi_installations_can_use_the_production_update_channel() {
        use tauri::utils::config::BundleType;

        assert!(require_msi_update_bundle(Some(BundleType::Msi)).is_ok());
        for bundle in [None, Some(BundleType::Nsis), Some(BundleType::Deb)] {
            let error = require_msi_update_bundle(bundle).unwrap_err();
            assert!(error.contains("manual MSI migration"));
            assert!(error.contains("saved activation data"));
        }
    }

    #[test]
    fn signed_update_format_gate_rejects_nsis_archives_and_truncated_payloads() {
        let msi_prefix = [0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1];
        let mut msi = msi_prefix.to_vec();
        msi.extend_from_slice(&[0; 512]);
        assert!(require_raw_msi_artifact(&msi).is_ok());
        for payload in [
            b"MZsigned-nsis-installer".as_slice(),
            b"PK\x03\x04signed-msi-archive".as_slice(),
            &msi_prefix[..7],
            &[],
        ] {
            assert!(require_raw_msi_artifact(payload).is_err());
        }
    }

    struct TestDownload {
        dropped: Arc<AtomicBool>,
        overflow: Option<tauri::async_runtime::Sender<()>>,
        result: Option<Result<Vec<u8>, String>>,
    }

    impl std::future::Future for TestDownload {
        type Output = Result<Vec<u8>, String>;

        fn poll(
            mut self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Self::Output> {
            if let Some(sender) = self.overflow.take() {
                let _ = sender.try_send(());
            }
            match self.result.take() {
                Some(result) => std::task::Poll::Ready(result),
                None => std::task::Poll::Pending,
            }
        }
    }

    impl Drop for TestDownload {
        fn drop(&mut self) {
            self.dropped.store(true, Ordering::SeqCst);
        }
    }

    #[test]
    fn reject_insecure_update_locations() {
        for url in [
            "http://example.com/update",
            "file:///tmp/setup.exe",
            "https://user:secret@example.com/update",
        ] {
            assert!(require_https(&reqwest::Url::parse(url).unwrap()).is_err());
        }
        assert!(require_https(
            &reqwest::Url::parse("https://updates.example.com/latest.json").unwrap()
        )
        .is_ok());
    }

    fn spawn_head_server(
        expected_prefix: &'static [u8],
        content_length: u64,
        drop_first: bool,
    ) -> (u16, std::thread::JoinHandle<()>) {
        use std::io::{Read, Write};
        use std::net::{Ipv4Addr, TcpListener};

        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        listener.set_nonblocking(true).unwrap();
        let handle = std::thread::spawn(move || {
            let deadline = std::time::Instant::now() + Duration::from_secs(5);
            let total_attempts = if drop_first { 2 } else { 1 };
            for attempt in 0..total_attempts {
                let (mut socket, _) = loop {
                    match listener.accept() {
                        Ok(socket) => break socket,
                        Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                            assert!(std::time::Instant::now() < deadline);
                            std::thread::sleep(Duration::from_millis(10));
                        }
                        Err(error) => panic!("test HEAD listener failed: {error}"),
                    }
                };
                if drop_first && attempt == 0 {
                    // Close the first connection before writing headers to force a retryable drop.
                    drop(socket);
                    continue;
                }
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
                assert!(request.starts_with(expected_prefix));
                let response = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {content_length}\r\nConnection: close\r\n\r\n"
                );
                socket.write_all(response.as_bytes()).unwrap();
            }
        });
        (port, handle)
    }

    #[test]
    fn head_response_uses_header_size_despite_its_empty_body() {
        let (port, server) = spawn_head_server(b"HEAD /setup.exe HTTP/1.1", 2048, false);
        crate::ensure_tls();
        tauri::async_runtime::block_on(async {
            let response = reqwest::Client::builder()
                .no_proxy()
                .timeout(Duration::from_secs(2))
                .build()
                .unwrap()
                .head(format!("http://127.0.0.1:{port}/setup.exe"))
                .send()
                .await
                .unwrap();
            assert_eq!(response.content_length().unwrap_or(0), 0);
            assert_eq!(download_size(response.headers()).unwrap(), 2048);
        });
        server.join().unwrap();
    }

    #[test]
    fn missing_invalid_or_excessive_installer_size_is_rejected() {
        let mut headers = reqwest::header::HeaderMap::new();
        assert!(download_size(&headers).is_err());
        for value in ["0", "-1", "not-a-number", "2147483649"] {
            headers.insert(
                reqwest::header::CONTENT_LENGTH,
                reqwest::header::HeaderValue::from_static(value),
            );
            assert!(download_size(&headers).is_err());
        }
        headers.insert(
            reqwest::header::CONTENT_LENGTH,
            reqwest::header::HeaderValue::from_static("2147483648"),
        );
        assert_eq!(download_size(&headers).unwrap(), MAX_UPDATE_BYTES);
    }

    #[test]
    fn streamed_bytes_cannot_exceed_head_size_or_change_get_size() {
        let mut downloaded = 0;
        assert!(download_chunk_allowed(&mut downloaded, 60, Some(100), 100));
        assert!(download_chunk_allowed(&mut downloaded, 40, None, 100));
        assert!(!download_chunk_allowed(&mut downloaded, 1, Some(100), 100));
        downloaded = 0;
        assert!(!download_chunk_allowed(&mut downloaded, 1, Some(101), 100));
        downloaded = u64::MAX;
        assert!(!download_chunk_allowed(
            &mut downloaded,
            usize::MAX,
            None,
            100
        ));
        assert_eq!(downloaded, u64::MAX);
    }

    #[test]
    fn oversize_callback_cancels_a_pending_network_download() {
        let (sender, receiver) = tauri::async_runtime::channel(1);
        let dropped = Arc::new(AtomicBool::new(false));
        let result = tauri::async_runtime::block_on(bounded_download(
            TestDownload {
                dropped: dropped.clone(),
                overflow: Some(sender),
                result: None,
            },
            receiver,
        ));
        assert!(result.unwrap_err().contains("exceeded its announced limit"));
        assert!(dropped.load(Ordering::SeqCst));
    }

    #[test]
    fn oversize_callback_rejects_even_a_completed_download_in_the_same_poll() {
        let (sender, receiver) = tauri::async_runtime::channel(1);
        let dropped = Arc::new(AtomicBool::new(false));
        let result = tauri::async_runtime::block_on(bounded_download(
            TestDownload {
                dropped: dropped.clone(),
                overflow: Some(sender),
                result: Some(Ok(vec![1, 2, 3])),
            },
            receiver,
        ));
        assert!(result.is_err());
        assert!(dropped.load(Ordering::SeqCst));
    }

    #[test]
    fn completed_download_and_signature_failures_are_preserved() {
        for expected in [Ok(vec![1, 2, 3]), Err("invalid signature".to_string())] {
            let (sender, receiver) = tauri::async_runtime::channel(1);
            drop(sender);
            let actual = tauri::async_runtime::block_on(bounded_download(
                std::future::ready(expected.clone()),
                receiver,
            ));
            assert_eq!(actual, expected);
        }
    }

    #[test]
    fn trusted_config_loads_https_endpoint_and_public_key() {
        let (endpoint, public_key) = trusted_config().unwrap();
        assert_eq!(endpoint.scheme(), "https");
        assert!(endpoint.host_str().is_some());
        assert!(!public_key.trim().is_empty());
    }

    #[test]
    fn classify_check_error_maps_variants_to_safe_categories() {
        let ser_err = serde_json::from_str::<serde_json::Value>("{").unwrap_err();
        let cases = [
            (
                tauri_plugin_updater::Error::ReleaseNotFound,
                "release_unavailable",
                true,
            ),
            (
                tauri_plugin_updater::Error::Serialization(ser_err),
                "invalid_manifest",
                false,
            ),
            (
                tauri_plugin_updater::Error::TargetNotFound("windows-x86_64-msi".to_string()),
                "unsupported_platform",
                false,
            ),
            (
                tauri_plugin_updater::Error::InsecureTransportProtocol,
                "verification_or_transport",
                false,
            ),
        ];
        for (err, expected_category, expected_retryable) in cases {
            let info = classify_check_error(&err);
            assert_eq!(info.category, expected_category);
            assert_eq!(info.retryable, expected_retryable);
            assert!(!info.user_message.contains("http"));
        }
    }

    #[test]
    fn retry_check_retries_transient_errors_and_skips_fatal() {
        use std::sync::atomic::AtomicUsize;

        let retry_info = CheckErrorInfo {
            category: "timeout",
            retryable: true,
            user_message: "timed out",
        };
        let fatal_info = CheckErrorInfo {
            category: "invalid_manifest",
            retryable: false,
            user_message: "bad manifest",
        };
        tauri::async_runtime::block_on(async {
            let calls = std::sync::Arc::new(AtomicUsize::new(0));
            let c1 = calls.clone();
            let recovered = retry_check(
                2,
                Duration::ZERO,
                || {
                    let n = c1.fetch_add(1, Ordering::SeqCst);
                    async move {
                        if n == 0 {
                            Err(retry_info)
                        } else {
                            Ok("ok")
                        }
                    }
                },
                |e| *e,
            )
            .await;
            assert_eq!(recovered, Ok("ok"));
            assert_eq!(calls.load(Ordering::SeqCst), 2);

            calls.store(0, Ordering::SeqCst);
            let c2 = calls.clone();
            let fatal = retry_check(
                2,
                Duration::ZERO,
                || {
                    c2.fetch_add(1, Ordering::SeqCst);
                    async move { Err::<(), _>(fatal_info) }
                },
                |e| *e,
            )
            .await;
            assert_eq!(fatal, Err(fatal_info));
            assert_eq!(calls.load(Ordering::SeqCst), 1);

            calls.store(0, Ordering::SeqCst);
            let c3 = calls.clone();
            let exhausted = retry_check(
                2,
                Duration::ZERO,
                || {
                    c3.fetch_add(1, Ordering::SeqCst);
                    async move { Err::<(), _>(retry_info) }
                },
                |e| *e,
            )
            .await;
            assert_eq!(exhausted, Err(retry_info));
            assert_eq!(calls.load(Ordering::SeqCst), 2);
        });
    }

    #[test]
    fn secure_client_head_recovers_after_transient_drop() {
        let (port, server) = spawn_head_server(b"HEAD /update.msi HTTP/1.1", 4096, true);
        crate::ensure_tls();
        let url = reqwest::Url::parse(&format!("http://127.0.0.1:{port}/update.msi")).unwrap();
        tauri::async_runtime::block_on(async {
            let client = secure_client(reqwest::Client::builder())
                .no_proxy()
                .timeout(UPDATE_CHECK_TIMEOUT)
                .build()
                .unwrap();
            let response = retry_check(
                UPDATE_CHECK_ATTEMPTS,
                Duration::from_millis(10),
                || client.head(url.clone()).send(),
                classify_reqwest_error,
            )
            .await
            .unwrap();
            assert_eq!(download_size(response.headers()).unwrap(), 4096);
        });
        server.join().unwrap();
    }
}
