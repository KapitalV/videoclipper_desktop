//! Production updater signing companion for Tauri CLI 2.11.
//! The runtime requires a cryptographically signed version in the minisign
//! trusted comment. Secret material is read only from the signing environment.
use base64::{engine::general_purpose::STANDARD, Engine};
use minisign::{PublicKeyBox, SecretKeyBox};
use minisign_verify::{PublicKey, Signature};
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

type Result<T> = std::result::Result<T, &'static str>;

fn decoded_box(encoded: &str) -> Result<String> {
    let bytes = STANDARD
        .decode(encoded.trim())
        .map_err(|_| "Signing key must use Tauri base64 encoding")?;
    String::from_utf8(bytes).map_err(|_| "Signing key encoding is invalid")
}

fn unlock_secret_key(key: &str, password: String) -> Result<minisign::SecretKey> {
    let key = SecretKeyBox::from_string(key).map_err(|_| "Invalid updater signing key")?;
    // Both encrypted Tauri keys (including an empty password) and explicitly
    // unencrypted minisign keys are supported, with checksum validation.
    key.clone()
        .into_unencrypted_secret_key()
        .or_else(|_| key.into_secret_key(Some(password)))
        .map_err(|_| "Could not unlock the updater signing key")
}

#[cfg(windows)]
fn artifact_product_version(artifact: &Path) -> Result<String> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "msi")]
    extern "system" {
        fn MsiOpenDatabaseW(path: *const u16, mode: *const u16, handle: *mut u32) -> u32;
        fn MsiDatabaseOpenViewW(database: u32, query: *const u16, view: *mut u32) -> u32;
        fn MsiViewExecute(view: u32, record: u32) -> u32;
        fn MsiViewFetch(view: u32, record: *mut u32) -> u32;
        fn MsiRecordGetStringW(record: u32, field: u32, value: *mut u16, length: *mut u32) -> u32;
        fn MsiCloseHandle(handle: u32) -> u32;
    }
    struct Handle(u32);
    impl Drop for Handle {
        fn drop(&mut self) {
            unsafe { MsiCloseHandle(self.0) };
        }
    }
    let path: Vec<u16> = artifact.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut database = 0;
    // A null persistence argument is MSIDBOPEN_READONLY. Read the actual MSI
    // ProductVersion so renaming a stale installer cannot sign it as a new one.
    if unsafe { MsiOpenDatabaseW(path.as_ptr(), std::ptr::null(), &mut database) } != 0 {
        return Err("Could not read the MSI package database");
    }
    let database = Handle(database);
    let query: Vec<u16> = "SELECT `Value` FROM `Property` WHERE `Property` = 'ProductVersion'"
        .encode_utf16()
        .chain(Some(0))
        .collect();
    let mut view = 0;
    if unsafe { MsiDatabaseOpenViewW(database.0, query.as_ptr(), &mut view) } != 0 {
        return Err("Could not read the MSI product version");
    }
    let view = Handle(view);
    if unsafe { MsiViewExecute(view.0, 0) } != 0 {
        return Err("Could not read the MSI product version");
    }
    let mut record = 0;
    if unsafe { MsiViewFetch(view.0, &mut record) } != 0 {
        return Err("The MSI product version is missing");
    }
    let record = Handle(record);
    let mut value = [0; 256];
    let mut length = value.len() as u32;
    if unsafe { MsiRecordGetStringW(record.0, 1, value.as_mut_ptr(), &mut length) } != 0 {
        return Err("Could not read the MSI product version");
    }
    String::from_utf16(&value[..length as usize]).map_err(|_| "The MSI product version is invalid")
}

#[cfg(not(windows))]
fn artifact_product_version(_artifact: &Path) -> Result<String> {
    Err("Production MSI signing requires Windows")
}

