//! Downloads snapshot files for the TypeScript loader. The web layer cannot fetch GitHub release assets
//! (no CORS headers), so this is the only network code in the app. It accepts https URLs for one file
//! directly under the configured data source only, with timeouts and a size cap.
//!
//! Errors start with "server:" (the server refused, or the URL is not allowed) or "network:" so the
//! TypeScript side can tell "not reachable" from "refused".

use std::time::Duration;

use reqwest::Url;
use tauri::ipc::Response;

/// Where the snapshot files live when `ELO_SNAPSHOT_BASE_URL` is not set at build time (decision P4-3).
pub const DEFAULT_BASE_URL: &str =
    "https://github.com/YoussefZinelabidine/elo-data/releases/download/snapshot";

/// Base URL of the data source: the ELO_SNAPSHOT_BASE_URL environment variable at build time, else the default.
/// Setting it to an empty string at build time disables the data source (the loader stays off).
const BASE_URL: &str = match option_env!("ELO_SNAPSHOT_BASE_URL") {
    Some(v) => v,
    None => DEFAULT_BASE_URL,
};

pub const MAX_BYTES: usize = 20 * 1024 * 1024;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);
const READ_TIMEOUT: Duration = Duration::from_secs(30);
const MAX_REDIRECTS: usize = 5;

/// One path segment: letters, digits, dot, underscore, hyphen; not "." or "..".
fn valid_segment(s: &str) -> bool {
    !s.is_empty()
        && s != "."
        && s != ".."
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '_' || c == '-')
}

/// Accepts `url` only if it is https, has no credentials, query or fragment, has the same host and port as
/// `base`, and is exactly one valid path segment below the base path.
fn check_url(url: &str, base: &str) -> Result<Url, String> {
    if base.is_empty() {
        return Err("server: no snapshot data source is configured".into());
    }
    let base = Url::parse(base)
        .map_err(|_| "server: the configured data source is not a valid URL".to_string())?;
    if base.scheme() != "https" {
        return Err("server: the configured data source is not https".into());
    }
    let url = Url::parse(url).map_err(|_| "server: not a valid URL".to_string())?;
    if url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.host_str() != base.host_str()
        || url.port_or_known_default() != base.port_or_known_default()
    {
        return Err("server: URL is not allowed".into());
    }
    // Url has already resolved "." and ".." segments, so a plain prefix test on the path is enough.
    let prefix = format!("{}/", base.path().trim_end_matches('/'));
    let rest = url
        .path()
        .strip_prefix(&prefix)
        .ok_or_else(|| "server: URL is outside the configured data source".to_string())?;
    if !valid_segment(rest) {
        return Err("server: URL must name exactly one file below the data source".into());
    }
    Ok(url)
}

#[tauri::command]
pub fn snapshot_base_url() -> String {
    BASE_URL.to_string()
}

#[tauri::command]
pub async fn download_snapshot_file(url: String) -> Result<Response, String> {
    let url = check_url(&url, BASE_URL)?;
    let client = reqwest::Client::builder()
        .connect_timeout(CONNECT_TIMEOUT)
        .read_timeout(READ_TIMEOUT)
        .user_agent(concat!("ELO/", env!("CARGO_PKG_VERSION")))
        // GitHub release assets redirect to another host; follow redirects, but only over https.
        .redirect(reqwest::redirect::Policy::custom(|attempt| {
            if attempt.previous().len() < MAX_REDIRECTS && attempt.url().scheme() == "https" {
                attempt.follow()
            } else {
                attempt.stop()
            }
        }))
        .build()
        .map_err(|e| format!("network: {e}"))?;

    let mut resp = client
        .get(url)
        .send()
        .await
        .map_err(|e| format!("network: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("server: HTTP {}", resp.status().as_u16()));
    }
    if resp.content_length().is_some_and(|n| n > MAX_BYTES as u64) {
        return Err("server: file is too large".into());
    }
    let mut bytes: Vec<u8> = Vec::new();
    while let Some(chunk) = resp.chunk().await.map_err(|e| format!("network: {e}"))? {
        if bytes.len() + chunk.len() > MAX_BYTES {
            return Err("server: file is too large".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(Response::new(bytes))
}

#[cfg(test)]
mod tests {
    use super::check_url;

    const BASE: &str = "https://github.com/owner/elo-data/releases/download/snapshot";

    #[test]
    fn the_default_base_is_an_https_release_url_that_check_url_accepts() {
        assert!(super::DEFAULT_BASE_URL.starts_with("https://github.com/"));
        let file = format!("{}/manifest.json", super::DEFAULT_BASE_URL);
        assert!(check_url(&file, super::DEFAULT_BASE_URL).is_ok());
    }

    #[test]
    fn accepts_one_file_under_the_base() {
        assert!(check_url(&format!("{BASE}/manifest.json"), BASE).is_ok());
        assert!(check_url(&format!("{BASE}/patch-3.30.0.4.3.json.gz"), BASE).is_ok());
    }

    #[test]
    fn rejects_everything_else() {
        assert!(check_url(
            "https://github.com/owner/elo-data/releases/download/snapshot",
            BASE
        )
        .is_err());
        assert!(check_url(&format!("{BASE}/"), BASE).is_err());
        assert!(check_url(&format!("{BASE}/sub/a.gz"), BASE).is_err()); // two segments
        assert!(check_url(&format!("{BASE}/../other/x.gz"), BASE).is_err());
        assert!(check_url(&format!("{BASE}/%2e%2e/other/x.gz"), BASE).is_err());
        assert!(check_url(&format!("{BASE}/a%20b.gz"), BASE).is_err()); // not in the segment alphabet
        assert!(check_url(
            "http://github.com/owner/elo-data/releases/download/snapshot/a.gz",
            BASE
        )
        .is_err());
        assert!(check_url(
            "https://evil.test/owner/elo-data/releases/download/snapshot/a.gz",
            BASE
        )
        .is_err());
        assert!(check_url(&format!("{BASE}/a.gz?x=1"), BASE).is_err());
        assert!(check_url(
            "https://user:pw@github.com/owner/elo-data/releases/download/snapshot/a.gz",
            BASE
        )
        .is_err());
        assert!(check_url(&format!("{BASE}x/a.gz"), BASE).is_err());
        assert!(check_url("https://github.com/anything", "").is_err());
        assert!(check_url("https://github.com/anything", "http://github.com/anything").is_err());
    }
}
