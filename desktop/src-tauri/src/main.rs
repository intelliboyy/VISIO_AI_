// Visio-IT VMS desktop shell.
//
// Starts the bundled local service (`app/backend/visio-backend.exe`, hidden), waits for its `VISIO_READY <url>` line
// and then shows the app from that URL. Everything else — free ports, MediaMTX, ffmpeg, models, first-run cameras,
// restarts — is handled by the service itself (backend/app/desktop.py). The service exits when this process ends
// (it watches our PID) and takes MediaMTX/ffmpeg with it (Windows job object).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::{Manager, RunEvent, Url};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

struct Backend {
    child: Mutex<Option<Child>>,
    shutting_down: Arc<AtomicBool>,
}

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn show_error(app: &tauri::AppHandle, message: &str) {
    if let Some(window) = app.get_webview_window("main") {
        match serde_json::to_string(message) {
            Ok(encoded) => {
                if let Err(err) = window.eval(&format!(
                    "if (window.showError) {{ window.showError({encoded}) }} else {{ document.body.textContent = {encoded} }}"
                )) {
                    eprintln!("could not display startup error in the app window: {err}");
                }
            }
            Err(err) => eprintln!("could not encode startup error for the app window: {err}"),
        }
    } else {
        eprintln!(
            "could not display startup error because the main app window is unavailable: {message}"
        );
    }
}

fn logs_hint() -> String {
    "Logs: %LOCALAPPDATA%\\VisioIT Solutions\\Visio-IT VMS\\logs. Close and reopen the app; if it happens again, restart the PC.".to_string()
}

fn start_backend(app: &tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    let resources = app.path().resource_dir()?.join("app");
    let exe = resources.join("backend").join("visio-backend.exe");
    let mut cmd = Command::new(&exe);
    cmd.arg("--parent-pid")
        .arg(std::process::id().to_string())
        .env("VMS_RESOURCES", &resources)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    let mut child = match cmd.spawn() {
        Ok(child) => child,
        Err(err) => {
            show_error(
                app.handle(),
                &format!(
                    "The local service could not be started ({err}). {}",
                    logs_hint()
                ),
            );
            return Ok(());
        }
    };
    let stdout = child.stdout.take();
    let shutting_down = Arc::new(AtomicBool::new(false));
    app.manage(Backend {
        child: Mutex::new(Some(child)),
        shutting_down: shutting_down.clone(),
    });

    let handle = app.handle().clone();
    std::thread::spawn(move || {
        let mut ready = false;
        let mut failed = false;
        if let Some(stdout) = stdout {
            for result in BufReader::new(stdout).lines() {
                let line = match result {
                    Ok(line) => line,
                    Err(err) => {
                        failed = true;
                        show_error(
                            &handle,
                            &format!(
                                "The local service status could not be read ({err}). {}",
                                logs_hint()
                            ),
                        );
                        break;
                    }
                };
                if let Some(url) = line.strip_prefix("VISIO_READY ") {
                    ready = true;
                    let url = match url.trim().parse::<Url>() {
                        Ok(url) => url,
                        Err(err) => {
                            failed = true;
                            show_error(
                                &handle,
                                &format!(
                                    "The local service reported an invalid app URL ({err}). {}",
                                    logs_hint()
                                ),
                            );
                            continue;
                        }
                    };
                    let Some(window) = handle.get_webview_window("main") else {
                        failed = true;
                        show_error(
                            &handle,
                            &format!("The app window was unavailable when the local service became ready. {}", logs_hint()),
                        );
                        continue;
                    };
                    if let Err(err) = window.navigate(url.clone()) {
                        failed = true;
                        show_error(
                            &handle,
                            &format!("The local service is ready, but the app could not open {url} ({err}). {}", logs_hint()),
                        );
                    }
                } else if let Some(message) = line.strip_prefix("VISIO_FAILED ") {
                    failed = true;
                    show_error(&handle, message);
                }
            }
        }
        if !failed && !shutting_down.load(Ordering::Relaxed) {
            let message = if ready {
                format!("The local service stopped unexpectedly. {}", logs_hint())
            } else {
                format!("The local service did not start. {}", logs_hint())
            };
            show_error(&handle, &message);
        }
    });
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            // a second start just brings the running window to the front
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .setup(|app| start_backend(app))
        .build(tauri::generate_context!())
        .expect("failed to build the Visio-IT VMS window")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                if let Some(state) = app.try_state::<Backend>() {
                    state.shutting_down.store(true, Ordering::Relaxed);
                    if let Some(mut child) =
                        state.child.lock().map(|mut c| c.take()).unwrap_or(None)
                    {
                        if let Some(stdin) = child.stdin.as_mut() {
                            if let Err(err) =
                                writeln!(stdin, "SHUTDOWN").and_then(|_| stdin.flush())
                            {
                                eprintln!("could not request backend shutdown: {err}");
                            }
                        }
                        let deadline = Instant::now() + Duration::from_secs(8);
                        while Instant::now() < deadline {
                            match child.try_wait() {
                                Ok(Some(_)) => break,
                                Ok(None) => std::thread::sleep(Duration::from_millis(100)),
                                Err(err) => {
                                    eprintln!("could not check backend shutdown status: {err}");
                                    break;
                                }
                            }
                        }
                        if child.try_wait().ok().flatten().is_none() {
                            let _ = child.kill();
                        }
                        let _ = child.wait();
                    }
                }
            }
        });
}