fn verify_signed_file(
    artifact: &Path,
    public_key: &str,
    signature: &str,
    announced_version: &str,
) -> Result<()> {
    let public_key = PublicKey::decode(public_key).map_err(|_| "Invalid updater public key")?;
    let signature = Signature::decode(signature).map_err(|_| "Invalid updater signature")?;
    let mut verifier = public_key
        .verify_stream(&signature)
        .map_err(|_| "Updater signature cannot be verified")?;
    let mut file = File::open(artifact).map_err(|_| "Could not read update artifact")?;
    let mut buffer = [0; 64 * 1024];
    loop {
        let read = file
            .read(&mut buffer)
            .map_err(|_| "Could not read update artifact")?;
        if read == 0 {
            break;
        }
        verifier.update(&buffer[..read]);
    }
    verifier
        .finalize()
        .map_err(|_| "Updater signature verification failed")?;
    // Match the runtime's tab-separated version field and semver comparison.
    // Inspect the trusted comment only after the global signature verifies.
    let signed_version = signature
        .trusted_comment()
        .split('\t')
        .find_map(|field| field.strip_prefix("version:"))
        .ok_or("Updater signature is missing its signed version")?;
    let signed = semver::Version::parse(signed_version.trim_start_matches('v'))
        .map_err(|_| "Updater signature has an invalid signed version")?;
    let announced = semver::Version::parse(announced_version.trim_start_matches('v'))
        .map_err(|_| "Release version is invalid")?;
    if signed != announced {
        return Err("Updater signature version does not match the release version");
    }
    Ok(())
}

