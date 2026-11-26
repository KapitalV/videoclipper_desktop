fn main() {
    // Spawn on a thread with a larger stack (32 MB) to handle recursive
    // processing of the large electro-engine resource directory (4000+ files).
    let handler = std::thread::Builder::new()
        .stack_size(32 * 1024 * 1024)
        .spawn(|| {
            tauri_build::build();
        })
        .expect("failed to spawn build thread");
    handler.join().expect("build thread panicked");
}