fn sign_artifact(
    artifact: &Path,
    version: &str,
    public_key: &str,
    secret_key: &minisign::SecretKey,
) -> Result<String> {
    semver::Version::parse(version).map_err(|_| "Release version is invalid")?;
    if artifact.extension().and_then(|value| value.to_str()) != Some("msi") {
        return Err("Only raw MSI update artifacts can be signed");
    }
    let filename = artifact
        .file_name()
        .and_then(|value| value.to_str())
        .ok_or("Update artifact filename is invalid")?;
    if filename.contains(['\t', '\r', '\n']) {
        return Err("Update artifact filename contains unsupported characters");
    }
    let mut file = File::open(artifact).map_err(|_| "Could not read update artifact")?;
    let mut prefix = [0; 8];
    file.read_exact(&mut prefix)
        .map_err(|_| "Update artifact is not a raw MSI installer")?;
    if prefix != [0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1] {
        return Err("Update artifact is not a raw MSI installer");
    }
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "Signing clock is invalid")?
        .as_secs();
    let trusted_comment = format!("timestamp:{timestamp}\tfile:{filename}\tversion:{version}");
    let public = PublicKeyBox::from_string(public_key)
        .and_then(|key| key.into_public_key())
        .map_err(|_| "Invalid updater public key")?;
    let file = File::open(artifact).map_err(|_| "Could not read update artifact")?;
    let signature = minisign::sign(
        Some(&public),
        secret_key,
        file,
        Some(&trusted_comment),
        None,
    )
    .map_err(|_| "Updater signing failed; check the signing key and configured public key")?
    .into_string();
    verify_signed_file(artifact, public_key, &signature, version)?;
    Ok(STANDARD.encode(signature))
}

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() != 3 {
        return Err(
            "Usage: electroshorts-update-signer <artifact.msi> <version> <public-key-file>",
        );
    }
    let artifact = Path::new(&args[0]);
    let version = args[1].to_str().ok_or("Release version is invalid")?;
    if artifact_product_version(artifact)? != version {
        return Err("The actual MSI product version does not match the release version");
    }
    let public_key =
        fs::read_to_string(&args[2]).map_err(|_| "Could not read public updater key")?;
    let public_key = decoded_box(&public_key)?;
    let source = std::env::var("TAURI_SIGNING_PRIVATE_KEY")
        .map_err(|_| "TAURI_SIGNING_PRIVATE_KEY is required")?;
    // Tauri accepts either an outer-base64 value or a path to a file containing
    // that value. Never include the value, path or password in diagnostics.
    let encoded = if Path::new(&source).is_file() {
        fs::read_to_string(&source).map_err(|_| "Could not read the updater signing key")?
    } else {
        source
    };
    let key = decoded_box(&encoded)?;
    let password = std::env::var("TAURI_SIGNING_PRIVATE_KEY_PASSWORD").unwrap_or_default();
    // Some("") prevents an interactive prompt for passwordless CI keys.
    let secret_key = unlock_secret_key(&key, password)?;
    let signature = sign_artifact(artifact, version, &public_key, &secret_key)?;
    let signature_path = artifact.with_extension("msi.sig");
    let staged = artifact.with_extension("msi.sig.pending");
    fs::write(&staged, signature).map_err(|_| "Could not stage the updater signature")?;
    // Windows rename does not replace an existing file. The CLI's old signature
    // is deliberately replaced only after the new one verifies completely.
    if signature_path.exists() {
        fs::remove_file(&signature_path).map_err(|_| "Could not replace the updater signature")?;
    }
    fs::rename(&staged, &signature_path).map_err(|_| "Could not publish the updater signature")?;
    println!("MSI update signature verified for version {version}.");
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("Update signing failed: {error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use minisign::KeyPair;
    use std::io::Write;

    fn artifact() -> (tempfile::TempDir, std::path::PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("ElectroShorts_1.2.3_x64.msi");
        let mut file = File::create(&path).unwrap();
        file.write_all(&[0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1])
            .unwrap();
        file.write_all(b"temporary signing test data").unwrap();
        (dir, path)
    }

    #[test]
    fn generated_signature_verifies_in_runtime_decoder_and_binds_version() {
        let KeyPair { pk, sk } = KeyPair::generate_unencrypted_keypair().unwrap();
        let public = pk.to_box().unwrap().into_string();
        let (_dir, path) = artifact();
        let encoded = sign_artifact(&path, "1.2.3", &public, &sk).unwrap();
        let signature = decoded_box(&encoded).unwrap();
        assert!(verify_signed_file(&path, &public, &signature, "1.2.3").is_ok());
        assert!(verify_signed_file(&path, &public, &signature, "1.2.4").is_err());
        assert!(verify_signed_file(
            &path,
            &public,
            &signature.replace("version:1.2.3", "version:1.2.4"),
            "1.2.4"
        )
        .is_err());
        fs::write(&path, b"tampered artifact").unwrap();
        assert!(verify_signed_file(&path, &public, &signature, "1.2.3").is_err());
    }

    #[test]
    fn cli_style_signature_without_signed_version_is_rejected() {
        let KeyPair { pk, sk } = KeyPair::generate_unencrypted_keypair().unwrap();
        let public = pk.to_box().unwrap().into_string();
        let (_dir, path) = artifact();
        let signature = minisign::sign(
            Some(&pk),
            &sk,
            File::open(&path).unwrap(),
            Some("timestamp:1\tfile:ElectroShorts.msi"),
            None,
        )
        .unwrap()
        .into_string();
        assert_eq!(
            verify_signed_file(&path, &public, &signature, "1.2.3"),
            Err("Updater signature is missing its signed version")
        );
    }

    #[test]
    fn mismatched_signing_key_and_non_msi_artifacts_are_rejected() {
        let KeyPair { pk, .. } = KeyPair::generate_unencrypted_keypair().unwrap();
        let KeyPair { sk, .. } = KeyPair::generate_unencrypted_keypair().unwrap();
        let public = pk.to_box().unwrap().into_string();
        let (_dir, path) = artifact();
        assert!(sign_artifact(&path, "1.2.3", &public, &sk).is_err());
        fs::write(&path, b"MZ NSIS executable").unwrap();
        assert!(sign_artifact(&path, "1.2.3", &public, &sk).is_err());
    }

    #[test]
    fn tauri_key_boxes_unlock_without_prompts_and_reject_wrong_passwords() {
        let KeyPair { pk, sk } = KeyPair::generate_unencrypted_keypair().unwrap();
        let public = pk.to_box().unwrap().into_string();
        let key = STANDARD.encode(sk.to_box(None).unwrap().into_string());
        let unlocked = unlock_secret_key(&decoded_box(&key).unwrap(), String::new()).unwrap();
        let (_dir, path) = artifact();
        assert!(sign_artifact(&path, "1.2.3", &public, &unlocked).is_ok());

        let KeyPair { pk, sk } =
            KeyPair::generate_encrypted_keypair(Some("test-only password".to_string())).unwrap();
        let public = pk.to_box().unwrap().into_string();
        let key = STANDARD.encode(sk.to_box(None).unwrap().into_string());
        let unlocked = unlock_secret_key(
            &decoded_box(&key).unwrap(),
            "test-only password".to_string(),
        )
        .unwrap();
        assert!(sign_artifact(&path, "1.2.3", &public, &unlocked).is_ok());
        assert!(
            unlock_secret_key(&decoded_box(&key).unwrap(), "wrong password".to_string()).is_err()
        );
    }
}
